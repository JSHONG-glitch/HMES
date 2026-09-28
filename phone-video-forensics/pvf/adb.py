"""ADB(Android Debug Bridge) 래퍼: 기기 탐지, 셸 실행, 파일 전송, 루트/파티션 정보."""
from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from typing import Any, Iterator, Optional

from .tools import popen_kwargs


class AdbError(RuntimeError):
    pass


def find_adb(explicit: Optional[str] = None) -> Optional[str]:
    exe = "adb.exe" if sys.platform.startswith("win") else "adb"
    cands: list[str] = []
    if explicit:
        cands.append(explicit)
        cands.append(os.path.join(explicit, exe))
    if os.environ.get("PVF_ADB"):
        cands.append(os.environ["PVF_ADB"])
    w = shutil.which("adb")
    if w:
        cands.append(w)
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    home = os.path.expanduser("~")
    bases = [os.getcwd(), here, os.path.dirname(sys.executable)]
    for b in bases:
        cands.append(os.path.join(b, exe))
        cands.append(os.path.join(b, "platform-tools", exe))
    if sys.platform.startswith("win"):
        for env in ("LOCALAPPDATA", "ProgramFiles", "ProgramFiles(x86)", "USERPROFILE"):
            base = os.environ.get(env)
            if base:
                cands.append(os.path.join(base, "Android", "Sdk", "platform-tools", exe))
                cands.append(os.path.join(base, "Android", "platform-tools", exe))
                cands.append(os.path.join(base, "platform-tools", exe))
        cands += [r"C:\platform-tools\adb.exe", r"C:\adb\adb.exe", r"C:\Android\platform-tools\adb.exe"]
    else:
        cands += [os.path.join(home, "Android", "Sdk", "platform-tools", "adb"),
                  os.path.join(home, "Library", "Android", "sdk", "platform-tools", "adb"),
                  "/opt/android-sdk/platform-tools/adb", "/usr/lib/android-sdk/platform-tools/adb"]
    for c in cands:
        if c and os.path.isfile(c):
            return c
    return None


@dataclass
class Device:
    serial: str
    state: str
    model: str = ""
    product: str = ""
    device: str = ""
    transport_id: str = ""
    raw: str = ""

    @property
    def usable(self) -> bool:
        return self.state == "device"

    def describe(self) -> str:
        state = {"device": "연결됨", "unauthorized": "USB 디버깅 허용 필요", "offline": "오프라인",
                 "recovery": "리커버리", "sideload": "사이드로드", "no permissions": "권한 없음(udev)"}.get(self.state, self.state)
        return f"{self.serial}  [{state}]  {self.model or self.product}".strip()


def parse_devices(text: str) -> list[Device]:
    out: list[Device] = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("List of devices") or line.startswith("*"):
            continue
        parts = line.split()
        if len(parts) < 2:
            continue
        serial, state = parts[0], parts[1]
        if state == "no" and len(parts) > 2 and parts[2].startswith("permissions"):
            state = "no permissions"
        kv: dict[str, str] = {}
        for p in parts[2:]:
            if ":" in p:
                k, v = p.split(":", 1)
                kv[k] = v
        out.append(Device(serial=serial, state=state, model=kv.get("model", ""), product=kv.get("product", ""),
                          device=kv.get("device", ""), transport_id=kv.get("transport_id", ""), raw=line))
    return out


def parse_content_rows(text: str) -> list[dict[str, str]]:
    """`content query` 출력("Row: 0 a=1, b=x, y") 을 dict 목록으로 변환."""
    rows: list[dict[str, str]] = []
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("Row:"):
            continue
        body = line.split(" ", 2)[2] if line.count(" ") >= 2 else ""
        row: dict[str, str] = {}
        for chunk in re.split(r", (?=[A-Za-z_][A-Za-z0-9_]*=)", body):
            if "=" in chunk:
                k, v = chunk.split("=", 1)
                row[k.strip()] = v
        if row:
            rows.append(row)
    return rows


@dataclass
class Partition:
    name: str
    path: str
    size: Optional[int] = None
    mountpoint: str = ""
    fstype: str = ""
    note: str = ""


