"""One trusted codec supervisor per PID namespace and processing attempt."""

import fcntl
import json
import os
import re
import select
import shutil
import signal
import socket
import stat
import struct
import subprocess
import sys
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

UID = 65532
ROOT = Path("/opt/codec")
SCRATCH = Path("/scratch")
IPC = Path("/run/clonetube-codec")
SOCKET = IPC / "control.sock"
READY = IPC / "ready"
HEALTHY = IPC / "healthy"
LOCK = IPC / "scratch.lock"
SUPERVISOR_LOCK = IPC / "supervisor.lock"
PAIR_ID = "worker-1"
VERSION = b"9.1"
MAX_FRAME = 512
MAX_LEASE_NS = 70 * 10**9
JOB_SECONDS = 30 * 60
RESULTS = {
    0: "ok", 10: "invalid_media", 11: "limit_exceeded",
    13: "invalid_derivatives", 14: "segment_video_format",
}


class ProtocolError(Exception):
    pass


class Stopping(Exception):
    pass


def require(condition, description):
    if not condition:
        raise RuntimeError(description)


def check_container():
    require(os.getpid() == 1, "supervisor must be PID 1")
    require((os.getuid(), os.geteuid(), os.getgid(), os.getegid()) == (UID,) * 4, "codec identity")
    require(os.statvfs("/").f_flag & os.ST_RDONLY, "read-only rootfs")
    require(os.uname().machine == "x86_64", "native amd64 kernel")
    require({path.name for path in Path("/sys/class/net").iterdir()} == {"lo"}, "network isolation")
    settings = dict(line.split(":", 1) for line in Path("/proc/self/status").read_text().splitlines())
    require(settings["NoNewPrivs"].strip() == "1", "no-new-privileges")
    require(settings["Seccomp"].strip() == "2", "Docker seccomp")
    require(int(settings["CapEff"], 16) == 0, "no effective capabilities")
    cgroup = Path("/sys/fs/cgroup")
    quota, period = map(int, (cgroup / "cpu.max").read_text().split())
    require(period > 0 and quota * 4 == period * 7, "1.75 CPU")
    for filename, expected in (
        ("memory.max", 2**31), ("memory.swap.max", 0), ("pids.max", 128)
    ):
        require(int((cgroup / filename).read_text()) == expected, filename)


def check_private_directory(path):
    info = path.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_mode & 0o777 == 0o700, "private directory mode")
    require((info.st_uid, info.st_gid) == (UID, UID), "private directory owner")


def check_scratch():
    check_private_directory(SCRATCH)
    mount = None
    for line in Path("/proc/self/mountinfo").read_text().splitlines():
        left, _, right = line.partition(" - ")
        fields = left.split()
        if fields[4] == str(SCRATCH):
            require(mount is None, "unique scratch mount")
            mount = fields, right.split()

    require(mount is not None, "separate scratch mount")
    fields, fs = mount
    require(fields[3] == "/" and fs[0] == "ext4" and re.fullmatch(r"/dev/loop[0-9]+", fs[1]),
            "disk-backed loop ext4 scratch")
    require({"nodev", "nosuid", "noexec", "rw"} <= set(fields[5].split(",")), "scratch mount flags")
    size = (Path("/sys/dev/block") / fields[2] / "size").read_text()
    require(int(size) * 512 == 2**31, "exactly 2 GiB scratch device")
    space = os.statvfs(SCRATCH)
    require(18 * 2**30 // 10 < space.f_blocks * space.f_frsize <= 2**31, "scratch filesystem size")
    marker = SCRATCH / ".clonetube-pair"
    info = marker.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid == 0,
            "host scratch marker")
    require(marker.read_bytes() == f"{PAIR_ID}\n".encode("ascii"), "scratch pair identity")


