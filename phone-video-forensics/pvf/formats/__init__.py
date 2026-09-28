"""지원 포맷 파서 레지스트리."""
from __future__ import annotations

from .asf import AsfParser
from .base import ParseContext, ParsedFile, Parser
from .ebml import EbmlParser
from .flv import FlvParser
from .isobmff import IsobmffParser
from .riff import RiffAviParser

ALL_PARSERS: dict[str, Parser] = {
    "mp4": IsobmffParser(),   # mp4 / mov / 3gp / m4v
    "avi": RiffAviParser(),
    "mkv": EbmlParser(),      # mkv / webm
    "flv": FlvParser(),
    "wmv": AsfParser(),
}
FORMAT_LABELS = {
    "mp4": "MP4 / MOV / 3GP / M4V (ISO BMFF)",
    "avi": "AVI (RIFF)",
    "mkv": "MKV / WebM (Matroska)",
    "flv": "FLV (Flash Video)",
    "wmv": "WMV / ASF",
}


def get_parsers(names=None) -> list[Parser]:
    if not names:
        return list(ALL_PARSERS.values())
    out = []
    for n in names:
        key = n.strip().lower()
        if key in ("mov", "3gp", "m4v"):
            key = "mp4"
        if key == "webm":
            key = "mkv"
        if key == "asf":
            key = "wmv"
        if key not in ALL_PARSERS:
            raise ValueError(f"지원하지 않는 포맷: {n}")
        if ALL_PARSERS[key] not in out:
            out.append(ALL_PARSERS[key])
    return out


__all__ = ["ALL_PARSERS", "FORMAT_LABELS", "ParseContext", "ParsedFile", "Parser", "get_parsers"]
