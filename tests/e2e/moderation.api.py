"""Independent moderation acceptance on a disposable Compose deployment."""

import argparse
from datetime import datetime
import json
from os import O_CREAT, O_EXCL, O_WRONLY, fdopen, open as open_descriptor
from pathlib import Path
from runpy import run_path
from secrets import token_hex
from time import sleep
from uuid import UUID, uuid4
from urllib.parse import urlencode

social = run_path(str(Path(__file__).with_name("social.api.py")))
API = social["API"]
Client = social["Client"]
PostgresFixture = social["PostgresFixture"]
card_ids = social["card_ids"]
concurrent = social["concurrent"]
run_worker_fixture = social["run_worker_fixture"]
upload = social["upload"]
wait_ready = social["wait_ready"]

REPORTS = "/moderation/reports"
REPORT_FIELDS = {"id", "video_id", "reason", "description", "status", "created_at"}
REPORT_OPERATIONS = {
    ("/videos/{video_id}/reports", "post", "createReport"),
    (REPORTS, "get", "listReports"),
    (REPORTS + "/{report_id}", "patch", "reviewReport"),
    ("/moderation/videos/{video_id}", "put", "moderateVideo"),
    ("/admin/users/{username}/role", "get", "getUserRole"),
    ("/admin/users/{username}/role", "put", "assignRole"),
}


def report(client, video, reason="SPAM", description=None, *, status=201, **kwargs):
    return client.request(
        f"/videos/{video}/reports", method="POST",
        data={"reason": reason, "description": description}, status=status, **kwargs,
    )


def as_report(item, video, reason, description, status="OPEN"):
    assert set(item) == REPORT_FIELDS, set(item)
    UUID(item["id"])
    assert item["video_id"] == video
    assert item["status"] == status
    assert item["reason"] == reason
    assert item["description"] == description
    assert datetime.fromisoformat(item["created_at"]).tzinfo


def listed(client, **query):
    page = client.request(REPORTS + "?" + urlencode(query))
    assert set(page) == {"items", "next_cursor"}
    return page


def review(client, item, decision, status=200, **kwargs):
    return client.request(REPORTS + "/" + item["id"], method="PATCH",
                          data={"decision": decision}, status=status, **kwargs)


def moderate(client, video, moderation, *, item=None, status=204, **kwargs):
    data = {"moderation": moderation}
    if item is not None:
        data["report_id"] = item["id"]
    return client.request(f"/moderation/videos/{video}", method="PUT", data=data, status=status, **kwargs)


def assign(client, username, role, *, status=204, **kwargs):
    return client.request(f"/admin/users/{username}/role", method="PUT",
                          data={"role": role}, status=status, **kwargs)


def grant(owner, video, username, method="PUT"):
    owner.request(f"/me/videos/{video}/grants/{username}", method=method, status=204)


def watch_resources(client, video):
    detail = client.request(f"/videos/{video}")
    paths = [detail[name].removeprefix(API) for name in ("thumbnail_url", "master_url")]
    for item in detail["variants"]:
        variant = item["playlist_url"].removeprefix(API)
        paths.append(variant)
        paths.append(variant.rsplit("/", 1)[0] + "/0.ts")
    contents = {path: client.request(path) for path in paths}
    assert all(body for _, body in contents.values())
    assert contents[paths[0]][0] == "image/jpeg"
    assert contents[paths[1]][1].startswith(b"#EXTM3U")
    assert len(paths) >= 4
    return contents


def assert_denied(client, video, known_resources):
    absent = client.request(f"/videos/{uuid4()}", status=404)
    for path in [f"/videos/{video}", *known_resources]:
        assert client.request(path, status=404) == absent, path


def audit_rows(db, video):
    return json.loads(db.query(f"""
        SELECT coalesce(json_agg(json_build_array(a.action, u.username, a.report_id)
                                 ORDER BY a.created_at, a.id), '[]'::json)
        FROM moderation_actions a JOIN users u ON u.id = a.actor_id
        WHERE a.video_id = '{UUID(video)}';
    """))


def persisted_report(db, item):
    return json.loads(db.query(f"""
        SELECT json_build_array(r.status, r.reviewed_at IS NOT NULL, u.username)
        FROM reports r LEFT JOIN users u ON u.id = r.reviewed_by
        WHERE r.id = '{UUID(item["id"])}';
    """))


