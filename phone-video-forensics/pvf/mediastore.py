"""Android MediaStore 분석.

1) 루트 없이: `content query` 로 영상/휴지통 레코드 조회, 파일 존재 여부 대조, 고아 썸네일 탐지.
2) 루트 있음: external.db(+WAL) 를 가져와 오프라인 분석 + 삭제 레코드 흔적(문자열) 검출.
"""
from __future__ import annotations

import os
import re
import shutil
import sqlite3
import tempfile
from datetime import datetime, timezone
from typing import Any, Optional

from .adb import Adb, AdbError
from .case import Case, Item, hash_file

VIDEO_URI = "content://media/external/video/media"
IMAGE_URI = "content://media/external/images/media"
THUMB_URI = "content://media/external/video/thumbnails"
FILES_URI = "content://media/external/file"
PROJ_FULL = ["_id", "_data", "_display_name", "_size", "date_added", "date_modified", "date_taken", "duration",
             "width", "height", "mime_type", "is_trashed", "date_expires", "is_pending", "owner_package_name",
             "relative_path", "volume_name"]
PROJ_MIN = ["_id", "_data", "_display_name", "_size", "date_added", "date_modified", "duration", "mime_type"]
EXTRAS_TRASHED = ["android:query-arg-match-trashed:i:1", "android:query-arg-match-pending:i:1"]
DB_CANDIDATES = [
    "/data/data/com.android.providers.media.module/databases/external.db",
    "/data/user/0/com.android.providers.media.module/databases/external.db",
    "/data/data/com.google.android.providers.media.module/databases/external.db",
    "/data/user/0/com.google.android.providers.media.module/databases/external.db",
    "/data/data/com.android.providers.media/databases/external.db",
    "/data/user/0/com.android.providers.media/databases/external.db",
]
# SQLite 레코드는 컬럼이 구분자 없이 연속 저장되므로 확장자 뒤 경계는 검사하지 않는다(비탐욕으로 첫 확장자에서 종료).
PATH_RE = re.compile(
    rb"/storage/(?:emulated/\d+|[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4})/[^\x00-\x1f\x7f]{1,400}?"
    rb"\.(?:[mM][pP]4|[mM][oO][vV]|3[gG][pP]2?|[mM][kK][vV]|[wW][eE][bB][mM]|[aA][vV][iI]|[fF][lL][vV]|"
    rb"[wW][mM][vV]|[mM]4[vV]|[mM][tT][sS])")


def _ts(v: Any, ms: bool = False) -> Optional[str]:
    try:
        n = int(v)
    except (TypeError, ValueError):
        return None
    if n <= 0:
        return None
    if ms or n > 10_000_000_000:
        n //= 1000
    try:
        return datetime.fromtimestamp(n, tz=timezone.utc).astimezone().isoformat(timespec="seconds")
    except (OverflowError, OSError, ValueError):
        return None


def query_videos(adb: Adb) -> tuple[list[dict[str, str]], str]:
    """가능한 가장 풍부한 프로젝션으로 영상 레코드(휴지통 포함)를 조회한다."""
    attempts = [
        (PROJ_FULL, EXTRAS_TRASHED, "full+trashed"),
        (PROJ_FULL, None, "full"),
        (PROJ_MIN, None, "minimal"),
    ]
    last = ""
    for proj, extras, label in attempts:
        rows, err = adb.content_query(VIDEO_URI, proj, extras=extras)
        if rows or not err:
            return rows, label
        last = err
    return [], f"조회 실패: {last}"


def query_ids(adb: Adb, uri: str) -> set[str]:
    rows, _ = adb.content_query(uri, ["_id"])
    return {r["_id"] for r in rows if r.get("_id")}


def query_thumbnails(adb: Adb) -> list[dict[str, str]]:
    rows, _ = adb.content_query(THUMB_URI, ["_id", "_data", "video_id"])
    return rows


