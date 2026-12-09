"""Orchestrate restart-safe installation of the demonstration dataset."""

from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path
from time import monotonic, sleep
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

from app.commands.bootstrap import AUTHOR_SLOTS, Account
from app.demo.catalog import CLIPS, LEGACY_CLIPS, NEW_CLIPS, Clip
from app.demo.channel_art import seed_channel_art
from app.demo.comment_threads import seed_demo_threads
from app.demo.manifest import (
    EXPANDED_ACCOUNTS,
    DemoError,
    DemoManifest,
    expand_manifest,
    lock_state,
    new_manifest,
    read_manifest,
    write_manifest,
)
from app.demo.social import EXPANSION_SOCIAL_KEYS, SOCIAL_KEYS, finish_expansion, finish_social
from app.demo.videos import DemoStorage, create_card, find_video, replace_failed, verify_publication, wait_ready


LOCK_NAME = "clonetube-demo-installation"
WAIT_SECONDS = 20 * 60
CODEC_BATCH_SIZE = 4
CODEC_COOLDOWN_SECONDS = 12


@contextmanager
def installation_lock(engine: Engine):
    # The host also serializes deploy. This lock guards direct CLI invocations
    # and different directories that accidentally target the same database.
    with engine.connect() as connection:
        got_lock = connection.execute(text("""
            SELECT pg_try_advisory_lock(hashtextextended(:name, 0))
        """), {"name": LOCK_NAME}).scalar_one()
        if not got_lock:
            raise DemoError("Подготовка демо уже запущена для этой базы данных.")
        try:
            connection.commit()
            yield
        finally:
            if not connection.invalidated:
                try:
                    connection.execute(text("""
                        SELECT pg_advisory_unlock(hashtextextended(:name, 0))
                    """), {"name": LOCK_NAME})
                    connection.commit()
                except Exception:
                    connection.invalidate()


def _validate_accounts(connection: Connection, accounts: list[Account]) -> None:
    expected_authors = {account.slot: account.id for account in accounts if account.slot in AUTHOR_SLOTS}
    actual_authors = dict(connection.execute(text("""
        SELECT slot, user_id FROM clonetube_demo.bootstrap_authors
    """)).all())
    if expected_authors != actual_authors:
        raise DemoError("Сначала выполните штатный bootstrap авторов демонстрационного каталога.")
    for account in accounts:
        if connection.execute(text("""
            SELECT 1 FROM public.users AS u
            JOIN public.channels AS c ON c.user_id = u.id
            WHERE u.id = :id AND u.username = :username AND u.email = :email
        """), dict(id=account.id, username=account.username, email=account.email)).scalar_one_or_none() is None:
            raise DemoError("Сначала выполните штатный bootstrap демонстрационных аккаунтов.")


def open_installation(
    connection: Connection, accounts: list[Account], directory: Path, descriptor: int,
) -> tuple[DemoManifest, int]:
    marker = connection.execute(text("""
        SELECT manifest_id, completed_version FROM clonetube_demo.installation WHERE singleton
    """)).mappings().one_or_none()
    manifest = read_manifest(descriptor)
    if manifest is not None and manifest.catalogue_sha256 is not None:
        raise DemoError("Укажите тот же медиапакет, который использован для этой установки.")
    identities = {account.key: account.id for account in accounts}
    wants_expansion = identities.keys() == EXPANDED_ACCOUNTS
    wanted_social = SOCIAL_KEYS | EXPANSION_SOCIAL_KEYS if wants_expansion else SOCIAL_KEYS
    _validate_accounts(connection, accounts)
    if manifest is None:
        if marker is not None:
            raise DemoError("Восстановите утраченный манифест демонстрационного наполнения этой установки.")
        manifest = new_manifest(identities, wanted_social)
        write_manifest(directory, descriptor, manifest)

    completed_version = 0
    if marker is not None:
        if marker["manifest_id"] != manifest.id:
            raise DemoError("Манифест демонстрационного наполнения не соответствует базе данных.")
        completed_version = marker["completed_version"]
        if completed_version > manifest.version:
            raise DemoError("Восстановите актуальную версию манифеста демонстрационного наполнения.")
    if manifest.version == 1 and wants_expansion:
        if manifest.social.keys() != SOCIAL_KEYS:
            raise DemoError("Исходный манифест демонстрационного наполнения повреждён.")
        manifest = expand_manifest(manifest, identities, EXPANSION_SOCIAL_KEYS)
        write_manifest(directory, descriptor, manifest)
    if manifest.accounts != identities or manifest.social.keys() != wanted_social:
        raise DemoError("Манифест демонстрационного наполнения не соответствует этой установке.")
    if marker is None:
        connection.execute(text("""
            INSERT INTO clonetube_demo.installation (manifest_id) VALUES (:id)
        """), {"id": manifest.id})

    return manifest, completed_version


