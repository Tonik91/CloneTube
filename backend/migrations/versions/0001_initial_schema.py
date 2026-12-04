"""Create the 14 subject tables from database contract 0.2.1."""

import os

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0001_initial_schema"
down_revision = None
branch_labels = None
depends_on = None


def id_column() -> sa.Column:
    return sa.Column("id", postgresql.UUID(), primary_key=True, server_default=sa.text("gen_random_uuid()"))


def uuid_column(name: str, *, nullable: bool = False) -> sa.Column:
    return sa.Column(name, postgresql.UUID(), nullable=nullable)


def reference(name: str, target: str, *, nullable: bool = False, delete: str = "RESTRICT", unique: bool = False) -> sa.Column:
    return sa.Column(
        name,
        postgresql.UUID(),
        sa.ForeignKey(f"public.{target}.id", ondelete=delete, onupdate="RESTRICT"),
        nullable=nullable,
        unique=unique,
    )


def timestamp(name: str, *, nullable: bool = False, default: bool = False) -> sa.Column:
    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        nullable=nullable,
        server_default=sa.func.now() if default else None,
    )


def created_at() -> sa.Column:
    return timestamp("created_at", default=True)


def updated_at() -> sa.Column:
    return timestamp("updated_at", default=True)


def check(name: str, expression: str) -> sa.CheckConstraint:
    return sa.CheckConstraint(expression, name=f"ck_{name}")


def create_table(name: str, *elements: sa.Column | sa.Constraint) -> None:
    op.create_table(name, *elements, schema="public")


def index(table: str, suffix: str, *columns: str, where: str | None = None, unique: bool = False) -> None:
    expressions = [sa.text(column) if " " in column else column for column in columns]
    options = {"postgresql_where": sa.text(where)} if where is not None else {}
    op.create_index(f"ix_{table}_{suffix}", table, expressions, schema="public", unique=unique, **options)


TABLES = (
    "users",
    "sessions",
    "channels",
    "subscriptions",
    "videos",
    "video_access_grants",
    "video_variants",
    "video_processing_jobs",
    "comments",
    "video_reactions",
    "playlists",
    "playlist_items",
    "reports",
    "moderation_actions",
)


