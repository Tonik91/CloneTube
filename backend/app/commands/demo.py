"""Install demonstration media and relationships after account bootstrap."""

import argparse
import os
from pathlib import Path

from app.commands.bootstrap import BootstrapError, load_manifest, prepare_accounts
from app.db import create_database_engine
from app.demo.install import install
from app.demo.install_package import install_package
from app.demo.manifest import DemoError
from app.demo.package import Package
from app.media.storage import S3Storage
from app.settings import DatabaseSettings
from app.videos.repository import CardRateLimited


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", required=True, choices=["demo", "production"])
    parser.add_argument("--state-dir", required=True, type=Path)
    parser.add_argument("--content-dir", type=Path, help="Local verified demo content package")
    parser.add_argument("manifest", help="Private bootstrap manifest path or - for standard input")
    args = parser.parse_args()
    if args.profile != "demo" or os.environ.get("CLONETUBE_PROFILE") != "demo":
        raise SystemExit("Демонстрационное наполнение доступно только в профиле demo.")

    try:
        accounts = prepare_accounts(load_manifest(args.manifest), args.profile)
        engine = create_database_engine(DatabaseSettings(os.environ).url)
        try:
            storage = S3Storage.from_environment(os.environ)
            if args.content_dir is None:
                install(engine, storage, accounts, args.state_dir)
            else:
                install_package(engine, storage, accounts, args.state_dir, Package(args.content_dir))
        finally:
            engine.dispose()
    except DemoError as error:
        raise SystemExit(str(error)) from None
    except CardRateLimited:
        raise SystemExit("Достигнут лимит карточек демоканала. Позже повторите развёртывание.") from None
    except BootstrapError:
        raise SystemExit("Восстановите корректный закрытый манифест демонстрационных аккаунтов.") from None
    except KeyboardInterrupt:
        raise SystemExit("Подготовка демо прервана. Повторите развёртывание для продолжения.") from None
    except Exception:
        # The exception can contain bootstrap input or service configuration.
        raise SystemExit("Не удалось подготовить демо. Проверьте состояние БД, MinIO, worker и каталог демо.") from None


if __name__ == "__main__":
    main()
