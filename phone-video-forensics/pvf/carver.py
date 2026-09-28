"""시그니처 기반 영상 파일 카빙 엔진.

1단계(scan): 소스를 순차적으로 읽으며 시그니처를 찾고, 포맷 파서로 파일 범위·상태·메타데이터를 확정한다.
2단계(extract): 확정된 범위를 출력 폴더로 복사하며 MD5/SHA-256 을 계산한다.
"""
from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass, field
from typing import Callable, Optional

from .formats import ParseContext, ParsedFile, Parser, get_parsers
from .sources import Reader, Source

CHUNK = 8 * 1024 * 1024
OVERLAP = 64
COPY_BLOCK = 4 * 1024 * 1024

ProgressFn = Callable[[int, int, int], None]  # (done_bytes, total_bytes, found)
CancelFn = Callable[[], bool]


@dataclass
class Candidate:
    offset: int
    parsed: ParsedFile
    nested: bool = False

    @property
    def end(self) -> int:
        return self.offset + self.parsed.length


@dataclass
class RecoveredFile:
    offset: int
    length: int
    path: str
    sha256: str
    md5: str
    parsed: ParsedFile
    nested: bool = False
    extra: dict = field(default_factory=dict)


class Carver:
    def __init__(self, source: Source, parsers: Optional[list[Parser]] = None,
                 ctx: Optional[ParseContext] = None, thorough: bool = False):
        self.source = source
        self.parsers = parsers or get_parsers()
        self.ctx = ctx or ParseContext()
        self.thorough = thorough
        self._table: dict[bytes, list[tuple[Parser, int]]] = {}
        for p in self.parsers:
            for magic, off in p.signatures:
                self._table.setdefault(magic, []).append((p, off))
        self._magics = sorted(self._table, key=len, reverse=True)

    def _find_hits(self, chunk: bytes, limit: int) -> list[tuple[int, bytes]]:
        """청크 안에서 모든 매직의 위치를 찾는다(bytes.find 는 C 구현 memmem 이라 정규식보다 빠름)."""
        hits: list[tuple[int, bytes]] = []
        for magic in self._magics:
            start = 0
            while True:
                i = chunk.find(magic, start)
                if i < 0 or i >= limit:
                    break
                hits.append((i, magic))
                start = i + 1
        hits.sort()
        return hits

    # ---------------------------------------------------------------- scan
    def scan(self, progress: Optional[ProgressFn] = None, cancel: Optional[CancelFn] = None) -> list[Candidate]:
        src = self.source
        size = src.size
        pos = 0
        skip_until = 0
        results: list[Candidate] = []
        while pos < size:
            chunk = src.read_at(pos, CHUNK + OVERLAP)
            if not chunk:
                break
            limit = min(CHUNK, len(chunk))
            for rel, magic in self._find_hits(chunk, limit):
                abs_pos = pos + rel
                for parser, sig_off in self._table[magic]:
                    start = abs_pos - sig_off
                    if start < 0:
                        continue
                    if not self.thorough and start < skip_until:
                        continue
                    try:
                        parsed = parser.parse(Reader(src, start), self.ctx)
                    except Exception:  # 손상 데이터로 인한 파서 예외는 후보 무시
                        parsed = None
                    if parsed is None:
                        continue
                    results.append(Candidate(start, parsed))
                    if parsed.complete and not self.thorough:
                        skip_until = max(skip_until, start + parsed.length)
                    break
            next_pos = pos + limit
            if not self.thorough and skip_until > next_pos:
                next_pos = skip_until
            pos = next_pos
            if progress:
                progress(min(pos, size), size, len(results))
            if cancel and cancel():
                break
        return self._resolve(results)

    def _resolve(self, cands: list[Candidate]) -> list[Candidate]:
        cands.sort(key=lambda c: c.offset)
        out: list[Candidate] = []
        for c in cands:
            if out:
                prev = out[-1]
                if c.offset < prev.end:
                    rel = c.offset - prev.offset
                    if rel in prev.parsed.internal_offsets:
                        continue  # 이전 파일 내부 구조(예: moov 박스)에서 잘못 검출된 후보
                    if prev.parsed.complete:
                        if not self.thorough:
                            continue
                        c.nested = True
                    elif c.end > prev.end or prev.parsed.open_ended:
                        # 길이를 추정한 이전 파일 안에서 새 파일이 시작 → 이전 파일을 여기서 자른다
                        prev.parsed.length = rel
                        prev.parsed.notes.append("다음 파일 시작 지점에서 잘라냄")
                    else:
                        continue
            out.append(c)
        return out

    # ------------------------------------------------------------- extract
    def extract(self, cands: list[Candidate], out_dir: str, progress: Optional[ProgressFn] = None,
                cancel: Optional[CancelFn] = None, prefix: str = "carved") -> list[RecoveredFile]:
        os.makedirs(out_dir, exist_ok=True)
        total = sum(c.parsed.length for c in cands)
        done = 0
        out: list[RecoveredFile] = []
        for i, c in enumerate(cands, 1):
            name = f"{prefix}_{i:05d}_0x{c.offset:012x}"
            if c.parsed.status != "complete":
                name += "_partial"
            path = os.path.join(out_dir, f"{name}.{c.parsed.ext}")
            sha, md5 = hashlib.sha256(), hashlib.md5()
            remaining = c.parsed.length
            off = c.offset
            with open(path, "wb") as fh:
                while remaining > 0:
                    n = min(COPY_BLOCK, remaining)
                    data = self.source.read_at(off, n)
                    if not data:
                        break
                    fh.write(data)
                    sha.update(data)
                    md5.update(data)
                    off += len(data)
                    remaining -= len(data)
                    done += len(data)
                    if progress:
                        progress(done, total, len(out))
                    if cancel and cancel():
                        break
            out.append(RecoveredFile(offset=c.offset, length=c.parsed.length - remaining, path=path,
                                     sha256=sha.hexdigest(), md5=md5.hexdigest(), parsed=c.parsed,
                                     nested=c.nested))
            if cancel and cancel():
                break
        return out


def carve(source_path: str, out_dir: str, formats: Optional[list[str]] = None, thorough: bool = False,
          ctx: Optional[ParseContext] = None, progress: Optional[ProgressFn] = None,
          extract_progress: Optional[ProgressFn] = None, cancel: Optional[CancelFn] = None,
          ) -> tuple[list[Candidate], list[RecoveredFile]]:
    """소스(이미지 파일/물리 디스크)를 스캔하고 out_dir 에 복구 파일을 저장한다."""
    with Source.open(source_path) as src:
        carver = Carver(src, get_parsers(formats), ctx, thorough=thorough)
        cands = carver.scan(progress=progress, cancel=cancel)
        if cancel and cancel():
            return cands, []
        files = carver.extract(cands, out_dir, progress=extract_progress, cancel=cancel)
    return cands, files
