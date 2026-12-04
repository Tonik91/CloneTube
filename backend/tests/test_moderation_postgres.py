"""Exercise transactional moderation and role rules with migrated PostgreSQL."""

from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.auth import repository as accounts
from app.auth import roles
from app.auth.security import new_browser_token, token_hash
from app.moderation import repository as moderation
from app.videos.management import _delete_video, purge_deleted_video
from app.videos.repository import get_studio_video, get_watch_details, get_watchable_video

from test_postgres_foundation import TEST_PHC, connection, engine


@pytest.fixture
def subjects(connection):
    users = []
    for role in ("USER", "USER", "MODERATOR", "ADMIN"):
        user_id = uuid4()
        username = f"user_{user_id.hex[:12]}"
        users.append(accounts.create_account(
            connection, email=f"{username}@example.test", username=username,
            password_hash=TEST_PHC, user_id=user_id, role=role,
        ))
    videos = []
    for visibility in ("PUBLIC", "PRIVATE", "PUBLIC"):
        videos.append(connection.execute(text("""
            INSERT INTO public.videos
                (channel_id, title, visibility, status, source_bytes, duration_ms, published_token)
            VALUES (:channel, 'Moderation integration test', :visibility, 'READY', 100, 4200, :token)
            RETURNING id
        """), dict(channel=users[0].channel_id, visibility=visibility, token=uuid4())).scalar_one())
    return users, videos


def audit(connection, video):
    return connection.execute(text("""
        SELECT actor_id, report_id, action FROM public.moderation_actions WHERE video_id = :video
    """), {"video": video}).mappings().all()


def test_report_access_duplicate_and_staff_queue_projection(connection, subjects):
    (owner, viewer, moderator, admin), (public, private, _) = subjects
    public_report = moderation.create_report(connection, public, viewer.id, "SPAM", None)
    assert public_report["status"] == "OPEN"
    assert set(public_report) == {"id", "video_id", "description", "reason", "status", "created_at"}
    with pytest.raises(moderation.ReportConflict):
        moderation.create_report(connection, public, viewer.id, "OTHER", "another report")
    with pytest.raises(moderation.ModerationTargetNotFound):
        moderation.create_report(connection, private, viewer.id, "SPAM", None)
    with pytest.raises(roles.ForbiddenRole):
        moderation.list_reports(connection, viewer.id, "OPEN", 20, None)

    private_report = moderation.create_report(connection, private, owner.id, "ABUSE", "private description")
    expected = sorted(
        (private_report | {"description": None}, public_report),
        key=lambda item: (item["created_at"], item["id"]), reverse=True,
    )
    for staff in (moderator, admin):
        page = moderation.list_reports(connection, staff.id, "OPEN", 1, None)
        assert page == expected[:1]
        after = (page[0]["created_at"], page[0]["id"])
        assert moderation.list_reports(connection, staff.id, "OPEN", 1, after) == expected[1:]
    connection.execute(text("""
        INSERT INTO public.video_access_grants (video_id, user_id) VALUES (:video, :viewer)
    """), dict(video=private, viewer=moderator.id))
    assert private_report in moderation.list_reports(connection, moderator.id, "OPEN", 20, None)
    connection.execute(text("DELETE FROM public.video_access_grants WHERE video_id = :video"), {"video": private})
    assert private_report | {"description": None} in moderation.list_reports(connection, moderator.id, "OPEN", 20, None)


