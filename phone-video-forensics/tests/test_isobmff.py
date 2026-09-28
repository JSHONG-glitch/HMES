import os

import pytest

from pvf.formats import ParseContext
from pvf.formats.isobmff import IsobmffParser
from pvf.sources import Reader, Source
from tests.helpers import build_mp4


def parse_bytes(tmp_path, data: bytes, ctx=None, name="f.bin"):
    p = tmp_path / name
    p.write_bytes(data)
    with Source.open(str(p)) as src:
        return IsobmffParser().parse(Reader(src, 0), ctx or ParseContext())


def test_complete_mp4_metadata(tmp_path):
    data = build_mp4(mdta=True, ctime=3_800_000_000)
    r = parse_bytes(tmp_path, data)
    assert r is not None and r.complete and r.length == len(data)
    m = r.metadata
    assert m["major_brand"] == "isom" and m["width"] == 1920 and m["height"] == 1080
    assert m["video_codec"] == "avc1" and m["audio_codec"] == "mp4a"
    assert m["duration_sec"] == 5.0 and m["creation_time"].startswith("2024-05-")
    assert m["gps_latitude"] == 37.5665 and m["gps_longitude"] == 126.978
    assert m["device_make"] == "samsung" and m["device_model"] == "SM-S911N"
    assert r.ext == "mp4" and r.is_video


def test_moov_first_and_trailing_garbage(tmp_path):
    data = build_mp4(moov_first=True)
    r = parse_bytes(tmp_path, data + os.urandom(500))
    assert r is not None and r.complete and r.length == len(data)
    assert r.internal_offsets  # moov/mdat 오프셋 기록


def test_missing_moov_is_partial(tmp_path):
    data = build_mp4(with_moov=False)
    r = parse_bytes(tmp_path, data + b"\0" * 100)
    assert r is not None and r.status == "partial" and r.confidence == "low"
    assert r.length == len(data)
    assert any("moov" in n for n in r.notes)


def test_zero_size_mdat_is_open_ended(tmp_path):
    data = build_mp4(with_moov=False, mdat_zero=True, mdat_size=100)
    r = parse_bytes(tmp_path, data + b"\xa5" * 5000, ParseContext(max_size=2000))
    assert r is not None and r.open_ended and r.status == "partial"
    assert r.length == 2000  # 상한 적용


def test_truncated_at_source_end(tmp_path):
    data = build_mp4()
    r = parse_bytes(tmp_path, data[: len(data) - 300])
    assert r is not None and r.truncated and r.status == "partial"


def test_image_and_audio_brands_are_skipped_by_default(tmp_path):
    heic = build_mp4(brand=b"heic", with_moov=False)
    assert parse_bytes(tmp_path, heic) is None
    assert parse_bytes(tmp_path, heic, ParseContext(include_images=True)) is not None
    m4a = build_mp4(video=False, audio=True, gps=False)
    assert parse_bytes(tmp_path, m4a) is None
    r = parse_bytes(tmp_path, m4a, ParseContext(include_audio=True))
    assert r is not None and not r.is_video


def test_quicktime_brand_gives_mov_extension(tmp_path):
    r = parse_bytes(tmp_path, build_mp4(brand=b"qt  "))
    assert r is not None and r.ext == "mov"
    r = parse_bytes(tmp_path, build_mp4(brand=b"3gp5"))
    assert r is not None and r.ext == "3gp"


def test_garbage_is_rejected(tmp_path):
    assert parse_bytes(tmp_path, b"\0\0\0\x20ftyp" + os.urandom(64)) is None
    assert parse_bytes(tmp_path, os.urandom(4096)) is None
