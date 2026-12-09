"""Проверка демонаполнения через Nginx на отдельном Compose-стенде.

Первый запуск с --prepare-redeploy изменяет демоданные и добавляет отдельный
аккаунт с публичным плейлистом. При передаче --fixture аккаунт также загружает
синтетическое видео и добавляет лайк и комментарий. Повтор с --verify-redeploy сравнивает снимок
после повторного развёртывания. Снимок хранит только публичные идентификаторы
и синтетические данные. Пароли читаются из штатного файла в память.
"""

import argparse
from collections import Counter
from hashlib import sha256
import json
from os import O_CREAT, O_EXCL, O_NOFOLLOW, O_WRONLY, fdopen, open as open_descriptor
from pathlib import Path
import re
from runpy import run_path
from secrets import token_hex
from time import sleep
from urllib.parse import urlencode, urlsplit
from uuid import uuid4

social = run_path(str(Path(__file__).with_name("social.api.py")))
API = social["API"]
AUTH_RATE_PATHS = {"/auth/login", "/auth/register", "/auth/csrf"}


class Client(social["Client"]):
    def request(self, path, *, status=200, **kwargs):
        if path not in AUTH_RATE_PATHS:
            return super().request(path, status=status, **kwargs)

        for attempt in range(5):
            value = super().request(path, status=(status, 429), **kwargs)
            if value.get("code") != "RATE_LIMITED":
                return value
            if attempt < 4:
                sleep(12.1)  # Retry-After 12 in the Nginx configuration.
        raise AssertionError(f"Лимит запросов аутентификации не освободился для {path}")


def page(client, path, **query):
    return client.request(path + "?" + urlencode(query))["items"]



def transport_table(segment, pid, table_id):
    """Собрать первую полную таблицу PSI заданного PID из пакетов MPEG-TS."""
    table = bytearray()
    for index in range(0, len(segment), 188):
        packet = segment[index:index + 188]
        packet_pid = ((packet[1] & 0x1F) << 8) | packet[2]
        if packet_pid != pid or not packet[3] & 0x10:
            continue
        start = 5 + packet[4] if packet[3] & 0x20 else 4
        payload = packet[start:]
        if not payload:
            continue
        if packet[1] & 0x40:
            table = bytearray(payload[1 + payload[0]:])
        elif table:
            table.extend(payload)
        if len(table) >= 3 and table[0] == table_id:
            length = 3 + (((table[1] & 0x0F) << 8) | table[2])
            if len(table) >= length:
                return table[:length - 4]  # Без CRC.
    raise AssertionError(f"Таблица MPEG-TS 0x{table_id:02x} PID {pid} отсутствует")


def transport_has_aac(segment):
    association = transport_table(segment, 0, 0)
    programs = [association[offset:offset + 4] for offset in range(8, len(association), 4)]
    program = next(item for item in programs if item[0] or item[1])
    program_map = transport_table(segment, ((program[2] & 0x1F) << 8) | program[3], 2)
    offset = 12 + (((program_map[10] & 0x0F) << 8) | program_map[11])
    streams = set()
    while offset + 5 <= len(program_map):
        streams.add(program_map[offset])
        offset += 5 + (((program_map[offset + 3] & 0x0F) << 8) | program_map[offset + 4])
    assert 0x1B in streams, "В сегменте отсутствует видеопоток H.264"
    return bool(streams & {0x0F, 0x11})


def read_media(client, watch):
    assets = []

    def read(url, mime):
        assert url.startswith(API + "/videos/" + watch["id"] + "/"), url
        actual, body = client.request(url[len(API):])
        assert actual == mime, (url, actual)
        assets.append(url[len(API):])
        return body

    thumbnail = read(watch["thumbnail_url"], "image/jpeg")
    assert thumbnail.startswith(b"\xff\xd8") and thumbnail.endswith(b"\xff\xd9")
    master = read(watch["master_url"], "application/vnd.apple.mpegurl").decode()
    assert master.startswith("#EXTM3U\n"), watch["id"]
    master_uris = [line for line in master.splitlines() if line and not line.startswith("#")]
    assert len(master_uris) == len(watch["variants"]), watch["id"]
    sizes = []
    audio_presence = set()
    for variant in watch["variants"]:
        url = variant["playlist_url"]
        relative = f'{variant["label"]}/index.m3u8'
        assert relative in master_uris or url in master_uris, (url, master_uris)
        label = f'{variant["width"]}x{variant["height"]}'
        assert variant["label"] == label and f"RESOLUTION={label}" in master
        playlist = read(url, "application/vnd.apple.mpegurl").decode()
        assert playlist.startswith("#EXTM3U\n") and "#EXT-X-ENDLIST" in playlist, url
        parts = [line for line in playlist.splitlines() if line and not line.startswith("#")]
        assert parts, url
        for index, part in enumerate(parts):
            segment_url = url.rsplit("/", 1)[0] + f"/{index}.ts"
            assert part in {f"{index}.ts", segment_url}, part
            segment = read(segment_url, "video/mp2t")
            assert len(segment) % 188 == 0 and len(segment) > 188, segment_url
            assert all(packet == 0x47 for packet in segment[::188]), segment_url
            audio_presence.add(transport_has_aac(segment))
        sizes.append(label)
    assert len(audio_presence) == 1, watch["id"]
    audio = audio_presence.pop()
    return assets, {"sizes": sizes, "audio": audio, "thumbnail_sha256": sha256(thumbnail).hexdigest()}


