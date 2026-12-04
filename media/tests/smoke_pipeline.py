"""Exercise a running, dedicated Compose installation through Nginx.

Run with a trusted FFmpeg executable for generating and decoding synthetic fixtures.
The script creates one test account and videos in the selected installation.
"""

import argparse
from http.cookiejar import CookieJar
import json
from pathlib import Path
from secrets import token_hex
import subprocess
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from urllib.error import HTTPError
from urllib.request import build_opener, HTTPCookieProcessor, HTTPRedirectHandler, Request
from uuid import UUID


class RejectRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Browser:
    def __init__(self, origin):
        self.origin = origin
        self.opener = build_opener(HTTPCookieProcessor(CookieJar()), RejectRedirects())

    def request(self, path, status=200, *, method="GET", payload=None, content_type=None):
        assert path.startswith("/api/v1/") and not path.startswith("//"), path
        headers = {}
        if method != "GET":
            csrf = json.loads(self.request("/api/v1/auth/csrf"))
            headers.update(Origin=self.origin, **{"X-CSRF-Token": csrf["csrf_token"]})
        if content_type:
            headers["Content-Type"] = content_type
        request = Request(self.origin + path, data=payload, headers=headers, method=method)
        try:
            response = self.opener.open(request, timeout=30)
        except HTTPError as error:
            response = error
        with response:
            assert response.status == status, (method, path, response.status, status)
            assert response.headers["Cache-Control"] == "private, no-store", path
            return response.read()

    def post(self, path, payload, status):
        return json.loads(self.request(
            path, status, method="POST", payload=json.dumps(payload).encode(),
            content_type="application/json",
        ))


def create_fixture(ffmpeg, output, *, size, fps, duration, video_codec):
    subprocess.run([
        ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin",
        "-filter_complex_threads", "1", "-filter_complex",
        f"testsrc2=size={size}:rate={fps}:duration={duration}[picture]",
        "-map", "[picture]", "-an", "-c:v", video_codec, "-threads", "2", str(output),
    ], check=True, timeout=60)


def enqueue(browser, path, visibility):
    video = browser.post("/api/v1/me/videos", {
        "title": f"Synthetic test {path.name}",
        "visibility": visibility,
    }, 201)
    assert video["status"] == "UPLOADING", video["id"]
    studio = f"/api/v1/me/videos/{video['id']}"
    response = json.loads(browser.request(
        studio + "/source", 202, method="PUT", payload=path.read_bytes(),
        content_type="application/octet-stream",
    ))
    assert response["status"] == "QUEUED", video["id"]
    print(video["id"], path.name, "QUEUED", flush=True)
    return video["id"]


def upload(browser, path, visibility, expected, *, timeout):
    video_id = enqueue(browser, path, visibility)
    studio = f"/api/v1/me/videos/{video_id}"

    deadline = monotonic() + timeout
    previous = "QUEUED"
    while monotonic() < deadline:
        current = json.loads(browser.request(studio))
        if current["status"] != previous:
            print(video_id, current["status"], current["failure_code"], flush=True)
            previous = current["status"]
        if current["status"] in {"READY", "FAILED"}:
            assert (current["status"], current["failure_code"]) == expected, current
            return video_id
        sleep(0.25)
    raise AssertionError(f"{video_id} still {previous} after {timeout}s")