def analyze_live(adb: Adb, case: Case, existing_paths: set[str], all_paths: Optional[set[str]] = None,
                 progress=None) -> dict[str, Any]:
    """루트 없이 MediaStore 를 조회해 휴지통 레코드·파일 없는 레코드·고아 썸네일을 기록한다."""
    log = progress or (lambda m: None)
    log("MediaStore 영상 레코드 조회 중...")
    rows, mode = query_videos(adb)
    summary: dict[str, Any] = {"mode": mode, "rows": len(rows), "trashed": 0, "missing": 0, "orphan_thumbs": 0}
    if mode.startswith("조회 실패"):
        case.log(f"MediaStore 조회 실패: {mode}")
        return summary
    case.add_source("mediastore", f"{VIDEO_URI} ({mode}, {len(rows)} rows)")
    src = f"android:{adb.serial or 'device'}"
    video_ids: set[str] = set()
    for r in rows:
        video_ids.add(r.get("_id", ""))
        data = r.get("_data", "")
        trashed = r.get("is_trashed") == "1"
        pending = r.get("is_pending") == "1"
        exists = data in existing_paths if existing_paths else None
        meta = {
            "media_id": r.get("_id"), "mime_type": r.get("mime_type"), "duration_sec":
            (int(r["duration"]) / 1000 if r.get("duration", "NULL").isdigit() else None),
            "date_added": _ts(r.get("date_added")), "date_taken": _ts(r.get("date_taken"), ms=True),
            "owner_package": r.get("owner_package_name"), "relative_path": r.get("relative_path"),
        }
        if r.get("width", "NULL").isdigit() and r.get("height", "NULL").isdigit():
            meta["width"], meta["height"] = int(r["width"]), int(r["height"])
        if r.get("date_expires", "NULL").isdigit():
            meta["expires"] = _ts(r["date_expires"])
        if trashed:
            summary["trashed"] += 1
            case.new_item(category="mediastore_trashed", source=src, origin=data, name=r.get("_display_name", ""),
                          size=int(r["_size"]) if r.get("_size", "NULL").isdigit() else 0, status="record-only",
                          format=(r.get("mime_type") or "").split("/")[-1], mtime=_ts(r.get("date_modified")),
                          metadata=meta, notes=["MediaStore 에 휴지통 상태(is_trashed=1)로 등록된 영상"
                                                + ("; 파일 존재 확인됨" if exists else "")])
        elif existing_paths and exists is False and not pending:
            summary["missing"] += 1
            case.new_item(category="mediastore_missing", source=src, origin=data, name=r.get("_display_name", ""),
                          size=int(r["_size"]) if r.get("_size", "NULL").isdigit() else 0, status="record-only",
                          format=(r.get("mime_type") or "").split("/")[-1], mtime=_ts(r.get("date_modified")),
                          metadata=meta, notes=["MediaStore 레코드는 있으나 실제 파일이 없음(삭제 후 미갱신 추정)"])
    log("썸네일 레코드 조회 중...")
    thumbs = query_thumbnails(adb)
    for t in thumbs:
        vid = t.get("video_id", "")
        if vid and vid not in video_ids:
            summary["orphan_thumbs"] += 1
            case.new_item(category="orphan_thumbnail", source=src, origin=t.get("_data", ""),
                          name=os.path.basename(t.get("_data", "")), status="record-only", format="jpg",
                          metadata={"video_id": vid},
                          notes=[f"원본 영상(_id={vid})이 MediaStore 에 없음 → 삭제된 영상의 썸네일 추정"])
    # 파일시스템의 .thumbnails/<id>.jpg 중 MediaStore 에 없는 id (Android 10 이상)
    if all_paths:
        log("이미지 레코드 조회(고아 썸네일 대조용)...")
        try:
            image_ids = query_ids(adb, IMAGE_URI)
        except AdbError:
            image_ids = set()
        known = video_ids | image_ids
        for p in all_paths:
            parts = p.split("/")
            if len(parts) >= 2 and parts[-2].lower() in (".thumbnails", ".thumb"):
                stem, ext = os.path.splitext(parts[-1])
                if stem.isdigit() and ext.lower() in (".jpg", ".jpeg", ".png", ".webp") and stem not in known:
                    summary["orphan_thumbs"] += 1
                    case.new_item(category="orphan_thumbnail", source=src, origin=p, name=parts[-1],
                                  status="listed", format=ext.lstrip("."),
                                  metadata={"media_id": stem},
                                  notes=["썸네일 파일명(id)이 현재 MediaStore 이미지/영상 레코드에 없음 → 삭제된 미디어 추정"])
    case.log(f"MediaStore 분석: {summary}")
    return summary


