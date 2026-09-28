"""Tkinter 기반 그래픽 화면. 작업은 백그라운드 스레드에서 실행되고 결과는 큐를 통해 화면에 반영된다."""
from __future__ import annotations

import os
import queue
import threading
import traceback
from typing import Any, Callable, Optional

try:
    import tkinter as tk
    from tkinter import filedialog, messagebox, scrolledtext, ttk
except ImportError as exc:  # pragma: no cover
    raise SystemExit("tkinter 를 불러올 수 없습니다. Python 설치 시 'tcl/tk' 옵션을 포함하세요.") from exc

from . import __version__
from .adb import Adb, AdbError, find_adb
from .case import CATEGORY_LABELS, Case
from .formats import FORMAT_LABELS, ParseContext
from .report import write_reports
from .tools import find_ffmpeg, find_ffprobe, open_in_file_manager
from .workflow import (SAMSUNG_GUIDE, connect, record_device, run_carve, run_image, run_ios, run_logical,
                       run_mediastore, run_root_db, run_scan_folder, run_verify)

STATUS_KR = {"complete": "완전", "partial": "부분(손상)", "copied": "복사됨", "record-only": "레코드만",
             "listed": "목록만", "missing": "파일 없음"}


def _fmt_size(n: Any) -> str:
    try:
        n = float(n)
    except (TypeError, ValueError):
        return ""
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:,.0f} {unit}" if unit == "B" else f"{n:,.1f} {unit}"
        n /= 1024
    return ""


class GuiProgress:
    def __init__(self, q: "queue.Queue[tuple]", cancel: threading.Event):
        self.q = q
        self.cancel = cancel

    def log(self, msg: str) -> None:
        self.q.put(("log", msg))

    def progress(self, done: int, total: int, msg: str = "") -> None:
        self.q.put(("progress", done, total, msg))

    def cancelled(self) -> bool:
        return self.cancel.is_set()