def prepare_clip(
    engine: Engine, manifest: DemoManifest, directory: Path, descriptor: int, clip: Clip,
    *, can_replace: Callable[[Connection, UUID], bool] | None = None,
    on_created: Callable[[Connection, UUID], None] | None = None,
) -> tuple[UUID, bool]:
    owner = manifest.accounts[clip.owner]
    slot = manifest.videos[clip.key]
    if slot.replacement is None:
        with engine.begin() as connection:
            video = find_video(connection, slot.id)
            if video is None:
                create_card(connection, clip, owner, slot.id)
                if on_created is not None:
                    on_created(connection, slot.id)
                return slot.id, True
            if video["user_id"] != owner:
                raise DemoError(f"Демослот {clip.key} принадлежит другому владельцу.")
            if video["status"] != "FAILED":
                return slot.id, video["status"] in ("UPLOADING", "QUEUED", "PROCESSING")
            if can_replace is not None and not can_replace(connection, slot.id):
                raise DemoError(f"Происхождение загрузки демослота {clip.key} не подтверждено. Карточка сохранена.")

        # The old and replacement UUIDs survive process death on either side of COMMIT.
        slot.replacement = uuid4()
        write_manifest(directory, descriptor, manifest)
    with engine.begin() as connection:
        replace_failed(connection, clip, owner, slot.id, slot.replacement, on_created=on_created)
        replacement = find_video(connection, slot.replacement)
    slot.id, slot.replacement = slot.replacement, None
    write_manifest(directory, descriptor, manifest)
    return slot.id, replacement["status"] in ("UPLOADING", "QUEUED", "PROCESSING")


def _check_completed(engine: Engine, storage: DemoStorage, manifest: DemoManifest, *, finished_now: bool = False) -> None:
    ready_count = 0
    clips = CLIPS if manifest.version == 2 else LEGACY_CLIPS
    with engine.connect() as connection:
        for clip in clips:
            slot = manifest.videos[clip.key]
            video = find_video(connection, slot.id)
            if (
                slot.replacement is not None or video is None or video["user_id"] != manifest.accounts[clip.owner]
                or video["status"] not in ("READY", "DELETED")
            ):
                raise DemoError(f"Состояние ранее подготовленного демослота {clip.key} требует диагностики.")
            if video["status"] == "READY":
                verify_publication(connection, storage, video)
                ready_count += 1
    status = "Подготовка демо завершена." if finished_now else "Демо ранее установлено."
    print(f"{status} Проверено READY: {ready_count}/{len(clips)}. Пользовательские изменения сохранены.", flush=True)


def install(engine: Engine, storage: DemoStorage, accounts: list[Account], directory: Path) -> None:
    with lock_state(directory) as descriptor, installation_lock(engine):
        with engine.begin() as connection:
            manifest, completed_version = open_installation(connection, accounts, directory, descriptor)
        if completed_version == manifest.version:
            _check_completed(engine, storage, manifest)
            with engine.begin() as connection:
                seed_demo_threads(connection, manifest)
            return

        usernames = {account.key: account.username for account in accounts}
        processed_in_batch = 0
        for version in range(completed_version + 1, manifest.version + 1):
            clips = LEGACY_CLIPS if version == 1 else NEW_CLIPS
            print(f"Подготовка демонстрационных роликов, этап {version}/{manifest.version}: {len(clips)}.", flush=True)
            for clip in clips:
                video_id, needs_processing = prepare_clip(engine, manifest, directory, descriptor, clip)
                if needs_processing and processed_in_batch == CODEC_BATCH_SIZE:
                    # A longer-lived supervisor resets Docker's restart backoff before the next job.
                    print(f"Пауза {CODEC_COOLDOWN_SECONDS} с перед следующим демороликом.", flush=True)
                    sleep(CODEC_COOLDOWN_SECONDS)
                    processed_in_batch = 0
                print(f"Демо {clip.key}: проверка загрузки и обработки.", flush=True)
                wait_ready(engine, storage, clip, manifest.accounts[clip.owner], video_id, monotonic() + WAIT_SECONDS)
                processed_in_batch += needs_processing

            if version == 2:
                print("Подготовка аватаров и баннеров демонстрационных каналов.", flush=True)
                seed_channel_art(engine, storage, manifest, usernames)
            with engine.begin() as connection:
                finalize = finish_social if version == 1 else finish_expansion
                finalize(connection, manifest, usernames)
        _check_completed(engine, storage, manifest, finished_now=True)
        with engine.begin() as connection:
            seed_demo_threads(connection, manifest)
