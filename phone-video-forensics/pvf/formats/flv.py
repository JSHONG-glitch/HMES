"""Flash Video(FLV) 파서: 태그 체인을 따라 길이를 계산한다."""
from __future__ import annotations

import struct
from typing import Any, Optional

from ..sources import Reader
from .base import ParseContext, ParsedFile, u32be

FLV_MAGIC = b"FLV\x01"
TAG_TYPES = {8, 9, 18}
MAX_TAG = 16 * 1024 * 1024


def _amf_metadata(data: bytes, meta: dict[str, Any]) -> None:
    """onMetaData(AMF0)에서 duration/width/height 등을 느슨하게 추출."""
    for key in (b"duration", b"width", b"height", b"framerate", b"videocodecid", b"audiocodecid",
                b"creationdate", b"encoder", b"metadatacreator"):
        idx = data.find(key)
        if idx < 0:
            continue
        p = idx + len(key)
        if p >= len(data):
            continue
        t = data[p]
        if t == 0 and p + 9 <= len(data):
            val = struct.unpack(">d", data[p + 1 : p + 9])[0]
            meta[key.decode()] = int(val) if val == int(val) else round(val, 3)
        elif t == 2 and p + 3 <= len(data):
            ln = int.from_bytes(data[p + 1 : p + 3], "big")
            meta[key.decode()] = data[p + 3 : p + 3 + ln].decode("utf-8", "replace")[:200]
    if "duration" in meta:
        meta["duration_sec"] = meta.pop("duration")


class FlvParser:
    name = "flv"
    signatures = [(FLV_MAGIC, 0)]

    def parse(self, reader: Reader, ctx: ParseContext) -> Optional[ParsedFile]:
        hdr = reader.read(0, 13)
        if len(hdr) < 13 or hdr[0:4] != FLV_MAGIC:
            return None
        flags = hdr[4]
        header_size = u32be(hdr, 5)
        if header_size != 9 or flags & 0xFA:
            return None
        meta: dict[str, Any] = {"has_video": bool(flags & 1), "has_audio": bool(flags & 4)}
        notes: list[str] = []
        remaining = reader.remaining
        pos = 13  # header(9) + PreviousTagSize0(4)
        tags = 0
        truncated = False
        last_ts = 0
        while pos + 11 <= remaining:
            th = reader.read(pos, 11)
            if len(th) < 11:
                break
            ttype = th[0] & 0x1F
            if ttype not in TAG_TYPES:
                break
            dsize = int.from_bytes(th[1:4], "big")
            if dsize > MAX_TAG:
                break
            ts = int.from_bytes(th[4:7], "big") | (th[7] << 24)
            if th[8:11] != b"\0\0\0":
                break
            tag_end = pos + 11 + dsize
            if tag_end + 4 > remaining:
                truncated = True
                pos = remaining
                tags += 1
                break
            prev = reader.read(tag_end, 4)
            if u32be(prev) != 11 + dsize:
                break
            if ttype == 18 and tags < 4:
                _amf_metadata(reader.read(pos + 11, min(dsize, 65536)), meta)
            last_ts = ts
            tags += 1
            pos = tag_end + 4
        if tags == 0:
            return None
        if "duration_sec" not in meta and last_ts:
            meta["duration_sec"] = round(last_ts / 1000, 3)
        meta["tags"] = tags
        status = "complete"
        confidence = "high"
        if truncated:
            status, confidence = "partial", "medium"
            notes.append("소스 끝에서 잘림")
        if not meta["has_video"] and not ctx.include_audio:
            return None
        if pos < ctx.min_size:
            return None
        return ParsedFile(format="flv", ext="flv", length=pos, status=status, truncated=truncated,
                          is_video=meta["has_video"], confidence=confidence, metadata=meta, notes=notes)
