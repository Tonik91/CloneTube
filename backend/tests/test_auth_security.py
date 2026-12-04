from datetime import datetime, timezone
from uuid import uuid4

import pytest

from app.auth import security
from app.settings import AuthSettings
from app.videos import cursor


@pytest.mark.parametrize(
    ("email", "expected"),
    [(" Alice+tag@EXAMPLE.Test  ", "alice+tag@example.test"), ("A.B@local", "a.b@local")],
)
def test_email_normalization(email, expected):
    assert security.normalize_email(email) == expected


@pytest.mark.parametrize("email", ["a..b@test", "person@a-.test", "x@y@z", "a@tést", "a@"])
def test_invalid_email_syntax(email):
    with pytest.raises(ValueError):
        security.normalize_email(email)


def test_username_stays_ascii_after_normalization():
    assert security.normalize_username(" some_123 \t") == "some_123"
    with pytest.raises(ValueError):
        security.normalize_username("Kate")


def test_password_hash_uses_argon2id_and_preserves_password():
    password = " А password with spaces "
    first = security.hash_password(password)
    assert first.startswith("$argon2id$v=19$m=65536,t=3,p=4$")
    assert first != security.hash_password(password)
    assert security.verify_password(first, password)
    assert not security.verify_password(first, password.strip())
    assert not security.verify_password(None, password)


def test_csrf_expiry_mode_binding_and_signature():
    key, binding, other_binding = b"a" * 32, b"b" * 32, b"c" * 32
    now = 5_000
    csrf = security.issue_csrf(key, binding, True, now, now + 2)
    assert len(csrf) == security.CSRF_TOKEN_LENGTH
    assert security.check_csrf(key, csrf, binding, True, now + 1)
    assert not security.check_csrf(key, csrf, binding, True, now + 2)
    assert not security.check_csrf(key, csrf, binding, False, now)
    assert not security.check_csrf(key, csrf, other_binding, True, now)
    assert not security.check_csrf(key, csrf, binding, True, now - 1800)
    altered_prefix = "A" if csrf[0] != "A" else "B"
    assert not security.check_csrf(key, altered_prefix + csrf[1:], binding, True, now)
    assert not security.check_csrf(key, csrf + "=", binding, True, now)


def test_studio_cursor_is_signed_for_the_owner():
    key = b"a" * 32
    owner, later_user, video = uuid4(), uuid4(), uuid4()
    created = datetime.now(timezone.utc)
    scope = cursor.studio_scope(owner)
    token = cursor.encode_cursor(key, scope, created, video)
    assert cursor.decode_cursor(key, scope, token) == (created, video)
    with pytest.raises(ValueError):
        cursor.decode_cursor(key, cursor.studio_scope(later_user), token)
    with pytest.raises(ValueError):
        cursor.decode_cursor(key, scope, token[:-1])


def test_public_cursor_is_signed_for_the_operation_viewer_and_filters():
    key = b"a" * 32
    owner, channel, video = uuid4(), uuid4(), uuid4()
    created = datetime.now(timezone.utc)
    scope = cursor.public_scope(owner, "test", channel)
    token = cursor.encode_cursor(key, scope, created, video)
    assert cursor.decode_cursor(key, scope, token) == (created, video)

    for changed_scope in (
        cursor.studio_scope(owner),
        cursor.public_scope(None, "test", channel),
        cursor.public_scope(owner, "other", channel),
        cursor.public_scope(owner, "test", None),
    ):
        with pytest.raises(ValueError):
            cursor.decode_cursor(key, changed_scope, token)


@pytest.mark.parametrize(
    ("origin", "secure"),
    [("http://localhost:8080", False), ("http://[::1]:8080", False), ("https://app.test", True)],
)
def test_auth_settings_only_enable_insecure_cookies_on_loopback(tmp_path, origin, secure):
    secret = tmp_path / "key"
    secret.write_text("ab" * 32, encoding="utf-8")
    settings = AuthSettings({"CSRF_SECRET_FILE": str(secret), "CLONETUBE_ORIGIN": origin})
    assert settings.origin == origin
    assert settings.secure == secure
    assert len(settings.csrf_key) == 32


@pytest.mark.parametrize("origin", ["http://app.test", "https://app.test/path", "http://localhost:80"])
def test_auth_settings_reject_invalid_public_origins(tmp_path, origin):
    secret = tmp_path / "key"
    secret.write_text("ab" * 32, encoding="utf-8")
    with pytest.raises(ValueError):
        AuthSettings({"CSRF_SECRET_FILE": str(secret), "CLONETUBE_ORIGIN": origin})


@pytest.mark.parametrize(
    ("profile", "host", "lan_ip", "allowed"),
    [
        ("demo", "192.168.10.137", "192.168.10.137", True),
        ("demo", "192.168.10.137", "", False),
        ("demo", "192.168.10.138", "192.168.10.137", False),
        ("demo", "8.8.8.8", "8.8.8.8", False),
        ("demo", "169.254.1.1", "169.254.1.1", False),
        ("production", "192.168.10.137", "192.168.10.137", False),
        ("production", "localhost", "", False),
    ],
)
def test_demo_lan_http_requires_explicit_private_origin(tmp_path, profile, host, lan_ip, allowed):
    secret = tmp_path / "key"
    secret.write_text("ab" * 32, encoding="utf-8")
    origin = f"http://{host}:8080"
    environment = {
        "CSRF_SECRET_FILE": str(secret),
        "CLONETUBE_ORIGIN": origin,
        "CLONETUBE_PROFILE": profile,
        "CLONETUBE_DEMO_LAN_IP": lan_ip,
    }
    if allowed:
        settings = AuthSettings(environment)
        assert settings.origin == origin
        assert settings.secure is False
    else:
        with pytest.raises(ValueError):
            AuthSettings(environment)
