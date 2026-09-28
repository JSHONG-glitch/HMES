import os

import pytest

from pvf.formats import ALL_PARSERS, ParseContext
from pvf.sources import Reader, Source

KEY = {"mp4": "mp4", "mov": "mp4", "avi": "avi", "mkv": "mkv", "webm": "mkv", "flv": "flv", "wmv": "wmv"}


@pytest.mark.parametrize("ext", list(KEY))
def test_real_sample_length_and_metadata(samples, ext):
    if ext not in samples:
        pytest.skip("ffmpeg 샘플 없음")
    path = samples[ext]
    with Source.open(path) as src:
        r = ALL_PARSERS[KEY[ext]].parse(Reader(src, 0), ParseContext())
        assert r is not None, ext
        assert r.length == src.size, f"{ext}: {r.length} != {src.size}"
        assert r.complete and r.is_video
        assert r.ext == ext
        m = r.metadata
        assert m.get("width") == 320 and m.get("height") == 240, m
        assert 1.5 <= float(m.get("duration_sec", 0)) <= 2.5, m


@pytest.mark.parametrize("ext", list(KEY))
def test_real_sample_truncated_is_partial(samples, ext, tmp_path):
    if ext not in samples:
        pytest.skip("ffmpeg 샘플 없음")
    data = open(samples[ext], "rb").read()
    cut = tmp_path / f"cut.{ext}"
    cut.write_bytes(data[: len(data) * 2 // 3])
    with Source.open(str(cut)) as src:
        r = ALL_PARSERS[KEY[ext]].parse(Reader(src, 0), ParseContext())
        assert r is not None
        assert r.status == "partial" and r.length <= src.size
