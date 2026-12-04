"""Transactional demo bootstrap tests against a dedicated PostgreSQL database."""

from secrets import token_urlsafe
from uuid import uuid4

import pytest
from pydantic import Field
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.auth.repository import create_account
from app.auth.roles import ForbiddenRole
from app.auth.security import hash_password
from app.commands import bootstrap
from app.commands.bootstrap import AUTHOR_SLOTS, Account, BootstrapError
from app.comments.repository import delete_comment
from app.demo import social
from app.demo.catalog import LEGACY_CLIPS as CLIPS
from app.demo.catalog import NEW_CLIPS
from app.demo.install import open_installation
from app.demo.manifest import DemoError, lock_state, read_manifest, write_manifest
from app.demo.videos import create_card, find_video, replace_failed
from app.moderation.repository import list_reports
from app.playlists.repository import PlaylistNotFound, delete_playlist, list_items
from app.videos.management import set_grant, update_video
from app.videos.repository import get_watch_details, get_watchable_video

from test_postgres_foundation import TEST_PHC, connection, engine, sql


class _AccountWithRedactedPassword(Account):
    password: str = Field(min_length=12, max_length=128, repr=False)


@pytest.fixture
def installation(connection, tmp_path):
    tmp_path.chmod(0o700)
    assert sql(connection, "SELECT count(*) FROM clonetube_demo.installation").scalar_one() == 0
    accounts = []
    for role in ("USER", "MODERATOR", "ADMIN"):
        account_id = uuid4()
        username = f"demo_{account_id.hex[:10]}"
        account = _AccountWithRedactedPassword(
            id=account_id, username=username, email=f"{username}@example.test",
            password=token_urlsafe(32), role=role,
        )
        create_account(connection, email=account.email, username=account.username,
                       password_hash=TEST_PHC, user_id=account.id, role=role)
        accounts.append(account)
    with lock_state(tmp_path) as descriptor:
        manifest, complete = open_installation(connection, accounts, tmp_path, descriptor)
        assert not complete
        yield manifest, accounts, tmp_path, descriptor


