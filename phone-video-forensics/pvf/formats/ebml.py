"""EBML(Matroska MKV / WebM) 파서."""
from __future__ import annotations

import struct
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from ..sources import Reader
from .base import ParseContext, ParsedFile

EBML_MAGIC = b"\x1a\x45\xdf\xa3"
ID_SEGMENT = 0x18538067
ID_DOCTYPE = 0x4282
ID_INFO = 0x1549A966
ID_TRACKS = 0x1654AE6B
ID_CLUSTER = 0x1F43B675
ID_TIMECODESCALE = 0x2AD7B1
ID_DURATION = 0x4489
ID_DATEUTC = 0x4461
ID_MUXINGAPP = 0x4D80
ID_WRITINGAPP = 0x5741
ID_TITLE = 0x7BA9
ID_TRACKENTRY = 0xAE
ID_TRACKTYPE = 0x83
ID_CODECID = 0x86
ID_VIDEO = 0xE0
ID_PIXELWIDTH = 0xB0
ID_PIXELHEIGHT = 0xBA
ID_AUDIO = 0xE1
SEGMENT_CHILDREN = {
    0x114D9B74, 0x1549A966, 0x1654AE6B, 0x1F43B675, 0x1C53BB6B, 0x1941A469,
    0x1043A770, 0x1254C367, 0xEC, 0xBF,
}
CLUSTER_CHILDREN = {0xE7, 0xA7, 0xA3, 0xA0, 0x5854, 0xAB, 0xEC, 0xBF}
EPOCH_2001 = datetime(2001, 1, 1, tzinfo=timezone.utc)
MAX_HEADER_PARSE = 8 * 1024 * 1024


def read_vint(data: bytes, pos: int, is_id: bool = False):
    """(값, 길이, unknown) 를 반환. 실패 시 (None, 0, False)."""
    if pos >= len(data):
        return None, 0, False
    first = data[pos]
    if first == 0:
        return None, 0, False
    length = 1
    mask = 0x80
    while not (first & mask):
        mask >>= 1
        length += 1
    if pos + length > len(data) or length > 8:
        return None, 0, False
    if is_id:
        return int.from_bytes(data[pos : pos + length], "big"), length, False
    value = first & (mask - 1)
    for i in range(1, length):
        value = (value << 8) | data[pos + i]
    unknown = value == (1 << (7 * length)) - 1
    return value, length, unknown


def _iter_elements(data: bytes, start: int, end: int):
    pos = start
    while pos < end:
        eid, il, _ = read_vint(data, pos, is_id=True)
        if eid is None:
            return
        size, sl, unknown = read_vint(data, pos + il)
        if size is None:
            return
        body = pos + il + sl
        if unknown:
            yield eid, body, end, True
            return
        yield eid, body, min(body + size, end), False
        pos = body + size


def _parse_info(data: bytes, s: int, e: int, meta: dict[str, Any]) -> None:
    scale = 1_000_000
    duration = None
    for eid, bs, be, _ in _iter_elements(data, s, e):
        body = data[bs:be]
        if eid == ID_TIMECODESCALE:
            scale = int.from_bytes(body, "big") or scale
        elif eid == ID_DURATION:
            if len(body) == 8:
                duration = struct.unpack(">d", body)[0]
            elif len(body) == 4:
                duration = struct.unpack(">f", body)[0]
        elif eid == ID_DATEUTC and len(body) == 8:
            ns = int.from_bytes(body, "big", signed=True)
            try:
                meta["creation_time"] = (EPOCH_2001 + timedelta(microseconds=ns / 1000)).isoformat()
            except (OverflowError, ValueError):
                pass
        elif eid in (ID_MUXINGAPP, ID_WRITINGAPP, ID_TITLE):
            key = {ID_MUXINGAPP: "muxing_app", ID_WRITINGAPP: "writing_app", ID_TITLE: "title"}[eid]
            meta[key] = body.decode("utf-8", "replace").strip("\0")[:200]
    if duration is not None:
        meta["duration_sec"] = round(duration * scale / 1e9, 3)


