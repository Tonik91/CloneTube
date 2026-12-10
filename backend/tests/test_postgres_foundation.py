"""Integration tests for a dedicated PostgreSQL database migrated to head."""

import os
from uuid import uuid4

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import DBAPIError, IntegrityError

from app.db import create_database_engine, expected_schema_heads, is_database_ready
from app.settings import DatabaseSettings
from app.videos.management import _delete_video, purge_deleted_video


TABLES = {
    "users", "sessions", "channels", "subscriptions", "videos", "video_access_grants",
    "video_variants", "video_views", "video_processing_jobs", "comments", "video_reactions", "playlists",
    "playlist_items", "reports", "moderation_actions", "user_preferences", "alembic_version",
}
TEST_PHC = "$argon2id$v=19$m=65536,t=3,p=4$U3ludGhldGlj$U3ludGhldGlj"


@pytest.fixture
def engine():
    database_engine = create_database_engine(DatabaseSettings(os.environ).url)
    try:
        yield database_engine
    finally:
        database_engine.dispose()


@pytest.fixture
def connection(engine):
    with engine.connect() as database_connection:
        transaction = database_connection.begin()
        try:
            yield database_connection
        finally:
            transaction.rollback()


def sql(connection, query, **parameters):
    return connection.execute(text(query), parameters)


def create_user(connection):
    suffix = uuid4().hex[:16]
    return sql(
        connection,
        """
        INSERT INTO public.users (email, username, password_hash)
        VALUES (:email, :username, :password_hash) RETURNING id
        """,
        email=f"user_{suffix}@example.test",
        username=f"user_{suffix}",
        password_hash=TEST_PHC,
    ).scalar_one()


def create_channel(connection, user):
    return sql(
        connection,
        "INSERT INTO public.channels (user_id, display_name) VALUES (:user, 'Test channel') RETURNING id",
        user=user,
    ).scalar_one()


def create_video(connection, channel):
    return sql(
        connection,
        """
        INSERT INTO public.videos (channel_id, title, visibility, upload_expires_at)
        VALUES (:channel, 'Test video', 'PRIVATE', now() + interval '5 minutes') RETURNING id
        """,
        channel=channel,
    ).scalar_one()


def create_comment(connection, video, user, *, parent=None):
    return sql(
        connection,
        """
        INSERT INTO public.comments (video_id, author_id, content, parent_id)
        VALUES (:video, :user, 'Test comment', :parent) RETURNING id
        """,
        video=video,
        user=user,
        parent=parent,
    ).scalar_one()


def test_schema_has_single_current_head_and_all_subject_tables(engine):
    assert expected_schema_heads() == {"0008_user_preferences"}
    assert is_database_ready(engine, expected_schema_heads())
    assert set(inspect(engine).get_table_names(schema="public")) == TABLES


def test_app_has_limited_version_and_append_only_audit_privileges(connection):
    role_privileges = sql(
        connection,
        """
        SELECT
            has_schema_privilege(current_user, 'public', 'CREATE') AS schema_create,
            has_table_privilege(current_user, 'public.alembic_version', 'SELECT') AS version_read,
            has_table_privilege(current_user, 'public.alembic_version', 'UPDATE') AS version_update,
            has_table_privilege(current_user, 'public.moderation_actions', 'SELECT') AS audit_read,
            has_table_privilege(current_user, 'public.moderation_actions', 'INSERT') AS audit_append,
            has_table_privilege(current_user, 'public.moderation_actions', 'UPDATE') AS audit_update,
            has_table_privilege(current_user, 'public.moderation_actions', 'DELETE') AS audit_delete,
            has_table_privilege(current_user, 'public.moderation_actions', 'TRUNCATE') AS audit_truncate
        """,
    ).mappings().one()
    assert role_privileges == {
        "schema_create": False,
        "version_read": True,
        "version_update": False,
        "audit_read": True,
        "audit_append": True,
        "audit_update": False,
        "audit_delete": False,
        "audit_truncate": False,
    }

    with pytest.raises(DBAPIError) as denied, connection.begin_nested():
        sql(connection, "UPDATE public.moderation_actions SET action = 'RESTORE'")
    assert denied.value.orig.sqlstate == "42501"


