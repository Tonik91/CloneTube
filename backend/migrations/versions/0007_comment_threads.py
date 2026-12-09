"""Store exact comment parents and index bounded discussion pages."""

import os

from alembic import op

revision = "0007_comment_threads"
down_revision = "0006_video_views"
branch_labels = None
depends_on = None

MAX_DEPTH = 50


def upgrade() -> None:
    op.execute(f"""
        DROP TRIGGER check_comment_thread ON public.comments;
        DROP TRIGGER set_updated_at ON public.comments;
        ALTER TABLE public.comments
            ADD COLUMN root_id uuid,
            ADD COLUMN depth smallint,
            ADD COLUMN position bigint,
            ADD COLUMN live_subtree_size bigint NOT NULL DEFAULT 0;

        WITH RECURSIVE tree AS (
            SELECT id, video_id, id AS root_id, 0 AS depth, created_at AS sort_at
            FROM public.comments WHERE parent_id IS NULL
            UNION ALL
            SELECT c.id, c.video_id, tree.root_id, tree.depth + 1,
                   greatest(c.created_at, tree.sort_at)
            FROM tree
            JOIN public.comments AS c ON c.video_id = tree.video_id AND c.reply_to_id = tree.id
            WHERE tree.depth < {MAX_DEPTH}
        ), ordered AS (
            SELECT *, row_number() OVER (ORDER BY sort_at, depth, id) AS position
            FROM tree
        )
        UPDATE public.comments AS c
        SET parent_id = c.reply_to_id, root_id = NULLIF(o.root_id, c.id),
            depth = o.depth, position = o.position
        FROM ordered AS o WHERE c.id = o.id;

        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM public.comments WHERE depth IS NULL) THEN
                RAISE EXCEPTION 'Existing comment ancestry is invalid or exceeds {MAX_DEPTH} levels';
            END IF;
        END
        $$;

        WITH RECURSIVE ancestors AS (
            SELECT id, video_id, parent_id, depth FROM public.comments WHERE deleted_at IS NULL
            UNION ALL
            SELECT parent.id, parent.video_id, parent.parent_id, parent.depth
            FROM ancestors AS child
            JOIN public.comments AS parent ON parent.video_id = child.video_id AND parent.id = child.parent_id
            WHERE parent.depth = child.depth - 1
        ), sizes AS (
            SELECT id, count(*) AS total FROM ancestors GROUP BY id
        )
        UPDATE public.comments AS c SET live_subtree_size = sizes.total
        FROM sizes WHERE sizes.id = c.id;

        ALTER TABLE public.comments
            DROP CONSTRAINT fk_comments_reply_to,
            DROP CONSTRAINT ck_comments_pointers,
            DROP CONSTRAINT ck_comments_self,
            DROP COLUMN reply_to_id,
            ALTER COLUMN depth SET NOT NULL,
            ALTER COLUMN position SET NOT NULL,
            ALTER COLUMN position ADD GENERATED ALWAYS AS IDENTITY,
            ADD CONSTRAINT fk_comments_root FOREIGN KEY (video_id, root_id)
                REFERENCES public.comments (video_id, id),
            ADD CONSTRAINT ck_comments_depth CHECK (
                (depth = 0 AND parent_id IS NULL AND root_id IS NULL)
                OR (depth BETWEEN 1 AND {MAX_DEPTH} AND parent_id IS NOT NULL AND root_id IS NOT NULL)
            ),
            ADD CONSTRAINT ck_comments_self CHECK (parent_id IS DISTINCT FROM id AND root_id IS DISTINCT FROM id),
            ADD CONSTRAINT ck_comments_live_size CHECK (
                live_subtree_size >= CASE WHEN deleted_at IS NULL THEN 1 ELSE 0 END
            );
        SELECT setval(pg_get_serial_sequence('public.comments', 'position'),
                      COALESCE(max(position), 1), max(position) IS NOT NULL)
        FROM public.comments;

        CREATE INDEX ix_comments_visible_roots ON public.comments (video_id, created_at DESC, id DESC)
            WHERE parent_id IS NULL AND live_subtree_size > 0;
        CREATE INDEX ix_comments_thread_position ON public.comments (video_id, root_id, position)
            WHERE live_subtree_size > 0;

        CREATE TRIGGER set_updated_at BEFORE UPDATE ON public.comments
            FOR EACH ROW WHEN (OLD.content IS DISTINCT FROM NEW.content OR OLD.deleted_at IS DISTINCT FROM NEW.deleted_at)
            EXECUTE FUNCTION public.set_updated_at();
    """)
    role = os.environ.get("DB_APP_USER", "clonetube_app")
    quoted_role = op.get_context().dialect.identifier_preparer.quote_identifier(role)
    op.execute("""
        ALTER TABLE clonetube_demo.installation ADD COLUMN comment_threads_seeded boolean NOT NULL DEFAULT false
    """)
    op.execute(f"GRANT UPDATE (comment_threads_seeded) ON clonetube_demo.installation TO {quoted_role}")
    op.execute(f"""
        CREATE FUNCTION public.prepare_comment_node() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog AS $$
        DECLARE
            target record;
            thread_id uuid;
        BEGIN
            IF TG_OP = 'UPDATE' THEN
                IF (NEW.id, NEW.video_id, NEW.author_id, NEW.parent_id, NEW.root_id,
                    NEW.depth, NEW.position, NEW.created_at)
                IS DISTINCT FROM
                   (OLD.id, OLD.video_id, OLD.author_id, OLD.parent_id, OLD.root_id,
                    OLD.depth, OLD.position, OLD.created_at)
                THEN
                    RAISE EXCEPTION USING ERRCODE = '23514', CONSTRAINT = 'ck_comments_thread_immutable',
                        MESSAGE = 'Comment identity and ancestry are immutable';
                END IF;
                IF OLD.deleted_at IS NOT NULL AND NEW.deleted_at IS DISTINCT FROM OLD.deleted_at THEN
                    RAISE EXCEPTION USING ERRCODE = '23514', CONSTRAINT = 'ck_comments_deleted',
                        MESSAGE = 'Deleted comments cannot be restored';
                END IF;
                IF OLD.deleted_at IS NULL AND NEW.deleted_at IS NOT NULL THEN
                    NEW.live_subtree_size := OLD.live_subtree_size - 1;
                END IF;
                RETURN NEW;
            END IF;

            NEW.root_id := NULL;
            NEW.depth := 0;
            NEW.live_subtree_size := CASE WHEN NEW.deleted_at IS NULL THEN 1 ELSE 0 END;
            IF NEW.parent_id IS NULL THEN
                RETURN NEW;
            END IF;

            SELECT COALESCE(root_id, id) INTO thread_id
            FROM public.comments WHERE video_id = NEW.video_id AND id = NEW.parent_id;
            PERFORM 1 FROM public.comments WHERE video_id = NEW.video_id AND id = thread_id FOR NO KEY UPDATE;
            SELECT root_id, depth, deleted_at INTO target
            FROM public.comments WHERE video_id = NEW.video_id AND id = NEW.parent_id FOR NO KEY UPDATE;
            IF NOT FOUND OR target.deleted_at IS NOT NULL THEN
                RAISE EXCEPTION USING ERRCODE = '23514', CONSTRAINT = 'ck_comments_thread',
                    MESSAGE = 'Comment parent must be live and belong to the same video';
            END IF;
            IF target.depth >= {MAX_DEPTH} THEN
                RAISE EXCEPTION USING ERRCODE = '23514', CONSTRAINT = 'ck_comments_depth',
                    MESSAGE = 'Comment depth exceeds {MAX_DEPTH}';
            END IF;
            NEW.root_id := thread_id;
            NEW.depth := target.depth + 1;
            RETURN NEW;
        END
        $$;

        CREATE FUNCTION public.adjust_comment_ancestors() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog AS $$
        DECLARE
            delta integer := 1;
        BEGIN
            IF NEW.parent_id IS NULL THEN
                RETURN NULL;
            END IF;
            IF TG_OP = 'UPDATE' THEN
                IF OLD.deleted_at IS NOT NULL OR NEW.deleted_at IS NULL THEN
                    RETURN NULL;
                END IF;
                delta := -1;
            ELSIF NEW.deleted_at IS NOT NULL THEN
                RETURN NULL;
            END IF;

            WITH RECURSIVE ancestors AS (
                SELECT id, parent_id, depth FROM public.comments
                WHERE video_id = NEW.video_id AND id = NEW.parent_id
                UNION ALL
                SELECT parent.id, parent.parent_id, parent.depth
                FROM ancestors AS child
                JOIN public.comments AS parent ON parent.video_id = NEW.video_id AND parent.id = child.parent_id
                WHERE parent.depth = child.depth - 1
            )
            UPDATE public.comments AS c SET live_subtree_size = c.live_subtree_size + delta
            FROM ancestors AS a WHERE c.id = a.id;
            RETURN NULL;
        END
        $$;

        CREATE TRIGGER prepare_comment_node BEFORE INSERT OR UPDATE ON public.comments
            FOR EACH ROW EXECUTE FUNCTION public.prepare_comment_node();
        CREATE TRIGGER adjust_comment_ancestors AFTER INSERT OR UPDATE OF deleted_at ON public.comments
            FOR EACH ROW EXECUTE FUNCTION public.adjust_comment_ancestors();
    """)


