"""iOS(iTunes/Finder) 백업 분석: '최근 삭제된 항목'의 영상 추출과 삭제 레코드 흔적 검출.

iOS 기기는 원시 저장장치 접근이 불가하므로, PC 에 저장된 (암호화되지 않은) 백업의
Photos.sqlite(ZASSET.ZTRASHEDSTATE) 를 분석해 삭제 대기 중인 영상을 복원한다.
"""
from __future__ import annotations

import os
import plistlib
import re
import shutil
import sqlite3
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from .case import Case, hash_file, safe_name
from .logical import LogicalScanner, ext_of

APPLE_EPOCH = datetime(2001, 1, 1, tzinfo=timezone.utc)
CAMERA_DOMAIN = "CameraRollDomain"
PHOTOS_DB = "Media/PhotoData/Photos.sqlite"
VIDEO_EXTS = {"mov", "mp4", "m4v", "3gp", "avi", "mkv"}
# 애플 사진 앱의 파일 명명 규칙에 앵커링(IMG_1234.MOV, IMG_E1234.MOV, RPReplay_Final….MP4, FullSizeRender.mov, trim.….MOV)
NAME_RE = re.compile(
    rb"(?:IMG_E?\d{4,}(?:_\d+)?|RPReplay_Final\d+|FullSizeRender(?:_\d+)?|trim\.[0-9A-Fa-f\-]{8,}|"
    rb"[A-Z]{3,4}[0-9]{4}(?:_\d+)?)\.(?:MOV|MP4|M4V|mov|mp4|m4v)")


def apple_time(v: Any) -> Optional[str]:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if f <= 0:
        return None
    try:
        return (APPLE_EPOCH + timedelta(seconds=f)).astimezone().isoformat(timespec="seconds")
    except (OverflowError, ValueError):
        return None


def default_backup_dirs() -> list[str]:
    dirs: list[str] = []
    if sys.platform.startswith("win"):
        for env, sub in (("APPDATA", os.path.join("Apple Computer", "MobileSync", "Backup")),
                         ("APPDATA", os.path.join("Apple", "MobileSync", "Backup")),
                         ("USERPROFILE", os.path.join("Apple", "MobileSync", "Backup"))):
            base = os.environ.get(env)
            if base:
                dirs.append(os.path.join(base, sub))
    else:
        dirs.append(os.path.expanduser("~/Library/Application Support/MobileSync/Backup"))
    return [d for d in dirs if os.path.isdir(d)]


def read_plist(path: str) -> dict[str, Any]:
    try:
        with open(path, "rb") as fh:
            return plistlib.load(fh)
    except Exception:
        return {}


def backup_info(path: str) -> dict[str, Any]:
    info = read_plist(os.path.join(path, "Info.plist"))
    manifest = read_plist(os.path.join(path, "Manifest.plist"))
    lockdown = manifest.get("Lockdown", {}) if isinstance(manifest, dict) else {}
    out = {
        "path": path,
        "device_name": info.get("Device Name") or lockdown.get("DeviceName", ""),
        "product_type": info.get("Product Type") or lockdown.get("ProductType", ""),
        "ios_version": info.get("Product Version") or lockdown.get("ProductVersion", ""),
        "serial": info.get("Serial Number") or lockdown.get("SerialNumber", ""),
        "udid": info.get("Target Identifier") or lockdown.get("UniqueDeviceID", os.path.basename(path)),
        "last_backup": str(info.get("Last Backup Date") or manifest.get("Date") or ""),
        "encrypted": bool(manifest.get("IsEncrypted", False)),
        "has_manifest_db": os.path.exists(os.path.join(path, "Manifest.db")),
    }
    return out


def list_backups(extra_dirs: Optional[list[str]] = None) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for base in (extra_dirs or []) + default_backup_dirs():
        if not os.path.isdir(base):
            continue
        if os.path.exists(os.path.join(base, "Manifest.db")) or os.path.exists(os.path.join(base, "Manifest.plist")):
            out.append(backup_info(base))
            continue
        for name in sorted(os.listdir(base)):
            p = os.path.join(base, name)
            if os.path.isdir(p) and (os.path.exists(os.path.join(p, "Manifest.db"))
                                     or os.path.exists(os.path.join(p, "Manifest.plist"))):
                out.append(backup_info(p))
    return out


