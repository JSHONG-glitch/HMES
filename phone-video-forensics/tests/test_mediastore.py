import sqlite3

from pvf.adb import parse_content_rows
from pvf.case import Case
from pvf.mediastore import analyze_db, analyze_live


def test_parse_content_rows_with_commas():
    rows = parse_content_rows(
        "Row: 0 _id=12, _data=/storage/emulated/0/DCIM/a, b.mp4, _display_name=a, b.mp4, is_trashed=1\n"
        "Row: 1 _id=13, _data=/storage/emulated/0/x.mp4, _display_name=x.mp4, is_trashed=0, date_expires=NULL\n")
    assert rows[0]["_data"] == "/storage/emulated/0/DCIM/a, b.mp4" and rows[0]["_display_name"] == "a, b.mp4"
    assert rows[1]["date_expires"] == "NULL"


def make_db(path, secure_delete_off=True):
    con = sqlite3.connect(path)
    if secure_delete_off:
        con.execute("PRAGMA secure_delete=OFF")
    con.execute("CREATE TABLE files(_id INTEGER PRIMARY KEY, _data TEXT, _display_name TEXT, _size INTEGER, "
                "date_modified INTEGER, mime_type TEXT, media_type INTEGER, is_trashed INTEGER, date_expires INTEGER)")
    con.execute("INSERT INTO files VALUES(1,'/storage/emulated/0/DCIM/Camera/live.mp4','live.mp4',100,1700000000,'video/mp4',3,0,NULL)")
    con.execute("INSERT INTO files VALUES(2,'/storage/emulated/0/DCIM/Camera/.trashed-1712345678-t.mp4','t.mp4',100,1700000000,'video/mp4',3,1,1712345678)")
    con.execute("INSERT INTO files VALUES(3,'/storage/emulated/0/DCIM/Camera/gone.mp4','gone.mp4',100,1700000000,'video/mp4',3,0,NULL)")
    con.execute("INSERT INTO files VALUES(4,'/storage/emulated/0/Movies/wiped_record_ABCDEF.mp4','w.mp4',100,1700000000,'video/mp4',3,0,NULL)")
    con.execute("INSERT INTO files VALUES(5,'/storage/emulated/0/Pictures/img.jpg','img.jpg',100,1700000000,'image/jpeg',1,0,NULL)")
    con.commit()
    con.execute("DELETE FROM files WHERE _id=4")
    con.commit()
    con.close()


def test_analyze_db_finds_trashed_missing_and_remnants(tmp_path):
    db = tmp_path / "external.db"
    make_db(str(db))
    case = Case(str(tmp_path / "case"))
    s = analyze_db(str(db), case, existing_paths={"/storage/emulated/0/DCIM/Camera/live.mp4"})
    assert s["live_video_rows"] == 3 and s["trashed_rows"] == 1
    cats = case.stats()
    assert cats["mediastore_trashed"] == 1
    assert cats["mediastore_missing"] == 1  # gone.mp4
    assert s["remnants"] >= 1 and cats["db_remnant"] >= 1
    assert any("wiped_record_ABCDEF.mp4" in i["origin"] for i in case.items if i["category"] == "db_remnant")


class FakeAdb:
    serial = "FAKE123"

    def content_query(self, uri, projection, where=None, extras=None):
        if "video/media" in uri:
            if extras is None:
                return [], "unsupported"
            return [
                {"_id": "10", "_data": "/storage/emulated/0/DCIM/Camera/.trashed-1712345678-VID.mp4",
                 "_display_name": "VID.mp4", "_size": "5000", "date_modified": "1700000000", "duration": "12000",
                 "is_trashed": "1", "date_expires": "1712345678", "mime_type": "video/mp4", "width": "1920", "height": "1080"},
                {"_id": "11", "_data": "/storage/emulated/0/DCIM/Camera/exists.mp4", "_display_name": "exists.mp4",
                 "_size": "1", "date_modified": "1700000000", "is_trashed": "0", "mime_type": "video/mp4"},
                {"_id": "12", "_data": "/storage/emulated/0/DCIM/Camera/missing.mp4", "_display_name": "missing.mp4",
                 "_size": "1", "date_modified": "1700000000", "is_trashed": "0", "mime_type": "video/mp4"},
            ], ""
        if "thumbnails" in uri:
            return [{"_id": "1", "_data": "/storage/emulated/0/DCIM/.thumbnails/1.jpg", "video_id": "99"},
                    {"_id": "2", "_data": "/storage/emulated/0/DCIM/.thumbnails/2.jpg", "video_id": "11"}], ""
        if "images/media" in uri:
            return [{"_id": "500"}], ""
        return [], "unknown uri"


def test_analyze_live_with_fake_adb(tmp_path):
    case = Case(str(tmp_path / "case"))
    existing = {"/storage/emulated/0/DCIM/Camera/exists.mp4",
                "/storage/emulated/0/DCIM/.thumbnails/500.jpg", "/storage/emulated/0/DCIM/.thumbnails/777.jpg"}
    s = analyze_live(FakeAdb(), case, existing, all_paths=existing)
    assert s["mode"] == "full+trashed" and s["trashed"] == 1 and s["missing"] == 1
    assert s["orphan_thumbs"] == 2  # video_id 99 레코드 + 777.jpg 파일
    st = case.stats()
    assert st == {"mediastore_trashed": 1, "mediastore_missing": 1, "orphan_thumbnail": 2}
    t = next(i for i in case.items if i["category"] == "mediastore_trashed")
    assert t["metadata"]["duration_sec"] == 12.0 and t["metadata"]["width"] == 1920 and "expires" in t["metadata"]