def downgrade() -> None:
    op.execute("""
        ALTER TABLE clonetube_demo.installation DROP COLUMN comment_threads_seeded;
        DROP TRIGGER adjust_comment_ancestors ON public.comments;
        DROP TRIGGER prepare_comment_node ON public.comments;
        DROP TRIGGER set_updated_at ON public.comments;
        DROP FUNCTION public.adjust_comment_ancestors();
        DROP FUNCTION public.prepare_comment_node();
        DROP INDEX public.ix_comments_visible_roots;
        DROP INDEX public.ix_comments_thread_position;

        ALTER TABLE public.comments
            ADD COLUMN reply_to_id uuid,
            DROP CONSTRAINT ck_comments_depth,
            DROP CONSTRAINT ck_comments_self;
        UPDATE public.comments SET reply_to_id = parent_id, parent_id = root_id WHERE root_id IS NOT NULL;
        ALTER TABLE public.comments
            DROP COLUMN root_id,
            DROP COLUMN depth,
            DROP COLUMN position,
            DROP COLUMN live_subtree_size,
            ADD CONSTRAINT fk_comments_reply_to FOREIGN KEY (video_id, reply_to_id)
                REFERENCES public.comments (video_id, id) ON DELETE NO ACTION ON UPDATE RESTRICT,
            ADD CONSTRAINT ck_comments_pointers CHECK ((parent_id IS NULL) = (reply_to_id IS NULL)),
            ADD CONSTRAINT ck_comments_self CHECK (parent_id IS DISTINCT FROM id AND reply_to_id IS DISTINCT FROM id);
        CREATE TRIGGER check_comment_thread BEFORE INSERT OR UPDATE ON public.comments
            FOR EACH ROW EXECUTE FUNCTION public.check_comment_thread();
        CREATE TRIGGER set_updated_at BEFORE UPDATE ON public.comments
            FOR EACH ROW EXECUTE FUNCTION public.set_updated_at();
    """)
