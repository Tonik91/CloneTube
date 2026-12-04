"""Verify the approved inputs and HTTP authorization boundary without database side effects."""

import json
import logging
from contextlib import contextmanager
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import SQLAlchemyError

from app import main
from app.auth import roles
from app.auth.http import current_actor, require_mutation
from app.auth.repository import Actor
from app.moderation.http import ReportInput


VIDEO = f"/api/v1/videos/{uuid4()}/reports"
QUEUE = "/api/v1/moderation/reports"
REVIEW = f"{QUEUE}/{uuid4()}"
MODERATE = f"/api/v1/moderation/videos/{uuid4()}"
ASSIGN = "/api/v1/admin/users/target_user/role"


@pytest.fixture
def application():
    return main.create_app()


def override_actor(application, role):
    actor = Actor(uuid4(), "synthetic_staff", role, uuid4())
    application.dependency_overrides[current_actor] = lambda: actor
    application.dependency_overrides[require_mutation] = lambda: actor
    return actor


def test_staff_and_admin_roles_are_checked_before_operation(application):
    client = TestClient(application)
    override_actor(application, "USER")
    for response in (
        client.get(QUEUE),
        client.patch(REVIEW, json={"decision": "DISMISS"}),
        client.put(MODERATE, json={"moderation": "VISIBLE"}),
        client.get(ASSIGN),
        client.put(ASSIGN, json={"role": "MODERATOR"}),
    ):
        assert response.status_code == 403
        assert response.json()["code"] == "FORBIDDEN"
        assert response.headers["cache-control"] == "private, no-store"
    override_actor(application, "MODERATOR")
    assert client.get(ASSIGN).status_code == 403
    assert client.put(ASSIGN, json={"role": "ADMIN"}).status_code == 403


def test_role_get_requires_a_session(application):
    response = TestClient(application).get(ASSIGN)
    assert response.status_code == 401
    assert response.json()["code"] == "UNAUTHENTICATED"


@pytest.mark.parametrize(("result", "status", "code"), [
    ("ADMIN", 200, None),
    (roles.ForbiddenRole, 403, "FORBIDDEN"),
    (roles.AccountNotFound, 404, "NOT_FOUND"),
    (SQLAlchemyError, 503, "SERVICE_UNAVAILABLE"),
])
def test_role_get_reads_the_current_role(application, monkeypatch, result, status, code):
    actor = override_actor(application, "ADMIN")
    connection = object()

    class Engine:
        @contextmanager
        def connect(self):
            yield connection

    def get_user_role(database, actor_id, username):
        assert database is connection
        assert actor_id == actor.id
        assert username == "target_user"
        if isinstance(result, type):
            raise result
        return result

    application.state.engine = Engine()
    monkeypatch.setattr(roles, "get_user_role", get_user_role, raising=False)
    response = TestClient(application).get(ASSIGN)
    assert response.status_code == status
    assert response.headers["cache-control"] == "private, no-store"
    if status == 200:
        assert response.json() == {"role": result}
    else:
        assert response.json()["code"] == code


@pytest.mark.parametrize(("method", "path", "payload"), [
    ("POST", VIDEO, {"reason": "UNSUPPORTED"}),
    ("POST", VIDEO, {"reason": "SPAM", "description": "🙂" * 1001}),
    ("POST", VIDEO, {"reason": "ABUSE", "description": "\x00"}),
    ("POST", VIDEO, {"reason": "SPAM", "description": 123}),
    ("POST", VIDEO, {"reason": "SPAM", "status": "RESOLVED"}),
    ("PATCH", REVIEW, {"decision": "DISMISSED"}),
    ("PUT", MODERATE, {"moderation": "HIDE"}),
    ("PUT", MODERATE, {"moderation": "VISIBLE", "report_id": None}),
    ("PUT", MODERATE, {"moderation": "VISIBLE", "report_id": "invalid"}),
    ("PUT", ASSIGN, {"role": "OWNER"}),
    ("PUT", "/api/v1/admin/users/BAD_USER/role", {"role": "ADMIN"}),
    ("GET", "/api/v1/admin/users/BAD_USER/role", None),
])
def test_invalid_input_never_reaches_database(application, method, path, payload):
    override_actor(application, "ADMIN")
    response = TestClient(application).request(method, path, json=payload)
    assert response.status_code == 422
    assert response.json()["code"] == "INVALID_INPUT"


def test_queue_validates_filters_and_mutation_requires_json(application):
    override_actor(application, "MODERATOR")
    client = TestClient(application)
    for params in ({"limit": 0}, {"limit": 101}, {"status": "CLOSED"}, {"cursor": ""}):
        assert client.get(QUEUE, params=params).status_code == 422
    assert client.patch(REVIEW, content='{"decision":"RESOLVE"}').status_code == 415


def test_description_limits_and_normalization():
    assert ReportInput(reason="OTHER").description is None
    assert ReportInput(reason="ABUSE", description=" \t\n").description is None
    description = "🙂" * 1000
    assert ReportInput(reason="SPAM", description=description).description == description
    assert ReportInput(reason="OTHER", description=" test ").description == " test "


@pytest.mark.parametrize(("changed", "commit_fails", "request_id", "status"), [
    (True, False, "a" * 32, 204), (True, False, "invalid-id", 204),
    (False, False, "a" * 32, 204), (True, True, "a" * 32, 503),
])
def test_role_change_event_only_follows_a_successful_commit(
    application, monkeypatch, caplog, changed, commit_fails, request_id, status,
):
    class Engine:
        @contextmanager
        def begin(self):
            yield None
            assert not caplog.messages
            if commit_fails:
                raise SQLAlchemyError

    target_id = uuid4()
    change = roles.RoleChange(target_id, "USER") if changed else None
    application.state.engine = Engine()
    monkeypatch.setattr(roles, "assign_role", lambda *_: change)
    actor = override_actor(application, "ADMIN")
    before = datetime.now(UTC)
    with caplog.at_level(logging.INFO, logger="uvicorn.error"):
        response = TestClient(application).put(ASSIGN, headers={"X-Request-ID": request_id}, json={"role": "ADMIN"})
    assert response.status_code == status
    audit = [record.message for record in caplog.records if record.levelno == logging.INFO]
    errors = [record.message for record in caplog.records if record.levelno == logging.ERROR]
    assert len(audit) == int(changed and not commit_fails)
    assert len(errors) == int(commit_fails)
    if commit_fails:
        assert errors == [
            f"request_id={request_id} route=/api/v1/admin/users/{{username}}/role status=503 code=DATABASE_UNAVAILABLE"
        ]
    assert "target_user" not in caplog.text
    assert "synthetic_staff" not in caplog.text
    if audit:
        event = json.loads(audit[0])
        timestamp = datetime.fromisoformat(event.pop("timestamp"))
        assert before <= timestamp <= datetime.now(UTC)
        logged_request_id = event.pop("request_id")
        assert UUID(hex=logged_request_id).hex == logged_request_id
        if request_id != "invalid-id":
            assert logged_request_id == request_id
        assert event == {
            "event": "ADMIN_ROLE_CHANGED",
            "actor_id": str(actor.id),
            "target_id": str(target_id),
            "previous_role": "USER",
            "new_role": "ADMIN",
        }
