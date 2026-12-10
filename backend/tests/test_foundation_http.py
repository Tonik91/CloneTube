import hashlib
from contextlib import asynccontextmanager, nullcontext
from traceback import format_exception

import pytest
import yaml
from botocore.exceptions import ClientError
from httpx import ASGITransport, AsyncClient
from sqlalchemy.exc import OperationalError

from app import main
from app.channels import repository as channels
from app.preferences.model import PLAYBACK_RATES


pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def application(runtime):
    return main.create_app()


@pytest.fixture
async def client(application):
    async with application.router.lifespan_context(application):
        async with AsyncClient(transport=ASGITransport(app=application), base_url="http://testserver") as test_client:
            yield test_client


@pytest.fixture
def runtime(monkeypatch, tmp_path):
    password = tmp_path / "db-password"
    password.write_text("synthetic test password\n", encoding="utf-8")
    monkeypatch.setenv("DB_USER", "clonetube_app")
    monkeypatch.setenv("DB_PASSWORD_FILE", str(password))
    csrf_secret = tmp_path / "csrf-secret"
    csrf_secret.write_text("af" * 32, encoding="utf-8")
    monkeypatch.setenv("CSRF_SECRET_FILE", str(csrf_secret))
    monkeypatch.setenv("CLONETUBE_ORIGIN", "http://localhost:8080")

    class Storage:
        available = True
        probes = 0

        def check_ready(self):
            self.probes += 1
            if not self.available:
                raise ClientError({"Error": {"Code": "AccessDenied"}}, "ListObjectsV2")

    store = Storage()
    monkeypatch.setattr(main.S3Storage, "from_environment", lambda _: store)

    @asynccontextmanager
    async def no_database_maintenance(_engine):
        yield

    monkeypatch.setattr(main, "maintain_uploads", no_database_maintenance)
    return store


async def test_swagger_serves_approved_contract_with_connected_api_routes(client):
    raw_contract = main.CONTRACT_PATH.read_bytes()
    assert hashlib.sha256(raw_contract).hexdigest() == (
        "498b2150ee5cc57d534e7914da6d418e61b90373dc1eeea62081396369ceba81"
    )

    schema = await client.get("/openapi.json")
    docs = await client.get("/docs")

    assert schema.status_code == 200
    assert schema.json() == yaml.safe_load(raw_contract)
    assert schema.json()["info"]["version"] == "0.6.0"
    assert schema.json()["servers"] == [{"url": "/api/v1"}]
    methods = {"get", "post", "put", "patch", "delete", "head", "options", "trace"}
    published = {
        (method, f"/api/v1{path}")
        for path, operations in schema.json()["paths"].items()
        for method in operations.keys() & methods
    }
    connected = {
        (method, path)
        for path, operations in main.create_app().openapi()["paths"].items()
        if path.startswith("/api/v1/")
        for method in operations.keys() & methods
    }
    assert len(published) == 64
    assert connected == published
    assert docs.status_code == 200
    assert "CloneTube" in docs.text
    assert "/openapi.json" in docs.text
    assert "/docs/assets/swagger-ui-bundle.js" in docs.text
    assert "https://" not in docs.text
    assert (await client.get("/docs/assets/main.py")).status_code == 404
    assert (await client.post("/api/v1/auth/register")).status_code == 403
    assert (await client.get("/api/v1/me")).status_code == 401
    assert (await client.get("/api/v1/me/preferences")).status_code == 401
    assert (await client.put("/api/v1/me/preferences")).status_code == 401
    preferences = schema.json()["components"]["schemas"]["AccountPreferences"]
    assert preferences["additionalProperties"] is False
    assert set(preferences["required"]) == {"theme", "comment_mode", "autoplay", "autoplay_next", "playback_rate"}
    assert preferences["properties"]["playback_rate"]["enum"] == list(PLAYBACK_RATES)
    invalid_feed = await client.get("/api/v1/videos", params={"limit": 0})
    assert invalid_feed.status_code == 422
    assert invalid_feed.json()["code"] == "INVALID_INPUT"
    assert invalid_feed.headers["cache-control"] == "private, no-store"


