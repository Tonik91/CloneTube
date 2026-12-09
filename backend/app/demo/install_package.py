"""Install a verified content pack with the existing demo locks and lifecycle."""

from dataclasses import replace
from functools import partial
from io import BytesIO
from pathlib import Path
from time import monotonic, sleep
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

from app.auth.repository import lock_account_roles
from app.channels.repository import change_subscription
from app.comments.repository import add_comment
from app.commands.bootstrap import Account
from app.demo.channel_art import publish_channel_art
from app.demo.comment_threads import seed_demo_threads
from app.demo.install import (
    CODEC_BATCH_SIZE, CODEC_COOLDOWN_SECONDS, WAIT_SECONDS,
    _validate_accounts, installation_lock, prepare_clip,
)
from app.demo.manifest import DemoError, DemoManifest, VideoSlot, lock_state, read_manifest, write_manifest
from app.demo.package import Catalogue, Package, open_asset
from app.demo.social import _mark_stage, _seed_reactions, _seed_report, check_viewer
from app.demo.view_history import seed_view_history
from app.demo.videos import DemoStorage, find_video, submit_source, verify_publication, wait_ready
from app.media.upload_repository import reserve_upload_slot
from app.moderation.repository import review_report
from app.playlists.repository import add_item, create_playlist
from app.videos.management import set_grant
from app.videos.repository import lock_owned_video


def open_package_installation(
    connection: Connection, accounts: list[Account], package: Package, directory: Path, descriptor: int,
) -> tuple[DemoManifest, int]:
    _validate_accounts(connection, accounts)
    marker = connection.execute(text("""
        SELECT manifest_id, completed_version FROM clonetube_demo.installation WHERE singleton
    """)).mappings().one_or_none()
    manifest = read_manifest(descriptor)
    identities = {account.key: account.id for account in accounts}
    videos = {video.key for video in package.catalogue.videos}
    social = package.catalogue.social_keys()
    if identities.keys() != {channel.slot for channel in package.catalogue.channels}:
        raise DemoError("Медиапакет требует 12 штатных демонстрационных аккаунтов.")
    if manifest is None:
        if marker is not None:
            raise DemoError("Восстановите закрытый манифест демонстрационной установки.")
        manifest = DemoManifest(
            version=2, id=uuid4(), accounts=identities, catalogue_sha256=package.digest,
            videos={key: VideoSlot(id=uuid4()) for key in sorted(videos)},
            social={key: uuid4() for key in sorted(social)},
        )
        write_manifest(directory, descriptor, manifest)
    if (
        manifest.catalogue_sha256 != package.digest or manifest.accounts != identities
        or manifest.videos.keys() != videos or manifest.social.keys() != social
        or (marker is not None and marker["manifest_id"] != manifest.id)
    ):
        raise DemoError("Медиапакет или его редакция не соответствует установке. Для нового каталога нужен чистый стенд.")
    if marker is None:
        connection.execute(text("""
            INSERT INTO clonetube_demo.installation (manifest_id) VALUES (:id)
        """), {"id": manifest.id})
        return manifest, 0
    return manifest, marker["completed_version"]


def _install_art(
    engine: Engine, storage: DemoStorage, package: Package, manifest: DemoManifest, usernames: dict[str, str],
) -> None:
    channels = {channel.slot: channel for channel in package.catalogue.channels}
    with engine.begin() as connection:
        for slot, channel in channels.items():
            connection.execute(text("""
                UPDATE public.channels SET display_name = :name, description = :description
                WHERE user_id = :owner AND display_name = :username AND description = ''
                  AND avatar_token IS NULL AND banner_token IS NULL
            """), dict(name=channel.name, description=channel.description,
                       owner=manifest.accounts[slot], username=usernames[slot]))

    def artwork(slot, kind):
        channel = channels[slot]
        return BytesIO(package.images[channel.avatar if kind == "avatar" else channel.banner])

    publish_channel_art(engine, storage, manifest, usernames, channels, artwork, expected="JPEG")
    with engine.begin() as connection:
        _mark_stage(connection, manifest, 1)


