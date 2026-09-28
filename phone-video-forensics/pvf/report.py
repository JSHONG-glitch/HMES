"""HTML / JSON / CSV 보고서 생성."""
from __future__ import annotations

import csv
import html
import json
import os
from typing import Any

from . import __version__
from .case import CATEGORY_LABELS, Case, now_iso

STATUS_LABELS = {
    "complete": "완전", "partial": "부분(손상)", "record-only": "레코드만", "copied": "복사됨",
    "listed": "목록만", "missing": "파일 없음",
}
COLUMNS = [
    ("id", "ID"), ("category", "분류"), ("name", "파일명"), ("origin", "원본 위치"), ("size", "크기(바이트)"),
    ("status", "상태"), ("format", "포맷"), ("mtime", "수정시각"), ("creation_time", "생성시각(메타)"),
    ("duration_sec", "길이(초)"), ("resolution", "해상도"), ("video_codec", "비디오 코덱"),
    ("device", "촬영 기기"), ("gps", "GPS"), ("playable", "재생 검증"), ("sha256", "SHA-256"), ("md5", "MD5"),
    ("output_path", "저장 파일"), ("notes", "비고"),
]


def _fmt_size(n: Any) -> str:
    try:
        n = int(n)
    except (TypeError, ValueError):
        return ""
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:,.0f} {unit}" if unit == "B" else f"{n:,.1f} {unit}"
        n /= 1024
    return str(n)


def flatten(item: dict[str, Any]) -> dict[str, Any]:
    m = item.get("metadata") or {}
    w, h = m.get("width"), m.get("height")
    dev = " ".join(str(x) for x in (m.get("device_make"), m.get("device_model")) if x)
    gps = ""
    if m.get("gps_latitude") is not None:
        gps = f"{m['gps_latitude']}, {m['gps_longitude']}"
    playable = m.get("playable")
    row = {
        "id": item.get("id"),
        "category": CATEGORY_LABELS.get(item.get("category", ""), item.get("category", "")),
        "name": item.get("name", ""),
        "origin": item.get("origin", ""),
        "size": item.get("size", 0),
        "status": STATUS_LABELS.get(item.get("status", ""), item.get("status", "")),
        "format": item.get("format", ""),
        "mtime": item.get("mtime") or "",
        "creation_time": m.get("creation_time") or m.get("content_date") or "",
        "duration_sec": m.get("duration_sec", ""),
        "resolution": f"{w}x{h}" if w and h else "",
        "video_codec": m.get("video_codec", ""),
        "device": dev,
        "gps": gps,
        "playable": "" if playable is None else ("재생 가능" if playable else "재생 불가"),
        "sha256": item.get("sha256") or "",
        "md5": item.get("md5") or "",
        "output_path": item.get("output_path") or "",
        "notes": "; ".join(item.get("notes") or []),
        "thumbnail": m.get("thumbnail", ""),
        "source": item.get("source", ""),
    }
    return row


