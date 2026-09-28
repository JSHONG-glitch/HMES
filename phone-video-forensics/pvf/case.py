"""사건(case) 폴더 관리: 수집 산출물 저장, 해시, 감사 로그(chain of custody), 항목 레코드."""
from __future__ import annotations

import getpass
import hashlib
import json
import os
import platform
import socket
import threading
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional

from . import __version__

CATEGORY_LABELS = {
    "carved": "카빙 복구(비할당 영역)",
    "trashed": "MediaStore 휴지통(.trashed)",
    "pending": "미완료 저장(.pending)",
    "recycle_bin": "앱 휴지통(갤러리/파일관리자)",
    "lost_dir": "SD카드 복구 폴더(LOST.DIR/FOUND.xxx)",
    "hidden_video": "숨김 폴더 영상",
    "thumbnail": "썸네일 캐시",
    "orphan_thumbnail": "고아 썸네일(원본 삭제 추정)",
    "mediastore_missing": "MediaStore 레코드만 존재(파일 없음)",
    "mediastore_trashed": "MediaStore 휴지통 레코드",
    "db_remnant": "DB 삭제 레코드 흔적",
    "ios_recently_deleted": "iOS 최근 삭제된 항목",
    "ios_hidden": "iOS 숨김 항목",
    "image": "저장장치 이미지",
    "database": "데이터베이스 파일",
}


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def hash_file(path: str, block: int = 4 * 1024 * 1024) -> tuple[str, str]:
    sha, md5 = hashlib.sha256(), hashlib.md5()
    with open(path, "rb") as fh:
        while True:
            b = fh.read(block)
            if not b:
                break
            sha.update(b)
            md5.update(b)
    return sha.hexdigest(), md5.hexdigest()


def safe_name(name: str, limit: int = 120) -> str:
    bad = '<>:"/\\|?*\0'
    s = "".join("_" if c in bad or ord(c) < 32 else c for c in name).strip(" .")
    return (s or "unnamed")[:limit]


@dataclass
class Item:
    id: int
    category: str
    source: str                     # 장치 시리얼 / 이미지 경로 / 백업 경로
    origin: str                     # 원본 경로 또는 오프셋
    name: str
    size: int = 0
    status: str = ""                # complete / partial / record-only ...
    format: str = ""
    output_path: Optional[str] = None
    sha256: Optional[str] = None
    md5: Optional[str] = None
    mtime: Optional[str] = None
    metadata: dict[str, Any] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    collected_at: str = field(default_factory=now_iso)

    @property
    def category_label(self) -> str:
        return CATEGORY_LABELS.get(self.category, self.category)


class Case:
    """사건 폴더. 모든 산출물은 root 아래에 저장되고 case.json / audit.log 에 기록된다."""

    SUBDIRS = ("images", "logical", "carved", "db", "thumbnails", "ios")

    def __init__(self, root: str, examiner: Optional[str] = None, title: Optional[str] = None):
        self.root = os.path.abspath(root)
        self.json_path = os.path.join(self.root, "case.json")
        self.log_path = os.path.join(self.root, "audit.log")
        self._lock = threading.RLock()
        os.makedirs(self.root, exist_ok=True)
        for d in self.SUBDIRS:
            os.makedirs(os.path.join(self.root, d), exist_ok=True)
        if os.path.exists(self.json_path):
            with open(self.json_path, "r", encoding="utf-8") as fh:
                self.data = json.load(fh)
            if examiner:
                self.data["examiner"] = examiner
            if title:
                self.data["title"] = title
        else:
            self.data = {
                "title": title or os.path.basename(self.root),
                "examiner": examiner or getpass.getuser(),
                "created": now_iso(),
                "tool": f"PVF {__version__}",
                "host": {"hostname": socket.gethostname(), "platform": platform.platform(),
                          "python": platform.python_version()},
                "devices": [],
                "sources": [],
                "items": [],
                "notes": [],
            }
            self.save()
            self.log(f"사건 생성: {self.data['title']} (조사자: {self.data['examiner']})")

    # ----------------------------------------------------------- helpers
    def path(self, *parts: str) -> str:
        return os.path.join(self.root, *parts)

    def log(self, message: str) -> None:
        line = f"[{now_iso()}] {message}"
        with self._lock:
            with open(self.log_path, "a", encoding="utf-8") as fh:
                fh.write(line + "\n")

    def save(self) -> None:
        with self._lock:
            self.data["updated"] = now_iso()
            tmp = self.json_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(self.data, fh, ensure_ascii=False, indent=2, default=str)
            os.replace(tmp, self.json_path)

    def add_device(self, info: dict[str, Any]) -> None:
        with self._lock:
            info = dict(info)
            info.setdefault("recorded_at", now_iso())
            self.data["devices"].append(info)
            self.save()
        self.log(f"기기 정보 기록: {info.get('serial', '?')} {info.get('model', '')}")

    def add_source(self, kind: str, description: str, **extra: Any) -> None:
        with self._lock:
            self.data["sources"].append({"kind": kind, "description": description,
                                         "recorded_at": now_iso(), **extra})
            self.save()
        self.log(f"소스 등록[{kind}]: {description}")

    def add_note(self, text: str) -> None:
        with self._lock:
            self.data["notes"].append({"time": now_iso(), "text": text})
            self.save()

    def add_item(self, item: Item) -> Item:
        with self._lock:
            item.id = len(self.data["items"]) + 1
            d = asdict(item)
            if item.output_path:
                d["output_path"] = os.path.relpath(item.output_path, self.root)
            self.data["items"].append(d)
            self.save()
        return item

    def new_item(self, **kw: Any) -> Item:
        return self.add_item(Item(id=0, **kw))

    @property
    def items(self) -> list[dict[str, Any]]:
        return self.data["items"]

    def stats(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for it in self.items:
            out[it["category"]] = out.get(it["category"], 0) + 1
        return out

    def hash_and_record(self, path: str) -> tuple[str, str]:
        sha, md5 = hash_file(path)
        with open(path + ".sha256", "w", encoding="utf-8") as fh:
            fh.write(f"{sha}  {os.path.basename(path)}\n")
        return sha, md5
