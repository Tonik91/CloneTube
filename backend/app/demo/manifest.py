"""Private, durable identity map for the demonstration installation."""

from contextlib import contextmanager, suppress
from fcntl import LOCK_EX, LOCK_NB, flock
import os
from pathlib import Path
import stat
from tempfile import NamedTemporaryFile
from typing import Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.commands.bootstrap import AUTHOR_SLOTS, DEMO_ROLES
from app.demo.catalog import CLIPS, LEGACY_CLIPS, NEW_CLIPS


MANIFEST_NAME = "manifest.json"
DIRECTORY_MODE = 0o700
FILE_MODE = 0o600
MAX_MANIFEST_BYTES = 32_768
LEGACY_ACCOUNTS = frozenset(DEMO_ROLES)
EXPANDED_ACCOUNTS = LEGACY_ACCOUNTS.union(AUTHOR_SLOTS)


class DemoError(RuntimeError):
    """A safe, operator-facing demo bootstrap failure."""


class VideoSlot(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    id: UUID
    replacement: UUID | None = None


class DemoManifest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    version: Literal[1, 2] = 1
    id: UUID
    accounts: dict[str, UUID]
    videos: dict[str, VideoSlot]
    social: dict[str, UUID]
    catalogue_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def check_slots(self):
        clips = CLIPS if self.version == 2 else LEGACY_CLIPS
        account_keys = EXPANDED_ACCOUNTS if self.version == 2 else LEGACY_ACCOUNTS
        if self.accounts.keys() != account_keys:
            raise ValueError("Invalid demo account slots")
        if self.catalogue_sha256 is None:
            if self.videos.keys() != {clip.key for clip in clips}:
                raise ValueError("Invalid demo video slots")
        elif self.version != 2 or len(self.videos) != 36:
            raise ValueError("Invalid packaged demo video slots")
        all_ids = [self.id, *self.accounts.values(), *self.social.values()]
        for slot in self.videos.values():
            all_ids.append(slot.id)
            if slot.replacement is not None:
                all_ids.append(slot.replacement)
        if len(set(all_ids)) != len(all_ids) or any(value.version != 4 for value in all_ids):
            raise ValueError("Invalid demo UUID map")
        return self


@contextmanager
def lock_state(directory: Path):
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    descriptor = os.open(directory, flags)
    try:
        info = os.fstat(descriptor)
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != DIRECTORY_MODE:
            raise DemoError("Каталог состояния демо должен принадлежать оператору и иметь права 0700.")
        try:
            flock(descriptor, LOCK_EX | LOCK_NB)
        except BlockingIOError:
            raise DemoError("Подготовка демо уже запущена для этого каталога.") from None
        yield descriptor
    finally:
        os.close(descriptor)


def read_manifest(descriptor: int) -> DemoManifest | None:
    try:
        file = os.open(MANIFEST_NAME, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=descriptor)
    except FileNotFoundError:
        return None
    with os.fdopen(file, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != FILE_MODE or info.st_nlink != 1
            or info.st_size > MAX_MANIFEST_BYTES
        ):
            raise DemoError("Восстановите закрытый манифест демонстрационного наполнения.")
        return DemoManifest.model_validate_json(stream.read(MAX_MANIFEST_BYTES + 1))


def new_manifest(accounts: dict[str, UUID], social_keys: set[str]) -> DemoManifest:
    expanded = accounts.keys() == EXPANDED_ACCOUNTS
    return DemoManifest(
        version=2 if expanded else 1, id=uuid4(), accounts=accounts,
        videos={clip.key: VideoSlot(id=uuid4()) for clip in (CLIPS if expanded else LEGACY_CLIPS)},
        social={key: uuid4() for key in sorted(social_keys)},
    )


def expand_manifest(manifest: DemoManifest, accounts: dict[str, UUID], new_social_keys: set[str]) -> DemoManifest:
    if any(accounts.get(key) != value for key, value in manifest.accounts.items()):
        raise DemoError("Исходные демонстрационные аккаунты отличаются от сохранённой установки.")
    return DemoManifest(
        version=2, id=manifest.id, accounts=accounts,
        videos=manifest.videos | {clip.key: VideoSlot(id=uuid4()) for clip in NEW_CLIPS},
        social=manifest.social | {key: uuid4() for key in sorted(new_social_keys)},
    )


def write_manifest(directory: Path, descriptor: int, manifest: DemoManifest) -> None:
    temporary: str | None = None
    try:
        with NamedTemporaryFile(dir=directory, prefix=".new.", delete=False) as stream:
            temporary = Path(stream.name).name
            stream.write((manifest.model_dump_json(exclude_defaults=False, exclude={"catalogue_sha256"} if manifest.catalogue_sha256 is None else None) + "\n").encode())
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, MANIFEST_NAME, src_dir_fd=descriptor, dst_dir_fd=descriptor)
        temporary = None
        os.fsync(descriptor)
    finally:
        if temporary is not None:
            with suppress(FileNotFoundError):
                os.unlink(temporary, dir_fd=descriptor)
