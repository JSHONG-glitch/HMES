"""명령줄 인터페이스."""
from __future__ import annotations

import argparse
import os
import sys
from typing import Optional

from . import __version__
from .adb import Adb, AdbError, find_adb
from .case import Case
from .formats import FORMAT_LABELS, ParseContext
from .report import write_reports
from .workflow import (SAMSUNG_GUIDE, ConsoleProgress, connect, record_device, run_auto, run_carve, run_image,
                       run_ios, run_logical, run_mediastore, run_root_db, run_scan_folder, run_verify)


def _case(args) -> Case:
    return Case(args.case, examiner=getattr(args, "examiner", None), title=getattr(args, "title", None))


def _add_case_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--case", required=True, help="사건 폴더(산출물 저장 위치, 없으면 생성)")
    p.add_argument("--examiner", help="조사자 이름")
    p.add_argument("--title", help="사건 제목")


def _add_adb_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--adb", help="adb 실행 파일 경로(미지정 시 자동 탐색)")
    p.add_argument("--device", help="기기 시리얼(여러 대 연결 시)")


def cmd_gui(args) -> int:
    from .gui import main as gui_main

    return gui_main()


def cmd_devices(args) -> int:
    adb = Adb(args.adb)
    print(f"adb: {adb.path} ({adb.version()})")
    devs = adb.devices()
    if not devs:
        print("연결된 기기가 없습니다.\n" + SAMSUNG_GUIDE)
        return 1
    for d in devs:
        print("  " + d.describe())
    return 0


def cmd_info(args) -> int:
    adb, dev = connect(args.adb, args.device)
    info = adb.device_info()
    for k, v in info.items():
        print(f"{k:18}: {v}")
    return 0


def cmd_partitions(args) -> int:
    adb, dev = connect(args.adb, args.device)
    root = adb.detect_root()
    print(f"루트: {root}")
    for p in adb.list_partitions():
        size = f"{p.size / 1024 ** 3:8.2f} GB" if p.size else "      ? GB"
        print(f"  {p.name:24} {p.path:40} {size}  {p.mountpoint:20} {p.fstype:6} {p.note}")
    return 0


def cmd_logical(args) -> int:
    case = _case(args)
    prog = ConsoleProgress()
    adb, dev = connect(args.adb, args.device)
    record_device(case, adb, dev, prog)
    items, paths = run_logical(case, adb, copy=not args.no_copy, copy_thumbnails=args.thumbnails, prog=prog,
                               roots=args.roots)
    if not args.no_mediastore:
        run_mediastore(case, adb, paths, prog)
        try:
            run_root_db(case, adb, paths, prog)
        except AdbError as exc:
            prog.log(f"루트 DB 분석 건너뜀: {exc}")
    if args.verify:
        run_verify(case, items, thumbnails=True, prog=prog)
    r = write_reports(case)
    print(f"보고서: {r['html']}")
    return 0


def cmd_auto(args) -> int:
    case = _case(args)
    res = run_auto(case, args.adb, args.device, copy=not args.no_copy, copy_thumbnails=args.thumbnails,
                   verify=args.verify)
    print(f"완료. 항목 {len(case.items)}개, 보고서: {res['reports']['html']}")
    return 0


def cmd_image(args) -> int:
    case = _case(args)
    prog = ConsoleProgress()
    adb, dev = connect(args.adb, args.device)
    record_device(case, adb, dev, prog)
    out = run_image(case, adb, args.partition, prog, name=args.name)
    if args.carve:
        run_carve(case, out, formats=args.formats, thorough=args.thorough, verify=args.verify,
                  thumbnails=args.verify, prog=prog)
    r = write_reports(case)
    print(f"보고서: {r['html']}")
    return 0


def _ctx(args) -> ParseContext:
    return ParseContext(include_images=args.include_images, include_audio=args.include_audio,
                        max_size=int(args.max_size * 1024 ** 3), min_size=args.min_size)


def cmd_carve(args) -> int:
    case = _case(args)
    prog = ConsoleProgress()
    items = run_carve(case, args.source, formats=args.formats, thorough=args.thorough, ctx=_ctx(args),
                      verify=args.verify, thumbnails=args.verify, prog=prog)
    complete = sum(1 for i in items if i.status == "complete")
    print(f"복구 파일 {len(items)}개 (완전 {complete}, 부분 {len(items) - complete})")
    r = write_reports(case)
    print(f"보고서: {r['html']}")
    return 0