def test_social_installation_is_atomic_and_uses_the_subject_access_policies(connection, installation, monkeypatch):
    manifest, accounts, state, descriptor = installation
    ids = {key: value.id for key, value in manifest.videos.items()}
    def mark_ready(video_id):
        sql(connection, """
            UPDATE public.videos SET status = 'READY', source_bytes = 180, published_token = gen_random_uuid(),
                   duration_ms = 4000, upload_expires_at = NULL
            WHERE id = :id
        """, id=video_id)

    for clip in CLIPS[:-1]:
        create_card(connection, clip, manifest.accounts[clip.owner], ids[clip.key])
        mark_ready(ids[clip.key])
    remaining = CLIPS[-1]
    create_card(connection, remaining, manifest.accounts[remaining.owner], ids[remaining.key])

    usernames = {account.role: account.username for account in accounts}
    with pytest.raises(DemoError, match="Ролики изменились"):
        social.finish_social(connection, manifest, usernames)

    mark_ready(ids[remaining.key])

    def fail_report(*args, **kwargs):
        raise RuntimeError("Simulated interruption after writing relationships")

    with monkeypatch.context() as patch:
        patch.setattr(social, "create_report", fail_report)
        with pytest.raises(RuntimeError, match="Simulated interruption"), connection.begin_nested():
            social.finish_social(connection, manifest, usernames)
    assert sql(connection, "SELECT completed_version FROM clonetube_demo.installation").scalar_one() == 0
    assert sql(connection, "SELECT count(*) FROM public.comments WHERE video_id = :id", id=ids["dawn"]).scalar_one() == 0

    user = manifest.accounts["USER"]
    moderator = manifest.accounts["MODERATOR"]
    admin = manifest.accounts["ADMIN"]
    sql(connection, "UPDATE public.channels SET display_name = 'Ручное имя' WHERE user_id = :id", id=user)
    sql(connection, "INSERT INTO public.video_reactions (video_id, user_id, kind) VALUES (:id, :author, 'DISLIKE')",
        id=ids["dawn"], author=moderator)
    social.finish_social(connection, manifest, usernames)
    assert sql(connection, "SELECT completed_version FROM clonetube_demo.installation").scalar_one() == 1
    assert sql(connection, "SELECT display_name FROM public.channels WHERE user_id = :id", id=user).scalar_one() == "Ручное имя"
    assert sql(connection, "SELECT count(*) FROM public.comments WHERE video_id = ANY(CAST(:ids AS uuid[]))",
               ids=list(ids.values())).scalar_one() == 18
    watch = get_watch_details(connection, ids["dawn"], moderator)
    assert (watch["comment_count"], watch["like_count"], watch["my_reaction"]) == (3, 1, "DISLIKE")
    assert get_watchable_video(connection, ids["shared"], user) is not None
    assert get_watchable_video(connection, ids["shared"], admin) is None
    assert get_watchable_video(connection, ids["closed"], user) is None
    assert get_watchable_video(connection, ids["closed"], moderator) is not None
    private_playlist = manifest.social["playlist:drafts"]
    visible, _ = list_items(connection, private_playlist, user, 10, None)
    assert visible == [ids["shared"], ids["dawn"], ids["garden"]]
    with pytest.raises(PlaylistNotFound):
        list_items(connection, private_playlist, admin, 10, None)
    assert len(list_reports(connection, moderator, "OPEN", 10, None)) == 2
    assert len(list_reports(connection, admin, "OPEN", 10, None)) == 2
    with pytest.raises(ForbiddenRole):
        list_reports(connection, user, "OPEN", 10, None)

    delete_playlist(connection, private_playlist, user)
    delete_comment(connection, ids["dawn"], manifest.social["comment:dawn:0"], moderator)
    update_video(connection, ids["dawn"], user, title="Пользовательская правка")
    set_grant(connection, ids["shared"], moderator, usernames["USER"], grant=False)
    new_hash = hash_password(token_urlsafe(32))
    sql(connection, "UPDATE public.users SET password_hash = :hash, role = 'MODERATOR' WHERE id = :id",
        hash=new_hash, id=user)
    reread, complete = open_installation(connection, accounts, state, descriptor)
    assert complete and reread == manifest
    assert get_watchable_video(connection, ids["shared"], user) is None
    assert get_watch_details(connection, ids["dawn"], user)["title"] == "Пользовательская правка"
    assert sql(connection, "SELECT status FROM public.videos WHERE id = :id", id=ids["dawn"]).scalar_one() == "READY"
    assert sql(connection, "SELECT content FROM public.comments WHERE id = :id",
               id=manifest.social["comment:dawn:0"]).scalar_one() is None
    assert sql(connection, "SELECT password_hash, role FROM public.users WHERE id = :id", id=user).one() == (
        new_hash, "MODERATOR",
    )
    with pytest.raises(PlaylistNotFound):
        list_items(connection, private_playlist, user, 10, None)


def test_failed_replacement_preserves_linked_data_and_recovers_after_commit_response_loss(connection, installation):
    manifest, _, directory, descriptor = installation
    clip = CLIPS[0]
    owner = manifest.accounts[clip.owner]
    slot = manifest.videos[clip.key]
    old = slot.id
    new = slot.replacement = uuid4()
    write_manifest(directory, descriptor, manifest)
    create_card(connection, clip, owner, old)
    sql(connection, """
        UPDATE public.videos SET status = 'FAILED', upload_expires_at = NULL, failure_code = 'PROCESSING_ERROR'
        WHERE id = :id
    """, id=old)
    sql(connection, "INSERT INTO public.video_processing_jobs (video_id, state, available_at) VALUES (:id, 'DEAD', now())",
        id=old)
    sql(connection, "INSERT INTO public.video_access_grants (video_id, user_id) VALUES (:id, :viewer)",
        id=old, viewer=manifest.accounts["ADMIN"])

    with pytest.raises(DemoError, match="есть связанные записи"):
        replace_failed(connection, clip, owner, old, new)
    assert find_video(connection, old)["status"] == "FAILED"
    assert find_video(connection, new) is None
    sql(connection, "DELETE FROM public.video_access_grants WHERE video_id = :id", id=old)
    update_video(connection, old, owner, title="Правка владельца")
    with pytest.raises(DemoError, match="изменён"):
        replace_failed(connection, clip, owner, old, new)
    assert find_video(connection, old)["title"] == "Правка владельца"

    update_video(connection, old, owner, title=clip.title)
    replace_failed(connection, clip, owner, old, new)
    assert find_video(connection, old) is None
    assert find_video(connection, new)["status"] == "UPLOADING"
    assert sql(connection, "SELECT count(*) FROM public.video_processing_jobs WHERE video_id = :id", id=old).scalar_one() == 0
    unfinished = read_manifest(descriptor).videos[clip.key]
    assert (unfinished.id, unfinished.replacement) == (old, new)
    replace_failed(connection, clip, owner, unfinished.id, unfinished.replacement)
    assert find_video(connection, new)["title"] == clip.title


