import pytest

from app.settings import DatabaseSettings


def test_database_settings_preserve_password_and_redact_url(tmp_path):
    secret_file = tmp_path / "password"
    password = "synthetic /@:%# password"
    secret_file.write_text(password + "\n", encoding="utf-8")
    settings = DatabaseSettings(
        {
            "DB_USER": "clonetube_app",
            "DB_HOST": "postgres",
            "DB_PORT": "5433",
            "DB_NAME": "clonetube",
            "DB_PASSWORD_FILE": str(secret_file),
        }
    )
    assert settings.url.drivername == "postgresql+psycopg"
    assert settings.url.host == "postgres"
    assert settings.url.port == 5433
    assert settings.url.database == "clonetube"
    assert settings.url.password == password
    assert password not in str(settings.url)


def test_database_settings_reject_empty_password(tmp_path):
    secret_file = tmp_path / "empty"
    secret_file.write_text("\n", encoding="utf-8")
    with pytest.raises(ValueError, match="secret file is empty"):
        DatabaseSettings({"DB_USER": "clonetube_app", "DB_PASSWORD_FILE": str(secret_file)})
