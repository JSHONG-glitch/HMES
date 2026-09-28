"""RIFF AVI 파서 (OpenDML 'AVIX' 확장 청크 포함)."""
from __future__ import annotations

from typing import Any, Optional

from ..sources import Reader
from .base import ParseContext, ParsedFile, u32le

RIFF_MAGIC = b"RIFF"
WAVE_TAGS = {0x0001: "PCM", 0x0002: "ADPCM", 0x0050: "MP2", 0x0055: "MP3", 0x00FF: "AAC",
             0x0161: "WMA", 0x2000: "AC3", 0x2001: "DTS", 0xFFFE: "EXTENSIBLE"}
MAX_LIST_SCAN = 4 * 1024 * 1024


def _parse_avih(body: bytes, meta: dict[str, Any]) -> None:
    if len(body) < 40:
        return
    us_per_frame = u32le(body, 0)
    total_frames = u32le(body, 16)
    streams = u32le(body, 24)
    width, height = u32le(body, 32), u32le(body, 36)
    if us_per_frame:
        meta["fps"] = round(1_000_000 / us_per_frame, 3)
        meta["duration_sec"] = round(total_frames * us_per_frame / 1_000_000, 3)
    meta["total_frames"] = total_frames
    meta["streams"] = streams
    if width and height:
        meta["width"], meta["height"] = width, height


def _parse_hdrl(data: bytes, meta: dict[str, Any]) -> None:
    """'LIST....hdrl' 내부에서 avih / strh(코덱) 를 찾는다."""
    pos = 0
    end = len(data)
    codecs: list[str] = []
    stack = [(pos, end)]
    cur_type = b""
    video = audio = 0
    while stack:
        p, e = stack.pop()
        while p + 8 <= e:
            cid = data[p : p + 4]
            size = u32le(data, p + 4)
            body_start = p + 8
            body_end = min(body_start + size, e)
            if cid == b"LIST":
                stack.append((body_start + 4, body_end))
            elif cid == b"avih":
                _parse_avih(data[body_start:body_end], meta)
            elif cid == b"strh" and body_end - body_start >= 8:
                cur_type = data[body_start : body_start + 4]
                handler = data[body_start + 4 : body_start + 8]
                h = handler.decode("latin-1", "replace").strip("\0 ")
                if cur_type == b"vids":
                    video += 1
                    if h:
                        meta.setdefault("video_codec", h)
                elif cur_type == b"auds":
                    audio += 1
                codecs.append(f"{cur_type.decode('latin-1', 'replace')}:{h}")
            elif cid == b"strf" and body_end - body_start >= 2:
                if cur_type == b"auds":
                    tag = int.from_bytes(data[body_start : body_start + 2], "little")
                    meta.setdefault("audio_codec", WAVE_TAGS.get(tag, f"wFormatTag=0x{tag:04x}"))
                elif cur_type == b"vids" and body_end - body_start >= 20:
                    comp = data[body_start + 16 : body_start + 20].decode("latin-1", "replace").strip("\0 ")
                    if comp and "video_codec" not in meta:
                        meta["video_codec"] = comp
            p = body_start + size + (size & 1)
    meta["video_tracks"] = video
    meta["audio_tracks"] = audio
    if codecs:
        meta["stream_headers"] = codecs


class RiffAviParser:
    name = "avi"
    signatures = [(RIFF_MAGIC, 0)]

    def parse(self, reader: Reader, ctx: ParseContext) -> Optional[ParsedFile]:
        hdr = reader.read(0, 12)
        if len(hdr) < 12 or hdr[0:4] != RIFF_MAGIC or hdr[8:12] != b"AVI ":
            return None
        remaining = reader.remaining
        meta: dict[str, Any] = {}
        notes: list[str] = []
        pos = 0
        truncated = False
        n_chunks = 0
        while pos + 12 <= remaining:
            h = reader.read(pos, 12)
            if len(h) < 12 or h[0:4] != RIFF_MAGIC:
                break
            form = h[8:12]
            if pos == 0 and form != b"AVI ":
                break
            if pos > 0 and form != b"AVIX":
                break
            size = u32le(h, 4)
            if size < 4:
                break
            chunk_len = 8 + size + (size & 1)
            if pos + chunk_len > remaining:
                truncated = True
                pos = remaining
                n_chunks += 1
                break
            if pos == 0:
                head = reader.read(12, min(MAX_LIST_SCAN, chunk_len - 12))
                if head[0:4] != b"LIST" or head[8:12] != b"hdrl":
                    return None
                hdrl_size = u32le(head, 4)
                _parse_hdrl(head[12 : 8 + hdrl_size], meta)
            pos += chunk_len
            n_chunks += 1
        if n_chunks == 0:
            return None
        status = "complete"
        confidence = "high"
        if truncated:
            status = "partial"
            confidence = "medium"
            notes.append("소스 끝에서 잘림")
        if n_chunks > 1:
            meta["opendml_chunks"] = n_chunks
        if pos < ctx.min_size:
            return None
        return ParsedFile(format="avi", ext="avi", length=pos, status=status, truncated=truncated,
                          confidence=confidence, metadata=meta, notes=notes)
