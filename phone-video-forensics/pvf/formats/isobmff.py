"""ISO Base Media File Format(MP4 / MOV / 3GP / M4V) 파서.

박스(atom) 체인을 따라가며 파일의 실제 길이를 계산하고,
moov 박스에서 생성 시각·길이·해상도·코덱·GPS·기기정보 등 메타데이터를 추출한다.
"""
from __future__ import annotations

import re
import struct
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from ..sources import Reader
from .base import ParseContext, ParsedFile, u16be, u32be, u64be

# 파일 최상위에 올 수 있는 박스 유형(제조사 확장 포함)
TOP_LEVEL = {
    b"ftyp", b"moov", b"mdat", b"free", b"skip", b"wide", b"uuid", b"meta",
    b"moof", b"mfra", b"sidx", b"styp", b"ssix", b"prft", b"pdin", b"emsg",
    b"junk", b"pnot", b"PICT", b"udta", b"sefd", b"seci", b"SDLN", b"smrd",
    b"mvex", b"jP  ", b"jp2c", b"cmov", b"stco", b"ctab", b"rmra",
}
CONTAINERS = {
    b"moov", b"trak", b"mdia", b"minf", b"stbl", b"udta", b"edts", b"mvex",
    b"dinf", b"moof", b"traf", b"mfra", b"sinf", b"schi", b"gmhd", b"tref",
    b"tapt", b"ilst",
}
IMAGE_BRANDS = {b"heic", b"heix", b"hevc", b"hevx", b"mif1", b"msf1", b"avif",
                b"avis", b"heif", b"jpeg", b"jpgs", b"crx ", b"jp2 ", b"jpm ", b"jpx "}
AUDIO_BRANDS = {b"M4A ", b"M4B ", b"M4P ", b"F4A ", b"F4B "}

EPOCH_1904 = datetime(1904, 1, 1, tzinfo=timezone.utc)
MAX_MOOV_PARSE = 64 * 1024 * 1024
_XYZ_RE = re.compile(rb"([+-]\d+(?:\.\d+)?)([+-]\d+(?:\.\d+)?)")


def _fourcc(b: bytes) -> str:
    try:
        return b.decode("latin-1")
    except Exception:
        return repr(b)


def _printable_type(t: bytes) -> bool:
    return len(t) == 4 and all(0x20 <= c < 0x7F or c == 0xA9 for c in t)


def mp4_time(v: int) -> Optional[str]:
    if v <= 0:
        return None
    try:
        return (EPOCH_1904 + timedelta(seconds=v)).isoformat()
    except (OverflowError, ValueError):
        return None


def _iter_children(data: bytes, start: int, end: int, require_printable: bool = True):
    """data[start:end] 안의 박스를 (type, hdr_len, body_start, body_end) 로 순회."""
    pos = start
    while pos + 8 <= end:
        size = u32be(data, pos)
        typ = data[pos + 4 : pos + 8]
        hlen = 8
        if size == 1:
            if pos + 16 > end:
                return
            size = u64be(data, pos + 8)
            hlen = 16
        elif size == 0:
            size = end - pos
        if size < hlen or pos + size > end or (require_printable and not _printable_type(typ)):
            return
        yield typ, hlen, pos + hlen, pos + size
        pos += size


class MoovInfo:
    def __init__(self) -> None:
        self.meta: dict[str, Any] = {}
        self.tracks: list[dict[str, Any]] = []
        self._cur: Optional[dict[str, Any]] = None
        self._mdta_keys: list[str] = []


def _parse_mvhd(body: bytes, info: MoovInfo) -> None:
    if len(body) < 20:
        return
    version = body[0]
    if version == 1 and len(body) >= 32:
        ctime, mtime = u64be(body, 4), u64be(body, 12)
        timescale, duration = u32be(body, 20), u64be(body, 24)
    else:
        ctime, mtime = u32be(body, 4), u32be(body, 8)
        timescale, duration = u32be(body, 12), u32be(body, 16)
    info.meta["creation_time"] = mp4_time(ctime)
    info.meta["modification_time"] = mp4_time(mtime)
    if timescale:
        info.meta["duration_sec"] = round(duration / timescale, 3)