def upgrade() -> None:
    create_table(
        "users",
        id_column(),
        sa.Column("email", sa.String(254, collation="C"), nullable=False, unique=True),
        sa.Column("username", sa.String(32, collation="C"), nullable=False, unique=True),
        sa.Column("password_hash", sa.Text(), nullable=False),
        sa.Column("role", sa.Text(), nullable=False, server_default="USER"),
        created_at(),
        check("users_email", "email = lower(email) AND email ~ '^[!-?A-~]+@[!-?A-~]+$'"),
        check("users_username", "username ~ '^[a-z0-9_]{3,32}$'"),
        check(
            "users_password_hash",
            r"password_hash ~ '^\$argon2id\$v=[0-9]+\$m=[0-9]+,t=[0-9]+,p=[0-9]+\$[A-Za-z0-9+/]+\$[A-Za-z0-9+/]+$'",
        ),
        check("users_role", "role IN ('USER', 'MODERATOR', 'ADMIN')"),
    )
    create_table(
        "sessions",
        sa.Column("token_hash", postgresql.BYTEA(), primary_key=True),
        reference("user_id", "users", delete="CASCADE"),
        created_at(),
        timestamp("expires_at"),
        check("sessions_token_hash", "octet_length(token_hash) = 32"),
        check("sessions_expires_at", "expires_at > created_at"),
    )
    index("sessions", "expires_at", "expires_at")
    index("sessions", "user_id", "user_id")

    create_table(
        "channels",
        id_column(),
        reference("user_id", "users", unique=True),
        sa.Column("display_name", sa.String(80), nullable=False),
        sa.Column("description", sa.String(2000), nullable=False, server_default=""),
        uuid_column("avatar_token", nullable=True),
        uuid_column("banner_token", nullable=True),
        created_at(),
        check("channels_display_name", "display_name !~ '^[[:space:]]*$'"),
    )
    create_table(
        "subscriptions",
        reference("subscriber_id", "users", delete="CASCADE"),
        reference("channel_id", "channels", delete="CASCADE"),
        created_at(),
        sa.PrimaryKeyConstraint("subscriber_id", "channel_id"),
    )
    index("subscriptions", "channel_id", "channel_id")

    create_table(
        "videos",
        id_column(),
        reference("channel_id", "channels"),
        sa.Column("title", sa.String(120), nullable=False),
        sa.Column("description", sa.String(5000), nullable=False, server_default=""),
        sa.Column("visibility", sa.Text(), nullable=False),
        sa.Column("moderation", sa.Text(), nullable=False, server_default="VISIBLE"),
        sa.Column("status", sa.Text(), nullable=False, server_default="UPLOADING"),
        created_at(),
        updated_at(),
        timestamp("upload_expires_at", nullable=True),
        uuid_column("upload_token", nullable=True),
        sa.Column("source_bytes", sa.BigInteger()),
        uuid_column("published_token", nullable=True),
        sa.Column("duration_ms", sa.BigInteger()),
        sa.Column("failure_code", sa.Text()),
        check("videos_title", "title !~ '^[[:space:]]*$'"),
        check("videos_visibility", "visibility IN ('PUBLIC', 'PRIVATE')"),
        check("videos_moderation", "moderation IN ('VISIBLE', 'HIDDEN')"),
        check("videos_status", "status IN ('UPLOADING', 'QUEUED', 'PROCESSING', 'READY', 'FAILED')"),
        check("videos_source_bytes", "source_bytes BETWEEN 1 AND 200000000"),
        check("videos_duration_ms", "duration_ms > 0"),
        check("videos_upload_expires_at", "(status = 'UPLOADING') = (upload_expires_at IS NOT NULL)"),
        check("videos_upload_token", "status = 'UPLOADING' OR upload_token IS NULL"),
        check("videos_source_by_status", "status NOT IN ('QUEUED', 'PROCESSING', 'READY') OR source_bytes IS NOT NULL"),
        check("videos_published_token", "(status = 'READY') = (published_token IS NOT NULL)"),
        check("videos_duration_by_status", "(status = 'READY') = (duration_ms IS NOT NULL)"),
        check("videos_failure_by_status", "(status = 'FAILED') = (failure_code IS NOT NULL)"),
        check(
            "videos_failure_code",
            "failure_code IN ('INVALID_MEDIA', 'LIMIT_EXCEEDED', 'PROCESSING_ERROR', 'UPLOAD_EXPIRED')",
        ),
    )
    index(
        "videos", "public_feed", "created_at DESC", "id DESC",
        where="status = 'READY' AND moderation = 'VISIBLE' AND visibility = 'PUBLIC'",
    )
    index("videos", "channel_created", "channel_id", "created_at DESC", "id DESC")
    index("videos", "upload_expires_at", "upload_expires_at", where="status = 'UPLOADING'")

    create_table(
        "video_access_grants",
        reference("video_id", "videos", delete="CASCADE"),
        reference("user_id", "users", delete="CASCADE"),
        created_at(),
        sa.PrimaryKeyConstraint("video_id", "user_id"),
    )
    index("video_access_grants", "user_created", "user_id", "created_at DESC", "video_id DESC")

    create_table(
        "video_variants",
        reference("video_id", "videos", delete="CASCADE"),
        sa.Column("label", sa.String(16), nullable=False),
        sa.Column("width", sa.Integer(), nullable=False),
        sa.Column("height", sa.Integer(), nullable=False),
        sa.Column("bandwidth_bps", sa.BigInteger(), nullable=False),
        sa.Column("segment_count", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("video_id", "label"),
        check("video_variants_dimensions", "width > 0 AND height > 0 AND width % 2 = 0 AND height % 2 = 0"),
        check("video_variants_bounds", "greatest(width, height) <= 1920 AND least(width, height) <= 1080"),
        check("video_variants_label", "label = width::text || 'x' || height::text"),
        check("video_variants_bandwidth", "bandwidth_bps > 0"),
        check("video_variants_segments", "segment_count > 0"),
    )
    create_table(
        "video_processing_jobs",
        id_column(),
        reference("video_id", "videos", unique=True, delete="CASCADE"),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False, server_default=sa.text("0")),
        timestamp("available_at"),
        uuid_column("claim_token", nullable=True),
        timestamp("lease_until", nullable=True),
        created_at(),
        updated_at(),
        check("video_processing_jobs_state", "state IN ('WAITING', 'RUNNING', 'DONE', 'DEAD')"),
        check("video_processing_jobs_attempt", "attempt >= 0"),
        check("video_processing_jobs_claim_token", "(state = 'RUNNING') = (claim_token IS NOT NULL)"),
        check("video_processing_jobs_lease_until", "(state = 'RUNNING') = (lease_until IS NOT NULL)"),
    )
    index("video_processing_jobs", "available", "available_at", "id", where="state = 'WAITING'")
    index("video_processing_jobs", "lease", "lease_until", "id", where="state = 'RUNNING'")

    create_table(
        "comments",
        id_column(),
        reference("video_id", "videos", delete="CASCADE"),
        reference("author_id", "users"),
        uuid_column("parent_id", nullable=True),
        uuid_column("reply_to_id", nullable=True),
        sa.Column("content", sa.String(4000)),
        created_at(),
        updated_at(),
        timestamp("deleted_at", nullable=True),
        sa.UniqueConstraint("video_id", "id", name="uq_comments_video_id_id"),
        sa.ForeignKeyConstraint(
            ("video_id", "parent_id"), ("public.comments.video_id", "public.comments.id"),
            name="fk_comments_parent", ondelete="NO ACTION", onupdate="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ("video_id", "reply_to_id"), ("public.comments.video_id", "public.comments.id"),
            name="fk_comments_reply_to", ondelete="NO ACTION", onupdate="RESTRICT",
        ),
        check("comments_pointers", "(parent_id IS NULL) = (reply_to_id IS NULL)"),
        check("comments_self", "parent_id IS DISTINCT FROM id AND reply_to_id IS DISTINCT FROM id"),
        check(
            "comments_content",
            "(deleted_at IS NULL AND content IS NOT NULL AND content !~ '^[[:space:]]*$') "
            "OR (deleted_at IS NOT NULL AND content IS NULL)",
        ),
    )
    index("comments", "video_parent_created", "video_id", "parent_id", "created_at DESC", "id DESC")

    create_table(
        "video_reactions",
        reference("video_id", "videos", delete="CASCADE"),
        reference("user_id", "users", delete="CASCADE"),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("video_id", "user_id"),
        check("video_reactions_kind", "kind IN ('LIKE', 'DISLIKE')"),
    )
    index("video_reactions", "likes", "video_id", where="kind = 'LIKE'")
    index("video_reactions", "user_id", "user_id")

    create_table(
        "playlists",
        id_column(),
        reference("channel_id", "channels"),
        sa.Column("title", sa.String(120), nullable=False),
        sa.Column("description", sa.String(2000), nullable=False, server_default=""),
        sa.Column("visibility", sa.Text(), nullable=False),
        created_at(),
        updated_at(),
        check("playlists_title", "title !~ '^[[:space:]]*$'"),
        check("playlists_visibility", "visibility IN ('PUBLIC', 'PRIVATE')"),
    )
    index("playlists", "channel_created", "channel_id", "created_at DESC", "id DESC")
    create_table(
        "playlist_items",
        reference("playlist_id", "playlists", delete="CASCADE"),
        reference("video_id", "videos", delete="CASCADE"),
        sa.Column("position", sa.BigInteger(), nullable=False),
        created_at(),
        sa.PrimaryKeyConstraint("playlist_id", "video_id"),
        sa.UniqueConstraint("playlist_id", "position", name="uq_playlist_items_position", deferrable=True, initially="DEFERRED"),
        check("playlist_items_position", "position >= 1"),
    )
    index("playlist_items", "video_id", "video_id")

    create_table(
        "reports",
        id_column(),
        reference("video_id", "videos"),
        reference("reporter_id", "users"),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("description", sa.String(1000)),
        sa.Column("status", sa.Text(), nullable=False, server_default="OPEN"),
        created_at(),
        timestamp("reviewed_at", nullable=True),
        reference("reviewed_by", "users", nullable=True),
        check("reports_reason", "reason IN ('SPAM', 'ABUSE', 'OTHER')"),
        check("reports_description", "description !~ '^[[:space:]]*$'"),
        check("reports_status", "status IN ('OPEN', 'RESOLVED', 'DISMISSED')"),
        check("reports_reviewed_at", "(status <> 'OPEN') = (reviewed_at IS NOT NULL)"),
        check("reports_reviewed_by", "(status <> 'OPEN') = (reviewed_by IS NOT NULL)"),
    )
    index("reports", "open_reporter_video", "reporter_id", "video_id", where="status = 'OPEN'", unique=True)
    index("reports", "status_created", "status", "created_at DESC", "id DESC")
    index("reports", "video_id", "video_id")
    index("reports", "reporter_id", "reporter_id")

    create_table(
        "moderation_actions",
        id_column(),
        reference("video_id", "videos"),
        reference("actor_id", "users"),
        sa.Column("action", sa.Text(), nullable=False),
        reference("report_id", "reports", nullable=True),
        created_at(),
        check("moderation_actions_action", "action IN ('HIDE', 'RESTORE')"),
    )
    index("moderation_actions", "video_created", "video_id", "created_at DESC", "id DESC")
    index("moderation_actions", "actor_id", "actor_id")
    index("moderation_actions", "report_id", "report_id")

    create_triggers()
    grant_app_privileges()


