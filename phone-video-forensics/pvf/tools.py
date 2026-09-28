"""외부 도구(ffmpeg/ffprobe) 탐색 및 재생 가능 여부 검증·썸네일 생성(선택 기능)."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from typing import Any, Optional

_CREATE_NO_WINDOW = 0x08000000 if sys.platform.startswith("win") else 0


def popen_kwargs() -> dict[str, Any]:
    kw: dict[str, Any] = {}
    if _CREATE_NO_WINDOW:
        kw["creationflags"] = _CREATE_NO_WINDOW
    return kw


def _exe(name: str) -> str:
    return name + (".exe" if sys.platform.startswith("win") else "")


def _search(name: str, explicit: Optional[str] = None) -> Optional[str]:
    cands: list[str] = []
    if explicit:
        cands.append(explicit)
        if os.path.isdir(explicit):
            cands.append(os.path.join(explicit, _exe(name)))
    env = os.environ.get("PVF_" + name.upper())
    if env:
        cands.append(env)
    w = shutil.which(name)
    if w:
        cands.append(w)
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for base in (os.getcwd(), here, os.path.dirname(sys.executable)):
        cands.append(os.path.join(base, _exe(name)))
        cands.append(os.path.join(base, "ffmpeg", "bin", _exe(name)))
        cands.append(os.path.join(base, "tools", _exe(name)))
    for c in cands:
        if c and os.path.isfile(c) and os.access(c, os.X_OK):
            return c
    if name == "ffmpeg":
        try:
            import imageio_ffmpeg  # type: ignore

            return imageio_ffmpeg.get_ffmpeg_exe()
        except Exception:
            return None
    return None


def find_ffmpeg(explicit: Optional[str] = None) -> Optional[str]:
    return _search("ffmpeg", explicit)


def find_ffprobe(explicit: Optional[str] = None) -> Optional[str]:
    return _search("ffprobe", explicit)


def probe_video(path: str, ffprobe: Optional[str] = None, timeout: int = 60) -> dict[str, Any]:
    """ffprobe 로 파일을 검사한다. 결과: {'playable': bool, 'error': str|None, 'streams': [...], 'format': {...}}"""
    exe = ffprobe or find_ffprobe()
    if not exe:
        return {"playable": None, "error": "ffprobe 없음"}
    try:
        cp = subprocess.run([exe, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", path],
                            capture_output=True, text=True, timeout=timeout, encoding="utf-8", errors="replace",
                            **popen_kwargs())
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"playable": None, "error": str(exc)}
    if cp.returncode != 0:
        return {"playable": False, "error": (cp.stderr or "").strip()[:500]}
    try:
        info = json.loads(cp.stdout or "{}")
    except json.JSONDecodeError:
        return {"playable": False, "error": "ffprobe 출력 해석 실패"}
    streams = info.get("streams", [])
    has_video = any(s.get("codec_type") == "video" for s in streams)
    fmt = info.get("format", {})
    out = {
        "playable": has_video,
        "error": None if has_video else "비디오 스트림 없음",
        "container": fmt.get("format_name"),
        "duration_sec": float(fmt["duration"]) if fmt.get("duration") else None,
        "streams": [
            {k: s.get(k) for k in ("codec_type", "codec_name", "width", "height", "r_frame_rate", "nb_frames")}
            for s in streams
        ],
        "tags": fmt.get("tags", {}),
    }
    return out


def make_thumbnail(path: str, out_path: str, ffmpeg: Optional[str] = None, at: float = 1.0,
                   width: int = 320, timeout: int = 120) -> bool:
    exe = ffmpeg or find_ffmpeg()
    if not exe:
        return False
    for ss in (at, 0):
        cmd = [exe, "-y", "-v", "error", "-ss", str(ss), "-i", path, "-frames:v", "1",
               "-vf", f"scale={width}:-2", out_path]
        try:
            cp = subprocess.run(cmd, capture_output=True, timeout=timeout, **popen_kwargs())
        except (OSError, subprocess.TimeoutExpired):
            return False
        if cp.returncode == 0 and os.path.exists(out_path) and os.path.getsize(out_path) > 0:
            return True
    return False


def open_in_file_manager(path: str) -> None:
    try:
        if sys.platform.startswith("win"):
            os.startfile(path)  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", path])
        else:
            subprocess.Popen(["xdg-open", path])
    except Exception:
        pass