def _parse_tkhd(body: bytes, track: dict[str, Any]) -> None:
    if len(body) < 84:
        return
    version = body[0]
    if version == 1 and len(body) >= 96:
        track["track_id"] = u32be(body, 20)
        w_off = 88
    else:
        track["track_id"] = u32be(body, 12)
        w_off = 76
    if len(body) >= w_off + 8:
        w = u32be(body, w_off) / 65536.0
        h = u32be(body, w_off + 4) / 65536.0
        if w and h:
            track["width"], track["height"] = int(w), int(h)


def _parse_stsd(body: bytes, track: dict[str, Any]) -> None:
    if len(body) < 16:
        return
    count = u32be(body, 4)
    if count < 1:
        return
    entry_size = u32be(body, 8)
    fmt = body[12:16]
    if not _printable_type(fmt):
        return
    track["codec"] = _fourcc(fmt)
    if track.get("handler") == "vide" and entry_size >= 36 and len(body) >= 44:
        w, h = u16be(body, 40), u16be(body, 42)
        if w and h:
            track.setdefault("width", w)
            track.setdefault("height", h)


def _parse_xyz(body: bytes, info: MoovInfo) -> None:
    if len(body) < 4:
        return
    m = _XYZ_RE.search(body[4:])
    if m:
        try:
            info.meta["gps_latitude"] = float(m.group(1))
            info.meta["gps_longitude"] = float(m.group(2))
            info.meta["gps_raw"] = body[4:].decode("latin-1", "replace").strip("\0")
        except ValueError:
            pass


def _parse_udta_string(typ: bytes, body: bytes, info: MoovInfo) -> None:
    # QuickTime 국제 문자열: size(2) lang(2) text
    text = body[4:] if len(body) > 4 and u16be(body) == len(body) - 4 else body
    s = text.decode("utf-8", "replace").strip("\0 ").strip()
    key = {
        b"\xa9mod": "device_model", b"\xa9mak": "device_make", b"\xa9swr": "software",
        b"\xa9day": "content_date", b"\xa9nam": "title", b"\xa9cmt": "comment",
        b"\xa9too": "encoder", b"auth": "author", b"titl": "title",
    }.get(typ)
    if key and s and key not in info.meta:
        info.meta[key] = s[:200]


def _parse_keys(body: bytes, info: MoovInfo) -> None:
    if len(body) < 8:
        return
    count = u32be(body, 4)
    pos = 8
    keys = []
    for _ in range(min(count, 512)):
        if pos + 8 > len(body):
            break
        size = u32be(body, pos)
        if size < 8 or pos + size > len(body):
            break
        keys.append(body[pos + 8 : pos + size].decode("utf-8", "replace"))
        pos += size
    info._mdta_keys = keys


def _parse_ilst(body: bytes, info: MoovInfo) -> None:
    for typ, _hl, bs, be in _iter_children(body, 0, len(body), require_printable=False):
        idx = u32be(typ)
        for ctyp, _chl, cbs, cbe in _iter_children(body, bs, be):
            if ctyp != b"data" or cbe - cbs < 8:
                continue
            dtype = u32be(body, cbs)
            payload = body[cbs + 8 : cbe]
            value: Any
            if dtype == 1:
                value = payload.decode("utf-8", "replace").strip("\0")
            elif dtype == 23 and len(payload) == 4:
                value = struct.unpack(">f", payload)[0]
            elif dtype in (21, 22) and len(payload) in (1, 2, 4, 8):
                value = int.from_bytes(payload, "big", signed=(dtype == 21))
            else:
                value = payload[:64].hex()
            if 1 <= idx <= len(info._mdta_keys):
                key = info._mdta_keys[idx - 1]
            else:
                key = _fourcc(typ)
            info.meta.setdefault("keys", {})[key] = value
            if key == "com.android.manufacturer":
                info.meta.setdefault("device_make", value)
            elif key == "com.android.model":
                info.meta.setdefault("device_model", value)
            elif key == "com.android.version":
                info.meta.setdefault("android_version", value)
            elif key == "com.apple.quicktime.model":
                info.meta.setdefault("device_model", value)
            elif key == "com.apple.quicktime.make":
                info.meta.setdefault("device_make", value)
            elif key == "com.apple.quicktime.software":
                info.meta.setdefault("software", value)
            elif key == "com.apple.quicktime.location.ISO6709":
                _parse_xyz(b"\0\0\0\0" + str(value).encode(), info)
            elif key == "com.apple.quicktime.creationdate":
                info.meta.setdefault("content_date", value)


