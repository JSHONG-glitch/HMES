"""포맷 파서 공통 정의."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional, Protocol

from ..sources import Reader


@dataclass
class ParseContext:
    include_images: bool = False   # HEIC 등 정지 이미지 컨테이너 포함 여부
    include_audio: bool = False    # M4A 등 오디오 전용 포함 여부
    max_size: int = 2 * 1024 ** 3  # 길이를 알 수 없는(open-ended) 파일의 상한
    min_size: int = 64             # 이보다 작은 후보는 무시


@dataclass
class ParsedFile:
    format: str                 # 'mp4', 'avi', 'mkv', 'flv', 'asf' ...
    ext: str                    # 저장 확장자
    length: int                 # 파일 시작부터의 길이(바이트)
    status: str                 # 'complete' | 'partial'
    open_ended: bool = False    # 끝을 알 수 없어 상한까지 잘라 저장함
    truncated: bool = False     # 소스(이미지) 끝에서 잘림
    is_video: bool = True
    confidence: str = "high"    # 'high' | 'medium' | 'low'
    metadata: dict[str, Any] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    # 파일 내부 구조(박스 등)의 상대 오프셋: 다른 시그니처가 여기서 잘못 검출되는 것을 걸러내는 데 사용
    internal_offsets: list[int] = field(default_factory=list)

    @property
    def complete(self) -> bool:
        return self.status == "complete"


class Parser(Protocol):
    name: str
    signatures: list[tuple[bytes, int]]  # (매직 바이트, 파일 내 매직 오프셋)

    def parse(self, reader: Reader, ctx: ParseContext) -> Optional[ParsedFile]:
        ...


def u16be(b: bytes, o: int = 0) -> int:
    return int.from_bytes(b[o : o + 2], "big")


def u32be(b: bytes, o: int = 0) -> int:
    return int.from_bytes(b[o : o + 4], "big")


def u64be(b: bytes, o: int = 0) -> int:
    return int.from_bytes(b[o : o + 8], "big")


def u16le(b: bytes, o: int = 0) -> int:
    return int.from_bytes(b[o : o + 2], "little")


def u32le(b: bytes, o: int = 0) -> int:
    return int.from_bytes(b[o : o + 4], "little")


def u64le(b: bytes, o: int = 0) -> int:
    return int.from_bytes(b[o : o + 8], "little")