def assert_reaction_counts(card, watch, viewers):
    counts = Counter(viewers.values())
    assert watch["like_count"] == card["likes_count"] == counts["LIKE"], card["id"]
    assert card["dislikes_count"] == counts["DISLIKE"], card["id"]


def collect(origin, accounts, slots=None, search_term=None):
    clients = {}
    identities = {}
    for account in accounts:
        username = account["username"]
        client = clients[username] = Client(origin)
        identity = identities[username] = client.login(username, account["password"])
        assert (identity["id"], identity["role"]) == (account["id"], account["role"])
        sleep(0.15)
    guest = Client(origin)
    cards = {}
    owners = {}
    for username, client in clients.items():
        for card in page(client, "/me/videos", limit=100):
            assert card["channel_id"] == identities[username]["channel_id"], card["id"]
            assert card["status"] == "READY", card["id"]
            assert card["id"] not in cards, card["id"]
            owners[card["id"]] = username
            cards[card["id"]] = card
    hidden = {key for key, card in cards.items() if card["moderation"] == "HIDDEN"}
    visible = set(cards) - hidden
    counts = Counter(cards[key]["visibility"] for key in visible)
    if slots:
        assert set(cards) == set(slots.values()) and len(cards) == 35
        assert counts == {"PUBLIC": 30, "PRIVATE": 4}, counts
        assert hidden == {slots["moderation-demo"]}, hidden
    else:
        assert counts == {"PUBLIC": 8, "PRIVATE": 2} and not hidden, counts
    assert len(set(owners.values())) >= 2
    printed_titles = set()
    public = {key for key in visible if cards[key]["visibility"] == "PUBLIC"}
    catalog = {card["id"] for card in page(guest, "/videos", limit=100)}
    assert set(cards) & catalog == public
    if slots:
        assert max(Counter(owners[key] for key in public).values()) >= 10
        absent = guest.request(f"/videos/{uuid4()}", status=404)
        for key in hidden:
            for client in (guest, *clients.values()):
                for suffix in ("", "/thumbnail.jpg", "/hls/master.m3u8"):
                    assert client.request(f"/videos/{key}{suffix}", status=404) == absent
            assert key not in {item["id"] for item in page(guest, "/videos", q=cards[key]["title"])}

    media = {}
    grants = {}
    comments = {}
    reactions = {}
    for video_id, card in cards.items():
        if video_id in hidden:
            continue
        owner = clients[owners[video_id]]
        path = f"/videos/{video_id}"
        watch = owner.request(path)
        assert watch["description"].strip() and watch["title"].strip(), video_id
        assert watch["title"] not in printed_titles and 0 < watch["duration_ms"] <= 60_000, video_id
        printed_titles.add(watch["title"])
        search_results = {item["id"] for item in page(guest, "/videos", q=watch["title"])}
        assert (video_id in search_results) == (video_id in public), video_id
        assets, info = read_media(owner, watch)
        media[video_id] = {**info, "duration_ms": watch["duration_ms"]}
        roots = page(owner, path + "/comments", limit=100)
        threads = {}
        for root in roots:
            assert root["video_id"] == video_id and root["parent_id"] is None and not root["deleted"]
            replies = page(owner, path + f'/comments/{root["id"]}/replies', limit=100)
            assert len(replies) == root["reply_count"], root["id"]
            seen = {root["id"]: 0}
            for reply in replies:
                assert reply["id"] not in seen and reply["root_id"] == root["id"] and not reply["deleted"]
                assert reply["parent_id"] == reply["reply_to_id"]
                assert reply["depth"] == seen[reply["parent_id"]] + 1
                seen[reply["id"]] = reply["depth"]
            threads[root["id"]] = {"root": root, "replies": replies}
        assert watch["comment_count"] == len(roots) + sum(len(item["replies"]) for item in threads.values())
        comments[video_id] = threads
        viewers = {owners[video_id]: watch["my_reaction"]}
        reactions[video_id] = viewers
        if video_id in public:
            for username, client in clients.items():
                viewers[username] = client.request(path)["my_reaction"]
            assert_reaction_counts(card, watch, viewers)
            continue
        grants[video_id] = [item["username"] for item in page(owner, f"/me/videos/{video_id}/grants", limit=100)]
        for username, client in [(None, guest), *clients.items()]:
            if username == owners[video_id]:
                continue
            if username in grants[video_id]:
                assert video_id in {item["id"] for item in page(client, "/me/shared-videos", limit=100)}
                granted_watch = client.request(path)
                assert granted_watch["id"] == video_id
                viewers[username] = granted_watch["my_reaction"]
                granted_assets, granted_info = read_media(client, watch)
                assert (granted_assets, granted_info) == (assets, info)
            else:
                absent = client.request(f"/videos/{uuid4()}", status=404)
                for resource in [path, *assets]:
                    assert client.request(resource, status=404) == absent, resource
                if username is not None:
                    assert video_id not in {item["id"] for item in page(client, "/me/shared-videos", limit=100)}
        assert_reaction_counts(card, watch, viewers)
    if slots:
        assert any(grants.values()) and any(not viewers for viewers in grants.values())
        for slot in ("nightflight", "forest-trail", "harbor-clock"):
            assert 30_000 <= media[slots[slot]]["duration_ms"] <= 60_000, slot
        assert media[slots["deepsky"]]["sizes"] == ["640x360", "1280x720", "1920x1080"]
        assert any(not roots for roots in comments.values())
        assert any(not cards[key]["likes_count"] and not cards[key]["dislikes_count"] for key in public)
        assert {"LIKE", "DISLIKE"} <= {kind for viewers in reactions.values() for kind in viewers.values()}
        assert sum(len(threads) for threads in comments.values()) in range(40, 51)
        assert sum(len(t["replies"]) for threads in comments.values() for t in threads.values()) in range(25, 31)
        assert max(len(t["replies"]) for threads in comments.values() for t in threads.values()) >= 5
    else:
        assert sorted(map(len, grants.values())) == [0, 1]
        assert 25 <= sum(1 + len(t["replies"]) for threads in comments.values() for t in threads.values()) <= 30
        assert sum(bool(t["replies"]) for threads in comments.values() for t in threads.values()) >= 2
    assert sum(
        max((reply["depth"] for reply in thread["replies"]), default=0) > 3
        for threads in comments.values() for thread in threads.values()
    ) >= 2
    assert len({item["thumbnail_sha256"] for item in media.values()}) == len(visible)
    assert {item["audio"] for item in media.values()} == {True, False}
    highest_sizes = {tuple(map(int, item["sizes"][-1].split("x"))) for item in media.values()}
    assert any(width > height for width, height in highest_sizes)
    assert any(width < height for width, height in highest_sizes)
    assert sum(kind is not None for viewers in reactions.values() for kind in viewers.values()) > 1
    print("READY, поиск, JPEG, HLS, звук, приватность, комментарии и реакции проверены")

    playlists = {}
    subscriptions = {}
    channels = {}
    channel_images = {}
    for username, owner in clients.items():
        path = f"/channels/{username}"
        channels[username] = guest.request(path)
        if slots:
            images = {}
            for kind in ("avatar", "banner"):
                url = channels[username][f"{kind}_url"]
                if url is not None:
                    assert url == API + path + f"/{kind}", url
                    mime, data = guest.request(url[len(API):])
                    assert mime == "image/jpeg" and data.startswith(b"\xff\xd8") and data.endswith(b"\xff\xd9")
                    images[kind] = sha256(data).hexdigest()
            channel_images[username] = images
        own = page(owner, path + "/playlists", limit=100)
        public_ids = {item["id"] for item in page(guest, path + "/playlists", limit=100)}
        for playlist in own:
            playlist_id = playlist["id"]
            resource = f"/playlists/{playlist_id}"
            is_public = playlist["visibility"] == "PUBLIC"
            assert (playlist_id in public_ids) == is_public
            items = page(owner, resource + "/items", limit=100)
            assert items and {item["id"] for item in items} <= set(cards), playlist_id
            playlists[playlist_id] = {**playlist, "items": items}
            assert guest.request(resource, status=200 if is_public else 404)
            assert guest.request(resource + "/items", status=200 if is_public else 404)
            if is_public:
                guest_items = {item["id"] for item in page(guest, resource + "/items", limit=100)}
                assert guest_items == {item["id"] for item in items} & public
        topics = page(owner, "/me/subscriptions", limit=20)
        subscriptions[username] = sorted(item["channel"]["username"] for item in topics)
        assert username not in subscriptions[username]
        assert all(item["channel"]["subscribed"] for item in topics)
        if topics:
            assert page(owner, "/me/subscriptions/videos", limit=50)
    if slots:
        assert len(playlists) == 6 and len({item["channel_id"] for item in playlists.values()}) >= 2
        assert any(2 <= len(item["items"]) <= 3 for item in playlists.values())
        assert any(len(item["items"]) >= 12 and item["visibility"] == "PUBLIC" for item in playlists.values())
        formatted = [channels[name] for name, images in channel_images.items()
                     if len(images) == 2 and channels[name]["description"].strip()]
        assert len({channel["display_name"] for channel in formatted}) >= 10
        for kind in ("avatar", "banner"):
            assert len({images[kind] for images in channel_images.values() if kind in images}) >= 10
        main_user = next(account["username"] for account in accounts if account["role"] == "USER" and "slot" not in account)
        assert len(subscriptions[main_user]) >= 9
    else:
        assert 2 <= len(playlists) <= 4
    assert {item["visibility"] for item in playlists.values()} == {"PUBLIC", "PRIVATE"}
    assert sum(map(len, subscriptions.values())) >= 2
    for username, channel in channels.items():
        assert channel["subscriber_count"] == sum(username in names for names in subscriptions.values()), username
    print("Плейлисты, подписки и счётчики проверены")

    reports = None
    resolved_reports = None
    report_count = 3 if slots else 2
    guest.request("/moderation/reports", status=401)
    for username, identity in identities.items():
        client = clients[username]
        role = identity["role"]
        path = f"/admin/users/{username}/role"
        if role == "USER":
            client.request("/moderation/reports", status=403)
        else:
            found = page(client, "/moderation/reports", status="OPEN", limit=100)
            assert len(found) == report_count and {item["status"] for item in found} == {"OPEN"}
            ids = {item["id"]: item["video_id"] for item in found}
            assert len(ids) == report_count and set(ids.values()) <= set(cards)
            assert reports is None or reports == ids
            reports = ids
            if slots:
                resolved = page(client, "/moderation/reports", status="RESOLVED", limit=100)
                assert len(resolved) == 1 and resolved[0]["video_id"] in hidden
                assert resolved[0]["status"] == "RESOLVED" and resolved[0]["description"] is None
                assert resolved_reports is None or resolved_reports == resolved
                resolved_reports = resolved
        if role == "ADMIN":
            for target, target_identity in identities.items():
                assert client.request(f"/admin/users/{target}/role") == {"role": target_identity["role"]}
        else:
            client.request(path, status=403)
    print(f"Вход {len(accounts)} аккаунтов, открытые жалобы и полномочия проверены")
    snapshot = {
        "accounts": identities, "videos": cards, "owners": owners, "grants": grants,
        "comments": comments, "reactions": reactions, "playlists": playlists, "subscriptions": subscriptions,
        "channels": channels, "reports": reports, "media": media,
    }
    if slots:
        snapshot["channel_images"] = channel_images
        snapshot["resolved_reports"] = resolved_reports
        terms = Counter()
        for key in public:
            terms.update(set(re.findall(r"[^\W\d_]{4,}", cards[key]["title"].lower())))
        term = search_term or min(terms, key=lambda candidate: (-terms[candidate], candidate))
        matches = terms[term]
        assert matches >= 2
        results = {item["id"] for item in page(guest, "/videos", q=term, limit=100)} & public
        assert len(results) >= matches
        snapshot["browser"] = {
            "search": term, "search_results": sorted(results), "public": sorted(public),
            "deepsky": slots["deepsky"], "hidden": slots["moderation-demo"],
            "formats": [channels[name] for name, images in channel_images.items() if len(images) == 2],
            "main_user": main_user, "long_playlist": max(playlists.values(), key=lambda item: len(item["items"]))["id"],
        }
        print(f"Расширение: {len(public)} публичных, {len(grants)} приватных, {len(hidden)} скрытых, поиск с {len(results)} совпадениями")
        print(f"Социальные данные: {len(playlists)} плейлистов, {len(reports)} открытые жалобы, "
              f"{sum(len(threads) for threads in comments.values())} корневых комментариев, "
              f"{sum(len(t['replies']) for threads in comments.values() for t in threads.values())} ответов")
    return snapshot, clients


