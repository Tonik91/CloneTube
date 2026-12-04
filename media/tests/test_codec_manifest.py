import json
from fractions import Fraction
from pathlib import Path
import runpy

import pytest


CODEC = Path(__file__).resolve().parents[1] / "codec" / "transcode.py"


@pytest.mark.parametrize("trailing, valid", [("2.643033", True), ("2.643", True), ("2.65", False)])
def test_generated_trailing_hls_duration(tmp_path, trailing, valid):
    codec = runpy.run_path(str(CODEC))
    variant = tmp_path / "480x360"
    variant.mkdir()
    playlist = variant / "index.m3u8"
    playlist.write_text(
        f"#EXTM3U\n#EXTINF:6.000000,\n0.ts\n#EXTINF:{trailing},\n1.ts\n#EXT-X-ENDLIST\n",
        encoding="ascii",
    )
    for index in range(2):
        (variant / f"{index}.ts").write_bytes(b"x" * 188)
    (tmp_path / "thumbnail.jpg").touch()

    publish = codec["publish_manifest"]
    publish.__globals__.update(
        check_segment=lambda path, *args: (
            (Fraction(0), Fraction(6), None) if path.name == "0.ts"
            else (Fraction(6), Fraction(37, 14), None)
        ),
        run_codec=lambda *args: json.dumps({"streams": [{"codec_name": "mjpeg", "width": 480, "height": 360}]}),
        decode_first=lambda *args: None,
    )
    if not valid:
        with pytest.raises(codec["ProcessingError"]):
            publish(tmp_path, 14, {(480, 360): 800_000})
        assert not (tmp_path / "master.m3u8").exists()
        return
    publish(tmp_path, 14, {(480, 360): 800_000})
    assert "#EXTINF:2.642857,\n" in playlist.read_text()
    assert "BANDWIDTH=570" in (tmp_path / "master.m3u8").read_text()


def test_audio_tail_prevents_publication(tmp_path):
    codec = runpy.run_path(str(CODEC))
    variant = tmp_path / "494x360"
    variant.mkdir()
    (variant / "index.m3u8").write_text("#EXTM3U\n#EXTINF:5.733333,\n0.ts\n#EXT-X-ENDLIST\n")
    (variant / "0.ts").write_bytes(b"x" * 188)
    publish = codec["publish_manifest"]
    publish.__globals__["check_segment"] = lambda *args: (
        Fraction(0), Fraction(172, 30), (Fraction(-16, 750), Fraction(84)),
    )
    with pytest.raises(codec["ProcessingError"]):
        publish(tmp_path, 30, {(494, 360): 800_000}, has_audio=True)
    assert not (tmp_path / "master.m3u8").exists()