def write_csv(case: Case, path: str) -> None:
    with open(path, "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh)
        w.writerow([label for _, label in COLUMNS] + ["소스"])
        for it in case.items:
            r = flatten(it)
            w.writerow([r[k] for k, _ in COLUMNS] + [r["source"]])


def write_json(case: Case, path: str) -> None:
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(case.data, fh, ensure_ascii=False, indent=2, default=str)


_CSS = """
body{font-family:'Malgun Gothic','Apple SD Gothic Neo','Noto Sans KR',sans-serif;margin:24px;color:#1b2430;background:#f6f7f9}
h1{font-size:22px;margin:0 0 4px}h2{font-size:17px;margin:28px 0 10px;border-left:4px solid #3b5bdb;padding-left:8px}
.sub{color:#5c6675;font-size:13px}table{border-collapse:collapse;width:100%;background:#fff;font-size:12.5px}
th,td{border:1px solid #dde2e8;padding:5px 7px;text-align:left;vertical-align:top}th{background:#eef1f6;white-space:nowrap}
tr:nth-child(even) td{background:#fafbfc}.mono{font-family:Consolas,monospace;font-size:11px;word-break:break-all}
.badge{display:inline-block;padding:1px 7px;border-radius:10px;font-size:11px;background:#e7ecf7;color:#2b4aa8}
.warn{background:#fff3cd;color:#7a5a00}.ok{background:#e0f5ea;color:#106b3c}.kv td:first-child{width:200px;font-weight:600;background:#f3f5f8}
.summary{display:flex;gap:12px;flex-wrap:wrap;margin:10px 0}.card{background:#fff;border:1px solid #dde2e8;border-radius:8px;padding:10px 14px;min-width:150px}
.card b{display:block;font-size:20px}.thumb{max-width:160px;max-height:100px;border:1px solid #ccc}
pre{background:#fff;border:1px solid #dde2e8;padding:10px;font-size:11px;max-height:400px;overflow:auto}
.notice{background:#fff8e1;border:1px solid #f0d27a;padding:10px 14px;border-radius:6px;font-size:13px}
"""


def write_html(case: Case, path: str) -> None:
    d = case.data
    e = html.escape
    parts: list[str] = []
    parts.append(f"<!DOCTYPE html><html lang='ko'><head><meta charset='utf-8'><title>{e(d.get('title', ''))} - 삭제 영상 포렌식 보고서</title><style>{_CSS}</style></head><body>")
    parts.append(f"<h1>휴대폰 삭제 영상 포렌식 보고서</h1><div class='sub'>사건: {e(str(d.get('title', '')))} · 조사자: {e(str(d.get('examiner', '')))} · 생성: {e(now_iso())} · 도구: PVF {__version__}</div>")
    parts.append("<div class='notice'>본 보고서의 모든 파일은 원본 저장장치를 변경하지 않는 읽기 전용 방식으로 수집되었으며, 각 파일의 SHA-256/MD5 해시는 수집 직후 계산되었습니다. 감사 로그(audit.log)에 모든 작업이 시각과 함께 기록되어 있습니다.</div>")

    stats = case.stats()
    parts.append("<h2>요약</h2><div class='summary'>")
    parts.append(f"<div class='card'>전체 항목<b>{len(case.items)}</b></div>")
    for cat, n in sorted(stats.items(), key=lambda x: -x[1]):
        parts.append(f"<div class='card'>{e(CATEGORY_LABELS.get(cat, cat))}<b>{n}</b></div>")
    parts.append("</div>")

    if d.get("devices"):
        parts.append("<h2>기기 정보</h2>")
        for dev in d["devices"]:
            parts.append("<table class='kv'>")
            for k, v in dev.items():
                if isinstance(v, (dict, list)):
                    v = json.dumps(v, ensure_ascii=False)
                parts.append(f"<tr><td>{e(str(k))}</td><td class='mono'>{e(str(v))}</td></tr>")
            parts.append("</table><br>")

    if d.get("sources"):
        parts.append("<h2>수집 소스</h2><table><tr><th>종류</th><th>설명</th><th>기록 시각</th><th>추가 정보</th></tr>")
        for s in d["sources"]:
            extra = {k: v for k, v in s.items() if k not in ("kind", "description", "recorded_at")}
            parts.append(f"<tr><td>{e(s.get('kind', ''))}</td><td class='mono'>{e(str(s.get('description', '')))}</td><td>{e(s.get('recorded_at', ''))}</td><td class='mono'>{e(json.dumps(extra, ensure_ascii=False)) if extra else ''}</td></tr>")
        parts.append("</table>")

    parts.append("<h2>복구/수집 항목</h2>")
    if not case.items:
        parts.append("<p>수집된 항목이 없습니다.</p>")
    else:
        parts.append("<table><tr><th>ID</th><th>분류</th><th>파일명 / 원본 위치</th><th>크기</th><th>상태</th><th>포맷</th><th>시각</th><th>영상 정보</th><th>해시</th><th>썸네일</th><th>비고</th></tr>")
        for it in case.items:
            r = flatten(it)
            status_cls = "ok" if it.get("status") in ("complete", "copied") else "warn"
            info = " / ".join(x for x in (
                f"{r['duration_sec']}초" if r["duration_sec"] != "" else "",
                r["resolution"], r["video_codec"], r["device"], f"GPS {r['gps']}" if r["gps"] else "", r["playable"],
            ) if x)
            times = "<br>".join(x for x in (
                f"수정 {r['mtime']}" if r["mtime"] else "", f"생성 {r['creation_time']}" if r["creation_time"] else "",
            ) if x)
            thumb = f"<img class='thumb' src='{e(r['thumbnail'])}'>" if r["thumbnail"] else ""
            out = f"<br><span class='mono'>{e(r['output_path'])}</span>" if r["output_path"] else ""
            parts.append(
                f"<tr><td>{r['id']}</td><td><span class='badge'>{e(r['category'])}</span></td>"
                f"<td><b>{e(r['name'])}</b><br><span class='mono'>{e(r['origin'])}</span>{out}</td>"
                f"<td>{_fmt_size(r['size'])}</td><td><span class='badge {status_cls}'>{e(r['status'])}</span></td>"
                f"<td>{e(str(r['format']))}</td><td>{times}</td><td>{e(info)}</td>"
                f"<td class='mono'>SHA-256 {e(r['sha256'])}<br>MD5 {e(r['md5'])}</td><td>{thumb}</td><td>{e(r['notes'])}</td></tr>")
        parts.append("</table>")

    if d.get("notes"):
        parts.append("<h2>메모</h2><ul>")
        for n in d["notes"]:
            parts.append(f"<li>[{e(n.get('time', ''))}] {e(n.get('text', ''))}</li>")
        parts.append("</ul>")

    if os.path.exists(case.log_path):
        with open(case.log_path, "r", encoding="utf-8", errors="replace") as fh:
            log = fh.read()[-200_000:]
        parts.append(f"<h2>감사 로그</h2><pre>{e(log)}</pre>")
    parts.append("</body></html>")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(parts))


def write_reports(case: Case) -> dict[str, str]:
    paths = {
        "html": case.path("report.html"),
        "json": case.path("report.json"),
        "csv": case.path("report.csv"),
    }
    write_html(case, paths["html"])
    write_json(case, paths["json"])
    write_csv(case, paths["csv"])
    case.log(f"보고서 생성: {', '.join(os.path.basename(p) for p in paths.values())}")
    return paths