class ComposeTrace:
    def __init__(self, project, timeout):
        if not project.startswith("clonetube-e2e-") or not project.removeprefix("clonetube-e2e-").isalnum():
            raise ValueError("Queue tracing requires a disposable clonetube-e2e-* project")
        self.worker = f"{project}-worker-1"
        self.postgres = f"{project}-postgres-1"
        self.timeout = timeout

    def stop(self):
        subprocess.run(["docker", "stop", "--timeout", "0", self.worker], check=True, timeout=15)

    def start(self):
        subprocess.run(["docker", "start", self.worker], check=True, timeout=15)

    def state(self, video_id):
        video_id = UUID(video_id)
        query = (
            "SELECT v.status,j.state,j.attempt FROM public.videos v "
            "JOIN public.video_processing_jobs j ON j.video_id=v.id "
            f"WHERE v.id='{video_id}'"
        )
        row = subprocess.check_output([
            "docker", "exec", self.postgres, "sh", "-c",
            'exec psql -X -v ON_ERROR_STOP=1 -At -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "$1"',
            "sh", query,
        ], timeout=10, text=True).strip()
        video, job, attempt = row.split("|")
        return video, job, int(attempt)

    def wait(self, video_id, expected):
        deadline = monotonic() + self.timeout
        previous = None
        while monotonic() < deadline:
            observed = self.state(video_id)
            if observed != previous:
                print(video_id, *observed, flush=True)
                previous = observed
            if observed == expected:
                return
            if observed[1] in {"DONE", "DEAD"}:
                break
            sleep(0.1)
        raise AssertionError((video_id, "expected", expected, "observed", previous))

    def run(self, owner, path, *, recover=False):
        self.stop()
        video_id = enqueue(owner, path, "PRIVATE")
        self.wait(video_id, ("QUEUED", "WAITING", 0))
        self.start()
        self.wait(video_id, ("PROCESSING", "RUNNING", 1))
        if recover:
            self.stop()
            assert self.state(video_id) == ("PROCESSING", "RUNNING", 1)
            self.start()
            self.wait(video_id, ("QUEUED", "WAITING", 1))
            self.wait(video_id, ("PROCESSING", "RUNNING", 2))
        self.wait(video_id, ("READY", "DONE", 2 if recover else 1))
        studio = json.loads(owner.request(f"/api/v1/me/videos/{video_id}"))
        assert (studio["status"], studio["failure_code"]) == ("READY", None)
        return video_id


def playlist_uris(playlist):
    assert playlist.startswith("#EXTM3U\n"), playlist
    return [line for line in playlist.splitlines() if line and not line.startswith("#")]


def decode(ffmpeg, path, demuxer):
    format_options = ["-pattern_type", "none"] if demuxer == "image2" else []
    subprocess.run([
        ffmpeg, "-hide_banner", "-loglevel", "error", "-xerror", "-nostdin", "-threads", "1",
        "-f", demuxer, *format_options, "-i", str(path), "-map", "0:v:0", "-f", "null", "-",
    ], check=True, timeout=60)


