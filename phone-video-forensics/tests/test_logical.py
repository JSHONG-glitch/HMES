import os

from pvf.case import Case
from pvf.logical import LocalBackend, LogicalScanner, classify, sniff_video
from tests.helpers import build_mp4


def test_classify_rules():
    assert classify("/s/DCIM/Camera/.trashed-1712345678-VID.mp4", ".trashed-1712345678-VID.mp4", set())[0] == "trashed"
    assert classify("/s/DCIM/.pending-1-x.mp4", ".pending-1-x.mp4", set())[0] == "pending"
    assert classify("/s/LOST.DIR/FILE0001.CHK", "FILE0001.CHK", set())[0] == "lost_dir"
    assert classify("/s/Android/data/com.sec.android.gallery3d/files/.Trash/1.mp4", "1.mp4", set())[0] == "recycle_bin"
    assert classify("/s/MIUI/Gallery/cloud/.trashBin/a.mp4", "a.mp4", set())[0] == "recycle_bin"
    assert classify("/s/DCIM/.thumbnails/1.jpg", "1.jpg", set())[0] == "thumbnail"
    assert classify("/s/Movies/.hidden/x.mp4", "x.mp4", set())[0] == "hidden_video"
    assert classify("/s/Download/x.mp4", "x.mp4", {"/s/Download"})[0] == "hidden_video"
    assert classify("/s/Download/x.mp4", "x.mp4", set()) is None
    assert classify("/s/Download/x.jpg", "x.jpg", {"/s/Download"}) is None


def test_sniff():
    assert sniff_video(build_mp4()[:64]) == "mp4"
    assert sniff_video(build_mp4(brand=b"qt  ")[:64]) == "mov"
    assert sniff_video(b"RIFF\0\0\0\0AVI LIST") == "avi"
    assert sniff_video(b"\x1a\x45\xdf\xa3" + b"\0" * 20) == "mkv"
    assert sniff_video(b"\xff\xd8\xff\xe0" + b"\0" * 20) is None


def test_scan_and_collect(tmp_path):
    root = tmp_path / "sd"
    mp4 = build_mp4()

    def put(rel, data):
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)

    put("DCIM/Camera/.trashed-1712345678-VID_1.mp4", mp4)
    put("DCIM/Camera/.trashed-1712345678-IMG_1.jpg", b"\xff\xd8\xff" + b"x" * 100)
    put("DCIM/Camera/keep.mp4", mp4)
    put("LOST.DIR/FILE0001.CHK", mp4)
    put("LOST.DIR/FILE0002.CHK", b"garbage" * 100)
    put("Download/.nomedia", b"")
    put("Download/hid.mp4", mp4)
    put("DCIM/.thumbnails/123.jpg", b"\xff\xd8" + b"y" * 50)
    case = Case(str(tmp_path / "case"), examiner="t")
    sc = LogicalScanner(LocalBackend(str(root)), case)
    findings = sc.scan()
    cats = sorted(f.category for f in findings)
    assert cats == ["hidden_video", "lost_dir", "thumbnail", "trashed"]
    assert sc.skipped_non_video == 2
    items = sc.collect(findings)
    assert [i.category for i in items] == ["trashed", "hidden_video", "lost_dir"] or len(items) == 3
    trashed = next(i for i in items if i.category == "trashed")
    assert trashed.name == "VID_1.mp4" and trashed.status == "copied" and trashed.sha256
    assert trashed.output_path.endswith("VID_1.mp4") and os.path.getsize(trashed.output_path) == len(mp4)
    assert trashed.metadata["width"] == 1920 and "expires" in trashed.metadata
    lost = next(i for i in items if i.category == "lost_dir")
    assert lost.format == "mp4"
    assert len(case.items) == 3
    # 썸네일 복사 옵션
    case2 = Case(str(tmp_path / "case2"))
    sc2 = LogicalScanner(LocalBackend(str(root)), case2)
    items2 = sc2.collect(sc2.scan(), copy_thumbnails=True)
    assert any(i.category == "thumbnail" for i in items2)
