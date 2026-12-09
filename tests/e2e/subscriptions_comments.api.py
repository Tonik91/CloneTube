"""Independent HTTP acceptance on a disposable CloneTube Compose project.

The runner requires an isolated postgres container and its own loopback Nginx
port. It seeds catalog metadata directly, so no codec or worker is needed.
"""

import argparse
from datetime import datetime
import json
from os import O_CREAT, O_EXCL, O_WRONLY, fdopen, open as open_descriptor
from pathlib import Path
from runpy import run_path
from time import sleep
from urllib.parse import urlencode
from uuid import UUID, uuid4

social = run_path(str(Path(__file__).with_name("social.api.py")))
Client = social["Client"]
PostgresFixture = social["PostgresFixture"]
concurrent = social["concurrent"]

CHANNELS = "/me/subscriptions"
FEED = CHANNELS + "/videos"


def page(client, path, *, status=200, **query):
    return client.request(path + "?" + urlencode(query), status=status)


def ids(page_body):
    return [item["id"] for item in page_body["items"]]


def channel_names(page_body):
    return [item["channel"]["username"] for item in page_body["items"]]


def seed_videos(database, channel, titles, *, visibility="PUBLIC", moderation="VISIBLE", status="READY",
                created="2020-01-02T00:00:00Z"):
    assert status in {"READY", "QUEUED", "DELETED"}
    assert visibility in {"PRIVATE", "PUBLIC"} and moderation in {"HIDDEN", "VISIBLE"}
    channel = UUID(channel)
    video_ids = [str(uuid4()) for _ in titles]
    ready = status == "READY"
    expiry = "'2020-02-01T00:00:00Z'" if status == "DELETED" else "NULL"
    rows = []
    for video_id, title in zip(video_ids, titles):
        title = title.replace("'", "''")
        rows.append(
            f"('{video_id}', '{channel}', '{title}', '{visibility}', '{moderation}', '{status}', "
            f"'{created}', {100 if status != 'DELETED' else 'NULL'}, "
            f"{'gen_random_uuid()' if ready else 'NULL'}, {4000 if ready else 'NULL'}, {expiry})"
        )
    sql = (
        "INSERT INTO public.videos "
        "(id, channel_id, title, visibility, moderation, status, created_at, source_bytes, "
        "published_token, duration_ms, deleted_at) VALUES " + ", ".join(rows) + ";"
    )
    if ready:
        values = ", ".join(f"('{video_id}', '320x240', 320, 240, 100000, 1)" for video_id in video_ids)
        sql += "INSERT INTO public.video_variants VALUES " + values + ";"
    database.query("BEGIN;" + sql + "COMMIT;")
    return video_ids


def subscriptions(client, name, method):
    return client.request(f"/channels/{name}/subscription", method=method)


def check_schema(guest):
    schema = guest.request("/openapi.json")
    assert schema["info"]["version"] == "0.5.0"
    assert guest.request("/docs")[0] == "text/html"
    paths = schema["paths"]
    assert paths[CHANNELS]["get"]["operationId"] == "listSubscriptions"
    assert paths[FEED]["get"]["operationId"] == "listSubscriptionVideos"
    comment = "/videos/{video_id}/comments/{comment_id}"
    assert paths[comment]["patch"]["operationId"] == "updateComment"
    print("Swagger publishes the three operationIds in OpenAPI 0.5.0", flush=True)


