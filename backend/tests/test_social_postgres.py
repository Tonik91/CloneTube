"""Social HTTP routes exercised against a dedicated migrated PostgreSQL database."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from time import monotonic, sleep
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, text

from app.auth import repository as accounts, security
from app.channels.image_repository import publish_slot, read_slot
from app.channels.images import image_key
from app.comments import repository as comments
from app.media.maintenance import _orphan

from test_auth_postgres import ORIGIN, PREFIX, application, assert_problem, csrf, engine, tracked_users
from test_postgres_foundation import TEST_PHC


@pytest.fixture
def social(application, engine, tracked_users):
    with engine.begin() as connection:
        actors = []
        for role in ("USER", "USER", "MODERATOR"):
            user_id = uuid4()
            username = f"user_{user_id.hex[:12]}"
            actor = accounts.create_account(
                connection, email=f"{username}@example.test", username=username,
                password_hash=TEST_PHC, user_id=user_id, role=role,
            )
            token = security.new_browser_token()
            accounts.replace_session(connection, user_id, security.token_hash(token), None)
            tracked_users.append(user_id)
            actors.append((actor, token))

        owner = actors[0][0]
        videos = []
        for visibility in ("PUBLIC", "PRIVATE"):
            video_id = connection.execute(text("""
                INSERT INTO public.videos
                    (channel_id, title, visibility, status, source_bytes, duration_ms, published_token)
                VALUES (:channel, 'Social integration test', :visibility, 'READY', 100, 4200, :token)
                RETURNING id
            """), dict(channel=owner.channel_id, visibility=visibility, token=uuid4())).scalar_one()
            connection.execute(text("""
                INSERT INTO public.video_variants (video_id, label, width, height, bandwidth_bps, segment_count)
                VALUES (:video, '320x240', 320, 240, 800000, 1)
            """), {"video": video_id})
            videos.append(f"{PREFIX}/videos/{video_id}")
    return actors, videos


def browser(application, token):
    client = TestClient(application, base_url=ORIGIN)
    client.cookies.set("yc_session", token)
    return client


def test_reactions_return_current_state_without_public_dislikes(application, social):
    (_, (viewer, token), _), (public, _) = social
    with TestClient(application, base_url=ORIGIN) as guest, browser(application, token) as client:
        assert_problem(guest.put(public + "/reaction", json={"kind": "LIKE"}), 401, "UNAUTHENTICATED")
        url = public + "/reaction"
        assert_problem(client.put(url, json={"kind": "LIKE"}), 403, "FORBIDDEN")
        headers = csrf(client)
        assert_problem(client.put(url, headers=headers, content="LIKE"), 415, "UNSUPPORTED_MEDIA_TYPE")
        assert_problem(client.put(url, headers=headers, json={"kind": "OTHER"}), 422, "INVALID_INPUT")
        for kind, count in (("LIKE", 1), ("LIKE", 1), ("DISLIKE", 0), ("LIKE", 1)):
            reply = client.put(url, headers=headers, json={"kind": kind})
            assert reply.status_code == 200, reply.text
            assert reply.json() == {"like_count": count, "my_reaction": kind}
            assert reply.headers["cache-control"] == "private, no-store"
            watch = guest.get(public).json()
            assert watch["like_count"] == count and watch["my_reaction"] is None
            assert "dislike_count" not in watch
            assert client.get(public).json()["my_reaction"] == kind

        for _ in range(2):
            assert client.delete(url, headers=headers).json() == {"like_count": 0, "my_reaction": None}
        assert client.get(public).json()["my_reaction"] is None


def test_comment_threads_tombstones_order_and_authorization(application, social, engine):
    ((owner, owner_token), (viewer, viewer_token), _), (public, private) = social
    path = public + "/comments"
    with browser(application, owner_token) as author, browser(application, viewer_token) as reader:
        owner_headers, reader_headers = csrf(author), csrf(reader)
        assert reader.get(path).json() == {"items": [], "next_cursor": None}

        def post(client, headers, text_, url=path, **fields):
            response = client.post(url, headers=headers, json={"content": text_, **fields})
            assert response.status_code == 201, response.text
            assert response.headers["cache-control"] == "private, no-store"
            return response.json()

        for invalid in (" ", "\x00", "x" * 4001):
            assert_problem(reader.post(path, headers=reader_headers, json={"content": invalid}), 422, "INVALID_INPUT")
        root = post(author, owner_headers, "<b>plain test text</b>")
        assert root["video_id"] == public.rsplit("/", 1)[-1]
        assert root["author"] == owner.username and root["content"] == "<b>plain test text</b>"
        assert root["created_at"] and root["updated_at"] and root["reply_count"] == 0
        assert root["parent_id"] is root["reply_to_id"] is None and not root["deleted"]

        another = post(author, owner_headers, "another thread")
        private_root = post(author, owner_headers, "another video", private + "/comments")
        branch = f"{path}/{root['id']}/replies"
        reply = post(reader, reader_headers, "first reply", branch, reply_to_id=root["id"])
        nested = post(reader, reader_headers, "reply to reply", branch, reply_to_id=reply["id"])
        sibling = post(author, owner_headers, "sibling reply", branch, reply_to_id=root["id"])
        assert nested["parent_id"] == nested["reply_to_id"] == reply["id"]
        assert nested["root_id"] == root["id"] and nested["depth"] == 2
        assert nested["reply_count"] == 0 and nested["reply_to_author"] == viewer.username
        assert reader.get(f"{path}/{reply['id']}/replies").status_code == 404
        for target, status in ((another, 422), (private_root, 404)):
            response = reader.post(branch, headers=reader_headers,
                                   json={"content": "invalid branch", "reply_to_id": target["id"]})
            assert response.status_code == status, response.text

        roots = reader.get(path, params={"limit": 1}).json()
        assert [item["id"] for item in roots["items"]] == [another["id"]]
        root_cursor = roots["next_cursor"]
        roots = reader.get(path, params={"limit": 1, "cursor": root_cursor}).json()
        assert [item["id"] for item in roots["items"]] == [root["id"]]
        assert roots["items"][0]["reply_count"] == 3 and roots["next_cursor"] is None
        assert author.get(path, params={"cursor": root_cursor}).status_code == 422
        assert reader.get(branch, params={"cursor": root_cursor}).status_code == 422
        replies = reader.get(branch, params={"limit": 1}).json()
        assert [item["id"] for item in replies["items"]] == [reply["id"]]
        assert replies["items"][0]["reply_count"] == 1
        replies = reader.get(branch, params={"cursor": replies["next_cursor"]}).json()
        assert [item["id"] for item in replies["items"]] == [nested["id"], sibling["id"]]

        root_url = f"{path}/{root['id']}"
        assert_problem(reader.delete(root_url, headers=reader_headers), 404, "NOT_FOUND")
        assert_problem(author.delete(f"{private}/comments/{root['id']}", headers=owner_headers), 404, "NOT_FOUND")
        assert reader.get(public).json()["comment_count"] == 5

        reply_url = f"{path}/{reply['id']}"
        for _ in range(2):
            assert reader.delete(reply_url, headers=reader_headers).status_code == 204
        removed, descendant, _ = reader.get(branch).json()["items"]
        assert removed["id"] == reply["id"] and removed["deleted"] and removed["reply_count"] == 1
        assert removed["author"] is removed["content"] is removed["reply_to_author"] is None
        assert removed["parent_id"] == removed["reply_to_id"] == root["id"]
        assert descendant["id"] == nested["id"] and descendant["reply_to_author"] is None
        assert reader.get(public).json()["comment_count"] == 4
        assert_problem(
            reader.post(branch, headers=reader_headers, json={"content": "deleted target", "reply_to_id": reply["id"]}),
            404, "NOT_FOUND",
        )

        for _ in range(2):
            assert author.delete(root_url, headers=owner_headers).status_code == 204
        root_page = reader.get(path, params={"cursor": root_cursor}).json()
        tombstone, = root_page["items"]
        assert tombstone["id"] == root["id"] and tombstone["deleted"] and tombstone["reply_count"] == 2
        assert tombstone["content"] is tombstone["author"] is tombstone["reply_to_author"] is None
        assert reader.get(public).json()["comment_count"] == 3
        new = post(reader, reader_headers, "still open", branch, reply_to_id=nested["id"])
        nested_url = f"{path}/{nested['id']}"
        edited = reader.patch(nested_url, headers=reader_headers, json={"content": "still editable"})
        assert edited.status_code == 200 and edited.json()["content"] == "still editable"

        new_url = f"{path}/{new['id']}"
        result = reader.delete(new_url, headers=reader_headers, params={"include_changes": "true"})
        assert result.status_code == 200
        assert result.json()["items"] == [
            {"id": new["id"], "deleted": True, "reply_count": 0},
            {"id": nested["id"], "deleted": False, "reply_count": 0},
            {"id": reply["id"], "deleted": True, "reply_count": 1},
            {"id": root["id"], "deleted": True, "reply_count": 2},
        ]
        assert reader.delete(nested_url, headers=reader_headers).status_code == 204
        assert [item["id"] for item in reader.get(branch).json()["items"]] == [sibling["id"]]
        assert author.delete(f"{path}/{sibling['id']}", headers=owner_headers).status_code == 204
        assert reader.get(path).json() == {"items": [another], "next_cursor": None}
        assert_problem(reader.get(branch), 404, "NOT_FOUND")
        assert reader.get(public).json()["comment_count"] == 1
        for url in (branch, f"{path}/{uuid4()}/replies"):
            assert_problem(reader.post(url, headers=reader_headers, json={
                "content": "pruned branch", "reply_to_id": another["id"],
            }), 404, "NOT_FOUND")
        with engine.connect() as connection:
            retained = connection.execute(text("""
                SELECT author_id, content, parent_id, root_id, deleted_at FROM public.comments WHERE id = :id
            """), {"id": nested["id"]}).mappings().one()
        assert retained["author_id"] == viewer.id and retained["content"] is None and retained["deleted_at"]
        assert str(retained["root_id"]) == root["id"] and str(retained["parent_id"]) == reply["id"]


def test_comment_reply_limit_and_keyset_pages_have_constant_query_count(application, social, engine):
    ((owner, token), _, _), (public, _) = social
    video_id = UUID(public.rsplit("/", 1)[-1])
    path = public + "/comments"
    with browser(application, token) as client:
        headers = csrf(client)
        root = client.post(path, headers=headers, json={"content": "Depth root"}).json()
        root_id = UUID(root["id"])
        branch = f"{path}/{root_id}/replies"
        previous = root["id"]
        chain = []
        for depth in range(1, 51):
            response = client.post(branch, headers=headers, json={
                "content": f"Depth {depth}", "reply_to_id": previous,
            })
            assert response.status_code == 201, response.text
            node = response.json()
            assert node["depth"] == depth and node["parent_id"] == previous
            chain.append(node["id"])
            previous = node["id"]

        over_limit = client.post(branch, headers=headers, json={"content": "Depth 51", "reply_to_id": previous})
        assert_problem(over_limit, 422, "INVALID_INPUT")
        assert "50" in over_limit.json()["message"]

        with engine.begin() as connection:
            rows = [comments.add_comment(connection, video_id, owner.id, f"Sibling {i}", root_id, root_id)
                    for i in range(55)]
        assert all(row["depth"] == 1 for row in rows)
        sibling_ids = [str(row["id"]) for row in rows]

        first = client.get(branch, params={"limit": 50}).json()
        assert [node["id"] for node in first["items"]] == chain
        cursor = first["next_cursor"]
        assert cursor
        assert client.delete(f"{path}/{chain[-1]}", headers=headers).status_code == 204
        added = client.post(branch, headers=headers, json={"content": "Later sibling", "reply_to_id": root["id"]}).json()

        remaining = []
        while cursor:
            response = client.get(branch, params={"limit": 11, "cursor": cursor})
            assert response.status_code == 200
            page = response.json()
            assert 0 < len(page["items"]) <= 11
            remaining.extend(node["id"] for node in page["items"])
            cursor = page["next_cursor"]
        assert remaining == [*sibling_ids, added["id"]]
        assert len(set(chain + remaining)) == 106

        query_sizes = []

        def observe(*_):
            query_sizes.append(1)

        with engine.connect() as connection:
            event.listen(connection, "before_cursor_execute", observe)
            for size in (1, 21, 100):
                query_sizes.clear()
                records = comments.list_comments(connection, video_id, owner.id, root_id, size, None)
                assert len(records) == size
                assert len(query_sizes) == 1


def test_private_and_hidden_comment_threads_obey_access_and_csrf(application, social, engine):
    ((owner, owner_token), (viewer, viewer_token), (staff, staff_token)), (_, private) = social
    private_id = UUID(private.rsplit("/", 1)[-1])
    with browser(application, owner_token) as author, browser(application, viewer_token) as reader, \
         browser(application, staff_token) as moderator, TestClient(application, base_url=ORIGIN) as guest:
        headers = csrf(author)
        collections = private + "/comments"
        root = author.post(collections, headers=headers, json={"content": "Private text"}).json()
        root_url = collections + "/" + root["id"]
        replies = root_url + "/replies"
        original = {"content": "A reply", "reply_to_id": root["id"]}

        assert_problem(guest.get(collections), 404, "NOT_FOUND")
        assert_problem(guest.get(replies), 404, "NOT_FOUND")
        assert_problem(guest.post(replies, json=original), 401, "UNAUTHENTICATED")
        assert_problem(author.post(replies, json=original), 403, "FORBIDDEN")
        assert_problem(author.delete(root_url, params={"include_changes": True}), 403, "FORBIDDEN")
        for client in (reader, moderator):
            assert_problem(client.get(collections), 404, "NOT_FOUND")
            assert_problem(client.get(replies), 404, "NOT_FOUND")
            assert_problem(client.post(replies, headers=csrf(client), json=original), 404, "NOT_FOUND")

        with engine.begin() as connection:
            connection.execute(text("""
                INSERT INTO public.video_access_grants (video_id, user_id) VALUES (:video, :viewer), (:video, :staff)
            """), dict(video=private_id, viewer=viewer.id, staff=staff.id))
        assert moderator.get(replies).json() == {"items": [], "next_cursor": None}
        reply = reader.post(replies, headers=csrf(reader), json=original)
        assert reply.status_code == 201
        assert_problem(moderator.delete(root_url, headers=csrf(moderator), params={"include_changes": True}),
                       404, "NOT_FOUND")
        assert author.delete(root_url, headers=headers, params={"include_changes": True}).json() == {
            "items": [{"id": root["id"], "deleted": True, "reply_count": 1}],
        }
        live_reply = reader.get(replies).json()["items"][0]
        assert live_reply["reply_to_author"] is None and live_reply["content"] == original["content"]

        with engine.begin() as connection:
            connection.execute(text("UPDATE public.videos SET moderation = 'HIDDEN' WHERE id = :video"),
                               {"video": private_id})
        reply_url = collections + "/" + live_reply["id"]
        for client in (author, reader, moderator):
            token = csrf(client)
            for url in (collections, replies, private):
                assert_problem(client.get(url), 404, "NOT_FOUND")
            assert_problem(client.post(replies, headers=token, json=original), 404, "NOT_FOUND")
            assert_problem(client.patch(reply_url, headers=token, json={"content": "hidden edit"}), 404, "NOT_FOUND")
            assert_problem(client.delete(reply_url, headers=token, params={"include_changes": True}), 404, "NOT_FOUND")


def test_comment_edits_require_live_authorized_target_and_preserve_identity(application, social):
    ((owner, owner_token), (viewer, viewer_token), _), (public, private) = social
    with browser(application, owner_token) as author, browser(application, viewer_token) as reader, \
         TestClient(application, base_url=ORIGIN) as guest:
        owner_headers, reader_headers = csrf(author), csrf(reader)
        path = public + "/comments"
        root = author.post(path, headers=owner_headers, json={"content": "Root"}).json()
        root_url = f"{path}/{root['id']}"
        branch = root_url + "/replies"
        reply_ = reader.post(branch, headers=reader_headers, json={
            "content": "Reply", "reply_to_id": root["id"],
        }).json()
        reply_url = f"{path}/{reply_['id']}"
        payload = {"content": "  Edited comment  "}
        assert_problem(guest.patch(root_url, json=payload), 401, "UNAUTHENTICATED")
        assert_problem(author.patch(root_url, json=payload), 403, "FORBIDDEN")
        assert_problem(
            author.patch(root_url, headers=dict(owner_headers, Origin="http://example.test"), json=payload),
            403, "FORBIDDEN",
        )
        assert_problem(author.patch(root_url, headers=owner_headers, content="plain text"),
                       415, "UNSUPPORTED_MEDIA_TYPE")
        for invalid in ({}, {"content": None}, {"content": 123}, {"content": " "}, {"content": "\x00"},
                        {"content": "x" * 4001}, {"content": "text", "parent_id": root["id"]}):
            assert_problem(author.patch(root_url, headers=owner_headers, json=invalid), 422, "INVALID_INPUT")
        assert_problem(reader.patch(root_url, headers=reader_headers, json=payload), 404, "NOT_FOUND")
        assert_problem(author.patch(f"{private}/comments/{root['id']}", headers=owner_headers, json=payload),
                       404, "NOT_FOUND")

        for client, headers, url, previous, count in (
            (author, owner_headers, root_url, root, 1),
            (reader, reader_headers, reply_url, reply_, 0),
        ):
            updated = client.patch(url, headers=headers, json=payload)
            assert updated.status_code == 200 and updated.headers["cache-control"] == "private, no-store"
            body = updated.json()
            assert datetime.fromisoformat(body["updated_at"]) > datetime.fromisoformat(previous["updated_at"])
            assert body == previous | payload | {"updated_at": body["updated_at"], "reply_count": count}
            assert client.patch(url, headers=headers, json=payload).json() == body
        assert reader.get(branch).json()["items"][0]["content"] == payload["content"]
        assert reader.delete(reply_url, headers=reader_headers).status_code == 204
        assert_problem(reader.patch(reply_url, headers=reader_headers, json=payload), 404, "NOT_FOUND")

        grant = f"{PREFIX}/me/videos/{private.rsplit('/', 1)[-1]}/grants/{viewer.username}"
        assert author.put(grant, headers=owner_headers).status_code == 204
        private_comment = reader.post(private + "/comments", headers=reader_headers, json={"content": "Private"}).json()
        private_url = private + "/comments/" + private_comment["id"]
        assert reader.patch(private_url, headers=reader_headers, json=payload).status_code == 200
        assert author.delete(grant, headers=owner_headers).status_code == 204
        assert_problem(reader.patch(private_url, headers=reader_headers, json={"content": "Revoked"}), 404, "NOT_FOUND")
        assert author.get(private + "/comments").json()["items"][0]["content"] == payload["content"]


def wait_for_lock(engine, query, expected=1):
    deadline = monotonic() + 2
    with engine.connect() as connection:
        while monotonic() < deadline:
            blocked = connection.execute(text("""
                SELECT count(*) FROM pg_stat_activity
                WHERE datname = current_database() AND wait_event_type = 'Lock'
                  AND ltrim(query, ' ' || chr(9) || chr(10)) LIKE :query
            """), {"query": query}).scalar_one()
            if blocked >= expected:
                return
            connection.commit()
            sleep(0.02)
    pytest.fail(f"{expected} statements matching {query!r} did not wait for the row lock")


def wait_for_video_lock(engine):
    wait_for_lock(engine, "SELECT id FROM public.videos WHERE id = % FOR SHARE")


@pytest.mark.parametrize("root_deleted_first", [False, True])
def test_root_delete_serializes_against_reply_creation_and_edit(
    application, social, engine, root_deleted_first,
):
    ((owner, owner_token), (viewer, viewer_token), _), (public, _) = social
    video_id = UUID(public.rsplit("/", 1)[-1])
    path = public + "/comments"
    with browser(application, owner_token) as author, browser(application, viewer_token) as reader, \
         ThreadPoolExecutor(max_workers=2) as workers:
        owner_headers, reader_headers = csrf(author), csrf(reader)
        root = author.post(path, headers=owner_headers, json={"content": "Root"}).json()
        root_id = UUID(root["id"])
        root_url = f"{path}/{root_id}"
        branch_url = root_url + "/replies"
        reply_ = reader.post(branch_url, headers=reader_headers, json={
            "content": "Before", "reply_to_id": root["id"],
        }).json()
        reply_id = UUID(reply_["id"])
        reply_url = f"{path}/{reply_id}"

        with engine.begin() as connection:
            if root_deleted_first:
                comments.delete_comment(connection, video_id, root_id, owner.id)
                pending_edit = workers.submit(reader.patch, reply_url, headers=reader_headers, json={"content": "After"})
                pending_reply = workers.submit(reader.post, branch_url, headers=reader_headers, json={
                    "content": "New reply", "reply_to_id": root["id"],
                })
                wait_for_lock(engine, "SELECT id FROM public.comments WHERE video_id = %FOR NO KEY UPDATE%", expected=2)
                assert not pending_edit.done() and not pending_reply.done()
            else:
                comments.update_comment(connection, video_id, reply_id, viewer.id, "After")
                comments.add_comment(connection, video_id, viewer.id, "New reply", root_id, root_id)
                pending_delete = workers.submit(author.delete, root_url, headers=owner_headers)
                wait_for_lock(engine, "SELECT id FROM public.comments WHERE video_id = %FOR NO KEY UPDATE%")
                assert not pending_delete.done()

        if root_deleted_first:
            assert pending_edit.result(timeout=4).status_code == 200
            assert_problem(pending_reply.result(timeout=4), 404, "NOT_FOUND")
            expected = ["After"]
        else:
            assert pending_delete.result(timeout=4).status_code == 204
            expected = ["After", "New reply"]

        assert reader.get(branch_url).status_code == 200
        assert reader.get(public).json()["comment_count"] == len(expected)
        with engine.connect() as connection:
            retained = connection.execute(text("""
                SELECT content FROM public.comments
                WHERE video_id = :video_id AND parent_id = :root_id AND deleted_at IS NULL
                ORDER BY content
            """), {"video_id": video_id, "root_id": root_id}).scalars().all()
        assert retained == expected


def test_reaction_and_comment_check_access_after_waiting_for_video_lock(application, social, engine):
    (_, (viewer, token), _), (public, private) = social
    private_id = private.rsplit("/", 1)[-1]
    public_id = public.rsplit("/", 1)[-1]
    with engine.begin() as connection:
        connection.execute(text("""
            INSERT INTO public.video_access_grants (video_id, user_id) VALUES (:video, :viewer)
        """), {"video": private_id, "viewer": viewer.id})
    with browser(application, token) as client, ThreadPoolExecutor(max_workers=2) as workers:
        headers = csrf(client)
        like = client.put(private + "/reaction", headers=headers, json={"kind": "LIKE"})
        assert like.status_code == 200, like.text
        comment = client.post(private + "/comments", headers=headers, json={"content": "Before revocation"})
        assert comment.status_code == 201, comment.text
        edit_url = f"{private}/comments/{comment.json()['id']}"
        with engine.begin() as connection:
            connection.execute(text("SELECT id FROM public.videos WHERE id=:id FOR UPDATE"), {"id": private_id})
            connection.execute(text("DELETE FROM public.video_access_grants WHERE video_id=:id"), {"id": private_id})
            blocked = workers.submit(client.put, private + "/reaction", headers=headers, json={"kind": "DISLIKE"})
            edit = workers.submit(client.patch, edit_url, headers=headers, json={"content": "After revocation"})
            wait_for_lock(engine, "SELECT id FROM public.videos WHERE id = % FOR SHARE", expected=2)
            assert not blocked.done() and not edit.done()
        assert_problem(blocked.result(timeout=4), 404, "NOT_FOUND")
        assert_problem(edit.result(timeout=4), 404, "NOT_FOUND")
        assert_problem(client.delete(private + "/reaction", headers=headers), 404, "NOT_FOUND")
        assert_problem(client.get(private + "/comments"), 404, "NOT_FOUND")
        with engine.connect() as connection:
            reaction = connection.execute(text("""
                SELECT kind FROM public.video_reactions WHERE video_id = :video
            """), {"video": private_id}).scalar_one()
            assert reaction == "LIKE"
            content = connection.execute(text("""
                SELECT content FROM public.comments WHERE video_id = :video
            """), {"video": private_id}).scalar_one()
            assert content == "Before revocation"

        with engine.begin() as connection:
            connection.execute(text("SELECT id FROM public.videos WHERE id=:id FOR UPDATE"), {"id": public_id})
            connection.execute(text("UPDATE public.videos SET moderation='HIDDEN' WHERE id=:id"), {"id": public_id})
            blocked = workers.submit(client.post, public + "/comments", headers=headers, json={"content": "delayed"})
            wait_for_video_lock(engine)
            assert not blocked.done()
        assert_problem(blocked.result(timeout=4), 404, "NOT_FOUND")
        assert_problem(client.get(public + "/comments"), 404, "NOT_FOUND")
        with engine.connect() as connection:
            count = connection.execute(text("""
                SELECT count(*) FROM public.comments WHERE video_id = :video
            """), {"video": public_id}).scalar_one()
            assert count == 0


def test_parallel_subscriptions_and_owner_bound_profile_changes(application, social):
    ((owner, owner_token), (_, viewer_token), (_, other_token)), _ = social
    base = f"{PREFIX}/channels/{owner.username}"
    endpoint = base + "/subscription"
    profile_endpoint = f"{PREFIX}/me/channel"
    with browser(application, owner_token) as author, browser(application, viewer_token) as viewer, \
         browser(application, other_token) as other, ThreadPoolExecutor(max_workers=4) as workers:
        owner_headers, viewer_headers, other_headers = csrf(author), csrf(viewer), csrf(other)
        for method in (author.put, author.delete):
            assert_problem(method(endpoint, headers=owner_headers), 403, "FORBIDDEN")
        assert_problem(viewer.put(endpoint), 403, "FORBIDDEN")

        pending = [workers.submit(viewer.put, endpoint, headers=viewer_headers) for _ in range(4)]
        for request in pending:
            assert request.result(timeout=4).json() == {"subscribed": True, "subscriber_count": 1}
        assert other.put(endpoint, headers=other_headers).json() == {"subscribed": True, "subscriber_count": 2}
        assert viewer.get(base).json()["subscribed"] is True
        for _ in range(2):
            assert viewer.delete(endpoint, headers=viewer_headers).json() == {"subscribed": False, "subscriber_count": 1}
        assert viewer.get(base).json()["subscriber_count"] == 1

        assert_problem(author.patch(profile_endpoint, json={"display_name": "Name"}), 403, "FORBIDDEN")
        for invalid in ({}, {"display_name": "  "}, {"description": None},
                        {"display_name": "x" * 81}, {"username": owner.username}, {"description": "\x00"}):
            assert_problem(viewer.patch(profile_endpoint, headers=viewer_headers, json=invalid), 422, "INVALID_INPUT")
        response = viewer.patch(profile_endpoint, headers=viewer_headers, json={"display_name": "Viewer only"})
        assert response.status_code == 200, response.text
        assert response.json()["username"] != owner.username
        assert author.get(base).json()["display_name"] == owner.username
        response = author.patch(profile_endpoint, headers=owner_headers, json={"display_name": "Owner name"})
        assert response.status_code == 200, response.text
        assert response.json()["display_name"] == "Owner name"
        response = author.patch(profile_endpoint, headers=owner_headers, json={"description": "New description"})
        assert response.json() == author.get(base).json()
        assert response.json()["description"] == "New description"
        assert response.json()["display_name"] == "Owner name"


def test_subscription_pages_scope_order_filtering_and_query_count(application, social, engine, tracked_users):
    ((owner, _), (viewer, viewer_token), (empty, other_token)), (public, private) = social
    known_at = datetime(2026, 11, 29, 9, tzinfo=timezone.utc)
    newer = known_at + timedelta(seconds=1)
    public_id, private_id = (UUID(path.rsplit("/", 1)[-1]) for path in (public, private))
    with engine.begin() as connection:
        user_id = uuid4()
        username = f"user_{user_id.hex[:12]}"
        secondary = accounts.create_account(
            connection, email=f"{username}@example.test", username=username,
            password_hash=TEST_PHC, user_id=user_id, role=role,
        )
        tracked_users.append(user_id)

        def add_video(channel_id, *, status="READY", moderation="VISIBLE", at=known_at):
            ready = status == "READY"
            return connection.execute(text("""
                INSERT INTO public.videos (
                    channel_id, title, visibility, status, moderation, created_at,
                    source_bytes, duration_ms, published_token, deleted_at
                ) VALUES (
                    :channel, :title, 'PUBLIC', :status, :moderation, :at,
                    :bytes, :duration, :published, :deleted
                ) RETURNING id
            """), dict(channel=channel_id, title=f"Video {status} {moderation}", status=status, moderation=moderation,
                       at=at, bytes=None if status == "DELETED" else 1234, duration=4200 if ready else None,
                       published=uuid4() if ready else None, deleted=at if status == "DELETED" else None)).scalar_one()

        public_ids = [public_id] + [add_video(owner.channel_id) for _ in range(9)]
        secondary_id = add_video(secondary.channel_id, at=newer)
        own_video = add_video(viewer.channel_id, at=newer)
        for additional in ({"moderation": "HIDDEN"}, {"status": "QUEUED"}, {"status": "DELETED"}):
            add_video(owner.channel_id, at=newer, **additional)
        connection.execute(
            text("UPDATE public.videos SET created_at = :at WHERE id = :id"), dict(id=public_id, at=known_at),
        )
        connection.execute(
            text("INSERT INTO public.video_access_grants (video_id, user_id) VALUES (:id, :viewer)"),
            dict(id=private_id, viewer=viewer.id),
        )
        for actor, channel in ((viewer, owner), (viewer, empty), (viewer, secondary), (empty, viewer)):
            connection.execute(text("""
                INSERT INTO public.subscriptions (subscriber_id, channel_id, created_at)
                VALUES (:subscriber, :channel, :at)
            """), dict(subscriber=actor.id, channel=channel.channel_id, at=known_at))

    route = f"{PREFIX}/me/subscriptions"
    feed = route + "/videos"
    directory = PREFIX + "/videos"
    expected_channels = [str(id_) for id_ in sorted(
        (owner.channel_id, empty.channel_id, secondary.channel_id), reverse=True,
    )]
    expected_videos = [str(id_) for id_ in sorted(public_ids, reverse=True)]

    def channel_ids(page):
        return [item["channel"]["id"] for item in page["items"]]

    def video_ids(page):
        return [item["id"] for item in page["items"]]

    with browser(application, viewer_token) as client, browser(application, other_token) as other, \
         TestClient(application, base_url=ORIGIN) as guest:
        assert_problem(guest.get(route), 401, "UNAUTHENTICATED")
        assert_problem(guest.get(feed), 401, "UNAUTHENTICATED")
        assert_problem(client.get(route, params={"limit": 21}), 422, "INVALID_INPUT")
        assert_problem(client.get(feed, params={"limit": 51}), 422, "INVALID_INPUT")
        assert_problem(client.get(feed, params={"cursor": "invalid"}), 422, "INVALID_INPUT")
        assert channel_ids(other.get(route).json()) == [str(viewer.channel_id)]
        assert video_ids(other.get(feed).json()) == [str(own_video)]

        statements = []

        def count_statements(_connection, _cursor, statement, _parameters, _context, _executemany):
            if not statement.lstrip().startswith("WITH expired AS"):
                statements.append(statement)

        app_engine = application.state.engine
        event.listen(app_engine, "before_cursor_execute", count_statements)
        try:
            for url in (route, feed):
                for limit in (1, 10):
                    statements.clear()
                    response = client.get(url, params={"limit": limit})
                    assert response.status_code == 200 and response.headers["cache-control"] == "private, no-store"
                    # Session lookup plus one bounded page query.
                    assert len(statements) == 2, statements
        finally:
            event.remove(app_engine, "before_cursor_execute", count_statements)

        all_channels = client.get(route).json()
        assert all_channels["next_cursor"] is None and channel_ids(all_channels) == expected_channels
        entry = {item["channel"]["id"]: item for item in all_channels["items"]}
        assert entry[str(empty.channel_id)]["videos"] == {"items": [], "next_cursor": None}
        owner_entry = entry[str(owner.channel_id)]
        profile = client.get(f"{PREFIX}/channels/{owner.username}").json()
        assert owner_entry["channel"] == profile and profile["subscribed"] is True
        assert video_ids(owner_entry["videos"]) == expected_videos[:8]
        assert all(card["visibility"] == "PUBLIC" for card in owner_entry["videos"]["items"])
        nested_params = {"cursor": owner_entry["videos"]["next_cursor"], "channel_id": str(owner.channel_id)}
        rest = client.get(directory, params=nested_params).json()
        assert video_ids(rest) == expected_videos[8:] and rest["next_cursor"] is None
        assert_problem(other.get(directory, params=nested_params), 422, "INVALID_INPUT")
        assert_problem(client.get(directory, params=nested_params | {"q": "Video"}), 422, "INVALID_INPUT")

        channels = client.get(route, params={"limit": 1}).json()
        videos = client.get(feed, params={"limit": 1}).json()
        assert channel_ids(channels) == expected_channels[:1]
        assert video_ids(videos) == [str(secondary_id)]
        channel_cursor = {"cursor": channels["next_cursor"]}
        video_cursor = {"cursor": videos["next_cursor"]}
        for actor, path, token in ((client, feed, channel_cursor), (client, route, video_cursor),
                                   (other, route, channel_cursor), (other, feed, video_cursor)):
            assert_problem(actor.get(path, params=token), 422, "INVALID_INPUT")
        assert channel_ids(client.get(route, params=channel_cursor).json()) == expected_channels[1:]
        rest = client.get(feed, params=video_cursor).json()
        assert video_ids(rest) == expected_videos and rest["next_cursor"] is None

        headers = csrf(client)
        subscription = f"{PREFIX}/channels/{owner.username}/subscription"
        assert client.delete(subscription, headers=headers).status_code == 200
        assert str(owner.channel_id) not in channel_ids(client.get(route).json())
        assert video_ids(client.get(feed).json()) == [str(secondary_id)]
        assert client.get(feed, params=video_cursor).json() == {"items": [], "next_cursor": None}
        assert client.put(subscription, headers=headers).status_code == 200
        assert client.get(route).json()["items"][0] == owner_entry
        assert video_ids(client.get(feed).json()) == [str(secondary_id), *expected_videos]


def test_image_slot_cas_and_reaping_use_the_current_database_pointer(engine, social):
    ((owner, _), (other, _), _), _ = social
    old, next_token, late_token = uuid4(), uuid4(), uuid4()
    with engine.connect() as connection:
        slot = read_slot(connection, owner.id, "avatar")
    assert slot.token is None
    with engine.begin() as connection:
        assert not publish_slot(connection, other.id, "avatar", slot, old)
        assert publish_slot(connection, owner.id, "avatar", slot, old)
        assert not publish_slot(connection, owner.id, "avatar", slot, late_token)
    with engine.begin() as connection:
        fresh = read_slot(connection, owner.id, "avatar")
        assert fresh.token == old
        assert publish_slot(connection, owner.id, "avatar", fresh, next_token)

    earlier = datetime.now(timezone.utc) - timedelta(hours=3)
    assert _orphan(engine, image_key(slot.channel_id, "avatar", old), earlier)
    assert not _orphan(engine, image_key(slot.channel_id, "avatar", next_token), earlier)
    assert not _orphan(engine, image_key(slot.channel_id, "avatar", late_token), datetime.now(timezone.utc))
