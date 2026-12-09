"""Run against a dedicated CloneTube test installation with a working codec.

Pass its origin and a synthetic MP4. The test creates two accounts and three
video cards through the API. It uses the Python standard library.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
from http.cookiejar import CookieJar
import json
from os import O_CREAT, O_EXCL, O_WRONLY, fdopen, open as open_descriptor
from pathlib import Path
from queue import Queue
import re
from secrets import token_hex
from struct import pack
from subprocess import CalledProcessError, PIPE, Popen, check_output, run
from threading import Barrier, Event, Thread
from time import monotonic, sleep
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPCookieProcessor, HTTPRedirectHandler, Request, build_opener
from uuid import UUID, uuid4
from zlib import compress, crc32


API = "/api/v1"
REACTIONS = {"LIKE", "DISLIKE", None}
PROBLEMS = {
    401: "UNAUTHENTICATED", 403: "FORBIDDEN", 404: "NOT_FOUND",
    409: "CONFLICT", 413: "TOO_LARGE", 415: "UNSUPPORTED_MEDIA_TYPE",
    422: "INVALID_INPUT", 429: "RATE_LIMITED",
}
STUDIO_FIELDS = {
    "id", "channel_id", "title", "description", "visibility", "moderation", "status",
    "failure_code", "created_at", "likes_count", "dislikes_count",
}


class RejectRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Client:
    def __init__(self, origin):
        self.origin = origin
        self.opener = build_opener(HTTPCookieProcessor(CookieJar()), RejectRedirects())
        self.csrf = None

    def request(self, path, *, method="GET", data=None, status=200, content_type=None,
                csrf=True, origin=None):
        assert path.startswith("/") and not path.startswith("//"), path
        headers = {}
        if method != "GET":
            if origin is not False:
                headers["Origin"] = origin or self.origin
            if csrf:
                if self.csrf is None:
                    self.csrf = self.request("/auth/csrf")["csrf_token"]
                headers["X-CSRF-Token"] = self.csrf
        if data is not None:
            if content_type != "application/octet-stream" and not isinstance(data, bytes):
                data = json.dumps(data).encode()
                content_type = content_type or "application/json"
            headers["Content-Type"] = content_type
        route = path if path in {"/openapi.json", "/docs"} else API + path
        request = Request(self.origin + route, data=data, headers=headers, method=method)
        try:
            response = self.opener.open(request, timeout=30)
        except HTTPError as error:
            response = error
        with response:
            expected = (status,) if isinstance(status, int) else status
            assert response.status in expected, (method, path, response.status, expected)
            if route.startswith(API):
                assert response.headers.get("Cache-Control") == "private, no-store", (method, path)
            payload = response.read()
            media_type = response.headers.get_content_type()
            if response.status == 204:
                assert payload == b""
                return None
            if media_type == "application/json":
                decoded = json.loads(payload)
                if response.status in PROBLEMS:
                    assert set(decoded) == {"code", "message"}, (method, path)
                    assert decoded["code"] == PROBLEMS[response.status], (method, path)
                return decoded
            return media_type, payload

    def login(self, username, password):
        me = self.request("/auth/login", method="POST", data={
            "identifier": username, "password": password,
        })
        self.csrf = self.request("/auth/csrf")["csrf_token"]
        assert self.request("/me")["username"] == username
        return me

    def register(self, username):
        password = token_hex(20)
        self.request("/auth/register", method="POST", data={
            "username": username, "email": f"{username}@example.test", "password": password,
        }, status=201)
        # The existing shared Nginx auth bucket accepts one request each 100 ms.
        sleep(0.15)
        self.login(username, password)
        sleep(0.15)
        return password


def upload(client, fixture, title, visibility):
    video = client.request("/me/videos", method="POST", data={
        "title": title, "description": "Синтетическое QA-видео", "visibility": visibility,
    }, status=201)
    assert video["status"] == "UPLOADING"
    if fixture:
        enqueued = client.request(
            f"/me/videos/{video['id']}/source", method="PUT", data=fixture,
            content_type="application/octet-stream", status=202,
        )
        assert enqueued["status"] == "QUEUED"
    return video["id"]


def wait_ready(client, ids, timeout):
    remaining = set(ids)
    deadline = monotonic() + timeout
    while remaining and monotonic() < deadline:
        for video_id in tuple(remaining):
            video = client.request(f"/me/videos/{video_id}")
            assert video["status"] != "FAILED", (video_id, video["failure_code"])
            if video["status"] == "READY":
                remaining.remove(video_id)
        if remaining:
            sleep(0.5)
    assert not remaining, f"Synthetic videos not READY: {remaining}"


def concurrent(operations):
    barrier = Barrier(len(operations))

    def invoke(operation):
        barrier.wait(timeout=10)
        return operation()

    with ThreadPoolExecutor(max_workers=len(operations)) as executor:
        return list(executor.map(invoke, operations))


def check_schema(guest):
    schema = guest.request("/openapi.json")
    assert schema["info"]["version"] == "0.5.0"
    assert guest.request("/docs")[0] == "text/html"
    methods = {"get", "post", "patch", "put", "delete"}
    expected = {
        "/channels/{username}": {"get": "getChannel"},
        "/channels/{username}/subscription": {"put": "subscribe", "delete": "unsubscribe"},
        "/videos/{video_id}/reaction": {"put": "setReaction", "delete": "clearReaction"},
        "/videos/{video_id}/comments": {"get": "listComments", "post": "addComment"},
        "/videos/{video_id}/comments/{comment_id}/replies": {"get": "listReplies", "post": "reply"},
        "/videos/{video_id}/comments/{comment_id}": {"delete": "deleteComment", "patch": "updateComment"},
        "/me/channel": {"patch": "updateChannel"},
        "/me/channel/avatar": {"put": "setAvatar"},
        "/me/channel/banner": {"put": "setBanner"},
        "/channels/{username}/avatar": {"get": "getAvatar"},
        "/channels/{username}/banner": {"get": "getBanner"},
    }
    for path, operations in expected.items():
        observed = {
            verb: spec["operationId"] for verb, spec in schema["paths"][path].items()
            if verb in methods
        }
        assert observed == operations, (path, observed)
    assert set(schema["components"]["schemas"]["Reactions"]["properties"]) == {
        "like_count", "my_reaction",
    }
    print("Swagger 0.5.0 and social operation inventory passed", flush=True)


def check_reactions(owner, viewer, guest, video_id):
    watch = f"/videos/{video_id}"
    reaction = watch + "/reaction"
    detail = guest.request(watch)
    assert detail["my_reaction"] is None and detail["like_count"] == 0
    assert "dislike_count" not in detail
    guest.request(reaction, method="PUT", data={"kind": "LIKE"}, status=401)
    viewer.request(reaction, method="PUT", data={"kind": "LIKE"}, csrf=False, status=403)
    viewer.request(reaction, method="PUT", data={"kind": "LIKE"},
                   origin="https://other.example.test", status=403)
    viewer.request(reaction, method="PUT", data={"kind": "UNKNOWN"}, status=422)
    initial = {"like_count": 1, "my_reaction": "LIKE"}
    assert concurrent([
        lambda: viewer.request(reaction, method="PUT", data={"kind": "LIKE"})
        for _ in range(6)
    ]) == [initial] * 6
    assert viewer.request(watch)["my_reaction"] == "LIKE"
    assert guest.request(watch)["my_reaction"] is None
    assert guest.request(watch)["like_count"] == 1
    assert owner.request(reaction, method="PUT", data={"kind": "LIKE"})["like_count"] == 2
    assert viewer.request(reaction, method="PUT", data={"kind": "DISLIKE"}) == {
        "like_count": 1, "my_reaction": "DISLIKE",
    }
    assert guest.request(watch)["like_count"] == 1
    empty = {"like_count": 1, "my_reaction": None}
    for _ in range(2):
        assert viewer.request(reaction, method="DELETE") == empty
    outcomes = concurrent([
        lambda: viewer.request(reaction, method="PUT", data={"kind": "LIKE"}),
        lambda: viewer.request(reaction, method="PUT", data={"kind": "DISLIKE"}),
        lambda: viewer.request(reaction, method="DELETE"),
    ])
    for expected, actual in zip(("LIKE", "DISLIKE", None), outcomes):
        assert actual == {"my_reaction": expected, "like_count": 1 + (expected == "LIKE")}
    current = viewer.request(watch)
    assert current["my_reaction"] in REACTIONS
    assert current["like_count"] == 1 + (current["my_reaction"] == "LIKE")
    assert viewer.request(reaction, method="DELETE") == empty
    print("Guest, CSRF/Origin, idempotent and concurrent reactions passed", flush=True)


def check_comment_shape(comment, *, video, author, content, root=None, parent=None, depth=0, recipient=None):
    assert set(comment) == {
        "id", "video_id", "author", "content", "root_id", "parent_id", "reply_to_id", "depth", "reply_to_author",
        "created_at", "updated_at", "deleted", "reply_count",
    }
    UUID(comment["id"])
    assert comment["video_id"] == video
    assert (comment["author"], comment["content"], comment["deleted"]) == (author, content, False)
    assert (comment["root_id"], comment["parent_id"], comment["reply_to_id"]) == (root, parent, parent)
    assert (comment["depth"], comment["reply_to_author"]) == (depth, recipient)
    assert datetime.fromisoformat(comment["created_at"]).tzinfo
    assert datetime.fromisoformat(comment["updated_at"]).tzinfo
    assert comment["reply_count"] == 0
    return comment["id"]


def check_comments(owner, viewer, guest, owner_name, viewer_name, public, private):
    watch = f"/videos/{public}"
    comments = watch + "/comments"
    assert guest.request(comments) == {"items": [], "next_cursor": None}
    guest.request(comments, method="POST", data={"content": "guest"}, status=401)
    for invalid in ("  ", "a" * 4001):
        viewer.request(comments, method="POST", data={"content": invalid}, status=422)

    def root(client, path, author, text, video_id):
        return check_comment_shape(
            client.request(path, method="POST", data={"content": text}, status=201),
            video=video_id, author=author, content=text,
        )

    hostile_text = "<b>Текст комментария</b>"
    first = root(owner, comments, owner_name, hostile_text, public)
    second = root(viewer, comments, viewer_name, "Другая ветка", public)
    foreign = root(owner, f"/videos/{private}/comments", owner_name, "Закрытое обсуждение", private)
    first_page = guest.request(comments + "?limit=1")
    assert [item["id"] for item in first_page["items"]] == [second]
    cursor = "?" + urlencode({"limit": 1, "cursor": first_page["next_cursor"]})
    second_page = guest.request(comments + cursor)
    assert [item["id"] for item in second_page["items"]] == [first]
    assert second_page["next_cursor"] is None
    viewer.request(comments + cursor, status=422)

    replies = f"{comments}/{first}/replies"
    for bad_target, status in ((second, 422), (foreign, 404), (str(uuid4()), 404)):
        viewer.request(replies, method="POST", data={
            "content": "Недопустимый ответ", "reply_to_id": bad_target,
        }, status=status)
    response = viewer.request(replies, method="POST", data={
        "content": "Ответ зрителя", "reply_to_id": first,
    }, status=201)
    reply_id = check_comment_shape(response, video=public, author=viewer_name,
                                   content="Ответ зрителя", root=first, parent=first, depth=1, recipient=owner_name)
    response = owner.request(replies, method="POST", data={
        "content": "Ответ автора", "reply_to_id": reply_id,
    }, status=201)
    nested_id = check_comment_shape(response, video=public, author=owner_name,
                                    content="Ответ автора", root=first, parent=reply_id, depth=2, recipient=viewer_name)
    viewer.request(f"{comments}/{reply_id}/replies", method="POST", data={
        "content": "Неверный корень", "reply_to_id": reply_id,
    }, status=422)

    first_replies = guest.request(replies + "?limit=1")
    assert [item["id"] for item in first_replies["items"]] == [reply_id]
    reply_cursor = "?" + urlencode({"limit": 1, "cursor": first_replies["next_cursor"]})
    assert [item["id"] for item in guest.request(replies + reply_cursor)["items"]] == [nested_id]
    guest.request(comments + reply_cursor, status=422)

    viewer.request(f"{comments}/{first}", method="DELETE", status=404)
    owner.request(f"{comments}/{foreign}", method="DELETE", status=404)
    assert guest.request(watch)["comment_count"] == 4
    viewer.request(f"{comments}/{reply_id}", method="DELETE", status=204)
    rows = {item["id"]: item for item in guest.request(replies)["items"]}
    assert set(rows) == {reply_id, nested_id}
    tombstone = rows[reply_id]
    assert (tombstone["deleted"], tombstone["author"], tombstone["content"]) == (True, None, None)
    assert next(item for item in guest.request(comments)["items"] if item["id"] == first)["reply_count"] == 1
    assert guest.request(watch)["comment_count"] == 3
    viewer.request(replies, method="POST", data={"content": "Нет", "reply_to_id": reply_id}, status=404)
    for _ in range(2):
        owner.request(f"{comments}/{first}", method="DELETE", status=204)
    rows = guest.request(comments)["items"]
    assert [item["id"] for item in rows] == [second, first]
    assert rows[-1]["deleted"] and rows[-1]["reply_count"] == 1
    assert [item["id"] for item in guest.request(replies)["items"]] == [reply_id, nested_id]
    viewer.request(f"{comments}/{reply_id}", method="DELETE", status=204)
    assert guest.request(watch)["comment_count"] == 2
    owner.request(f"{comments}/{nested_id}", method="DELETE", status=204)
    assert [item["id"] for item in guest.request(comments)["items"]] == [second]
    guest.request(replies, status=404)
    assert guest.request(watch)["comment_count"] == 1
    print("Discussion, pagination, author/video checks, tombstones and pruning passed", flush=True)


def check_channel(owner, viewer, guest, owner_name, viewer_name, public, private, uploading):
    channel = f"/channels/{owner_name}"
    before = guest.request(channel)
    assert set(before) == {
        "id", "username", "display_name", "description", "avatar_url", "banner_url",
        "subscriber_count", "subscribed",
    }
    assert before["username"] == before["display_name"] == owner_name
    assert before["description"] == ""
    assert before["avatar_url"] is before["banner_url"] is None
    assert before["subscriber_count"] == 0 and before["subscribed"] is False
    selector = "?" + urlencode({"channel_id": before["id"]})
    for client in (owner, viewer, guest):
        listed = {item["id"] for item in client.request("/videos" + selector)["items"]}
        assert public in listed and private not in listed and uploading not in listed

    subscription = channel + "/subscription"
    guest.request(subscription, method="PUT", status=401)
    for method in ("PUT", "DELETE"):
        owner.request(subscription, method=method, status=403)
    assert concurrent([lambda: viewer.request(subscription, method="PUT") for _ in range(6)]) == [
        {"subscribed": True, "subscriber_count": 1},
    ] * 6
    assert viewer.request(channel)["subscribed"] is True
    assert guest.request(channel)["subscribed"] is False
    assert guest.request(channel)["subscriber_count"] == 1
    assert concurrent([lambda: viewer.request(subscription, method="DELETE") for _ in range(6)]) == [
        {"subscribed": False, "subscriber_count": 0},
    ] * 6

    patch = {"display_name": "Лаборатория кадра", "description": "Синтетическое описание канала"}
    guest.request("/me/channel", method="PATCH", data=patch, status=401)
    owner.request("/me/channel", method="PATCH", data=patch, csrf=False, status=403)
    owner.request("/me/channel", method="PATCH", data=patch,
                  origin="https://other.example.test", status=403)
    owner.request("/me/channel", method="PATCH", data={}, status=422)
    viewer.request("/me/channel", method="PATCH", data={**patch, "username": owner_name}, status=422)
    assert guest.request(channel) == before
    observed = viewer.request("/me/channel", method="PATCH", data=patch)
    assert observed["username"] == viewer_name
    assert guest.request(channel) == before
    edited = owner.request("/me/channel", method="PATCH", data=patch)
    assert edited == {**before, **patch}
    assert guest.request(channel) == edited
    print("Channel catalog, subscription concurrency and owner-only editing passed", flush=True)


def png_chunk(kind, data):
    payload = kind + data
    return pack(">I", len(data)) + payload + pack(">I", crc32(payload))


def png(width, height=1, color=b"\x30\x73\xcd", *, animation=False):
    signature = b"\x89PNG\r\n\x1a\n"
    header = png_chunk(b"IHDR", pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
    metadata = png_chunk(b"tEXt", b"Fixture\0SYNTHETIC_METADATA")
    if animation:
        metadata += png_chunk(b"acTL", pack(">II", 1, 0))
        metadata += png_chunk(b"fcTL", pack(">IIIIIHHBB", 0, width, height, 0, 0, 1, 1, 0, 0))
    pixels = png_chunk(b"IDAT", compress((b"\x00" + color * width) * height))
    return signature + header + metadata + pixels + png_chunk(b"IEND", b"")


def check_images(owner, guest, owner_name):
    channel = f"/channels/{owner_name}"
    for kind, limit in (("avatar", 2_000_000), ("banner", 8_000_000)):
        read = channel + "/" + kind
        write = "/me/channel/" + kind
        guest.request(read, status=404)
        sample = png(64, 32)
        guest.request(write, method="PUT", data=sample, content_type="image/png", status=401)
        owner.request(write, method="PUT", data=sample, content_type="image/png", csrf=False, status=403)
        owner.request(write, method="PUT", data=sample, content_type="image/png",
                      origin="https://other.example.test", status=403)
        owner.request(write, method="PUT", data=b"<svg/>", content_type="image/svg+xml", status=415)
        owner.request(write, method="PUT", data=sample, content_type="image/jpeg", status=422)
        owner.request(write, method="PUT", data=sample[:-17], content_type="image/png", status=422)
        owner.request(write, method="PUT", data=png(4097), content_type="image/png", status=422)
        owner.request(write, method="PUT", data=png(8, animation=True), content_type="image/png", status=422)
        owner.request(write, method="PUT", data=b"\0" * (limit + 1), content_type="image/png", status=413)
        response = owner.request(write, method="PUT", data=sample, content_type="image/png")
        assert response[kind + "_url"] == API + read
        mime, jpeg = guest.request(read)
        assert mime == "image/jpeg"
        assert jpeg.startswith(b"\xff\xd8") and jpeg.endswith(b"\xff\xd9")
        assert b"SYNTHETIC_METADATA" not in jpeg
        owner.request(write, method="PUT", data=sample[:-17], content_type="image/png", status=422)
        owner.request(write, method="PUT", data=sample[:-12], content_type="image/png", status=422)
        assert guest.request(read) == (mime, jpeg)
        owner.request(write, method="PUT", data=png(64, 32, b"\xff\xb0\x20"), content_type="image/png")
        assert guest.request(read)[1] != jpeg
        marker = b"SYNTHETIC_JPEG_COMMENT"
        with_metadata = jpeg[:2] + b"\xff\xfe" + pack(">H", len(marker) + 2) + marker + jpeg[2:]
        owner.request(write, method="PUT", data=with_metadata, content_type="image/jpeg")
        assert marker not in guest.request(read)[1]
    print("Image limits, rejection, JPEG normalization and safe replacement passed", flush=True)


def check_private(owner, viewer, guest, private):
    watch = f"/videos/{private}"
    detail = owner.request(watch)
    variant = detail["variants"][0]["playlist_url"].removeprefix(API)
    for visitor in (viewer, guest):
        absent = visitor.request(f"/videos/{uuid4()}", status=404)
        for path in (
            watch, watch + "/comments", watch + f"/comments/{uuid4()}/replies",
            detail["thumbnail_url"].removeprefix(API), detail["master_url"].removeprefix(API),
            variant, variant.rsplit("/", 1)[0] + "/0.ts",
        ):
            assert visitor.request(path, status=404) == absent
    for suffix, method, data in (
        ("/reaction", "PUT", {"kind": "LIKE"}),
        ("/reaction", "DELETE", None),
        ("/comments", "POST", {"content": "Недоступно"}),
        (f"/comments/{uuid4()}", "DELETE", None),
    ):
        viewer.request(watch + suffix, method=method, data=data, status=404)
    print("Private-video metadata, social state and published media denial passed", flush=True)


class PostgresFixture:
    def __init__(self, container, origin=None):
        assert re.fullmatch(r"clonetube-(?:social|video-qa|qa)-[a-z0-9-]+-postgres-1", container), container
        self.project = project = container.removesuffix("-postgres-1")
        labels = check_output([
            "docker", "inspect", "--format", "{{json .Config.Labels}}", container,
        ], text=True, timeout=10)
        labels = json.loads(labels)
        assert labels.get("com.docker.compose.project") == project
        assert labels.get("com.docker.compose.service") == "postgres"
        if origin is not None:
            address = urlsplit(origin)
            binding = check_output(["docker", "port", f"{project}-nginx-1", "8080/tcp"],
                                   text=True, timeout=10).splitlines()
            assert address.scheme == "http" and address.hostname in {"localhost", "127.0.0.1"}, origin
            assert address.port != 8080 and any(
                port.rsplit(":", 1)[-1] == str(address.port) for port in binding
            ), (origin, binding)
        self.command = [
            "docker", "exec", "-i", container, "psql", "-X", "-qAt", "-v", "ON_ERROR_STOP=1",
            "-U", "clonetube_admin", "-d", "clonetube",
        ]

    def query(self, sql):
        return check_output(self.command, input=sql, text=True, timeout=10).strip()

    @contextmanager
    def transaction(self):
        with Popen(self.command, stdin=PIPE, stdout=PIPE, text=True) as process:
            output = Queue()

            def read_lines():
                for line in process.stdout:
                    output.put(line.strip())
                output.put(None)

            Thread(target=read_lines, daemon=True).start()

            def execute(sql):
                process.stdin.write(sql + "\n\\echo qa_transaction_ready\n")
                process.stdin.flush()
                lines = []
                while True:
                    line = output.get(timeout=10)
                    assert line is not None, "PostgreSQL fixture disconnected"
                    if line == "qa_transaction_ready":
                        return lines
                    lines.append(line)

            try:
                yield execute
            finally:
                process.stdin.close()
                process.wait(timeout=10)

    def race_after_lock(self, update, request, before_commit="", while_blocked=None):
        with ThreadPoolExecutor(max_workers=1) as executor:
            with self.transaction() as transaction:
                pid, *_ = transaction("BEGIN; SELECT pg_backend_pid();" + update)
                pid = int(pid)
                result = executor.submit(request)
                deadline = monotonic() + 10
                while monotonic() < deadline:
                    blocked = self.query(
                        "SELECT EXISTS (SELECT 1 FROM pg_stat_activity "
                        f"WHERE usename='clonetube_app' AND {pid} = ANY(pg_blocking_pids(pid)));"
                    )
                    if blocked == "t":
                        break
                    assert not result.done(), "HTTP request finished during the conflicting transaction"
                    sleep(0.1)
                else:
                    raise AssertionError("HTTP request did not wait on the video lock")
                if while_blocked:
                    while_blocked()
                    assert not result.done(), "Blocked request completed before COMMIT"
                transaction(before_commit + "COMMIT;")
            return result.result(timeout=10)


def card_ids(client, path):
    items = client.request(path)["items"]
    assert all("dislike_count" not in card and "dislikes_count" not in card for card in items)
    return {item["id"] for item in items}


def add_related_fixtures(database, first, second, channel_id, viewer_id, staff_name):
    channel_id, viewer_id = UUID(channel_id), UUID(str(viewer_id))
    playlist, report, audit = uuid4(), uuid4(), uuid4()
    database.query(
        "BEGIN;"
        "INSERT INTO public.playlists (id, channel_id, title, visibility) "
        f"VALUES ('{playlist}', '{channel_id}', 'Синтетический плейлист', 'PRIVATE');"
        "INSERT INTO public.playlist_items (playlist_id, video_id, position) "
        f"VALUES ('{playlist}', '{first}', 1), ('{playlist}', '{second}', 2);"
        "INSERT INTO public.reports (id, video_id, reporter_id, reason, description) "
        f"VALUES ('{report}', '{first}', '{viewer_id}', 'OTHER', 'Синтетический текст жалобы');"
        "INSERT INTO public.moderation_actions (id, video_id, actor_id, action, report_id) "
        f"SELECT '{audit}', '{first}', id, 'RESTORE', '{report}' FROM public.users WHERE username='{staff_name}';"
        "COMMIT;"
    )
    return playlist, report, audit


def check_video_management(database, owner, viewer, guest, staff, names, first, second):
    owner_name, viewer_name, staff_name = names
    first, second = str(UUID(first)), str(UUID(second))
    studio, watch = f"/me/videos/{first}", f"/videos/{first}"
    grants = studio + "/grants"
    grant = grants + f"/{viewer_name}"
    shared = "/me/shared-videos"
    empty_page = {"items": [], "next_cursor": None}
    absent = viewer.request(f"/me/videos/{uuid4()}", status=404)
    for method, path, data in (
        ("PATCH", studio, {"title": "forbidden"}), ("DELETE", studio, None),
        ("GET", grants, None), ("PUT", grant, None), ("DELETE", grant, None),
    ):
        assert viewer.request(path, method=method, data=data, status=404) == absent
    guest.request(shared, status=401)
    for method, path, data in (
        ("PATCH", studio, {"title": "forbidden"}), ("DELETE", studio, None),
        ("PUT", grant, None), ("DELETE", grant, None),
    ):
        owner.request(path, method=method, data=data, csrf=False, status=403)
        owner.request(path, method=method, data=data, origin="https://unrelated.example.test", status=403)
    for invalid in ({}, {"title": " "}, {"title": "a" * 121}, {"description": "a" * 5001},
                    {"visibility": "HIDDEN"}, {"description": None}, {"status": "READY"}):
        owner.request(studio, method="PATCH", data=invalid, status=422)

    old = owner.request(studio)
    assert set(old) == STUDIO_FIELDS
    assert (old["likes_count"], old["dislikes_count"]) == (0, 0)
    title = f"Обновлённое видео {first[:8]}"
    description = "Описание для независимой приёмки"
    edited = owner.request(studio, method="PATCH", data={"title": title, "description": description})
    assert edited == old | {"title": title, "description": description}
    channel = "/videos?" + urlencode({"channel_id": old["channel_id"]})
    search = "/videos?" + urlencode({"q": title})
    viewer.request(f"/channels/{owner_name}/subscription", method="PUT")
    for route in ("/videos", search, channel):
        assert first in card_ids(guest, route), route

    owner.request(watch + "/reaction", method="PUT", data={"kind": "LIKE"})
    viewer.request(watch + "/reaction", method="PUT", data={"kind": "DISLIKE"})
    comment = viewer.request(watch + "/comments", method="POST", data={"content": "Сохранить"}, status=201)
    branch = watch + f"/comments/{comment['id']}/replies"
    viewer.request(branch, method="POST", data={"content": "Ответ", "reply_to_id": comment["id"]}, status=201)
    detail = guest.request(watch)
    assert detail["title"] == title and detail["description"] == description and detail["like_count"] == 1
    assert not {"dislike_count", "dislikes_count"}.intersection(detail)
    variant = detail["variants"][0]["playlist_url"].removeprefix(API)
    media = [detail["thumbnail_url"].removeprefix(API), detail["master_url"].removeprefix(API),
             variant, variant.rsplit("/", 1)[0] + "/0.ts"]
    before = {path: owner.request(path) for path in media}
    assert all(len(contents) > 0 for _, contents in before.values())
    pointers = ("SELECT json_build_array(published_token, source_bytes, duration_ms) "
                f"FROM public.videos WHERE id='{first}';")
    original_pointers = database.query(pointers)
    job = f"SELECT row_to_json(j) FROM public.video_processing_jobs j WHERE video_id='{first}';"
    original_job = database.query(job)
    assert owner.request(grants) == empty_page
    owner.request(grant, method="PUT", status=409)
    private = owner.request(studio, method="PATCH", data={"visibility": "PRIVATE"})
    assert private == edited | {"visibility": "PRIVATE", "likes_count": 1, "dislikes_count": 1}
    reactions = json.loads(database.query(
        "SELECT json_build_array(count(*) FILTER (WHERE kind='LIKE'), "
        f"count(*) FILTER (WHERE kind='DISLIKE')) FROM public.video_reactions WHERE video_id='{first}';"
    ))
    assert [private["likes_count"], private["dislikes_count"]] == reactions == [1, 1]
    studio_page = owner.request("/me/videos")["items"]
    assert next(item for item in studio_page if item["id"] == first) == private
    assert next(item for item in studio_page if item["id"] == second)["dislikes_count"] == 0
    assert database.query(pointers) == original_pointers
    assert database.query(job) == original_job
    for route in ("/videos", search, channel):
        assert first not in card_ids(viewer, route), route
    assert owner.request(watch + "/comments")["items"][0]["id"] == comment["id"]
    assert owner.request(branch)["items"][0]["content"] == "Ответ"
    assert {path: owner.request(path) for path in media} == before
    for client in (guest, viewer, staff):
        for path in (watch, watch + "/comments", *media):
            assert client.request(path, status=404) == absent
    database.query(f"UPDATE public.users SET role='ADMIN' WHERE username='{staff_name}';")
    assert staff.request("/me")["role"] == "ADMIN"
    for path in (watch, *media):
        assert staff.request(path, status=404) == absent
    assert viewer.request(shared) == empty_page
    owner.request(grants + f"/{owner_name}", method="PUT", status=409)
    owner.request(grants + "/absent_" + first[:8], method="PUT", status=404)
    owner.request(grants + "/NOT_CANONICAL", method="PUT", status=422)
    assert concurrent([lambda: owner.request(grant, method="PUT", status=204) for _ in range(5)]) == [None] * 5
    info = owner.request(grants)["items"]
    assert len(info) == 1 and set(info[0]) == {"username", "created_at"} and info[0]["username"] == viewer_name
    assert datetime.fromisoformat(info[0]["created_at"]).tzinfo
    assert first in card_ids(viewer, shared)
    assert owner.request(shared) == staff.request(shared) == empty_page
    assert viewer.request(watch)["id"] == first
    assert {path: viewer.request(path) for path in media} == before
    owner.request(studio, method="PATCH", data={"visibility": "PRIVATE"})
    assert owner.request(grants)["items"] == info

    viewer_id = UUID(database.query(f"SELECT id FROM public.users WHERE username='{viewer_name}';"))
    access = f"video_id='{first}' AND user_id='{viewer_id}'"
    assert database.race_after_lock(
        f"SELECT id FROM public.videos WHERE id='{first}' FOR UPDATE;"
        f"DELETE FROM public.video_access_grants WHERE {access};",
        lambda: viewer.request(watch + "/reaction", method="PUT", data={"kind": "LIKE"}, status=404),
    ) == absent
    assert database.query(f"SELECT kind FROM public.video_reactions WHERE {access};") == "DISLIKE"
    owner.request(grant, method="PUT", status=204)
    for _ in range(2):
        owner.request(grant, method="DELETE", status=204)
    for path in (watch, *media):
        assert viewer.request(path, status=404) == absent
    assert viewer.request(shared) == empty_page

    owner.request(grant, method="PUT", status=204)
    staff_grant = grants + f"/{staff_name}"
    owner.request(staff_grant, method="PUT", status=204)
    first_grant = owner.request(grants + "?limit=1")
    other_grant = owner.request(grants + "?" + urlencode({"limit": 1, "cursor": first_grant["next_cursor"]}))
    assert {item["username"] for item in first_grant["items"] + other_grant["items"]} == {viewer_name, staff_name}
    assert other_grant["next_cursor"] is None
    owner.request(studio, method="PATCH", data={"visibility": "PUBLIC"})
    assert owner.request(grants) == empty_page and first in card_ids(guest, search)
    assert database.query(f"SELECT count(*) FROM public.video_access_grants WHERE video_id='{first}';") == "0"
    owner.request(studio, method="PATCH", data={"visibility": "PRIVATE"})
    assert owner.request(grants) == empty_page
    owner.request(grant, method="PUT", status=204)
    database.query(f"UPDATE public.videos SET moderation='HIDDEN' WHERE id='{first}';")
    assert viewer.request(shared) == empty_page
    for client in (guest, owner, viewer, staff):
        for path in (watch, *media):
            assert client.request(path, status=404) == absent
    for visibility in ("PUBLIC", "PRIVATE"):
        updated = owner.request(studio, method="PATCH", data={"visibility": visibility})
        assert updated["visibility"] == visibility and updated["moderation"] == "HIDDEN"
        assert first not in card_ids(guest, search)
    database.query(f"UPDATE public.videos SET moderation='VISIBLE' WHERE id='{first}';")
    owner.request(grant, method="PUT", status=204)
    assert first in card_ids(viewer, shared)
    sibling = f"/me/videos/{second}"
    owner.request(sibling, method="PATCH", data={"visibility": "PRIVATE"})
    owner.request(sibling + f"/grants/{viewer_name}", method="PUT", status=204)
    first_shared = viewer.request(shared + "?limit=1")
    other_shared = viewer.request(shared + "?" + urlencode({"limit": 1, "cursor": first_shared["next_cursor"]}))
    assert {item["id"] for item in first_shared["items"] + other_shared["items"]} == {first, second}
    assert other_shared["next_cursor"] is None
    owner.request(sibling, method="PATCH", data={"visibility": "PUBLIC"})
    print("Real HTTP and PostgreSQL metadata, moderation, visibility, grants, statistics and ACL lock race passed", flush=True)

    relationships = add_related_fixtures(database, first, second, old["channel_id"], viewer_id, staff_name)
    assert concurrent([lambda: owner.request(studio, method="DELETE", status=204) for _ in range(3)]) == [None] * 3
    tombstone = json.loads(database.query(
        "SELECT json_build_object('status', status, 'deleted_at', deleted_at, 'title', title, "
        "'description', description, 'source_bytes', source_bytes, 'published_token', published_token, "
        "'upload_token', upload_token, 'duration_ms', duration_ms, 'failure_code', failure_code, "
        f"'upload_expires_at', upload_expires_at) FROM public.videos WHERE id='{first}';"
    ))
    assert tombstone["status"] == "DELETED" and datetime.fromisoformat(tombstone["deleted_at"]).tzinfo
    assert tombstone["title"] and tombstone["title"] != title and tombstone["description"] == ""
    assert all(tombstone[key] is None for key in (
        "source_bytes", "published_token", "upload_token", "duration_ms", "failure_code", "upload_expires_at",
    ))
    owner.request(studio, method="DELETE", status=204)
    assert database.query(f"SELECT deleted_at = '{tombstone['deleted_at']}'::timestamptz FROM public.videos WHERE id='{first}';") == "t"
    assert viewer.request(studio, method="DELETE", status=404) == absent
    assert viewer.request(f"/me/videos/{uuid4()}", method="DELETE", status=404) == absent
    assert first not in {item["id"] for item in owner.request("/me/videos")["items"]}
    assert first not in card_ids(viewer, shared)
    for client in (guest, owner, viewer, staff):
        for path in (watch, watch + "/comments", branch, *media):
            assert client.request(path, status=404) == absent
    for method, path, data in (
        ("GET", studio, None), ("PATCH", studio, {"title": "resurrection"}),
        ("GET", grants, None), ("PUT", grant, None), ("DELETE", grant, None),
        ("PUT", watch + "/reaction", {"kind": "LIKE"}),
        ("POST", watch + "/comments", {"content": "resurrection"}),
    ):
        assert owner.request(path, method=method, data=data, status=404) == absent
    assert guest.request(f"/videos/{second}")["id"] == second
    print(f"READY DELETE, tombstone idempotence, old media URLs and unrelated {second} passed", flush=True)
    return relationships


def check_delete_incomplete(database, owner, fixture):
    untouched = UUID(upload(owner, None, "Удаление слота до передачи", "PUBLIC"))
    studio = f"/me/videos/{untouched}"
    owner.request(studio, method="DELETE", status=204)
    owner.request(studio + "/source", method="PUT", status=404, data=fixture,
                  content_type="application/octet-stream")
    assert database.query(f"SELECT status FROM public.videos WHERE id='{untouched}';") == "DELETED"

    transferring = UUID(upload(owner, None, "Удаление во время передачи", "PUBLIC"))
    studio = f"/me/videos/{transferring}"
    release_body = Event()

    def body():
        yield fixture[:4096]
        assert release_body.wait(20), "No DELETE commit during PUT"
        yield fixture[4096:]

    with ThreadPoolExecutor(max_workers=1) as executor:
        pending = executor.submit(owner.request, studio + "/source", method="PUT", data=body(),
                                  content_type="application/octet-stream", status=404)
        try:
            deadline = monotonic() + 10
            while monotonic() < deadline:
                reserved = database.query(
                    f"SELECT upload_token IS NOT NULL FROM public.videos WHERE id='{transferring}';"
                )
                if reserved == "t":
                    break
                assert not pending.done(), pending.result() if pending.done() else None
                sleep(0.1)
            else:
                raise AssertionError("PUT did not reserve the source slot before DELETE")
            owner.request(studio, method="DELETE", status=204)
        finally:
            release_body.set()
        assert pending.result(timeout=15)["code"] == "NOT_FOUND"
    owner.request(studio, status=404)
    assert database.query(f"SELECT count(*) FROM public.video_processing_jobs WHERE video_id='{transferring}';") == "0"

    queued = UUID(upload(owner, None, "Удаление с появляющимся заданием", "PUBLIC"))
    studio = f"/me/videos/{queued}"
    assert database.race_after_lock(
        f"SELECT id FROM public.videos WHERE id='{queued}' FOR UPDATE;",
        lambda: owner.request(studio, method="DELETE", status=204),
        f"UPDATE public.videos SET status='QUEUED', source_bytes=1, upload_expires_at=NULL WHERE id='{queued}';"
        "INSERT INTO public.video_processing_jobs (video_id, state, available_at) "
        f"VALUES ('{queued}', 'WAITING', now() + interval '1 hour');",
    ) is None
    assert database.query(f"SELECT status FROM public.videos WHERE id='{queued}';") == "DELETED"
    assert database.query(f"SELECT count(*) FROM public.video_processing_jobs WHERE video_id='{queued}';") == "0"

    failed = UUID(upload(owner, None, "Удаление после ошибки передачи", "PUBLIC"))
    studio = f"/me/videos/{failed}"
    owner.request(studio + "/source", method="PUT", status=422, data=b"", content_type="application/octet-stream")
    assert owner.request(studio)["status"] == "FAILED"
    owner.request(studio, method="DELETE", status=204)
    assert database.query(f"SELECT status FROM public.videos WHERE id='{failed}';") == "DELETED"
    print("DELETE during incomplete source transfer, new PostgreSQL job and FAILED state passed", flush=True)


def management_acceptance(args, fixture):
    origin = args.origin.rstrip("/")
    database = PostgresFixture(args.postgres_container, origin)
    guest, owner, viewer, staff = (Client(origin) for _ in range(4))
    check_schema(guest)
    check_output(["docker", "exec", f"{database.project}-nginx-1",
                  "sh", "/usr/local/bin/nginx-healthcheck"], timeout=10)
    schema = guest.request("/openapi.json")
    verbs = {"get", "post", "patch", "put", "delete"}
    assert len(schema["paths"]) == 43
    assert sum(len(verbs & set(item)) for item in schema["paths"].values()) == 56
    assert len(schema["components"]["schemas"]) == 50
    assert set(schema["components"]["schemas"]["StudioVideo"]["required"]) == STUDIO_FIELDS
    tag = token_hex(5)
    names = [f"qa_{actor}_{tag}" for actor in ("owner", "viewer", "staff")]
    for client, name in zip((owner, viewer, staff), names):
        client.register(name)
    database.query(f"UPDATE public.users SET role='MODERATOR' WHERE username='{names[-1]}';")
    assert staff.request("/me")["role"] == "MODERATOR"
    videos = []
    for title in (f"Видео для проверки {tag}", f"Неизменное видео {tag}"):
        video = upload(owner, fixture, title, "PUBLIC")
        if args.worker_fixture_container and not args.use_codec:
            run_worker_fixture(database, args.worker_fixture_container, "publish", video)
        videos.append(video)
    first, second = videos
    wait_ready(owner, (first, second), args.ready_timeout)
    relationships = check_video_management(database, owner, viewer, guest, staff, names, first, second)
    check_delete_incomplete(database, owner, fixture)
    if args.worker_fixture_container:
        worker = database.project + "-worker-1"
        if args.use_codec:
            run(["docker", "stop", worker], check=True, capture_output=True, timeout=35)
        try:
            check_worker_cleanup(database, args.worker_fixture_container, owner, fixture, first, second, relationships)
        finally:
            if args.use_codec:
                run(["docker", "start", worker], check=True, capture_output=True, timeout=30)


def run_worker_fixture(database, container, action, video, *parameters):
    assert container == database.project + "-qa-worker", container
    script = Path(__file__).with_name("video_worker.fixture.py").read_text()
    return check_output(["docker", "exec", "-i", container, "python", "-", action, str(UUID(str(video))),
                         *map(str, parameters)], input=script, text=True, timeout=40).strip()


def check_worker_cleanup(database, container, owner, fixture, first, second, relationships):
    playlist, report, audit = relationships
    processing = upload(owner, fixture, "Удаление во время обработки", "PUBLIC")
    studio = f"/me/videos/{processing}"
    claim = run_worker_fixture(database, container, "claim", processing)
    assert owner.request(studio)["status"] == "PROCESSING"
    owner.request(studio, method="DELETE", status=204)
    run_worker_fixture(database, container, "late", processing, claim)
    assert database.query(f"SELECT count(*) FROM public.video_processing_jobs WHERE video_id='{processing}';") == "0"
    owner.request(studio, status=404)
    print("Real worker claim, DELETE during PROCESSING, and rejected stale publication passed", flush=True)

    report_query = ("SELECT row_to_json(r) FROM (SELECT id, video_id, reporter_id, reason, status, created_at, "
                    f"reviewed_at, reviewed_by FROM public.reports WHERE id='{report}') AS r;")
    report_before = database.query(report_query)
    audit_query = f"SELECT row_to_json(a) FROM public.moderation_actions a WHERE id='{audit}';"
    audit_before = database.query(audit_query)
    assert report_before and audit_before
    for action in ("fresh", "locked", "partial", "retry"):
        print(run_worker_fixture(database, container, action, first, second, processing), flush=True)
    for table in ("video_access_grants", "video_processing_jobs", "video_variants", "comments",
                  "video_reactions", "playlist_items"):
        assert database.query(f"SELECT count(*) FROM public.{table} WHERE video_id='{first}';") == "0", table
    assert database.query(report_query) == report_before and database.query(audit_query) == audit_before
    assert database.query(f"SELECT description IS NULL FROM public.reports WHERE id='{report}';") == "t"
    assert database.query(f"SELECT position FROM public.playlist_items WHERE playlist_id='{playlist}' "
                          f"AND video_id='{second}';") == "2"
    assert database.query("SELECT count(*) FROM public.videos WHERE status='DELETED' AND "
                          f"metadata_purged_at >= deleted_at AND id IN ('{first}', '{processing}');") == "2"
    run_worker_fixture(database, container, "late-object", first)
    print(run_worker_fixture(database, container, "retry", first, second, processing), flush=True)
    owner.request(f"/me/videos/{first}", method="DELETE", status=204)
    assert owner.request(f"/videos/{second}")["id"] == second
    print("Real MinIO age guard, partial delete, retry, late objects, unrelated video, SQL purge and retained audit passed", flush=True)


def seed_browser_state(args, fixture):
    origin = args.origin.rstrip("/")
    database = PostgresFixture(args.postgres_container, origin)
    owner, viewer = Client(origin), Client(origin)
    tag = token_hex(5)
    credentials = {}
    for role, client in (("owner", owner), ("viewer", viewer)):
        username = f"qa_{role}_{tag}"
        credentials[role] = {"username": username, "password": client.register(username)}
    title = "Браузерная проверка " + tag
    pending = "Ожидает файл " + tag
    video_id = upload(owner, fixture, title, "PUBLIC")
    if args.worker_fixture_container and not args.use_codec:
        run_worker_fixture(database, args.worker_fixture_container, "publish", video_id)
    wait_ready(owner, (video_id,), args.ready_timeout)
    upload(owner, None, pending, "PUBLIC")
    owner.request(f"/videos/{video_id}/reaction", method="PUT", data={"kind": "LIKE"})
    viewer.request(f"/videos/{video_id}/reaction", method="PUT", data={"kind": "DISLIKE"})
    with fdopen(open_descriptor(args.seed_browser_state, O_CREAT | O_EXCL | O_WRONLY, 0o600), "w") as state:
        json.dump({"origin": origin, "credentials": credentials, "id": video_id, "title": title, "pending": pending}, state)
    print("Prepared isolated browser test data with two accounts, READY and UPLOADING", flush=True)


def check_grant_logging(args):
    origin = args.origin.rstrip("/")
    database = PostgresFixture(args.postgres_container, origin)
    state = json.loads(args.check_grant_logging.read_text())
    assert state["origin"] == origin
    credentials = state["credentials"]
    owner = Client(origin)
    owner.login(**credentials["owner"])
    username = credentials["viewer"]["username"]
    pending, = [video for video in owner.request("/me/videos")["items"] if video["title"] == state["pending"]]
    watched = UUID(pending["id"])
    prefix = f"/me/videos/{watched}/grants"
    studio = f"/me/videos/{watched}"
    owner.request(studio, method="PATCH", data={"visibility": "PRIVATE"})
    try:
        started = datetime.now(timezone.utc).isoformat()
        owner.request(prefix, status=200)
        for method in ("PUT", "DELETE"):
            owner.request(f"{prefix}/{username}", method=method, status=204)
    finally:
        owner.request(studio, method="PATCH", data={"visibility": pending["visibility"]})
    output = run(["docker", "logs", "--since", started, f"{database.project}-nginx-1"],
                 check=True, capture_output=True, text=True, timeout=10)
    log = output.stdout + output.stderr
    assert str(watched) not in log and username not in log, "Identifying grant path appears in Nginx logs"
    template = "/api/v1/me/videos/{video_id}/grants"
    for method, path, status in (("GET", template, 200), ("PUT", template + "/{username}", 204),
                                 ("DELETE", template + "/{username}", 204)):
        assert f'"{method} {path}" {status} ' in log, (method, status)
    print("Nginx logs three real grant requests with route templates and without fixture identifiers", flush=True)


def check_delete_read_and_gc_restart(args, fixture):
    origin = args.origin.rstrip("/")
    database = PostgresFixture(args.postgres_container, origin)
    owner, guest = Client(origin), Client(origin)
    tag = token_hex(5)
    owner.register(f"qa_restart_{tag}")
    target, sibling = (upload(owner, fixture, f"{title} {tag}", "PUBLIC")
                       for title in ("Гонка чтения", "Соседнее видео"))
    wait_ready(owner, (target, sibling), args.ready_timeout)
    watch = guest.request(f"/videos/{target}")
    variant = watch["variants"][0]["playlist_url"].removeprefix(API)
    routes = (watch["master_url"].removeprefix(API), variant, variant.rsplit("/", 1)[0] + "/0.ts")
    bytes_before = [guest.request(route) for route in routes]
    assert all(body for _, body in bytes_before)
    worker = f"{database.project}-worker-1"
    run(["docker", "stop", worker], check=True, capture_output=True, timeout=35)
    try:
        def read_before_commit():
            observed = concurrent([lambda path=path: guest.request(path) for path in routes])
            assert observed == bytes_before

        assert database.race_after_lock(
            f"SELECT id FROM public.videos WHERE id='{UUID(target)}' FOR UPDATE;",
            lambda: owner.request(f"/me/videos/{target}", method="DELETE", status=204),
            while_blocked=read_before_commit,
        ) is None
        assert all(problem["code"] == "NOT_FOUND" for problem in concurrent([
            lambda path=path: guest.request(path, status=404) for path in routes
        ]))
        print("HLS master, variant and segment returned the original bytes while DELETE waited on PostgreSQL; new GETs returned 404 after COMMIT", flush=True)

        marker_sql = f"SELECT metadata_purged_at FROM public.videos WHERE id='{UUID(target)}';"
        assert not database.query(marker_sql)
        container = args.worker_fixture_container
        before = json.loads(run_worker_fixture(database, container, "inspect", target, sibling, target))
        try:
            run_worker_fixture(database, container, "crash", target, sibling, target)
        except CalledProcessError as error:
            assert error.returncode == 73, error
        else:
            raise AssertionError("The first GC process did not exit after deleting one object")
        interruption = json.loads(run_worker_fixture(database, container, "inspect", target, sibling, target))
        assert interruption["remaining"] == before["remaining"] - 1
        assert interruption["unrelated"] == before["unrelated"]
        marker = database.query(marker_sql)
        assert marker and datetime.fromisoformat(marker).tzinfo
        after = json.loads(run_worker_fixture(database, container, "retry", target, sibling, target))
        assert after["remaining"] == 0 and after["unrelated"] == before["unrelated"]
        assert database.query(marker_sql) == marker
        assert guest.request(f"/videos/{sibling}")["id"] == sibling
        print(f"GC process exit 73 after first S3 delete, {before['remaining']} → {interruption['remaining']} → 0; "
              f"SQL marker persisted and {after['unrelated']} unrelated objects remained", flush=True)
    finally:
        run(["docker", "start", worker], check=True, capture_output=True, timeout=30)


def check_video_access_races(database, owner, viewer, guest, viewer_name, private, public):
    # Moderation HTTP stays outside this iteration. Use explicit SQL under
    # the documented locks to make both races deterministic.
    private, public = UUID(private), UUID(public)
    assert re.fullmatch(r"qa_viewer_[a-f0-9]{10}", viewer_name)
    viewer_id = UUID(database.query(f"SELECT id FROM public.users WHERE username='{viewer_name}';"))
    access = f"video_id='{private}' AND user_id='{viewer_id}'"
    reaction = f"/videos/{private}/reaction"
    database.query(
        "BEGIN;"
        f"SELECT id FROM public.videos WHERE id='{private}' FOR UPDATE;"
        f"INSERT INTO public.video_access_grants (video_id, user_id) VALUES ('{private}', '{viewer_id}');"
        "COMMIT;"
    )
    assert viewer.request(reaction, method="PUT", data={"kind": "LIKE"})["my_reaction"] == "LIKE"
    denial = database.race_after_lock(
        f"SELECT id FROM public.videos WHERE id='{private}' FOR UPDATE;"
        f"DELETE FROM public.video_access_grants WHERE {access};",
        lambda: viewer.request(reaction, method="PUT", data={"kind": "DISLIKE"}, status=404),
    )
    assert denial["code"] == "NOT_FOUND"
    assert database.query(f"SELECT kind FROM public.video_reactions WHERE {access};") == "LIKE"
    check_private(owner, viewer, guest, private)

    forbidden_comment = "Комментарий во время скрытия"
    watch = f"/videos/{public}"
    previously_visible = guest.request(watch)
    denial = database.race_after_lock(
        f"SELECT id FROM public.videos WHERE id='{public}' FOR UPDATE;"
        f"UPDATE public.videos SET moderation='HIDDEN' WHERE id='{public}';",
        lambda: viewer.request(watch + "/comments", method="POST",
                               data={"content": forbidden_comment}, status=404),
    )
    assert denial["code"] == "NOT_FOUND"
    assert database.query(
        f"SELECT count(*) FROM public.comments WHERE video_id='{public}' AND content='{forbidden_comment}';"
    ) == "0"
    channel = owner.request("/me")["channel_id"]
    for client in (guest, owner, viewer):
        assert str(public) not in {item["id"] for item in client.request("/videos")["items"]}
        selected = client.request("/videos?" + urlencode({"channel_id": channel}))
        assert all(UUID(item["id"]) != public for item in selected["items"])
        client.request(watch, status=404)
        client.request(watch + "/comments", status=404)
        for url in (previously_visible["thumbnail_url"], previously_visible["master_url"]):
            client.request(url.removeprefix(API), status=404)
    viewer.request(watch + "/reaction", method="DELETE", status=404)
    print("Verified PostgreSQL lock waits, post-revoke denial and hiding without writes or discovery", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("origin", help="Origin of the dedicated test installation")
    parser.add_argument("fixture", type=Path, help="Synthetic MP4")
    parser.add_argument("--ready-timeout", type=int, default=180)
    parser.add_argument("--postgres-container", help="Run lock races in the dedicated QA PostgreSQL container")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--video-management", action="store_true", help="Run the independent video 0.3.0 acceptance scenario")
    parser.add_argument("--worker-fixture-container", help="Use the dedicated QA worker fixture when the codec is unavailable")
    parser.add_argument("--use-codec", action="store_true", help="Use the real codec for READY and pause it only for the controlled GC scenario")
    mode.add_argument("--seed-browser-state", type=Path, help="Prepare isolated browser data and write one temporary state file")
    mode.add_argument("--check-grant-logging", type=Path, help="Verify Nginx grant log redaction using isolated browser data")
    mode.add_argument("--check-delete-restart", action="store_true", help="Check concurrent media reads and abrupt GC restart")
    args = parser.parse_args()
    fixture = args.fixture.read_bytes()
    if args.video_management or args.seed_browser_state or args.check_grant_logging or args.check_delete_restart:
        if not args.postgres_container:
            parser.error("management and browser seed require --postgres-container")
        if args.video_management:
            management_acceptance(args, fixture)
        if args.seed_browser_state:
            seed_browser_state(args, fixture)
        if args.check_grant_logging:
            check_grant_logging(args)
        if args.check_delete_restart:
            if not args.worker_fixture_container:
                parser.error("--check-delete-restart requires --worker-fixture-container")
            check_delete_read_and_gc_restart(args, fixture)
        return
    database = PostgresFixture(args.postgres_container) if args.postgres_container else None
    tag = token_hex(5)
    guest, owner, viewer = (Client(args.origin.rstrip("/")) for _ in range(3))
    check_schema(guest)
    owner_name, viewer_name = f"qa_owner_{tag}", f"qa_viewer_{tag}"
    owner.register(owner_name)
    viewer.register(viewer_name)
    public = upload(owner, fixture, "Проверка экспозиции", "PUBLIC")
    private = upload(owner, fixture, "Закрытая проверка", "PRIVATE")
    uploading = upload(owner, None, "Незавершённая проверка", "PUBLIC")
    wait_ready(owner, (public, private), args.ready_timeout)
    check_reactions(owner, viewer, guest, public)
    check_comments(owner, viewer, guest, owner_name, viewer_name, public, private)
    check_channel(owner, viewer, guest, owner_name, viewer_name, public, private, uploading)
    check_images(owner, guest, owner_name)
    check_private(owner, viewer, guest, private)
    if database:
        check_video_access_races(database, owner, viewer, guest, viewer_name, private, public)


if __name__ == "__main__":
    main()
