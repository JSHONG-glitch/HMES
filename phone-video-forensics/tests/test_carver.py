import hashlib
import os
import random

from pvf.carver import Carver, carve
from pvf.formats import ParseContext, get_parsers
from pvf.sources import Source
from tests.helpers import build_mp4


def build_image(files: list[bytes], gap: int = 65536, seed: int = 7) -> tuple[bytes, list[tuple[int, bytes]]]:
    rnd = random.Random(seed)
    img = bytearray(rnd.randbytes(4096))
    placed = []
    for data in files:
        pad = rnd.randrange(512, gap)
        img += rnd.randbytes(pad)
        img += b"\0" * ((-len(img)) % 4096)  # 블록 정렬
        placed.append((len(img), data))
        img += data
    img += rnd.randbytes(8192)
    return bytes(img), placed


def test_carve_synthetic_and_real(tmp_path, samples):
    files = [build_mp4(), build_mp4(moov_first=True, brand=b"qt  "), build_mp4(mdta=True)]
    files += [open(p, "rb").read() for p in samples.values()]
    img, placed = build_image(files)
    src_path = tmp_path / "disk.img"
    src_path.write_bytes(img)
    cands, out = carve(str(src_path), str(tmp_path / "out"))
    assert len(out) == len(placed)
    for rf, (off, data) in zip(sorted(out, key=lambda r: r.offset), placed):
        assert rf.offset == off
        assert rf.length == len(data)
        assert rf.sha256 == hashlib.sha256(data).hexdigest()
        assert rf.parsed.complete
        assert os.path.getsize(rf.path) == len(data)


def test_nested_moov_not_reported_even_in_thorough_mode(tmp_path):
    data = build_mp4(moov_first=True)
    img, placed = build_image([data, build_mp4()])
    p = tmp_path / "a.img"
    p.write_bytes(img)
    with Source.open(str(p)) as src:
        assert len(Carver(src, thorough=True).scan()) == 2
        assert len(Carver(src, thorough=False).scan()) == 2


def test_open_ended_file_is_cut_at_next_file(tmp_path):
    first = build_mp4(with_moov=False, mdat_zero=True, mdat_size=3000)
    second = build_mp4()
    img, placed = build_image([first, second])
    p = tmp_path / "b.img"
    p.write_bytes(img)
    with Source.open(str(p)) as src:
        c = Carver(src, ctx=ParseContext(max_size=10 * 1024 * 1024)).scan()
    assert [x.offset for x in c] == [placed[0][0], placed[1][0]]
    assert c[0].parsed.open_ended and c[0].end == placed[1][0]
    assert c[1].parsed.complete


def test_file_cut_by_image_end_is_partial(tmp_path):
    data = build_mp4()
    img, placed = build_image([data])
    img = img[: placed[0][0] + len(data) - 200]
    p = tmp_path / "c.img"
    p.write_bytes(img)
    cands, out = carve(str(p), str(tmp_path / "out"))
    assert len(out) == 1 and out[0].parsed.status == "partial" and out[0].parsed.truncated
    assert out[0].length == len(img) - placed[0][0]


def test_format_filter(tmp_path, samples):
    if "avi" not in samples:
        return
    img, placed = build_image([build_mp4(), open(samples["avi"], "rb").read()])
    p = tmp_path / "d.img"
    p.write_bytes(img)
    cands, out = carve(str(p), str(tmp_path / "out"), formats=["avi"])
    assert len(out) == 1 and out[0].parsed.format == "avi"
    assert [x.name for x in get_parsers(["mov", "webm"])] == ["isobmff", "mkv"]


def test_progress_and_cancel(tmp_path):
    img, _ = build_image([build_mp4()] * 3, gap=4096)
    p = tmp_path / "e.img"
    p.write_bytes(img)
    calls = []
    cands, out = carve(str(p), str(tmp_path / "out"), progress=lambda d, t, n: calls.append((d, t, n)),
                       cancel=lambda: len(calls) > 0)
    assert calls and calls[-1][1] == len(img)
    assert out == []  # 취소 시 추출 생략