class App(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title(f"휴대폰 삭제 영상 포렌식 (PVF {__version__})")
        self.geometry("1180x800")
        self.minsize(960, 640)
        self.case: Optional[Case] = None
        self.adb: Optional[Adb] = None
        self.devices: list = []
        self.partitions: list = []
        self.backups: list = []
        self.q: "queue.Queue[tuple]" = queue.Queue()
        self.cancel_event = threading.Event()
        self.worker: Optional[threading.Thread] = None
        self._build()
        self.after(100, self._poll)

    # ------------------------------------------------------------ layout
    def _build(self) -> None:
        style = ttk.Style(self)
        try:
            style.theme_use("vista" if "vista" in style.theme_names() else "clam")
        except tk.TclError:
            pass
        top = ttk.LabelFrame(self, text="사건(케이스)")
        top.pack(fill="x", padx=8, pady=(8, 4))
        ttk.Label(top, text="사건 폴더").grid(row=0, column=0, padx=4, pady=4, sticky="w")
        self.case_var = tk.StringVar(value=os.path.join(os.getcwd(), "cases", "case_001"))
        ttk.Entry(top, textvariable=self.case_var, width=70).grid(row=0, column=1, padx=4, sticky="we")
        ttk.Button(top, text="찾아보기", command=self._browse_case).grid(row=0, column=2, padx=2)
        ttk.Label(top, text="조사자").grid(row=0, column=3, padx=(12, 4))
        self.examiner_var = tk.StringVar(value=os.environ.get("USERNAME") or os.environ.get("USER") or "")
        ttk.Entry(top, textvariable=self.examiner_var, width=16).grid(row=0, column=4, padx=4)
        ttk.Button(top, text="사건 열기/생성", command=self._open_case).grid(row=0, column=5, padx=4)
        self.case_status = ttk.Label(top, text="사건이 열려 있지 않습니다. 사건 폴더를 지정하고 [사건 열기/생성] 을 누르세요.",
                                     foreground="#8a4b00")
        self.case_status.grid(row=1, column=0, columnspan=6, padx=4, pady=(0, 4), sticky="w")
        top.columnconfigure(1, weight=1)

        self.nb = ttk.Notebook(self)
        self.nb.pack(fill="both", expand=True, padx=8, pady=4)
        self._build_device_tab()
        self._build_logical_tab()
        self._build_carve_tab()
        self._build_image_tab()
        self._build_ios_tab()
        self._build_results_tab()

        bottom = ttk.Frame(self)
        bottom.pack(fill="both", padx=8, pady=(0, 8))
        bar = ttk.Frame(bottom)
        bar.pack(fill="x")
        self.progress = ttk.Progressbar(bar, mode="determinate", maximum=1000)
        self.progress.pack(side="left", fill="x", expand=True, padx=(0, 6))
        self.status_var = tk.StringVar(value="대기")
        ttk.Label(bar, textvariable=self.status_var, width=48).pack(side="left")
        ttk.Button(bar, text="중지", command=self._cancel).pack(side="right")
        self.log_box = scrolledtext.ScrolledText(bottom, height=9, font=("Consolas", 9), state="disabled")
        self.log_box.pack(fill="both", expand=True, pady=(4, 0))

    def _tree(self, parent, cols: list[tuple[str, str, int]], height: int = 10) -> ttk.Treeview:
        frame = ttk.Frame(parent)
        frame.pack(fill="both", expand=True, padx=4, pady=4)
        tree = ttk.Treeview(frame, columns=[c[0] for c in cols], show="headings", height=height)
        for key, label, width in cols:
            tree.heading(key, text=label)
            tree.column(key, width=width, anchor="w", stretch=True)
        vs = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
        hs = ttk.Scrollbar(frame, orient="horizontal", command=tree.xview)
        tree.configure(yscrollcommand=vs.set, xscrollcommand=hs.set)
        tree.grid(row=0, column=0, sticky="nsew")
        vs.grid(row=0, column=1, sticky="ns")
        hs.grid(row=1, column=0, sticky="we")
        frame.rowconfigure(0, weight=1)
        frame.columnconfigure(0, weight=1)
        return tree

    # ------------------------------------------------------- device tab
    def _build_device_tab(self) -> None:
        f = ttk.Frame(self.nb)
        self.nb.add(f, text=" ① 휴대폰 연결 (USB) ")
        row = ttk.Frame(f)
        row.pack(fill="x", padx=4, pady=4)
        ttk.Label(row, text="adb 경로").pack(side="left")
        self.adb_var = tk.StringVar(value=find_adb() or "")
        ttk.Entry(row, textvariable=self.adb_var, width=60).pack(side="left", padx=4)
        ttk.Button(row, text="찾아보기", command=self._browse_adb).pack(side="left")
        ttk.Button(row, text="자동 탐색", command=lambda: self.adb_var.set(find_adb() or "")).pack(side="left", padx=4)
        ttk.Button(row, text="기기 검색", command=self._scan_devices).pack(side="left", padx=(16, 4))
        ttk.Button(row, text="기기 정보 확인", command=self._device_info).pack(side="left")
        self.dev_tree = self._tree(f, [("serial", "시리얼", 180), ("state", "상태", 150), ("model", "모델", 160),
                                       ("product", "제품", 160)], height=4)
        self.dev_info = scrolledtext.ScrolledText(f, height=9, font=("Consolas", 9))
        self.dev_info.pack(fill="both", expand=True, padx=4, pady=4)
        self.dev_info.insert("end", SAMSUNG_GUIDE)

    def _scan_devices(self) -> None:
        try:
            self.adb = Adb(self.adb_var.get() or None)
            self.adb_var.set(self.adb.path or "")
            self.devices = self.adb.devices()
        except AdbError as exc:
            messagebox.showerror("ADB 오류", str(exc))
            return
        self.dev_tree.delete(*self.dev_tree.get_children())
        for d in self.devices:
            state = {"device": "연결됨", "unauthorized": "USB 디버깅 허용 필요", "offline": "오프라인",
                     "no permissions": "권한 없음"}.get(d.state, d.state)
            self.dev_tree.insert("", "end", iid=d.serial, values=(d.serial, state, d.model, d.product))
        if self.devices:
            first = next((d for d in self.devices if d.usable), self.devices[0])
            self.dev_tree.selection_set(first.serial)
            self._log(f"기기 {len(self.devices)}대 인식: " + "; ".join(d.describe() for d in self.devices))
        else:
            self._log("연결된 기기가 없습니다. USB 케이블과 'USB 디버깅' 설정을 확인하세요.")
            messagebox.showinfo("기기 없음", "연결된 Android 기기가 없습니다.\n\n" + SAMSUNG_GUIDE)

    def _selected_serial(self) -> Optional[str]:
        sel = self.dev_tree.selection()
        return sel[0] if sel else None

    def _device_info(self) -> None:
        serial = self._selected_serial()
        if not serial:
            self._scan_devices()
            serial = self._selected_serial()
            if not serial:
                return

        def job(prog: GuiProgress) -> None:
            adb, dev = connect(self.adb_var.get() or None, serial)
            self.adb = adb
            info = adb.device_info()
            lines = [f"{k:18}: {v}" for k, v in info.items() if k != "encryption_note"]
            lines.append("")
            lines.append(info.get("encryption_note", ""))
            self.q.put(("devinfo", "\n".join(lines)))
            if self.case:
                record_device(self.case, adb, dev, prog)

        self._run_job("기기 정보", job)

    # ------------------------------------------------------ logical tab
    def _build_logical_tab(self) -> None:
        f = ttk.Frame(self.nb)
        self.nb.add(f, text=" ② 삭제 흔적 수집 (권장, 루트 불필요) ")
        ttk.Label(f, justify="left", text=(
            "휴대폰 저장소에서 갤러리/내 파일 휴지통(.trashed-*, 30일 보관), 앱 휴지통 폴더, LOST.DIR, 숨김 폴더 영상, "
            "썸네일 캐시를 찾아 사건 폴더로 복사하고 해시를 기록합니다.\n"
            "이어서 MediaStore(미디어 DB) 레코드를 조회해 휴지통 상태·파일 없는 레코드·고아 썸네일(삭제된 영상의 흔적)을 기록합니다.")
                  ).pack(anchor="w", padx=6, pady=(6, 2))
        opts = ttk.Frame(f)
        opts.pack(fill="x", padx=4, pady=4)
        self.opt_copy = tk.BooleanVar(value=True)
        self.opt_thumbs = tk.BooleanVar(value=False)
        self.opt_ms = tk.BooleanVar(value=True)
        self.opt_rootdb = tk.BooleanVar(value=True)
        self.opt_verify_logical = tk.BooleanVar(value=bool(find_ffmpeg()))
        for text, var in (("파일 복사(사건 폴더로 보존)", self.opt_copy), ("썸네일 캐시도 복사", self.opt_thumbs),
                          ("MediaStore 분석", self.opt_ms), ("루트 가능 시 external.db 추출", self.opt_rootdb),
                          ("재생 검증·썸네일 생성(ffmpeg)", self.opt_verify_logical)):
            ttk.Checkbutton(opts, text=text, variable=var).pack(side="left", padx=6)
        ttk.Button(opts, text="▶ 수집 시작", command=self._start_logical).pack(side="right", padx=6)
        self.logical_tree = self._tree(f, [("cat", "분류", 170), ("name", "파일명", 220), ("origin", "원본 위치", 380),
                                           ("size", "크기", 90), ("status", "상태", 90), ("info", "영상 정보", 200)])

    def _start_logical(self) -> None:
        case = self._require_case()
        if not case:
            return
        serial = self._selected_serial()

        def job(prog: GuiProgress) -> None:
            adb, dev = connect(self.adb_var.get() or None, serial)
            self.adb = adb
            prog.log(f"연결된 기기: {dev.describe()}")
            record_device(case, adb, dev, prog)
            items, paths = run_logical(case, adb, copy=self.opt_copy.get(), copy_thumbnails=self.opt_thumbs.get(),
                                       prog=prog)
            if self.opt_ms.get() and not prog.cancelled():
                run_mediastore(case, adb, paths, prog)
                if self.opt_rootdb.get():
                    try:
                        run_root_db(case, adb, paths, prog)
                    except AdbError as exc:
                        prog.log(f"루트 DB 분석 건너뜀: {exc}")
            if self.opt_verify_logical.get() and not prog.cancelled():
                run_verify(case, items, thumbnails=True, prog=prog)
            r = write_reports(case)
            prog.log(f"보고서 생성: {r['html']}")
            self.q.put(("fill", self.logical_tree, [i.id for i in items]))

        self._run_job("삭제 흔적 수집", job)

    # -------------------------------------------------------- carve tab
    def _build_carve_tab(self) -> None:
        f = ttk.Frame(self.nb)
        self.nb.add(f, text=" ③ 카빙 (SD카드/이미지에서 삭제 영상 복구) ")
        ttk.Label(f, justify="left", text=(
            "저장장치의 비할당 영역을 바이트 단위로 스캔해 삭제된 영상(MP4/MOV/3GP/AVI/MKV/WebM/FLV/WMV)을 복구합니다.\n"
            "대상: microSD 카드(카드 리더로 PC 연결 → '물리 디스크' 선택), 또는 다른 도구/④에서 만든 이미지 파일(.img/.dd/.bin).\n"
            "※ 삼성 내부 저장소는 파일 기반 암호화(FBE)라 원시 카빙이 불가하며, Windows 물리 디스크 접근은 관리자 권한으로 실행해야 합니다.")
                  ).pack(anchor="w", padx=6, pady=(6, 2))
        row = ttk.Frame(f)
        row.pack(fill="x", padx=4, pady=4)
        ttk.Label(row, text="소스").pack(side="left")
        self.carve_src = tk.StringVar()
        ttk.Entry(row, textvariable=self.carve_src, width=70).pack(side="left", padx=4, fill="x", expand=True)
        ttk.Button(row, text="이미지 파일...", command=self._browse_image).pack(side="left", padx=2)
        ttk.Button(row, text="물리 디스크(SD카드)...", command=self._pick_disk).pack(side="left", padx=2)
        opts = ttk.Frame(f)
        opts.pack(fill="x", padx=4, pady=2)
        ttk.Label(opts, text="포맷:").pack(side="left")
        self.fmt_vars: dict[str, tk.BooleanVar] = {}
        for key, label in FORMAT_LABELS.items():
            v = tk.BooleanVar(value=True)
            self.fmt_vars[key] = v
            ttk.Checkbutton(opts, text=label.split(" (")[0], variable=v).pack(side="left", padx=4)
        opts2 = ttk.Frame(f)
        opts2.pack(fill="x", padx=4, pady=2)
        self.opt_thorough = tk.BooleanVar(value=False)
        self.opt_images = tk.BooleanVar(value=False)
        self.opt_audio = tk.BooleanVar(value=False)
        self.opt_verify_carve = tk.BooleanVar(value=bool(find_ffmpeg()))
        ttk.Checkbutton(opts2, text="정밀 스캔(파일 내부까지, 느림)", variable=self.opt_thorough).pack(side="left", padx=4)
        ttk.Checkbutton(opts2, text="이미지(HEIC) 포함", variable=self.opt_images).pack(side="left", padx=4)
        ttk.Checkbutton(opts2, text="오디오(M4A) 포함", variable=self.opt_audio).pack(side="left", padx=4)
        ttk.Checkbutton(opts2, text="재생 검증·썸네일(ffmpeg)", variable=self.opt_verify_carve).pack(side="left", padx=4)
        ttk.Label(opts2, text="길이 미상 파일 상한(GB)").pack(side="left", padx=(12, 2))
        self.max_size = tk.DoubleVar(value=2.0)
        ttk.Spinbox(opts2, from_=0.1, to=64, increment=0.5, textvariable=self.max_size, width=6).pack(side="left")
        ttk.Button(opts2, text="▶ 카빙 시작", command=self._start_carve).pack(side="right", padx=6)
        self.carve_tree = self._tree(f, [("name", "복구 파일", 260), ("origin", "오프셋", 160), ("size", "크기", 90),
                                         ("status", "상태", 90), ("info", "영상 정보", 300), ("notes", "비고", 260)])

    def _browse_image(self) -> None:
        p = filedialog.askopenfilename(title="이미지 파일 선택",
                                       filetypes=[("디스크 이미지", "*.img *.dd *.bin *.raw *.001 *.iso *.e01"), ("모든 파일", "*.*")])
        if p:
            self.carve_src.set(p)

    def _pick_disk(self) -> None:
        from .disks import describe, list_disks

        disks = list_disks()
        if not disks:
            messagebox.showwarning("디스크 없음", "디스크 목록을 가져오지 못했습니다. 경로를 직접 입력하세요.\n"
                                   r"예) Windows: \\.\PhysicalDrive2 또는 \\.\E:   Linux: /dev/sdb")
            return
        win = tk.Toplevel(self)
        win.title("물리 디스크 선택 (SD카드 리더 확인)")
        win.geometry("760x320")
        lb = tk.Listbox(win, font=("Consolas", 10))
        lb.pack(fill="both", expand=True, padx=8, pady=8)
        for d in disks:
            lb.insert("end", describe(d))
        ttk.Label(win, text="※ 시스템 디스크(C:)가 아닌, 용량이 SD카드와 일치하는 항목을 선택하세요. Windows 는 관리자 권한 필요.",
                  foreground="#8a4b00").pack(anchor="w", padx=8)

        def ok() -> None:
            sel = lb.curselection()
            if sel:
                self.carve_src.set(disks[sel[0]]["path"])
            win.destroy()

        ttk.Button(win, text="선택", command=ok).pack(pady=6)

    def _start_carve(self) -> None:
        case = self._require_case()
        if not case:
            return
        src = self.carve_src.get().strip()
        if not src:
            messagebox.showwarning("소스 없음", "이미지 파일 또는 물리 디스크를 지정하세요.")
            return
        formats = [k for k, v in self.fmt_vars.items() if v.get()] or None
        ctx = ParseContext(include_images=self.opt_images.get(), include_audio=self.opt_audio.get(),
                           max_size=int(self.max_size.get() * 1024 ** 3), min_size=4096)
        thorough, verify = self.opt_thorough.get(), self.opt_verify_carve.get()

        def job(prog: GuiProgress) -> None:
            items = run_carve(case, src, formats=formats, thorough=thorough, ctx=ctx, verify=verify,
                              thumbnails=verify, prog=prog)
            r = write_reports(case)
            prog.log(f"복구 파일 {len(items)}개. 보고서: {r['html']}")
            self.q.put(("fill", self.carve_tree, [i.id for i in items]))

        self._run_job("카빙", job)

    # -------------------------------------------------------- image tab
    def _build_image_tab(self) -> None:
        f = ttk.Frame(self.nb)
        self.nb.add(f, text=" ④ 파티션 덤프 (루트 필요) ")
        ttk.Label(f, justify="left", foreground="#8a4b00", text=(
            "루트 권한이 있는 기기(커스텀 ROM, 에뮬레이터, 이미 루팅된 기기)에서만 동작합니다.\n"
            "삼성 갤럭시는 부트로더 언락/루팅 시 Knox 가 기기를 초기화하므로 복구 대상 휴대폰에서는 절대 루팅하지 마세요.\n"
            "내부 저장소가 FBE 암호화이면 덤프해도 카빙이 불가합니다. 비암호화 외장 SD카드(mmcblk1 등)는 덤프 후 카빙이 가능합니다.")
                  ).pack(anchor="w", padx=6, pady=(6, 2))
        row = ttk.Frame(f)
        row.pack(fill="x", padx=4, pady=4)
        ttk.Button(row, text="파티션 조회", command=self._list_partitions).pack(side="left")
        self.opt_carve_after = tk.BooleanVar(value=True)
        ttk.Checkbutton(row, text="덤프 후 바로 카빙", variable=self.opt_carve_after).pack(side="left", padx=12)
        ttk.Button(row, text="▶ 선택 파티션 덤프", command=self._start_image).pack(side="right", padx=6)
        self.part_tree = self._tree(f, [("name", "이름", 160), ("path", "장치 경로", 300), ("size", "크기", 100),
                                        ("mount", "마운트", 160), ("fs", "FS", 70), ("note", "비고", 200)])

    def _list_partitions(self) -> None:
        serial = self._selected_serial()

        def job(prog: GuiProgress) -> None:
            adb, dev = connect(self.adb_var.get() or None, serial)
            self.adb = adb
            root = adb.detect_root()
            prog.log(f"루트 권한: {root}")
            self.partitions = adb.list_partitions()
            self.q.put(("partitions", self.partitions))

        self._run_job("파티션 조회", job)

    def _start_image(self) -> None:
        case = self._require_case()
        if not case:
            return
        sel = self.part_tree.selection()
        if not sel:
            messagebox.showwarning("선택 없음", "덤프할 파티션을 선택하세요.")
            return
        p = next((x for x in self.partitions if x.path == sel[0]), None)
        if not p:
            return
        if not messagebox.askyesno("확인", f"{p.name} ({p.path}, {_fmt_size(p.size)}) 를 사건 폴더로 덤프합니다.\n"
                                           "이미지 크기만큼 PC 디스크 공간이 필요합니다. 계속할까요?"):
            return
        serial = self._selected_serial()
        carve_after = self.opt_carve_after.get()

        def job(prog: GuiProgress) -> None:
            adb, dev = connect(self.adb_var.get() or None, serial)
            self.adb = adb
            record_device(case, adb, dev, prog)
            out = run_image(case, adb, p.path, prog, name=p.name)
            if carve_after and not prog.cancelled():
                items = run_carve(case, out, verify=bool(find_ffmpeg()), thumbnails=bool(find_ffmpeg()), prog=prog)
                self.q.put(("fill", self.carve_tree, [i.id for i in items]))
            write_reports(case)

        self._run_job("파티션 덤프", job)

    # ---------------------------------------------------------- ios tab
    def _build_ios_tab(self) -> None:
        f = ttk.Frame(self.nb)
        self.nb.add(f, text=" ⑤ iOS 백업 ")
        ttk.Label(f, justify="left", text=(
            "아이폰은 PC 의 iTunes/Finder 백업(암호화 해제 상태)에서 사진 앱 '최근 삭제된 항목'의 영상을 추출합니다.")
                  ).pack(anchor="w", padx=6, pady=(6, 2))
        row = ttk.Frame(f)
        row.pack(fill="x", padx=4, pady=4)
        ttk.Button(row, text="백업 자동 탐색", command=self._find_backups).pack(side="left")
        self.ios_path = tk.StringVar()
        ttk.Entry(row, textvariable=self.ios_path, width=60).pack(side="left", padx=4, fill="x", expand=True)
        ttk.Button(row, text="찾아보기", command=self._browse_ios).pack(side="left")
        self.opt_ios_hidden = tk.BooleanVar(value=False)
        ttk.Checkbutton(row, text="가려진 항목 포함", variable=self.opt_ios_hidden).pack(side="left", padx=8)
        ttk.Button(row, text="▶ 분석 시작", command=self._start_ios).pack(side="right", padx=6)
        self.ios_tree = self._tree(f, [("path", "백업 폴더", 420), ("device", "기기", 160), ("ver", "iOS", 70),
                                       ("date", "마지막 백업", 160), ("enc", "암호화", 90)], height=5)
        self.ios_tree.bind("<<TreeviewSelect>>", lambda e: self._ios_selected())

    def _find_backups(self) -> None:
        from .ios_backup import list_backups

        self.backups = list_backups()
        self.ios_tree.delete(*self.ios_tree.get_children())
        for b in self.backups:
            self.ios_tree.insert("", "end", iid=b["path"], values=(b["path"], b["device_name"], b["ios_version"],
                                                                     b["last_backup"], "예" if b["encrypted"] else "아니오"))
        if not self.backups:
            messagebox.showinfo("백업 없음", "iTunes/Finder 백업을 찾지 못했습니다. 백업 폴더를 직접 지정하세요.")

    def _ios_selected(self) -> None:
        sel = self.ios_tree.selection()
        if sel:
            self.ios_path.set(sel[0])

    def _browse_ios(self) -> None:
        p = filedialog.askdirectory(title="iOS 백업 폴더(UDID 폴더) 선택")
        if p:
            self.ios_path.set(p)

    def _start_ios(self) -> None:
        case = self._require_case()
        if not case:
            return
        path = self.ios_path.get().strip()
        if not path:
            messagebox.showwarning("경로 없음", "백업 폴더를 지정하세요.")
            return
        hidden = self.opt_ios_hidden.get()

        def job(prog: GuiProgress) -> None:
            summary = run_ios(case, path, copy=True, include_hidden=hidden, prog=prog)
            prog.log(f"iOS 분석 결과: {summary}")
            write_reports(case)

        self._run_job("iOS 백업 분석", job)

    # ------------------------------------------------------ results tab
    def _build_results_tab(self) -> None:
        f = ttk.Frame(self.nb)
        self.nb.add(f, text=" ⑥ 결과 / 보고서 ")
        row = ttk.Frame(f)
        row.pack(fill="x", padx=4, pady=4)
        ttk.Button(row, text="새로고침", command=self._refresh_results).pack(side="left")
        ttk.Button(row, text="보고서 생성(HTML/CSV/JSON)", command=self._make_report).pack(side="left", padx=4)
        ttk.Button(row, text="보고서 열기", command=lambda: self._open(self.case.path("report.html") if self.case else "")).pack(side="left")
        ttk.Button(row, text="사건 폴더 열기", command=lambda: self._open(self.case.root if self.case else "")).pack(side="left", padx=4)
        ttk.Button(row, text="PC 폴더(SD카드 드라이브) 스캔...", command=self._scan_folder).pack(side="right", padx=4)
        self.res_tree = self._tree(f, [("id", "ID", 40), ("cat", "분류", 170), ("name", "파일명", 220),
                                       ("origin", "원본 위치", 320), ("size", "크기", 90), ("status", "상태", 90),
                                       ("info", "영상 정보", 220), ("hash", "SHA-256", 200), ("notes", "비고", 200)])
        self.res_tree.bind("<Double-1>", lambda e: self._open_selected_item())
        self.summary_var = tk.StringVar(value="")
        ttk.Label(f, textvariable=self.summary_var).pack(anchor="w", padx=6, pady=(0, 4))

    def _scan_folder(self) -> None:
        case = self._require_case()
        if not case:
            return
        p = filedialog.askdirectory(title="스캔할 폴더(SD카드 드라이브, 백업 폴더 등)")
        if not p:
            return

        def job(prog: GuiProgress) -> None:
            items = run_scan_folder(case, p, copy=True, prog=prog)
            if find_ffmpeg():
                run_verify(case, items, thumbnails=True, prog=prog)
            write_reports(case)
            self.q.put(("fill", self.logical_tree, [i.id for i in items]))

        self._run_job("폴더 스캔", job)

    def _item_rows(self, ids: Optional[list[int]] = None) -> list[dict]:
        if not self.case:
            return []
        items = self.case.items
        if ids is not None:
            wanted = set(ids)
            items = [i for i in items if i["id"] in wanted]
        return items

    @staticmethod
    def _info_text(it: dict) -> str:
        m = it.get("metadata") or {}
        parts = []
        if m.get("duration_sec") not in (None, ""):
            parts.append(f"{m['duration_sec']}초")
        if m.get("width") and m.get("height"):
            parts.append(f"{m['width']}x{m['height']}")
        if m.get("video_codec"):
            parts.append(str(m["video_codec"]))
        if m.get("creation_time"):
            parts.append(f"생성 {m['creation_time']}")
        if m.get("device_model"):
            parts.append(str(m["device_model"]))
        if m.get("playable") is not None:
            parts.append("재생 가능" if m["playable"] else "재생 불가")
        return " / ".join(parts)

    def _fill_tree(self, tree: ttk.Treeview, ids: Optional[list[int]]) -> None:
        tree.delete(*tree.get_children())
        for it in self._item_rows(ids):
            info = self._info_text(it)
            status = STATUS_KR.get(it.get("status", ""), it.get("status", ""))
            cat = CATEGORY_LABELS.get(it.get("category", ""), it.get("category", ""))
            notes = "; ".join(it.get("notes") or [])
            if tree is self.res_tree:
                vals = (it["id"], cat, it.get("name", ""), it.get("origin", ""), _fmt_size(it.get("size")), status,
                        info, (it.get("sha256") or "")[:16], notes)
            elif tree is self.carve_tree:
                vals = (it.get("name", ""), it.get("origin", ""), _fmt_size(it.get("size")), status, info, notes)
            else:
                vals = (cat, it.get("name", ""), it.get("origin", ""), _fmt_size(it.get("size")), status, info)
            tree.insert("", "end", iid=str(it["id"]), values=vals)

    def _refresh_results(self) -> None:
        if not self.case:
            return
        self._fill_tree(self.res_tree, None)
        stats = self.case.stats()
        self.summary_var.set("항목 " + str(len(self.case.items)) + "개: " + ", ".join(
            f"{CATEGORY_LABELS.get(k, k)} {v}" for k, v in stats.items()))

    def _open_selected_item(self) -> None:
        sel = self.res_tree.selection()
        if not sel or not self.case:
            return
        it = next((i for i in self.case.items if str(i["id"]) == sel[0]), None)
        if it and it.get("output_path"):
            p = it["output_path"]
            self._open(os.path.dirname(p if os.path.isabs(p) else self.case.path(p)))

    def _make_report(self) -> None:
        if not self.case:
            messagebox.showwarning("사건 없음", "먼저 사건을 열어주세요.")
            return
        r = write_reports(self.case)
        self._log(f"보고서 생성: {r['html']}")
        self._refresh_results()
        if messagebox.askyesno("보고서", "보고서를 생성했습니다. 브라우저로 열까요?"):
            self._open(r["html"])

    # --------------------------------------------------------- helpers
    def _browse_case(self) -> None:
        p = filedialog.askdirectory(title="사건 폴더 선택(없으면 새로 만듭니다)")
        if p:
            self.case_var.set(p)

    def _browse_adb(self) -> None:
        p = filedialog.askopenfilename(title="adb 실행 파일", filetypes=[("adb", "adb.exe adb"), ("모든 파일", "*.*")])
        if p:
            self.adb_var.set(p)

    def _open_case(self) -> Optional[Case]:
        path = self.case_var.get().strip()
        if not path:
            messagebox.showwarning("경로 없음", "사건 폴더를 입력하세요.")
            return None
        try:
            self.case = Case(path, examiner=self.examiner_var.get().strip() or None)
        except OSError as exc:
            messagebox.showerror("오류", f"사건 폴더를 만들 수 없습니다: {exc}")
            return None
        self.case_status.configure(text=f"사건 열림: {self.case.root}  (항목 {len(self.case.items)}개)", foreground="#106b3c")
        self._log(f"사건 열림: {self.case.root}")
        self._refresh_results()
        return self.case

    def _require_case(self) -> Optional[Case]:
        return self.case or self._open_case()

    def _open(self, path: str) -> None:
        if path and os.path.exists(path):
            open_in_file_manager(path)

    def _log(self, msg: str) -> None:
        self.log_box.configure(state="normal")
        self.log_box.insert("end", msg + "\n")
        self.log_box.see("end")
        self.log_box.configure(state="disabled")

    def _cancel(self) -> None:
        if self.worker and self.worker.is_alive():
            self.cancel_event.set()
            self._log("중지 요청... 진행 중인 단계가 끝나면 멈춥니다.")

    def _run_job(self, name: str, fn: Callable[[GuiProgress], None]) -> None:
        if self.worker and self.worker.is_alive():
            messagebox.showwarning("작업 중", "다른 작업이 진행 중입니다. 완료 후 다시 시도하세요.")
            return
        self.cancel_event.clear()
        prog = GuiProgress(self.q, self.cancel_event)
        self.status_var.set(f"{name} 진행 중...")
        self._log(f"=== {name} 시작 ===")

        def target() -> None:
            try:
                fn(prog)
                self.q.put(("done", name, None))
            except Exception as exc:  # noqa: BLE001 - 사용자에게 모든 오류를 보여준다
                self.q.put(("done", name, f"{exc}\n\n{traceback.format_exc(limit=3)}"))

        self.worker = threading.Thread(target=target, daemon=True)
        self.worker.start()

    def _poll(self) -> None:
        try:
            while True:
                msg = self.q.get_nowait()
                kind = msg[0]
                if kind == "log":
                    self._log(msg[1])
                elif kind == "progress":
                    _, done, total, text = msg
                    if total:
                        self.progress.configure(mode="determinate", value=min(1000, done * 1000 // max(total, 1)))
                        self.status_var.set(f"{text} {done * 100 // max(total, 1)}%")
                    else:
                        self.status_var.set(f"{text} {done:,}")
                elif kind == "devinfo":
                    self.dev_info.delete("1.0", "end")
                    self.dev_info.insert("end", msg[1])
                elif kind == "partitions":
                    self.part_tree.delete(*self.part_tree.get_children())
                    for p in msg[1]:
                        self.part_tree.insert("", "end", iid=p.path, values=(p.name, p.path, _fmt_size(p.size),
                                                                             p.mountpoint, p.fstype, p.note))
                elif kind == "fill":
                    self._fill_tree(msg[1], msg[2])
                    self._refresh_results()
                elif kind == "done":
                    _, name, err = msg
                    self.progress.configure(value=0)
                    if err:
                        self.status_var.set(f"{name} 실패")
                        self._log(f"[오류] {err.strip()}")
                        messagebox.showerror(f"{name} 실패", err.split("\n")[0])
                    else:
                        self.status_var.set(f"{name} 완료")
                        self._log(f"=== {name} 완료 ===")
                    self._refresh_results()
                    if self.case:
                        self.case_status.configure(text=f"사건 열림: {self.case.root}  (항목 {len(self.case.items)}개)")
        except queue.Empty:
            pass
        self.after(100, self._poll)


def main() -> int:
    app = App()
    if not find_adb():
        app.after(500, lambda: messagebox.showwarning(
            "adb 없음", "adb(Android platform-tools)를 찾지 못했습니다.\n"
                        "https://developer.android.com/tools/releases/platform-tools 에서 내려받아 압축을 풀고\n"
                        "'platform-tools' 폴더를 이 프로그램 폴더 안에 두거나, ① 탭에서 adb 경로를 지정하세요.\n"
                        "(카빙·폴더 스캔·iOS 백업 분석은 adb 없이도 동작합니다)"))
    app.mainloop()
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
