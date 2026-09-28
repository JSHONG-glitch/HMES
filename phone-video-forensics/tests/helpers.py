"""테스트용 합성 파일 생성기."""
from __future__ import annotations

import os
import shutil
import struct
import subprocess
from typing import Optional

MATRIX = struct.pack(">9I", 0x10000, 0, 0, 0, 0x10000, 0, 0, 0, 0x40000000)


def box(t: bytes, payload: bytes = b"") -> bytes:
    return struct.pack(">I", 8 + len(payload)) + t + payload


def full(t: bytes, payload: bytes, ver: int = 0, flags: int = 0) -> bytes:
    return box(t, bytes([ver]) + flags.to_bytes(3, "big") + payload)


def mvhd(timescale: int = 1000, duration: int = 5000, ctime: int = 0) -> bytes:
    body = struct.pack(">IIII", ctime, ctime, timescale, duration) + struct.pack(">IH", 0x00010000, 0x0100)
    body += b"\0" * 10 + MATRIX + b"\0" * 24 + struct.pack(">I", 3)
    return full(b"mvhd", body)


def tkhd(track_id: int = 1, duration: int = 5000, w: int = 1920, h: int = 1080) -> bytes:
    body = struct.pack(">IIII", 0, 0, track_id, 0) + struct.pack(">I", duration) + b"\0" * 8
    body += struct.pack(">HHHH", 0, 0, 0x0100 if w == 0 else 0, 0) + MATRIX + struct.pack(">II", w << 16, h << 16)
    return full(b"tkhd", body, flags=7)


def hdlr(htype: bytes = b"vide", name: bytes = b"VideoHandler") -> bytes:
    return full(b"hdlr", b"\0" * 4 + htype + b"\0" * 12 + name + b"\0")


def stsd(fmt: bytes = b"avc1", w: int = 1920, h: int = 1080) -> bytes:
    entry = fmt + b"\0" * 6 + struct.pack(">H", 1) + struct.pack(">HH", 0, 0) + b"\0" * 12 + struct.pack(">HH", w, h)
    entry += struct.pack(">II", 0x00480000, 0x00480000) + b"\0" * 4 + struct.pack(">H", 1) + b"\0" * 32
    entry += struct.pack(">Hh", 0x18, -1)
    entry = struct.pack(">I", 8 + len(entry)) + entry
    return full(b"stsd", struct.pack(">I", 1) + entry)


def trak(htype: bytes = b"vide", fmt: bytes = b"avc1", w: int = 1920, h: int = 1080, track_id: int = 1) -> bytes:
    return box(b"trak", tkhd(track_id, w=w, h=h) + box(b"mdia", hdlr(htype) + box(b"minf", box(b"stbl", stsd(fmt, w, h)))))


def moov(video: bool = True, audio: bool = True, gps: bool = True, mdta: bool = False, ctime: int = 0) -> bytes:
    parts = mvhd(ctime=ctime)
    if video:
        parts += trak(b"vide", b"avc1")
    if audio:
        parts += trak(b"soun", b"mp4a", 0, 0, track_id=2)
    udta = b""
    if gps:
        udta += box(b"\xa9xyz", struct.pack(">HH", 18, 0x15C7) + b"+37.5665+126.9780/")
    if mdta:
        keys = full(b"keys", struct.pack(">I", 2) + box(b"mdta", b"com.android.manufacturer") + box(b"mdta", b"com.android.model"))
        ilst = box(b"ilst", box(struct.pack(">I", 1), box(b"data", struct.pack(">II", 1, 0) + b"samsung"))
                   + box(struct.pack(">I", 2), box(b"data", struct.pack(">II", 1, 0) + b"SM-S911N")))
        udta += box(b"meta", full(b"hdlr", b"\0" * 4 + b"mdta" + b"\0" * 12 + b"\0") + keys + ilst)
    if udta:
        parts += box(b"udta", udta)
    return box(b"moov", parts)


def build_mp4(brand: bytes = b"isom", with_moov: bool = True, mdat_size: int = 4000, mdat_zero: bool = False,
              moov_first: bool = False, video: bool = True, audio: bool = True, gps: bool = True,
              mdta: bool = False, ctime: int = 0, payload_byte: bytes = b"\xa5") -> bytes:
    ftyp = box(b"ftyp", brand + struct.pack(">I", 0x200) + b"isom" + b"mp41")
    payload = payload_byte * mdat_size
    mdat = (struct.pack(">I", 0) + b"mdat" + payload) if mdat_zero else box(b"mdat", payload)
    mv = moov(video=video, audio=audio, gps=gps, mdta=mdta, ctime=ctime) if with_moov else b""
    return ftyp + (mv + mdat if moov_first else mdat + mv)


def ffmpeg_exe() -> Optional[str]:
    try:
        import imageio_ffmpeg  # type: ignore

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return shutil.which("ffmpeg")


SAMPLE_SPECS = {
    "mp4": ["-c:v", "libx264", "-pix_fmt", "yuv420p"],
    "mov": ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-movflags", "+faststart"],
    "avi": ["-c:v", "mpeg4"],
    "mkv": ["-c:v", "libx264"],
    "webm": ["-c:v", "libvpx"],
    "flv": ["-c:v", "flv"],
    "wmv": ["-c:v", "wmv2"],
}


def make_samples(out_dir: str) -> dict[str, str]:
    """ffmpeg 로 실제 샘플 영상들을 만든다. ffmpeg 가 없으면 빈 dict."""
    exe = ffmpeg_exe()
    if not exe:
        return {}
    os.makedirs(out_dir, exist_ok=True)
    out: dict[str, str] = {}
    for ext, opts in SAMPLE_SPECS.items():
        path = os.path.join(out_dir, f"sample.{ext}")
        if not os.path.exists(path):
            cmd = [exe, "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=10",
                   "-f", "lavfi", "-i", "sine=frequency=440", "-t", "2", *opts, "-shortest", path]
            try:
                subprocess.run(cmd, check=True, capture_output=True, timeout=120)
            except Exception:
                continue
        if os.path.exists(path) and os.path.getsize(path) > 0:
            out[ext] = path
    return out