@pytest.mark.parametrize("decision", ["DISMISS", "RESOLVE"])
def test_watch_reports_only_the_viewers_current_open_report(connection, subjects, decision):
    (owner, viewer, moderator, _), (public, private, unrelated) = subjects

    def open_report(video, user_id):
        return get_watch_details(connection, video, user_id)["my_open_report"]

    assert open_report(public, None) is False
    assert open_report(public, viewer.id) is False
    moderation.create_report(connection, public, owner.id, "OTHER", "another person's report")
    assert open_report(public, None) is False
    assert open_report(public, viewer.id) is False
    own = moderation.create_report(connection, public, viewer.id, "SPAM", "own report")
    assert open_report(public, viewer.id) is True
    assert open_report(unrelated, viewer.id) is False
    moderation.review_report(connection, own["id"], moderator.id, decision)
    assert open_report(public, owner.id) is True
    assert open_report(public, viewer.id) is False
    assert moderation.create_report(connection, public, viewer.id, "SPAM", None)["status"] == "OPEN"
    assert open_report(public, viewer.id) is True

    connection.execute(text("""
        INSERT INTO public.video_access_grants (video_id, user_id) VALUES (:video, :viewer)
    """), dict(video=private, viewer=viewer.id))
    moderation.create_report(connection, private, viewer.id, "SPAM", None)
    assert open_report(private, viewer.id) is True
    connection.execute(text("DELETE FROM public.video_access_grants WHERE video_id = :video"), {"video": private})
    assert get_watch_details(connection, private, viewer.id) is None
    assert get_watch_details(connection, private, None) is None


def test_review_changes_state_and_emits_only_transition_audit(connection, subjects):
    (owner, viewer, moderator, admin), (public, private, _) = subjects
    report = moderation.create_report(connection, public, viewer.id, "OTHER", "shown only while visible")
    resolved = moderation.review_report(connection, report["id"], moderator.id, "HIDE")
    assert resolved == report | {"status": "RESOLVED", "description": None}
    for actor in (owner, viewer, moderator, admin):
        assert get_watchable_video(connection, public, actor.id) is None
    assert get_studio_video(connection, public, owner.id)["moderation"] == "HIDDEN"
    with pytest.raises(moderation.ReportConflict):
        moderation.review_report(connection, report["id"], moderator.id, "DISMISS")
    with pytest.raises(moderation.ModerationTargetNotFound):
        moderation.moderate_video(connection, private, admin.id, "HIDDEN", report["id"])
    with pytest.raises(moderation.ModerationTargetNotFound):
        moderation.moderate_video(connection, private, admin.id, "HIDDEN", None)

    moderation.moderate_video(connection, public, moderator.id, "HIDDEN", report["id"])
    assert audit(connection, public) == [{"actor_id": moderator.id, "report_id": report["id"], "action": "HIDE"}]
    moderation.moderate_video(connection, public, admin.id, "VISIBLE", None)
    assert {row["action"] for row in audit(connection, public)} == {"HIDE", "RESTORE"}
    assert get_watchable_video(connection, public, None) is not None
    assert moderation.create_report(connection, public, viewer.id, "SPAM", None)["status"] == "OPEN"

    private_report = moderation.create_report(connection, private, owner.id, "ABUSE", "private case")
    moderation.moderate_video(connection, private, moderator.id, "HIDDEN", private_report["id"])
    restored = moderation.review_report(connection, private_report["id"], moderator.id, "RESTORE")
    assert restored["description"] is None
    assert restored["status"] == "RESOLVED"
    assert get_watchable_video(connection, private, moderator.id) is None
    assert get_watchable_video(connection, private, owner.id) is not None


def test_deleted_video_case_can_close_and_cannot_republish(connection, subjects):
    (owner, viewer, moderator, _), (video, _, _) = subjects
    first = moderation.create_report(connection, video, owner.id, "OTHER", "old owner description")
    second = moderation.create_report(connection, video, viewer.id, "ABUSE", "old viewer description")
    _delete_video(connection, video, owner.id)
    for decision in ("HIDE", "RESTORE"):
        with pytest.raises(moderation.ModerationTargetNotFound):
            moderation.review_report(connection, first["id"], moderator.id, decision)
    queue = moderation.list_reports(connection, moderator.id, "OPEN", 20, None)
    assert (first | {"description": None}) in queue
    assert (second | {"description": None}) in queue
    with pytest.raises(moderation.ModerationTargetNotFound):
        moderation.moderate_video(connection, video, moderator.id, "VISIBLE", first["id"])
    assert moderation.review_report(connection, first["id"], moderator.id, "DISMISS") == first | {
        "status": "DISMISSED", "description": None,
    }
    assert purge_deleted_video(connection)
    assert connection.execute(text("""
        SELECT description FROM public.reports WHERE id = :id
    """), {"id": second["id"]}).scalar_one() is None
    assert moderation.review_report(connection, second["id"], moderator.id, "RESOLVE") == second | {
        "status": "RESOLVED", "description": None,
    }
    assert get_watchable_video(connection, video, owner.id) is None
    assert audit(connection, video) == []