def check_schema(guest):
    schema = guest.request("/openapi.json")
    assert schema["info"]["version"] == "0.5.0"
    assert guest.request("/docs")[0] == "text/html"
    operations = {(path, method, operation["operationId"])
                  for path, methods in schema["paths"].items()
                  for method, operation in methods.items() if "operationId" in operation}
    assert len(operations) == 62, len(operations)
    assert REPORT_OPERATIONS <= operations
    print("Swagger 0.5.0 публикует 62 операции, включая шесть операций модерации и управления ролями", flush=True)


def check_submission(guest, viewer, staff, admin, public, private, pending):
    path = f"/videos/{public}/reports"
    for role, status in ((guest, 401), (viewer, 403)):
        role.request(REPORTS, status=status)
        review(role, {"id": str(uuid4())}, "DISMISS", status=status)
        moderate(role, public, "HIDDEN", status=status)
    report(guest, public, status=401)
    for kwargs in ({"csrf": False}, {"origin": False}, {"origin": "http://example.test"}):
        report(viewer, public, status=403, **kwargs)
    for data in ({}, {"reason": "INVALID"}, {"reason": "SPAM", "description": "🙂" * 1001},
                 {"reason": "SPAM", "description": 5}, {"reason": "SPAM", "status": "RESOLVED"}):
        viewer.request(path, method="POST", data=data, status=422)
    viewer.request(path, method="POST", data=b"plain", content_type="text/plain", status=415)
    missing = report(viewer, uuid4(), status=404)
    assert report(viewer, private, status=404) == missing
    assert report(viewer, pending, status=404) == missing
    as_report(item := report(viewer, public, "ABUSE", "🙂" * 1000), public, "ABUSE", "🙂" * 1000)
    report(viewer, public, "OTHER", status=409)
    staff.request(REPORTS)
    admin.request(REPORTS)
    for query in ("status=UNKNOWN", "cursor=invalid-document", "limit=0", "limit=101"):
        staff.request(REPORTS + "?" + query, status=422)
    print("Жалобы: авторизация, RBAC, CSRF, Origin, MIME, схема, 1000 символов, недоступные цели и дубликат", flush=True)
    return item


def check_public(db, guest, owner, viewer, staff, admin, names, public, title, first):
    public_path = f"/videos/{public}"
    studio = f"/me/videos/{public}"
    resources = watch_resources(guest, public)
    channel = owner.request(studio)["channel_id"]
    viewer.request(f"/channels/{names['owner']}/subscription", method="PUT")
    playlist = owner.request("/playlists", method="POST",
                             data={"title": "Синтетический плейлист QA", "visibility": "PUBLIC"},
                             status=201)["id"]
    owner.request(f"/playlists/{playlist}/items/{public}", method="PUT", status=204)
    surfaces = (
        (guest, "/videos"),
        (guest, "/videos?" + urlencode({"q": title})),
        (guest, "/videos?" + urlencode({"channel_id": channel})),
        (viewer, "/me/subscriptions/videos"),
        (guest, f"/playlists/{playlist}/items"),
    )
    assert all(public in card_ids(client, path) for client, path in surfaces)

    for kwargs in ({"csrf": False}, {"origin": False}):
        review(staff, first, "HIDE", status=403, **kwargs)
        moderate(staff, public, "HIDDEN", status=403, **kwargs)
    review(staff, {"id": str(uuid4())}, "HIDE", status=404)
    review(staff, first, "INVALID", status=422)
    assert persisted_report(db, first) == ["OPEN", False, None]
    assert audit_rows(db, public) == []

    # Inject a failure at the audit write in disposable PostgreSQL, then observe HTTP and committed rows.
    db.query(f"""
        ALTER TABLE moderation_actions ADD CONSTRAINT qa_reject_audit CHECK (video_id <> '{UUID(public)}');
    """)
    try:
        assert review(staff, first, "HIDE", status=503)["code"] == "SERVICE_UNAVAILABLE"
        assert owner.request(studio)["moderation"] == "VISIBLE"
        assert persisted_report(db, first) == ["OPEN", False, None]
        assert audit_rows(db, public) == []
    finally:
        db.query("ALTER TABLE moderation_actions DROP CONSTRAINT qa_reject_audit;")

    as_report(review(staff, first, "HIDE"), public, "ABUSE", None, "RESOLVED")
    assert persisted_report(db, first) == ["RESOLVED", True, names["staff"]]
    assert audit_rows(db, public) == [["HIDE", names["staff"], first["id"]]]
    assert owner.request(studio)["moderation"] == "HIDDEN"
    assert owner.request(studio)["title"] == title
    assert all(public not in card_ids(client, path) for client, path in surfaces)
    for client in (guest, owner, viewer, staff, admin):
        assert_denied(client, public, resources)
    report(viewer, public, status=404)
    review(staff, first, "DISMISS", status=409)
    moderate(admin, public, "HIDDEN")
    assert audit_rows(db, public) == [["HIDE", names["staff"], first["id"]]]
    moderate(admin, public, "VISIBLE")
    moderate(admin, public, "VISIBLE")
    assert audit_rows(db, public) == [["HIDE", names["staff"], first["id"]],
                                      ["RESTORE", names["admin"], None]]
    assert all(public in card_ids(client, path) for client, path in surfaces)
    assert watch_resources(viewer, public) == resources
    assert viewer.request(public_path)["title"] == title
    print("PUBLIC: откат при отказе аудита, HIDE и RESTORE, идемпотентность, студия, все публичные выдачи и старые HLS/превью", flush=True)