def _walk(data: bytes, start: int, end: int, info: MoovInfo, depth: int = 0) -> None:
    if depth > 8:
        return
    for typ, hlen, bs, be in _iter_children(data, start, end):
        body_view = None
        if typ == b"trak":
            info._cur = {}
            info.tracks.append(info._cur)
            _walk(data, bs, be, info, depth + 1)
            info._cur = None
        elif typ == b"meta":
            # ISO: FullBox(version/flags 4바이트) 뒤에 자식, QuickTime: 바로 자식
            if be - bs >= 8 and _printable_type(data[bs + 4 : bs + 8]) and u32be(data, bs) >= 8 \
                    and data[bs + 4 : bs + 8] in (b"hdlr", b"keys", b"ilst"):
                _walk(data, bs, be, info, depth + 1)
            else:
                _walk(data, bs + 4, be, info, depth + 1)
        elif typ == b"ilst":
            _parse_ilst(data[bs:be], info)
        elif typ == b"keys":
            _parse_keys(data[bs:be], info)
        elif typ in CONTAINERS:
            _walk(data, bs, be, info, depth + 1)
        elif typ == b"mvhd":
            _parse_mvhd(data[bs:be], info)
        elif typ == b"tkhd" and info._cur is not None:
            _parse_tkhd(data[bs:be], info._cur)
        elif typ == b"hdlr":
            body_view = data[bs:be]
            # QuickTime은 minf 안에 데이터 핸들러(dhlr)가 하나 더 있으므로 미디어 핸들러만 채택
            if info._cur is not None and len(body_view) >= 12 \
                    and body_view[4:8] != b"dhlr" and "handler" not in info._cur:
                info._cur["handler"] = _fourcc(body_view[8:12])
        elif typ == b"stsd" and info._cur is not None:
            _parse_stsd(data[bs:be], info._cur)
        elif typ == b"\xa9xyz":
            _parse_xyz(data[bs:be], info)
        elif typ in (b"\xa9mod", b"\xa9mak", b"\xa9swr", b"\xa9day", b"\xa9nam",
                     b"\xa9cmt", b"\xa9too", b"auth", b"titl"):
            _parse_udta_string(typ, data[bs:be], info)


def parse_moov(data: bytes) -> dict[str, Any]:
    """moov 박스 전체(헤더 포함)를 받아 메타데이터 dict를 반환."""
    info = MoovInfo()
    _walk(data, 0, len(data), info)
    meta = info.meta
    video = [t for t in info.tracks if t.get("handler") == "vide"]
    audio = [t for t in info.tracks if t.get("handler") == "soun"]
    meta["video_tracks"] = len(video)
    meta["audio_tracks"] = len(audio)
    if video:
        v = video[0]
        if v.get("width"):
            meta["width"], meta["height"] = v["width"], v["height"]
        if v.get("codec"):
            meta["video_codec"] = v["codec"]
    if audio and audio[0].get("codec"):
        meta["audio_codec"] = audio[0]["codec"]
    return meta