def _parse_tracks(data: bytes, s: int, e: int, meta: dict[str, Any]) -> None:
    video = audio = 0
    for eid, bs, be, _ in _iter_elements(data, s, e):
        if eid != ID_TRACKENTRY:
            continue
        ttype = None
        codec = None
        w = h = None
        for cid, cbs, cbe, _ in _iter_elements(data, bs, be):
            if cid == ID_TRACKTYPE:
                ttype = int.from_bytes(data[cbs:cbe], "big")
            elif cid == ID_CODECID:
                codec = data[cbs:cbe].decode("ascii", "replace")
            elif cid == ID_VIDEO:
                for vid, vbs, vbe, _ in _iter_elements(data, cbs, cbe):
                    if vid == ID_PIXELWIDTH:
                        w = int.from_bytes(data[vbs:vbe], "big")
                    elif vid == ID_PIXELHEIGHT:
                        h = int.from_bytes(data[vbs:vbe], "big")
        if ttype == 1:
            video += 1
            meta.setdefault("video_codec", codec)
            if w and h:
                meta.setdefault("width", w)
                meta.setdefault("height", h)
        elif ttype == 2:
            audio += 1
            meta.setdefault("audio_codec", codec)
    meta["video_tracks"] = video
    meta["audio_tracks"] = audio


class EbmlParser:
    name = "mkv"
    signatures = [(EBML_MAGIC, 0)]

    def parse(self, reader: Reader, ctx: ParseContext) -> Optional[ParsedFile]:
        remaining = reader.remaining
        head = reader.read(0, min(MAX_HEADER_PARSE, remaining))
        if head[0:4] != EBML_MAGIC:
            return None
        hsize, hsl, unknown = read_vint(head, 4)
        if hsize is None or unknown or hsize > 1024:
            return None
        meta: dict[str, Any] = {}
        notes: list[str] = []
        for eid, bs, be, _ in _iter_elements(head, 4 + hsl, 4 + hsl + hsize):
            if eid == ID_DOCTYPE:
                meta["doctype"] = head[bs:be].decode("ascii", "replace")
        seg_pos = 4 + hsl + hsize
        seg_id, il, _ = read_vint(head, seg_pos, is_id=True)
        if seg_id != ID_SEGMENT:
            return None
        seg_size, sl, seg_unknown = read_vint(head, seg_pos + il)
        if seg_size is None:
            return None
        body = seg_pos + il + sl
        open_ended = truncated = False
        if not seg_unknown:
            length = body + seg_size
            if length > remaining:
                truncated = True
                length = remaining
            seg_end_in_head = min(length, len(head))
        else:
            open_ended = True
            length = None
            seg_end_in_head = len(head)
        # 세그먼트 최상위 자식 순회: 메타데이터 추출 + (크기 미지정 시) 길이 추정
        pos = body
        last_good = body
        while pos < seg_end_in_head:
            eid, eil, _ = read_vint(head, pos, is_id=True)
            if eid is None or eid not in SEGMENT_CHILDREN:
                break
            esize, esl, eunknown = read_vint(head, pos + eil)
            if esize is None:
                break
            ebody = pos + eil + esl
            if eunknown:
                # 크기 미지정 클러스터(라이브 녹화) → 클러스터 자식을 따라가며 확장
                open_ended = True
                p = ebody
                while p < seg_end_in_head:
                    cid, cil, _ = read_vint(head, p, is_id=True)
                    if cid is None or cid not in CLUSTER_CHILDREN:
                        break
                    csize, csl, cunk = read_vint(head, p + cil)
                    if csize is None or cunk:
                        break
                    p = p + cil + csl + csize
                last_good = p
                break
            if eid == ID_INFO and ebody + esize <= len(head):
                _parse_info(head, ebody, ebody + esize, meta)
            elif eid == ID_TRACKS and ebody + esize <= len(head):
                _parse_tracks(head, ebody, ebody + esize, meta)
            pos = ebody + esize
            last_good = pos
            if eid == ID_CLUSTER and length is not None:
                break  # 이후는 미디어 데이터, 더 볼 필요 없음
        if length is None:
            # 크기 미지정 세그먼트: 알려진 요소를 끝까지 따라갈 수 없으므로 상한 적용
            length = min(remaining, ctx.max_size)
            notes.append("세그먼트 크기 미지정(스트리밍/녹화 중단 추정) - 상한까지 저장")
            if last_good > body and last_good < len(head):
                notes.append(f"파싱 가능한 마지막 요소 끝: {last_good}")
        doctype = meta.get("doctype", "matroska")
        ext = "webm" if doctype == "webm" else "mkv"
        is_video = meta.get("video_tracks", 1) > 0
        if not is_video and not ctx.include_audio:
            return None
        status = "complete" if not (open_ended or truncated) else "partial"
        confidence = "high" if status == "complete" else "medium"
        if truncated:
            notes.append("소스 끝에서 잘림")
        if length < ctx.min_size:
            return None
        return ParsedFile(format=ext, ext=ext, length=length, status=status, open_ended=open_ended,
                          truncated=truncated, is_video=is_video, confidence=confidence,
                          metadata=meta, notes=notes)