def check_subscriptions(database, guest, owner, viewer, other, names, videos, owner_channel, empty_channel, unrelated):
    for path, upper in [(CHANNELS, 20), (FEED, 50)]:
        guest.request(path, status=401)
        assert viewer.request(path) == {"items": [], "next_cursor": None}
        for params in [{"limit": 0}, {"limit": upper + 1}, {"cursor": ""}, {"cursor": "broken"}]:
            page(viewer, path, status=422, **params)

    assert subscriptions(other, names["viewer"], "PUT")["subscribed"]
    for name in (names["owner"], names["other"]):
        assert subscriptions(viewer, name, "PUT")["subscribed"]
    viewer_id = UUID(viewer.request("/me")["id"])
    database.query(
        "UPDATE public.subscriptions SET created_at='2020-01-01T00:00:00Z' "
        f"WHERE subscriber_id='{viewer_id}';"
    )
    expected_channels = [name for _, name in sorted(
        [(owner_channel, names["owner"]), (empty_channel, names["other"])], reverse=True,
    )]
    all_channels = viewer.request(CHANNELS)
    assert set(all_channels) == {"items", "next_cursor"} and all_channels["next_cursor"] is None
    assert channel_names(all_channels) == expected_channels
    assert all(item["channel"]["subscribed"] is True for item in all_channels["items"])
    assert channel_names(owner.request(CHANNELS)) == []
    assert channel_names(other.request(CHANNELS)) == [names["viewer"]]
    assert ids(other.request(FEED)) == [unrelated]

    first_channel = page(viewer, CHANNELS, limit=1)
    assert channel_names(first_channel) == expected_channels[:1]
    next_channel = first_channel["next_cursor"]
    assert next_channel
    second_channel = page(viewer, CHANNELS, cursor=next_channel, limit=1)
    assert channel_names(second_channel) == expected_channels[1:] and second_channel["next_cursor"] is None
    page(other, CHANNELS, cursor=next_channel, status=422)
    page(viewer, FEED, cursor=next_channel, status=422)

    by_name = {item["channel"]["username"]: item for item in all_channels["items"]}
    assert all(set(item) == {"channel", "videos"} for item in by_name.values())
    assert by_name[names["other"]]["videos"] == {"items": [], "next_cursor": None}
    nested = by_name[names["owner"]]["videos"]
    assert ids(nested) == videos[:8]
    assert nested["next_cursor"]
    continuation = page(viewer, "/videos", cursor=nested["next_cursor"], channel_id=owner_channel)
    assert ids(continuation) == videos[8:] and continuation["next_cursor"] is None
    page(other, "/videos", cursor=nested["next_cursor"], channel_id=owner_channel, status=422)
    page(viewer, "/videos", cursor=nested["next_cursor"], channel_id=empty_channel, status=422)

    all_videos = viewer.request(FEED)
    assert ids(all_videos) == videos and all_videos["next_cursor"] is None
    card_fields = {"id", "channel_id", "channel_name", "title", "visibility", "duration_ms", "views_count",
                   "thumbnail_url", "created_at", "channel_username"}
    for card in all_videos["items"]:
        assert set(card) == card_fields
        assert card["visibility"] == "PUBLIC" and card["channel_id"] == owner_channel
    first_video = page(viewer, FEED, limit=3)
    assert ids(first_video) == videos[:3] and first_video["next_cursor"]
    cursor = first_video["next_cursor"]
    assert ids(page(viewer, FEED, limit=3, cursor=cursor)) == videos[3:6]
    page(other, FEED, cursor=cursor, status=422)
    page(viewer, CHANNELS, cursor=cursor, status=422)
    page(viewer, "/videos", cursor=cursor, status=422)
    assert unrelated in ids(guest.request("/videos"))
    assert not subscriptions(viewer, names["owner"], "DELETE")["subscribed"]
    assert channel_names(viewer.request(CHANNELS)) == [names["other"]]
    assert ids(viewer.request(FEED)) == []
    assert page(viewer, FEED, cursor=cursor) == {"items": [], "next_cursor": None}
    assert subscriptions(viewer, names["owner"], "PUT")["subscribed"]
    assert ids(viewer.request(FEED)) == videos
    assert subscriptions(other, names["owner"], "PUT")["subscribed"]
    merged = page(other, FEED, limit=5)
    expected_merged = [unrelated, *videos]
    assert ids(merged) == expected_merged[:5] and merged["next_cursor"]
    assert ids(page(other, FEED, cursor=merged["next_cursor"], limit=10)) == expected_merged[5:]
    assert not subscriptions(other, names["owner"], "DELETE")["subscribed"]
    assert ids(other.request(FEED)) == [unrelated]
    print("Subscriptions: viewer, empty channel, exact DTO, all visibility filters, old content, "
          "merged nonempty channels, ordering, page boundaries, cursor scopes and live unsubscribe passed", flush=True)