def cmd_scan_folder(args) -> int:
    case = _case(args)
    prog = ConsoleProgress()
    items = run_scan_folder(case, args.folder, copy=not args.no_copy, copy_thumbnails=args.thumbnails, prog=prog)
    if args.verify:
        run_verify(case, items, thumbnails=True, prog=prog)
    r = write_reports(case)
    print(f"보고서: {r['html']}")
    return 0


def cmd_ios_backup(args) -> int:
    from .ios_backup import list_backups

    if args.list or not args.backup:
        backups = list_backups([args.backup] if args.backup else None)
        if not backups:
            print("iTunes/Finder 백업을 찾지 못했습니다. 백업 폴더 경로를 직접 지정하세요.")
            return 1
        for b in backups:
            enc = "암호화됨(지원 안 함)" if b["encrypted"] else "비암호화"
            print(f"  {b['path']}\n     {b['device_name']} iOS {b['ios_version']} {b['product_type']} 마지막 백업 {b['last_backup']} [{enc}]")
        if args.list or not args.backup:
            return 0
    case = _case(args)
    prog = ConsoleProgress()
    summary = run_ios(case, args.backup, copy=not args.no_copy, include_hidden=args.include_hidden, prog=prog)
    print(summary)
    r = write_reports(case)
    print(f"보고서: {r['html']}")
    return 0


def cmd_mediastore_db(args) -> int:
    from .mediastore import analyze_db

    case = _case(args)
    case.add_source("mediastore_db_file", os.path.abspath(args.db))
    print(analyze_db(args.db, case, source_label=os.path.basename(args.db)))
    r = write_reports(case)
    print(f"보고서: {r['html']}")
    return 0


def cmd_disks(args) -> int:
    from .disks import describe, list_disks

    disks = list_disks()
    if not disks:
        print("디스크 목록을 가져오지 못했습니다(관리자 권한 필요할 수 있음).")
        return 1
    for d in disks:
        print("  " + describe(d))
    print("\n카빙: pvf carve <경로> --case <사건폴더>   (Windows 물리 디스크는 관리자 권한으로 실행)")
    return 0


