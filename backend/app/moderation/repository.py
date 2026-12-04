"""Reports, staff queue, and atomic review and moderation decisions."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.engine import Connection

from app.auth.roles import STAFF_ROLES, ForbiddenRole, lock_role
from app.videos.repository import CAN_WATCH, VIDEO_WITH_CHANNEL, lock_watchable_video


Reason = Literal["SPAM", "ABUSE", "OTHER"]
ReportStatus = Literal["OPEN", "RESOLVED", "DISMISSED"]
Decision = Literal["DISMISS", "RESOLVE", "HIDE", "RESTORE"]
Moderation = Literal["VISIBLE", "HIDDEN"]

REPORT_FIELDS = "id, video_id, reason, description, status, created_at"
REPORT_PROJECTION = f"""
    r.id, r.video_id, r.reason,
    CASE WHEN {CAN_WATCH} THEN r.description END AS description,
    r.status, r.created_at
"""


class ModerationTargetNotFound(Exception):
    pass


class ReportConflict(Exception):
    pass


def create_report(
    connection: Connection, video_id: UUID, reporter_id: UUID, reason: Reason, description: str | None,
    *, entity_id: UUID | None = None,
) -> dict:
    if not lock_watchable_video(connection, video_id, reporter_id):
        raise ModerationTargetNotFound
    row = connection.execute(text(f"""
        INSERT INTO public.reports (id, video_id, reporter_id, reason, description)
        VALUES (COALESCE(CAST(:entity_id AS uuid), gen_random_uuid()),
                :video_id, :reporter_id, :reason, :description)
        ON CONFLICT (reporter_id, video_id) WHERE status = 'OPEN' DO NOTHING
        RETURNING {REPORT_FIELDS}
    """), dict(video_id=video_id, reporter_id=reporter_id, reason=reason,
               description=description, entity_id=entity_id)).mappings().one_or_none()
    if row is None:
        raise ReportConflict
    return dict(row)


def list_reports(
    connection: Connection, viewer_id: UUID, status: ReportStatus, limit: int,
    after: tuple[datetime, UUID] | None,
) -> list[dict]:
    params = dict(viewer_id=viewer_id, staff_roles=list(STAFF_ROLES), status=status, limit=limit)
    after_condition = ""
    if after is not None:
        after_condition = "AND (r.created_at, r.id) < (:after_time, :after_id)"
        params.update(after_time=after[0], after_id=after[1])

    # Evaluate the current role and every report projection in the same snapshot.
    # The outer join distinguishes a forbidden request from an empty queue.
    rows = connection.execute(text(f"""
        SELECT page.* FROM public.users AS staff
        LEFT JOIN LATERAL (
            SELECT {REPORT_PROJECTION}
            {VIDEO_WITH_CHANNEL}
            JOIN public.reports AS r ON r.video_id = v.id
            WHERE r.status = :status {after_condition}
            ORDER BY r.created_at DESC, r.id DESC
            LIMIT :limit
        ) AS page ON true
        WHERE staff.id = :viewer_id AND staff.role = ANY(:staff_roles)
        ORDER BY page.created_at DESC, page.id DESC
    """), params).mappings().all()
    if not rows:
        raise ForbiddenRole
    return [dict(row) for row in rows if row["id"] is not None]


def lock_video(connection: Connection, video_id: UUID):
    video = connection.execute(text("""
        SELECT moderation, visibility, deleted_at
        FROM public.videos WHERE id = :video_id FOR UPDATE
    """), {"video_id": video_id}).mappings().one_or_none()
    if video is None:
        raise ModerationTargetNotFound
    return video


def lock_report(connection: Connection, video_id: UUID, report_id: UUID) -> ReportStatus:
    status = connection.execute(text("""
        SELECT status FROM public.reports
        WHERE id = :report_id AND video_id = :video_id FOR UPDATE
    """), {"video_id": video_id, "report_id": report_id}).scalar_one_or_none()
    if status is None:
        raise ModerationTargetNotFound
    return status


def set_moderation(
    connection: Connection, video_id: UUID, report_id: UUID | None, actor_id: UUID,
    current: Moderation, desired: Moderation,
) -> None:
    if current == desired:
        return
    params = dict(video_id=video_id, report_id=report_id, actor_id=actor_id,
                  moderation=desired, action="HIDE" if desired == "HIDDEN" else "RESTORE")
    connection.execute(text("""
        UPDATE public.videos SET moderation = :moderation WHERE id = :video_id
    """), params)
    connection.execute(text("""
        INSERT INTO public.moderation_actions (video_id, report_id, actor_id, action)
        VALUES (:video_id, :report_id, :actor_id, :action)
    """), params)


def review_report(connection: Connection, report_id: UUID, actor_id: UUID, decision: Decision) -> dict:
    lock_role(connection, actor_id)
    video_id = connection.execute(
        text("SELECT video_id FROM public.reports WHERE id = :report_id"),
        {"report_id": report_id},
    ).scalar_one_or_none()
    if video_id is None:
        raise ModerationTargetNotFound
    video = lock_video(connection, video_id)
    if lock_report(connection, video_id, report_id) != "OPEN":
        raise ReportConflict
    if decision in ("HIDE", "RESTORE"):
        if video["deleted_at"] is not None:
            raise ModerationTargetNotFound
        desired = "HIDDEN" if decision == "HIDE" else "VISIBLE"
        set_moderation(connection, video_id, report_id, actor_id, video["moderation"], desired)

    connection.execute(text("""
        UPDATE public.reports
        SET status = :status, reviewed_at = clock_timestamp(), reviewed_by = :viewer_id
        WHERE id = :report_id
    """), dict(status="DISMISSED" if decision == "DISMISS" else "RESOLVED",
               report_id=report_id, viewer_id=actor_id))
    row = connection.execute(text(f"""
        SELECT {REPORT_PROJECTION}
        {VIDEO_WITH_CHANNEL}
        JOIN public.reports AS r ON r.video_id = v.id
        WHERE r.id = :report_id
    """), dict(report_id=report_id, viewer_id=actor_id)).mappings().one()
    return dict(row)


def moderate_video(
    connection: Connection, video_id: UUID, actor_id: UUID,
    desired: Moderation, report_id: UUID | None,
) -> None:
    lock_role(connection, actor_id)
    video = lock_video(connection, video_id)
    if video["deleted_at"] is not None or (video["visibility"] == "PRIVATE" and report_id is None):
        raise ModerationTargetNotFound
    if report_id is not None:
        lock_report(connection, video_id, report_id)
    set_moderation(connection, video_id, report_id, actor_id, video["moderation"], desired)