@contextmanager
def private_lock(path, *, blocking):
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and
                (info.st_uid, info.st_gid) == (UID, UID) and
                stat.S_IMODE(info.st_mode) == 0o600, "private pair lock")
        fcntl.flock(fd, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
        yield
    finally:
        os.close(fd)


def scratch_lock():
    # Shared with the controller. It cannot remove any attempt used by this PID namespace.
    return private_lock(LOCK, blocking=True)


def sandbox_preflight():
    own = SCRATCH / str(uuid.uuid4())
    foreign = SCRATCH / str(uuid.uuid4())
    created = []
    try:
        for path in (own, foreign):
            path.mkdir(mode=0o700)
            created.append(path)
        input_file = own / "input"
        output_dir = own / "output"
        other_file = foreign / "input"
        output_dir.mkdir(mode=0o700)
        for path in (input_file, other_file):
            path.write_bytes(b"test")
        generated = output_dir / "probe"
        variant_dir = output_dir / "320x240"
        variant_dir.mkdir(mode=0o700)
        derivative = variant_dir / "0.ts"
        for allowed_input, path, directory, profile in (
            (input_file, generated, output_dir, "encode"),
            (derivative, derivative, "-", "probe"),
        ):
            subprocess.run(
                [str(ROOT / "sandbox"), "selftest", str(allowed_input), str(directory),
                 "--", str(allowed_input), str(path), str(other_file),
                 str(ROOT / "isolation-fixture"), profile],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, check=True, timeout=15,
            )
            if profile == "encode":
                generated.replace(derivative)
        for tool in ("ffprobe", "ffmpeg"):
            result = subprocess.run(
                [str(ROOT / "sandbox"), tool, str(input_file), "-", "--", "-version"],
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, check=True, timeout=15,
            )
            expected_prefix = tool.encode("ascii") + b" version " + VERSION
            require(result.stdout.splitlines()[0].startswith(expected_prefix + b" "),
                    "approved FFmpeg and FFprobe release")
    finally:
        for path in created:
            shutil.rmtree(path)


def publish_stamp(path, stamp):
    candidate = path.with_name(f".{path.name}.{uuid.uuid4()}")
    try:
        with candidate.open("x", encoding="ascii") as stream:
            stream.write(stamp)
        candidate.replace(path)
    finally:
        candidate.unlink(missing_ok=True)


def healthy():
    stamp = HEALTHY.read_text(encoding="ascii")
    info = SOCKET.lstat()
    inode, generation = stamp.split()
    require(stat.S_ISSOCK(info.st_mode) and info.st_uid == UID and
            stat.S_IMODE(info.st_mode) == 0o600 and inode == str(info.st_ino),
            "live private control socket")
    require(str(uuid.UUID(generation)) == generation, "supervisor generation")
    require(Path("/proc/1/comm").read_text().strip() == "python3", "supervisor process")
    check_scratch()


def unique_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ProtocolError("duplicate control field")
        result[key] = value
    return result


def frame(data, kind, token=None, previous=0):
    try:
        value = json.loads(data.decode("ascii"), object_pairs_hook=unique_fields)
        fields = {"type", "claim_token", "lease_deadline_ns"}
        if kind == "start":
            fields.add("profile")
        if not isinstance(value, dict) or value.keys() != fields or value["type"] != kind:
            raise ProtocolError("unexpected control frame")
        if kind == "start" and value["profile"] != "transcode":
            raise ProtocolError("unrecognized processing profile")
        claim = value["claim_token"]
        if type(claim) is not str or str(uuid.UUID(claim)) != claim or (token and claim != token):
            raise ProtocolError("invalid claim token")
        deadline = value["lease_deadline_ns"]
        now = time.monotonic_ns()
        if type(deadline) is not int or not max(now, previous) < deadline <= now + MAX_LEASE_NS:
            raise ProtocolError("invalid lease deadline")
        return claim, deadline
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise ProtocolError("malformed control frame") from exc


class Connection:
    def __init__(self, channel):
        self.channel = channel
        self.pending = b""

    def poll(self, timeout):
        if b"\n" not in self.pending:
            readable, _, _ = select.select([self.channel], [], [], timeout)
            if not readable:
                return None
            chunk = self.channel.recv(MAX_FRAME - len(self.pending))
            if not chunk:
                raise ProtocolError("control connection closed")
            self.pending += chunk
        record, separator, rest = self.pending.partition(b"\n")
        if not separator:
            if len(self.pending) >= MAX_FRAME:
                raise ProtocolError("control frame too large")
            return None
        self.pending = rest
        return record

    def start(self):
        until = time.monotonic() + 15.0
        while time.monotonic() < until:
            data = self.poll(min(0.25, max(0.0, until - time.monotonic())))
            if data is not None:
                return frame(data, "start")
        raise ProtocolError("missing start")

    def result(self, token, status):
        data = json.dumps({"type": "result", "claim_token": token, "status": status},
                          separators=(",", ":")).encode("ascii") + b"\n"
        self.channel.settimeout(1)
        self.channel.sendall(data)


def attempt_files(token):
    path = SCRATCH / token
    check_private_directory(path)
    check_private_directory(path / "output")
    info = (path / "input").lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and
            (info.st_uid, info.st_gid) == (UID, UID) and
            stat.S_IMODE(info.st_mode) == 0o600, "private attempt input")
    require(not any((path / "output").iterdir()), "empty attempt output")