def test_demo_marker_is_private_and_its_identity_is_immutable(connection, installation):
    manifest, accounts, directory, descriptor = installation
    with pytest.raises(DBAPIError) as forbidden, connection.begin_nested():
        connection.execute(text("UPDATE clonetube_demo.installation SET manifest_id = gen_random_uuid()"))
    assert forbidden.value.orig.sqlstate == "42501"
    with pytest.raises(DBAPIError) as forbidden, connection.begin_nested():
        connection.execute(text("DELETE FROM clonetube_demo.installation"))
    assert forbidden.value.orig.sqlstate == "42501"
    manifest.id = uuid4()
    write_manifest(directory, descriptor, manifest)
    with pytest.raises(DemoError, match="не соответствует базе данных"):
        open_installation(connection, accounts, directory, descriptor)


def new_authors():
    authors = []
    for slot in AUTHOR_SLOTS:
        identity = uuid4()
        username = f"{slot.lower()}_{identity.hex[:8]}"
        authors.append(Account(id=identity, username=username, email=f"{username}@example.test",
                               password=token_urlsafe(32), role="USER", slot=slot))
    return authors


def test_author_registry_rejects_collisions_and_preserves_existing_credentials(connection, installation, monkeypatch):
    authors = new_authors()
    collision = authors[-1]
    monkeypatch.setattr(bootstrap, "hash_password", lambda _password: TEST_PHC)
    with pytest.raises(BootstrapError, match="conflicts"), connection.begin_nested():
        create_account(connection, email=collision.email, username=collision.username,
                       password_hash=TEST_PHC, user_id=uuid4(), role="USER")
        bootstrap._apply_author_slots(connection, authors)
    assert sql(connection, "SELECT count(*) FROM clonetube_demo.bootstrap_authors").scalar_one() == 0
    assert sql(connection, "SELECT count(*) FROM public.users WHERE id = ANY(CAST(:ids AS uuid[]))",
               ids=[author.id for author in authors]).scalar_one() == 0

    bootstrap._apply_author_slots(connection, authors)
    assert dict(sql(connection, "SELECT slot, user_id FROM clonetube_demo.bootstrap_authors").all()) == {
        author.slot: author.id for author in authors
    }
    new_hash = hash_password(token_urlsafe(32))
    sql(connection, "UPDATE public.users SET password_hash = :hash, role = 'MODERATOR' WHERE id = :id",
        hash=new_hash, id=collision.id)
    bootstrap._apply_author_slots(connection, authors)
    assert sql(connection, "SELECT password_hash, role FROM public.users WHERE id = :id", id=collision.id).one() == (
        new_hash, "MODERATOR",
    )
    with pytest.raises(BootstrapError, match="Restore"):
        bootstrap._apply_author_slots(connection, new_authors())


