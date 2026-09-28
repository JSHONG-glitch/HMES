"""논리 수집: 휴지통(.trashed-*)·앱 휴지통·LOST.DIR·썸네일 등 삭제 흔적을 파일시스템 수준에서 찾는다.

ADB(USB 연결 휴대폰) 또는 로컬 폴더(마운트된 SD카드/MTP 마운트) 를 백엔드로 사용한다.
"""
from __future__ import annotations

import os
import re
import shutil
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable, Optional

from .adb import Adb
from .case import Case, Item, hash_file, safe_name
from .formats import ALL_PARSERS, ParseContext
from .sources import Reader, Source

VIDEO_EXTS = {
    "mp4", "m4v", "mov", "3gp", "3g2", "mkv", "webm", "avi", "flv", "wmv", "asf", "ts", "mts", "m2ts",
    "mpg", "mpeg", "vob", "f4v", "rm", "rmvb", "divx", "mp4v", "qt",
}
IMAGE_EXTS = {"jpg", "jpeg", "png", "gif", "heic", "heif", "webp", "bmp", "dng", "raw"}
TRASHED_RE = re.compile(r"^\.trashed-(\d+)-(.+)$")
PENDING_RE = re.compile(r"^\.pending-(\d+)-(.+)$")
TRASH_DIR_RE = re.compile(
    r"(?i)^(\.?trash(?:bin|can|es)?|\.?recycle(?:bin|_bin|d)?|\$recycle\.bin|\.mitrash|\.trashbin|"
    r"recycle|\.deleted|deleted|\.cloud_trash|\.recently_deleted|recently deleted|\.tmp_trash)$")
LOST_DIR_RE = re.compile(r"(?i)^(lost\.dir|found\.\d{3}|lost\+found)$")
THUMB_DIR_RE = re.compile(r"(?i)^(\.thumbnails?|\.thumb|\.face|\.videothumbnails)$")
# 잘 알려진 제조사/앱 휴지통 경로 조각(대소문자 무시). 위 정규식으로 잡히지 않는 것만 보강.
KNOWN_TRASH_FRAGMENTS = [
    "android/data/com.sec.android.gallery3d/files/.trash",
    "android/data/com.sec.android.app.myfiles/files/.trash",
    "miui/gallery/cloud/.trashbin",
    "pictures/.gallery2/recycle",
    ".photoshare/recycle",
    "android/data/com.google.android.apps.photos/files/.trash",
    "android/data/com.coloros.gallery3d/files/.recyclebin",
    "android/data/com.vivo.gallery/files/.trash",
    "dcim/.recyclebin",
    ".lgrecyclebin",
]

ProgressFn = Callable[[str, int, int], None]  # (message, done, total)


def sniff_video(head: bytes) -> Optional[str]:
    """파일 앞부분 바이트로 영상 컨테이너를 판별한다."""
    if len(head) >= 12 and head[4:8] == b"ftyp":
        brand = head[8:12]
        if brand in (b"heic", b"heix", b"mif1", b"msf1", b"avif", b"heif"):
            return None
        if brand == b"qt  ":
            return "mov"
        if brand.startswith(b"3gp") or brand.startswith(b"3g2"):
            return "3gp"
        return "mp4"
    if head[:4] == b"RIFF" and head[8:12] == b"AVI ":
        return "avi"
    if head[:4] == b"\x1a\x45\xdf\xa3":
        return "mkv"
    if head[:4] == b"FLV\x01":
        return "flv"
    if head[:16] == bytes.fromhex("3026b2758e66cf11a6d900aa0062ce6c"):
        return "wmv"
    if len(head) >= 4 and head[:4] == b"\x00\x00\x01\xba":
        return "mpg"
    if len(head) >= 189 and head[0] == 0x47 and head[188] == 0x47:
        return "ts"
    return None


def ext_of(name: str) -> str:
    return name.rsplit(".", 1)[-1].lower() if "." in name else ""


@dataclass
class Finding:
    path: str
    name: str
    category: str
    reason: str
    size: int = 0
    mtime: Optional[int] = None
    original_name: Optional[str] = None
    expires: Optional[int] = None
    is_video: Optional[bool] = None      # None = 확인 필요(확장자 불명)
    sniffed: Optional[str] = None
    extra: dict = field(default_factory=dict)