def preserve(origin, snapshot, clients, fixture):
    tag = token_hex(5)
    name = f"qa_demo_{tag}"
    new_user = Client(origin)
    new_user.register(name)
    playlist = new_user.request("/playlists", method="POST", status=201, data={
        "title": f"Плейлист проверки {tag}", "visibility": "PUBLIC",
    })
    video_id = next(key for key, item in snapshot["videos"].items() if item["visibility"] == "PUBLIC")
    owner = clients[snapshot["owners"][video_id]]
    api_path = f"/me/videos/{video_id}"
    owner.request(api_path, method="PATCH", data={"description": f"Изменено вручную {tag}"})
    snapshot["videos"][video_id] = owner.request(api_path)
    state = {"username": name, "playlist": playlist, "channel": new_user.request(f"/channels/{name}")}
    if fixture is not None:
        own_id = social["upload"](new_user, fixture.read_bytes(), f"Синтетическое видео проверки {tag}", "PUBLIC")
        social["wait_ready"](new_user, [own_id], timeout=180)
        path = f"/videos/{own_id}"
        own = new_user.request(path)
        read_media(new_user, own)
        reaction = new_user.request(path + "/reaction", method="PUT", data={"kind": "LIKE"})
        assert reaction == {"my_reaction": "LIKE", "like_count": 1}
        comment = new_user.request(path + "/comments", method="POST", status=201, data={
            "content": f"Проверка после загрузки {tag}",
        })
        state["watch"] = Client(origin).request(path)
        state["comment"] = comment
        assert state["watch"]["like_count"] == state["watch"]["comment_count"] == 1
        print("Пользовательская регистрация, загрузка, READY, JPEG/HLS, лайк и комментарий проверены")
    return state


