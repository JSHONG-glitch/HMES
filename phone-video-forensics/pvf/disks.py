"""PC 에 연결된 물리 디스크/볼륨 목록(SD카드 리더 등) - 카빙 소스 선택용."""
from __future__ import annotations

import json
import plistlib
import subprocess
import sys
from typing import Any

from .tools import popen_kwargs


def _run(cmd: list[str], timeout: int = 60) -> str:
    try:
        cp = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, encoding="utf-8",
                            errors="replace", **popen_kwargs())
        return cp.stdout if cp.returncode == 0 else ""
    except (OSError, subprocess.TimeoutExpired):
        return ""


def _windows() -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    txt = _run(["powershell", "-NoProfile", "-Command",
                "Get-Disk | Select-Object Number,FriendlyName,Size,BusType | ConvertTo-Json -Compress"])
    try:
        data = json.loads(txt) if txt.strip() else []
    except json.JSONDecodeError:
        data = []
    if isinstance(data, dict):
        data = [data]
    for d in data:
        if d.get("Number") is None:
            continue
        out.append({"path": rf"\\.\PhysicalDrive{d['Number']}", "model": d.get("FriendlyName", ""),
                    "size": d.get("Size"), "bus": str(d.get("BusType", "")), "kind": "disk"})
    if not out:
        txt = _run(["wmic", "diskdrive", "get", "DeviceID,Model,Size,InterfaceType", "/format:csv"])
        for line in txt.splitlines()[1:]:
            parts = line.strip().split(",")
            if len(parts) >= 5 and parts[1].startswith("\\\\"):
                out.append({"path": parts[1], "model": parts[3], "size": int(parts[4]) if parts[4].isdigit() else None,
                            "bus": parts[2], "kind": "disk"})
    txt = _run(["powershell", "-NoProfile", "-Command",
                "Get-Volume | Where-Object DriveLetter | Select-Object DriveLetter,FileSystemLabel,FileSystem,Size,DriveType | ConvertTo-Json -Compress"])
    try:
        vols = json.loads(txt) if txt.strip() else []
    except json.JSONDecodeError:
        vols = []
    if isinstance(vols, dict):
        vols = [vols]
    for v in vols:
        letter = v.get("DriveLetter")
        if not letter:
            continue
        out.append({"path": rf"\\.\{letter}:", "model": f"{v.get('FileSystemLabel') or ''} ({v.get('FileSystem') or ''})",
                    "size": v.get("Size"), "bus": str(v.get("DriveType", "")), "kind": "volume"})
    return out


def _linux() -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    txt = _run(["lsblk", "-J", "-b", "-o", "NAME,SIZE,TYPE,MODEL,TRAN,MOUNTPOINT,RM"])
    try:
        data = json.loads(txt) if txt.strip() else {}
    except json.JSONDecodeError:
        data = {}

    def walk(nodes, parent_model=""):
        for n in nodes or []:
            model = n.get("model") or parent_model or ""
            out.append({"path": f"/dev/{n['name']}", "model": model, "size": int(n["size"]) if n.get("size") else None,
                        "bus": n.get("tran") or ("removable" if n.get("rm") else ""), "kind": n.get("type", ""),
                        "mount": n.get("mountpoint") or ""})
            walk(n.get("children"), model)

    walk(data.get("blockdevices"))
    return out


def _macos() -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    try:
        cp = subprocess.run(["diskutil", "list", "-plist"], capture_output=True, timeout=60)
        data = plistlib.loads(cp.stdout) if cp.returncode == 0 else {}
    except Exception:
        data = {}
    for d in data.get("AllDisksAndPartitions", []):
        out.append({"path": f"/dev/r{d.get('DeviceIdentifier')}", "model": d.get("Content", ""),
                    "size": d.get("Size"), "bus": "", "kind": "disk"})
        for p in d.get("Partitions", []):
            out.append({"path": f"/dev/r{p.get('DeviceIdentifier')}", "model": p.get("VolumeName") or p.get("Content", ""),
                        "size": p.get("Size"), "bus": "", "kind": "part", "mount": p.get("MountPoint", "")})
    return out


def list_disks() -> list[dict[str, Any]]:
    if sys.platform.startswith("win"):
        return _windows()
    if sys.platform == "darwin":
        return _macos()
    return _linux()


def describe(d: dict[str, Any]) -> str:
    size = d.get("size")
    if size:
        gb = size / 1024 ** 3
        size_s = f"{gb:,.1f} GB"
    else:
        size_s = "?"
    extra = f" [{d['mount']}]" if d.get("mount") else ""
    return f"{d['path']}  {size_s:>10}  {d.get('kind', '')}  {d.get('bus', '')}  {d.get('model', '')}{extra}"
