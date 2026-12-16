"""《失落星船：马拉松》摇篮经验自动转化助手 - 多方案适配 & 高分屏自适应 GUI 主程序。
作者：杜兰达尔
"""

from __future__ import annotations

from pathlib import Path
import queue
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from typing import Callable, Dict, List, Optional, Tuple
import winsound

from config import (
    APP_AUTHOR,
    APP_NAME,
    APP_VERSION,
    DISCLAIMER_TEXT,
    MacroConfig,
    PRESETS,
    Point,
    SPEED_PROFILES,
    get_app_dir,
)
from engine import MacroEngine, RunStats
from vision import (
    RGBImage,
    badge_max_saturation,
    capture_screen_region,
    diagnose_best_match,
    find_template_matches,
    load_image_any,
    ocr_vault_capacity,
)
from win_input import (
    VK_MAP,
    WinInputDriver,
    enable_dpi_awareness,
    get_cursor_pos,
    get_foreground_window_title,
    get_screen_size,
    is_admin,
    is_key_pressed,
    make_window_clickthrough,
)

APP_DIR = get_app_dir()
CONFIG_PATH = APP_DIR / "config.json"

SWITCH_MODE_LABELS = {
    "点击标签/图标": "click",
    "按快捷键切换": "key",
    "不切换（手动切）": "none",
}
BUY_MODE_LABELS = {
    "按住 Ctrl + 长按左键（购买并放入保险库，推荐）": "ctrl_hold_item",
    "左键直接点击商品": "click_item",
    "左键长按商品": "hold_item",
    "先点商品再点确认购买按钮": "click_item_then_confirm",
    "鼠标悬停后按购买快捷键": "hover_press_key",
}
OPEN_CONV_LABELS = {
    "点击左上角绿色转化器图标": "click",
    "按快捷键（默认 D）": "key",
}
CONFIRM_CONV_LABELS = {
    "智能双保险（悬停绿色按钮长按左键 + 未转化自动补长按 C，推荐）": "smart_confirm",
    "长按鼠标左键（绿色「转换物品」按钮）": "hold_lmb",
    "悬停绿色按钮长按键盘快捷键（默认 C）": "hold_key",
}
EXIT_CONV_LABELS = {
    "不关闭（直接进入下一轮）": "none",
    "按 Esc 退出": "esc",
    "点击关闭/返回按钮": "click",
}

POINT_KEYS_ORDER = [
    "armory_tab_point",
    "armory_item_point",
    "vault_tab_point",
    "vault_category_point",
    "converter_icon_point",
    "converter_confirm_point",
]


def _rev(mapping: Dict[str, str]) -> Dict[str, str]:
    return {v: k for k, v in mapping.items()}


def _beep(freq: int = 880, duration_ms: int = 75) -> None:
    try:
        threading.Thread(target=winsound.Beep, args=(freq, duration_ms), daemon=True).start()
    except Exception:
        pass


class GlobalHotkeyMonitor:
    """轻量全局热键轮询（带独立冷却防抖，防止一次按键连跳多步）。"""

    def __init__(self, callbacks: Dict[str, Callable[[], None]], cooldown_sec: float = 0.45) -> None:
        self._callbacks = {k.lower(): fn for k, fn in callbacks.items()}
        self._vks = {k: VK_MAP[k] for k in self._callbacks}
        self._prev_state = {k: False for k in self._callbacks}
        self._last_fire = {k: 0.0 for k in self._callbacks}
        self._cooldown = cooldown_sec
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="HotkeyMonitor")

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            now = time.monotonic()
            for key, vk in self._vks.items():
                pressed = is_key_pressed(vk)
                if pressed and not self._prev_state[key]:
                    if now - self._last_fire[key] >= self._cooldown:
                        self._last_fire[key] = now
                        try:
                            self._callbacks[key]()
                        except Exception:
                            pass
                self._prev_state[key] = pressed
            time.sleep(0.025)