def create_triggers() -> None:
    op.execute("""
        CREATE FUNCTION public.set_updated_at() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog AS $$
        BEGIN
            NEW.updated_at := clock_timestamp();
            RETURN NEW;
        END
        $$
    """)
    for table in ("videos", "video_processing_jobs", "comments", "playlists"):
        op.execute(
            f"CREATE TRIGGER set_updated_at BEFORE UPDATE ON public.{table} "
            "FOR EACH ROW EXECUTE FUNCTION public.set_updated_at()"
        )

    op.execute("""
        CREATE FUNCTION public.check_comment_thread() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog AS $$
        DECLARE
            target record;
            found_parent boolean := false;
            found_reply_to boolean := false;
        BEGIN
            IF TG_OP = 'UPDATE' THEN
                IF (NEW.id, NEW.video_id, NEW.author_id, NEW.parent_id, NEW.reply_to_id, NEW.created_at)
                IS DISTINCT FROM
                (OLD.id, OLD.video_id, OLD.author_id, OLD.parent_id, OLD.reply_to_id, OLD.created_at) THEN
                    RAISE EXCEPTION USING ERRCODE = '23514', CONSTRAINT = 'ck_comments_thread_immutable',
                        MESSAGE = 'Comment identity and thread pointers are immutable';
                END IF;
                RETURN NEW;
            END IF;
            IF NEW.parent_id IS NULL THEN
                RETURN NEW;
            END IF;
            FOR target IN
                SELECT id, parent_id, deleted_at
                FROM public.comments
                WHERE video_id = NEW.video_id AND id IN (NEW.parent_id, NEW.reply_to_id)
                ORDER BY id
                FOR SHARE
            LOOP
                IF target.deleted_at IS NOT NULL THEN
                    CONTINUE;
                END IF;
                IF target.id = NEW.parent_id AND target.parent_id IS NULL THEN
                    found_parent := true;
                END IF;
                IF target.id = NEW.reply_to_id AND
                   (target.id = NEW.parent_id OR target.parent_id = NEW.parent_id) THEN
                    found_reply_to := true;
                END IF;
            END LOOP;
            IF NOT found_parent OR NOT found_reply_to THEN
                RAISE EXCEPTION USING ERRCODE = '23514', CONSTRAINT = 'ck_comments_thread',
                    MESSAGE = 'Comment references must point to a live root and a live comment in its thread';
            END IF;
            RETURN NEW;
        END
        $$
    """)
    op.execute("""
        CREATE TRIGGER check_comment_thread BEFORE INSERT OR UPDATE ON public.comments
        FOR EACH ROW EXECUTE FUNCTION public.check_comment_thread()
    """)


def grant_app_privileges() -> None:
    role = os.environ["DB_APP_USER"]
    if not role or role == os.environ.get("DB_USER"):
        raise ValueError("DB_APP_USER must name the separate application role")
    quoted_role = op.get_context().dialect.identifier_preparer.quote_identifier(role)
    writable_tables = ", ".join(f"public.{table}" for table in TABLES if table != "moderation_actions")
    op.execute(f"GRANT USAGE ON SCHEMA public TO {quoted_role}")
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {writable_tables} TO {quoted_role}")
    op.execute(f"GRANT SELECT, INSERT ON public.moderation_actions TO {quoted_role}")
    op.execute(f"GRANT SELECT ON public.alembic_version TO {quoted_role}")


def downgrade() -> None:
    for table in reversed(TABLES):
        op.drop_table(table, schema="public")
    op.execute("DROP FUNCTION public.check_comment_thread()")
    op.execute("DROP FUNCTION public.set_updated_at()")
