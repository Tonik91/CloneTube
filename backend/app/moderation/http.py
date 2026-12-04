"""HTTP boundary for the reports, moderation, and role management routes."""

import json
import logging
from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.auth import roles
from app.auth.http import current_actor, parse_json, require_mutation
from app.auth.repository import Actor
from app.http_diagnostics import request_id
from app.moderation import repository
from app.videos.cursor import decode_cursor, encode_cursor


router = APIRouter(prefix="/api/v1")
logger = logging.getLogger("uvicorn.error")
Limit = Annotated[int, Query(ge=1, le=100)]
Cursor = Annotated[str | None, Query(min_length=1, max_length=2048)]
Username = Annotated[str, Path(pattern=r"^[a-z0-9_]{3,32}$")]
VerifiedActor = Annotated[Actor, Depends(require_mutation)]


class ReportInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    reason: repository.Reason
    description: str | None = Field(default=None, max_length=1000)

    @field_validator("description")
    @classmethod
    def check_description(cls, value: str | None) -> str | None:
        if value is not None and "\x00" in value:
            raise ValueError("Description contains NUL")
        return value if value and value.strip() else None


class ReviewInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    decision: repository.Decision


class ModerateInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    moderation: repository.Moderation
    report_id: UUID | None = None

    @field_validator("report_id")
    @classmethod
    def check_report_id(cls, value: UUID | None) -> UUID:
        if value is None:
            raise ValueError("Expected a report UUID")
        return value


class RoleInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    role: roles.Role


async def read_report(request: Request) -> ReportInput:
    return await parse_json(request, ReportInput)


async def read_review(request: Request) -> ReviewInput:
    return await parse_json(request, ReviewInput)


async def read_moderation(request: Request) -> ModerateInput:
    return await parse_json(request, ModerateInput)


async def read_role(request: Request) -> RoleInput:
    return await parse_json(request, RoleInput)


def current_staff(actor: Annotated[Actor, Depends(current_actor)]) -> Actor:
    if actor.role not in roles.STAFF_ROLES:
        raise HTTPException(403)
    return actor


def require_staff_mutation(actor: VerifiedActor) -> Actor:
    if actor.role not in roles.STAFF_ROLES:
        raise HTTPException(403)
    return actor


def current_admin(actor: Annotated[Actor, Depends(current_actor)]) -> Actor:
    if actor.role != "ADMIN":
        raise HTTPException(403)
    return actor


def require_admin_mutation(actor: VerifiedActor) -> Actor:
    return current_admin(actor)


@router.post("/videos/{video_id}/reports", status_code=201, operation_id="createReport")
def create_report(request: Request, video_id: UUID, actor: VerifiedActor,
                  report: Annotated[ReportInput, Depends(read_report)]):
    try:
        with request.app.state.engine.begin() as connection:
            return repository.create_report(connection, video_id, actor.id, report.reason, report.description)
    except repository.ModerationTargetNotFound:
        raise HTTPException(404) from None
    except repository.ReportConflict:
        raise HTTPException(409) from None


@router.get("/moderation/reports", operation_id="listReports")
def list_reports(request: Request, actor: Annotated[Actor, Depends(current_staff)],
                 limit: Limit = 20, cursor: Cursor = None, status: repository.ReportStatus = "OPEN"):
    key = request.app.state.auth.csrf_key
    scope = f"listReports-v1:{actor.id}:{status}".encode("ascii")
    try:
        after = decode_cursor(key, scope, cursor) if cursor is not None else None
    except ValueError as error:
        raise HTTPException(422) from error
    try:
        with request.app.state.engine.connect() as connection:
            items = repository.list_reports(connection, actor.id, status, limit + 1, after)
    except roles.ForbiddenRole:
        raise HTTPException(403) from None

    next_cursor = None
    if len(items) > limit:
        items.pop()
        last = items[-1]
        next_cursor = encode_cursor(key, scope, last["created_at"], last["id"])
    return {"items": items, "next_cursor": next_cursor}


@router.patch("/moderation/reports/{report_id}", operation_id="reviewReport")
def review_report(request: Request, report_id: UUID, actor: Annotated[Actor, Depends(require_staff_mutation)],
                  review: Annotated[ReviewInput, Depends(read_review)]):
    try:
        with request.app.state.engine.begin() as connection:
            return repository.review_report(connection, report_id, actor.id, review.decision)
    except roles.ForbiddenRole:
        raise HTTPException(403) from None
    except repository.ModerationTargetNotFound:
        raise HTTPException(404) from None
    except repository.ReportConflict:
        raise HTTPException(409) from None


@router.put("/moderation/videos/{video_id}", status_code=204, operation_id="moderateVideo")
def moderate_video(request: Request, video_id: UUID, actor: Annotated[Actor, Depends(require_staff_mutation)],
                   moderation: Annotated[ModerateInput, Depends(read_moderation)]):
    try:
        with request.app.state.engine.begin() as connection:
            repository.moderate_video(connection, video_id, actor.id, moderation.moderation, moderation.report_id)
    except roles.ForbiddenRole:
        raise HTTPException(403) from None
    except repository.ModerationTargetNotFound:
        raise HTTPException(404) from None
    return Response(status_code=204)


@router.get("/admin/users/{username}/role", operation_id="getUserRole")
def get_user_role(request: Request, username: Username, actor: Annotated[Actor, Depends(current_admin)]):
    try:
        with request.app.state.engine.connect() as connection:
            role = roles.get_user_role(connection, actor.id, username)
    except roles.ForbiddenRole:
        raise HTTPException(403) from None
    except roles.AccountNotFound:
        raise HTTPException(404) from None
    return {"role": role}


@router.put("/admin/users/{username}/role", status_code=204, operation_id="assignRole")
def assign_role(request: Request, username: Username, actor: Annotated[Actor, Depends(require_admin_mutation)],
                assignment: Annotated[RoleInput, Depends(read_role)]):
    try:
        with request.app.state.engine.begin() as connection:
            change = roles.assign_role(connection, actor.id, username, assignment.role)
    except roles.ForbiddenRole:
        raise HTTPException(403) from None
    except roles.AccountNotFound:
        raise HTTPException(404) from None
    except roles.LastAdmin:
        raise HTTPException(409) from None
    if change is not None:
        logger.info(json.dumps({
            "event": "ADMIN_ROLE_CHANGED",
            "timestamp": datetime.now(UTC).isoformat(),
            "actor_id": str(actor.id),
            "target_id": str(change.target_id),
            "previous_role": change.previous_role,
            "new_role": assignment.role,
            "request_id": request_id(request.scope),
        }))
    return Response(status_code=204)