def cmd_report(args) -> int:
    case = _case(args)
    if args.verify:
        run_verify(case, None, thumbnails=True, prog=ConsoleProgress())
    r = write_reports(case)
    print(f"보고서: {r['html']}\n항목 {len(case.items)}개: {case.stats()}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="pvf", description="휴대폰 삭제 영상 포렌식 도구 (Phone Video Forensics)")
    p.add_argument("--version", action="version", version=f"pvf {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("gui", help="그래픽 화면 실행")
    s.set_defaults(func=cmd_gui)

    s = sub.add_parser("devices", help="USB 로 연결된 Android 기기 목록")
    s.add_argument("--adb")
    s.set_defaults(func=cmd_devices)

    s = sub.add_parser("info", help="기기 정보(모델, Android 버전, 루트, 암호화 상태)")
    _add_adb_args(s)
    s.set_defaults(func=cmd_info)

    s = sub.add_parser("partitions", help="블록 장치/파티션 목록(루트 있으면 이름 포함)")
    _add_adb_args(s)
    s.set_defaults(func=cmd_partitions)

    s = sub.add_parser("auto", help="[권장] 연결된 휴대폰에 대해 루트 없이 가능한 수집·분석을 모두 수행")
    _add_case_args(s)
    _add_adb_args(s)
    s.add_argument("--no-copy", action="store_true", help="파일을 복사하지 않고 목록만 기록")
    s.add_argument("--thumbnails", action="store_true", help="썸네일 캐시 파일도 복사")
    s.add_argument("--verify", action="store_true", help="ffprobe 재생 검증 + 썸네일 생성(ffmpeg 필요)")
    s.set_defaults(func=cmd_auto)

    s = sub.add_parser("logical", help="휴지통/앱 휴지통/썸네일 등 삭제 흔적 논리 수집")
    _add_case_args(s)
    _add_adb_args(s)
    s.add_argument("--roots", nargs="*", help="스캔할 저장소 경로(기본: 내부 저장소 + SD카드)")
    s.add_argument("--no-copy", action="store_true")
    s.add_argument("--thumbnails", action="store_true")
    s.add_argument("--no-mediastore", action="store_true", help="MediaStore 분석 생략")
    s.add_argument("--verify", action="store_true")
    s.set_defaults(func=cmd_logical)

    s = sub.add_parser("image", help="(루트 필요) 파티션/블록 장치를 이미지 파일로 덤프")
    _add_case_args(s)
    _add_adb_args(s)
    s.add_argument("--partition", required=True, help="파티션 이름(userdata 등) 또는 /dev/block/... 경로")
    s.add_argument("--name", help="이미지 파일 이름")
    s.add_argument("--carve", action="store_true", help="덤프 후 바로 카빙")
    s.add_argument("--formats", type=lambda v: v.split(","))
    s.add_argument("--thorough", action="store_true")
    s.add_argument("--verify", action="store_true")
    s.set_defaults(func=cmd_image)

    s = sub.add_parser("carve", help="이미지 파일/물리 디스크(SD카드)에서 삭제 영상 카빙")
    s.add_argument("source", help=r"이미지 파일(.img/.dd/.bin) 또는 장치(\\.\PhysicalDrive2, \\.\E:, /dev/sdb)")
    _add_case_args(s)
    s.add_argument("--formats", type=lambda v: v.split(","),
                   help="쉼표 구분: " + ", ".join(f"{k}({v})" for k, v in FORMAT_LABELS.items()))
    s.add_argument("--thorough", action="store_true", help="완전한 파일 내부까지 모두 스캔(느림, 중첩 파일 검출)")
    s.add_argument("--max-size", type=float, default=2.0, help="길이를 알 수 없는 파일의 상한(GB, 기본 2)")
    s.add_argument("--min-size", type=int, default=4096, help="이보다 작은 후보 무시(바이트)")
    s.add_argument("--include-images", action="store_true", help="HEIC 등 이미지 컨테이너도 포함")
    s.add_argument("--include-audio", action="store_true", help="M4A 등 오디오 전용 파일도 포함")
    s.add_argument("--verify", action="store_true", help="ffprobe 재생 검증 + 썸네일(ffmpeg 필요)")
    s.set_defaults(func=cmd_carve)

    s = sub.add_parser("scan-folder", help="PC 에 마운트된 폴더(SD카드 드라이브, 백업 폴더)에서 삭제 흔적 수집")
    s.add_argument("folder")
    _add_case_args(s)
    s.add_argument("--no-copy", action="store_true")
    s.add_argument("--thumbnails", action="store_true")
    s.add_argument("--verify", action="store_true")
    s.set_defaults(func=cmd_scan_folder)

    s = sub.add_parser("ios-backup", help="iTunes/Finder 백업에서 '최근 삭제된 항목' 영상 추출")
    s.add_argument("backup", nargs="?", help="백업 폴더(UDID 폴더). 생략 시 목록 표시")
    s.add_argument("--case")
    s.add_argument("--examiner")
    s.add_argument("--title")
    s.add_argument("--list", action="store_true")
    s.add_argument("--no-copy", action="store_true")
    s.add_argument("--include-hidden", action="store_true")
    s.set_defaults(func=cmd_ios_backup)

    s = sub.add_parser("mediastore-db", help="추출된 external.db 오프라인 분석")
    s.add_argument("db")
    _add_case_args(s)
    s.set_defaults(func=cmd_mediastore_db)

    s = sub.add_parser("disks", help="PC 의 물리 디스크/볼륨 목록(SD카드 리더 확인)")
    s.set_defaults(func=cmd_disks)

    s = sub.add_parser("report", help="사건 폴더의 보고서(HTML/CSV/JSON) 재생성")
    _add_case_args(s)
    s.add_argument("--verify", action="store_true")
    s.set_defaults(func=cmd_report)
    return p


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.cmd == "ios-backup" and args.backup and not args.list and not args.case:
        parser.error("ios-backup 분석에는 --case 가 필요합니다.")
    try:
        return args.func(args) or 0
    except AdbError as exc:
        print(f"[ADB 오류] {exc}", file=sys.stderr)
        return 2
    except (FileNotFoundError, ValueError, PermissionError) as exc:
        print(f"[오류] {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\n중단됨", file=sys.stderr)
        return 130