def test_preferences_constraints_and_account_cascade(connection):
    user = create_user(connection)
    insert = """
        INSERT INTO public.user_preferences
            (user_id, theme, comment_mode, autoplay, autoplay_next, playback_rate)
        VALUES (:user, :theme, :mode, false, false, :rate)
    """
    valid = dict(user=user, theme="system", mode="flat", rate=1.75)
    for invalid in [dict(theme="night"), dict(mode="thread"), dict(rate=1.1)]:
        with pytest.raises(IntegrityError) as rejected, connection.begin_nested():
            sql(connection, insert, **(valid | invalid))
        assert rejected.value.orig.sqlstate == "23514"
    sql(connection, insert, **valid)
    with pytest.raises(IntegrityError) as duplicate, connection.begin_nested():
        sql(connection, insert, **valid)
    assert duplicate.value.orig.sqlstate == "23505"
    with pytest.raises(DBAPIError) as denied, connection.begin_nested():
        sql(connection, "DELETE FROM public.user_preferences WHERE user_id = :user", user=user)
    assert denied.value.orig.sqlstate == "42501"
    sql(connection, "DELETE FROM public.users WHERE id = :user", user=user)
    result = sql(connection, "SELECT 1 FROM public.user_preferences WHERE user_id = :user", user=user)
    assert result.first() is None


def test_video_state_variant_dimensions_and_updated_at(connection):
    channel = create_channel(connection, create_user(connection))
    video = create_video(connection, channel)
    original = sql(
        connection, "SELECT updated_at FROM public.videos WHERE id = :id", id=video
    ).scalar_one()

    with pytest.raises(IntegrityError), connection.begin_nested():
        sql(connection, "UPDATE public.videos SET status = 'READY' WHERE id = :id", id=video)

    new_time = sql(
        connection,
        """
        UPDATE public.videos
        SET status = 'READY', upload_expires_at = NULL, source_bytes = 100,
            published_token = gen_random_uuid(), duration_ms = 1000
        WHERE id = :id RETURNING updated_at
        """,
        id=video,
    ).scalar_one()
    assert new_time > original

    sql(
        connection,
        "INSERT INTO public.video_variants VALUES (:id, '640x360', 640, 360, 200000, 1)",
        id=video,
    )
    with pytest.raises(IntegrityError), connection.begin_nested():
        sql(
            connection,
            "INSERT INTO public.video_variants VALUES (:id, '0640x360', 640, 360, 200000, 1)",
            id=video,
        )


def test_delete_tombstone_constraints_and_relational_metadata_purge(connection):
    owner = create_user(connection)
    recipient = create_user(connection)
    channel = create_channel(connection, owner)
    video, unrelated = create_video(connection, channel), create_video(connection, channel)
    root = create_comment(connection, video, recipient)
    reply = create_comment(connection, video, owner, parent=root)
    create_comment(connection, video, recipient, parent=reply)
    surviving_comment = create_comment(connection, unrelated, recipient)
    parameters = dict(video=video, owner=owner, recipient=recipient, unrelated=unrelated)
    sql(connection, """
        INSERT INTO public.video_access_grants (video_id, user_id) VALUES (:video, :recipient)
    """, **parameters)
    sql(connection, """
        INSERT INTO public.video_reactions (video_id, user_id, kind) VALUES (:video, :recipient, 'LIKE')
    """, **parameters)
    sql(connection, """
        INSERT INTO public.video_variants VALUES (:video, '640x360', 640, 360, 200000, 1)
    """, **parameters)
    playlist = sql(connection, """
        INSERT INTO public.playlists (channel_id, title, visibility)
        VALUES (:channel, 'Test playlist', 'PRIVATE') RETURNING id
    """, channel=channel).scalar_one()
    sql(connection, """
        INSERT INTO public.playlist_items (playlist_id, video_id, position)
        VALUES (:playlist, :video, 1), (:playlist, :unrelated, 2)
    """, playlist=playlist, **parameters)
    report = sql(connection, """
        INSERT INTO public.reports (video_id, reporter_id, reason, description)
        VALUES (:video, :recipient, 'OTHER', 'Report text') RETURNING id
    """, **parameters).scalar_one()
    audit = sql(connection, """
        INSERT INTO public.moderation_actions (video_id, actor_id, action, report_id)
        VALUES (:video, :owner, 'HIDE', :report) RETURNING id
    """, report=report, **parameters).scalar_one()
    for invalid in (
        "deleted_at = now()",
        "metadata_purged_at = now()",
        "status = 'DELETED', upload_expires_at = NULL",
        "status = 'DELETED', deleted_at = now(), upload_expires_at = NULL, source_bytes = 1",
    ):
        with pytest.raises(IntegrityError), connection.begin_nested():
            sql(connection, f"UPDATE public.videos SET {invalid} WHERE id = :video", **parameters)

    _delete_video(connection, video, owner)
    with pytest.raises(IntegrityError), connection.begin_nested():
        sql(connection, """
            UPDATE public.videos SET metadata_purged_at = deleted_at - interval '1 second' WHERE id = :video
        """, **parameters)
    assert sql(connection, "SELECT count(*) FROM public.comments WHERE video_id = :video", **parameters).scalar_one() == 3
    trial = connection.begin_nested()
    assert purge_deleted_video(connection)
    assert sql(connection, "SELECT count(*) FROM public.comments WHERE video_id = :video", **parameters).scalar_one() == 0
    trial.rollback()
    assert sql(connection, "SELECT count(*) FROM public.comments WHERE video_id = :video", **parameters).scalar_one() == 3
    assert purge_deleted_video(connection)
    assert not purge_deleted_video(connection)
    for dependent in ("comments", "video_access_grants", "video_reactions", "video_variants", "playlist_items"):
        assert sql(connection, f"""
            SELECT NOT EXISTS (SELECT 1 FROM public.{dependent} WHERE video_id = :video)
        """, **parameters).scalar_one()
    assert sql(connection, "SELECT id FROM public.comments WHERE video_id = :unrelated", **parameters).scalar_one() == surviving_comment
    assert sql(connection, """
        SELECT video_id, position FROM public.playlist_items WHERE playlist_id = :id
    """, id=playlist).one() == (unrelated, 2)
    assert sql(connection, """
        SELECT video_id, reporter_id, reason, status, description FROM public.reports WHERE id = :report
    """, report=report).one() == (video, recipient, "OTHER", "OPEN", None)
    assert sql(connection, """
        SELECT video_id, actor_id, action, report_id FROM public.moderation_actions WHERE id = :audit
    """, audit=audit).one() == (video, owner, "HIDE", report)
    assert sql(connection, """
        SELECT metadata_purged_at >= deleted_at FROM public.videos WHERE id = :video
    """, **parameters).scalar_one()


