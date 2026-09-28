import json
import os

from pvf import adb as adbmod
from pvf.case import Case, hash_file
from pvf.cli import main
from pvf.report import write_reports
from tests.helpers import build_mp4
from tests.test_carver import build_image


def test_cli_carve_and_report(tmp_path, monkeypatch):
    img, placed = build_image([build_mp4(mdta=True), build_mp4(with_moov=False, mdat_size=8000)])
    src = tmp_path / "sd.img"
    src.write_bytes(img)
    case_dir = tmp_path / "case"
    rc = main(["carve", str(src), "--case", str(case_dir), "--examiner", "홍길동", "--title", "테스트"])
    assert rc == 0
    for name in ("report.html", "report.csv", "report.json", "case.json", "audit.log"):
        assert (case_dir / name).exists()
    data = json.loads((case_dir / "case.json").read_text(encoding="utf-8"))
    assert data["examiner"] == "홍길동" and len(data["items"]) == 2
    complete = [i for i in data["items"] if i["status"] == "complete"][0]
    assert complete["metadata"]["device_model"] == "SM-S911N"
    out = case_dir / complete["output_path"]
    assert hash_file(str(out))[0] == complete["sha256"]
    csv = (case_dir / "report.csv").read_bytes()
    assert csv.startswith(b"\xef\xbb\xbf") and "SM-S911N".encode() in csv
    html = (case_dir / "report.html").read_text(encoding="utf-8")
    assert "카빙 복구" in html and complete["name"] in html and "홍길동" in html
    # 보고서 재생성 명령
    assert main(["report", "--case", str(case_dir)]) == 0


def test_cli_devices_without_adb(monkeypatch):
    monkeypatch.setattr(adbmod, "find_adb", lambda explicit=None: None)
    assert main(["devices"]) == 2


def test_case_reopen_keeps_items(tmp_path):
    c = Case(str(tmp_path / "c"), examiner="a", title="t")
    c.new_item(category="carved", source="s", origin="o", name="n")
    c2 = Case(str(tmp_path / "c"))
    assert c2.data["title"] == "t" and len(c2.items) == 1
    paths = write_reports(c2)
    assert all(os.path.exists(p) for p in paths.values())
