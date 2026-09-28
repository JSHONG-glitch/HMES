"""ASF(WMV/WMA) 파서: Header/Data/Index 객체 체인을 따라 길이를 계산한다."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from ..sources import Reader
from .base import ParseContext, ParsedFile, u32le, u64le
from .riff import WAVE_TAGS

GUID_HEADER = bytes.fromhex("3026b2758e66cf11a6d900aa0062ce6c")
GUID_DATA = bytes.fromhex("3626b2758e66cf11a6d900aa0062ce6c")
GUID_SIMPLE_INDEX = bytes.fromhex("90080033b1e5cf1189f400a0c90349cb")
GUID_INDEX = bytes.fromhex("d329e2d6da35d11190340000a0c90349be")[:16]
GUID_MEDIA_INDEX = bytes.fromhex("f3e2b6fea3b7d011b4a80000a0c90349be")[:16]
GUID_TIMECODE_INDEX = bytes.fromhex("6d2c3e3c1c0ca245ad4a000ea0c90349be")[:16]
GUID_FILE_PROPS = bytes.fromhex("a1dcab8c47a9cf118ee400c00c205365")
GUID_STREAM_PROPS = bytes.fromhex("9107dcb7b7a9cf118ee600c00c205365")
GUID_VIDEO_MEDIA = bytes.fromhex("c0ef19bc4d5bcf11a8fd00805f5c442b")
GUID_AUDIO_MEDIA = bytes.fromhex("409e69f84d5bcf11a8fd00805f5c442b")
GUID_CONTENT_DESC = bytes.fromhex("3326b2758e66cf11a6d900aa0062ce6c")
TRAILING_OBJECTS = {GUID_SIMPLE_INDEX, GUID_INDEX, GUID_MEDIA_INDEX, GUID_TIMECODE_INDEX}
FILETIME_EPOCH = datetime(1601, 1, 1, tzinfo=timezone.utc)
MAX_HEADER = 16 * 1024 * 1024


def _filetime(v: int) -> Optional[str]:
    if v <= 0:
        return None
    try:
        return (FILETIME_EPOCH + timedelta(microseconds=v / 10)).isoformat()
    except (OverflowError, ValueError):
        return None


def _parse_header(data: bytes, meta: dict[str, Any]) -> None:
    # Header Object: GUID(16) size(8) count(4) reserved(2) → 하위 객체들
    pos = 30
    video = audio = 0
    while pos + 24 <= len(data):
        guid = data[pos : pos + 16]
        size = u64le(data, pos + 16)
        if size < 24 or pos + size > len(data):
            break
        body = data[pos + 24 : pos + size]
        if guid == GUID_FILE_PROPS and len(body) >= 80:
            meta["creation_time"] = _filetime(u64le(body, 24))
            meta["data_packets"] = u64le(body, 32)
            play = u64le(body, 40)
            preroll = u64le(body, 56)
            if play:
                meta["duration_sec"] = round(max(play / 1e7 - preroll / 1000, 0), 3)
        elif guid == GUID_STREAM_PROPS and len(body) >= 54:
            stype = body[0:16]
            ts_len = u32le(body, 40)
            ts = body[54 : 54 + ts_len]
            if stype == GUID_VIDEO_MEDIA:
                video += 1
                if len(ts) >= 11 + 24:
                    # BITMAPINFOHEADER 는 ts+11 부터: biSize(4) biWidth(4) biHeight(4) planes(2) bitcount(2) compression(4)
                    w = int.from_bytes(ts[15:19], "little", signed=True)
                    h = int.from_bytes(ts[19:23], "little", signed=True)
                    fourcc = ts[27:31].decode("latin-1", "replace")
                    if w and h:
                        meta.setdefault("width", abs(w))
                        meta.setdefault("height", abs(h))
                    meta.setdefault("video_codec", fourcc)
            elif stype == GUID_AUDIO_MEDIA:
                audio += 1
                if len(ts) >= 2:
                    tag = int.from_bytes(ts[0:2], "little")
                    meta.setdefault("audio_codec", WAVE_TAGS.get(tag, f"wFormatTag=0x{tag:04x}"))
        elif guid == GUID_CONTENT_DESC and len(body) >= 10:
            lens = [int.from_bytes(body[i : i + 2], "little") for i in range(0, 10, 2)]
            p = 10
            names = ["title", "author", "copyright", "description", "rating"]
            for name, ln in zip(names, lens):
                s = body[p : p + ln].decode("utf-16-le", "replace").strip("\0")
                if s:
                    meta[name] = s[:200]
                p += ln
        pos += size
    meta["video_tracks"] = video
    meta["audio_tracks"] = audio


class AsfParser:
    name = "asf"
    signatures = [(GUID_HEADER, 0)]

    def parse(self, reader: Reader, ctx: ParseContext) -> Optional[ParsedFile]:
        remaining = reader.remaining
        hdr = reader.read(0, 30)
        if len(hdr) < 30 or hdr[0:16] != GUID_HEADER:
            return None
        hsize = u64le(hdr, 16)
        if hsize < 30 or hsize > MAX_HEADER:
            return None
        meta: dict[str, Any] = {}
        notes: list[str] = []
        header = reader.read(0, min(hsize, remaining))
        _parse_header(header, meta)
        truncated = False
        pos = hsize
        if pos + 24 > remaining:
            return None
        d = reader.read(pos, 24)
        if d[0:16] != GUID_DATA:
            return None
        dsize = u64le(d, 16)
        if dsize < 24:
            return None
        if pos + dsize > remaining:
            truncated = True
            pos = remaining
        else:
            pos += dsize
            # 후행 인덱스 객체들
            while pos + 24 <= remaining:
                o = reader.read(pos, 24)
                guid, osize = o[0:16], u64le(o, 16)
                if guid not in TRAILING_OBJECTS or osize < 24:
                    break
                if pos + osize > remaining:
                    truncated = True
                    pos = remaining
                    break
                pos += osize
        is_video = meta.get("video_tracks", 0) > 0
        if not is_video and not ctx.include_audio:
            return None
        status = "complete" if not truncated else "partial"
        if truncated:
            notes.append("소스 끝에서 잘림")
        if pos < ctx.min_size:
            return None
        return ParsedFile(format="wmv" if is_video else "wma", ext="wmv" if is_video else "wma",
                          length=pos, status=status, truncated=truncated, is_video=is_video,
                          confidence="high" if not truncated else "medium", metadata=meta, notes=notes)