def check_query_counts(database, viewer):
    database.query("CREATE EXTENSION IF NOT EXISTS pg_stat_statements;")
    sql = (
        "SELECT coalesce(sum(calls), 0) FROM pg_stat_statements "
        "WHERE userid = (SELECT oid FROM pg_roles WHERE rolname='clonetube_app') "
        "AND dbid = (SELECT oid FROM pg_database WHERE datname=current_database()) "
        "AND ltrim(query) ~* '^(WITH|SELECT)[[:space:]]' "
        # Ignore only the API readiness probes and periodic upload-slot sweep.
        "AND regexp_replace(ltrim(query), '[[:space:]]+', ' ', 'g') NOT LIKE ALL (ARRAY["
        "'SELECT pg_catalog.pg_class.relname FROM pg_catalog.pg_class JOIN pg_catalog.pg_namespace %',"
        "'SELECT public.alembic_version.version_num FROM public.alembic_version%',"
        "'WITH expired AS ( SELECT id FROM public.videos WHERE status = %upload_expires_at <= statement_timestamp()%'"
        "]);"
    )
    for path in (CHANNELS, FEED):
        observed = []
        for limit in (1, 10):
            before = int(database.query(sql))
            payload = page(viewer, path, limit=limit)
            observed.append(int(database.query(sql)) - before)
            assert len(payload["items"]) == (1 if limit == 1 else (2 if path == CHANNELS else 10))
        assert observed[0] == observed[1] and 1 <= observed[0] <= 4, (path, observed)
        print(f"PostgreSQL pg_stat_statements {path}: {observed[0]} queries for limit 1 and 10",
              flush=True)


def post_comment(client, path, content, target=None, *, status=201):
    payload = {"content": content}
    if target is not None:
        payload["reply_to_id"] = target
    return client.request(path, method="POST", data=payload, status=status)


def patch_comment(client, path, content, **kwargs):
    return client.request(path, method="PATCH", data={"content": content}, **kwargs)


def check_updated(before, after, content, reply_count):
    assert set(before) == set(after)
    assert {key: value for key, value in before.items() if key not in {"content", "reply_count", "updated_at"}} == {
        key: value for key, value in after.items() if key not in {"content", "reply_count", "updated_at"}
    }
    assert after["reply_count"] == reply_count
    assert after["content"] == content
    assert datetime.fromisoformat(after["updated_at"]) > datetime.fromisoformat(before["updated_at"])