def pull_db(adb: Adb, case: Case, progress=None) -> list[str]:
    """루트 권한으로 external.db(+wal/shm/journal) 를 사건 폴더로 복사한다."""
    log = progress or (lambda m: None)
    if adb.detect_root() == "none":
        raise AdbError("MediaStore DB 추출에는 루트 권한이 필요합니다.")
    found = None
    for cand in DB_CANDIDATES:
        try:
            if adb.root_shell(f"[ -f {cand} ] && echo yes").strip() == "yes":
                found = cand
                break
        except AdbError:
            continue
    if not found:
        raise AdbError("external.db 를 찾지 못했습니다.")
    out: list[str] = []
    for suffix in ("", "-wal", "-shm", "-journal"):
        remote = found + suffix
        try:
            if adb.root_shell(f"[ -f {remote} ] && echo yes").strip() != "yes":
                continue
        except AdbError:
            continue
        local = case.path("db", "external.db" + suffix)
        log(f"{remote} → {local}")
        data = adb.exec_out(adb.root_cmd(f"cat {remote}"), timeout=1800)
        with open(local, "wb") as fh:
            fh.write(data)
        sha, md5 = case.hash_and_record(local)
        case.new_item(category="database", source=f"android:{adb.serial or 'device'}", origin=remote,
                      name=os.path.basename(local), size=len(data), status="copied", format="sqlite",
                      output_path=local, sha256=sha, md5=md5)
        out.append(local)
    case.add_source("mediastore_db", found, files=[os.path.basename(p) for p in out])
    return out


def analyze_db(db_path: str, case: Optional[Case] = None, source_label: str = "external.db",
               existing_paths: Optional[set[str]] = None) -> dict[str, Any]:
    """추출된 external.db 를 오프라인 분석한다(작업 복사본에서 열어 원본 무결성 유지)."""
    tmp = tempfile.mkdtemp(prefix="pvf_db_")
    work = os.path.join(tmp, "external.db")
    shutil.copy2(db_path, work)
    for suffix in ("-wal", "-shm"):
        if os.path.exists(db_path + suffix):
            shutil.copy2(db_path + suffix, work + suffix)
    live: list[dict[str, Any]] = []
    live_paths: set[str] = set()
    trashed = 0
    try:
        con = sqlite3.connect(work)
        con.row_factory = sqlite3.Row
        cols = {r[1] for r in con.execute("PRAGMA table_info(files)")}
        if cols:
            want = [c for c in PROJ_FULL + ["media_type"] if c in cols]
            where = "media_type=3" if "media_type" in cols else "mime_type LIKE 'video/%'"
            for row in con.execute(f"SELECT {', '.join(want)} FROM files WHERE {where}"):
                d = dict(row)
                live.append(d)
                if d.get("_data"):
                    live_paths.add(d["_data"])
                if d.get("is_trashed") == 1:
                    trashed += 1
        con.close()
    except sqlite3.DatabaseError as exc:
        live = []
        if case:
            case.log(f"DB 열기 실패({db_path}): {exc}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    # 삭제된 레코드 흔적: DB/WAL 원본 바이트에서 영상 경로 문자열 수집
    remnants: list[str] = []
    seen: set[bytes] = set()
    for p in (db_path, db_path + "-wal", db_path + "-journal"):
        if not os.path.exists(p):
            continue
        with open(p, "rb") as fh:
            raw = fh.read()
        for m in PATH_RE.finditer(raw):
            s = m.group(0)
            if s in seen:
                continue
            seen.add(s)
            path = s.decode("utf-8", "replace")
            if path not in live_paths:
                remnants.append(path)
    summary = {"live_video_rows": len(live), "trashed_rows": trashed, "remnants": len(remnants)}
    if case:
        for d in live:
            if d.get("is_trashed") == 1:
                case.new_item(category="mediastore_trashed", source=source_label, origin=d.get("_data", ""),
                              name=d.get("_display_name", ""), size=d.get("_size") or 0, status="record-only",
                              format=(d.get("mime_type") or "").split("/")[-1], mtime=_ts(d.get("date_modified")),
                              metadata={"media_id": d.get("_id"), "expires": _ts(d.get("date_expires"))},
                              notes=["DB 레코드 is_trashed=1"])
            elif existing_paths is not None and d.get("_data") and d["_data"] not in existing_paths:
                case.new_item(category="mediastore_missing", source=source_label, origin=d["_data"],
                              name=d.get("_display_name", ""), size=d.get("_size") or 0, status="record-only",
                              format=(d.get("mime_type") or "").split("/")[-1], mtime=_ts(d.get("date_modified")),
                              metadata={"media_id": d.get("_id")}, notes=["DB 레코드는 있으나 파일 없음"])
        for path in remnants:
            case.new_item(category="db_remnant", source=source_label, origin=path, name=os.path.basename(path),
                          status="record-only", format=os.path.splitext(path)[1].lstrip(".").lower(),
                          notes=["현재 레코드에 없는 경로 문자열이 DB/WAL 비할당 영역에 남아 있음 → 삭제된 영상 레코드 흔적"])
        case.log(f"DB 분석[{source_label}]: {summary}")
    return summary