def classify(path: str, name: str, nomedia_dirs: set[str]) -> Optional[tuple[str, str, Optional[str], Optional[int]]]:
    """(category, reason, original_name, expires) 또는 None(관심 없음)."""
    norm = path.replace("\\", "/")
    parts = norm.split("/")
    dirs = parts[:-1]
    lower = norm.lower()
    m = TRASHED_RE.match(name)
    if m:
        return "trashed", "MediaStore 휴지통 파일(.trashed-<만료시각>-<원본명>)", m.group(2), int(m.group(1))
    m = PENDING_RE.match(name)
    if m:
        return "pending", "저장 미완료 파일(.pending-<시각>-<원본명>)", m.group(2), int(m.group(1))
    for d in dirs:
        if LOST_DIR_RE.match(d):
            return "lost_dir", f"파일시스템 복구 폴더({d})의 파일", None, None
    for frag in KNOWN_TRASH_FRAGMENTS:
        if frag in lower:
            return "recycle_bin", f"앱 휴지통 경로({frag})", None, None
    for d in dirs:
        if TRASH_DIR_RE.match(d):
            return "recycle_bin", f"휴지통 폴더({d})의 파일", None, None
    for d in dirs:
        if THUMB_DIR_RE.match(d):
            return "thumbnail", f"썸네일 캐시 폴더({d})", None, None
    parent = "/".join(dirs)
    if any(d.startswith(".") for d in dirs if d) and ext_of(name) in VIDEO_EXTS:
        return "hidden_video", "숨김 폴더(.으로 시작) 안의 영상", None, None
    if parent in nomedia_dirs and ext_of(name) in VIDEO_EXTS:
        return "hidden_video", ".nomedia 로 갤러리에서 숨겨진 영상", None, None
    return None


class LocalBackend:
    """PC에 마운트된 폴더(SD카드 드라이브, 복사본 폴더 등)."""

    def __init__(self, root: str):
        self.root = os.path.abspath(root)
        self.label = f"folder:{self.root}"
        self.roots = [self.root]

    def list_files(self, progress: Optional[ProgressFn] = None) -> list[str]:
        out: list[str] = []
        for dirpath, dirnames, filenames in os.walk(self.root):
            for fn in filenames:
                out.append(os.path.join(dirpath, fn))
            if progress and len(out) % 5000 == 0:
                progress(f"파일 목록 수집 중... {len(out)}", 0, 0)
        return out

    def stat_many(self, paths: list[str]) -> dict[str, tuple[int, int]]:
        res: dict[str, tuple[int, int]] = {}
        for p in paths:
            try:
                st = os.stat(p)
                res[p] = (st.st_size, int(st.st_mtime))
            except OSError:
                pass
        return res

    def head(self, path: str, n: int = 64) -> bytes:
        try:
            with open(path, "rb") as fh:
                return fh.read(n)
        except OSError:
            return b""

    def copy(self, path: str, dest: str) -> bool:
        try:
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            shutil.copy2(path, dest)
            return True
        except OSError:
            return False

    def relative(self, path: str) -> str:
        return os.path.relpath(path, self.root)


class AdbBackend:
    """USB 로 연결된 Android 기기(ADB)."""

    def __init__(self, adb: Adb, roots: Optional[list[str]] = None):
        self.adb = adb
        self.roots = roots or adb.storage_roots() or ["/sdcard"]
        self.label = f"android:{adb.serial or 'device'}"

    def list_files(self, progress: Optional[ProgressFn] = None) -> list[str]:
        out: list[str] = []
        for r in self.roots:
            if progress:
                progress(f"{r} 파일 목록 수집 중...", 0, 0)
            out.extend(self.adb.find_files(r))
        return out

    def stat_many(self, paths: list[str]) -> dict[str, tuple[int, int]]:
        return self.adb.stat_many(paths)

    def head(self, path: str, n: int = 64) -> bytes:
        return self.adb.head_bytes(path, n)

    def copy(self, path: str, dest: str) -> bool:
        return self.adb.pull(path, dest)

    def relative(self, path: str) -> str:
        for r in self.roots:
            if path.startswith(r + "/"):
                return path[len(r) + 1:]
        return path.lstrip("/")