async def test_live_and_ready_need_independent_checks(client, runtime, monkeypatch):
    def database_is_current(engine, heads):
        assert heads == {"0008_user_preferences"}
        assert engine.url.username == "clonetube_app"
        return True

    monkeypatch.setattr(main, "is_database_ready", database_is_current)
    assert (await client.get("/internal/live")).json() == {"status": "ok"}
    assert runtime.probes == 0
    assert (await client.get("/internal/ready")).json() == {"status": "ok"}
    assert runtime.probes == 1
    runtime.available = False
    failed = await client.get("/internal/ready")
    assert failed.status_code == 503
    assert failed.json() == {"status": "storage_unavailable"}
    assert (await client.get("/internal/live")).status_code == 200


@pytest.mark.parametrize("db_probe", ["lagging", "failed"])
async def test_unready_database_stops_storage_probe(client, runtime, monkeypatch, db_probe):
    def check(engine, heads):
        if db_probe == "failed":
            raise OperationalError(None, None, RuntimeError("private server details"))
        return False

    monkeypatch.setattr(main, "is_database_ready", check)
    expected = {"lagging": "schema_not_current", "failed": "database_unavailable"}
    response = await client.get("/internal/ready")
    assert response.status_code == 503
    assert response.json() == {"status": expected[db_probe]}
    assert runtime.probes == 0


@pytest.mark.parametrize("database_error", [False, True])
async def test_request_failure_logs_only_safe_diagnostics(application, client, monkeypatch, caplog, database_error):
    markers = {
        "exception": "SEC02-SYNTHETIC-EXCEPTION",
        "path": "sec02_synthetic_path",
        "query": "SEC02-SYNTHETIC-QUERY",
        "cookie": "SEC02-SYNTHETIC-COOKIE",
        "authorization": "SEC02-SYNTHETIC-AUTHORIZATION",
        "body": "SEC02-SYNTHETIC-BODY",
    }
    request_id = "a0" * 16

    def failed_channel(*_):
        error = RuntimeError(markers["exception"])
        if database_error:
            raise OperationalError(None, None, error)
        raise error

    monkeypatch.setattr(channels, "get_channel", failed_channel)
    monkeypatch.setattr(application.state.engine, "connect", nullcontext)
    response = await client.request(
        "GET", f"/api/v1/channels/{markers['path']}",
        params={"marker": markers["query"]},
        headers={
            "X-Request-ID": request_id,
            "Cookie": f"synthetic={markers['cookie']}",
            "Authorization": f"Bearer {markers['authorization']}",
        },
        content=markers["body"],
    )
    status = 503 if database_error else 500
    code = "DATABASE_UNAVAILABLE" if database_error else "INTERNAL_ERROR"

    assert response.status_code == status
    assert response.headers["Cache-Control"] == "private, no-store"
    diagnostic = f"request_id={request_id} route=/api/v1/channels/{{username}} status={status} code={code}"
    assert diagnostic in caplog.text
    for marker in markers.values():
        assert marker not in response.text
        assert marker not in caplog.text


async def test_lifespan_failure_hides_configuration_exception(runtime, monkeypatch, caplog):
    marker = "postgresql://synthetic:SEC02-SYNTHETIC-DSN@localhost/synthetic"

    def broken_engine(_):
        raise ValueError(marker)

    monkeypatch.setattr(main, "create_database_engine", broken_engine)
    app = main.create_app()
    with pytest.raises(RuntimeError, match="^Application lifecycle failed$") as failure:
        async with app.router.lifespan_context(app):
            pytest.fail("A failed startup must not start serving requests")

    assert marker not in "".join(format_exception(failure.value))
    assert marker not in caplog.text
    assert "APPLICATION_LIFECYCLE_FAILED" in caplog.text
