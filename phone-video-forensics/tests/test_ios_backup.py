import hashlib
import os
import plistlib
import sqlite3

import pytest

from pvf.case import Case
from pvf.ios_backup import IosBackup, apple_time, list_backups
from tests.helpers import build_mp4


def make_backup(root, encrypted=False):
    root = str(root)
    os.makedirs(root, exist_ok=True)
    mov = build_mp4(brand=b"qt  ")
    pdb = os.path.join(root, "photos_tmp.sqlite")
    pc = sqlite3.connect(pdb)
    pc.execute("PRAGMA secure_delete=OFF")
    pc.execute("CREATE TABLE ZASSET(Z_PK INTEGER PRIMARY KEY, ZFILENAME TEXT, ZDIRECTORY TEXT, ZTRASHEDSTATE INTEGER, "
               "ZTRASHEDDATE REAL, ZKIND INTEGER, ZDURATION REAL, ZWIDTH INTEGER, ZHEIGHT INTEGER, ZDATECREATED REAL, "
               "ZADDEDDATE REAL, ZUNIFORMTYPEIDENTIFIER TEXT, ZHIDDEN INTEGER, ZFAVORITE INTEGER, ZMODIFICATIONDATE REAL)")
    rows = [
        (1, "IMG_0001.MOV", "DCIM/100APPLE", 1, 700000000.0, 1, 2.0, 320, 240, 699999000.0, 699999000.0, "com.apple.quicktime-movie", 0, 0, 700000000.0),
        (2, "IMG_0002.MOV", "DCIM/100APPLE", 0, None, 1, 5.0, 1920, 1080, 699999100.0, 699999100.0, "com.apple.quicktime-movie", 0, 0, None),
        (3, "IMG_0003.HEIC", "DCIM/100APPLE", 1, 700000000.0, 0, None, 4032, 3024, 699999200.0, 699999200.0, "public.heic", 0, 0, None),
        (4, "IMG_0004.MOV", "DCIM/100APPLE", 0, None, 1, 3.0, 320, 240, 699999300.0, 699999300.0, "com.apple.quicktime-movie", 1, 0, None),
        (5, "IMG_0099.MOV", "DCIM/100APPLE", 0, None, 1, 3.0, 320, 240, 699999300.0, 699999300.0, "com.apple.quicktime-movie", 0, 0, None),
    ]
    pc.executemany("INSERT INTO ZASSET VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    pc.commit()
    pc.execute("DELETE FROM ZASSET WHERE Z_PK=5")
    pc.commit()
    pc.close()
    mc = sqlite3.connect(os.path.join(root, "Manifest.db"))
    mc.execute("CREATE TABLE Files(fileID TEXT PRIMARY KEY, domain TEXT, relativePath TEXT, flags INTEGER, file BLOB)")

    def add(domain, rel, data):
        fid = hashlib.sha1(f"{domain}-{rel}".encode()).hexdigest()
        os.makedirs(os.path.join(root, fid[:2]), exist_ok=True)
        with open(os.path.join(root, fid[:2], fid), "wb") as fh:
            fh.write(data)
        mc.execute("INSERT INTO Files VALUES(?,?,?,?,NULL)", (fid, domain, rel, 1))

    add("CameraRollDomain", "Media/PhotoData/Photos.sqlite", open(pdb, "rb").read())
    add("CameraRollDomain", "Media/DCIM/100APPLE/IMG_0001.MOV", mov)
    add("CameraRollDomain", "Media/DCIM/100APPLE/IMG_0002.MOV", mov)
    mc.commit()
    mc.close()
    os.remove(pdb)
    with open(os.path.join(root, "Manifest.plist"), "wb") as fh:
        plistlib.dump({"IsEncrypted": encrypted, "Lockdown": {"DeviceName": "Test iPhone", "ProductType": "iPhone14,2",
                                                                "ProductVersion": "17.4"}}, fh)
    with open(os.path.join(root, "Info.plist"), "wb") as fh:
        plistlib.dump({"Device Name": "Test iPhone", "Product Version": "17.4"}, fh)
    return root, mov


def test_scan_photos(tmp_path):
    root, mov = make_backup(tmp_path / "bk" / "00001234")
    assert list_backups([str(tmp_path / "bk")])[0]["device_name"] == "Test iPhone"
    case = Case(str(tmp_path / "case"))
    b = IosBackup(root)
    s = b.scan_photos(case, include_hidden=True)
    b.close()
    assert s["videos"] == 3 and s["trashed"] == 1 and s["hidden"] == 1 and s["copied"] == 1
    assert s["remnants"] == 1
    st = case.stats()
    assert st["ios_recently_deleted"] == 1 and st["ios_hidden"] == 1 and st["db_remnant"] == 1
    item = next(i for i in case.items if i["category"] == "ios_recently_deleted")
    assert item["status"] == "copied" and item["size"] == len(mov)
    assert item["metadata"]["width"] == 320  # Photos.sqlite 의 기록값 우선
    assert item["metadata"]["video_codec"] == "avc1"  # 추출 파일에서 보완된 메타데이터
    assert item["metadata"]["trashed_date"].startswith("2023-03-")
    assert os.path.exists(os.path.join(case.root, item["output_path"]))


def test_encrypted_backup_rejected(tmp_path):
    root, _ = make_backup(tmp_path / "bk2", encrypted=True)
    with pytest.raises(ValueError):
        IosBackup(root)


def test_apple_time():
    assert apple_time(0) is None and apple_time("x") is None
    assert apple_time(700000000).startswith("2023-03-")
