"""Exercise control framing and process-group shutdown with synthetic child programs."""

import ctypes
import importlib.util
import json
import os
import signal
import socket
import tempfile
import threading
import time
import unittest
import uuid
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import patch

SOURCE = Path(__file__).resolve().parents[2] / "media" / "codec" / "supervisor.py"
SPEC = importlib.util.spec_from_file_location("codec_supervisor", SOURCE)
codec = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(codec)
SECOND = 10**9


class FramingTest(unittest.TestCase):
    def test_deadline_is_bounded_and_only_current_claim_can_renew(self):
        token = str(uuid.uuid4())
        frame = {
            "type": "start",
            "claim_token": token,
            "profile": "transcode",
            "lease_deadline_ns": 150 * SECOND,
        }
        with patch.object(codec.time, "monotonic_ns", return_value=100 * SECOND):
            self.assertEqual(codec.frame(json.dumps(frame).encode("ascii"), "start"), (token, 150 * SECOND))
            with self.assertRaisesRegex(codec.ProtocolError, "duplicate"):
                duplicate = json.dumps(frame).encode("ascii")[:-1] + b', "profile":"transcode"}'
                codec.frame(duplicate, "start")
            for value in (100 * SECOND, 171 * SECOND, True, "150000000000"):
                with self.subTest(value=value), self.assertRaises(codec.ProtocolError):
                    codec.frame(json.dumps(frame | {"lease_deadline_ns": value}).encode("ascii"), "start")

            renew = {"type": "renew", "claim_token": token, "lease_deadline_ns": 155 * SECOND}
            self.assertEqual(
                codec.frame(json.dumps(renew).encode("ascii"), "renew", token, 150 * SECOND),
                (token, 155 * SECOND),
            )
            for invalid in (
                renew | {"claim_token": str(uuid.uuid4())},
                renew | {"lease_deadline_ns": 150 * SECOND},
                renew | {"profile": "transcode"},
            ):
                with self.subTest(invalid=invalid), self.assertRaises(codec.ProtocolError):
                    codec.frame(json.dumps(invalid).encode("ascii"), "renew", token, 150 * SECOND)

    def test_fragmented_frame_and_length_limit(self):
        reader, writer = socket.socketpair()
        with reader, writer:
            connection = codec.Connection(reader)
            writer.sendall(b"a")
            self.assertIsNone(connection.poll(0))
            writer.sendall(b"b\nc\n")
            self.assertEqual(connection.poll(0), b"ab")
            self.assertEqual(connection.poll(0), b"c")
            writer.sendall(b"a" * codec.MAX_FRAME)
            with self.assertRaises(codec.ProtocolError):
                connection.poll(0)


def set_subreaper(enabled):
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(36, int(enabled), 0, 0, 0) != 0:  # PR_SET_CHILD_SUBREAPER
        raise OSError(ctypes.get_errno(), "PR_SET_CHILD_SUBREAPER")


class ShutdownTest(unittest.TestCase):
    def setUp(self):
        set_subreaper(True)
        self.addCleanup(set_subreaper, False)

    def run_job(self, completion, fail):
        fake_child = """
import os, pathlib, signal, subprocess, sys, time
folder = pathlib.Path(__file__).parent
grandchild = subprocess.Popen([
    sys.executable, "-c",
    "import os,pathlib,signal,sys,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
    "pathlib.Path(sys.argv[1]).write_text(str(os.getpid())); time.sleep(60)",
    str(folder / "pid")
])
while not (folder / "pid").exists():
    time.sleep(.01)
if sys.argv[1] == "linger":
    time.sleep(60)
"""
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            (folder / "transcode.py").write_text(fake_child)
            failures = []
            server, peer = socket.socketpair()
            with server, peer, patch.multiple(
                codec, ROOT=folder, scratch_lock=nullcontext, attempt_files=lambda _token: None,
            ):
                deadline = time.monotonic_ns() + (1 if completion == "timeout" else 8) * SECOND

                def serve():
                    try:
                        codec.transcode(codec.Connection(server), "linger" if fail else "done", deadline)
                    except BaseException as error:
                        failures.append(error)

                thread = threading.Thread(target=serve, daemon=True)
                thread.start()
                pidfile = folder / "pid"
                try:
                    until = time.monotonic() + 0.8
                    while not pidfile.exists() and time.monotonic() < until:
                        time.sleep(0.01)
                    pid = int(pidfile.read_text())
                    if completion == "disconnect":
                        peer.close()
                    elif completion == "success":
                        peer.settimeout(6)
                        with peer.makefile("rb") as stream:
                            try:
                                result = json.loads(stream.readline())
                            except TimeoutError:
                                self.fail(f"missing result after process cleanup: {failures!r}")
                        self.assertEqual(result["status"], "ok")
                        # The worker may start reading files as soon as it gets OK.
                        with self.assertRaises(ProcessLookupError):
                            os.kill(pid, 0)

                    thread.join(timeout=6)
                    self.assertFalse(thread.is_alive())
                    with self.assertRaises(ProcessLookupError):
                        os.kill(pid, 0)
                    if fail:
                        self.assertEqual(len(failures), 1)
                        self.assertIsInstance(failures[0], codec.ProtocolError)
                    else:
                        self.assertFalse(failures)
                finally:
                    if pidfile.exists():
                        try:
                            os.kill(int(pidfile.read_text()), signal.SIGKILL)
                        except ProcessLookupError:
                            pass

    def test_success_only_after_uncooperative_descendant_exits(self):
        self.run_job("success", False)

    def test_disconnect_terminates_whole_group(self):
        self.run_job("disconnect", True)

    def test_lease_expiry_terminates_whole_group(self):
        self.run_job("timeout", True)


if __name__ == "__main__":
    unittest.main()
