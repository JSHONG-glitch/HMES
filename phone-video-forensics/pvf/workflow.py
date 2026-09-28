"""CLI 와 GUI 가 공유하는 상위 작업 흐름(기기 연결 → 수집 → 분석 → 보고서)."""
from __future__ import annotations

import os
import time
from typing import Any, Optional

from .adb import Adb, AdbError, Device, Partition, find_adb
from .carver import Candidate, RecoveredFile, carve
from .case import Case, Item
from .formats import ParseContext
from .logical import AdbBackend, LocalBackend, LogicalScanner
from .report import write_reports
from .tools import find_ffmpeg, find_ffprobe, make_thumbnail, probe_video

SAMSUNG_GUIDE = """[삼성 갤럭시 연결 안내]
1. 휴대폰: 설정 → 휴대전화 정보 → 소프트웨어 정보 → '빌드 번호' 7회 연속 탭 → 개발자 옵션 활성화
2. 설정 → 개발자 옵션 → 'USB 디버깅' 켜기
3. USB 케이블로 PC 연결 → 휴대폰 화면의 'USB 디버깅을 허용하시겠습니까?' 에서 [허용]
   (연결 방식 알림이 '충전 전용'이면 '파일 전송(MTP)' 로 바꿔도 무방)
4. 이 프로그램에서 [기기 검색] → 상태가 '연결됨' 이면 준비 완료
※ 삼성은 부트로더 언락/루팅 시 Knox 가 작동해 기기가 초기화(모든 데이터 삭제)되므로,
   복구 대상 휴대폰에서는 절대 루팅을 시도하지 마세요. 루트 없이 가능한 방법:
   - 갤러리/내 파일 휴지통(.trashed-*, 30일 보관) 및 앱 휴지통 폴더 수집   ← 가장 가능성 높음
   - MediaStore 레코드·고아 썸네일로 삭제 사실/파일명/시각 확인
   - 외장 microSD 카드가 있으면 카드 리더로 PC 에 연결해 비할당 영역 카빙(삭제 영상 복구)
   - 삼성 클라우드/Google 포토 휴지통은 웹에서 별도 확인
"""


class ConsoleProgress:
    """CLI 용 진행 표시."""

    def __init__(self, quiet: bool = False):
        self.quiet = quiet
        self._last = 0.0

    def log(self, msg: str) -> None:
        if not self.quiet:
            print(msg, flush=True)

    def progress(self, done: int, total: int, msg: str = "") -> None:
        if self.quiet:
            return
        now = time.time()
        if now - self._last < 0.2 and done < total:
            return
        self._last = now
        if total:
            pct = done * 100 // total
            print(f"\r  {msg} {pct:3d}% ({done:,}/{total:,})", end="", flush=True)
            if done >= total:
                print()
        else:
            print(f"\r  {msg} {done:,}", end="", flush=True)

    def cancelled(self) -> bool:
        return False


# ------------------------------------------------------------------ device
def connect(adb_path: Optional[str] = None, serial: Optional[str] = None) -> tuple[Adb, Device]:
    adb = Adb(adb_path)
    devices = adb.devices()
    if not devices:
        raise AdbError("연결된 Android 기기가 없습니다. USB 케이블 연결과 'USB 디버깅' 설정을 확인하세요.\n" + SAMSUNG_GUIDE)
    if serial:
        match = [d for d in devices if d.serial == serial]
        if not match:
            raise AdbError(f"시리얼 {serial} 기기를 찾을 수 없습니다. 연결됨: {[d.serial for d in devices]}")
        dev = match[0]
    else:
        usable = [d for d in devices if d.usable]
        if not usable:
            raise AdbError("기기가 인식되었지만 사용할 수 없는 상태입니다:\n  "
                           + "\n  ".join(d.describe() for d in devices)
                           + "\n휴대폰 화면에서 'USB 디버깅 허용' 을 눌러주세요.")
        if len(usable) > 1:
            raise AdbError("기기가 2대 이상 연결되어 있습니다. --device 로 시리얼을 지정하세요:\n  "
                           + "\n  ".join(d.describe() for d in usable))
        dev = usable[0]
    if not dev.usable:
        raise AdbError(f"기기 상태가 '{dev.state}' 입니다. 휴대폰에서 USB 디버깅을 허용하세요.")
    adb.serial = dev.serial
    return adb, dev