class IosBackup:
    def __init__(self, path: str):
        self.path = os.path.abspath(path)
        self.info = backup_info(self.path)
        self.manifest_db = os.path.join(self.path, "Manifest.db")
        if not os.path.exists(self.manifest_db):
            raise FileNotFoundError("Manifest.db 가 없습니다. iOS 10 이상 백업 폴더(UDID 이름의 폴더)를 지정하세요.")
        if self.info["encrypted"]:
            raise ValueError("암호화된 백업입니다. iTunes/Finder 에서 '백업 암호화'를 끄고 다시 백업한 뒤 분석하세요.")
        self._con = sqlite3.connect(f"file:{self.manifest_db}?mode=ro", uri=True)
        try:
            self._con.execute("SELECT fileID FROM Files LIMIT 1")
        except sqlite3.DatabaseError as exc:
            raise ValueError(f"Manifest.db 를 열 수 없습니다(암호화 또는 손상): {exc}") from exc

    def close(self) -> None:
        self._con.close()

    def blob_path(self, file_id: str) -> Optional[str]:
        for cand in (os.path.join(self.path, file_id[:2], file_id), os.path.join(self.path, file_id)):
            if os.path.isfile(cand):
                return cand
        return None

    def find(self, domain: str, relative_path: str) -> Optional[str]:
        row = self._con.execute("SELECT fileID FROM Files WHERE domain=? AND relativePath=?",
                                (domain, relative_path)).fetchone()
        return row[0] if row else None

    def find_like(self, domain: str, pattern: str) -> list[tuple[str, str]]:
        return [(r[0], r[1]) for r in self._con.execute(
            "SELECT fileID, relativePath FROM Files WHERE domain=? AND relativePath LIKE ?", (domain, pattern))]

    def extract(self, domain: str, relative_path: str, dest: str) -> bool:
        fid = self.find(domain, relative_path)
        if not fid:
            return False
        src = self.blob_path(fid)
        if not src:
            return False
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        shutil.copy2(src, dest)
        return True

    # ------------------------------------------------------------ photos
    def scan_photos(self, case: Case, copy: bool = True, include_hidden: bool = False, progress=None,
                    cancel=None) -> dict[str, Any]:
        log = progress or (lambda m: None)
        cancel = cancel or (lambda: False)
        src_label = f"ios-backup:{self.info.get('device_name') or os.path.basename(self.path)}"
        case.add_source("ios_backup", self.path, **{k: v for k, v in self.info.items() if k != "path"})
        tmp = tempfile.mkdtemp(prefix="pvf_ios_")
        summary: dict[str, Any] = {"videos": 0, "trashed": 0, "hidden": 0, "copied": 0, "remnants": 0}
        try:
            work = os.path.join(tmp, "Photos.sqlite")
            if not self.extract(CAMERA_DOMAIN, PHOTOS_DB, work):
                raise FileNotFoundError("백업에 Photos.sqlite 가 없습니다(사진 앱 데이터 미포함 백업).")
            for suffix in ("-wal", "-shm"):
                self.extract(CAMERA_DOMAIN, PHOTOS_DB + suffix, work + suffix)
            raw_paths = [work] + [work + s for s in ("-wal",) if os.path.exists(work + s)]
            raw_blobs = [open(p, "rb").read() for p in raw_paths]
            con = sqlite3.connect(work)
            con.row_factory = sqlite3.Row
            tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            table = "ZASSET" if "ZASSET" in tables else "ZGENERICASSET" if "ZGENERICASSET" in tables else None
            if not table:
                raise ValueError("Photos.sqlite 에 ZASSET/ZGENERICASSET 테이블이 없습니다.")
            cols = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
            want = [c for c in ("Z_PK", "ZFILENAME", "ZDIRECTORY", "ZTRASHEDSTATE", "ZTRASHEDDATE", "ZKIND",
                                "ZDURATION", "ZWIDTH", "ZHEIGHT", "ZDATECREATED", "ZADDEDDATE",
                                "ZUNIFORMTYPEIDENTIFIER", "ZHIDDEN", "ZFAVORITE", "ZMODIFICATIONDATE") if c in cols]
            rows = [dict(r) for r in con.execute(f"SELECT {', '.join(want)} FROM {table}")]
            con.close()
            live_names = {r.get("ZFILENAME") for r in rows if r.get("ZFILENAME")}
            log(f"{table}: 자산 {len(rows)}개")
            for i, r in enumerate(rows):
                if cancel():
                    break
                name = r.get("ZFILENAME") or ""
                uti = (r.get("ZUNIFORMTYPEIDENTIFIER") or "").lower()
                is_video = r.get("ZKIND") == 1 or ext_of(name) in VIDEO_EXTS or "movie" in uti or "video" in uti
                if not is_video:
                    continue
                summary["videos"] += 1
                trashed = r.get("ZTRASHEDSTATE") == 1
                hidden = r.get("ZHIDDEN") == 1
                if not trashed and not (include_hidden and hidden):
                    continue
                category = "ios_recently_deleted" if trashed else "ios_hidden"
                summary["trashed" if trashed else "hidden"] += 1
                rel = f"Media/{r.get('ZDIRECTORY') or 'DCIM'}/{name}"
                meta: dict[str, Any] = {
                    "asset_pk": r.get("Z_PK"), "uti": r.get("ZUNIFORMTYPEIDENTIFIER"),
                    "creation_time": apple_time(r.get("ZDATECREATED")), "added": apple_time(r.get("ZADDEDDATE")),
                    "trashed_date": apple_time(r.get("ZTRASHEDDATE")), "duration_sec": r.get("ZDURATION"),
                    "width": r.get("ZWIDTH"), "height": r.get("ZHEIGHT"), "hidden": hidden,
                    "favorite": r.get("ZFAVORITE") == 1,
                }
                notes = ["사진 앱 '최근 삭제된 항목'(30일 후 영구 삭제)" if trashed else "사진 앱 '가려진 항목'"]
                if meta["trashed_date"]:
                    notes.append(f"삭제 시각: {meta['trashed_date']}")
                output = sha = md5 = None
                status = "record-only"
                if copy:
                    dest = case.path("ios", safe_name(r.get("ZDIRECTORY") or "DCIM"), safe_name(name))
                    base, ext = os.path.splitext(dest)
                    n = 1
                    while os.path.exists(dest):
                        dest = f"{base}_{n}{ext}"
                        n += 1
                    log(f"[{i + 1}/{len(rows)}] {rel} 추출")
                    if self.extract(CAMERA_DOMAIN, rel, dest):
                        output, status = dest, "copied"
                        sha, md5 = hash_file(dest)
                        summary["copied"] += 1
                        parsed = LogicalScanner._parse_metadata(dest)
                        for k, v in parsed.items():
                            meta.setdefault(k, v)
                    else:
                        notes.append("백업에 원본 파일 없음(레코드만 존재)")
                case.new_item(category=category, source=src_label, origin=f"{CAMERA_DOMAIN}/{rel}", name=name,
                              size=os.path.getsize(output) if output else 0, status=status, format=ext_of(name),
                              output_path=output, sha256=sha, md5=md5, mtime=apple_time(r.get("ZMODIFICATIONDATE")),
                              metadata=meta, notes=notes)
            # 삭제 레코드 흔적(영구 삭제된 영상의 파일명이 DB 비할당 영역에 남은 경우)
            seen: set[str] = set()
            for blob in raw_blobs:
                for m in NAME_RE.finditer(blob):
                    nm = m.group(0).decode("utf-8", "replace")
                    if nm in seen or nm in live_names or nm.lower().endswith((".sqlite", ".plist")):
                        continue
                    seen.add(nm)
                    summary["remnants"] += 1
                    case.new_item(category="db_remnant", source=src_label, origin=f"Photos.sqlite: {nm}", name=nm,
                                  status="record-only", format=ext_of(nm),
                                  notes=["현재 자산 목록에 없는 영상 파일명이 Photos.sqlite/WAL 에 남아 있음 → 영구 삭제된 영상의 흔적"])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        case.log(f"iOS 백업 분석[{self.path}]: {summary}")
        return summary