def check_private(db, guest, owner, viewer, staff, admin, names, private, public_report):
    resources = watch_resources(owner, private)
    for client in (guest, viewer, staff, admin):
        assert_denied(client, private, resources)
    grant(owner, private, names["viewer"])
    grant(owner, private, names["staff"])
    sensitive = "Синтетическое конфиденциальное описание"
    as_report(item := report(viewer, private, "OTHER", sensitive), private, "OTHER", sensitive)
    assert private in card_ids(viewer, "/me/shared-videos")
    as_report(next(row for row in listed(staff)["items"] if row["id"] == item["id"]),
              private, "OTHER", sensitive)
    # A grant to one moderator does not grant access to another privileged account.
    as_report(next(row for row in listed(admin)["items"] if row["id"] == item["id"]),
              private, "OTHER", None)
    grant(owner, private, names["staff"], method="DELETE")
    as_report(next(row for row in listed(staff)["items"] if row["id"] == item["id"]),
              private, "OTHER", None)
    assert_denied(staff, private, resources)
    no_basis = moderate(admin, private, "HIDDEN", status=404)
    assert moderate(admin, private, "HIDDEN", item=public_report, status=404) == no_basis
    assert review(admin, public_report, "HIDE", status=409)
    assert audit_rows(db, private) == []
    moderate(staff, private, "HIDDEN", item=item)
    assert private not in card_ids(viewer, "/me/shared-videos")
    for client in (owner, viewer, staff, admin):
        assert_denied(client, private, resources)
    grant(owner, private, names["viewer"], method="DELETE")
    as_report(review(staff, item, "RESTORE"), private, "OTHER", None, "RESOLVED")
    assert persisted_report(db, item) == ["RESOLVED", True, names["staff"]]
    assert audit_rows(db, private) == [["HIDE", names["staff"], item["id"]],
                                       ["RESTORE", names["staff"], item["id"]]]
    for client in (viewer, staff, admin):
        assert_denied(client, private, resources)
    assert private not in card_ids(viewer, "/me/shared-videos")
    assert watch_resources(owner, private) == resources
    print("PRIVATE: проекция очереди, чужое основание, отозванный grant, скрытый список, прежние ссылки и RESTORE через жалобу", flush=True)
    return item