class Adb:
    def __init__(self, adb_path: Optional[str] = None, serial: Optional[str] = None, timeout: int = 120):
        self.path = find_adb(adb_path)
        if not self.path:
            raise AdbError("adb 실행 파일을 찾을 수 없습니다. Android platform-tools 를 설치하거나 경로를 지정하세요.")
        self.serial = serial
        self.timeout = timeout
        self.su_style: Optional[str] = None  # 'direct' | 'su -c' | 'su 0' | None(미확인) | 'none'(불가)

    # -------------------------------------------------------------- basic
    def _base(self) -> list[str]:
        cmd = [self.path]
        if self.serial:
            cmd += ["-s", self.serial]
        return cmd

    def run(self, *args: str, timeout: Optional[int] = None, check: bool = True, binary: bool = False,
            ) -> subprocess.CompletedProcess:
        cmd = self._base() + list(args)
        try:
            cp = subprocess.run(cmd, capture_output=True, timeout=timeout or self.timeout, **popen_kwargs(),
                                **({} if binary else {"text": True, "encoding": "utf-8", "errors": "replace"}))
        except subprocess.TimeoutExpired as exc:
            raise AdbError(f"adb 명령 시간 초과: {' '.join(args)[:100]}") from exc
        except OSError as exc:
            raise AdbError(f"adb 실행 실패: {exc}") from exc
        if check and cp.returncode != 0:
            err = cp.stderr if not binary else cp.stderr.decode("utf-8", "replace")
            raise AdbError(f"adb {' '.join(args)[:80]} 실패(rc={cp.returncode}): {err.strip()[:300]}")
        return cp

    def version(self) -> str:
        return self.run("version", check=False).stdout.strip().splitlines()[0] if self.path else ""

    def devices(self) -> list[Device]:
        return parse_devices(self.run("devices", "-l").stdout)

    def shell(self, cmd: str, timeout: Optional[int] = None, check: bool = False) -> str:
        cp = self.run("shell", cmd, timeout=timeout, check=check)
        return cp.stdout

    def shell_rc(self, cmd: str, timeout: Optional[int] = None) -> tuple[int, str, str]:
        cp = self.run("shell", cmd, timeout=timeout, check=False)
        return cp.returncode, cp.stdout, cp.stderr

    def exec_out(self, cmd: str, timeout: Optional[int] = None) -> bytes:
        cp = self.run("exec-out", cmd, timeout=timeout, check=False, binary=True)
        return cp.stdout

    def exec_out_popen(self, cmd: str) -> subprocess.Popen:
        return subprocess.Popen(self._base() + ["exec-out", cmd], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                **popen_kwargs())

    def pull(self, remote: str, local: str, timeout: Optional[int] = None) -> bool:
        os.makedirs(os.path.dirname(local) or ".", exist_ok=True)
        cp = self.run("pull", remote, local, timeout=timeout or 3600, check=False)
        return cp.returncode == 0 and os.path.exists(local)

    # ------------------------------------------------------------ queries
    def getprops(self) -> dict[str, str]:
        props: dict[str, str] = {}
        for m in re.finditer(r"^\[([^\]]+)\]: \[(.*)\]$", self.shell("getprop"), re.M):
            props[m.group(1)] = m.group(2)
        return props

    def detect_root(self) -> str:
        """루트 셸 획득 방법을 탐지한다. 'direct' | 'su -c' | 'su 0' | 'none'"""
        if self.shell("id", timeout=20).find("uid=0(") >= 0:
            self.su_style = "direct"
            return self.su_style
        for style, cmd in (("su -c", "su -c id"), ("su 0", "su 0 id")):
            try:
                out = self.shell(cmd, timeout=25)
            except AdbError:
                continue
            if "uid=0(" in out:
                self.su_style = style
                return style
        self.su_style = "none"
        return "none"

    def root_cmd(self, cmd: str) -> str:
        if self.su_style is None:
            self.detect_root()
        if self.su_style == "direct":
            return cmd
        if self.su_style == "su -c":
            return "su -c " + shlex.quote(cmd)
        if self.su_style == "su 0":
            return "su 0 sh -c " + shlex.quote(cmd)
        raise AdbError("루트 권한을 얻을 수 없습니다(su 없음). 논리 수집 또는 SD카드 리더 방식을 사용하세요.")

    def root_shell(self, cmd: str, timeout: Optional[int] = None) -> str:
        return self.shell(self.root_cmd(cmd), timeout=timeout)

    def root_exec_out_popen(self, cmd: str) -> subprocess.Popen:
        return self.exec_out_popen(self.root_cmd(cmd))

    def device_info(self) -> dict[str, Any]:
        p = self.getprops()
        info: dict[str, Any] = {
            "serial": self.serial or p.get("ro.serialno", ""),
            "manufacturer": p.get("ro.product.manufacturer", ""),
            "brand": p.get("ro.product.brand", ""),
            "model": p.get("ro.product.model", ""),
            "device": p.get("ro.product.device", ""),
            "android_version": p.get("ro.build.version.release", ""),
            "sdk": p.get("ro.build.version.sdk", ""),
            "build_id": p.get("ro.build.display.id", "") or p.get("ro.build.id", ""),
            "security_patch": p.get("ro.build.version.security_patch", ""),
            "crypto_state": p.get("ro.crypto.state", ""),
            "crypto_type": p.get("ro.crypto.type", ""),
            "build_type": p.get("ro.build.type", ""),
            "bootloader_locked": p.get("ro.boot.verifiedbootstate", ""),
        }
        info["root"] = self.detect_root()
        try:
            info["storage"] = self.storage_volumes()
        except AdbError:
            info["storage"] = []
        info["encryption_note"] = self.encryption_note(info)
        return info

    @staticmethod
    def encryption_note(info: dict[str, Any]) -> str:
        state, typ = info.get("crypto_state"), info.get("crypto_type")
        if state == "encrypted" and typ == "file":
            return ("내부 저장소가 파일 기반 암호화(FBE) 상태입니다. 루트 권한으로 userdata 파티션을 덤프해도 "
                    "삭제 파일의 원본 데이터는 암호문이라 카빙으로 복구할 수 없습니다. "
                    "MediaStore 휴지통·앱 휴지통 등 논리 수집과 (비암호화) SD카드 카빙을 권장합니다.")
        if state == "encrypted" and typ == "block":
            return ("내부 저장소가 전체 디스크 암호화(FDE) 상태입니다. 부팅·잠금 해제 후 dm-crypt 매핑 장치"
                    "(/dev/block/dm-N)를 덤프하면 복호화된 데이터를 얻을 수 있습니다(루트 필요).")
        if state == "unencrypted":
            return "내부 저장소가 암호화되지 않았습니다. 루트 권한이 있으면 userdata 파티션 카빙이 가능합니다."
        return "암호화 상태를 확인할 수 없습니다."

    def storage_volumes(self) -> list[dict[str, str]]:
        vols: list[dict[str, str]] = []
        out = self.shell("sm list-volumes public 2>/dev/null; sm list-volumes private 2>/dev/null")
        for line in out.splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[0] not in ("Error:",):
                vols.append({"id": parts[0], "state": parts[1], "fsuuid": parts[2] if len(parts) > 2 else ""})
        for line in self.shell("ls -1 /storage 2>/dev/null").splitlines():
            name = line.strip()
            if re.fullmatch(r"[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}", name):
                vols.append({"id": f"sdcard:{name}", "state": "mounted", "path": f"/storage/{name}"})
        return vols

    def storage_roots(self) -> list[str]:
        roots = []
        for cand in ("/storage/emulated/0", "/sdcard", "/mnt/sdcard"):
            if self.shell(f"[ -d {cand} ] && echo yes").strip() == "yes":
                roots.append(cand)
                break
        for line in self.shell("ls -1 /storage 2>/dev/null").splitlines():
            name = line.strip()
            if re.fullmatch(r"[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}", name):
                roots.append(f"/storage/{name}")
        return roots

    def list_partitions(self) -> list[Partition]:
        parts: dict[str, Partition] = {}
        sizes: dict[str, int] = {}
        majmin: dict[str, str] = {}
        for m in re.finditer(r"^\s*(\d+)\s+(\d+)\s+(\d+)\s+(\S+)\s*$", self.shell("cat /proc/partitions"), re.M):
            sizes[m.group(4)] = int(m.group(3)) * 1024
            majmin[f"{m.group(1)},{m.group(2)}"] = m.group(4)
        mounts: dict[str, tuple[str, str]] = {}
        for line in self.shell("cat /proc/mounts").splitlines():
            f = line.split()
            if len(f) >= 3 and f[0].startswith("/dev/block/"):
                dev = f[0]
                # vold 가 마운트한 외장 SD: /dev/block/vold/public:179,33 → 실제 장치 이름으로 변환
                mv = re.search(r"(?:public|private|emulated):(\d+,\d+)$", dev)
                if mv and mv.group(1) in majmin:
                    dev = "/dev/block/" + majmin[mv.group(1)]
                mounts[dev] = (f[1], f[2])
        by_name = ""
        for d in ("/dev/block/by-name", "/dev/block/bootdevice/by-name", "/dev/block/platform/*/by-name",
                  "/dev/block/platform/*/*/by-name"):
            try:
                by_name = self.root_shell(f"ls -l {d} 2>/dev/null") if self.su_style not in (None, "none") \
                    else self.shell(f"ls -l {d} 2>/dev/null")
            except AdbError:
                by_name = ""
            if "->" in by_name:
                break
        for m in re.finditer(r"(\S+)\s+->\s+(/dev/block/\S+)", by_name):
            name, target = m.group(1), m.group(2)
            base = os.path.basename(target)
            mp, fs = mounts.get(target, ("", ""))
            parts[name] = Partition(name=name, path=target, size=sizes.get(base), mountpoint=mp, fstype=fs)
        for target, (mp, fs) in mounts.items():
            if target not in {p.path for p in parts.values()}:
                base = os.path.basename(target)
                parts[base] = Partition(name=base, path=target, size=sizes.get(base), mountpoint=mp, fstype=fs)
        for name, size in sizes.items():
            if re.fullmatch(r"(mmcblk\d+|sd[a-z]+)", name) and name not in parts:
                parts[name] = Partition(name=name, path=f"/dev/block/{name}", size=size, note="전체 디스크")
        out = list(parts.values())
        for p in out:
            whole = " (전체 디스크)" if p.note == "전체 디스크" else ""
            if p.mountpoint == "/data":
                p.note = "userdata(내부 저장소)"
            elif p.mountpoint.startswith("/mnt/media_rw/") or p.mountpoint.startswith("/storage/"):
                p.note = "외장 SD카드(마운트됨)"
            elif re.fullmatch(r"mmcblk1(p\d+)?", p.name):
                p.note = "외장 SD카드(추정)" + whole
        out.sort(key=lambda p: (0 if "SD" in p.note else 1 if "userdata" in p.note else 2, p.name))
        return out

    def block_size(self, dev: str) -> Optional[int]:
        try:
            out = self.root_shell(f"blockdev --getsize64 {shlex.quote(dev)} 2>/dev/null").strip()
            return int(out) if out.isdigit() else None
        except AdbError:
            return None

    # --------------------------------------------------------- file utils
    def find_files(self, root: str, timeout: int = 900) -> list[str]:
        out = self.shell(f"find {shlex.quote(root)} -type f 2>/dev/null", timeout=timeout)
        return [l for l in out.splitlines() if l.startswith("/")]

    def stat_many(self, paths: list[str], max_cmd_len: int = 3500) -> dict[str, tuple[int, int]]:
        """{path: (size, mtime_epoch)} - adb 셸 명령 길이 제한을 넘지 않도록 배치 처리."""
        result: dict[str, tuple[int, int]] = {}
        batch: list[str] = []
        length = 0

        def flush() -> None:
            if not batch:
                return
            cmd = "stat -c '%s|%Y|%n' " + " ".join(batch) + " 2>/dev/null"
            for line in self.shell(cmd, timeout=300).splitlines():
                m = re.match(r"^(\d+)\|(\d+)\|(.*)$", line)
                if m:
                    result[m.group(3)] = (int(m.group(1)), int(m.group(2)))
            batch.clear()

        for p in paths:
            q = shlex.quote(p)
            if batch and length + len(q) + 1 > max_cmd_len:
                flush()
                length = 0
            batch.append(q)
            length += len(q) + 1
        flush()
        return result

    def head_bytes(self, path: str, n: int = 64) -> bytes:
        return self.exec_out(f"head -c {n} {shlex.quote(path)} 2>/dev/null", timeout=60)

    def sha256_remote(self, path: str) -> Optional[str]:
        out = self.shell(f"sha256sum {shlex.quote(path)} 2>/dev/null", timeout=600).strip()
        m = re.match(r"^([0-9a-f]{64})\s", out)
        return m.group(1) if m else None

    def content_query(self, uri: str, projection: list[str], where: Optional[str] = None,
                      extras: Optional[list[str]] = None) -> tuple[list[dict[str, str]], str]:
        cmd = f"content query --uri {shlex.quote(uri)} --projection {shlex.quote(':'.join(projection))}"
        if where:
            cmd += f" --where {shlex.quote(where)}"
        for ex in extras or []:
            cmd += f" --extra {shlex.quote(ex)}"
        rc, out, err = self.shell_rc(cmd, timeout=600)
        text = out + err
        if rc != 0 or "Error" in text[:200] or "Exception" in text[:300] or "usage:" in text[:200]:
            return [], text.strip()[:400]
        return parse_content_rows(out), ""

    # ------------------------------------------------------------ imaging
    def dump_block_device(self, dev: str, local_path: str, size: Optional[int] = None,
                          progress=None, cancel=None, bs: int = 4 * 1024 * 1024) -> dict[str, Any]:
        """루트 권한으로 블록 장치를 스트리밍 덤프하며 SHA-256/MD5 를 계산한다."""
        import hashlib

        cmd = f"dd if={shlex.quote(dev)} bs={bs} 2>/dev/null"
        proc = self.root_exec_out_popen(cmd)
        sha, md5 = hashlib.sha256(), hashlib.md5()
        total = 0
        os.makedirs(os.path.dirname(local_path) or ".", exist_ok=True)
        assert proc.stdout is not None
        with open(local_path, "wb") as fh:
            while True:
                b = proc.stdout.read(1024 * 1024)
                if not b:
                    break
                fh.write(b)
                sha.update(b)
                md5.update(b)
                total += len(b)
                if progress:
                    progress(total, size or 0, 0)
                if cancel and cancel():
                    proc.kill()
                    break
        proc.wait()
        err = proc.stderr.read().decode("utf-8", "replace") if proc.stderr else ""
        return {"bytes": total, "sha256": sha.hexdigest(), "md5": md5.hexdigest(), "rc": proc.returncode,
                "stderr": err.strip()[:500], "expected": size}
