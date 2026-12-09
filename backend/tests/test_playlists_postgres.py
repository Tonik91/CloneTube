"""Playlist HTTP contracts against the migrated PostgreSQL application database."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from test_auth_postgres import ORIGIN, PREFIX, application, assert_problem, csrf, engine, tracked_users
from test_social_postgres import browser, social
from test_video_management_postgres import assert_no_content, studio_url


PLAYLISTS = f"{PREFIX}/playlists"


def id_of(url):
    return url.rsplit("/", 1)[-1]


def create_playlist(client, headers, visibility="PUBLIC", title="Подборка"):
    response = client.post(PLAYLISTS, headers=headers, json={"title": title, "visibility": visibility})
    assert response.status_code == 201, response.text
    assert response.headers["cache-control"] == "private, no-store"
    data = response.json()
    assert set(data) == {"id", "channel_id", "title", "description", "visibility", "created_at"}
    assert (data["title"], data["visibility"], data["description"]) == (title, visibility, "")
    return f"{PLAYLISTS}/{data['id']}", data


def items(client, path, **params):
    response = client.get(path, params=params)
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "private, no-store"
    page = response.json()
    assert set(page) == {"items", "next_cursor"}
    return page


def ordered_ids(client, path):
    return [item["id"] for item in items(client, path)["items"]]


@pytest.fixture
def playlist_data(social, engine):
    actors, (first, private) = social
    owner = actors[0][0]
    with engine.begin() as connection:
        third = connection.execute(text("""
            INSERT INTO public.videos
                (channel_id, title, visibility, status, source_bytes, duration_ms, published_token)
            VALUES (:channel, 'Playlist integration test', 'PUBLIC', 'READY', 100, 3400, :token)
            RETURNING id
        """), dict(channel=owner.channel_id, token=uuid4())).scalar_one()
        connection.execute(text("""
            INSERT INTO public.video_variants (video_id, label, width, height, bandwidth_bps, segment_count)
            VALUES (:id, '320x240', 320, 240, 800000, 1)
        """), {"id": third})
    yield actors, (first, private, f"{PREFIX}/videos/{third}")
    with engine.begin() as connection:
        connection.execute(text("""
            DELETE FROM public.playlists WHERE channel_id = ANY(CAST(:ids AS uuid[]))
        """), {"ids": [actor.channel_id for actor, _ in actors]})


def test_playlist_metadata_scope_and_mutation_checks(application, playlist_data, engine):
    ((owner, owner_token), (_, outsider_token), (staff, staff_token)), _ = playlist_data
    with engine.begin() as connection:
        connection.execute(text("UPDATE public.users SET role = 'ADMIN' WHERE id = :id"), {"id": staff.id})
    listing = f"{PREFIX}/channels/{owner.username}/playlists"
    create = {"title": "Публичный список", "visibility": "PUBLIC"}
    with (
        browser(application, owner_token) as client,
        browser(application, outsider_token) as outsider,
        browser(application, staff_token) as admin,
        TestClient(application, base_url=ORIGIN) as guest,
    ):
        headers = csrf(client)
        assert_problem(guest.post(PLAYLISTS, json=create), 401, "UNAUTHENTICATED")
        assert_problem(client.post(PLAYLISTS, json=create), 403, "FORBIDDEN")
        assert_problem(
            client.post(PLAYLISTS, headers=headers | {"Origin": "null"}, json=create), 403, "FORBIDDEN",
        )
        assert_problem(
            client.post(PLAYLISTS, headers=headers, content="text"), 415, "UNSUPPORTED_MEDIA_TYPE",
        )
        for bad in ({"title": " \n"}, {"title": "x" * 121}, {"description": "\x00"}, {"visibility": "OTHER"}):
            assert_problem(client.post(PLAYLISTS, headers=headers, json=create | bad), 422, "INVALID_INPUT")

        public_path, public = create_playlist(client, headers)
        private_path, private = create_playlist(client, headers, "PRIVATE")
        assert public["channel_id"] == private["channel_id"] == str(owner.channel_id)

        first = items(client, listing, limit=1)
        assert first["items"] == [private]
        token = first["next_cursor"]
        assert token
        assert items(client, listing, cursor=token) == {"items": [public], "next_cursor": None}
        assert_problem(guest.get(listing, params={"cursor": token}), 422, "INVALID_INPUT")
        for viewer in (guest, outsider, admin):
            assert items(viewer, listing) == {"items": [public], "next_cursor": None}
            assert viewer.get(public_path).json() == public
            for path in (private_path, f"{private_path}/items"):
                assert_problem(viewer.get(path), 404, "NOT_FOUND")
        for viewer in (outsider, admin):
            foreign_headers = csrf(viewer)
            assert_problem(viewer.patch(public_path, headers=foreign_headers, json={"title": "Другое"}), 404, "NOT_FOUND")
            assert_problem(viewer.delete(private_path, headers=foreign_headers), 404, "NOT_FOUND")

        for patch in ({}, {"title": None}, {"extra": True}, {"description": "x" * 2001}):
            assert_problem(client.patch(public_path, headers=headers, json=patch), 422, "INVALID_INPUT")
        patch = {"title": "Новое название", "description": "Описание", "visibility": "PRIVATE"}
        assert client.patch(public_path, headers=headers, json=patch).json() == public | patch
        assert items(guest, listing) == {"items": [], "next_cursor": None}
        assert_problem(guest.get(public_path), 404, "NOT_FOUND")
        assert client.patch(public_path, headers=headers, json={"visibility": "PUBLIC"}).json() == (
            public | patch | {"visibility": "PUBLIC"}
        )
        assert_no_content(client.delete(private_path, headers=headers))
        assert_problem(client.get(private_path), 404, "NOT_FOUND")
        assert_problem(client.delete(private_path, headers=headers), 404, "NOT_FOUND")


def test_item_acl_cursor_order_and_cleanup(application, playlist_data, engine):
    ((video_owner, video_owner_token), (playlist_owner, playlist_owner_token), (_, other_token)), videos = playlist_data
    first, private, last = map(id_of, videos)
    with (
        browser(application, playlist_owner_token) as owner,
        browser(application, video_owner_token) as studio,
        browser(application, other_token) as other,
        TestClient(application, base_url=ORIGIN) as guest,
    ):
        headers = csrf(owner)
        studio_headers = csrf(studio)
        path, _ = create_playlist(owner, headers)
        links = f"{path}/items"
        grant = f"{studio_url(videos[1])}/grants/{playlist_owner.username}"
        denied = owner.put(f"{links}/{private}", headers=headers)
        assert_problem(denied, 404, "NOT_FOUND")
        assert owner.put(f"{links}/{uuid4()}", headers=headers).json() == denied.json()
        assert_problem(other.put(f"{links}/{first}", headers=csrf(other)), 404, "NOT_FOUND")
        assert_no_content(studio.put(grant, headers=studio_headers))
        for video in (first, private, last, first):
            assert_no_content(owner.put(f"{links}/{video}", headers=headers))
        assert ordered_ids(owner, links) == [first, private, last]

        first_page = items(guest, links, limit=1)
        first_card = first_page["items"][0]
        assert first_card["id"] == first
        assert set(first_card) == {
            "id", "channel_id", "channel_name", "channel_username", "title",
            "visibility", "duration_ms", "views_count", "thumbnail_url", "created_at",
        }
        assert first_card["channel_username"] == video_owner.username
        assert first_card["thumbnail_url"] == f"{videos[0]}/thumbnail.jpg"
        token = first_page["next_cursor"]
        assert token
        assert_problem(owner.get(links, params={"cursor": token}), 422, "INVALID_INPUT")
        assert_problem(guest.get(links, params={"cursor": "bad"}), 422, "INVALID_INPUT")
        owner_token = items(owner, links, limit=1)["next_cursor"]

        assert_no_content(studio.delete(grant, headers=studio_headers))
        assert_problem(owner.get(links, params={"cursor": owner_token}), 409, "CONFLICT")
        assert_problem(owner.put(f"{links}/{first}/position", headers=headers, json={"before_video_id": private}),
                       404, "NOT_FOUND")
        assert_no_content(owner.delete(f"{path}/unavailable-items", headers=headers))
        assert_no_content(owner.delete(f"{path}/unavailable-items", headers=headers))
        assert_no_content(owner.delete(f"{links}/{private}", headers=headers))
        # Hidden-only changes preserve both the guest's cursor and the returned page.
        assert items(guest, links, limit=1) == first_page
        tail = items(guest, links, cursor=token)
        assert [item["id"] for item in tail["items"]] == [last]
        assert tail["next_cursor"] is None
        assert_no_content(studio.put(grant, headers=studio_headers))
        assert ordered_ids(owner, links) == [first, last]
        assert_no_content(owner.put(f"{links}/{private}", headers=headers))
        assert_no_content(studio.delete(grant, headers=studio_headers))
        assert_no_content(owner.delete(f"{links}/{private}", headers=headers))
        assert_no_content(studio.put(grant, headers=studio_headers))
        assert ordered_ids(owner, links) == [first, last]

        move = f"{links}/{first}/position"
        assert_problem(owner.put(move, headers=headers, json={"before_video_id": first}), 422, "INVALID_INPUT")
        assert_problem(owner.put(move, headers=headers, json={}), 422, "INVALID_INPUT")
        assert_problem(owner.put(move, headers=headers, content="null"), 415, "UNSUPPORTED_MEDIA_TYPE")
        assert_no_content(owner.put(move, headers=headers, json={"before_video_id": None}))
        assert_problem(guest.get(links, params={"cursor": token}), 409, "CONFLICT")
        assert ordered_ids(guest, links) == [last, first]
        assert_no_content(owner.put(move, headers=headers, json={"before_video_id": last}))
        assert ordered_ids(guest, links) == [first, last]
        assert owner.patch(path, headers=headers, json={"visibility": "PRIVATE"}).status_code == 200
        assert_problem(guest.get(links, params={"cursor": token}), 404, "NOT_FOUND")
        assert owner.patch(path, headers=headers, json={"visibility": "PUBLIC"}).status_code == 200

        assert studio.patch(studio_url(videos[0]), headers=studio_headers, json={"visibility": "PRIVATE"}).status_code == 200
        assert ordered_ids(owner, links) == [last]
        assert studio.patch(studio_url(videos[0]), headers=studio_headers, json={"visibility": "PUBLIC"}).status_code == 200
        with engine.begin() as connection:
            connection.execute(text("UPDATE public.videos SET moderation = 'HIDDEN' WHERE id = :id"), {"id": UUID(first)})
        assert ordered_ids(guest, links) == [last]
        assert_no_content(studio.delete(studio_url(videos[0]), headers=studio_headers))
        assert_problem(owner.put(f"{links}/{first}", headers=headers), 404, "NOT_FOUND")
        assert_no_content(owner.delete(f"{links}/{first}", headers=headers))

        assert_no_content(owner.delete(path, headers=headers))
        assert_problem(guest.get(links), 404, "NOT_FOUND")
        assert guest.get(videos[2]).status_code == 200


def test_concurrent_add_retry_and_reorder(application, playlist_data, engine):
    ((owner, owner_token), _, _), videos = playlist_data
    first, private, last = map(id_of, videos)
    with browser(application, owner_token) as client:
        headers = csrf(client)
        path, _ = create_playlist(client, headers)
        links = f"{path}/items"
        assert_no_content(client.put(f"{links}/{first}", headers=headers))
        assert_no_content(client.put(f"{links}/{last}", headers=headers))

        concurrent_start = Barrier(3, timeout=5)

        def put(path, payload=None):
            with browser(application, owner_token) as actor:
                actor_headers = csrf(actor)
                concurrent_start.wait()
                if payload is None:
                    return actor.put(path, headers=actor_headers)
                return actor.put(path, headers=actor_headers, json=payload)

        with ThreadPoolExecutor(max_workers=3) as jobs:
            futures = (
                jobs.submit(put, f"{links}/{private}"),
                jobs.submit(put, f"{links}/{private}"),
                jobs.submit(put, f"{links}/{last}/position", {"before_video_id": first}),
            )
            for future in futures:
                assert_no_content(future.result(timeout=8))
        assert ordered_ids(client, links) == [last, first, private]
        with engine.connect() as connection:
            stored = connection.execute(text("""
                SELECT position FROM public.playlist_items WHERE playlist_id = :id ORDER BY position
            """), {"id": UUID(id_of(path))}).scalars().all()
        assert stored == [1, 2, 3]