def check_transitions(db, owner, viewer, staff, admin, names, public, deleted):
    as_report(first := report(viewer, deleted, "SPAM", " \t "), deleted, "SPAM", None)
    second = report(owner, deleted, "OTHER", "Текст удалённого видео")
    initial = listed(staff, limit=1)
    assert len(initial["items"]) == 1 and initial["next_cursor"]
    following = listed(staff, limit=1, cursor=initial["next_cursor"])
    assert following["next_cursor"] is None
    assert {initial["items"][0]["id"], following["items"][0]["id"]} == {first["id"], second["id"]}
    owner.request(f"/me/videos/{deleted}", method="DELETE", status=204)
    for item in (first, second):
        as_report(next(row for row in listed(admin)["items"] if row["id"] == item["id"]),
                  deleted, item["reason"], None)
        review(staff, item, "HIDE", status=404)
        review(staff, item, "RESTORE", status=404)
        assert persisted_report(db, item) == ["OPEN", False, None]
    moderate(admin, deleted, "VISIBLE", item=second, status=404)
    report(viewer, deleted, status=404)
    as_report(review(admin, first, "DISMISS"), deleted, "SPAM", None, "DISMISSED")
    as_report(review(staff, second, "RESOLVE"), deleted, "OTHER", None, "RESOLVED")
    assert audit_rows(db, deleted) == []
    review(admin, first, "DISMISS", status=409)
    assert any(row["id"] == first["id"] for row in listed(staff, status="DISMISSED")["items"])
    assert any(row["id"] == second["id"] for row in listed(admin, status="RESOLVED")["items"])
    assert listed(staff)["items"] == []

    duplicate_results = concurrent([
        lambda: report(viewer, public, "OTHER", status=(201, 409)),
        lambda: report(viewer, public, "OTHER", status=(201, 409)),
    ])
    item, = (result for result in duplicate_results if "id" in result)
    conflict, = (result for result in duplicate_results if "id" not in result)
    assert conflict["code"] == "CONFLICT"
    outcomes = concurrent([
        lambda: review(staff, item, "HIDE", (200, 409)),
        lambda: review(admin, item, "HIDE", (200, 409)),
    ])
    assert sum(value.get("status") == "RESOLVED" for value in outcomes) == 1
    assert sum(value.get("code") == "CONFLICT" for value in outcomes) == 1
    new_audit = audit_rows(db, public)[-1]
    actor = persisted_report(db, item)[2]
    assert actor in {names["staff"], names["admin"]}
    assert new_audit == ["HIDE", actor, item["id"]]
    assert len(audit_rows(db, public)) == 3
    moderate(staff, public, "VISIBLE")
    print("Очередь: фильтры, две страницы, DISMISS и RESOLVE удалённого, конкурентные отправка и рассмотрение", flush=True)


def check_roles(db, clients, names):
    guest, viewer, staff, admin, other = (clients[key] for key in ("guest", "viewer", "staff", "admin", "other"))
    for actor, status in ((guest, 401), (viewer, 403), (staff, 403)):
        assign(actor, names["viewer"], "ADMIN", status=status)
    for kwargs in ({"csrf": False}, {"origin": "http://example.test"}):
        assign(admin, names["viewer"], "MODERATOR", status=403, **kwargs)
    assign(admin, "Wrong-Case", "USER", status=422)
    assign(admin, names["viewer"], "INVALID", status=422)
    assign(admin, "qa_missing_" + token_hex(3), "USER", status=404)
    assign(admin, names["viewer"], "MODERATOR")
    assert viewer.request("/me")["role"] == "MODERATOR"
    viewer.request(REPORTS)
    assign(admin, names["viewer"], "USER")
    assert viewer.request("/me")["role"] == "USER"
    viewer.request(REPORTS, status=403)

    assign(admin, names["other"], "ADMIN")
    assert other.request("/me")["role"] == "ADMIN"
    # The disposable install starts with a bootstrap administrator. Use only two
    # generated accounts as administrators for this concurrency scenario.
    db.query(f"""
        UPDATE users SET role='USER' WHERE role='ADMIN'
        AND username NOT IN ('{names["admin"]}', '{names["other"]}');
    """)
    results = concurrent([
        lambda: assign(admin, names["other"], "USER", status=(204, 403)),
        lambda: assign(other, names["admin"], "USER", status=(204, 403)),
    ])
    assert results.count(None) == 1
    assert [result["code"] for result in results if result] == ["FORBIDDEN"]
    remaining = db.query("SELECT username FROM users WHERE role='ADMIN';")
    winner, = (clients[key] for key in ("admin", "other") if names[key] == remaining)
    assign(winner, remaining, "USER", status=409)
    assert winner.request("/me")["role"] == "ADMIN"
    assign(winner, names["admin"], "ADMIN")
    if remaining != names["admin"]:
        assign(admin, remaining, "USER")
    assert admin.request("/me")["role"] == "ADMIN"
    print("Роли: HTTP-матрица, существующие сессии, конкурентная смена с перечитыванием инициатора и последний ADMIN", flush=True)


