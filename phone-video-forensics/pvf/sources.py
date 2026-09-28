"""읽기 전용 데이터 소스(이미지 파일 / 물리 디스크) 추상화.

증거 보존 원칙에 따라 모든 소스는 읽기 전용으로만 연다.
"""
from __future__ import annotations

import os
import sys
from dataclasses import dataclass


def _device_size_windows(fd: int) -> int:
    """Windows 물리 드라이브(\\\\.\\PhysicalDriveN)의 크기를 IOCTL로 구한다."""
    import ctypes
    import ctypes.wintypes as wt
    import msvcrt  # type: ignore

    IOCTL_DISK_GET_LENGTH_INFO = 0x0007405C
    handle = msvcrt.get_osfhandle(fd)
    length = ctypes.c_ulonglong(0)
    returned = wt.DWORD(0)
    ok = ctypes.windll.kernel32.DeviceIoControl(  # type: ignore[attr-defined]
        wt.HANDLE(handle),
        wt.DWORD(IOCTL_DISK_GET_LENGTH_INFO),
        None,
        0,
        ctypes.byref(length),
        ctypes.sizeof(length),
        ctypes.byref(returned),
        None,
    )
    if not ok:
        raise OSError("DeviceIoControl(IOCTL_DISK_GET_LENGTH_INFO) 실패")
    return int(length.value)


def _device_size_linux(fd: int) -> int:
    import fcntl
    import struct

    BLKGETSIZE64 = 0x80081272
    buf = fcntl.ioctl(fd, BLKGETSIZE64, b"\0" * 8)
    return struct.unpack("Q", buf)[0]


def _device_size_by_probe(fd: int) -> int:
    """seek/read 이진 탐색으로 장치 크기를 추정한다(최후의 수단)."""
    lo, hi = 0, 1 << 62
    # 먼저 읽기가 가능한 상한을 좁힌다
    step = 1 << 30
    pos = 0
    while step >= 512:
        try:
            os.lseek(fd, pos + step, os.SEEK_SET)
            if os.read(fd, 512):
                pos += step
                continue
        except OSError:
            pass
        step >>= 1
    lo = pos
    hi = pos + 1024
    while lo + 512 < hi:
        mid = (lo + hi) // 2
        mid -= mid % 512
        try:
            os.lseek(fd, mid, os.SEEK_SET)
            if os.read(fd, 512):
                lo = mid
            else:
                hi = mid
        except OSError:
            hi = mid
    return hi - (hi % 512)


def detect_size(fd: int, path: str) -> int:
    st = os.fstat(fd)
    if st.st_size > 0:
        return st.st_size
    # 블록 디바이스 / 문자 디바이스
    if sys.platform.startswith("win"):
        try:
            return _device_size_windows(fd)
        except Exception:
            pass
    elif sys.platform.startswith("linux"):
        try:
            return _device_size_linux(fd)
        except Exception:
            pass
    try:
        size = os.lseek(fd, 0, os.SEEK_END)
        os.lseek(fd, 0, os.SEEK_SET)
        if size > 0:
            return size
    except OSError:
        pass
    return _device_size_by_probe(fd)


@dataclass
class Source:
    """오프셋 기반 랜덤 액세스 읽기 전용 소스."""

    path: str
    size: int
    fd: int
    sector: int = 512

    @classmethod
    def open(cls, path: str) -> "Source":
        flags = os.O_RDONLY
        if hasattr(os, "O_BINARY"):
            flags |= os.O_BINARY  # type: ignore[attr-defined]
        fd = os.open(path, flags)
        try:
            size = detect_size(fd, path)
        except Exception:
            os.close(fd)
            raise
        return cls(path=path, size=size, fd=fd)

    def read_at(self, offset: int, n: int) -> bytes:
        """offset부터 최대 n바이트를 읽는다. 물리 디스크는 섹터 정렬이 필요하므로 보정한다."""
        if n <= 0 or offset >= self.size:
            return b""
        n = min(n, self.size - offset)
        aligned_off = offset - (offset % self.sector)
        head = offset - aligned_off
        total = head + n
        total += (-total) % self.sector
        os.lseek(self.fd, aligned_off, os.SEEK_SET)
        chunks = []
        remaining = total
        while remaining > 0:
            try:
                b = os.read(self.fd, remaining)
            except OSError:
                # 물리 디스크 끝부분 등 정렬 문제 → 가능한 만큼만 반환
                break
            if not b:
                break
            chunks.append(b)
            remaining -= len(b)
        data = b"".join(chunks)
        return data[head : head + n]

    def close(self) -> None:
        try:
            os.close(self.fd)
        except OSError:
            pass

    def __enter__(self) -> "Source":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


class Reader:
    """파서가 사용하는 얇은 래퍼: 파일 시작 오프셋 기준 상대 읽기."""

    def __init__(self, source: Source, base: int):
        self.source = source
        self.base = base

    @property
    def remaining(self) -> int:
        return max(0, self.source.size - self.base)

    def read(self, rel_offset: int, n: int) -> bytes:
        return self.source.read_at(self.base + rel_offset, n)