def record_device(case: Case, adb: Adb, dev: Device, prog=None) -> dict[str, Any]:
    info = adb.device_info()
    info["adb_model"] = dev.model
    info["adb_product"] = dev.product
    case.add_device(info)
    if prog:
        prog.log(f"기기: {info.get('manufacturer')} {info.get('model')} (Android {info.get('android_version')}, "
                 f"루트: {info.get('root')}, 암호화: {info.get('crypto_state')}/{info.get('crypto_type')})")
        prog.log("  " + info.get("encryption_note", ""))
    return info


# ----------------------------------------------------------------- logical
def run_logical(case: Case, adb: Adb, copy: bool = True, copy_thumbnails: bool = False, prog=None,
                roots: Optional[list[str]] = None) -> tuple[list[Item], set[str]]:
    prog = prog or ConsoleProgress()
    backend = AdbBackend(adb, roots)
    prog.log(f"논리 수집 시작: 저장소 {backend.roots}")
    case.add_source("android_logical", f"{backend.label} roots={backend.roots}")
    scanner = LogicalScanner(backend, case, progress=lambda m, d, t: prog.progress(d, t, m), cancel=prog.cancelled)
    findings = scanner.scan()
    by_cat: dict[str, int] = {}
    for f in findings:
        by_cat[f.category] = by_cat.get(f.category, 0) + 1
    prog.log(f"삭제 흔적 후보 {len(findings)}개: {by_cat} (영상 아닌 항목 {scanner.skipped_non_video}개 제외)")
    items = scanner.collect(findings, copy=copy, copy_thumbnails=copy_thumbnails)
    prog.log(f"논리 수집 완료: {len(items)}개 항목 기록")
    return items, scanner.all_paths


def run_mediastore(case: Case, adb: Adb, existing_paths: set[str], prog=None) -> dict[str, Any]:
    from .mediastore import analyze_live

    prog = prog or ConsoleProgress()
    summary = analyze_live(adb, case, existing_paths, all_paths=existing_paths, progress=prog.log)
    prog.log(f"MediaStore 분석: 레코드 {summary.get('rows', 0)}개, 휴지통 {summary.get('trashed', 0)}개, "
             f"파일 없는 레코드 {summary.get('missing', 0)}개, 고아 썸네일 {summary.get('orphan_thumbs', 0)}개")
    return summary


def run_root_db(case: Case, adb: Adb, existing_paths: Optional[set[str]] = None, prog=None) -> Optional[dict[str, Any]]:
    from .mediastore import analyze_db, pull_db

    prog = prog or ConsoleProgress()
    if adb.detect_root() == "none":
        prog.log("루트 권한 없음 → MediaStore DB 직접 추출은 건너뜁니다(정상).")
        return None
    files = pull_db(adb, case, progress=prog.log)
    db = next((f for f in files if f.endswith("external.db")), None)
    if not db:
        return None
    summary = analyze_db(db, case, source_label=f"android:{adb.serial}:external.db", existing_paths=existing_paths)
    prog.log(f"external.db 분석: {summary}")
    return summary