def _finish_social(
    connection: Connection, catalogue: Catalogue, manifest: DemoManifest, accounts: list[Account],
) -> None:
    lock_account_roles(connection, shared=True)
    videos = {key: slot.id for key, slot in manifest.videos.items()}
    locked = dict(connection.execute(text("""
        SELECT id, status FROM public.videos
        WHERE id = ANY(CAST(:ids AS uuid[])) ORDER BY id FOR UPDATE
    """), {"ids": list(videos.values())}).all())
    if len(locked) != len(videos) or any(status != "READY" for status in locked.values()):
        raise DemoError("Ролики изменились во время наполнения. Повторите развёртывание.")

    for report in catalogue.reports:
        if report.resolve:
            # Until this transaction commits the future moderation example stays private.
            changed = connection.execute(text("""
                UPDATE public.videos SET visibility = 'PUBLIC'
                WHERE id = :id AND visibility = 'PRIVATE' AND moderation = 'VISIBLE'
                RETURNING id
            """), {"id": videos[report.video]}).scalar_one_or_none()
            if changed is None:
                raise DemoError(f"Модерационный демослот {report.video} изменён. Видимость сохранена.")

    account_map = {account.key: account for account in accounts}
    actors = {channel.key: account_map[channel.slot] for channel in catalogue.channels}
    identities = {key: actor.id for key, actor in actors.items()}
    for grant in catalogue.grants:
        video_id = videos[grant.video]
        owner = next(video.channel for video in catalogue.videos if video.key == grant.video)
        set_grant(connection, video_id, actors[owner].id, actors[grant.viewer].username, grant=True)

    for playlist in catalogue.playlists:
        owner = actors[playlist.owner].id
        playlist_id = manifest.social[f"playlist:{playlist.key}"]
        create_playlist(connection, owner, playlist.title, playlist.description, playlist.visibility, entity_id=playlist_id)
        for key in playlist.items:
            add_item(connection, playlist_id, owner, videos[key])

    for comment in catalogue.comments:
        video_id, author = videos[comment.video], actors[comment.author].id
        check_viewer(connection, video_id, author)
        root = manifest.social[f"comment:{comment.root}"] if comment.root else None
        target = manifest.social[f"comment:{comment.target}"] if comment.target else None
        add_comment(connection, video_id, author, comment.text, root, target,
                    entity_id=manifest.social[f"comment:{comment.key}"])

    _seed_reactions(connection, videos, identities, [(r.video, r.author, r.kind) for r in catalogue.reactions])
    for sub in catalogue.subscriptions:
        change_subscription(connection, actors[sub.target].username, actors[sub.author].id, subscribe=True)

    for report in catalogue.reports:
        author = actors[report.author]
        # The existing helper preserves a complaint already submitted by the operator.
        record = _seed_report(connection, manifest, videos, report.video, author.key, "OTHER", report.text)
        if report.resolve:
            if record is None:
                raise DemoError(f"Модерационный демослот {report.video} имеет открытую жалобу. Видимость сохранена.")
            staff = connection.execute(text("""
                SELECT id FROM public.users WHERE id = ANY(CAST(:ids AS uuid[])) AND role IN ('MODERATOR', 'ADMIN')
                ORDER BY CASE WHEN role = 'MODERATOR' THEN 0 ELSE 1 END, id
            """), {"ids": list(identities.values())}).scalars().first()
            if staff is None:
                raise DemoError("Для обработки демонстрационной жалобы нужен демонстрационный сотрудник.")
            review_report(connection, record["id"], staff, "HIDE")
    _mark_stage(connection, manifest, 2)


def _bind_thumbnail(connection: Connection, video_id: UUID, *, source_sha: str, jpeg: bytes) -> None:
    inserted = connection.execute(text("""
        INSERT INTO clonetube_demo.thumbnails (video_id, source_sha, jpeg)
        VALUES (:id, :source_sha, :jpeg)
        ON CONFLICT (video_id) DO NOTHING
        RETURNING video_id
    """), {"id": video_id, "source_sha": source_sha, "jpeg": jpeg}).scalar_one_or_none()
    if inserted is None:
        row = connection.execute(text("""
            SELECT source_sha, jpeg FROM clonetube_demo.thumbnails WHERE video_id = :id
        """), {"id": video_id}).one()
        if (row.source_sha, bytes(row.jpeg)) != (source_sha, jpeg):
            raise DemoError(f"Изменилась привязка индивидуального превью {video_id}.")