def test_failed_audit_rolls_back_moderation_and_review(connection, subjects, monkeypatch):
    (_, viewer, moderator, _), (video, _, _) = subjects
    report = moderation.create_report(connection, video, viewer.id, "SPAM", None)
    execute = connection.execute

    def fail_audit(statement, parameters=None):
        if "INSERT INTO public.moderation_actions" in str(statement):
            execute(text("SELECT 1 / 0"))
        return execute(statement, parameters)

    with monkeypatch.context() as patch:
        patch.setattr(connection, "execute", fail_audit)
        with pytest.raises(DBAPIError), connection.begin_nested():
            moderation.review_report(connection, report["id"], moderator.id, "HIDE")
    assert get_watchable_video(connection, video, viewer.id) is not None
    assert moderation.list_reports(connection, moderator.id, "OPEN", 1, None) == [report]
    assert audit(connection, video) == []


def test_role_changes_reread_current_privileges_and_apply_to_existing_sessions(connection, subjects):
    (_, viewer, moderator, admin), _ = subjects
    session_hash = token_hash(new_browser_token())
    accounts.replace_session(connection, viewer.id, session_hash, None)
    for actor in (viewer, moderator):
        with pytest.raises(roles.ForbiddenRole):
            roles.assign_role(connection, actor.id, actor.username, "ADMIN")
    with pytest.raises(roles.AccountNotFound):
        roles.assign_role(connection, admin.id, f"none_{uuid4().hex[:12]}", "ADMIN")

    roles.assign_role(connection, admin.id, viewer.username, "MODERATOR")
    assert accounts.find_session(connection, session_hash).actor.role == "MODERATOR"
    roles.lock_role(connection, viewer.id)
    roles.assign_role(connection, admin.id, viewer.username, "ADMIN")
    assert accounts.find_session(connection, session_hash).actor.role == "ADMIN"


    roles.assign_role(connection, viewer.id, admin.username, "USER")
    with pytest.raises(roles.ForbiddenRole):
        roles.assign_role(connection, admin.id, admin.username, "ADMIN")
    with pytest.raises(roles.ForbiddenRole):
        roles.lock_role(connection, admin.id)
    # Keep only the test ADMIN inside the rollback-only fixture.
    connection.execute(text("""
        UPDATE public.users SET role = 'USER' WHERE role = 'ADMIN' AND id <> :id
    """), {"id": viewer.id})
    with pytest.raises(roles.LastAdmin):
        roles.assign_role(connection, viewer.id, viewer.username, "USER")
    assert accounts.find_session(connection, session_hash).actor.role == "ADMIN"


def test_get_user_role_reads_the_same_snapshot_for_admin_and_target(connection, subjects):
    (_, viewer, moderator, admin), _ = subjects
    missing = f"none_{uuid4().hex[:12]}"
    for actor in (viewer, moderator):
        for username in (admin.username, missing):
            with pytest.raises(roles.ForbiddenRole):
                roles.get_user_role(connection, actor.id, username)
    with pytest.raises(roles.AccountNotFound):
        roles.get_user_role(connection, admin.id, missing)
    assert roles.get_user_role(connection, admin.id, viewer.username) == "USER"
    roles.assign_role(connection, admin.id, viewer.username, "ADMIN")
    assert roles.get_user_role(connection, admin.id, viewer.username) == "ADMIN"
    roles.assign_role(connection, viewer.id, admin.username, "MODERATOR")
    assert roles.get_user_role(connection, viewer.id, admin.username) == "MODERATOR"
    with pytest.raises(roles.ForbiddenRole):
        roles.get_user_role(connection, admin.id, viewer.username)