# ----------------------------------------------------------------- imaging
def run_image(case: Case, adb: Adb, partition: str, prog=None, name: Optional[str] = None) -> str:
    prog = prog or ConsoleProgress()
    if adb.detect_root() == "none":
        raise AdbError("파티션 덤프에는 루트 권한이 필요합니다. (삼성: 루팅 시 데이터가 초기화되므로 권장하지 않음)\n"
                       "대안: microSD 카드를 카드 리더로 PC 에 연결한 뒤 '카빙' 기능으로 직접 스캔하세요.")
    parts = {p.name: p for p in adb.list_partitions()}
    if partition in parts:
        p = parts[partition]
        dev, size = p.path, p.size
    else:
        dev, size = partition, None
    size = adb.block_size(dev) or size
    out = case.path("images", (name or os.path.basename(dev).replace(":", "_")) + ".img")
    prog.log(f"블록 장치 덤프: {dev} → {out} ({(size or 0) / 1024 ** 3:.2f} GB)")
    case.log(f"이미징 시작: {dev} size={size}")
    res = adb.dump_block_device(dev, out, size=size, progress=lambda d, t, _: prog.progress(d, t, "덤프"),
                                cancel=prog.cancelled)
    with open(out + ".sha256", "w", encoding="utf-8") as fh:
        fh.write(f"{res['sha256']}  {os.path.basename(out)}\n")
    status = "complete" if (size is None or res["bytes"] == size) and not prog.cancelled() else "partial"
    notes = [f"기대 크기 {size}, 실제 {res['bytes']}"] if size and res["bytes"] != size else []
    if res.get("stderr"):
        notes.append(f"stderr: {res['stderr'][:200]}")
    case.new_item(category="image", source=f"android:{adb.serial}", origin=dev, name=os.path.basename(out),
                  size=res["bytes"], status=status, format="raw", output_path=out, sha256=res["sha256"],
                  md5=res["md5"], notes=notes)
    case.add_source("android_image", dev, image=os.path.relpath(out, case.root), sha256=res["sha256"], bytes=res["bytes"])
    prog.log(f"덤프 완료: {res['bytes']:,} bytes, SHA-256 {res['sha256']}")
    return out


# ----------------------------------------------------------------- carving
def run_carve(case: Case, source_path: str, formats: Optional[list[str]] = None, thorough: bool = False,
              ctx: Optional[ParseContext] = None, verify: bool = False, thumbnails: bool = False,
              prog=None) -> list[Item]:
    prog = prog or ConsoleProgress()
    out_dir = case.path("carved", os.path.splitext(os.path.basename(source_path))[0].replace(":", "_")
                        .replace("\\", "_").replace("/", "_") or "source")
    case.add_source("carve", source_path, output=os.path.relpath(out_dir, case.root), formats=formats or "all",
                    thorough=thorough)
    prog.log(f"카빙 시작: {source_path} → {out_dir}")
    cands, files = carve(source_path, out_dir, formats=formats, thorough=thorough, ctx=ctx,
                         progress=lambda d, t, n: prog.progress(d, t, f"스캔 (발견 {n})"),
                         extract_progress=lambda d, t, n: prog.progress(d, t, f"추출 ({n}개 저장)"),
                         cancel=prog.cancelled)
    prog.log(f"후보 {len(cands)}개, 추출 {len(files)}개")
    items: list[Item] = []
    for rf in files:
        items.append(_record_carved(case, source_path, rf))
    if verify or thumbnails:
        run_verify(case, items, thumbnails=thumbnails, prog=prog)
    return items


def _record_carved(case: Case, source_path: str, rf: RecoveredFile) -> Item:
    meta = dict(rf.parsed.metadata)
    meta["confidence"] = rf.parsed.confidence
    notes = list(rf.parsed.notes)
    if rf.nested:
        notes.append("다른 파일 범위 내부에서 검출됨(중첩)")
    return case.new_item(category="carved", source=source_path, origin=f"offset 0x{rf.offset:X} ({rf.offset:,})",
                         name=os.path.basename(rf.path), size=rf.length, status=rf.parsed.status,
                         format=rf.parsed.format, output_path=rf.path, sha256=rf.sha256, md5=rf.md5,
                         metadata=meta, notes=notes)