def test_comment_topology_and_depth_invariants(connection):
    user = create_user(connection)
    channel = create_channel(connection, user)
    video, other = create_video(connection, channel), create_video(connection, channel)
    root = create_comment(connection, video, user)
    target = root
    for _ in range(50):
        target = create_comment(connection, video, user, parent=target)
    assert sql(connection, "SELECT depth FROM public.comments WHERE id = :id", id=target).scalar_one() == 50

    with pytest.raises(IntegrityError) as too_deep, connection.begin_nested():
        create_comment(connection, video, user, parent=target)
    assert too_deep.value.orig.diag.constraint_name == "ck_comments_depth"

    with pytest.raises(IntegrityError) as unrelated, connection.begin_nested():
        create_comment(connection, other, user, parent=target)
    assert unrelated.value.orig.diag.constraint_name == "ck_comments_thread"

    for forbidden_parent in (target, root):
        with pytest.raises(IntegrityError) as reassigned, connection.begin_nested():
            sql(connection, "UPDATE public.comments SET parent_id = :target WHERE id = :root",
                target=forbidden_parent, root=root)
        assert reassigned.value.orig.diag.constraint_name == "ck_comments_thread_immutable"

    with pytest.raises(IntegrityError), connection.begin_nested():
        sql(connection, """
            INSERT INTO public.comments (id, video_id, author_id, content, parent_id)
            VALUES (:id, :video, :user, 'Self', :id)
        """, id=uuid4(), video=video, user=user)

    sql(connection, "UPDATE public.comments SET content = NULL, deleted_at = now() WHERE id = :id", id=root)
    with pytest.raises(IntegrityError), connection.begin_nested():
        create_comment(connection, video, user, parent=root)
    assert sql(connection, "SELECT live_subtree_size FROM public.comments WHERE id = :id", id=root).scalar_one() == 50


def test_playlist_positions_are_deferred_until_transaction_check(connection):
    channel = create_channel(connection, create_user(connection))
    first = create_video(connection, channel)
    second = create_video(connection, channel)
    playlist = sql(
        connection,
        """
        INSERT INTO public.playlists (channel_id, title, visibility)
        VALUES (:channel, 'Test playlist', 'PRIVATE') RETURNING id
        """,
        channel=channel,
    ).scalar_one()

    sql(
        connection,
        "INSERT INTO public.playlist_items (playlist_id, video_id, position) VALUES (:p, :a, 1), (:p, :b, 2)",
        p=playlist, a=first, b=second,
    )
    sql(
        connection, "UPDATE public.playlist_items SET position = 2 WHERE playlist_id = :p AND video_id = :id",
        p=playlist, id=first,
    )
    sql(
        connection, "UPDATE public.playlist_items SET position = 1 WHERE playlist_id = :p AND video_id = :id",
        p=playlist, id=second,
    )
    sql(connection, "SET CONSTRAINTS public.uq_playlist_items_position IMMEDIATE")
    assert sql(
        connection, "SELECT video_id FROM public.playlist_items WHERE playlist_id = :p ORDER BY position",
        p=playlist,
    ).scalars().all() == [second, first]