def kill_group(process):
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(process.pid, sig)
        except ProcessLookupError:
            break
        if sig == signal.SIGTERM:
            time.sleep(0.4)
    process.wait(timeout=2)
    until = time.monotonic() + 2
    while True:
        # PID 1 adopts any orphaned descendant and can reap it here.
        try:
            while os.waitpid(-process.pid, os.WNOHANG)[0] > 0:
                pass
        except ChildProcessError:
            pass
        try:
            os.killpg(process.pid, 0)
        except ProcessLookupError:
            return
        require(time.monotonic() < until, "codec process group did not stop")
        time.sleep(0.02)


def transcode(connection, token, deadline):
    with scratch_lock():
        attempt_files(token)
        if time.monotonic_ns() >= deadline:
            raise ProtocolError("lease elapsed before execution")
        job_end = time.monotonic() + JOB_SECONDS
        child = subprocess.Popen(
            [sys.executable, str(ROOT / "transcode.py"), token],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True,
            env={"LANG": "C", "LC_ALL": "C", "PYTHONDONTWRITEBYTECODE": "1"},
        )
        try:
            while True:
                left = (deadline - time.monotonic_ns()) / 1e9
                if left <= 0:
                    raise ProtocolError("lease elapsed")
                budget = job_end - time.monotonic()
                if budget <= 0:
                    status = "limit_exceeded"
                    break
                data = connection.poll(min(0.1, left, budget))
                if data is not None:
                    if time.monotonic_ns() >= deadline:
                        raise ProtocolError("lease elapsed")
                    _, deadline = frame(data, "renew", token, deadline)
                code = child.poll()
                if code is not None:
                    status = RESULTS.get(code, "processing_error")
                    break
        finally:
            kill_group(child)
        if time.monotonic_ns() >= deadline:
            raise ProtocolError("lease elapsed")
        connection.result(token, status)


def serve():
    for path in (READY, HEALTHY, SOCKET):
        path.unlink(missing_ok=True)
    with scratch_lock():
        sandbox_preflight()
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
        listener.bind(str(SOCKET))
        listener.listen(1)
        require(stat.S_IMODE(SOCKET.lstat().st_mode) == 0o700, "private socket before chmod")
        SOCKET.chmod(0o600)
        stamp = f"{SOCKET.lstat().st_ino} {uuid.uuid4()}\n"
        publish_stamp(HEALTHY, stamp)
        publish_stamp(READY, stamp)
        with listener.accept()[0] as client:
            address = client.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
            _, uid, gid = struct.unpack("3i", address)
            if uid != UID or gid != UID:
                raise ProtocolError("invalid control peer")
            connection = Connection(client)
            token, deadline = connection.start()
            READY.unlink()
            transcode(connection, token, deadline)


def stopping(_number, _frame):
    raise Stopping()


def main():
    os.umask(0o077)
    if sys.argv[1:] == ["--health"]:
        healthy()
        return
    if sys.argv[1:] == ["--self-test"]:
        check_container()
        check_private_directory(SCRATCH)
        check_private_directory(IPC)
        with scratch_lock():
            sandbox_preflight()
        print("Codec isolation and FFmpeg/FFprobe 9.1 checks passed.", flush=True)
        return
    if sys.argv[1:]:
        raise RuntimeError("unknown supervisor argument")
    signal.signal(signal.SIGTERM, stopping)
    signal.signal(signal.SIGINT, stopping)
    check_container()
    check_scratch()
    check_private_directory(IPC)
    try:
        with private_lock(SUPERVISOR_LOCK, blocking=False):
            try:
                serve()
            finally:
                for path in (READY, HEALTHY, SOCKET):
                    path.unlink(missing_ok=True)
    except Stopping:
        pass
    except ProtocolError as exc:
        print(f"codec: {exc}", file=sys.stderr)


if __name__ == "__main__":
    main()