class IsobmffParser:
    name = "isobmff"
    signatures = [(b"ftyp", 4), (b"moov", 4)]

    def parse(self, reader: Reader, ctx: ParseContext) -> Optional[ParsedFile]:
        remaining = reader.remaining
        boxes: list[tuple[bytes, int, int, int]] = []  # (type, offset, size, hdr_len)
        pos = 0
        open_ended = truncated = False
        while pos + 8 <= remaining:
            hdr = reader.read(pos, 16)
            if len(hdr) < 8:
                break
            size = u32be(hdr)
            typ = hdr[4:8]
            hlen = 8
            if size == 1:
                if len(hdr) < 16:
                    break
                size = u64be(hdr, 8)
                hlen = 16
            if pos == 0 and typ not in (b"ftyp", b"moov"):
                return None
            if pos > 0 and typ == b"ftyp":
                break  # 다음 파일의 시작
            if typ not in TOP_LEVEL:
                break
            if size == 0:
                # 파일 끝까지 확장되는 박스(주로 녹화 중단된 mdat)
                open_ended = True
                boxes.append((typ, pos, remaining - pos, hlen))
                pos = remaining
                break
            if size < hlen:
                break
            if pos + size > remaining:
                truncated = True
                boxes.append((typ, pos, remaining - pos, hlen))
                pos = remaining
                break
            boxes.append((typ, pos, size, hlen))
            pos += size
        if not boxes:
            return None
        types = [b[0] for b in boxes]
        has_moov = b"moov" in types
        has_media = b"mdat" in types or b"moof" in types
        if types[0] == b"moov" and not has_media:
            return None  # 다른 파일 내부의 moov 박스일 뿐
        if not has_moov and not has_media:
            return None  # ftyp만 남은 조각
        length = pos
        meta: dict[str, Any] = {}
        notes: list[str] = []

        if types[0] == b"ftyp":
            _, off, size, hlen = boxes[0]
            ft = reader.read(off + hlen, min(size - hlen, 64))
            if len(ft) >= 4:
                brand = ft[0:4]
                meta["major_brand"] = _fourcc(brand)
                compat = [_fourcc(ft[i:i + 4]) for i in range(8, len(ft) - 3, 4)]
                meta["compatible_brands"] = [c for c in compat if c.strip()]
            else:
                brand = b"    "
        else:
            brand = b"qt  "
            notes.append("ftyp 박스 없이 moov로 시작(구형 QuickTime 형식)")

        if has_moov:
            _, off, size, hlen = next(b for b in boxes if b[0] == b"moov")
            moov = reader.read(off, min(size, MAX_MOOV_PARSE))
            try:
                meta.update(parse_moov(moov))
            except Exception as exc:  # 손상된 moov는 무시하되 기록
                notes.append(f"moov 파싱 오류: {exc}")
        is_video = True
        if has_moov and "video_tracks" in meta:
            is_video = meta["video_tracks"] > 0
            if not is_video and meta.get("audio_tracks", 0) > 0 and not ctx.include_audio:
                return None
            if not is_video and meta.get("audio_tracks", 0) == 0 and not ctx.include_images \
                    and brand in IMAGE_BRANDS:
                return None
        else:
            if brand in IMAGE_BRANDS and not ctx.include_images:
                return None
            if brand in AUDIO_BRANDS and not ctx.include_audio:
                return None

        if brand in IMAGE_BRANDS:
            ext, fmt = "heic", "heif"
        elif brand == b"qt  ":
            ext, fmt = "mov", "mov"
        elif brand.startswith(b"3gp"):
            ext, fmt = "3gp", "3gp"
        elif brand.startswith(b"3g2"):
            ext, fmt = "3g2", "3gp"
        elif brand.startswith(b"M4V"):
            ext, fmt = "m4v", "mp4"
        elif brand in AUDIO_BRANDS:
            ext, fmt = "m4a", "m4a"
        else:
            ext, fmt = "mp4", "mp4"

        status = "complete"
        confidence = "high"
        if open_ended:
            status = "partial"
            notes.append("크기가 0인 박스(녹화 중 중단/비정상 종료 추정) - 상한까지 저장")
            length = min(length, ctx.max_size)
        if truncated:
            status = "partial"
            notes.append("소스 끝에서 잘림")
        if not has_moov:
            status = "partial"
            confidence = "low"
            notes.append("moov(인덱스) 박스 없음 - 덮어쓰기/미완성 파일 추정, 복구 도구로 수리 필요")
        elif not has_media:
            status = "partial"
            confidence = "medium"
            notes.append("mdat(미디어 데이터) 박스 없음")
        elif open_ended or truncated:
            confidence = "medium"
        meta["boxes"] = [f"{_fourcc(t)}@{o}:{s}" for t, o, s, _ in boxes[:32]]
        internal = [o for _, o, _, _ in boxes if o > 0]
        if length < ctx.min_size:
            return None
        return ParsedFile(
            format=fmt, ext=ext, length=length, status=status, open_ended=open_ended,
            truncated=truncated, is_video=is_video, confidence=confidence,
            metadata=meta, notes=notes, internal_offsets=internal,
        )
