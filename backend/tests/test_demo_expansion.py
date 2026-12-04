"""Private state and synthetic artwork for the expanded demonstration."""

from hashlib import sha256
from secrets import token_urlsafe
from uuid import uuid4

import pytest
from PIL import Image

from app.channels.images import normalized_jpeg
from app.commands.bootstrap import AUTHOR_SLOTS, Account, BootstrapError, Manifest, extend_demo_manifest, load_manifest
from app.demo.catalog import CHANNELS, LEGACY_CLIPS
from app.demo.channel_art import channel_art
from app.demo.manifest import expand_manifest, new_manifest
from app.demo.social import EXPANSION_SOCIAL_KEYS, SOCIAL_KEYS


def account(key, role, *, slot=None):
    username = f"synthetic_{key.lower()}"
    return Account(id=uuid4(), username=username, email=f"{username}@example.test",
                   password=token_urlsafe(32), role=role, slot=slot)


def test_expand_seed_file_keeps_three_existing_passwords_and_no_stdout(tmp_path, capsys):
    tmp_path.chmod(0o700)
    path = tmp_path / "seed.json"
    original = [account(role, role) for role in ("USER", "MODERATOR", "ADMIN")]
    path.write_text(Manifest(profile="demo", accounts=original).model_dump_json(exclude_none=True))
    path.chmod(0o600)

    extend_demo_manifest(path)

    expanded = load_manifest(str(path)).accounts
    assert {record.slot for record in expanded if record.slot is not None} == set(AUTHOR_SLOTS)
    assert len({record.id for record in expanded}) == 12
    assert len({record.username for record in expanded}) == 12
    assert len({sha256(record.password.encode()).digest() for record in expanded}) == 12
    for earlier, current in zip(original, expanded[:3], strict=True):
        assert (current.id, current.username, current.email, current.role, current.slot) == (
            earlier.id, earlier.username, earlier.email, earlier.role, None,
        )
        assert sha256(current.password.encode()).digest() == sha256(earlier.password.encode()).digest()
    assert all(record.role == "USER" for record in expanded[3:])
    assert path.stat().st_mode & 0o777 == 0o600
    first = sha256(path.read_bytes()).digest(), path.stat().st_ino
    extend_demo_manifest(path)
    assert (sha256(path.read_bytes()).digest(), path.stat().st_ino) == first
    assert capsys.readouterr() == ("", "")


def test_expand_seed_file_refuses_production(tmp_path, capsys):
    tmp_path.chmod(0o700)
    path = tmp_path / "seed.json"
    path.write_text(Manifest(profile="production", accounts=[account("ADMIN", "ADMIN")]).model_dump_json())
    path.chmod(0o600)
    original = sha256(path.read_bytes()).digest()
    with pytest.raises(BootstrapError, match="deployment profile"):
        extend_demo_manifest(path)
    assert sha256(path.read_bytes()).digest() == original
    assert capsys.readouterr() == ("", "")


def test_expand_demo_catalogue_keeps_seeded_identities_and_incomplete_replacement():
    base = {role: uuid4() for role in ("USER", "MODERATOR", "ADMIN")}
    original = new_manifest(base, SOCIAL_KEYS)
    original.videos[LEGACY_CLIPS[0].key].replacement = uuid4()
    authors = {author: uuid4() for author in AUTHOR_SLOTS}
    expanded = expand_manifest(original, base | authors, EXPANSION_SOCIAL_KEYS)

    assert original.version == 1 and expanded.version == 2 and expanded.id == original.id
    assert expanded.accounts == base | authors
    assert all(expanded.videos[key] == slot for key, slot in original.videos.items())
    assert all(expanded.social[key] == value for key, value in original.social.items())
    assert len(expanded.videos) == 35 and len(original.videos) == 10
    assert expanded.social.keys() == SOCIAL_KEYS | EXPANSION_SOCIAL_KEYS


@pytest.mark.parametrize("kind,size", [("avatar", (256, 256)), ("banner", (960, 304))])
def test_channel_art_is_distinct_and_normalizes_through_the_existing_service(kind, size):
    digests = []
    for key in CHANNELS:
        with channel_art(key, kind) as generated, normalized_jpeg(generated, "PNG") as normalized:
            digests.append(sha256(normalized.getbuffer()).digest())
            with Image.open(normalized) as image:
                assert image.format == "JPEG" and image.size == size
                assert len(set(image.resize((16, 16)).get_flattened_data())) > 12
    assert len(set(digests)) == len(CHANNELS) == 12