class OverlayHUD:
    """游戏正上方半透明悬浮提示条（置顶、鼠标穿透、不抢游戏焦点）。"""

    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.win: Optional[tk.Toplevel] = None
        self._title_var = tk.StringVar(value="")
        self._sub_var = tk.StringVar(value="")
        self._frame: Optional[tk.Frame] = None
        self._lbl_title: Optional[tk.Label] = None
        self._lbl_sub: Optional[tk.Label] = None

    def show(self, title: str, subtitle: str = "", bg: str = "#0f172a", accent: str = "#38bdf8") -> None:
        if self.win is None or not self.win.winfo_exists():
            self.win = tk.Toplevel(self.root)
            self.win.overrideredirect(True)
            self.win.attributes("-topmost", True)
            self.win.attributes("-alpha", 0.92)
            self.win.configure(bg=bg)

            self._frame = tk.Frame(
                self.win, bg=bg, padx=22, pady=10, highlightthickness=2, highlightbackground=accent
            )
            self._frame.pack(fill="both", expand=True)

            self._lbl_title = tk.Label(
                self._frame,
                textvariable=self._title_var,
                fg="#ffffff",
                bg=bg,
                font=("Microsoft YaHei UI", 11, "bold"),
            )
            self._lbl_title.pack()

            self._lbl_sub = tk.Label(
                self._frame,
                textvariable=self._sub_var,
                fg="#cbd5e1",
                bg=bg,
                font=("Microsoft YaHei UI", 9),
            )
            self._lbl_sub.pack(pady=(3, 0))

            self.win.update_idletasks()
            try:
                make_window_clickthrough(int(self.win.winfo_id()))
            except Exception:
                pass

        if self._frame is not None and self._lbl_title is not None and self._lbl_sub is not None:
            self._frame.configure(bg=bg, highlightbackground=accent)
            self._lbl_title.configure(bg=bg)
            self._lbl_sub.configure(bg=bg)

        self._title_var.set(title)
        self._sub_var.set(subtitle)
        self.win.deiconify()
        self.win.update_idletasks()
        sw, _ = get_screen_size()
        w = max(520, self.win.winfo_reqwidth())
        h = self.win.winfo_reqheight()
        x = max(0, (sw - w) // 2)
        self.win.geometry(f"{w}x{h}+{x}+18")

    def hide(self) -> None:
        if self.win is not None and self.win.winfo_exists():
            self.win.withdraw()

    def destroy(self) -> None:
        if self.win is not None and self.win.winfo_exists():
            self.win.destroy()
            self.win = None


class ScreenSnipOverlay:
    """类似微信截图的全屏定格拖框选区工具：所见即所得，彻底杜绝坐标误录。"""

    def __init__(
        self,
        root: tk.Tk,
        screenshot: RGBImage,
        banner_text: str,
        on_selected: Callable[[int, int, int, int, RGBImage], None],
        on_cancel: Callable[[], None],
    ) -> None:
        self.root = root
        self.screenshot = screenshot
        self.on_selected = on_selected
        self.on_cancel = on_cancel
        self._start_xy: Optional[Tuple[int, int]] = None
        self._rect_id: Optional[int] = None
        self._size_id: Optional[int] = None

        sw, sh = screenshot.width, screenshot.height
        self.win = tk.Toplevel(root)
        self.win.overrideredirect(True)
        self.win.attributes("-topmost", True)
        self.win.geometry(f"{sw}x{sh}+0+0")
        self.win.configure(cursor="crosshair")

        ppm_bytes = f"P6\n{sw} {sh}\n255\n".encode("ascii") + screenshot.data
        self._photo = tk.PhotoImage(data=ppm_bytes, format="PPM")

        self.canvas = tk.Canvas(self.win, width=sw, height=sh, highlightthickness=0, bd=0)
        self.canvas.pack(fill="both", expand=True)
        self.canvas.create_image(0, 0, anchor="nw", image=self._photo)

        self.canvas.create_rectangle(
            max(0, sw // 2 - 430), 14, min(sw, sw // 2 + 430), 66, fill="#0f172a", outline="#38bdf8", width=2
        )
        self.canvas.create_text(
            sw // 2,
            40,
            text=f"{banner_text}  （按住左键拖框松手确认 · 右键或 Esc 取消）",
            fill="#ffffff",
            font=("Microsoft YaHei UI", 11, "bold"),
        )

        self.canvas.bind("<ButtonPress-1>", self._on_press)
        self.canvas.bind("<B1-Motion>", self._on_drag)
        self.canvas.bind("<ButtonRelease-1>", self._on_release)
        self.canvas.bind("<ButtonPress-3>", lambda _e: self._abort())
        self.win.bind("<Escape>", lambda _e: self._abort())
        self.win.focus_force()

    def _on_press(self, event: tk.Event) -> None:
        self._start_xy = (int(event.x), int(event.y))
        if self._rect_id is not None:
            self.canvas.delete(self._rect_id)
        if self._size_id is not None:
            self.canvas.delete(self._size_id)
        self._rect_id = self.canvas.create_rectangle(
            event.x, event.y, event.x, event.y, outline="#22c55e", width=3
        )
        self._size_id = self.canvas.create_text(
            event.x + 8, event.y - 12, text="", fill="#22c55e", anchor="w", font=("Consolas", 11, "bold")
        )

    def _on_drag(self, event: tk.Event) -> None:
        if self._start_xy is None or self._rect_id is None or self._size_id is None:
            return
        x0, y0 = self._start_xy
        x1, y1 = int(event.x), int(event.y)
        self.canvas.coords(self._rect_id, x0, y0, x1, y1)
        w, h = abs(x1 - x0), abs(y1 - y0)
        self.canvas.coords(self._size_id, min(x0, x1) + 4, max(18, min(y0, y1) - 16))
        self.canvas.itemconfigure(self._size_id, text=f"{w} × {h} px")

    def _on_release(self, event: tk.Event) -> None:
        if self._start_xy is None:
            return
        x0, y0 = self._start_xy
        x1, y1 = int(event.x), int(event.y)
        rx, ry = min(x0, x1), min(y0, y1)
        rw, rh = abs(x1 - x0), abs(y1 - y0)
        self.win.destroy()
        if rw < 20 or rh < 20:
            self.on_cancel()
            return
        cropped = self.screenshot.crop(rx, ry, rw, rh)
        self.on_selected(rx, ry, rw, rh, cropped)

    def _abort(self) -> None:
        self.win.destroy()
        self.on_cancel()


class MarathonSimpleApp:
    """多方案适配、高分屏 DPI 自适应的极简三步主界面。作者：杜兰达尔。"""

    def __init__(self, root: tk.Tk, show_startup_disclaimer: bool = True) -> None:
        self.root = root
        self.root.title(f"{APP_NAME} {APP_VERSION}  |  作者：{APP_AUTHOR}")
        self.root.configure(bg="#eef2f7")
        self._apply_window_icon()

        try:
            self._dpi_scale = max(1.0, float(self.root.winfo_fpixels("1i")) / 96.0)
        except Exception:
            self._dpi_scale = 1.0

        self.driver = WinInputDriver()
        self.ui_queue: "queue.Queue[Callable[[], None]]" = queue.Queue()
        self.engine = MacroEngine(
            driver=self.driver,
            on_log=lambda msg: self.ui_queue.put(lambda m=msg: self._append_log(m)),
            on_stats=lambda st: self.ui_queue.put(lambda s=st: self._on_stats(s)),
            base_dir=APP_DIR,
            on_capacity=lambda u, t: self.ui_queue.put(lambda u_=u, t_=t: self._on_engine_capacity(u_, t_)),
        )
        self.config = MacroConfig.load(CONFIG_PATH)
        self.hud = OverlayHUD(self.root)

        self._wizard_steps: List[Tuple[str, str, str]] = []
        self._wizard_idx: int = -1
        self._adv_win: Optional[tk.Toplevel] = None
        self._thumb_photo: Optional[tk.PhotoImage] = None
        self._point_buttons: Dict[str, ttk.Button] = {}
        self._snip_active: bool = False
        self._suppress_trace: bool = False

        self._init_vars()
        self._build_ui()
        self._sync_ui_from_config()
        self._fit_window_to_dpi()

        self.hotkey_monitor = GlobalHotkeyMonitor(
            {
                "f6": lambda: self.ui_queue.put(self._on_hotkey_f6),
                "f8": lambda: self.ui_queue.put(self._on_hotkey_f8),
                "f9": lambda: self.ui_queue.put(self._on_hotkey_f9),
            },
            cooldown_sec=0.45,
        )
        self.hotkey_monitor.start()

        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.after(50, self._poll_ui_queue)
        self.root.after(150, self._poll_live_status)

        if show_startup_disclaimer and not self.config.disclaimer_accepted:
            self.root.after(120, lambda: self._show_disclaimer_dialog(require_agree=True))

    def _s(self, px: int) -> int:
        return max(1, int(round(px * self._dpi_scale)))

    def _apply_window_icon(self) -> None:
        import sys as _sys

        candidates = [APP_DIR / "app_icon.ico"]
        meipass = getattr(_sys, "_MEIPASS", None)
        if meipass:
            candidates.insert(0, Path(meipass) / "app_icon.ico")
        for ico in candidates:
            if ico.exists():
                try:
                    self.root.iconbitmap(default=str(ico))
                    return
                except Exception:
                    pass

    def _fit_window_to_dpi(self) -> None:
        self.root.update_idletasks()
        sw, sh = get_screen_size()
        req_w = self.root.winfo_reqwidth()
        req_h = self.root.winfo_reqheight()
        w = min(max(req_w + self._s(20), self._s(680)), sw - self._s(48))
        h = min(max(req_h + self._s(12), self._s(650)), sh - self._s(72))
        x = max(0, (sw - w) // 2)
        y = max(0, (sh - h) // 2 - self._s(16))
        self.root.geometry(f"{w}x{h}+{x}+{y}")
        self.root.minsize(min(w, self._s(640)), min(h, self._s(600)))

    # ---------------- 变量初始化 ----------------

    def _init_vars(self) -> None:
        self.var_mode = tk.StringVar(value=self.config.mode)
        self.var_preset = tk.StringVar(value=self.config.preset_name)
        self.var_speed = tk.StringVar(value="高效（推荐）")
        self.var_items = tk.IntVar(value=self.config.effective_items_per_round())
        self.var_rounds = tk.IntVar(value=self.config.rounds)
        self.var_bonus = tk.IntVar(value=self.config.traxus_bonus_pct)
        self.var_auto_max_buy = tk.BooleanVar(value=self.config.auto_calc_max_buy)
        self.var_vault_used = tk.IntVar(value=self.config.vault_used_slots)
        self.var_vault_total = tk.IntVar(value=self.config.vault_total_slots)
        self.var_slot_size = tk.IntVar(value=self.config.item_slot_size)
        self.var_reserve = tk.IntVar(value=self.config.vault_reserve_slots)
        self.var_grey_only = tk.BooleanVar(value=self.config.vision_grey_rarity_only)
        self.var_scroll_bottom = tk.BooleanVar(value=self.config.vault_scroll_to_bottom)
        self.var_drain_all = tk.BooleanVar(value=self.config.drain_all_in_vault)

        self.var_require_focus = tk.BooleanVar(value=self.config.require_window_focus)
        self.var_window_kw = tk.StringVar(value=self.config.window_title_keyword)
        self.var_corner_failsafe = tk.BooleanVar(value=self.config.enable_corner_failsafe)

        self.var_scheme_pill = tk.StringVar(value="")
        self.var_estimate = tk.StringVar(value="")
        self.var_action_hint = tk.StringVar(value="")
        self.var_calib_badge = tk.StringVar(value="")
        self.var_search_rect_status = tk.StringVar(value="保险库识图区：未框选")
        self.var_tpl_status = tk.StringVar(value="未截取样本")
        self.var_run_status = tk.StringVar(value="待机中 · 校准完成后切回游戏按 F8 开始")
        self.var_footer = tk.StringVar(value=f"作者：{APP_AUTHOR} | 鼠标: (0, 0)")

        self.var_mode.trace_add("write", lambda *_: self._on_ui_param_changed())
        self.var_items.trace_add("write", lambda *_: self._refresh_estimate())
        self.var_rounds.trace_add("write", lambda *_: self._refresh_estimate())
        self.var_bonus.trace_add("write", lambda *_: self._refresh_estimate())
        for _v in (
            self.var_auto_max_buy,
            self.var_vault_used,
            self.var_vault_total,
            self.var_slot_size,
            self.var_reserve,
        ):
            _v.trace_add("write", lambda *_: self._recalc_auto_max_buy())

    # ---------------- 主界面布局 ----------------

    def _build_ui(self) -> None:
        style = ttk.Style()
        try:
            style.theme_use("vista")
        except Exception:
            pass

        style.configure("App.TFrame", background="#eef2f7")
        style.configure("Card.TLabelframe", background="#ffffff", padding=(10, 6))
        style.configure(
            "Card.TLabelframe.Label",
            font=("Microsoft YaHei UI", 10, "bold"),
            foreground="#1e40af",
            background="#eef2f7",
        )
        style.configure("Inner.TFrame", background="#ffffff")
        style.configure("Inner.TLabel", background="#ffffff", foreground="#1f2937", font=("Microsoft YaHei UI", 9))
        style.configure("Sub.TLabel", background="#ffffff", foreground="#64748b", font=("Microsoft YaHei UI", 8))
        style.configure("AppSub.TLabel", background="#eef2f7", foreground="#64748b", font=("Microsoft YaHei UI", 8))
        style.configure("Inner.TRadiobutton", background="#ffffff", font=("Microsoft YaHei UI", 9))
        style.configure("Inner.TCheckbutton", background="#ffffff", font=("Microsoft YaHei UI", 9))
        style.configure("Primary.TButton", font=("Microsoft YaHei UI", 9, "bold"), padding=(8, 5))
        style.configure("Point.TButton", font=("Microsoft YaHei UI", 9), padding=(6, 4))
        style.configure("BigRun.TButton", font=("Microsoft YaHei UI", 10, "bold"), padding=(12, 8))

        pad = self._s(10)
        main = ttk.Frame(self.root, style="App.TFrame", padding=(pad, pad, pad, self._s(6)))
        main.pack(fill="both", expand=True)

        # 顶部品牌与作者信息栏
        header = ttk.Frame(main, style="App.TFrame")
        header.pack(fill="x", pady=(0, self._s(6)))
        ttk.Label(
            header,
            text=f"{APP_NAME} {APP_VERSION}",
            background="#eef2f7",
            foreground="#0f172a",
            font=("Microsoft YaHei UI", 12, "bold"),
        ).pack(side="left")

        ttk.Label(
            header,
            text=f"  by {APP_AUTHOR}",
            background="#eef2f7",
            foreground="#2563eb",
            font=("Microsoft YaHei UI", 9, "bold"),
        ).pack(side="left", pady=(self._s(3), 0))

        ttk.Button(
            header,
            text="📜 免责声明",
            style="Point.TButton",
            command=lambda: self._show_disclaimer_dialog(require_agree=False),
        ).pack(side="right", padx=(self._s(6), 0))

        admin_txt = "● 管理员" if is_admin() else "● 普通权限"
        admin_fg = "#15803d" if is_admin() else "#b45309"
        ttk.Label(
            header, text=admin_txt, background="#eef2f7", foreground=admin_fg, font=("Microsoft YaHei UI", 8, "bold")
        ).pack(side="right", pady=(self._s(3), 0))

        # ---------- 第 1 步：选择方案 & 数量 ----------
        step1 = ttk.LabelFrame(main, text="  第 1 步：选择刷取方案与数量（各方案独立记忆点位与样本）  ", style="Card.TLabelframe")
        step1.pack(fill="x", pady=(0, self._s(6)))
        s1 = ttk.Frame(step1, style="Inner.TFrame")
        s1.pack(fill="x")

        mode_row = ttk.Frame(s1, style="Inner.TFrame")
        mode_row.pack(fill="x", pady=(0, self._s(4)))
        ttk.Radiobutton(
            mode_row, text="完整全自动（买→识图→转）", variable=self.var_mode, value="full", style="Inner.TRadiobutton"
        ).pack(side="left", padx=(0, self._s(12)))
        ttk.Radiobutton(
            mode_row, text="只转化保险库", variable=self.var_mode, value="convert_only", style="Inner.TRadiobutton"
        ).pack(side="left", padx=(0, self._s(12)))
        ttk.Radiobutton(
            mode_row, text="只批量购买", variable=self.var_mode, value="buy_only", style="Inner.TRadiobutton"
        ).pack(side="left")

        r1 = ttk.Frame(s1, style="Inner.TFrame")
        r1.pack(fill="x", pady=self._s(2))
        ttk.Label(r1, text="方案：", style="Inner.TLabel").pack(side="left")
        preset_cb = ttk.Combobox(
            r1, textvariable=self.var_preset, values=list(PRESETS.keys()), state="readonly", width=38
        )
        preset_cb.pack(side="left", padx=(self._s(2), self._s(10)))
        preset_cb.bind("<<ComboboxSelected>>", self._on_preset_selected)

        ttk.Label(r1, text="速度：", style="Inner.TLabel").pack(side="left")
        speed_cb = ttk.Combobox(
            r1, textvariable=self.var_speed, values=list(SPEED_PROFILES.keys()), state="readonly", width=14
        )
        speed_cb.pack(side="left")
        speed_cb.bind("<<ComboboxSelected>>", self._on_speed_selected)

        # 方案特性胶囊提示条
        pill_bar = tk.Label(
            s1,
            textvariable=self.var_scheme_pill,
            bg="#eff6ff",
            fg="#1e40af",
            anchor="w",
            padx=8,
            pady=3,
            font=("Microsoft YaHei UI", 8, "bold"),
        )
        pill_bar.pack(fill="x", pady=(self._s(3), self._s(2)))

        r2 = ttk.Frame(s1, style="Inner.TFrame")
        r2.pack(fill="x", pady=self._s(2))
        ttk.Label(r2, text="每轮件数：", style="Inner.TLabel").pack(side="left")
        self.sp_items = ttk.Spinbox(r2, from_=1, to=500, textvariable=self.var_items, width=5)
        self.sp_items.pack(side="left", padx=(0, self._s(10)))
        ttk.Label(r2, text="轮数：", style="Inner.TLabel").pack(side="left")
        ttk.Spinbox(r2, from_=1, to=999, textvariable=self.var_rounds, width=5).pack(side="left", padx=(0, self._s(10)))
        ttk.Label(r2, text="Traxus武器加成：", style="Inner.TLabel").pack(side="left")
        self.cb_bonus = ttk.Combobox(r2, textvariable=self.var_bonus, values=[0, 20, 50], state="readonly", width=4)
        self.cb_bonus.pack(side="left")
        ttk.Label(r2, text="%", style="Inner.TLabel").pack(side="left", padx=(self._s(2), self._s(10)))
        ttk.Label(
            r2,
            textvariable=self.var_estimate,
            background="#ffffff",
            foreground="#15803d",
            font=("Microsoft YaHei UI", 9, "bold"),
        ).pack(side="left")

        r2b = ttk.Frame(s1, style="Inner.TFrame")
        r2b.pack(fill="x", pady=self._s(2))
        ttk.Checkbutton(
            r2b,
            text="🧮 自动算满空位：",
            variable=self.var_auto_max_buy,
            style="Inner.TCheckbutton",
            command=self._on_toggle_auto_max_buy,
        ).pack(side="left", padx=(0, self._s(4)))
        ttk.Label(r2b, text="已占", style="Inner.TLabel").pack(side="left")
        ttk.Spinbox(r2b, from_=0, to=999, textvariable=self.var_vault_used, width=4).pack(side="left", padx=2)
        ttk.Label(r2b, text="/ 上限", style="Inner.TLabel").pack(side="left")
        ttk.Spinbox(r2b, from_=10, to=999, textvariable=self.var_vault_total, width=4).pack(side="left", padx=2)
        ttk.Label(r2b, text="单件占格", style="Inner.TLabel").pack(side="left", padx=(self._s(6), 0))
        ttk.Combobox(r2b, textvariable=self.var_slot_size, values=[1, 2, 4], state="readonly", width=2).pack(
            side="left", padx=2
        )
        ttk.Label(r2b, text="预留", style="Inner.TLabel").pack(side="left", padx=(self._s(6), 0))
        ttk.Spinbox(r2b, from_=0, to=50, textvariable=self.var_reserve, width=3).pack(side="left", padx=2)
        ttk.Button(
            r2b, text="读取屏幕容量", style="Point.TButton", command=self._ocr_capacity_now
        ).pack(side="right")

        r3 = ttk.Frame(s1, style="Inner.TFrame")
        r3.pack(fill="x", pady=(self._s(2), 0))
        ttk.Checkbutton(
            r3,
            text="🛡 灰装安全锁(防误拆)",
            variable=self.var_grey_only,
            style="Inner.TCheckbutton",
            command=self._save_config,
        ).pack(side="left", padx=(0, self._s(10)))
        ttk.Checkbutton(
            r3,
            text="从顶到底逐屏扫",
            variable=self.var_scroll_bottom,
            style="Inner.TCheckbutton",
            command=self._save_config,
        ).pack(side="left", padx=(0, self._s(10)))
        ttk.Checkbutton(
            r3,
            text="单轮清仓+末轮复查零残留",
            variable=self.var_drain_all,
            style="Inner.TCheckbutton",
            command=self._save_config,
        ).pack(side="left")

        ttk.Label(
            s1, textvariable=self.var_action_hint, style="Sub.TLabel", wraplength=self._s(640), justify="left"
        ).pack(anchor="w", pady=(self._s(2), 0))

        # ---------- 第 2 步：识图框选与 6 点校准 ----------
        step2 = ttk.LabelFrame(main, text="  第 2 步：框选识图与按钮校准  ", style="Card.TLabelframe")
        step2.pack(fill="x", pady=(0, self._s(6)))
        s2 = ttk.Frame(step2, style="Inner.TFrame")
        s2.pack(fill="x")

        self.lbl_calib_badge = ttk.Label(
            s2, textvariable=self.var_calib_badge, background="#ffffff", font=("Microsoft YaHei UI", 9, "bold")
        )
        self.lbl_calib_badge.pack(anchor="w", pady=(0, self._s(5)))

        mid_body = ttk.Frame(s2, style="Inner.TFrame")
        mid_body.pack(fill="x")

        thumb_col = ttk.Frame(mid_body, style="Inner.TFrame", padding=(0, 0, self._s(10), 0))
        thumb_col.pack(side="left", anchor="n")
        self.lbl_thumb = tk.Label(
            thumb_col,
            text="未截取\n目标样本",
            width=12,
            height=5,
            bg="#0f172a",
            fg="#94a3b8",
            relief="solid",
            bd=1,
            font=("Microsoft YaHei UI", 8),
        )
        self.lbl_thumb.pack()
        ttk.Label(thumb_col, textvariable=self.var_tpl_status, style="Sub.TLabel", justify="center").pack(
            pady=(self._s(2), 0)
        )

        right_col = ttk.Frame(mid_body, style="Inner.TFrame")
        right_col.pack(side="left", fill="both", expand=True)

        tools_grid = ttk.Frame(right_col, style="Inner.TFrame")
        tools_grid.pack(fill="x", pady=(0, self._s(4)))
        for c in range(3):
            tools_grid.columnconfigure(c, weight=1, uniform="toolcol")

        ttk.Button(
            tools_grid, text="✂ 拖框截目标样本", style="Primary.TButton", command=self._snip_target_template
        ).grid(row=0, column=0, sticky="we", padx=(0, self._s(4)), pady=(0, self._s(4)))
        ttk.Button(
            tools_grid, text="✂ 拖框保险库区域", style="Point.TButton", command=self._snip_vault_search_area
        ).grid(row=0, column=1, sticky="we", padx=(0, self._s(4)), pady=(0, self._s(4)))
        ttk.Button(
            tools_grid, text="📂 导入截图文件", style="Point.TButton", command=self._import_template_file
        ).grid(row=0, column=2, sticky="we", pady=(0, self._s(4)))

        ttk.Button(
            tools_grid, text="🔍 测试识图(不按C)", style="Primary.TButton", command=self._test_vision_now
        ).grid(row=1, column=0, sticky="we", padx=(0, self._s(4)))
        ttk.Button(
            tools_grid, text="🎯 补录未完成按钮", style="Point.TButton", command=self._start_missing_points_wizard
        ).grid(row=1, column=1, sticky="we", padx=(0, self._s(4)))
        ttk.Button(
            tools_grid, text="⚙ 高级微调", style="Point.TButton", command=self._open_advanced_dialog
        ).grid(row=1, column=2, sticky="we")

        ttk.Label(right_col, textvariable=self.var_search_rect_status, style="Sub.TLabel").pack(
            anchor="w", pady=(self._s(2), self._s(4))
        )

        ttk.Label(right_col, text="单点按钮校准（切方案时共享公共标签，仅需录该方案的「目标商品」和「分类图标」）：", style="Sub.TLabel").pack(
            anchor="w", pady=(0, self._s(2))
        )
        pts_grid = ttk.Frame(right_col, style="Inner.TFrame")
        pts_grid.pack(fill="x")
        for c in range(3):
            pts_grid.columnconfigure(c, weight=1, uniform="ptcol")

        for idx, key in enumerate(POINT_KEYS_ORDER):
            r_idx, c_idx = divmod(idx, 3)
            btn = ttk.Button(
                pts_grid,
                text="○ ...",
                style="Point.TButton",
                command=lambda k=key: self._start_single_point_by_key(k),
            )
            btn.grid(
                row=r_idx,
                column=c_idx,
                sticky="we",
                padx=(0, self._s(4) if c_idx < 2 else 0),
                pady=(0, self._s(3) if r_idx == 0 else 0),
            )
            self._point_buttons[key] = btn

        # ---------- 第 3 步：一键运行 ----------
        step3 = ttk.LabelFrame(main, text="  第 3 步：开始运行  ", style="Card.TLabelframe")
        step3.pack(fill="x", pady=(0, self._s(6)))
        s3 = ttk.Frame(step3, style="Inner.TFrame")
        s3.pack(fill="x")

        run_row = ttk.Frame(s3, style="Inner.TFrame")
        run_row.pack(fill="x", pady=(0, self._s(4)))
        self.btn_start = ttk.Button(
            run_row, text="▶ 开始全自动运行 (F8)", style="BigRun.TButton", command=self._on_hotkey_f8
        )
        self.btn_start.pack(side="left", fill="x", expand=True, padx=(0, self._s(6)))

        self.btn_stop = ttk.Button(
            run_row, text="⏹ 紧急停止 (F9)", style="BigRun.TButton", command=self._on_hotkey_f9
        )
        self.btn_stop.pack(side="left")

        safe_row = ttk.Frame(s3, style="Inner.TFrame")
        safe_row.pack(fill="x", pady=(0, self._s(2)))
        ttk.Checkbutton(
            safe_row, text="切屏自动暂停", variable=self.var_require_focus, style="Inner.TCheckbutton"
        ).pack(side="left", padx=(0, self._s(12)))
        ttk.Checkbutton(
            safe_row, text="鼠标甩左上角(0,0)急停", variable=self.var_corner_failsafe, style="Inner.TCheckbutton"
        ).pack(side="left", padx=(0, self._s(12)))
        ttk.Label(
            safe_row,
            textvariable=self.var_run_status,
            background="#ffffff",
            foreground="#0f4c81",
            font=("Microsoft YaHei UI", 8, "bold"),
        ).pack(side="right")

        # 运行与诊断日志
        log_frame = ttk.LabelFrame(main, text=f"  运行与诊断日志（作者：{APP_AUTHOR} · 风险自负）  ", style="Card.TLabelframe")
        log_frame.pack(fill="both", expand=True)

        log_inner = ttk.Frame(log_frame, style="Inner.TFrame")
        log_inner.pack(fill="both", expand=True)

        self.log_text = tk.Text(
            log_inner, height=6, wrap="word", state="disabled", font=("Consolas", 8), bg="#f8fafc", relief="flat"
        )
        sb = ttk.Scrollbar(log_inner, orient="vertical", command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=sb.set)
        self.log_text.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

        # 底部状态条
        footer = ttk.Frame(self.root, style="App.TFrame", padding=(pad, 0, pad, self._s(6)))
        footer.pack(fill="x", side="bottom")
        ttk.Label(footer, textvariable=self.var_footer, style="AppSub.TLabel").pack(side="left")
        ttk.Button(footer, text="清空日志", command=self._clear_log).pack(side="right", padx=(self._s(8), 0))
        ttk.Label(footer, text="F6 录点 | F8 开始/暂停 | F9 急停", style="AppSub.TLabel").pack(side="right")

    # ---------------- 免责声明弹窗 ----------------

    def _show_disclaimer_dialog(self, require_agree: bool = False) -> None:
        dlg = tk.Toplevel(self.root)
        dlg.title(f"来自{APP_AUTHOR}的终端免责声明 - {APP_NAME}")
        dlg.transient(self.root)
        dlg.grab_set()
        dlg.resizable(False, False)

        box = ttk.Frame(dlg, padding=self._s(14))
        box.pack(fill="both", expand=True)

        ttk.Label(
            box,
            text=f"// 终端接入：{APP_AUTHOR} · 免责声明",
            font=("Microsoft YaHei UI", 11, "bold"),
            foreground="#0f172a",
        ).pack(anchor="w", pady=(0, self._s(6)))

        txt_wrap = ttk.Frame(box)
        txt_wrap.pack(fill="both", expand=True, pady=(0, self._s(10)))

        txt = tk.Text(
            txt_wrap,
            width=62,
            height=19,
            wrap="word",
            font=("Microsoft YaHei UI", 9),
            bg="#0f172a",
            fg="#e2e8f0",
            insertbackground="#a3e635",
            relief="solid",
            bd=1,
            padx=12,
            pady=10,
        )
        sb = ttk.Scrollbar(txt_wrap, orient="vertical", command=txt.yview)
        txt.configure(yscrollcommand=sb.set)
        txt.insert("1.0", DISCLAIMER_TEXT)
        txt.configure(state="disabled")
        txt.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

        btn_bar = ttk.Frame(box)
        btn_bar.pack(fill="x")

        if require_agree:
            def _agree() -> None:
                self.config.disclaimer_accepted = True
                self._save_config()
                dlg.destroy()

            def _decline() -> None:
                dlg.destroy()
                self._on_close()

            dlg.protocol("WM_DELETE_WINDOW", _decline)
            ttk.Button(btn_bar, text="同意并继续（我自负风险）", style="Primary.TButton", command=_agree).pack(side="right")
            ttk.Button(btn_bar, text="退出，我还是手点吧", command=_decline).pack(side="right", padx=(0, self._s(8)))
        else:
            ttk.Button(btn_bar, text="知道了，杜兰达尔", style="Primary.TButton", command=dlg.destroy).pack(side="right")

        dlg.update_idletasks()
        sw, sh = get_screen_size()
        ww = min(dlg.winfo_reqwidth() + self._s(16), sw - self._s(60))
        wh = min(dlg.winfo_reqheight() + self._s(16), sh - self._s(80))
        dlg.geometry(f"{ww}x{wh}+{(sw - ww) // 2}+{(sh - wh) // 2}")

    # ---------------- 动态点位描述（按当前方案变化） ----------------

    def _point_spec(self, key: str) -> Tuple[str, str]:
        meta = self.config.get_preset_meta()
        mapping = {
            "armory_tab_point": ("军械库标签", "把鼠标移到顶部【军械库】标签上，按 F6"),
            "armory_item_point": (meta["item_label"], meta["item_prompt"]),
            "vault_tab_point": ("保险库标签", "把鼠标移到顶部【保险库】标签上，按 F6"),
            "vault_category_point": (meta["category_label"], meta["category_prompt"]),
            "converter_icon_point": ("物质转化器", "把鼠标移到左上角【物质转换器】标签上，按 F6"),
            "converter_confirm_point": ("绿色转换按钮", "把鼠标移到左下角绿色【转换物品】大按钮上，按 F6"),
        }
        return mapping[key]

    # ---------------- 配置同步与多方案切换 ----------------

    def _sync_ui_from_config(self) -> None:
        self._suppress_trace = True
        try:
            self.var_mode.set(self.config.mode)
            if self.config.preset_name in PRESETS:
                self.var_preset.set(self.config.preset_name)
            self.var_items.set(self.config.effective_items_per_round())
            self.var_rounds.set(self.config.rounds)
            self.var_bonus.set(self.config.traxus_bonus_pct)
            self.var_auto_max_buy.set(self.config.auto_calc_max_buy)
            self.var_vault_used.set(self.config.vault_used_slots)
            self.var_vault_total.set(self.config.vault_total_slots)
            self.var_slot_size.set(self.config.item_slot_size)
            self.var_reserve.set(self.config.vault_reserve_slots)
            self.var_grey_only.set(self.config.vision_grey_rarity_only)
            self.var_scroll_bottom.set(self.config.vault_scroll_to_bottom)
            self.var_drain_all.set(self.config.drain_all_in_vault)
            self.var_require_focus.set(self.config.require_window_focus)
            self.var_window_kw.set(self.config.window_title_keyword)
            self.var_corner_failsafe.set(self.config.enable_corner_failsafe)

            matched_speed = "高效（推荐）"
            for name, prof in SPEED_PROFILES.items():
                if abs(self.config.buy_interval_sec - prof["buy_interval_sec"]) < 0.02:
                    matched_speed = name
                    break
            self.var_speed.set(matched_speed)

            supports_traxus = bool(self.config.get_preset_meta().get("supports_traxus", False))
            self.cb_bonus.configure(state="readonly" if supports_traxus else "disabled")
            if not supports_traxus:
                self.var_bonus.set(0)
        finally:
            self._suppress_trace = False

        self._on_toggle_auto_max_buy(save=False)
        self._refresh_estimate()
        self._refresh_template_preview()
        self._refresh_calib_summary()

    def _collect_config(self, dry_run: bool = False) -> MacroConfig:
        cfg = MacroConfig.from_dict(self.config.to_dict())
        cfg.mode = self.var_mode.get()
        cfg.preset_name = self.var_preset.get()
        meta = cfg.get_preset_meta()
        cfg.base_xp_per_item = int(meta["base_xp_per_item"])
        cfg.cost_per_item = int(meta["cost_per_item"])
        cfg.cost_unit = str(meta["cost_unit"])
        cfg.items_per_round = max(1, int(self.var_items.get()))
        cfg.rounds = max(1, int(self.var_rounds.get()))
        cfg.traxus_bonus_pct = int(self.var_bonus.get()) if meta.get("supports_traxus", False) else 0
        cfg.auto_calc_max_buy = bool(self.var_auto_max_buy.get())
        cfg.vault_used_slots = max(0, int(self.var_vault_used.get()))
        cfg.vault_total_slots = max(1, int(self.var_vault_total.get()))
        cfg.item_slot_size = max(1, int(self.var_slot_size.get()))
        cfg.vault_reserve_slots = max(0, int(self.var_reserve.get()))
        cfg.vision_grey_rarity_only = bool(self.var_grey_only.get())
        cfg.vault_scroll_to_bottom = bool(self.var_scroll_bottom.get())
        cfg.drain_all_in_vault = bool(self.var_drain_all.get())
        cfg.require_window_focus = bool(self.var_require_focus.get())
        cfg.window_title_keyword = self.var_window_kw.get().strip() or "Marathon"
        cfg.enable_corner_failsafe = bool(self.var_corner_failsafe.get())
        cfg.vault_scan_mode = "vision"
        cfg.dry_run = dry_run
        return cfg

    def _save_config(self) -> None:
        try:
            self.config = self._collect_config(dry_run=False)
            self.config.save(CONFIG_PATH)
        except Exception:
            pass

    def _on_ui_param_changed(self) -> None:
        if self._suppress_trace:
            return
        self._refresh_calib_summary()

    def _on_preset_selected(self, _evt: object = None) -> None:
        new_name = self.var_preset.get()
        if new_name == self.config.preset_name:
            return
        # 先把旧方案的当前 UI 数值写回，再切换到新方案独立档案
        self.config = self._collect_config(dry_run=False)
        self.config.switch_scheme(new_name)
        self.config.save(CONFIG_PATH)
        self._sync_ui_from_config()
        meta = self.config.get_preset_meta()
        self._append_log(
            f"🔄 已切换方案：【{meta['item_label']}】| 单件占 {self.config.item_slot_size} 格 | "
            f"转换器满载 {self.config.effective_convert_batch_size()} 件/批 | 分类：{meta['category_label']}"
        )

    def _on_speed_selected(self, _evt: object = None) -> None:
        prof = SPEED_PROFILES.get(self.var_speed.get())
        if not prof:
            return
        for k, v in prof.items():
            if hasattr(self.config, k):
                setattr(self.config, k, v)
        self._save_config()
        self._append_log(f"⚡ 已切换操作速度：{self.var_speed.get()}")

    def _on_toggle_auto_max_buy(self, save: bool = True) -> None:
        is_auto = bool(self.var_auto_max_buy.get())
        self.sp_items.configure(state="disabled" if is_auto else "normal")
        self._recalc_auto_max_buy()
        if save:
            self._save_config()

    def _recalc_auto_max_buy(self) -> None:
        if self._suppress_trace:
            return
        try:
            slot_sz = max(1, int(self.var_slot_size.get()))
            # 当用户手动改「单件占格」时，同步给出最佳满载批数
            if slot_sz != self.config.item_slot_size:
                self.config.item_slot_size = slot_sz
                self.config.convert_batch_size = 8 if slot_sz >= 4 else (16 if slot_sz == 2 else 40)
        except Exception:
            return

        if self.var_auto_max_buy.get():
            try:
                used = max(0, int(self.var_vault_used.get()))
                total = max(1, int(self.var_vault_total.get()))
                reserve = max(0, int(self.var_reserve.get()))
            except Exception:
                return
            free = max(0, total - used - reserve)
            count = free // slot_sz
            if self.config.max_buy_cap_per_round > 0:
                count = min(count, self.config.max_buy_cap_per_round)
            if count > 0 and self.var_items.get() != count:
                self.var_items.set(count)
        self._refresh_estimate()
        self._refresh_calib_summary()

    def _on_engine_capacity(self, used: int, total: int) -> None:
        self._suppress_trace = True
        try:
            self.var_vault_used.set(used)
            self.var_vault_total.set(total)
        finally:
            self._suppress_trace = False
        self._recalc_auto_max_buy()
        self._save_config()

    def _ocr_capacity_now(self) -> None:
        if self.engine.is_running or self._snip_active:
            return
        cfg = self._collect_config()
        cx, cy, cw, ch = cfg.get_capacity_ocr_rect()
        if cw < 20 or ch < 10:
            messagebox.showinfo("提示", "请先使用「✂ 拖框保险库区域」，脚本将自动定位右上角容量数字。")
            return

        def _worker() -> None:
            self.ui_queue.put(
                lambda: self.hud.show(
                    "🧮 2 秒后自动读取保险库容量（如 320/448）...",
                    "请切回游戏保险库界面",
                    bg="#0f172a",
                    accent="#38bdf8",
                )
            )
            time.sleep(2.0)
            try:
                img = capture_screen_region(cx, cy, cw, ch)
                res = ocr_vault_capacity(img)
                if res is None:
                    self.ui_queue.put(
                        lambda: (
                            self._append_log(
                                f"⚠ 未能从区域 ({cx},{cy},{cw}×{ch}) 读取到容量数字，请确认处于保险库页面，或手动填写「已占/上限」。"
                            ),
                            self.hud.show("⚠ 未识别到容量数字", "可手动填写「已占 / 上限」", bg="#78350f", accent="#facc15"),
                        )
                    )
                    self.root.after(2800, self._hide_hud_if_idle)
                    return

                used, total = res

                def _apply() -> None:
                    self._on_engine_capacity(used, total)
                    calc = self.var_items.get()
                    self._append_log(f"🧮 自动读取容量成功：{used}/{total} → 本轮自动买满 {calc} 件！")
                    self.hud.show(
                        f"✔ 已读取保险库容量 {used}/{total} → 本轮自动买满 {calc} 件",
                        "已自动填入并保存（2 秒后隐藏）",
                        bg="#14532d",
                        accent="#4ade80",
                    )
                    _beep(1180, 90)
                    self.root.after(2200, self._hide_hud_if_idle)

                self.ui_queue.put(_apply)
            except Exception as exc:
                self.ui_queue.put(lambda e=exc: self._append_log(f"❌ 读取容量异常：{e}"))

        threading.Thread(target=_worker, daemon=True).start()

    def _refresh_estimate(self) -> None:
        try:
            rounds = max(1, int(self.var_rounds.get()))
            items = max(1, int(self.var_items.get()))
            bonus = int(self.var_bonus.get())
        except Exception:
            return
        meta = PRESETS.get(self.var_preset.get(), next(iter(PRESETS.values())))
        base_xp = int(meta["base_xp_per_item"])
        cost = int(meta["cost_per_item"])
        unit = str(meta["cost_unit"])
        eff_bonus = bonus if meta.get("supports_traxus", False) else 0
        total_items = rounds * items
        xp_each = round(base_xp * (1.0 + eff_bonus / 100.0))
        self.var_estimate.set(f"预计：{total_items * cost:,} {unit} → +{total_items * xp_each:,} 经验")

    def _refresh_template_preview(self) -> None:
        tpl_path = self.config.resolve_template_path(APP_DIR)
        box_px = self._s(96)
        if not tpl_path.exists():
            self._thumb_photo = None
            self.lbl_thumb.configure(image="", text="未截取\n目标样本", width=12, height=5)
            self.var_tpl_status.set("未截取样本")
            return
        try:
            img = RGBImage.load_ppm(tpl_path)
            sat = badge_max_saturation(img, 0, 0, img.width, img.height)
            scale = min(box_px / max(1, img.width), box_px / max(1, img.height), 1.0)
            pw = max(24, int(img.width * scale))
            ph = max(24, int(img.height * scale))
            preview_img = img.resize_nearest(pw, ph)
            preview_ppm = f"P6\n{pw} {ph}\n255\n".encode("ascii") + preview_img.data
            self._thumb_photo = tk.PhotoImage(data=preview_ppm, format="PPM")
            self.lbl_thumb.configure(image=self._thumb_photo, text="", width=box_px + 4, height=box_px + 4)
            rarity_note = "灰装✔" if sat <= 52 else f"彩色({sat})⚠"
            self.var_tpl_status.set(f"{img.width}×{img.height} | {rarity_note}")
        except Exception:
            self._thumb_photo = None
            self.lbl_thumb.configure(image="", text="加载失败", width=12, height=5)
            self.var_tpl_status.set("请重新截取")

    def _refresh_calib_summary(self) -> None:
        try:
            cfg = self._collect_config()
        except Exception:
            return

        meta = cfg.get_preset_meta()
        eff_batch = cfg.effective_convert_batch_size()
        traxus_note = "支持 Traxus 武器经验加成" if meta.get("supports_traxus") else "芯片模组不吃 Traxus 武器加成"
        self.var_scheme_pill.set(
            f"📌 当前方案：{meta['item_label']}  |  {meta['cost_per_item']} {meta['cost_unit']} → {meta['base_xp_per_item']} 经验  |  "
            f"占 {cfg.item_slot_size} 格  |  转换器满载 {eff_batch} 件/批  |  {traxus_note}"
        )

        for key in POINT_KEYS_ORDER:
            label, _ = self._point_spec(key)
            pt: Point = getattr(cfg, key)
            mark = "✔" if pt.is_valid() else "○"
            self._point_buttons[key].configure(text=f"{mark} {label}")

        rx, ry, rw, rh = cfg.get_search_rect()
        if rw >= 40 and rh >= 40:
            self.var_search_rect_status.set(f"✔ 保险库识图区：({rx}, {ry}) 大小 {rw}×{rh} px  |  样本文件：{cfg.template_path}")
        else:
            self.var_search_rect_status.set("○ 保险库识图区未框选（点「✂ 拖框保险库区域」）")

        errors = cfg.validate(base_dir=APP_DIR)
        if not errors:
            self.var_calib_badge.set(f"● 【{meta['item_label']}】方案全部就绪！建议先点「🔍 测试识图」或直接按 F8 开跑")
            self.lbl_calib_badge.configure(foreground="#15803d")
        else:
            self.var_calib_badge.set(f"● 【{meta['item_label']}】还有 {len(errors)} 项未完成：{errors[0]}")
            self.lbl_calib_badge.configure(foreground="#dc2626")

        confirm_short = {
            "smart_confirm": "绿按钮长按左键+自动补长按C",
            "hold_lmb": "绿按钮长按左键",
            "hold_key": f"长按 {cfg.converter_confirm_key.upper()}",
        }.get(cfg.converter_confirm_mode, cfg.converter_confirm_mode)
        self.var_action_hint.set(
            f"购买：Ctrl+左键({cfg.buy_hold_sec:.2f}s) | 满载 {eff_batch} 件/批 | 识图阈值：{int(cfg.vision_threshold * 100)}% | 最终确认：{confirm_short}"
        )

    # ---------------- 微信截图式拖框选区 & 本地图片导入 ----------------

    def _begin_snip(self, banner_text: str, on_done: Callable[[int, int, int, int, RGBImage], None]) -> None:
        if self.engine.is_running or self._snip_active:
            return
        self._cancel_calibration()
        self._snip_active = True
        self._append_log(f"✂ 2 秒后定格屏幕：{banner_text}（请切到游戏并把鼠标移到空白处避免浮窗遮挡）")
        self.hud.show(
            title=f"✂ 2 秒后定格屏幕：{banner_text}",
            subtitle="请切到游戏对应保险库分类页面，把鼠标移到空白处避免弹出介绍框",
            bg="#0f172a",
            accent="#22c55e",
        )
        _beep(880, 75)

        def _capture_and_open() -> None:
            time.sleep(2.0)
            self.ui_queue.put(lambda: self._open_snip_overlay(banner_text, on_done))

        threading.Thread(target=_capture_and_open, daemon=True).start()

    def _open_snip_overlay(
        self, banner_text: str, on_done: Callable[[int, int, int, int, RGBImage], None]
    ) -> None:
        self.hud.hide()
        self.root.update_idletasks()
        time.sleep(0.08)
        sw, sh = get_screen_size()
        try:
            full_img = capture_screen_region(0, 0, sw, sh)
        except Exception as exc:
            self._snip_active = False
            messagebox.showerror("截屏失败", str(exc))
            return

        if full_img.is_mostly_black():
            self._snip_active = False
            self._append_log("❌ 截屏画面为全黑！请将游戏显示模式改为「无边框窗口」后重试。")
            messagebox.showwarning(
                "截屏画面全黑",
                "检测到截屏画面全黑！\n请将游戏画面改为「无边框窗口 (Borderless Windowed)」，或用「📂 导入截图文件」。",
            )
            return

        def _handle_selected(rx: int, ry: int, rw: int, rh: int, cropped: RGBImage) -> None:
            self._snip_active = False
            on_done(rx, ry, rw, rh, cropped)

        def _handle_cancel() -> None:
            self._snip_active = False
            self._append_log("⏹ 已取消拖框选区")

        ScreenSnipOverlay(self.root, full_img, banner_text, _handle_selected, _handle_cancel)

    def _snip_target_template(self) -> None:
        item_label = self.config.get_preset_meta()["item_label"]

        def _done(rx: int, ry: int, rw: int, rh: int, cropped: RGBImage) -> None:
            tpl_path = self.config.resolve_template_path(APP_DIR)
            cropped.save_ppm(tpl_path)
            sat = badge_max_saturation(cropped, 0, 0, rw, rh)
            self._save_config()
            self._refresh_template_preview()
            self._refresh_calib_summary()
            _beep(1180, 90)
            if sat > 52:
                self._append_log(f"📷 已截取【{item_label}】样本 ({rw}×{rh})，角标饱和度={sat}（若刷彩色物品请取消灰装安全锁）")
            else:
                self._append_log(f"📷 成功截取【{item_label}】灰装样本 ({rw}×{rh}，角标饱和度 {sat} ✔)")

        self._begin_snip(f"请拖框框住【{item_label}】卡片", _done)

    def _snip_vault_search_area(self) -> None:
        def _done(rx: int, ry: int, rw: int, rh: int, _cropped: RGBImage) -> None:
            if rw < 60 or rh < 60:
                self._append_log("⚠ 框选区域太小，请覆盖整个保险库物品列表区！")
                return
            self.config.vault_search_top_left = Point(rx, ry)
            self.config.vault_search_bottom_right = Point(rx + rw, ry + rh)
            self._save_config()
            self._refresh_calib_summary()
            _beep(1180, 90)
            self._append_log(f"✔ 已框选保险库识图区：({rx}, {ry}) 大小 {rw}×{rh}")

        self._begin_snip("请拖框框住整个【保险库物品列表区域】", _done)

    def _import_template_file(self) -> None:
        item_label = self.config.get_preset_meta()["item_label"]
        file_path = filedialog.askopenfilename(
            title=f"选择【{item_label}】卡片截图（PNG / JPG / BMP / PPM）",
            filetypes=[("图片文件", "*.png;*.jpg;*.jpeg;*.bmp;*.ppm"), ("所有文件", "*.*")],
        )
        if not file_path:
            return
        try:
            img = load_image_any(Path(file_path))
            if img.width < 20 or img.height < 20:
                messagebox.showwarning("图片过小", f"尺寸太小 ({img.width}×{img.height})。")
                return
            tpl_path = self.config.resolve_template_path(APP_DIR)
            img.save_ppm(tpl_path)
            self._save_config()
            self._refresh_template_preview()
            self._refresh_calib_summary()
            self._append_log(f"📂 已导入【{item_label}】样本：{Path(file_path).name} ({img.width}×{img.height})")
            _beep(1150, 80)
        except Exception as exc:
            messagebox.showerror("导入失败", f"无法解析图片：\n{exc}")

    # ---------------- 单点录点与补录 ----------------

    def _start_single_point_by_key(self, key: str) -> None:
        if self.engine.is_running:
            messagebox.showwarning("提示", "脚本正在运行中，请先按 F9 停止。")
            return
        label, prompt = self._point_spec(key)
        self._wizard_steps = [(key, label, prompt)]
        self._wizard_idx = 0
        self._show_wizard_hud()
        self._append_log(f"📍 单独录制【{label}】：切回游戏把鼠标放准后按一次 F6。")
        _beep(880, 75)

    def _start_missing_points_wizard(self) -> None:
        if self.engine.is_running:
            messagebox.showwarning("提示", "脚本正在运行中，请先按 F9 停止。")
            return
        cfg = self._collect_config()
        missing: List[Tuple[str, str, str]] = []
        for key in POINT_KEYS_ORDER:
            if cfg.mode == "convert_only" and key in ("armory_tab_point", "armory_item_point"):
                continue
            if cfg.mode == "buy_only" and key in (
                "vault_tab_point",
                "vault_category_point",
                "converter_icon_point",
                "converter_confirm_point",
            ):
                continue
            pt: Point = getattr(cfg, key)
            if not pt.is_valid():
                label, prompt = self._point_spec(key)
                missing.append((key, label, prompt))
        if not missing:
            messagebox.showinfo("提示", "当前方案的 6 个按钮点位已全部录完！如需修改某一个，直接点对应按钮重录即可。")
            return
        self._wizard_steps = missing
        self._wizard_idx = 0
        self._show_wizard_hud()
        self._append_log(f"🎯 开始补录未完成的 {len(missing)} 个按钮，切回游戏按 F6 即可。")
        _beep(880, 75)

    def _show_wizard_hud(self) -> None:
        if 0 <= self._wizard_idx < len(self._wizard_steps):
            _, label, prompt = self._wizard_steps[self._wizard_idx]
            total = len(self._wizard_steps)
            self.hud.show(
                title=f"录点 {self._wizard_idx + 1}/{total}：{prompt}",
                subtitle="切回游戏把鼠标放准后轻按一次 F6  |  按 F9 取消",
                bg="#0f172a",
                accent="#38bdf8",
            )
            self.var_run_status.set(f"等待录点 ({self._wizard_idx + 1}/{total})：【{label}】...")

    def _cancel_calibration(self) -> None:
        if self._wizard_idx >= 0:
            self._wizard_steps = []
            self._wizard_idx = -1
            self.hud.hide()
            self.var_run_status.set("待机中")

    def _on_hotkey_f6(self) -> None:
        if not (0 <= self._wizard_idx < len(self._wizard_steps)):
            return
        x, y = get_cursor_pos()
        key, label, _ = self._wizard_steps[self._wizard_idx]
        setattr(self.config, key, Point(x, y, enabled=True))
        self._append_log(f"📍 已记录【{label}】= ({x}, {y})")
        self._wizard_idx += 1
        self._save_config()
        self._refresh_calib_summary()

        if self._wizard_idx >= len(self._wizard_steps):
            self._wizard_steps = []
            self._wizard_idx = -1
            self.var_run_status.set(f"✔ 已保存【{label}】")
            self.hud.show(
                title=f"✔ 【{label}】录制完成 ({x}, {y})",
                subtitle="坐标已自动保存（2 秒后隐藏）",
                bg="#14532d",
                accent="#4ade80",
            )
            _beep(1200, 90)
            self.root.after(2000, self._hide_hud_if_idle)
        else:
            _beep(1040, 70)
            self._show_wizard_hud()

    def _hide_hud_if_idle(self) -> None:
        if not self.engine.is_running and self._wizard_idx < 0:
            self.hud.hide()

    # ---------------- 测试识图 ----------------

    def _test_vision_now(self) -> None:
        if self.engine.is_running or self._snip_active:
            return
        cfg = self._collect_config()
        meta = cfg.get_preset_meta()
        rx, ry, rw, rh = cfg.get_search_rect()
        tpl_path = cfg.resolve_template_path(APP_DIR)

        if not tpl_path.exists():
            if messagebox.askyesno(f"未截取【{meta['item_label']}】样本", "现在用「✂ 拖框截目标样本」吗？"):
                self._snip_target_template()
            return
        if rw < 40 or rh < 40:
            if messagebox.askyesno("未框选保险库区域", "现在用「✂ 拖框保险库区域」吗？"):
                self._snip_vault_search_area()
            return

        def _worker() -> None:
            try:
                self.ui_queue.put(
                    lambda: self.hud.show(
                        f"🔍 2 秒后扫描【{meta['item_label']}】（只移鼠标，绝不按 C）...",
                        f"请切回游戏停留在保险库「{meta['category_label']}」可见画面",
                        bg="#0f172a",
                        accent="#38bdf8",
                    )
                )
                time.sleep(2.0)
                park_x = cfg.vault_tab_point.x if cfg.vault_tab_point.is_valid() else max(30, rx - 40)
                park_y = cfg.vault_tab_point.y if cfg.vault_tab_point.is_valid() else max(30, ry)
                self.driver.move_mouse(park_x, park_y, duration=0.06)
                time.sleep(0.22)

                tpl = RGBImage.load_ppm(tpl_path)
                if rw < tpl.width or rh < tpl.height:
                    self.ui_queue.put(
                        lambda: self._append_log(
                            f"❌ 识图区 ({rw}×{rh}) 比样本 ({tpl.width}×{tpl.height}) 小，请重新拖框保险库区域。"
                        )
                    )
                    self.root.after(100, self._hide_hud_if_idle)
                    return

                t0 = time.perf_counter()
                region = capture_screen_region(rx, ry, rw, rh)
                if region.is_mostly_black():
                    self.ui_queue.put(
                        lambda: (
                            self._append_log("❌ 截屏全黑！请将游戏显示模式改为「无边框窗口」。"),
                            self.hud.show("❌ 截屏画面全黑", "请将游戏改为无边框窗口模式", bg="#7f1d1d", accent="#f87171"),
                        )
                    )
                    self.root.after(3500, self._hide_hud_if_idle)
                    return

                matches = find_template_matches(
                    source=region,
                    template=tpl,
                    threshold=cfg.vision_threshold,
                    grey_rarity_only=cfg.vision_grey_rarity_only,
                    max_matches=64,
                )
                ms = (time.perf_counter() - t0) * 1000.0

                if not matches:
                    diag = diagnose_best_match(region, tpl)
                    if diag is None or diag.source_is_black:
                        reason = "画面全黑或区域无效。"
                    else:
                        best_pct = min(diag.mad_score, max(0.0, diag.ncc_score)) * 100.0
                        if cfg.vision_grey_rarity_only and diag.badge_sat > 52 and best_pct >= cfg.vision_threshold * 100:
                            reason = f"最高匹配 {best_pct:.1f}% 被灰装安全锁拦截（角标饱和度 {diag.badge_sat}）。"
                        else:
                            reason = (
                                f"最高相似度 {best_pct:.1f}%（颜色 {diag.mad_score * 100:.1f}% / 结构 {diag.ncc_score * 100:.1f}%），"
                                f"低于阈值 {int(cfg.vision_threshold * 100)}%。"
                            )
                    self.ui_queue.put(
                        lambda r=reason, t=ms: (
                            self._append_log(f"🔍 测试识图未命中 ({t:.0f}ms)：{r}"),
                            self.hud.show("⚠ 未识别到目标物品", r[:66], bg="#78350f", accent="#facc15"),
                        )
                    )
                    self.root.after(3800, self._hide_hud_if_idle)
                    return

                top_score = max(m.score for m in matches)
                self.ui_queue.put(
                    lambda: (
                        self._append_log(
                            f"🎯 识图成功 ({ms:.0f}ms)：识别到 {len(matches)} 个【{meta['item_label']}】（最高 {top_score * 100:.1f}%）"
                        ),
                        self.hud.show(
                            f"🎯 识别到 {len(matches)} 个【{meta['item_label']}】（最高 {top_score * 100:.1f}%）",
                            "正在依次移动鼠标指认（绝不按 C，甩鼠标左上角可停）",
                            bg="#14532d",
                            accent="#4ade80",
                        ),
                    )
                )
                for idx, m in enumerate(matches[:16], start=1):
                    cx, cy = get_cursor_pos()
                    if cx <= 4 and cy <= 4:
                        break
                    tx, ty = rx + m.center_x, ry + m.center_y
                    self.driver.move_mouse(tx, ty, duration=0.07)
                    self.ui_queue.put(
                        lambda i=idx, x=tx, y=ty, sc=m.score: self._append_log(
                            f"   ✔ 目标 #{i}: ({x}, {y}) 匹配 {sc * 100:.1f}%"
                        )
                    )
                    time.sleep(0.24)
                self.ui_queue.put(lambda: self._append_log("✔ 识图巡检演示完成！"))
                self.root.after(2000, self._hide_hud_if_idle)
            except Exception as exc:
                self.ui_queue.put(lambda e=exc: self._append_log(f"❌ 测试识图异常：{e}"))

        threading.Thread(target=_worker, daemon=True).start()

    # ---------------- 启动 / 停止 ----------------

    def _start_engine(self, dry_run: bool) -> None:
        self._cancel_calibration()
        cfg = self._collect_config(dry_run=dry_run)
        if dry_run:
            cfg.rounds = 1
        else:
            cfg.save(CONFIG_PATH)

        ok, msg = self.engine.start(cfg, countdown_sec=2.0)
        if not ok:
            _beep(340, 140)
            messagebox.showwarning("尚未完成准备", msg)
            return

        _beep(960, 85)
        self.btn_start.configure(text="⏸ 暂停 / 继续 (F8)")

    def _on_hotkey_f8(self) -> None:
        if self._wizard_idx >= 0 or self._snip_active:
            return
        if self.engine.is_running:
            paused = self.engine.toggle_pause()
            _beep(520 if paused else 920, 80)
            return
        self._start_engine(dry_run=False)

    def _on_hotkey_f9(self) -> None:
        if self._wizard_idx >= 0:
            self._cancel_calibration()
            _beep(420, 80)
            return
        if self.engine.is_running:
            self.engine.stop("按下 F9 紧急停止")
            _beep(360, 140)

    # ---------------- 全中文高级微调弹窗 ----------------

    def _open_advanced_dialog(self) -> None:
        if self._adv_win is not None and self._adv_win.winfo_exists():
            self._adv_win.lift()
            return

        win = tk.Toplevel(self.root)
        win.title("高级微调（购买方式、分类切换与转化确认）")
        win.resizable(True, True)
        self._adv_win = win

        cfg = self._collect_config()
        v_armory_sw = tk.StringVar(value=_rev(SWITCH_MODE_LABELS).get(cfg.armory_switch_mode, "点击标签/图标"))
        v_armory_key = tk.StringVar(value=cfg.armory_switch_key)
        v_buy_mode = tk.StringVar(
            value=_rev(BUY_MODE_LABELS).get(cfg.buy_action_mode, "按住 Ctrl + 长按左键（购买并放入保险库，推荐）")
        )
        v_buy_key = tk.StringVar(value=cfg.buy_key)
        v_buy_hold = tk.DoubleVar(value=cfg.buy_hold_sec)

        v_vault_sw = tk.StringVar(value=_rev(SWITCH_MODE_LABELS).get(cfg.vault_switch_mode, "点击标签/图标"))
        v_vault_key = tk.StringVar(value=cfg.vault_switch_key)
        v_cat_mode = tk.StringVar(value=_rev(SWITCH_MODE_LABELS).get(cfg.vault_category_mode, "点击标签/图标"))
        v_cat_key = tk.StringVar(value=cfg.vault_category_key)
        v_queue_key = tk.StringVar(value=cfg.queue_item_key)

        v_thresh_pct = tk.IntVar(value=int(round(cfg.vision_threshold * 100)))
        v_batch_size = tk.IntVar(value=cfg.convert_batch_size)
        v_buy_cap = tk.IntVar(value=cfg.max_buy_cap_per_round)
        v_scroll_down = tk.IntVar(value=cfg.vault_scroll_down_notches)
        v_scroll_pages = tk.IntVar(value=cfg.vault_scroll_up_pages)
        v_scroll_up = tk.IntVar(value=cfg.vault_scroll_up_notches)

        v_open_conv = tk.StringVar(value=_rev(OPEN_CONV_LABELS).get(cfg.converter_open_mode, "点击左上角绿色转化器图标"))
        v_open_key = tk.StringVar(value=cfg.converter_open_key)
        v_confirm_mode = tk.StringVar(
            value=_rev(CONFIRM_CONV_LABELS).get(
                cfg.converter_confirm_mode,
                "智能双保险（悬停绿色按钮长按左键 + 未转化自动补长按 C，推荐）",
            )
        )
        v_confirm_key = tk.StringVar(value=cfg.converter_confirm_key)
        v_confirm_hold = tk.DoubleVar(value=cfg.converter_hold_sec)
        v_exit_mode = tk.StringVar(
            value=_rev(EXIT_CONV_LABELS).get(cfg.converter_exit_mode, "不关闭（直接进入下一轮）")
        )
        v_win_kw = tk.StringVar(value=self.var_window_kw.get())

        pad = ttk.Frame(win, padding=self._s(12))
        pad.pack(fill="both", expand=True)

        def add_row(parent: ttk.Frame, row: int, text: str, widget_fn: Callable[[ttk.Frame], None]) -> None:
            ttk.Label(parent, text=text, width=16, anchor="w").grid(row=row, column=0, sticky="w", pady=self._s(3))
            holder = ttk.Frame(parent)
            holder.grid(row=row, column=1, sticky="we", pady=self._s(3))
            widget_fn(holder)

        f1 = ttk.LabelFrame(pad, text="1. 军械库购买方式", padding=self._s(8))
        f1.pack(fill="x", pady=(0, self._s(8)))
        add_row(
            f1,
            0,
            "切到军械库方式：",
            lambda h: (
                ttk.Combobox(h, textvariable=v_armory_sw, values=list(SWITCH_MODE_LABELS.keys()), state="readonly", width=16).pack(side="left", padx=(0, self._s(8))),
                ttk.Label(h, text="快捷键:").pack(side="left"),
                ttk.Entry(h, textvariable=v_armory_key, width=6).pack(side="left", padx=4),
            ),
        )
        add_row(
            f1,
            1,
            "如何买下商品：",
            lambda h: ttk.Combobox(h, textvariable=v_buy_mode, values=list(BUY_MODE_LABELS.keys()), state="readonly", width=40).pack(side="left"),
        )
        add_row(
            f1,
            2,
            "购买按住/按键：",
            lambda h: (
                ttk.Label(h, text="长按(秒):").pack(side="left"),
                ttk.Spinbox(h, from_=0.05, to=4.0, increment=0.05, textvariable=v_buy_hold, width=6).pack(side="left", padx=(4, 12)),
                ttk.Label(h, text="快捷键:").pack(side="left"),
                ttk.Entry(h, textvariable=v_buy_key, width=6).pack(side="left", padx=4),
            ),
        )

        f2 = ttk.LabelFrame(pad, text="2. 保险库分类与视觉识图", padding=self._s(8))
        f2.pack(fill="x", pady=(0, self._s(8)))
        add_row(
            f2,
            0,
            "切到保险库方式：",
            lambda h: (
                ttk.Combobox(h, textvariable=v_vault_sw, values=list(SWITCH_MODE_LABELS.keys()), state="readonly", width=16).pack(side="left", padx=(0, self._s(8))),
                ttk.Label(h, text="快捷键:").pack(side="left"),
                ttk.Entry(h, textvariable=v_vault_key, width=6).pack(side="left", padx=4),
            ),
        )
        add_row(
            f2,
            1,
            "切物品分类方式：",
            lambda h: (
                ttk.Combobox(h, textvariable=v_cat_mode, values=list(SWITCH_MODE_LABELS.keys()), state="readonly", width=16).pack(side="left", padx=(0, self._s(8))),
                ttk.Label(h, text="快捷键:").pack(side="left"),
                ttk.Entry(h, textvariable=v_cat_key, width=6).pack(side="left", padx=4),
            ),
        )
        add_row(
            f2,
            2,
            "识图与攒批转化：",
            lambda h: (
                ttk.Label(h, text="阈值:").pack(side="left"),
                ttk.Spinbox(h, from_=65, to=97, increment=1, textvariable=v_thresh_pct, width=4).pack(side="left", padx=(2, 8)),
                ttk.Label(h, text="攒满转化(件):").pack(side="left"),
                ttk.Spinbox(h, from_=4, to=40, increment=2, textvariable=v_batch_size, width=4).pack(side="left", padx=(2, 8)),
                ttk.Label(h, text="单轮封顶(0不限):").pack(side="left"),
                ttk.Spinbox(h, from_=0, to=500, increment=10, textvariable=v_buy_cap, width=5).pack(side="left", padx=2),
            ),
        )
        add_row(
            f2,
            3,
            "回顶与下滚翻页：",
            lambda h: (
                ttk.Label(h, text="回顶格数:").pack(side="left"),
                ttk.Spinbox(h, from_=0, to=80, textvariable=v_scroll_down, width=4).pack(side="left", padx=(2, 8)),
                ttk.Label(h, text="页数上限:").pack(side="left"),
                ttk.Spinbox(h, from_=1, to=20, textvariable=v_scroll_pages, width=4).pack(side="left", padx=(2, 8)),
                ttk.Label(h, text="每次下滚:").pack(side="left"),
                ttk.Spinbox(h, from_=1, to=20, textvariable=v_scroll_up, width=4).pack(side="left", padx=2),
            ),
        )

        f3 = ttk.LabelFrame(pad, text="3. 转换物质与最终确认", padding=self._s(8))
        f3.pack(fill="x", pady=(0, self._s(10)))
        add_row(
            f3,
            0,
            "加入转化器键：",
            lambda h: (
                ttk.Entry(h, textvariable=v_queue_key, width=6).pack(side="left"),
                ttk.Label(h, text="（默认 C）", foreground="#555555").pack(side="left", padx=(6, 14)),
                ttk.Label(h, text="窗口关键词:").pack(side="left"),
                ttk.Entry(h, textvariable=v_win_kw, width=12).pack(side="left", padx=4),
            ),
        )
        add_row(
            f3,
            1,
            "打开转化器方式：",
            lambda h: (
                ttk.Combobox(h, textvariable=v_open_conv, values=list(OPEN_CONV_LABELS.keys()), state="readonly", width=22).pack(side="left", padx=(0, 8)),
                ttk.Label(h, text="按键:").pack(side="left"),
                ttk.Entry(h, textvariable=v_open_key, width=6).pack(side="left", padx=4),
            ),
        )
        add_row(
            f3,
            2,
            "最终确认方式：",
            lambda h: ttk.Combobox(h, textvariable=v_confirm_mode, values=list(CONFIRM_CONV_LABELS.keys()), state="readonly", width=42).pack(side="left"),
        )
        add_row(
            f3,
            3,
            "长按确认参数：",
            lambda h: (
                ttk.Label(h, text="按键:").pack(side="left"),
                ttk.Entry(h, textvariable=v_confirm_key, width=6).pack(side="left", padx=(4, 12)),
                ttk.Label(h, text="长按时长(秒):").pack(side="left"),
                ttk.Spinbox(h, from_=0.4, to=6.0, increment=0.1, textvariable=v_confirm_hold, width=6).pack(side="left", padx=4),
            ),
        )
        add_row(
            f3,
            4,
            "转化完成后：",
            lambda h: ttk.Combobox(h, textvariable=v_exit_mode, values=list(EXIT_CONV_LABELS.keys()), state="readonly", width=28).pack(side="left"),
        )

        def save_and_close() -> None:
            self.config.armory_switch_mode = SWITCH_MODE_LABELS[v_armory_sw.get()]
            self.config.armory_switch_key = v_armory_key.get().strip()
            self.config.buy_action_mode = BUY_MODE_LABELS[v_buy_mode.get()]
            self.config.buy_key = v_buy_key.get().strip() or "f"
            self.config.buy_hold_sec = float(v_buy_hold.get())
            self.config.vault_switch_mode = SWITCH_MODE_LABELS[v_vault_sw.get()]
            self.config.vault_switch_key = v_vault_key.get().strip()
            self.config.vault_category_mode = SWITCH_MODE_LABELS[v_cat_mode.get()]
            self.config.vault_category_key = v_cat_key.get().strip() or "s"
            self.config.vault_scan_mode = "vision"
            self.config.vision_threshold = max(0.65, min(0.97, float(v_thresh_pct.get()) / 100.0))
            self.config.convert_batch_size = max(4, min(40, int(v_batch_size.get())))
            self.config.max_buy_cap_per_round = max(0, int(v_buy_cap.get()))
            self.config.vault_scroll_down_notches = max(0, int(v_scroll_down.get()))
            self.config.vault_scroll_up_pages = max(1, int(v_scroll_pages.get()))
            self.config.vault_scroll_up_notches = max(1, int(v_scroll_up.get()))
            self.config.queue_item_key = v_queue_key.get().strip() or "c"
            self.config.converter_open_mode = OPEN_CONV_LABELS[v_open_conv.get()]
            self.config.converter_open_key = v_open_key.get().strip() or "d"
            self.config.converter_confirm_mode = CONFIRM_CONV_LABELS[v_confirm_mode.get()]
            self.config.converter_confirm_key = v_confirm_key.get().strip() or "c"
            self.config.converter_hold_sec = float(v_confirm_hold.get())
            self.config.converter_exit_mode = EXIT_CONV_LABELS[v_exit_mode.get()]
            self.var_window_kw.set(v_win_kw.get().strip() or "Marathon")
            self._save_config()
            self._recalc_auto_max_buy()
            self._refresh_calib_summary()
            self._append_log("💾 高级微调设置已保存")
            win.destroy()

        btn_bar = ttk.Frame(pad)
        btn_bar.pack(fill="x")
        ttk.Button(btn_bar, text="保存并关闭", style="Primary.TButton", command=save_and_close).pack(side="right")
        ttk.Button(btn_bar, text="取消", command=win.destroy).pack(side="right", padx=(0, self._s(8)))

        win.update_idletasks()
        sw, sh = get_screen_size()
        ww = min(win.winfo_reqwidth() + self._s(20), sw - self._s(60))
        wh = min(win.winfo_reqheight() + self._s(16), sh - self._s(80))
        win.geometry(f"{ww}x{wh}+{(sw - ww) // 2}+{(sh - wh) // 2}")

    # ---------------- 状态刷新与退出 ----------------

    def _on_stats(self, st: RunStats) -> None:
        if st.state == "idle":
            self.btn_start.configure(text="▶ 开始全自动运行 (F8)")
            self.var_run_status.set(f"待机 · {st.phase_text}")
            if self._wizard_idx < 0:
                self.hud.hide()
            return

        badge = {"running": "运行中", "paused": "已暂停", "stopping": "停止中"}.get(st.state, st.state)
        self.var_run_status.set(f"[{badge}] {st.current_round}/{st.total_rounds} 轮 · {st.phase_text}")
        hud_bg = "#0f172a" if st.state == "running" else "#78350f"
        hud_accent = "#38bdf8" if st.state == "running" else "#facc15"
        self.hud.show(
            title=f"[{badge}] 第 {st.current_round}/{st.total_rounds} 轮 · {st.phase_text}",
            subtitle=f"已购 {st.bought_count} 件  |  已转化 {st.converted_count} 件 (+{st.estimated_xp:,} XP)  |  F8 暂停 · F9 急停",
            bg=hud_bg,
            accent=hud_accent,
        )

    def _append_log(self, msg: str) -> None:
        self.log_text.configure(state="normal")
        self.log_text.insert("end", msg + "\n")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _clear_log(self) -> None:
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")

    def _poll_ui_queue(self) -> None:
        try:
            while True:
                fn = self.ui_queue.get_nowait()
                fn()
        except queue.Empty:
            pass
        self.root.after(50, self._poll_ui_queue)

    def _poll_live_status(self) -> None:
        x, y = get_cursor_pos()
        sw, sh = get_screen_size()
        title = get_foreground_window_title()
        short_title = title if len(title) <= 22 else title[:19] + "..."
        self.var_footer.set(f"作者：{APP_AUTHOR} | {sw}×{sh} | 鼠标({x},{y}) | 窗口:{short_title or '无'}")
        self.root.after(150, self._poll_live_status)

    def _on_close(self) -> None:
        try:
            self.hotkey_monitor.stop()
            self.engine.stop("关闭程序")
            self.driver.release_all()
            self._save_config()
            self.hud.destroy()
        except Exception:
            pass
        self.root.destroy()


def main() -> None:
    enable_dpi_awareness()
    root = tk.Tk()
    MarathonSimpleApp(root, show_startup_disclaimer=True)
    root.mainloop()


if __name__ == "__main__":
    main()