def verify_published(browser, guest, video_id, sizes, ffmpeg, directory, *, private):
    path = f"/api/v1/videos/{video_id}"
    detail = json.loads(browser.request(path))
    assert [(v["width"], v["height"]) for v in detail["variants"]] == sizes, detail
    master = browser.request(path + "/hls/master.m3u8").decode()
    assert detail["master_url"] == path + "/hls/master.m3u8"
    assert detail["thumbnail_url"] == path + "/thumbnail.jpg"
    jpeg = browser.request(detail["thumbnail_url"])
    assert jpeg.startswith(b"\xff\xd8") and jpeg.endswith(b"\xff\xd9")
    (directory / "thumbnail.jpg").write_bytes(jpeg)
    decode(ffmpeg, directory / "thumbnail.jpg", "image2")

    expected_uris = []
    paths = [path, detail["thumbnail_url"], detail["master_url"]]
    timelines = []
    for variant in detail["variants"]:
        label = variant["label"]
        assert label == f'{variant["width"]}x{variant["height"]}'
        assert f"RESOLUTION={label}" in master
        expected_uris.append(f"{label}/index.m3u8")
        prefix = f"{path}/hls/{label}/"
        assert variant["playlist_url"] == prefix + "index.m3u8"
        playlist = browser.request(variant["playlist_url"]).decode()
        assert playlist.splitlines()[-1] == "#EXT-X-ENDLIST"
        paths.append(variant["playlist_url"])
        timelines.append([line for line in playlist.splitlines() if line.startswith("#EXTINF:")])
        segments = playlist_uris(playlist)
        assert segments and segments == [f"{index}.ts" for index in range(len(segments))]
        for name in segments:
            paths.append(prefix + name)
            file = directory / f"{label}-{name}"
            file.write_bytes(browser.request(prefix + name))
            decode(ffmpeg, file, "mpegts")
    assert playlist_uris(master) == expected_uris
    assert all(timeline == timelines[0] for timeline in timelines)
    if len(sizes) > 1:
        assert len(timelines[0]) == 2, timelines
    for url in paths:
        if private:
            assert json.loads(guest.request(url, 404))["code"] == "NOT_FOUND", url
        else:
            guest.request(url)
    print(video_id, "decoded", ",".join(expected_uris), "guest", "404" if private else "200", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("origin", help="Dedicated test installation, e.g. http://localhost:18086")
    parser.add_argument("--ffmpeg", default="ffmpeg")
    parser.add_argument("--timeout", type=float, default=180)
    parser.add_argument("--compose-project", help="Trace PostgreSQL and stop/restart the disposable worker")
    args = parser.parse_args()
    trace = ComposeTrace(args.compose_project, args.timeout) if args.compose_project else None
    owner, guest = Browser(args.origin), Browser(args.origin)
    username, password = "pipeline_" + token_hex(6), token_hex(24)
    owner.post("/api/v1/auth/register", {
        "username": username, "email": username + "@example.test", "password": password,
    }, 201)
    sleep(0.2)  # Nginx limits aggregate registration/login traffic to 10 requests per second.
    owner.post("/api/v1/auth/login", {"identifier": username, "password": password}, 200)

    with TemporaryDirectory(prefix="clonetube-synthetic-") as tmp:
        directory = Path(tmp)
        private = directory / "private.mp4"
        public = directory / "public.mp4"
        unsupported = directory / "unsupported.avi"
        over_limit = directory / "over-limit.mp4"
        corrupt = directory / "corrupt.mp4"
        create_fixture(args.ffmpeg, private, size="800x450", fps=24, duration="7", video_codec="libx264")
        create_fixture(args.ffmpeg, public, size="320x240", fps=24, duration="1", video_codec="libx264")
        create_fixture(args.ffmpeg, unsupported, size="320x240", fps=24, duration="1", video_codec="mpeg4")
        create_fixture(args.ffmpeg, over_limit, size="160x120", fps=121, duration="1", video_codec="libx264")
        corrupt.write_bytes(private.read_bytes()[:128])

        for file, sizes, private_access in [
            (private, [(640, 360), (800, 450)], True),
            (public, [(320, 240)], False),
        ]:
            if trace and private_access:
                video_id = trace.run(owner, file)
            else:
                video_id = upload(owner, file, "PRIVATE" if private_access else "PUBLIC",
                                  ("READY", None), timeout=args.timeout)
            verify_published(owner, guest, video_id, sizes, args.ffmpeg, directory, private=private_access)

        for file, code in [(corrupt, "INVALID_MEDIA"), (unsupported, "INVALID_MEDIA"),
                           (over_limit, "LIMIT_EXCEEDED")]:
            video_id = upload(owner, file, "PUBLIC", ("FAILED", code), timeout=args.timeout)
            if trace:
                trace.wait(video_id, ("FAILED", "DEAD", 1))
            for resource in ("", "/thumbnail.jpg", "/hls/master.m3u8", "/hls/320x240/index.m3u8",
                             "/hls/320x240/0.ts"):
                guest.request(f"/api/v1/videos/{video_id}{resource}", 404)

        if trace:
            recovery = directory / "recovery.mp4"
            create_fixture(args.ffmpeg, recovery, size="1280x720", fps=24, duration="18", video_codec="libx264")
            trace.run(owner, recovery, recover=True)


if __name__ == "__main__":
    main()