def _has_binding(connection: Connection, video_id: UUID) -> bool:
    return connection.execute(text("""
        SELECT 1 FROM clonetube_demo.thumbnails WHERE video_id = :id
    """), {"id": video_id}).scalar_one_or_none() is not None


def install_package(
    engine: Engine, storage: DemoStorage, accounts: list[Account], directory: Path, package: Package,
) -> None:
    catalogue = package.catalogue
    channels = {channel.key: channel for channel in catalogue.channels}
    with lock_state(directory) as descriptor, installation_lock(engine):
        with engine.begin() as connection:
            manifest, completed = open_package_installation(connection, accounts, package, directory, descriptor)
        if completed == 0:
            _install_art(engine, storage, package, manifest, {a.key: a.username for a in accounts})
        if completed < 2:
            processed = 0
            awaiting_moderation = {report.video for report in catalogue.reports if report.resolve}
            for video in catalogue.videos:
                clip = video.clip(channels[video.channel])
                if video.key in awaiting_moderation:
                    clip = replace(clip, visibility="PRIVATE")
                if processed == CODEC_BATCH_SIZE:
                    sleep(CODEC_COOLDOWN_SECONDS)
                    processed = 0

                owner = manifest.accounts[clip.owner]
                source_sha = catalogue.files[video.original].sha256
                source_file = partial(open_asset, package.root, video.original)
                bind_source = partial(_bind_thumbnail, source_sha=source_sha, jpeg=package.images[video.thumbnail])
                reservation = None

                def reserve_new_card(connection: Connection, new_video_id: UUID) -> None:
                    nonlocal reservation
                    token = uuid4()
                    started = monotonic()
                    remaining = reserve_upload_slot(
                        connection, lock_owned_video, new_video_id, owner, token, on_reserved=bind_source,
                    )
                    if remaining is None:
                        raise DemoError(f"Не удалось зарезервировать новый демослот {clip.key}.")
                    reservation = token, started + remaining

                video_id, needs_processing = prepare_clip(
                    engine, manifest, directory, descriptor, clip,
                    can_replace=_has_binding, on_created=reserve_new_card,
                )
                print(f"Демо {video.key}: проверка загрузки и обработки.", flush=True)
                if reservation is not None:
                    submit_source(
                        engine, storage, clip, owner, video_id, source_file=source_file,
                        source_sha=source_sha, reservation=reservation,
                    )
                wait_ready(
                    engine, storage, clip, owner, video_id, monotonic() + WAIT_SECONDS,
                    source_file=source_file, source_sha=source_sha, bind_source=bind_source,
                    thumbnail_sha=catalogue.files[video.thumbnail].sha256,
                )
                processed += needs_processing
            with engine.begin() as connection:
                _finish_social(connection, catalogue, manifest, accounts)

        verified = []
        with engine.connect() as connection:
            for video in catalogue.videos:
                slot = manifest.videos[video.key]
                row = find_video(connection, slot.id)
                owner = manifest.accounts[channels[video.channel].slot]
                if row is None or row["user_id"] != owner or row["status"] not in ("READY", "DELETED") or slot.replacement:
                    raise DemoError(f"Состояние деморолика {video.key} требует диагностики.")
                if row["status"] == "READY":
                    verify_publication(connection, storage, row, thumbnail_sha=catalogue.files[video.thumbnail].sha256)
                    verified.append((video.key, slot.id, owner))
        with engine.begin() as connection:
            seed_demo_threads(connection, manifest)
        with engine.begin() as connection:
            for key, video_id, owner in sorted(verified, key=lambda clip: clip[1]):
                seed_view_history(connection, key, video_id, owner)
        print(f"Проверено READY с индивидуальными превью: {len(verified)}/{len(catalogue.videos)}. Пользовательские изменения сохранены.", flush=True)