def check_comments(database, guest, owner, viewer, names, public, private, second_video):
    video = f"/videos/{public}"
    comments = f"{video}/comments"
    conversation = post_comment(owner, comments, "Проверка корня QA")
    keep = post_comment(viewer, comments, "Другая видимая ветка QA")
    root_id = str(UUID(conversation["id"]))
    root = f"{comments}/{root_id}"
    replies = root + "/replies"
    reply = post_comment(viewer, replies, "Ответ автора QA", root_id)
    reply_id = str(UUID(reply["id"]))
    answer = f"{comments}/{reply_id}"
    tombstone_reply = post_comment(owner, replies, "Удаляемый ответ QA", reply_id)
    removed_id = tombstone_reply["id"]

    guest_404 = patch_comment(owner, f"{comments}/{uuid4()}", "Проверка 404", status=404)
    assert patch_comment(viewer, root, "Чужой корень", status=404) == guest_404
    assert patch_comment(owner, answer, "Чужой ответ", status=404) == guest_404
    assert patch_comment(viewer, f"/videos/{second_video}/comments/{reply_id}",
                         "Неверное видео", status=404) == guest_404
    patch_comment(guest, root, "Не вошёл", status=401, csrf=False)
    patch_comment(owner, root, "Без CSRF", status=403, csrf=False)
    patch_comment(owner, root, "Без Origin", status=403, origin=False)
    patch_comment(owner, root, "Иной Origin", status=403, origin="https://elsewhere.example.test")
    for value in ("", " \t\n", "я" * 4001, 7, None):
        patch_comment(owner, root, value, status=422)
    owner.request(root, method="PATCH", status=415, data=b'{"content":"text"}', content_type="text/plain")
    owner.request(root, method="PATCH", status=422, data={"content": "Текст", "author": names["viewer"]})
    assert next(item for item in guest.request(comments)["items"] if item["id"] == root_id)["content"] == conversation["content"]

    edited_root = patch_comment(owner, root, "Изменённый корень QA")
    check_updated(conversation, edited_root, "Изменённый корень QA", 2)
    assert patch_comment(owner, root, edited_root["content"]) == edited_root
    edited_answer = patch_comment(viewer, answer, "Изменённый ответ QA")
    check_updated(reply, edited_answer, "Изменённый ответ QA", 1)
    assert patch_comment(viewer, answer, edited_answer["content"]) == edited_answer
    assert guest.request(video)["comment_count"] == 4

    removed = f"{comments}/{removed_id}"
    owner.request(removed, method="DELETE", status=204)
    owner.request(removed, method="DELETE", status=204)
    assert patch_comment(owner, removed, "Восстановление", status=404) == guest_404
    assert ids(guest.request(replies)) == [reply_id]
    assert guest.request(video)["comment_count"] == 3
    assert next(item for item in guest.request(comments)["items"] if item["id"] == root_id)["reply_count"] == 1
    post_comment(viewer, replies, "Ответ на удалённый ответ", removed_id, status=404)
    owner.request(root, method="DELETE", status=204)
    owner.request(root, method="DELETE", status=204)
    assert guest.request(video)["comment_count"] == 2
    tombstone = next(item for item in page(guest, comments)["items"] if item["id"] == root_id)
    assert (tombstone["deleted"], tombstone["author"], tombstone["content"], tombstone["reply_count"]) == (True, None, None, 1)
    assert ids(guest.request(replies)) == [reply_id]
    assert patch_comment(owner, root, "Удалённый корень", status=404) == guest_404
    assert patch_comment(viewer, answer, "Живой ответ")["content"] == "Живой ответ"
    assert post_comment(viewer, replies, "Ответ на удалённый корень", root_id, status=404) == guest_404
    assert database.query(
        "SELECT m.content || ':' || u.username FROM public.comments m JOIN public.users u ON u.id=m.author_id "
        f"WHERE m.id='{reply_id}' AND m.parent_id='{root_id}' AND m.deleted_at IS NULL;"
    ) == f"Живой ответ:{names['viewer']}"
    viewer.request(answer, method="DELETE", status=204)
    remaining = page(guest, comments, limit=1)
    assert ids(remaining) == [keep["id"]] and remaining["next_cursor"] is None
    assert guest.request(video)["comment_count"] == 1
    for actor in (owner, viewer, guest):
        assert actor.request(replies, status=404) == guest_404

    grant = f"/me/videos/{private}/grants/{names['viewer']}"
    owner.request(grant, method="PUT", status=204)
    assert private not in ids(viewer.request(FEED))
    restricted = f"/videos/{private}/comments"
    acquired = post_comment(viewer, restricted, "Комментарий по разрешению QA")
    check_updated(acquired, patch_comment(viewer, f"{restricted}/{acquired['id']}", "Правка по разрешению QA"),
                  "Правка по разрешению QA", 0)
    owner.request(grant, method="DELETE", status=204)
    assert patch_comment(viewer, f"{restricted}/{acquired['id']}", "Доступ отозван", status=404) == guest_404
    assert viewer.request(restricted, status=404) == guest_404
    print("Comments: own root/reply edit, same text and timestamps, ACL and revoke, CSRF/Origin, "
          "invalid body, tombstone, pruning, counters and persisted reply passed", flush=True)