def save_snapshot(path, value):
    file = open_descriptor(path, O_CREAT | O_EXCL | O_NOFOLLOW | O_WRONLY, 0o600)
    with fdopen(file, "w", encoding="utf-8") as target:
        json.dump(value, target, ensure_ascii=False, indent=2, sort_keys=True)
        target.write("\n")


def verify_user_changes(anon, changes):
    assert anon.request(f'/channels/{changes["username"]}') == changes["channel"]
    assert anon.request(f'/playlists/{changes["playlist"]["id"]}') == changes["playlist"]
    if "watch" not in changes:
        return
    path = f'/videos/{changes["watch"]["id"]}'
    assert anon.request(path) == changes["watch"]
    assert page(anon, path + "/comments") == [changes["comment"]]
    read_media(anon, changes["watch"])


def without(data, keys):
    return {key: value for key, value in data.items() if key not in keys}


def verify_upgrade(snapshot, old):
    for section in ("accounts", "owners", "media", "reports"):
        for key, previous in old[section].items():
            assert snapshot[section][key] == previous, (section, key)
    for key, previous in old["videos"].items():
        assert without(snapshot["videos"][key], {"likes_count", "dislikes_count"}) == without(
            previous, {"likes_count", "dislikes_count"},
        ), key
    for key, previous in old["grants"].items():
        assert snapshot["grants"][key] == previous, key
    derived = {"reply_count", "root_id", "depth", "reply_to_author", "parent_id"}
    for key, threads in old["comments"].items():
        for thread_id, previous in threads.items():
            current = snapshot["comments"][key][thread_id]
            assert without(current["root"], derived) == without(previous["root"], derived)
            replies = {item["id"]: item for item in current["replies"]}
            for item in previous["replies"]:
                migrated = replies[item["id"]]
                assert without(migrated, derived) == without(item, derived), thread_id
                assert migrated["parent_id"] == item["reply_to_id"] and migrated["root_id"] == thread_id
    for key, previous in old["playlists"].items():
        current = snapshot["playlists"][key]
        assert without(current, {"items"}) == without(previous, {"items"}), key
        previous_ids = [item["id"] for item in previous["items"]]
        assert [item["id"] for item in current["items"] if item["id"] in previous_ids] == previous_ids, key
    for username, previous in old["subscriptions"].items():
        assert set(previous) <= set(snapshot["subscriptions"][username]), username
    for key, previous in old["reactions"].items():
        assert all(snapshot["reactions"][key][viewer] == kind for viewer, kind in previous.items() if kind), key


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--origin", required=True)
    parser.add_argument("--seed", required=True, type=Path)
    parser.add_argument("--fixture", type=Path, help="Синтетический совместимый ролик для пользовательской загрузки")
    parser.add_argument("--demo-manifest", type=Path, help="Манифест UUID для проверки полного набора")
    parser.add_argument("--verify-upgrade", type=Path, help="Сравнить с сохранённым снимком первого набора")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--prepare-redeploy", type=Path)
    modes.add_argument("--snapshot", type=Path)
    modes.add_argument("--verify-redeploy", type=Path)
    modes.add_argument("--production", action="store_true")
    args = parser.parse_args()
    if args.fixture and not args.prepare_redeploy:
        parser.error("--fixture используется вместе с --prepare-redeploy")
    if args.verify_upgrade and not args.demo_manifest:
        parser.error("--verify-upgrade используется вместе с --demo-manifest")
    url = urlsplit(args.origin)
    assert url.scheme in {"http", "https"} and url.netloc and not url.path and not url.username
    assert url.port not in {None, 8080}, "Укажите отдельный тестовый origin, отличный от clonetube-dev"
    with args.seed.open(encoding="utf-8") as seed:
        try:
            manifest = json.load(seed)
            accounts = manifest["accounts"]
        except (ValueError, KeyError):
            raise SystemExit("Недоступен штатный манифест учётных данных") from None
    anon = Client(args.origin)
    expected = manifest["profile"] == ("production" if args.production else "demo")
    assert expected, "Профиль манифеста отличается от профиля проверки"
    assert anon.request("/docs")[0] == "text/html"
    assert anon.request("/openapi.json")["info"]["version"] == "0.5.0"
    if args.production:
        assert len(accounts) == 1 and accounts[0]["role"] == "ADMIN"
        admin = Client(args.origin)
        assert admin.login(accounts[0]["username"], accounts[0]["password"])["role"] == "ADMIN"
        for path in ("/videos", "/me/videos", "/me/shared-videos", "/me/subscriptions", "/moderation/reports",
                     f'/channels/{accounts[0]["username"]}/playlists'):
            assert page(admin, path) == [], path
        print("Профиль production: один ADMIN, лента, студия и социальные выборки пусты")
        return
    slots = None
    if args.demo_manifest:
        with args.demo_manifest.open(encoding="utf-8") as source:
            layout = json.load(source)
        assert layout["version"] == 2 and len(accounts) == 12
        primary_accounts = Counter(account["role"] for account in accounts if "slot" not in account)
        assert primary_accounts == {"ADMIN": 1, "MODERATOR": 1, "USER": 1}
        authors = {account["slot"]: account["role"] for account in accounts if "slot" in account}
        assert authors == {f"AUTHOR{index:02}": "USER" for index in range(1, 10)}
        slots = {key: record["id"] for key, record in layout["videos"].items()}
    before = json.loads(args.verify_redeploy.read_text(encoding="utf-8")) if args.verify_redeploy else None
    previous_search = before.get("browser", {}).get("search") if before else None
    snapshot, clients = collect(args.origin, accounts, slots, previous_search)
    if args.verify_upgrade:
        old = json.loads(args.verify_upgrade.read_text(encoding="utf-8"))
        verify_upgrade(snapshot, old)
        verify_user_changes(anon, old["user_changes"])
        snapshot["user_changes"] = old["user_changes"]
        print("Переход с первого набора: UUID, прежние видео, медиа, социальные связи и пользовательские данные сохранились")
    if args.prepare_redeploy:
        snapshot["user_changes"] = preserve(args.origin, snapshot, clients, args.fixture)
        save_snapshot(args.prepare_redeploy, snapshot)
        print("Записано состояние для независимой проверки повторного развёртывания")
    elif args.snapshot:
        save_snapshot(args.snapshot, snapshot)
        print("Снимок текущего набора сохранён")
    elif args.verify_redeploy:
        changes = before.pop("user_changes", None)
        for section in before:
            assert before[section] == snapshot[section], section
        if changes:
            verify_user_changes(anon, changes)
        print("Повторный запуск: снимок демоданных, пароли и пользовательские изменения сохранились")
    for video_id, details in sorted(snapshot["media"].items()):
        print(video_id, details["duration_ms"], ",".join(details["sizes"]), "AAC" if details["audio"] else "без звука")


if __name__ == "__main__":
    main()