def register(client, username):
    """Keep the original Nginx limits active on the isolated installation."""
    for attempt in range(2):
        response = client.request("/auth/register", method="POST", data={
            "username": username, "email": f"{username}@example.test",
            "password": (password := token_hex(20)),
        }, status=(201, 429))
        if response.get("code") != "RATE_LIMITED":
            break
        assert attempt == 0
        sleep(12.1)
    sleep(0.15)
    for attempt in range(2):
        response = client.request("/auth/login", method="POST", data={
            "identifier": username, "password": password,
        }, status=(200, 429))
        if response.get("code") != "RATE_LIMITED":
            break
        assert attempt == 0
        sleep(12.1)
    client.csrf = client.request("/auth/csrf")["csrf_token"]
    assert client.request("/me")["username"] == username
    sleep(0.15)
    return password


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("origin")
    parser.add_argument("fixture", type=Path, help="Синтетический MP4 для передачи через HTTP")
    parser.add_argument("--postgres-container", required=True)
    parser.add_argument("--worker-fixture-container", required=True)
    parser.add_argument("--browser-state", type=Path)
    args = parser.parse_args()
    origin = args.origin.rstrip("/")
    db = PostgresFixture(args.postgres_container, origin)
    assert args.worker_fixture_container == db.project + "-qa-worker"
    fixture = args.fixture.read_bytes()
    tag = token_hex(5)
    clients = {key: Client(origin) for key in ("guest", "owner", "viewer", "staff", "admin", "other")}
    names = {key: f"qa_{key}_{tag}" for key in clients if key != "guest"}
    credentials = {key: {"username": username, "password": register(clients[key], username)}
                   for key, username in names.items()}
    db.query(f"UPDATE users SET role='MODERATOR' WHERE username='{names['staff']}';"
             f"UPDATE users SET role='ADMIN' WHERE username='{names['admin']}';")
    guest, owner, viewer, staff, admin = (clients[key] for key in ("guest", "owner", "viewer", "staff", "admin"))
    assert staff.request("/me")["role"] == "MODERATOR" and admin.request("/me")["role"] == "ADMIN"
    check_schema(guest)

    title = f"Синтетическое публичное видео {tag}"
    public = upload(owner, fixture, title, "PUBLIC")
    run_worker_fixture(db, args.worker_fixture_container, "publish", public)
    private = upload(owner, fixture, f"Синтетическое приватное видео {tag}", "PRIVATE")
    run_worker_fixture(db, args.worker_fixture_container, "publish", private)
    deleted = upload(owner, fixture, f"Синтетическое видео для удаления {tag}", "PUBLIC")
    run_worker_fixture(db, args.worker_fixture_container, "publish", deleted)
    wait_ready(owner, (public, private, deleted), 30)
    pending = upload(owner, None, f"Синтетическое незагруженное видео {tag}", "PUBLIC")

    first = check_submission(guest, viewer, staff, admin, public, private, pending)
    check_public(db, guest, owner, viewer, staff, admin, names, public, title, first)
    private_report = check_private(db, guest, owner, viewer, staff, admin, names, private, first)
    check_transitions(db, owner, viewer, staff, admin, names, public, deleted)
    check_roles(db, clients, names)
    if args.browser_state:
        # Add a second page only to the closed queue. The report model permits
        # multiple historical cases per video and reporter.
        db.query(f"""
            INSERT INTO reports (video_id, reporter_id, reason, status, reviewed_at, reviewed_by)
            SELECT '{UUID(deleted)}', reporter.id, 'OTHER', 'DISMISSED', now(), staff.id
            FROM users reporter CROSS JOIN users staff CROSS JOIN generate_series(1, 20)
            WHERE reporter.username='{names["viewer"]}' AND staff.username='{names["staff"]}';
        """)
        state = {
            "origin": origin, "credentials": credentials,
            "video": {"id": public, "title": title}, "privateReport": private_report,
        }
        # Leave one slot for the first browser login without transport interception.
        sleep(12.1)
        with fdopen(open_descriptor(args.browser_state, O_CREAT | O_EXCL | O_WRONLY, 0o600), "w") as stream:
            json.dump(state, stream)


if __name__ == "__main__":
    main()