def check_races(database, guest, owner, viewer, video):
    comments = f"/videos/{video}/comments"
    start_count = guest.request(f"/videos/{video}")["comment_count"]
    for _ in range(3):
        root_id = str(UUID(post_comment(owner, comments, "Конкурентный корень QA")["id"]))
        root = f"{comments}/{root_id}"
        replies = root + "/replies"
        reply_id = str(UUID(post_comment(viewer, replies, "Предыдущий ответ QA", root_id)["id"]))
        answer = f"{comments}/{reply_id}"
        _, edited, posted = concurrent([
            lambda: owner.request(root, method="DELETE", status=204),
            lambda: patch_comment(viewer, answer, "Конкурентное редактирование QA"),
            lambda: post_comment(viewer, replies, "Конкурентное добавление QA", root_id, status=(201, 404)),
        ])
        assert database.query(f"SELECT content FROM public.comments WHERE id='{reply_id}';") == edited["content"]
        expected_count = 1 if posted.get("code") == "NOT_FOUND" else 2
        reply_ids = ids(guest.request(replies))
        assert len(reply_ids) == expected_count and reply_ids[0] == reply_id
        root_row = next(item for item in page(guest, comments)["items"] if item["id"] == root_id)
        assert root_row["deleted"] and root_row["reply_count"] == expected_count
        assert guest.request(f"/videos/{video}")["comment_count"] == start_count + expected_count
        for item_id in reply_ids:
            viewer.request(f"{comments}/{item_id}", method="DELETE", status=204)
        guest.request(replies, status=404)
        assert guest.request(f"/videos/{video}")["comment_count"] == start_count
    print("Three competing real HTTP delete/create/edit rounds preserved live replies and counters", flush=True)



def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("origin")
    parser.add_argument("postgres_container")
    parser.add_argument("--browser-state", type=Path)
    args = parser.parse_args()
    origin = args.origin.rstrip("/")
    database = PostgresFixture(args.postgres_container, origin)
    guest = Client(origin)
    check_schema(guest)
    tag = uuid4().hex[:8]
    credentials = {}
    clients = {}
    channels = {}
    for role in ("owner", "viewer", "other"):
        client = clients[role] = Client(origin)
        name = f"qa84_{role}_{tag}"
        credentials[role] = {"username": name, "password": client.register(name)}
        channels[role] = client.request(f"/channels/{name}")["id"]
    owner, viewer, other = (clients[role] for role in ("owner", "viewer", "other"))
    names = {role: credential["username"] for role, credential in credentials.items()}
    video_titles = [f"Синтетическое видео подписки {index + 1} · {tag}" for index in range(10)]
    video_ids = seed_videos(database, channels["owner"], video_titles)
    ordered_ids = sorted(video_ids, reverse=True)
    for visibility, moderation, status in (
        ("PRIVATE", "VISIBLE", "READY"), ("PUBLIC", "HIDDEN", "READY"),
        ("PUBLIC", "VISIBLE", "QUEUED"), ("PUBLIC", "VISIBLE", "DELETED"),
    ):
        video_id, = seed_videos(database, channels["owner"], [f"Контроль, исключить: {status} {visibility} {moderation}"],
                               visibility=visibility, moderation=moderation, status=status,
                               created="2020-01-03T00:00:00Z")
        if visibility == "PRIVATE":
            private = video_id
    unrelated_title = f"Синтетическое видео вне подписок · {tag}"
    unrelated, = seed_videos(database, channels["viewer"], [unrelated_title], created="2020-01-04T00:00:00Z")
    check_subscriptions(database, guest, owner, viewer, other, names, ordered_ids, channels["owner"],
                        channels["other"], unrelated)
    check_query_counts(database, viewer)
    check_comments(database, guest, owner, viewer, names, ordered_ids[0], private, unrelated)
    check_races(database, guest, owner, viewer, ordered_ids[1])
    if args.browser_state:
        # This temporary browser input contains generated test account passwords.
        titles_by_id = dict(zip(video_ids, video_titles))
        state = {
            "origin": origin, "credentials": credentials,
            "videos": [{"id": video_id, "title": titles_by_id[video_id]} for video_id in ordered_ids],
            "unrelated": {"id": unrelated, "title": unrelated_title},
        }
        with fdopen(open_descriptor(args.browser_state, O_CREAT | O_EXCL | O_WRONLY, 0o600), "w") as stream:
            json.dump(state, stream)
        # Allow the normal Nginx auth bucket to admit a separate browser login.
        sleep(12.1)


if __name__ == "__main__":
    main()