def run_verify(case: Case, items: Optional[list[Item]] = None, thumbnails: bool = True, prog=None) -> int:
    """ffprobe 로 재생 가능 여부를 검증하고(선택) 썸네일을 만든다. ffmpeg 가 없으면 건너뛴다."""
    prog = prog or ConsoleProgress()
    ffprobe, ffmpeg = find_ffprobe(), find_ffmpeg()
    if not ffprobe and not ffmpeg:
        prog.log("ffmpeg/ffprobe 를 찾을 수 없어 재생 검증·썸네일을 건너뜁니다(선택 기능).")
        return 0
    targets = case.items if items is None else [next(i for i in case.items if i["id"] == it.id) for it in items]
    targets = [t for t in targets if t.get("output_path") and t.get("category") not in ("image", "database")]
    done = 0
    for n, it in enumerate(targets, 1):
        if prog.cancelled():
            break
        path = it["output_path"]
        if not os.path.isabs(path):
            path = case.path(path)
        if not os.path.exists(path):
            continue
        prog.progress(n, len(targets), "검증")
        meta = it.setdefault("metadata", {})
        if ffprobe:
            res = probe_video(path, ffprobe)
            meta["playable"] = res.get("playable")
            if res.get("error"):
                meta["probe_error"] = res["error"]
            if res.get("duration_sec") and not meta.get("duration_sec"):
                meta["duration_sec"] = round(res["duration_sec"], 3)
        if thumbnails and ffmpeg and meta.get("playable") is not False:
            thumb = case.path("thumbnails", f"item_{it['id']:05d}.jpg")
            if make_thumbnail(path, thumb, ffmpeg):
                meta["thumbnail"] = os.path.relpath(thumb, case.root).replace("\\", "/")
        done += 1
    case.save()
    case.log(f"재생 검증/썸네일: {done}개 처리")
    return done


# ------------------------------------------------------------- local folder
def run_scan_folder(case: Case, folder: str, copy: bool = True, copy_thumbnails: bool = False, prog=None) -> list[Item]:
    prog = prog or ConsoleProgress()
    backend = LocalBackend(folder)
    case.add_source("folder", backend.root)
    scanner = LogicalScanner(backend, case, progress=lambda m, d, t: prog.progress(d, t, m), cancel=prog.cancelled)
    findings = scanner.scan()
    prog.log(f"삭제 흔적 후보 {len(findings)}개")
    items = scanner.collect(findings, copy=copy, copy_thumbnails=copy_thumbnails)
    prog.log(f"수집 완료: {len(items)}개")
    return items


def run_ios(case: Case, backup_path: str, copy: bool = True, include_hidden: bool = False, prog=None) -> dict[str, Any]:
    from .ios_backup import IosBackup

    prog = prog or ConsoleProgress()
    b = IosBackup(backup_path)
    try:
        prog.log(f"iOS 백업: {b.info.get('device_name')} iOS {b.info.get('ios_version')}")
        return b.scan_photos(case, copy=copy, include_hidden=include_hidden, progress=prog.log, cancel=prog.cancelled)
    finally:
        b.close()


# -------------------------------------------------------------------- auto
def run_auto(case: Case, adb_path: Optional[str] = None, serial: Optional[str] = None, copy: bool = True,
             copy_thumbnails: bool = False, verify: bool = False, prog=None) -> dict[str, Any]:
    """USB 로 연결된 Android 휴대폰에 대해 루트 없이 가능한 모든 수집을 순서대로 수행한다."""
    prog = prog or ConsoleProgress()
    adb, dev = connect(adb_path, serial)
    prog.log(f"연결된 기기: {dev.describe()}")
    info = record_device(case, adb, dev, prog)
    items, paths = run_logical(case, adb, copy=copy, copy_thumbnails=copy_thumbnails, prog=prog)
    ms = run_mediastore(case, adb, paths, prog)
    db = None
    try:
        db = run_root_db(case, adb, paths, prog)
    except AdbError as exc:
        prog.log(f"루트 DB 분석 건너뜀: {exc}")
    if verify:
        run_verify(case, items, thumbnails=True, prog=prog)
    reports = write_reports(case)
    prog.log(f"보고서: {reports['html']}")
    return {"device": info, "logical_items": len(items), "mediastore": ms, "db": db, "reports": reports}