def test_expansion_adds_subjects_without_reapplying_legacy_edits(connection, installation, monkeypatch):
    legacy, original_accounts, directory, descriptor = installation
    user, moderator = (legacy.accounts[role] for role in ("USER", "MODERATOR"))
    usernames = {account.key: account.username for account in original_accounts}

    def create_ready(clip, manifest):
        id_ = manifest.videos[clip.key].id
        create_card(connection, clip, manifest.accounts[clip.owner], id_)
        sql(connection, """
            UPDATE public.videos SET status = 'READY', source_bytes = 180, published_token = gen_random_uuid(),
                   duration_ms = 4000, upload_expires_at = NULL
            WHERE id = :id
        """, id=id_)

    for clip in CLIPS:
        create_ready(clip, legacy)
    social.finish_social(connection, legacy, usernames)
    changed = legacy.videos["dawn"].id
    update_video(connection, changed, user, title="Пользовательская правка старого ролика")
    delete_comment(connection, changed, legacy.social["comment:dawn:0"], moderator)
    sql(connection, "DELETE FROM public.subscriptions WHERE subscriber_id = :user_id", user_id=user)

    authors = new_authors()
    monkeypatch.setattr(bootstrap, "hash_password", lambda _password: TEST_PHC)
    bootstrap._apply_author_slots(connection, authors)
    all_accounts = original_accounts + authors
    expanded, previous_version = open_installation(connection, all_accounts, directory, descriptor)
    assert previous_version == 1 and expanded.version == 2 and expanded.id == legacy.id
    assert all(expanded.videos[key] == slot for key, slot in legacy.videos.items())
    assert all(expanded.social[key] == value for key, value in legacy.social.items())
    assert read_manifest(descriptor) == expanded
    for clip in NEW_CLIPS:
        create_ready(clip, expanded)
    social.finish_expansion(connection, expanded, {account.key: account.username for account in all_accounts})

    ids = {key: slot.id for key, slot in expanded.videos.items()}
    all_ids = list(ids.values())
    distribution = sql(connection, """
        SELECT visibility, moderation, count(*) FROM public.videos
        WHERE id = ANY(CAST(:ids AS uuid[])) GROUP BY visibility, moderation
    """, ids=all_ids).all()
    assert {(visibility, moderation): count for visibility, moderation, count in distribution} == {
        ("PUBLIC", "VISIBLE"): 30, ("PRIVATE", "VISIBLE"): 4, ("PUBLIC", "HIDDEN"): 1,
    }
    assert sql(connection, "SELECT completed_version FROM clonetube_demo.installation").scalar_one() == 2
    assert sql(connection, """
        SELECT count(*) FILTER (WHERE parent_id IS NULL), count(*) FILTER (WHERE parent_id IS NOT NULL)
        FROM public.comments WHERE video_id = ANY(CAST(:ids AS uuid[]))
    """, ids=all_ids).one() == (44, 17)
    assert sql(connection, "SELECT count(*) FROM public.subscriptions WHERE subscriber_id = :user_id",
               user_id=user).scalar_one() == 9
    audit = sql(connection, """
        SELECT r.status, a.action, a.actor_id FROM public.reports AS r
        JOIN public.moderation_actions AS a ON a.report_id = r.id WHERE r.id = :id
    """, id=expanded.social["report:moderation-demo"]).one()
    assert audit == ("RESOLVED", "HIDE", moderator)
    assert len(list_reports(connection, moderator, "OPEN", 10, None)) == 3
    assert get_watchable_video(connection, ids["moderation-demo"], moderator) is None
    assert get_watchable_video(connection, ids["darkroom"], user) is not None
    assert get_watchable_video(connection, ids["sealed-draft"], user) is None
    mixed = expanded.social["playlist:lighthouse"]
    assert set(list_items(connection, mixed, moderator, 20, None)[0]) == {
        ids["waves"], ids["shared"], ids["closed"], ids["harbor-clock"], ids["glass-prism"],
    }
    assert set(list_items(connection, mixed, user, 20, None)[0]) == {
        ids["waves"], ids["shared"], ids["harbor-clock"], ids["glass-prism"],
    }
    assert set(list_items(connection, mixed, None, 20, None)[0]) == {
        ids["waves"], ids["harbor-clock"], ids["glass-prism"],
    }
    assert len(list_items(connection, expanded.social["playlist:atlas"], None, 20, None)[0]) == 14
    assert get_watch_details(connection, changed, user)["title"] == "Пользовательская правка старого ролика"
    assert sql(connection, "SELECT content FROM public.comments WHERE id = :id",
               id=legacy.social["comment:dawn:0"]).scalar_one() is None
    checked, version = open_installation(connection, all_accounts, directory, descriptor)
    assert version == 2 and checked == expanded
