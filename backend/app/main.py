import os
from contextlib import asynccontextmanager

import yaml
from botocore.exceptions import BotoCoreError, ClientError
from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy.exc import SQLAlchemyError
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.auth.http import require_mutation, router as auth_router
from app.auth.security import PasswordCapacityExceeded
from app.channels.http import router as channels_router
from app.comments.http import router as comments_router
from app.db import create_database_engine, expected_schema_heads, is_database_ready
from app.http_diagnostics import SafeHTTPResponses, log_http_error, logger
from app.media.storage import S3Storage
from app.media.upload import create_upload_router
from app.media.upload_maintenance import maintain_uploads
from app.moderation.http import router as moderation_router
from app.playlists.http import router as playlists_router
from app.preferences.http import router as preferences_router
from app.reactions.http import router as reactions_router
from app.settings import BACKEND_ROOT, AuthSettings, DatabaseSettings
from app.videos.http import router as videos_router
from app.videos.playback_http import router as playback_router
from app.videos.repository import get_studio_video, lock_owned_video
from app.videos.views_http import router as views_router


CONTRACT_PATH = BACKEND_ROOT.parent / "docs" / "openapi.yaml"
SWAGGER_ASSETS = {
    "swagger-ui-bundle.js": "text/javascript",
    "swagger-ui.css": "text/css",
    "favicon-32x32.png": "image/png",
}
PROBLEMS = {
    401: ("UNAUTHENTICATED", "Требуется действующая сессия"),
    403: ("FORBIDDEN", "Запрос отклонён"),
    404: ("NOT_FOUND", "Ресурс не найден"),
    409: ("CONFLICT", "Операция конфликтует с текущим состоянием"),
    413: ("TOO_LARGE", "Превышен допустимый размер"),
    415: ("UNSUPPORTED_MEDIA_TYPE", "Неподдерживаемый тип содержимого"),
    422: ("INVALID_INPUT", "Некорректные данные запроса"),
    429: ("RATE_LIMITED", "Слишком много запросов"),
    503: ("SERVICE_UNAVAILABLE", "Сервис временно недоступен"),
}


def problem(status: int, *, detail=None, headers=None) -> JSONResponse:
    code, default_message = PROBLEMS[status]
    message = detail.get("message") if isinstance(detail, dict) else detail
    if not isinstance(message, str) or not message or len(message) > 256:
        message = default_message
    return JSONResponse({"code": code, "message": message}, status_code=status, headers=headers)


@asynccontextmanager
async def lifespan(app: FastAPI):
    try:
        app.state.auth = AuthSettings(os.environ)
        app.state.schema_heads = expected_schema_heads()
        app.state.storage = S3Storage.from_environment(os.environ)
        engine = create_database_engine(DatabaseSettings(os.environ).url)
        app.state.engine = engine
        try:
            async with maintain_uploads(engine):
                yield
        finally:
            engine.dispose()
    except Exception:
        logger.error("APPLICATION_LIFECYCLE_FAILED")
        raise RuntimeError("Application lifecycle failed") from None


def create_app() -> FastAPI:
    with CONTRACT_PATH.open(encoding="utf-8") as source:
        contract = yaml.safe_load(source)

    app = FastAPI(
        title=contract["info"]["title"],
        version=contract["info"]["version"],
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
        redirect_slashes=False,
    )
    app.add_middleware(SafeHTTPResponses)
    app.include_router(auth_router)
    app.include_router(preferences_router)
    app.include_router(channels_router)
    app.include_router(videos_router)
    app.include_router(playback_router)
    app.include_router(views_router)
    app.include_router(reactions_router)
    app.include_router(comments_router)
    app.include_router(playlists_router)
    app.include_router(moderation_router)
    app.include_router(create_upload_router(require_mutation, lock_owned_video, get_studio_video))

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, error: StarletteHTTPException):
        if request.url.path.startswith("/api/v1/") and error.status_code in PROBLEMS:
            return problem(error.status_code, detail=error.detail, headers=error.headers)
        return JSONResponse({"detail": error.detail}, status_code=error.status_code, headers=error.headers)

    @app.exception_handler(RequestValidationError)
    async def invalid_input(_request: Request, _error: RequestValidationError):
        return problem(422)

    @app.exception_handler(SQLAlchemyError)
    async def database_unavailable(request: Request, _error: SQLAlchemyError):
        log_http_error(request.scope, 503, "DATABASE_UNAVAILABLE")
        return problem(503)

    @app.exception_handler(PasswordCapacityExceeded)
    async def password_capacity(_request: Request, _error: PasswordCapacityExceeded):
        return problem(429, headers={"Retry-After": "1"})

    @app.get("/openapi.json", include_in_schema=False)
    def openapi() -> dict:
        return contract

    @app.get("/docs", include_in_schema=False)
    def swagger():
        page = get_swagger_ui_html(
            openapi_url="/openapi.json",
            title="CloneTube — Swagger UI",
            swagger_js_url="/docs/assets/swagger-ui-bundle.js",
            swagger_css_url="/docs/assets/swagger-ui.css",
            swagger_favicon_url="/docs/assets/favicon-32x32.png",
            swagger_ui_parameters={"supportedSubmitMethods": [], "validatorUrl": None},
        )
        return page

    @app.get("/docs/assets/{filename}", include_in_schema=False)
    def swagger_asset(filename: str):
        if filename not in SWAGGER_ASSETS:
            raise HTTPException(status_code=404)
        path = BACKEND_ROOT / "swagger" / filename
        if not path.is_file():
            raise HTTPException(status_code=404)
        return FileResponse(path, media_type=SWAGGER_ASSETS[filename])

    @app.get("/internal/live", include_in_schema=False)
    def live():
        return {"status": "ok"}

    @app.get("/internal/ready", include_in_schema=False)
    def ready(request: Request):
        state = request.app.state
        try:
            if not is_database_ready(state.engine, state.schema_heads):
                return JSONResponse({"status": "schema_not_current"}, status_code=503)
        except SQLAlchemyError:
            return JSONResponse({"status": "database_unavailable"}, status_code=503)

        try:
            state.storage.check_ready()
        except (BotoCoreError, ClientError):
            return JSONResponse({"status": "storage_unavailable"}, status_code=503)
        return {"status": "ok"}

    return app


app = create_app()