class LogicalScanner:
    def __init__(self, backend, case: Optional[Case] = None, progress: Optional[ProgressFn] = None,
                 cancel: Optional[Callable[[], bool]] = None):
        self.backend = backend
        self.case = case
        self.progress = progress or (lambda m, d, t: None)
        self.cancel = cancel or (lambda: False)
        self.all_paths: set[str] = set()
        self.skipped_non_video = 0

    def scan(self) -> list[Finding]:
        files = self.backend.list_files(self.progress)
        self.all_paths = set(files)
        nomedia_dirs = {os.path.dirname(p).replace("\\", "/") for p in files
                        if os.path.basename(p) == ".nomedia"}
        findings: list[Finding] = []
        for p in files:
            name = os.path.basename(p)
            c = classify(p, name, nomedia_dirs)
            if not c:
                continue
            cat, reason, orig, expires = c
            f = Finding(path=p, name=name, category=cat, reason=reason, original_name=orig, expires=expires)
            ext = ext_of(orig or name)
            if cat == "thumbnail":
                f.is_video = False
            elif ext in VIDEO_EXTS:
                f.is_video = True
            elif ext in IMAGE_EXTS:
                f.is_video = False
            else:
                f.is_video = None
            findings.append(f)
        self.progress(f"후보 {len(findings)}개 분류, 상세 정보 조회 중...", 0, 0)
        # 확장자로 판별되지 않은 파일은 매직 바이트 확인
        unknown = [f for f in findings if f.is_video is None]
        for i, f in enumerate(unknown):
            if self.cancel():
                break
            f.sniffed = sniff_video(self.backend.head(f.path, 256))
            f.is_video = f.sniffed is not None
            self.progress(f"매직 바이트 확인 {i + 1}/{len(unknown)}", i + 1, len(unknown))
        result = [f for f in findings if f.is_video or f.category == "thumbnail"]
        self.skipped_non_video = sum(1 for f in findings if f.is_video is False and f.category != "thumbnail")
        stats = self.backend.stat_many([f.path for f in result])
        for f in result:
            if f.path in stats:
                f.size, f.mtime = stats[f.path]
        return result

    def collect(self, findings: list[Finding], copy: bool = True, copy_thumbnails: bool = False) -> list[Item]:
        assert self.case is not None, "case 가 필요합니다"
        items: list[Item] = []
        out_root = self.case.path("logical")
        total = len(findings)
        thumbs_listed = 0
        for i, f in enumerate(findings, 1):
            if self.cancel():
                break
            self.progress(f"수집 {i}/{total}: {f.name}", i, total)
            mtime_iso = datetime.fromtimestamp(f.mtime, tz=timezone.utc).astimezone().isoformat(timespec="seconds") \
                if f.mtime else None
            meta: dict = {"reason": f.reason}
            notes: list[str] = []
            if f.expires:
                exp = datetime.fromtimestamp(f.expires, tz=timezone.utc).astimezone()
                meta["expires"] = exp.isoformat(timespec="seconds")
                notes.append(f"{'만료(영구삭제) 예정' if f.category == 'trashed' else '기록 시각'}: {exp:%Y-%m-%d %H:%M}")
            if f.category == "thumbnail" and not copy_thumbnails:
                thumbs_listed += 1
                continue
            output = None
            sha = md5 = None
            status = "listed"
            fmt = f.sniffed or ext_of(f.original_name or f.name)
            if copy:
                rel = self.backend.relative(f.path)
                dest = os.path.join(out_root, *[safe_name(x) for x in rel.replace("\\", "/").split("/") if x])
                if f.original_name and f.category in ("trashed", "pending"):
                    dest = os.path.join(os.path.dirname(dest), safe_name(f.original_name))
                    notes.append(f"원본 파일명으로 복원 저장(휴지통 이름: {f.name})")
                base, ext = os.path.splitext(dest)
                n = 1
                while os.path.exists(dest):
                    dest = f"{base}_{n}{ext}"
                    n += 1
                if self.backend.copy(f.path, dest):
                    output = dest
                    status = "copied"
                    sha, md5 = hash_file(dest)
                    if f.mtime:
                        try:
                            os.utime(dest, (f.mtime, f.mtime))
                        except OSError:
                            pass
                    meta.update(self._parse_metadata(dest))
                    if f.size and os.path.getsize(dest) != f.size:
                        notes.append(f"크기 불일치: 원본 {f.size} / 복사본 {os.path.getsize(dest)}")
                else:
                    status = "missing"
                    notes.append("복사 실패(권한 또는 접근 불가)")
            item = self.case.new_item(
                category=f.category, source=self.backend.label, origin=f.path,
                name=f.original_name or f.name, size=f.size, status=status, format=fmt,
                output_path=output, sha256=sha, md5=md5, mtime=mtime_iso, metadata=meta, notes=notes,
            )
            items.append(item)
        self.case.log(f"논리 수집 완료[{self.backend.label}]: 항목 {len(items)}개, 썸네일 목록 {thumbs_listed}개, "
                      f"영상 아닌 항목 제외 {self.skipped_non_video}개")
        return items

    @staticmethod
    def _parse_metadata(path: str) -> dict:
        try:
            with Source.open(path) as src:
                head = src.read_at(0, 64)
                kind = sniff_video(head)
                key = {"mov": "mp4", "3gp": "mp4", "mp4": "mp4", "avi": "avi", "mkv": "mkv", "flv": "flv",
                       "wmv": "wmv"}.get(kind or "")
                if not key:
                    return {}
                parsed = ALL_PARSERS[key].parse(Reader(src, 0), ParseContext(include_audio=True, include_images=True))
                if not parsed:
                    return {}
                meta = dict(parsed.metadata)
                meta.pop("boxes", None)
                meta["container_status"] = parsed.status
                if parsed.length < src.size:
                    meta["trailing_bytes"] = src.size - parsed.length
                return meta
        except Exception:
            return {}
