"""《失落星船：马拉松》摇篮经验自动转化助手 - 多方案适配 & 极简主界面。

作者：杜兰达尔
"""

from __future__ import annotations

from pathlib import Path
import queue
import shutil
import sys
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
    get_calibration_steps,
    GUIDE_KEYS,
)
from engine import MacroEngine, RunStats
from vision import (
    RGBImage,
    badge_max_saturation,
    capture_screen_region,
    diagnose_best_match,
    find_template_matches,
    load_image_any,
    ocr_credit_balance,
    ocr_vault_capacity,
)
from win_input import (
    VK_MAP,
    WinInputDriver,
    enable_dpi_awareness,
    find_game_client,
    get_cursor_pos,
    get_game_client,
    get_foreground_window_title,
    get_screen_size,
    is_admin,
    is_key_pressed,
    position_hud,
)

from tutorial import TUTORIAL_SECTIONS, TUTORIAL_TITLE

APP_DIR = get_app_dir()
CONFIG_PATH = APP_DIR / "config.json"
DEFAULT_CONFIG_NAME = "default_config.json"


def ensure_initial_config() -> bool:
    """首次运行且本地没有 config.json 时，复制随包附带的默认配置。

    发布包内置了 1920×1080 分辨率下录好的点位（default_config.json），
    样本图 target_template.ppm 不随包分发，需要用户自行走一遍一键录入截取。
    """
    if CONFIG_PATH.exists():
        return False
    candidates: List[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / DEFAULT_CONFIG_NAME)
    candidates.append(APP_DIR / DEFAULT_CONFIG_NAME)
    for src in candidates:
        try:
            if src.exists():
                shutil.copyfile(src, CONFIG_PATH)
                return True
        except Exception:
            continue
    return False

BUY_MODE_LABELS = {
    "右键商品 → 购买并放入保险库": "menu_then_buy",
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
MODE_LABELS = {
    "完整运行（购买 → 转化，首轮录制 / 后续极速回放）": "full",
    "测试（25 件，不转化）": "queue_test",
    "只转化保险库库存": "convert_only",
    "只购买入库": "buy_only",
}

PAPER = "#f4f6fb"
CARD = "#ffffff"
INK = "#14233c"
MUTED = "#64748b"
BLUE = "#2563eb"
BORDER = "#dfe6f2"


def _rev(mapping: Dict[str, str]) -> Dict[str, str]:
    return {v: k for k, v in mapping.items()}


def _beep(freq: int = 880, duration_ms: int = 75) -> None:
    try:
        threading.Thread(target=winsound.Beep, args=(freq, duration_ms), daemon=True).start()
    except Exception:
        pass


def _flat_button(
    parent: tk.Misc,
    text: str,
    command: Callable[[], None],
    primary: bool = False,
    **kw: object,
) -> tk.Button:
    bg = BLUE if primary else "#eaf0fb"
    fg = "#ffffff" if primary else "#1d4ed8"
    return tk.Button(
        parent,
        text=text,
        command=command,
        cursor="hand2",
        relief="flat",
        bd=0,
        font=kw.pop("font", ("Microsoft YaHei UI", 9, "bold" if primary else "normal")),
        padx=kw.pop("padx", 12),
        pady=kw.pop("pady", 6),
        bg=bg,
        fg=fg,
        activebackground="#1d4ed8" if primary else "#dbe7ff",
        activeforeground="#ffffff" if primary else INK,
        **kw,
    )


class GlobalHotkeyMonitor:
    """轻量全局热键轮询（支持 "shift+enter" 这类组合键，带独立冷却防抖）。"""

    def __init__(self, callbacks: Dict[str, Callable[[], None]], cooldown_sec: float = 0.45) -> None:
        self._callbacks = {k.lower(): fn for k, fn in callbacks.items()}
        self._vks = {
            k: tuple(VK_MAP[part.strip()] for part in k.split("+")) for k in self._callbacks
        }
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
            # 本轮处于按下状态的组合键会“占用”自己的按键，避免同时触发单键回调
            combo_vks = set()
            for key, vks in self._vks.items():
                if len(vks) > 1 and all(is_key_pressed(vk) for vk in vks):
                    combo_vks.update(vks)
            for key, vks in self._vks.items():
                if len(vks) == 1:
                    pressed = vks[0] not in combo_vks and is_key_pressed(vks[0])
                else:
                    pressed = all(is_key_pressed(vk) for vk in vks)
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

        if self._frame is not None and self._lbl_title is not None and self._lbl_sub is not None:
            self._frame.configure(bg=bg, highlightbackground=accent)
            self._lbl_title.configure(bg=bg)
            self._lbl_sub.configure(bg=bg)

        self._title_var.set(title)
        self._sub_var.set(subtitle)
        self.win.deiconify()
        self.win.update_idletasks()
        self.reposition()

    def reposition(self, client: Optional[Tuple[int, int, int, int]] = None) -> None:
        if self.win is None or not self.win.winfo_exists():
            return
        left, top, sw, sh = client or (0, 0, *get_screen_size())
        w = min(sw, max(520, self.win.winfo_reqwidth()))
        h = self.win.winfo_reqheight()
        x = left + (sw - w) // 2
        y = top + (max(55, sh // 10) if client else 72)
        try:
            position_hud(self.win.winfo_id(), x, y, w, h)
        except OSError:
            self.win.geometry(f"{w}x{h}+{max(x, 0)}+{max(y, 0)}")
            self.win.lift()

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
        square: bool = False,
    ) -> None:
        self.root = root
        self.screenshot = screenshot
        self.on_selected = on_selected
        self.on_cancel = on_cancel
        self._square = square
        self._start_xy: Optional[Tuple[int, int]] = None
        self._rect_id: Optional[int] = None
        self._size_id: Optional[int] = None
        self._banner_ids: List[int] = []
        self._banner_box: Optional[Tuple[int, int, int, int]] = None
        self._banner_hidden: bool = False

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

        bx0, by0 = max(0, sw // 2 - 430), 14
        bx1, by1 = min(sw, sw // 2 + 430), 66
        banner_rect = self.canvas.create_rectangle(
            bx0, by0, bx1, by1, fill="#0f172a", outline="#38bdf8", width=2
        )
        banner_text_id = self.canvas.create_text(
            sw // 2,
            40,
            text=f"{banner_text}  （按住左键拖框松手确认 · 右键或 Esc 取消）",
            fill="#ffffff",
            font=("Microsoft YaHei UI", 10, "bold"),
        )
        self._banner_ids = [banner_rect, banner_text_id]
        # 提示横幅（含文字实际范围）的命中区域：鼠标经过时隐藏，避免挡住要拖框的位置
        try:
            tb = self.canvas.bbox(banner_text_id)
        except Exception:
            tb = None
        if tb:
            bx0, by0 = min(bx0, tb[0]), min(by0, tb[1])
            bx1, by1 = max(bx1, tb[2]), max(by1, tb[3])
        self._banner_box = (bx0 - 4, by0 - 4, bx1 + 4, by1 + 4)

        self.canvas.bind("<ButtonPress-1>", self._on_press)
        self.canvas.bind("<B1-Motion>", self._on_drag)
        self.canvas.bind("<ButtonRelease-1>", self._on_release)
        self.canvas.bind("<Motion>", self._on_motion)
        self.canvas.bind("<ButtonPress-3>", lambda _e: self._abort())
        self.win.bind("<Escape>", lambda _e: self._abort())
        self.win.focus_force()

    def _hide_banner_if_over(self, x: int, y: int) -> None:
        """鼠标（含拖框过程）经过顶部提示横幅时隐藏横幅，避免遮挡选区。"""
        if self._banner_hidden or not self._banner_box:
            return
        x0, y0, x1, y1 = self._banner_box
        if x0 <= x <= x1 and y0 <= y <= y1:
            self._banner_hidden = True
            for item in self._banner_ids:
                try:
                    self.canvas.itemconfigure(item, state="hidden")
                except Exception:
                    pass

    def _on_motion(self, event: tk.Event) -> None:
        self._hide_banner_if_over(int(event.x), int(event.y))

    def _on_press(self, event: tk.Event) -> None:
        self._hide_banner_if_over(int(event.x), int(event.y))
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

    def _square_end(self, x0: int, y0: int, x1: int, y1: int) -> Tuple[int, int]:
        """把拖框终点约束为与起点构成 1:1 正方形（不超出画面）。"""
        sw, sh = self.screenshot.width, self.screenshot.height
        dx, dy = x1 - x0, y1 - y0
        side = max(abs(dx), abs(dy))
        sx = 1 if dx >= 0 else -1
        sy = 1 if dy >= 0 else -1
        max_x = (sw - 1 - x0) if sx > 0 else x0
        max_y = (sh - 1 - y0) if sy > 0 else y0
        side = min(side, max_x, max_y)
        return x0 + sx * side, y0 + sy * side

    def _on_drag(self, event: tk.Event) -> None:
        if self._start_xy is None or self._rect_id is None or self._size_id is None:
            return
        x0, y0 = self._start_xy
        x1, y1 = int(event.x), int(event.y)
        self._hide_banner_if_over(x1, y1)
        if self._square:
            x1, y1 = self._square_end(x0, y0, x1, y1)
        self.canvas.coords(self._rect_id, x0, y0, x1, y1)
        w, h = abs(x1 - x0), abs(y1 - y0)
        self.canvas.coords(self._size_id, min(x0, x1) + 4, max(18, min(y0, y1) - 16))
        self.canvas.itemconfigure(self._size_id, text=f"{w} × {h} px" + (" (1:1)" if self._square else ""))

    def _on_release(self, event: tk.Event) -> None:
        if self._start_xy is None:
            return
        x0, y0 = self._start_xy
        x1, y1 = int(event.x), int(event.y)
        if self._square:
            x1, y1 = self._square_end(x0, y0, x1, y1)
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

    def close(self) -> None:
        """仅关闭选区窗口，不触发任何回调（用于取消向导）。"""
        try:
            if self.win.winfo_exists():
                self.win.destroy()
        except Exception:
            pass


class MarathonSimpleApp:
    """极简主界面：选方案 → 点开始 → 自动读容量并询问信用点 → 首轮录制、后续极速回放。"""

    def __init__(self, root: tk.Tk, show_startup_disclaimer: bool = True) -> None:
        self.root = root
        self.root.title(f"摇篮助手 {APP_VERSION}  |  by {APP_AUTHOR}")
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
        ensure_initial_config()
        self.config = MacroConfig.load(CONFIG_PATH)
        if not CONFIG_PATH.exists():
            self.config.mode = "queue_test"
            self.config.buy_action_mode = "menu_then_buy"
        self.hud = OverlayHUD(self.root)

        self._wizard_steps: List[Tuple[str, str, str, str]] = []
        self._wizard_idx: int = -1
        self._wizard_client_size: Optional[Tuple[int, int]] = None
        self._adv_win: Optional[tk.Toplevel] = None
        self._credits_dialog: Optional[tk.Toplevel] = None
        self._credits_dialog_open: bool = False
        self._capacity_reading: bool = False
        self._capacity_cancel = threading.Event()
        self._snip_active: bool = False
        self._snip_token: int = 0
        self._snip_overlay: Optional["ScreenSnipOverlay"] = None
        self._rmouse_block_until: float = 0.0
        self._wizard_armed: bool = False
        self._suppress_trace: bool = False

        self._init_vars()
        self._build_ui()
        self._sync_ui_from_config()

        self.hotkey_monitor = GlobalHotkeyMonitor(
            {
                "rbutton": lambda: self.ui_queue.put(self._on_rmouse_click),
                "y": lambda: self.ui_queue.put(self._on_hotkey_y),
                "n": lambda: self.ui_queue.put(self._on_hotkey_n),
                "f7": lambda: self.ui_queue.put(lambda: self._start_guide(restart=True)),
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
        elif show_startup_disclaimer and not getattr(self.config, "tutorial_seen", False):
            self.root.after(220, lambda: self._show_tutorial_dialog(first_time=True))

    def _s(self, px: int) -> int:
        return max(1, int(round(px * self._dpi_scale)))

    def _apply_window_icon(self) -> None:
        candidates = [APP_DIR / "app_icon.ico"]
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            candidates.insert(0, Path(meipass) / "app_icon.ico")
        for ico in candidates:
            if ico.exists():
                try:
                    self.root.iconbitmap(default=str(ico))
                    return
                except Exception:
                    pass

    # ---------------- 变量与主界面 ----------------

    def _init_vars(self) -> None:
        mode_label = _rev(MODE_LABELS).get(self.config.mode, next(iter(MODE_LABELS)))
        self.var_mode = tk.StringVar(value=mode_label)
        preset = self.config.preset_name if self.config.preset_name in PRESETS else next(iter(PRESETS))
        self.var_preset = tk.StringVar(value=preset)
        self.var_window_kw = tk.StringVar(value=self.config.window_title_keyword)
        self.var_run_status = tk.StringVar(value="待机中 · 点「开始」会自动读取保险库容量并询问花费")
        self.var_action_hint = tk.StringVar(value="")
        self.var_preset_text = tk.StringVar(value="")
        self.var_capacity_text = tk.StringVar(value="")
        self.var_plan_text = tk.StringVar(value="")
        self.var_calib_badge = tk.StringVar(value="")
        self.var_calib_detail = tk.StringVar(value="")
        self.var_tpl_status = tk.StringVar(value="未截取样本")
        self.var_footer = tk.StringVar(value=f"作者：{APP_AUTHOR}")
        self.var_mode.trace_add("write", lambda *_: self._on_mode_changed())

    def _build_ui(self) -> None:
        self.root.configure(bg=PAPER)
        outer = tk.Frame(self.root, bg=PAPER, padx=self._s(20), pady=self._s(16))
        outer.pack(fill="both", expand=True)

        head = tk.Frame(outer, bg=PAPER)
        head.pack(fill="x")
        tk.Label(head, text="摇篮助手", bg=PAPER, fg=INK, font=("Microsoft YaHei UI", 17, "bold")).pack(side="left")
        tk.Label(
            head, text="马拉松 · 摇篮经验自动转化", bg=PAPER, fg=MUTED, font=("Microsoft YaHei UI", 9)
        ).pack(side="left", padx=(self._s(10), 0), pady=(self._s(6), 0))
        _flat_button(
            head, "免责声明", lambda: self._show_disclaimer_dialog(require_agree=False), padx=10, pady=4
        ).pack(side="right")
        _flat_button(
            head, "使用教程", lambda: self._show_tutorial_dialog(first_time=False), padx=10, pady=4
        ).pack(side="right", padx=(0, self._s(6)))

        def card(pady: Tuple[int, int] = (0, self._s(10))) -> tk.Frame:
            frame = tk.Frame(
                outer, bg=CARD, highlightbackground=BORDER, highlightthickness=1, padx=self._s(14), pady=self._s(12)
            )
            frame.pack(fill="x", pady=pady)
            return frame

        # ---- 方案 / 模式 / 容量与预算 ----
        c1 = card()
        row1 = tk.Frame(c1, bg=CARD)
        row1.pack(fill="x")
        tk.Label(row1, text="方案", width=4, anchor="w", bg=CARD, fg=MUTED, font=("Microsoft YaHei UI", 9)).pack(side="left")
        preset_cb = ttk.Combobox(
            row1, textvariable=self.var_preset, values=list(PRESETS), state="readonly", font=("Microsoft YaHei UI", 9)
        )
        preset_cb.pack(side="left", fill="x", expand=True, padx=(self._s(6), 0))
        preset_cb.bind("<<ComboboxSelected>>", self._on_preset_selected)

        row2 = tk.Frame(c1, bg=CARD)
        row2.pack(fill="x", pady=(self._s(8), 0))
        tk.Label(row2, text="模式", width=4, anchor="w", bg=CARD, fg=MUTED, font=("Microsoft YaHei UI", 9)).pack(side="left")
        mode_cb = ttk.Combobox(
            row2, textvariable=self.var_mode, values=list(MODE_LABELS.keys()), state="readonly", width=40,
            font=("Microsoft YaHei UI", 9),
        )
        mode_cb.pack(side="left", padx=(self._s(6), 0))

        info = tk.Frame(c1, bg="#eff6ff", padx=self._s(10), pady=self._s(8))
        info.pack(fill="x", pady=(self._s(10), 0))
        tk.Label(
            info, textvariable=self.var_preset_text, bg="#eff6ff", fg="#1e3a8a", anchor="w", justify="left",
            font=("Microsoft YaHei UI", 9, "bold"),
        ).pack(fill="x")
        tk.Label(
            info, textvariable=self.var_capacity_text, bg="#eff6ff", fg="#1d4ed8", anchor="w", justify="left",
            font=("Microsoft YaHei UI", 10, "bold"),
        ).pack(fill="x", pady=(self._s(3), 0))
        tk.Label(
            info, textvariable=self.var_plan_text, bg="#eff6ff", fg="#475569", anchor="w", justify="left",
            font=("Microsoft YaHei UI", 8),
        ).pack(fill="x", pady=(self._s(2), 0))

        # ---- 开始 / 停止 ----
        run_row = tk.Frame(outer, bg=PAPER)
        run_row.pack(fill="x", pady=(0, self._s(6)))
        self.btn_start = _flat_button(
            run_row, "▶ 开始 (F8)", self._on_hotkey_f8, primary=True,
            font=("Microsoft YaHei UI", 11, "bold"), padx=22, pady=11,
        )
        self.btn_start.pack(side="left", fill="x", expand=True, padx=(0, self._s(8)))
        self.btn_stop = _flat_button(
            run_row, "⏹ 停止 (F9)", self._on_hotkey_f9,
            font=("Microsoft YaHei UI", 10, "bold"), padx=18, pady=11,
        )
        self.btn_stop.pack(side="left")
        tk.Label(
            outer, textvariable=self.var_run_status, bg=PAPER, fg="#0f4c81", anchor="w", justify="left",
            font=("Microsoft YaHei UI", 9, "bold"), wraplength=self._s(570),
        ).pack(fill="x", pady=(0, self._s(8)))

        # ---- 校准工具 ----
        c2 = card()
        self.lbl_calib_badge = tk.Label(
            c2, textvariable=self.var_calib_badge, bg=CARD, fg=INK, anchor="w", justify="left",
            font=("Microsoft YaHei UI", 9, "bold"),
        )
        self.lbl_calib_badge.pack(fill="x")
        tk.Label(
            c2, textvariable=self.var_calib_detail, bg=CARD, fg=MUTED, anchor="w", justify="left",
            font=("Microsoft YaHei UI", 8),
        ).pack(fill="x", pady=(self._s(3), self._s(8)))
        _flat_button(
            c2, "一键录入全部位置（Y 开始 · 右键标记 · 左键拖框）", self._start_guide,
            primary=True, padx=10, pady=9,
        ).pack(fill="x", pady=(0, self._s(6)))
        tools = tk.Frame(c2, bg=CARD)
        tools.pack(fill="x")
        for col in range(4):
            tools.columnconfigure(col, weight=1, uniform="tool")
        tool_buttons = [
            ("测试识图", self._test_vision_now),
            ("导入样本", self._import_template_file),
            ("高级设置", self._open_advanced_dialog),
            ("清空日志", self._clear_log),
        ]
        for i, (text, fn) in enumerate(tool_buttons):
            btn = _flat_button(tools, text, fn, padx=8, pady=6)
            btn.grid(
                row=0, column=i, sticky="we",
                padx=(0, self._s(5) if i < 3 else 0),
            )
        tk.Label(
            c2, textvariable=self.var_action_hint, bg=CARD, fg=MUTED, anchor="w", justify="left",
            font=("Microsoft YaHei UI", 8), wraplength=self._s(560),
        ).pack(fill="x", pady=(self._s(4), 0))

        # ---- 日志 ----
        c3 = tk.Frame(
            outer, bg=CARD, highlightbackground=BORDER, highlightthickness=1, padx=self._s(12), pady=self._s(8)
        )
        c3.pack(fill="both", expand=True)
        tk.Label(c3, text="运行日志", bg=CARD, fg=MUTED, font=("Microsoft YaHei UI", 8, "bold")).pack(anchor="w")
        log_box = tk.Frame(c3, bg=CARD)
        log_box.pack(fill="both", expand=True, pady=(self._s(4), 0))
        self.log_text = tk.Text(
            log_box, height=7, wrap="word", state="disabled", font=("Consolas", 9),
            bg="#f8fafc", fg="#334155", relief="flat", padx=6, pady=4,
        )
        sb = ttk.Scrollbar(log_box, orient="vertical", command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=sb.set)
        self.log_text.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

        footer = tk.Frame(outer, bg=PAPER)
        footer.pack(fill="x", pady=(self._s(6), 0))
        tk.Label(
            footer, text="Y 开始录入 · 右键 标记点位 · 左键 拖框 · N 跳过 · F7 重录 · F8 开始/暂停 · F9 急停",
            bg=PAPER, fg=MUTED, font=("Microsoft YaHei UI", 8),
        ).pack(side="left")
        tk.Label(footer, textvariable=self.var_footer, bg=PAPER, fg=MUTED, font=("Microsoft YaHei UI", 8)).pack(
            side="right"
        )

        self.root.update_idletasks()
        sw, sh = get_screen_size()
        w = min(max(self._s(600), self.root.winfo_reqwidth() + self._s(10)), max(480, sw - 20))
        h = min(max(self._s(600), self.root.winfo_reqheight() + self._s(10)), max(420, sh - 60))
        self.root.geometry(f"{w}x{h}+{max(0, (sw - w) // 2)}+{max(0, (sh - h) // 2)}")

    # ---------------- 配置同步 ----------------

    def _sync_ui_from_config(self) -> None:
        self._suppress_trace = True
        try:
            self.var_mode.set(_rev(MODE_LABELS).get(self.config.mode, next(iter(MODE_LABELS))))
            if self.config.preset_name in PRESETS:
                self.var_preset.set(self.config.preset_name)
            self.var_window_kw.set(self.config.window_title_keyword)
        finally:
            self._suppress_trace = False
        self._refresh_capacity_text()
        self._refresh_calib_summary()

    def _collect_config(self, dry_run: bool = False) -> MacroConfig:
        cfg = MacroConfig.from_dict(self.config.to_dict())
        if hasattr(self, "var_mode"):
            cfg.mode = MODE_LABELS.get(self.var_mode.get(), cfg.mode)
        meta = cfg.get_preset_meta()
        cfg.base_xp_per_item = int(meta["base_xp_per_item"])
        cfg.cost_per_item = int(meta["cost_per_item"])
        cfg.cost_unit = str(meta["cost_unit"])
        if not meta.get("supports_traxus", False):
            cfg.traxus_bonus_pct = 0
        if hasattr(self, "var_window_kw"):
            cfg.window_title_keyword = self.var_window_kw.get().strip() or "Marathon"
        cfg.vault_scan_mode = "vision"
        cfg.dry_run = dry_run
        cfg.round_targets = []
        return cfg

    def _save_config(self) -> None:
        try:
            self.config = self._collect_config(dry_run=False)
            self.config.save(CONFIG_PATH)
        except Exception:
            pass

    def _on_mode_changed(self) -> None:
        if self._suppress_trace:
            return
        self.config.mode = MODE_LABELS.get(self.var_mode.get(), "full")
        self._refresh_capacity_text()
        self._refresh_calib_summary()

    def _on_preset_selected(self, _evt: object = None) -> None:
        new_name = self.var_preset.get()
        if new_name == self.config.preset_name or new_name not in PRESETS:
            return
        self._cancel_calibration()
        self.config = self._collect_config(dry_run=False)
        self.config.switch_scheme(new_name)
        self.config.save(CONFIG_PATH)
        self._sync_ui_from_config()
        meta = self.config.get_preset_meta()
        self._append_log(
            f"🔄 已切换方案：【{meta['item_label']}】| 单件占 {self.config.item_slot_size} 格 | "
            f"分类：{meta['category_label']}"
        )

    def _refresh_capacity_text(self) -> None:
        if not hasattr(self, "var_capacity_text"):
            return
        cfg = self.config
        meta = cfg.get_preset_meta()
        used = max(0, int(cfg.vault_used_slots))
        total = max(1, int(cfg.vault_total_slots))
        free = max(0, total - used)
        slot = max(1, int(cfg.item_slot_size))
        cost = max(1, int(cfg.cost_per_item))
        unit = cfg.cost_unit or "信用点"
        xp = cfg.estimated_xp_per_item()
        bonus = cfg.traxus_bonus_pct if meta.get("supports_traxus") else 0
        bonus_txt = f"（含 Traxus +{bonus}%）" if bonus else ""
        self.var_preset_text.set(
            f"{meta['item_label']} · {cost} {unit} → {xp} 经验/件{bonus_txt} · 占 {slot} 格"
        )
        if cfg.mode == "convert_only":
            self.var_capacity_text.set("仅转化库存 · 不读取仓库容量")
            self.var_plan_text.set("直接开始转化，不购买、不读取余额、不消耗信用点")
            return
        max_items = cfg.compute_max_buy_count()
        if cfg.mode == "queue_test":
            max_items = min(25, max_items)
        if max_items > 0:
            self.var_capacity_text.set(f"保险库 {used}/{total} · 空 {free} 格 · 本轮最多 {max_items} 件")
        else:
            self.var_capacity_text.set(f"保险库 {used}/{total} · 空 {free} 格 · 没有空位")
        if cfg.mode == "queue_test":
            self.var_plan_text.set(
                f"测试：1 轮 {max_items} 件 · 流程与完整模式一致（购买 → 识图 → 滚动入队），但不转化 · 开始前自动重读仓库容量"
            )
            return
        balance = max(0, int(cfg.last_credit_balance))
        if balance > 0 and max_items > 0:
            default_r, max_r = cfg.credit_round_bounds(balance, max_items)
            spent, targets, total, remain = cfg.plan_rounds(default_r, balance, max_items)
            self.var_plan_text.set(
                f"上次余额 {balance:,} · 保留 {cfg.credit_reserve:,} → 默认 {default_r} 轮"
                f"（{total} 件 / 预计 +{total * xp:,} 经验，剩 {remain:,}）"
                " · 开始前自动重读容量与余额"
            )
        else:
            self.var_plan_text.set(
                f"开始前自动读取仓库容量与余额，按保留 {cfg.credit_reserve:,} 计算轮数（可加减调整）"
            )

    def _refresh_estimate(self) -> None:
        self._refresh_capacity_text()

    def _recalc_auto_max_buy(self) -> None:
        self._refresh_capacity_text()

    def _refresh_template_preview(self) -> None:
        self._refresh_calib_summary()

    def _refresh_calib_summary(self) -> None:
        try:
            cfg = self._collect_config()
        except Exception:
            return
        meta = cfg.get_preset_meta()
        errors = cfg.validate(base_dir=APP_DIR)
        if not errors and cfg.uses_client_points():
            ref = cfg.vault_search_top_left if cfg.mode != "buy_only" else cfg.armory_item_point
            try:
                cfg.for_window((0, 0, ref.client_width, ref.client_height))
            except ValueError as exc:
                errors.append(str(exc))
        if not errors:
            self.var_calib_badge.set(f"● {meta['item_label']} · 校准就绪")
            self.lbl_calib_badge.configure(fg="#15803d")
        else:
            self.var_calib_badge.set(f"● 还有 {len(errors)} 项未完成：{errors[0]}")
            self.lbl_calib_badge.configure(fg="#dc2626")

        rx, ry, rw, rh = cfg.get_search_rect()
        tpl_path = cfg.resolve_template_path(APP_DIR)
        if tpl_path.exists():
            try:
                img = RGBImage.load_ppm(tpl_path)
                sat = badge_max_saturation(img, 0, 0, img.width, img.height)
                tpl_txt = f"样本 {img.width}×{img.height} " + ("灰装✔" if sat <= 52 else f"彩色({sat})⚠")
            except Exception:
                tpl_txt = "样本读取失败"
        else:
            tpl_txt = "样本未截取"
        rect_txt = f"识图区 {rw}×{rh}" if rw >= 40 and rh >= 40 else "识图区未框选"
        bx, by, bw, bh = cfg.get_credit_ocr_rect()
        bal_txt = f"余额区 {bw}×{bh}" if bw >= 12 and bh >= 8 else "余额区未框选(按比例默认)"
        steps = get_calibration_steps(cfg)
        points = sum(1 for key, _, _ in steps if getattr(cfg, key).is_valid())
        self.var_calib_detail.set(f"{tpl_txt} · {rect_txt} · {bal_txt} · 点位 {points}/{len(steps)}")

        confirm_short = {
            "smart_confirm": "绿按钮长按左键+自动补长按C",
            "hold_lmb": "绿按钮长按左键",
            "hold_key": f"长按 {cfg.converter_confirm_key.upper()}",
        }.get(cfg.converter_confirm_mode, cfg.converter_confirm_mode)
        self.var_action_hint.set(
            f"购买：{_rev(BUY_MODE_LABELS).get(cfg.buy_action_mode, cfg.buy_action_mode)} | "
            f"最终确认：{confirm_short} | 回放 {cfg.replay_speed:g}× · 界面切换 {cfg.replay_ui_delay_sec:.2f}s · "
            f"滚动后 {cfg.replay_scroll_settle_sec:.2f}s / 每格 {cfg.replay_scroll_step_sec:.3f}s"
        )
        if not self.engine.is_running:
            self.btn_start.configure(text="▶ 开始 (F8)")

    def _on_engine_capacity(self, used: int, total: int) -> None:
        self.config.vault_used_slots = max(0, int(used))
        self.config.vault_total_slots = max(1, int(total))
        self._refresh_capacity_text()
        try:
            self.config.save(CONFIG_PATH)
        except Exception:
            pass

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
                if not getattr(self.config, "tutorial_seen", False):
                    self.root.after(150, lambda: self._show_tutorial_dialog(first_time=True))

            def _decline() -> None:
                dlg.destroy()
                self._on_close()

            dlg.protocol("WM_DELETE_WINDOW", _decline)
            ttk.Button(btn_bar, text="同意并继续（我自负风险）", style="Primary.TButton", command=_agree).pack(
                side="right"
            )
            ttk.Button(btn_bar, text="退出，我还是手点吧", command=_decline).pack(side="right", padx=(0, self._s(8)))
        else:
            ttk.Button(btn_bar, text="知道了，杜兰达尔", style="Primary.TButton", command=dlg.destroy).pack(
                side="right"
            )

        dlg.update_idletasks()
        sw, sh = get_screen_size()
        ww = min(dlg.winfo_reqwidth() + self._s(16), sw - self._s(60))
        wh = min(dlg.winfo_reqheight() + self._s(16), sh - self._s(80))
        dlg.geometry(f"{ww}x{wh}+{(sw - ww) // 2}+{(sh - wh) // 2}")

    # ---------------- 使用教程弹窗 ----------------

    def _show_tutorial_dialog(self, first_time: bool = False) -> None:
        dlg = tk.Toplevel(self.root)
        dlg.title(TUTORIAL_TITLE)
        dlg.configure(bg=PAPER)
        try:
            dlg.attributes("-topmost", True)
        except Exception:
            pass
        sw, sh = get_screen_size()
        ww = min(self._s(780), max(self._s(520), sw - self._s(80)))
        wh = min(self._s(720), max(self._s(420), sh - self._s(100)))

        pad = tk.Frame(dlg, bg=PAPER, padx=self._s(18), pady=self._s(14))
        pad.pack(fill="both", expand=True)
        head = tk.Frame(pad, bg=PAPER)
        head.pack(fill="x", pady=(0, self._s(8)))
        tk.Label(head, text=TUTORIAL_TITLE, bg=PAPER, fg=INK, font=("Microsoft YaHei UI", 15, "bold")).pack(side="left")
        tk.Label(
            head, text=f"v{APP_VERSION} · {APP_AUTHOR}", bg=PAPER, fg=MUTED, font=("Microsoft YaHei UI", 8)
        ).pack(side="right", pady=(self._s(6), 0))

        box = tk.Frame(pad, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        box.pack(fill="both", expand=True)
        txt = tk.Text(
            box, wrap="word", font=("Microsoft YaHei UI", 10), bg=CARD, fg="#1f2937",
            relief="flat", padx=self._s(14), pady=self._s(10), spacing1=2, spacing3=4, cursor="arrow",
        )
        sb = ttk.Scrollbar(box, orient="vertical", command=txt.yview)
        txt.configure(yscrollcommand=sb.set)
        txt.tag_configure(
            "h", font=("Microsoft YaHei UI", 11, "bold"), foreground="#1e40af",
            spacing1=self._s(10), spacing3=self._s(4),
        )
        for title, body in TUTORIAL_SECTIONS:
            txt.insert("end", title + "\n", ("h",))
            txt.insert("end", body.strip() + "\n\n")
        txt.configure(state="disabled")
        txt.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

        def _close() -> None:
            try:
                if first_time and not getattr(self.config, "tutorial_seen", False):
                    self.config.tutorial_seen = True
                    self.config.save(CONFIG_PATH)
            except Exception:
                pass
            dlg.destroy()

        dlg.protocol("WM_DELETE_WINDOW", _close)
        bar = tk.Frame(pad, bg=PAPER)
        bar.pack(fill="x", pady=(self._s(10), 0))
        tk.Label(
            bar, text="以后可在主界面右上角「使用教程」或「高级设置」里再次查看",
            bg=PAPER, fg=MUTED, font=("Microsoft YaHei UI", 8),
        ).pack(side="left")
        _flat_button(bar, "开始使用" if first_time else "关闭", _close, primary=True, padx=18, pady=8).pack(
            side="right"
        )
        dlg.bind("<Escape>", lambda _e: _close())
        dlg.update_idletasks()
        dlg.geometry(f"{ww}x{wh}+{max(0, (sw - ww) // 2)}+{max(0, (sh - wh) // 2)}")
        try:
            dlg.grab_set()
            dlg.lift()
            dlg.focus_force()
        except Exception:
            pass
        txt.see("1.0")

    # ---------------- 微信截图式拖框选区 & 本地图片导入 ----------------

    def _begin_snip(
        self,
        banner_text: str,
        on_done: Callable[[int, int, int, int, RGBImage, Tuple[int, int, int, int]], None],
        keep_wizard: bool = False,
        square: bool = False,
        delay: float = 0.8,
    ) -> None:
        if self.engine.is_running or self._snip_active:
            return
        if not keep_wizard:
            self._cancel_calibration()
        self._snip_active = True
        self._snip_token += 1
        token = self._snip_token
        self._append_log(f"✂ {delay:g} 秒后自动定格屏幕：{banner_text}（请切到游戏对应页面，鼠标移到空白处避免浮窗遮挡）")
        self.hud.show(
            title=f"✂ {delay:g} 秒后定格屏幕：{banner_text}",
            subtitle="不用按键，定格后直接按住左键拖框；右键可取消，再点右键重新定格",
            bg="#0f172a",
            accent="#22c55e",
        )
        _beep(880, 75)

        def _capture_and_open() -> None:
            time.sleep(max(0.1, delay))
            if token != self._snip_token or not self._snip_active:
                return
            self.ui_queue.put(lambda: self._open_snip_overlay(banner_text, on_done, square))

        threading.Thread(target=_capture_and_open, daemon=True).start()

    def _open_snip_overlay(
        self,
        banner_text: str,
        on_done: Callable[[int, int, int, int, RGBImage, Tuple[int, int, int, int]], None],
        square: bool = False,
    ) -> None:
        self.hud.hide()
        self.root.update_idletasks()
        time.sleep(0.08)
        sw, sh = get_screen_size()
        try:
            client = get_game_client(self.var_window_kw.get().strip() or "Marathon")
            full_img = capture_screen_region(0, 0, sw, sh)
        except Exception as exc:
            self._snip_active = False
            messagebox.showerror("截屏失败", str(exc))
            self._reshow_wizard_if_active()
            return

        if full_img.is_mostly_black():
            self._snip_active = False
            self._append_log("❌ 截屏画面为全黑！请将游戏显示模式改为「无边框窗口」后重试。")
            messagebox.showwarning(
                "截屏画面全黑",
                "检测到截屏画面全黑！\n请将游戏画面改为「无边框窗口 (Borderless Windowed)」，或用「导入样本」。",
            )
            self._reshow_wizard_if_active()
            return

        def _handle_selected(rx: int, ry: int, rw: int, rh: int, cropped: RGBImage) -> None:
            if not self._snip_active:
                return
            self._snip_active = False
            self._snip_overlay = None
            try:
                Point.record(rx, ry, client)
                Point.record(rx + rw - 1, ry + rh - 1, client)
            except ValueError:
                messagebox.showwarning("框选超出窗口", "请在游戏客户区内框选")
                return
            on_done(rx - client[0], ry - client[1], rw, rh, cropped, client)

        def _handle_cancel() -> None:
            self._snip_active = False
            self._snip_overlay = None
            # 右键取消时全局右键监听可能刚好滞后触发，短暂屏蔽避免立刻又定格
            self._rmouse_block_until = time.monotonic() + 0.6
            self._wizard_armed = False
            self._append_log("⏹ 已取消拖框选区，按 Y 可重新开始录入")
            if 0 <= getattr(self, "_wizard_idx", -1) < len(getattr(self, "_wizard_steps", [])):
                self._show_wizard_hud()

        self._snip_overlay = ScreenSnipOverlay(
            self.root, full_img, banner_text, _handle_selected, _handle_cancel, square=square
        )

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
            self._refresh_calib_summary()
            self._append_log(f"📂 已导入【{item_label}】样本：{Path(file_path).name} ({img.width}×{img.height})")
            _beep(1150, 80)
        except Exception as exc:
            messagebox.showerror("导入失败", f"无法解析图片：\n{exc}")

    # ---------------- 一键录入向导（点位 + 拖框区域整合为同一流程） ----------------

    def _build_wizard_steps(self, cfg: MacroConfig) -> List[Tuple[str, str, str, str]]:
        """生成统一录入步骤：[(kind, key, label, prompt), ...]。

        kind = "point"（右键标记鼠标位置）或 "vault_area" / "sample" / "credit_area"（自动定格后左键拖框）。
        顺序：军械库购买两点 → 保险库识图区 → 滚动条 → 目标样本 → 余额识别区 → 转化器点位。
        军械库 / 保险库 / 物品分类的界面切换统一用快捷键（默认 E / Q / S），不再录入点击点位。
        """
        meta = cfg.get_preset_meta()
        calib = get_calibration_steps(cfg)
        guide_keys = set(GUIDE_KEYS)
        buy_steps = [("point", k, lab, pr) for k, lab, pr in calib if k in guide_keys]
        rest_steps = [
            ("point", k, lab, pr) for k, lab, pr in calib
            if k not in guide_keys and k != "vault_scroll_point"
        ]
        region_steps: List[Tuple[str, str, str, str]] = []
        need_vision = cfg.mode != "buy_only" and cfg.vault_scan_mode == "vision"
        if need_vision:
            region_steps.append((
                "vault_area", "vault_search", "保险库识图区",
                "仓库界面：从左上角「全部」字样开始拖框，下边框拖到保险库物品列表底部",
            ))
            region_steps.append((
                "point", "vault_scroll_point", "滚动条",
                "把鼠标移到保险库右侧的滚动条上（之后滚动时鼠标会停在这里），右键标记",
            ))
            region_steps.append((
                "sample", "template", f"目标样本 · {meta['item_label']}",
                "从仓库里选一把小手枪，左键拖框框住整张卡片（1:1 正方形，含左上角品质角标），用于后续识别",
            ))
        if cfg.mode in ("full", "queue_test"):
            region_steps.append((
                "credit_area", "credit_ocr", "余额识别区",
                "左键拖框框住左上角信用点数字（如 126,527，四周留一点边距）",
            ))
        return buy_steps + region_steps + rest_steps

    def _start_guide(self, restart: bool = False) -> None:
        """一键录入：所有需要录入的点位与拖框区域串成一套流程。

        向导进行中再次点击主界面按钮 = 取消录入；F7 传 restart=True 从头重来。
        每一步先按「Y」开始录入：
          · 点位步骤 → 右键 标记当前鼠标位置；
          · 拖框步骤 → 自动定格屏幕后直接按住左键拖框；
        已经录入过的步骤可按「N」跳过。
        """
        if self.engine.is_running:
            return
        if self._wizard_idx >= 0 and not restart:
            self._cancel_guide("⏹ 已取消一键录入")
            return
        if not self.config.disclaimer_accepted or self._snip_active:
            return
        self._cancel_calibration()
        cfg = self._collect_config()
        steps = self._build_wizard_steps(cfg)
        if not steps:
            messagebox.showinfo("无需录入", "当前模式不需要录入任何位置。")
            return
        self._wizard_steps = steps
        self._wizard_idx = 0
        self._wizard_client_size = None
        self._wizard_armed = False
        self._show_wizard_hud()
        self._append_log(
            f"🧭 开始一键录入（共 {len(steps)} 步）：按浮层提示，按 Y 开始录入当前步骤"
            "（点位右键标记 / 区域左键拖框），按 N 跳过已录入。"
        )
        _beep(880, 75)

    def _abort_wizard_snip(self) -> None:
        overlay = getattr(self, "_snip_overlay", None)
        self._snip_overlay = None
        if overlay is not None:
            try:
                overlay.close()
            except Exception:
                pass
        if getattr(self, "_snip_active", False):
            self._snip_active = False
            self._snip_token = getattr(self, "_snip_token", 0) + 1

    def _cancel_guide(self, message: str = "⏹ 已取消一键录入") -> None:
        self._abort_wizard_snip()
        self._wizard_armed = False
        self._cancel_calibration()
        self._append_log(message)
        _beep(420, 80)

    def _show_wizard_hud(self, log_step: bool = True) -> None:
        if 0 <= self._wizard_idx < len(self._wizard_steps):
            kind, _key, label, prompt = self._wizard_steps[self._wizard_idx]
            total = len(self._wizard_steps)
            armed = bool(getattr(self, "_wizard_armed", False))
            action = "右键标记" if kind == "point" else "左键拖框"
            step = f"录入 {self._wizard_idx + 1}/{total} · {action}：{prompt}"
            self.var_action_hint.set(step)
            self.var_run_status.set(f"等待录入 ({self._wizard_idx + 1}/{total})：【{label}】")
            if log_step:
                self._append_log(step)
            if kind == "point":
                subtitle = (
                    "已开始录入：右键 标记当前鼠标位置   ·   N 跳过   ·   F7 从头开始"
                    if armed
                    else "按 Y 开始录入   ·   N 跳过已录入   ·   F7 从头开始"
                )
            else:
                subtitle = (
                    "已开始录入：按住左键拖框（右键/Esc 取消）   ·   F7 从头开始"
                    if armed
                    else "按 Y 开始录入（自动定格屏幕后直接左键拖框）   ·   N 跳过已录入   ·   F7 从头开始"
                )
            self.hud.show(
                title=step,
                subtitle=subtitle,
                bg="#0f172a",
                accent="#38bdf8" if kind == "point" else "#22c55e",
            )

    def _cancel_calibration(self) -> None:
        if self._wizard_idx >= 0:
            self._wizard_steps = []
            self._wizard_idx = -1
            self._wizard_client_size = None
            self._wizard_armed = False
            self.hud.hide()
            self.var_run_status.set("待机中")
            self._refresh_calib_summary()

    def _advance_wizard(self) -> None:
        self._wizard_armed = False
        self._wizard_idx += 1
        self._refresh_calib_summary()
        if self._wizard_idx >= len(self._wizard_steps):
            self._wizard_steps = []
            self._wizard_idx = -1
            self._wizard_client_size = None
            title = "全部位置录入完成"
            self.var_run_status.set(title)
            self._append_log("✔ 全部位置录入完成，可点「测试识图」验收或直接开始")
            self.hud.show(title, "点位、识图区、样本与余额区均已保存", bg="#14532d", accent="#4ade80")
            _beep(1200, 90)
            self.root.after(3000, self._hide_hud_if_idle)
            return
        _beep(780 + 110 * min(self._wizard_idx, 5), 95)
        self._show_wizard_hud()

    def _wizard_retry_current(self, message: str) -> None:
        self._wizard_armed = False
        self._append_log(f"⚠ {message}")
        self.hud.show("⚠ " + message, "当前步骤未保存，按 Y 重新开始录入 · 按 N 跳过", bg="#78350f", accent="#facc15")
        _beep(340, 90)
        self.root.after(1800, self._reshow_wizard_if_active)

    def _reshow_wizard_if_active(self) -> None:
        if 0 <= self._wizard_idx < len(self._wizard_steps) and not self._snip_active:
            self._show_wizard_hud(log_step=False)

    def _on_hotkey_y(self) -> None:
        """Y：开始录入当前步骤（点位 → 右键标记；区域 → 定格后左键拖框）。"""
        if self.engine.is_running or self._snip_active:
            return
        if self._credits_dialog_open or self._capacity_reading:
            return
        if not (0 <= self._wizard_idx < len(self._wizard_steps)):
            return
        kind, _key, label, _prompt = self._wizard_steps[self._wizard_idx]
        if getattr(self, "_wizard_armed", False):
            if kind == "point":
                self.hud.show(
                    "已开始录入：右键 标记当前鼠标位置",
                    "N 跳过已录入   ·   F7 从头开始",
                    bg="#0f172a",
                    accent="#38bdf8",
                )
            return
        self._wizard_armed = True
        self._append_log(
            f"▶ 开始录入【{label}】："
            + ("右键 标记当前鼠标位置" if kind == "point" else "画面定格后直接按住左键拖框")
        )
        _beep(920, 70)
        self._show_wizard_hud(log_step=False)
        if kind != "point":
            self._wizard_start_region_snip(kind)

    def _on_hotkey_n(self) -> None:
        """N：跳过当前步骤（仅当该位置/区域已经录入过）。"""
        if self.engine.is_running:
            return
        if self._credits_dialog_open or self._capacity_reading:
            return
        if not (0 <= self._wizard_idx < len(self._wizard_steps)):
            return
        kind, key, label, prompt = self._wizard_steps[self._wizard_idx]
        if not self._wizard_step_recorded(kind, key):
            self._append_log(f"⏭ 【{label}】尚未录入，不能跳过")
            self.hud.show(f"【{label}】尚未录入，无法跳过", prompt[:64], bg="#78350f", accent="#facc15")
            _beep(340, 90)
            self.root.after(1600, self._reshow_wizard_if_active)
            return
        self._abort_wizard_snip()
        self._append_log(f"⏭ 已录入，按 N 跳过【{label}】")
        _beep(880, 70)
        self._advance_wizard()

    def _on_rmouse_click(self) -> None:
        """右键：仅在已按 Y 开始录入的点位步骤中标记当前鼠标位置。"""
        if self.engine.is_running or not self.config.disclaimer_accepted:
            return
        if self._snip_active or self._credits_dialog_open or self._capacity_reading:
            return
        if time.monotonic() < self._rmouse_block_until:
            return
        if not (0 <= self._wizard_idx < len(self._wizard_steps)):
            return
        if not getattr(self, "_wizard_armed", False):
            return
        kind, _key, _label, _prompt = self._wizard_steps[self._wizard_idx]
        if kind != "point":
            return
        self._record_wizard_point()

    def _wizard_step_recorded(self, kind: str, key: str) -> bool:
        try:
            cfg = self._collect_config()
        except Exception:
            return False
        if kind == "point":
            pt = getattr(cfg, key, None)
            return bool(pt is not None and pt.is_valid())
        if kind == "vault_area":
            return not cfg.needs_vault_drag()
        if kind == "credit_area":
            return cfg.credit_ocr_top_left.is_valid() and cfg.credit_ocr_bottom_right.is_valid()
        if kind == "sample":
            return cfg.resolve_template_path(APP_DIR).exists()
        return False

    def _wizard_start_region_snip(self, kind: str) -> None:
        item_label = self.config.get_preset_meta()["item_label"]

        if kind == "vault_area":
            def _done(rx: int, ry: int, rw: int, rh: int, _cropped: RGBImage, client: Tuple[int, int, int, int]) -> None:
                if rw < 60 or rh < 60:
                    self._wizard_retry_current("框选区域太小，请覆盖整个保险库物品列表区")
                    return
                cfg = self._collect_config()
                cfg.vault_search_top_left = Point(rx, ry, True, *client[2:])
                cfg.vault_search_bottom_right = Point(rx + rw - 1, ry + rh - 1, True, *client[2:])
                cfg.save(CONFIG_PATH)
                self.config = cfg
                self._append_log(f"✔ 已框选保险库识图区：({rx}, {ry}) 大小 {rw}×{rh}")
                _beep(1180, 90)
                self._advance_wizard()

            self._begin_snip(
                "仓库界面：从左上「全部」拖到保险库物品列表底部",
                _done, keep_wizard=True,
            )
            return

        if kind == "sample":
            def _done(rx: int, ry: int, rw: int, rh: int, cropped: RGBImage, client: Tuple[int, int, int, int]) -> None:
                if rw < 20 or rh < 20:
                    self._wizard_retry_current("样本框选太小，请框住整张目标卡片")
                    return
                tpl_path = self.config.resolve_template_path(APP_DIR)
                cropped.save_ppm(tpl_path)
                sat = badge_max_saturation(cropped, 0, 0, rw, rh)
                self._save_config()
                self._refresh_calib_summary()
                if sat > 52:
                    self._append_log(
                        f"📷 已截取【{item_label}】样本 ({rw}×{rh})，角标饱和度={sat}（若刷彩色物品请取消灰装安全锁）"
                    )
                else:
                    self._append_log(f"📷 已截取【{item_label}】灰装样本 ({rw}×{rh}，角标饱和度 {sat} ✔)")
                _beep(1180, 90)
                self._advance_wizard()

            self._begin_snip(
                f"从仓库里选一把小手枪，拖框框住整张卡片（1:1 正方形，含左上角品质角标）",
                _done, keep_wizard=True, square=True,
            )
            return

        if kind == "credit_area":
            def _done(rx: int, ry: int, rw: int, rh: int, _cropped: RGBImage, client: Tuple[int, int, int, int]) -> None:
                if rw < 12 or rh < 8:
                    self._wizard_retry_current("余额框选区域太小，请框住左上角信用点数字")
                    return
                cfg = self._collect_config()
                cfg.credit_ocr_top_left = Point(rx, ry, True, *client[2:])
                cfg.credit_ocr_bottom_right = Point(rx + rw - 1, ry + rh - 1, True, *client[2:])
                cfg.save(CONFIG_PATH)
                self.config = cfg
                self._append_log(f"✔ 已框选余额识别区：({rx}, {ry}) 大小 {rw}×{rh}")
                _beep(1180, 90)
                # 后台试读一次余额（用桌面绝对坐标）
                dx, dy = client[0] + rx, client[1] + ry

                def _probe() -> None:
                    try:
                        value = ocr_credit_balance(capture_screen_region(dx, dy, rw, rh))
                    except Exception:
                        value = None
                    if value is not None:
                        self.ui_queue.put(lambda v=value: self._append_log(f"   试读余额：{v:,}"))
                    else:
                        self.ui_queue.put(lambda: self._append_log("   ⚠ 试读余额失败，请确认框住了左上角纯数字区域"))

                threading.Thread(target=_probe, daemon=True).start()
                self._advance_wizard()

            self._begin_snip(
                "框选左上角信用点余额数字区域（如 126,527，四周留一点边距）", _done, keep_wizard=True
            )

    def _record_wizard_point(self) -> None:
        """点位步骤：右键标记当前鼠标位置并保存。"""
        if not (0 <= self._wizard_idx < len(self._wizard_steps)):
            return
        kind, key, label, _prompt = self._wizard_steps[self._wizard_idx]
        if kind != "point":
            return
        try:
            client = get_game_client(self.var_window_kw.get().strip() or "Marathon")
            pt = Point.record(*get_cursor_pos(), client)
            if self._wizard_client_size is not None and tuple(client[2:]) != self._wizard_client_size:
                raise ValueError("窗口尺寸已改变，请点主界面按钮取消后重新录入")
            cfg = self._collect_config()
            setattr(cfg, key, pt)
            if key == "buy_confirm_point":
                cfg.buy_action_mode = "menu_then_buy"
            cfg.save(CONFIG_PATH)
            self.config = cfg
            self._wizard_client_size = tuple(client[2:])
            self._refresh_calib_summary()
        except (OSError, ValueError, tk.TclError) as exc:
            self._append_log(f"录点未成功：{exc}")
            self.hud.show(str(exc), f"当前步骤：{label} · 右键重试", bg="#78350f", accent="#facc15")
            _beep(340, 90)
            self.root.after(1800, self._reshow_wizard_if_active)
            return
        self._append_log(f"【{label}】窗口内 ({pt.x}, {pt.y}) · {client[2]}×{client[3]}")
        self._advance_wizard()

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
            if messagebox.askyesno(f"未截取【{meta['item_label']}】样本", "现在打开「一键录入全部位置」向导吗？"):
                self._start_guide()
            return
        if rw < 40 or rh < 40:
            if messagebox.askyesno("未框选保险库区域", "现在打开「一键录入全部位置」向导吗？"):
                self._start_guide()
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
                runtime = cfg.for_window(get_game_client(cfg.window_title_keyword)) if cfg.uses_client_points() else cfg
                rx, ry, rw, rh = runtime.get_search_rect()
                park_x, park_y = runtime.scroll_point()
                self.driver.move_mouse(park_x, park_y, duration=0.06)
                time.sleep(0.22)

                tpl = RGBImage.load_ppm(tpl_path)
                if rw < tpl.width or rh < tpl.height:
                    self.ui_queue.put(
                        lambda: self._append_log(
                            f"❌ 识图区 ({rw}×{rh}) 比样本 ({tpl.width}×{tpl.height}) 小，请重新「一键录入全部位置」框选保险库。"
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

    # ---------------- 开始流程：自动读容量 → 询问信用点 → 启动 ----------------

    def _on_hotkey_f8(self) -> None:
        if self._wizard_idx >= 0 or self._snip_active or not self.config.disclaimer_accepted:
            return
        if getattr(self, "_credits_dialog_open", False) or getattr(self, "_capacity_reading", False):
            return
        if self.engine.is_running:
            paused = self.engine.toggle_pause()
            _beep(520 if paused else 920, 80)
            return
        self._request_start()

    def _request_start(self) -> None:
        if self.engine.is_running or self._snip_active or self._capacity_reading or self._credits_dialog_open:
            return
        self._cancel_calibration()
        cfg = self._collect_config()
        errors = cfg.validate(base_dir=APP_DIR)
        if errors:
            _beep(340, 140)
            messagebox.showwarning("尚未完成准备", "配置不完整：\n- " + "\n- ".join(errors))
            return
        if cfg.mode == "convert_only":
            self._start_convert_only(cfg)
            return
        cx, cy, cw, ch = cfg.get_capacity_ocr_rect()
        can_cap = cw >= 20 and ch >= 10
        if not can_cap and cfg.mode in ("full", "queue_test"):
            messagebox.showinfo(
                "先框选保险库",
                "请先点「一键录入全部位置」框出保险库区域。\n之后每次开始都会自动读取右上角容量数字。",
            )
            return
        self._read_start_data(cfg, can_cap=can_cap)

    def _start_convert_only(self, cfg: MacroConfig) -> None:
        """仅转化库存：不读取仓库容量、不读取余额、不弹窗，直接开始。"""
        cfg.rounds = 1
        cfg.round_targets = [max(1, cfg.effective_items_per_round())]
        cfg.credits_to_spend = 0
        ok, msg = self.engine.start(cfg, countdown_sec=2.0)
        if not ok:
            _beep(340, 140)
            messagebox.showwarning("尚未完成准备", msg)
            return
        _beep(960, 85)
        self.btn_start.configure(text="⏸ 暂停 / 继续 (F8)")
        self._append_log("▶ 仅转化库存：不读取容量与余额，直接开始（1 轮）")

    def _read_start_data(self, cfg: MacroConfig, can_cap: bool) -> None:
        self._capacity_reading = True
        self._capacity_cancel.clear()
        need_balance = cfg.mode == "full"
        tip = "仓库容量与左上角余额" if need_balance else "仓库容量"
        self.var_run_status.set(f"正在读取{tip}...")
        self._append_log(f"🧮 开始前自动读取{tip}（请停留在保险库页面）...")
        self.hud.show(
            f"🧮 2 秒后自动读取{tip}...",
            "请切回游戏保险库页面，读取完成后确认轮数",
            bg="#0f172a",
            accent="#38bdf8",
        )
        _beep(880, 70)
        kw = cfg.window_title_keyword

        def _worker() -> None:
            cap_res: Optional[Tuple[int, int]] = None
            bal_res: Optional[int] = None
            client = None
            if can_cap or need_balance:
                time.sleep(2.0)
            for attempt in range(2):
                if client is None:
                    try:
                        client = get_game_client(kw)
                    except ValueError:
                        try:
                            client = find_game_client(kw)
                        except ValueError:
                            client = None
                runtime: Optional[MacroConfig] = None
                if client is not None or not cfg.uses_client_points():
                    try:
                        runtime = cfg.for_window(client) if (client is not None and cfg.uses_client_points()) else cfg
                    except Exception:
                        runtime = None
                if runtime is not None:
                    if can_cap and cap_res is None:
                        try:
                            area = runtime.get_capacity_ocr_rect()
                            if area[2] >= 20 and area[3] >= 10:
                                cap_res = ocr_vault_capacity(capture_screen_region(*area))
                        except Exception:
                            cap_res = None
                    if need_balance and bal_res is None:
                        try:
                            bx, by, bw, bh = runtime.get_credit_ocr_rect()
                            if (bw < 12 or bh < 8) and client is not None:
                                bx = client[0] + round(client[2] * 0.21)
                                by = client[1] + round(client[3] * 0.005)
                                bw = max(32, round(client[2] * 0.16))
                                bh = max(16, round(client[3] * 0.055))
                            if bw >= 12 and bh >= 8:
                                bal_res = ocr_credit_balance(capture_screen_region(bx, by, bw, bh))
                        except Exception:
                            bal_res = None
                if (not can_cap or cap_res is not None) and (not need_balance or bal_res is not None):
                    break
                if attempt == 0:
                    time.sleep(0.35)
            self.ui_queue.put(lambda c=cap_res, b=bal_res: self._on_start_data(c, b))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_start_data(self, cap_res: Optional[Tuple[int, int]], bal_res: Optional[int]) -> None:
        if self._capacity_cancel.is_set():
            self._capacity_cancel.clear()
            self._capacity_reading = False
            self.hud.hide()
            self.var_run_status.set("待机 · 已取消")
            return
        self._capacity_reading = False
        self.hud.hide()
        if cap_res is not None:
            used, total = cap_res
            self._on_engine_capacity(used, total)
            self._append_log(f"✔ 已读取仓库容量：{used}/{total}（空 {max(0, total - used)} 格）")
        else:
            self._append_log("⚠ 未能读取仓库容量，沿用上次记录；请确认游戏停留在保险库页面")
        if bal_res is not None:
            self.config.last_credit_balance = max(0, int(bal_res))
            try:
                self.config.save(CONFIG_PATH)
            except Exception:
                pass
            self._append_log(f"✔ 已读取余额：{self.config.last_credit_balance:,} 信用点")
            self._refresh_capacity_text()
        else:
            self._append_log("⚠ 未能识别余额；可在弹窗中手动确认余额，或点「框选余额」重新框选")
        cfg = self._collect_config()
        if cfg.mode == "full":
            max_items = cfg.compute_max_buy_count()
            if max_items <= 0:
                self.var_run_status.set("待机 · 保险库已满")
                messagebox.showwarning(
                    "保险库已满",
                    f"当前保险库 {cfg.vault_used_slots}/{cfg.vault_total_slots}，没有空位可购买。\n请先转化或清理保险库。",
                )
                return
            balance = max(0, int(cfg.last_credit_balance))
            chosen = self._ask_rounds_dialog(cfg, max_items, balance, bal_res is not None)
            if chosen is None:
                self.var_run_status.set("待机 · 已取消")
                return
            rounds, balance_used = chosen
            self._start_with_rounds(rounds, balance_used, max_items)
        else:
            self._start_plain(cfg)

    def _ask_rounds_dialog(
        self, cfg: MacroConfig, max_items: int, balance: int, ocr_ok: bool
    ) -> Optional[Tuple[int, int]]:
        unit = cfg.cost_unit or "信用点"
        meta = cfg.get_preset_meta()
        reserve = max(0, int(cfg.credit_reserve))
        xp_each = cfg.estimated_xp_per_item()
        dlg = tk.Toplevel(self.root)
        self._credits_dialog = dlg
        dlg.title("确认运行轮数")
        dlg.configure(bg=CARD)
        dlg.resizable(False, False)
        try:
            dlg.attributes("-topmost", True)
        except Exception:
            pass
        self._credits_dialog_open = True

        pad = tk.Frame(dlg, bg=CARD, padx=self._s(22), pady=self._s(18))
        pad.pack(fill="both", expand=True)
        tk.Label(pad, text="确认运行轮数", bg=CARD, fg=INK, font=("Microsoft YaHei UI", 14, "bold")).pack(anchor="w")
        tk.Label(
            pad,
            text=(
                f"仓库 {cfg.vault_used_slots}/{cfg.vault_total_slots} · "
                f"空 {max(0, cfg.vault_total_slots - cfg.vault_used_slots)} 格 · 每轮最多 {max_items} 件 · "
                f"每件 {cfg.cost_per_item} {unit} → {xp_each} 经验"
            ),
            bg=CARD, fg=MUTED, font=("Microsoft YaHei UI", 8),
        ).pack(anchor="w", pady=(self._s(6), self._s(2)))

        bal_row = tk.Frame(pad, bg=CARD)
        bal_row.pack(fill="x", pady=(self._s(10), self._s(4)))
        tk.Label(bal_row, text="余额", bg=CARD, fg=MUTED, font=("Microsoft YaHei UI", 9)).pack(side="left")
        var_balance = tk.StringVar(value=str(max(0, balance)))
        if ocr_ok:
            tk.Label(
                bal_row, text=f"{balance:,} {unit}", bg=CARD, fg=INK,
                font=("Microsoft YaHei UI", 13, "bold"),
            ).pack(side="left", padx=(self._s(8), self._s(8)))
        else:
            bal_entry = tk.Entry(
                bal_row, textvariable=var_balance, width=11, font=("Microsoft YaHei UI", 13, "bold"),
                fg=INK, bg="#f8fafc", relief="solid", bd=1, justify="center",
            )
            bal_entry.pack(side="left", padx=(self._s(8), self._s(6)), ipady=self._s(3))
            tk.Label(bal_row, text=unit, bg=CARD, fg=INK, font=("Microsoft YaHei UI", 9, "bold")).pack(side="left")
            tk.Label(
                bal_row, text="（未识别到，请手动确认）", bg=CARD, fg="#b45309", font=("Microsoft YaHei UI", 8)
            ).pack(side="left", padx=(self._s(6), 0))
        tk.Label(
            pad,
            text=f"自动保留 {reserve:,} {unit} 后计算轮数；点 − / + 可修改轮数（+ 会动用预留，最多花光余额）",
            bg=CARD, fg=MUTED, font=("Microsoft YaHei UI", 8),
        ).pack(anchor="w")

        ctrl = tk.Frame(pad, bg=CARD)
        ctrl.pack(fill="x", pady=(self._s(14), self._s(6)))
        var_rounds = tk.StringVar(value="1")
        btn_minus = _flat_button(ctrl, "−", lambda: _step(-1), font=("Microsoft YaHei UI", 14, "bold"), padx=16, pady=4)
        btn_minus.pack(side="left")
        rounds_entry = tk.Entry(
            ctrl, textvariable=var_rounds, width=5, font=("Microsoft YaHei UI", 16, "bold"),
            fg=INK, bg="#f8fafc", relief="solid", bd=1, justify="center",
        )
        rounds_entry.pack(side="left", padx=self._s(10), ipady=self._s(4))
        btn_plus = _flat_button(ctrl, "+", lambda: _step(1), font=("Microsoft YaHei UI", 14, "bold"), padx=16, pady=4)
        btn_plus.pack(side="left")
        tk.Label(ctrl, text="轮", bg=CARD, fg=INK, font=("Microsoft YaHei UI", 11, "bold")).pack(
            side="left", padx=(self._s(8), 0)
        )
        var_hint = tk.StringVar(value="")
        tk.Label(ctrl, textvariable=var_hint, bg=CARD, fg=MUTED, font=("Microsoft YaHei UI", 8)).pack(
            side="left", padx=(self._s(14), 0)
        )

        var_preview = tk.StringVar(value="")
        tk.Label(
            pad, textvariable=var_preview, bg="#eff6ff", fg="#1e3a8a", anchor="w", justify="left",
            wraplength=self._s(480), font=("Microsoft YaHei UI", 9, "bold"), padx=8, pady=6,
        ).pack(fill="x", pady=(self._s(6), self._s(12)))

        state = {"default": 1, "max": 1, "rounds": 1, "balance": max(0, int(balance)), "syncing": False}

        def _read_balance() -> Optional[int]:
            if ocr_ok:
                return state["balance"]
            raw = var_balance.get().strip().replace(",", "").replace("，", "").replace(" ", "")
            if raw == "":
                return None
            try:
                value = int(raw)
            except ValueError:
                return None
            return value if value >= 0 else None

        def _recompute_bounds(reset_rounds: bool) -> None:
            bal = _read_balance()
            if bal is None:
                state["default"] = state["max"] = 1
                var_hint.set("请输入余额整数")
                if reset_rounds:
                    state["syncing"] = True
                    var_rounds.set("1")
                    state["syncing"] = False
                return
            state["balance"] = bal
            default_r, max_r = cfg.credit_round_bounds(bal, max_items)
            state["default"], state["max"] = default_r, max_r
            if reset_rounds:
                state["rounds"] = default_r
                state["syncing"] = True
                var_rounds.set(str(default_r))
                state["syncing"] = False
            var_hint.set(f"默认 {default_r} 轮（剩约 {reserve:,}） · 最多 {max_r} 轮")

        def _update_preview(*_args: object) -> None:
            if state["syncing"]:
                return
            bal = _read_balance()
            if bal is None:
                var_preview.set("请输入余额整数")
                btn_ok.configure(state="disabled")
                return
            try:
                rounds = int(var_rounds.get().strip())
            except ValueError:
                var_preview.set("请输入整数轮数")
                btn_ok.configure(state="disabled")
                return
            rounds = max(1, min(rounds, state["max"]))
            state["rounds"] = rounds
            state["balance"] = bal
            if var_rounds.get().strip() != str(rounds):
                state["syncing"] = True
                var_rounds.set(str(rounds))
                state["syncing"] = False
            btn_minus.configure(state="disabled" if rounds <= 1 else "normal")
            btn_plus.configure(state="disabled" if rounds >= state["max"] else "normal")
            spent, targets, total, remain = cfg.plan_rounds(rounds, bal, max_items)
            if not targets:
                var_preview.set(
                    f"保留 {reserve:,} {unit} 后余额不足一件（每件 {cfg.cost_per_item} {unit}）。\n"
                    "可点 + 动用预留，或检查余额。"
                )
                btn_ok.configure(state="disabled")
                return
            btn_ok.configure(state="normal")
            replay = "\n首轮录制，后续极速回放" if len(targets) > 1 else ""
            var_preview.set(
                f"→ {total} 件 · {len(targets)} 轮 · 实花 {spent:,} {unit} · 剩余约 {remain:,} {unit}\n"
                f"预计 +{total * xp_each:,} 经验{replay}"
            )

        def _step(delta: int) -> None:
            try:
                cur = int(var_rounds.get().strip())
            except ValueError:
                cur = state["default"]
            new_val = max(1, min(cur + delta, state["max"]))
            var_rounds.set(str(new_val))

        def _on_balance_change(*_args: object) -> None:
            if state["syncing"]:
                return
            _recompute_bounds(reset_rounds=True)
            _update_preview()

        var_rounds.trace_add("write", _update_preview)
        if not ocr_ok:
            var_balance.trace_add("write", _on_balance_change)
        _recompute_bounds(reset_rounds=True)

        result = {"value": None}

        def _confirm(*_args: object) -> None:
            bal = _read_balance()
            if bal is None:
                messagebox.showwarning("格式错误", "请输入整数余额。", parent=dlg)
                return
            try:
                rounds = int(var_rounds.get().strip())
            except ValueError:
                messagebox.showwarning("格式错误", "请输入整数轮数。", parent=dlg)
                return
            rounds = max(1, min(rounds, state["max"]))
            _spent, targets, _total, _remain = cfg.plan_rounds(rounds, bal, max_items)
            if not targets:
                messagebox.showwarning(
                    "无法开始", f"保留 {reserve:,} {unit} 后余额不足一件，请点 + 或检查余额。", parent=dlg
                )
                return
            result["value"] = (rounds, bal)
            dlg.destroy()

        bar = tk.Frame(pad, bg=CARD)
        bar.pack(fill="x")
        btn_ok = _flat_button(bar, "开始运行", _confirm, primary=True, padx=18, pady=8)
        btn_ok.pack(side="right")
        _flat_button(bar, "取消", dlg.destroy, padx=14, pady=8).pack(side="right", padx=(0, self._s(8)))
        rounds_entry.bind("<Return>", _confirm)
        dlg.bind("<Return>", _confirm)
        dlg.bind("<Escape>", lambda _e: dlg.destroy())
        _update_preview()

        dlg.update_idletasks()
        sw, sh = get_screen_size()
        ww = dlg.winfo_reqwidth() + self._s(10)
        wh = dlg.winfo_reqheight() + self._s(10)
        dlg.geometry(f"{ww}x{wh}+{max(0, (sw - ww) // 2)}+{max(0, (sh - wh) // 3)}")
        try:
            dlg.grab_set()
            dlg.lift()
            dlg.focus_force()
            rounds_entry.focus_set()
            rounds_entry.select_range(0, "end")
        except Exception:
            pass
        self.root.wait_window(dlg)
        self._credits_dialog_open = False
        self._credits_dialog = None
        return result["value"]

    def _start_with_rounds(self, rounds: int, balance: int, max_items: int) -> None:
        cfg = self._collect_config()
        unit = cfg.cost_unit or "信用点"
        spent, targets, total, remain = cfg.plan_rounds(rounds, balance, max_items)
        if not targets:
            messagebox.showwarning("无法开始", f"余额 {balance:,} 不足一件（每件 {cfg.cost_per_item} {unit}）。")
            return
        cfg.credits_to_spend = spent
        cfg.round_targets = targets
        cfg.rounds = len(targets)
        cfg.items_per_round = targets[0]
        cfg.last_credit_balance = max(0, int(balance))
        self.config.credits_to_spend = spent
        self.config.last_credit_balance = max(0, int(balance))
        try:
            self.config.save(CONFIG_PATH)
        except Exception:
            pass
        ok, msg = self.engine.start(cfg, countdown_sec=2.0)
        if not ok:
            _beep(340, 140)
            messagebox.showwarning("尚未完成准备", msg)
            return
        _beep(960, 85)
        self.btn_start.configure(text="⏸ 暂停 / 继续 (F8)")
        replay_txt = "（首轮录制，后续极速回放）" if len(targets) > 1 else ""
        self._append_log(
            f"▶ 本次计划：{len(targets)} 轮 · {total} 件 · 实花 {spent:,} {unit} · "
            f"剩余约 {remain:,} {unit} · 预计 +{total * cfg.estimated_xp_per_item():,} 经验{replay_txt}"
        )

    def _start_plain(self, cfg: MacroConfig) -> None:
        """测试（固定 1 轮 25 件）/ 只购买：不弹轮数窗口，按容量上限直接启动。"""
        spent, targets, total = cfg.plan_round_targets(0)
        if not targets:
            messagebox.showwarning("无法开始", "保险库没有空位或配置不足。")
            return
        cfg.credits_to_spend = spent
        cfg.round_targets = targets
        cfg.rounds = len(targets)
        cfg.items_per_round = targets[0]
        self.config.credits_to_spend = spent
        try:
            self.config.save(CONFIG_PATH)
        except Exception:
            pass
        ok, msg = self.engine.start(cfg, countdown_sec=2.0)
        if not ok:
            _beep(340, 140)
            messagebox.showwarning("尚未完成准备", msg)
            return
        _beep(960, 85)
        self.btn_start.configure(text="⏸ 暂停 / 继续 (F8)")
        self._append_log(f"▶ 本次计划：{len(targets)} 轮 · {total} 件 · 预计花费 {spent:,} {cfg.cost_unit}")

    def _on_hotkey_f9(self) -> None:
        if getattr(self, "_credits_dialog_open", False) and getattr(self, "_credits_dialog", None) is not None:
            try:
                self._credits_dialog.destroy()
            except Exception:
                pass
            return
        if getattr(self, "_capacity_reading", False):
            cancel = getattr(self, "_capacity_cancel", None)
            if cancel is not None:
                cancel.set()
            self._capacity_reading = False
            self.hud.hide()
            self.var_run_status.set("待机 · 已取消")
            _beep(420, 80)
            return
        if self._wizard_idx >= 0 or getattr(self, "_snip_active", False):
            self._cancel_guide("⏹ 已取消一键录入")
            return
        if self.engine.is_running:
            self.engine.stop("按下 F9 紧急停止")
            _beep(360, 140)

    # ---------------- 高级设置弹窗 ----------------

    def _open_advanced_dialog(self) -> None:
        if self._adv_win is not None and self._adv_win.winfo_exists():
            self._adv_win.lift()
            return
        if self.engine.is_running:
            return

        win = tk.Toplevel(self.root)
        win.title("高级设置")
        win.configure(bg=PAPER)
        self._adv_win = win
        cfg = self.config

        v_armory_key = tk.StringVar(value=cfg.armory_switch_key)
        v_buy_mode = tk.StringVar(
            value=_rev(BUY_MODE_LABELS).get(cfg.buy_action_mode, "右键商品 → 购买并放入保险库")
        )
        v_buy_key = tk.StringVar(value=cfg.buy_key)
        v_buy_hold = tk.StringVar(value=f"{cfg.buy_hold_sec:.2f}")
        v_buy_interval = tk.StringVar(value=str(int(round(cfg.buy_interval_sec * 1000))))
        v_buy_menu = tk.StringVar(value=str(int(round(cfg.buy_menu_delay_sec * 1000))))
        v_vault_key = tk.StringVar(value=cfg.vault_switch_key)
        v_cat_key = tk.StringVar(value=cfg.vault_category_key)
        v_queue_key = tk.StringVar(value=cfg.queue_item_key)
        v_thresh = tk.StringVar(value=str(int(round(cfg.vision_threshold * 100))))
        v_buy_cap = tk.StringVar(value=str(cfg.max_buy_cap_per_round))
        v_notches = tk.StringVar(value=str(cfg.scroll_notches))
        v_settle = tk.StringVar(value=str(cfg.scroll_settle_ms))
        v_limit = tk.StringVar(value=str(cfg.scroll_limit))
        v_slot = tk.StringVar(value=str(cfg.item_slot_size))
        v_reserve = tk.StringVar(value=str(cfg.vault_reserve_slots))
        v_grey = tk.BooleanVar(value=cfg.vision_grey_rarity_only)
        v_open_conv = tk.StringVar(value=_rev(OPEN_CONV_LABELS).get(cfg.converter_open_mode, "点击左上角绿色转化器图标"))
        v_open_key = tk.StringVar(value=cfg.converter_open_key)
        v_confirm_mode = tk.StringVar(
            value=_rev(CONFIRM_CONV_LABELS).get(
                cfg.converter_confirm_mode, "悬停绿色按钮长按键盘快捷键（默认 C）"
            )
        )
        v_confirm_key = tk.StringVar(value=cfg.converter_confirm_key)
        v_confirm_hold = tk.StringVar(value=f"{cfg.converter_hold_sec:.2f}")
        v_exit_mode = tk.StringVar(value=_rev(EXIT_CONV_LABELS).get(cfg.converter_exit_mode, "不关闭（直接进入下一轮）"))
        v_replay_speed = tk.StringVar(value=f"{cfg.replay_speed:g}")
        v_ui_switch = tk.StringVar(value=f"{cfg.ui_switch_delay_sec:.2f}")
        v_replay_ui = tk.StringVar(value=f"{cfg.replay_ui_delay_sec:.2f}")
        v_replay_scroll_settle = tk.StringVar(value=f"{cfg.replay_scroll_settle_sec:.2f}")
        v_replay_scroll_step = tk.StringVar(value=f"{cfg.replay_scroll_step_sec:.3f}")
        v_credit_reserve = tk.StringVar(value=str(cfg.credit_reserve))
        v_bonus = tk.StringVar(value=str(cfg.traxus_bonus_pct))
        v_win_kw = tk.StringVar(value=cfg.window_title_keyword)
        v_require_focus = tk.BooleanVar(value=cfg.require_window_focus)
        v_corner = tk.BooleanVar(value=cfg.enable_corner_failsafe)

        body = tk.Frame(win, bg=PAPER, padx=self._s(12), pady=self._s(10))
        body.pack(fill="both", expand=True)
        cols = tk.Frame(body, bg=PAPER)
        cols.pack(fill="both", expand=True)
        left = tk.Frame(cols, bg=PAPER)
        left.pack(side="left", fill="both", expand=True, padx=(0, self._s(6)))
        right = tk.Frame(cols, bg=PAPER)
        right.pack(side="left", fill="both", expand=True)

        def section(parent: tk.Frame, title: str) -> tk.Frame:
            f = tk.LabelFrame(
                parent, text=f" {title} ", bg=CARD, fg="#1e40af",
                font=("Microsoft YaHei UI", 9, "bold"), padx=self._s(10), pady=self._s(6), bd=1, relief="solid",
            )
            f.pack(fill="x", pady=(0, self._s(8)))
            f.columnconfigure(1, weight=1)
            return f

        def row(f: tk.Frame, r: int, text: str, builder: Callable[[tk.Frame], None]) -> None:
            tk.Label(
                f, text=text, bg=CARD, fg="#334155", anchor="w", width=13, font=("Microsoft YaHei UI", 9)
            ).grid(row=r, column=0, sticky="w", pady=self._s(3))
            holder = tk.Frame(f, bg=CARD)
            holder.grid(row=r, column=1, sticky="we", pady=self._s(3))
            builder(holder)

        def lbl(parent: tk.Frame, text: str) -> tk.Label:
            return tk.Label(parent, text=text, bg=CARD, fg=MUTED, font=("Microsoft YaHei UI", 8))

        f1 = section(left, "1. 军械库购买")
        row(f1, 0, "切到军械库", lambda h: (
            lbl(h, "快捷键 ").pack(side="left"),
            ttk.Entry(h, textvariable=v_armory_key, width=5).pack(side="left", padx=4),
            lbl(h, "（默认 E，可留空）").pack(side="left"),
        ))
        row(f1, 1, "如何买下商品", lambda h: ttk.Combobox(
            h, textvariable=v_buy_mode, values=list(BUY_MODE_LABELS), state="readonly", width=36
        ).pack(side="left"))
        row(f1, 2, "购买参数", lambda h: (
            lbl(h, "长按秒").pack(side="left"),
            ttk.Spinbox(h, from_=0.05, to=4.0, increment=0.05, textvariable=v_buy_hold, width=5).pack(side="left", padx=(2, 8)),
            lbl(h, "按键").pack(side="left"),
            ttk.Entry(h, textvariable=v_buy_key, width=4).pack(side="left", padx=2),
            lbl(h, " 间隔ms").pack(side="left"),
            ttk.Spinbox(h, from_=0, to=60000, increment=10, textvariable=v_buy_interval, width=5).pack(side="left", padx=2),
            lbl(h, " 菜单ms").pack(side="left"),
            ttk.Spinbox(h, from_=0, to=60000, increment=10, textvariable=v_buy_menu, width=5).pack(side="left", padx=2),
        ))

        f2 = section(left, "2. 保险库与识图")
        row(f2, 0, "切到保险库", lambda h: (
            lbl(h, "快捷键 ").pack(side="left"),
            ttk.Entry(h, textvariable=v_vault_key, width=5).pack(side="left", padx=4),
            lbl(h, "（默认 Q，可留空）").pack(side="left"),
        ))
        row(f2, 1, "切物品分类", lambda h: (
            lbl(h, "快捷键 ").pack(side="left"),
            ttk.Entry(h, textvariable=v_cat_key, width=5).pack(side="left", padx=4),
            lbl(h, "（默认 S，可留空）").pack(side="left"),
        ))
        row(f2, 2, "识图与上限", lambda h: (
            lbl(h, "阈值").pack(side="left"),
            ttk.Spinbox(h, from_=65, to=97, increment=1, textvariable=v_thresh, width=4).pack(side="left", padx=(2, 8)),
            ttk.Checkbutton(h, text="灰装安全锁", variable=v_grey).pack(side="left", padx=(0, 8)),
            lbl(h, "单轮封顶").pack(side="left"),
            ttk.Spinbox(h, from_=0, to=500, increment=10, textvariable=v_buy_cap, width=4).pack(side="left", padx=2),
        ))
        row(f2, 3, "滚动参数", lambda h: (
            lbl(h, "每次格").pack(side="left"),
            ttk.Spinbox(h, from_=1, to=20, textvariable=v_notches, width=3).pack(side="left", padx=(2, 8)),
            lbl(h, "首轮等待ms").pack(side="left"),
            ttk.Spinbox(h, from_=50, to=5000, increment=50, textvariable=v_settle, width=5).pack(side="left", padx=(2, 8)),
            lbl(h, "上限").pack(side="left"),
            ttk.Spinbox(h, from_=0, to=1000, textvariable=v_limit, width=4).pack(side="left", padx=2),
        ))
        row(f2, 4, "占格与预留", lambda h: (
            lbl(h, "单件占格").pack(side="left"),
            ttk.Combobox(h, textvariable=v_slot, values=[1, 2, 4], state="readonly", width=3).pack(side="left", padx=(2, 10)),
            lbl(h, "预留格").pack(side="left"),
            ttk.Spinbox(h, from_=0, to=50, textvariable=v_reserve, width=4).pack(side="left", padx=2),
        ))

        f3 = section(right, "3. 物质转化器确认")
        row(f3, 0, "加入键/窗口", lambda h: (
            ttk.Entry(h, textvariable=v_queue_key, width=5).pack(side="left"),
            lbl(h, "（默认 C）  窗口关键词").pack(side="left"),
            ttk.Entry(h, textvariable=v_win_kw, width=12).pack(side="left", padx=4),
        ))
        row(f3, 1, "打开转化器", lambda h: (
            ttk.Combobox(h, textvariable=v_open_conv, values=list(OPEN_CONV_LABELS), state="readonly", width=22).pack(side="left"),
            lbl(h, " 按键(可留空)").pack(side="left"),
            ttk.Entry(h, textvariable=v_open_key, width=4).pack(side="left", padx=3),
        ))
        row(f3, 2, "最终确认方式", lambda h: ttk.Combobox(
            h, textvariable=v_confirm_mode, values=list(CONFIRM_CONV_LABELS), state="readonly", width=36
        ).pack(side="left"))
        row(f3, 3, "长按参数", lambda h: (
            lbl(h, "按键").pack(side="left"),
            ttk.Entry(h, textvariable=v_confirm_key, width=4).pack(side="left", padx=(2, 10)),
            lbl(h, "长按秒").pack(side="left"),
            ttk.Spinbox(h, from_=0.4, to=6.0, increment=0.1, textvariable=v_confirm_hold, width=5).pack(side="left", padx=2),
        ))
        row(f3, 4, "转化完成后", lambda h: ttk.Combobox(
            h, textvariable=v_exit_mode, values=list(EXIT_CONV_LABELS), state="readonly", width=28
        ).pack(side="left"))

        f4 = section(right, "4. 界面间隔 · 滚动安全间隔 · 极速回放")
        row(f4, 0, "回放倍速", lambda h: (
            ttk.Spinbox(h, from_=1.0, to=8.0, increment=0.5, textvariable=v_replay_speed, width=5).pack(side="left"),
            lbl(h, " ×（只压缩购买/C选中/等待；长按确认保留原时长）").pack(side="left"),
        ))
        row(f4, 1, "界面切换间隔", lambda h: (
            ttk.Spinbox(h, from_=0.0, to=3.0, increment=0.05, textvariable=v_ui_switch, width=5).pack(side="left"),
            lbl(h, " s 首轮  |  回放 ").pack(side="left"),
            ttk.Spinbox(h, from_=0.0, to=3.0, increment=0.05, textvariable=v_replay_ui, width=5).pack(side="left"),
            lbl(h, " s（军械库/保险库/分类/转化器开关后）").pack(side="left"),
        ))
        row(f4, 2, "滚动安全间隔", lambda h: (
            lbl(h, "滚动后 ").pack(side="left"),
            ttk.Spinbox(h, from_=0.0, to=3.0, increment=0.02, textvariable=v_replay_scroll_settle, width=5).pack(side="left"),
            lbl(h, " s  每格 ").pack(side="left"),
            ttk.Spinbox(h, from_=0.0, to=0.2, increment=0.002, textvariable=v_replay_scroll_step, width=5).pack(side="left"),
            lbl(h, " s（每格=首轮+回放共用；滚动后=回放等待）").pack(side="left"),
        ))
        row(f4, 3, "保留信用点", lambda h: (
            ttk.Spinbox(h, from_=0, to=10000000, increment=1000, textvariable=v_credit_reserve, width=8).pack(side="left"),
            lbl(h, " （默认 20,000：自动剩这么多后计算轮数）").pack(side="left"),
        ))
        row(f4, 4, "Traxus 加成", lambda h: (
            ttk.Combobox(h, textvariable=v_bonus, values=[0, 20, 50], state="readonly", width=4).pack(side="left"),
            lbl(h, " %（仅武器方案生效）").pack(side="left"),
        ))
        row(f4, 5, "安全保护", lambda h: (
            ttk.Checkbutton(h, text="切屏自动暂停", variable=v_require_focus).pack(side="left", padx=(0, 10)),
            ttk.Checkbutton(h, text="鼠标甩左上角急停", variable=v_corner).pack(side="left"),
        ))

        f5 = tk.LabelFrame(
            body, text=" 5. 重新录入 ", bg=CARD, fg="#1e40af",
            font=("Microsoft YaHei UI", 9, "bold"), padx=self._s(10), pady=self._s(8), bd=1, relief="solid",
        )
        f5.pack(fill="x", pady=(0, self._s(8)))

        def _repoint_all() -> None:
            win.destroy()
            self._start_guide()

        def _tutorial_from_adv() -> None:
            win.destroy()
            self._show_tutorial_dialog(first_time=False)

        f5_bar = tk.Frame(f5, bg=CARD)
        f5_bar.pack(fill="x")
        _flat_button(
            f5_bar, "打开一键录入向导（Y 开始 · 右键标记 · 左键拖框）", _repoint_all, primary=True, padx=10, pady=8
        ).pack(side="left", fill="x", expand=True, padx=(0, self._s(6)))
        _flat_button(f5_bar, "查看使用教程", _tutorial_from_adv, padx=12, pady=8).pack(side="left")

        def save_and_close() -> None:
            try:
                notches = int(v_notches.get())
                settle = int(v_settle.get())
                limit = int(v_limit.get())
                thresh = int(v_thresh.get())
                buy_cap = int(v_buy_cap.get())
                slot = int(v_slot.get())
                reserve = int(v_reserve.get())
                buy_hold = float(v_buy_hold.get())
                hold = float(v_confirm_hold.get())
                speed = float(v_replay_speed.get())
                ui_switch = float(v_ui_switch.get())
                replay_ui = float(v_replay_ui.get())
                scroll_settle = float(v_replay_scroll_settle.get())
                scroll_step = float(v_replay_scroll_step.get())
                interval = int(v_buy_interval.get())
                menu = int(v_buy_menu.get())
                bonus = int(v_bonus.get())
                credit_reserve = int(v_credit_reserve.get())
                if not (1 <= notches <= 20 and 50 <= settle <= 5000 and 0 <= limit <= 1000):
                    raise ValueError("滚动：每次 1–20 格，等待 50–5000 毫秒，上限 0–1000 次。")
                if not (65 <= thresh <= 97 and 0 <= buy_cap <= 500 and 0 <= interval <= 60000 and 0 <= menu <= 60000):
                    raise ValueError("阈值 65–97，封顶 0–500，间隔/菜单等待 0–60000 毫秒。")
                if not (0.05 <= buy_hold <= 4.0 and 0.4 <= hold <= 6.0 and 1.0 <= speed <= 8.0):
                    raise ValueError("购买长按 0.05–4 秒，确认长按 0.4–6 秒，回放倍速 1–8。")
                if not (0.0 <= ui_switch <= 3.0 and 0.0 <= replay_ui <= 3.0 and 0.0 <= scroll_settle <= 3.0):
                    raise ValueError("界面切换间隔 0–3 秒，滚动后等待 0–3 秒。")
                if not (0.0 <= scroll_step <= 0.2):
                    raise ValueError("滚轮每格间隔 0–0.2 秒。")
                if slot not in (1, 2, 4) or not (0 <= reserve <= 50):
                    raise ValueError("单件占格 1/2/4，预留 0–50。")
                if not (0 <= credit_reserve <= 10000000):
                    raise ValueError("保留信用点 0–10,000,000。")
            except ValueError as exc:
                msg = str(exc)
                if "could not convert" in msg or not msg:
                    msg = "请检查数值格式（整数/小数）。"
                messagebox.showwarning("设置格式错误", msg, parent=win)
                return

            c = self.config
            c.armory_switch_mode = "key"
            c.armory_switch_key = v_armory_key.get().strip()
            c.buy_action_mode = BUY_MODE_LABELS[v_buy_mode.get()]
            c.buy_key = v_buy_key.get().strip() or "f"
            c.buy_hold_sec = buy_hold
            c.buy_interval_sec = interval / 1000.0
            c.buy_menu_delay_sec = menu / 1000.0
            c.vault_switch_mode = "key"
            c.vault_switch_key = v_vault_key.get().strip()
            c.vault_category_mode = "key"
            c.vault_category_key = v_cat_key.get().strip()
            c.vault_scan_mode = "vision"
            c.vision_threshold = max(0.65, min(0.97, thresh / 100.0))
            c.vision_grey_rarity_only = bool(v_grey.get())
            c.max_buy_cap_per_round = buy_cap
            c.scroll_notches = notches
            c.scroll_settle_ms = settle
            c.scroll_limit = limit
            c.item_slot_size = slot
            c.vault_reserve_slots = reserve
            c.queue_item_key = v_queue_key.get().strip() or "c"
            c.converter_open_mode = OPEN_CONV_LABELS[v_open_conv.get()]
            c.converter_open_key = v_open_key.get().strip()
            c.converter_confirm_mode = CONFIRM_CONV_LABELS[v_confirm_mode.get()]
            c.converter_confirm_key = v_confirm_key.get().strip() or "c"
            c.converter_hold_sec = hold
            c.converter_exit_mode = EXIT_CONV_LABELS[v_exit_mode.get()]
            c.replay_speed = max(1.0, min(8.0, speed))
            c.ui_switch_delay_sec = ui_switch
            c.replay_ui_delay_sec = replay_ui
            c.replay_scroll_settle_sec = scroll_settle
            c.replay_scroll_step_sec = scroll_step
            c.credit_reserve = credit_reserve
            c.traxus_bonus_pct = bonus if c.get_preset_meta().get("supports_traxus", False) else 0
            c.window_title_keyword = v_win_kw.get().strip() or "Marathon"
            c.require_window_focus = bool(v_require_focus.get())
            c.enable_corner_failsafe = bool(v_corner.get())
            self.var_window_kw.set(c.window_title_keyword)
            try:
                c.save(CONFIG_PATH)
            except Exception:
                pass
            self._refresh_capacity_text()
            self._refresh_calib_summary()
            self._append_log("💾 高级设置已保存")
            win.destroy()

        bar = tk.Frame(body, bg=PAPER)
        bar.pack(fill="x")
        _flat_button(bar, "保存并关闭", save_and_close, primary=True, padx=18, pady=8).pack(side="right")
        _flat_button(bar, "取消", win.destroy, padx=14, pady=8).pack(side="right", padx=(0, self._s(8)))

        win.update_idletasks()
        sw, sh = get_screen_size()
        ww = min(win.winfo_reqwidth() + self._s(20), sw - self._s(40))
        wh = min(win.winfo_reqheight() + self._s(16), sh - self._s(70))
        win.geometry(f"{ww}x{wh}+{max(0, (sw - ww) // 2)}+{max(0, (sh - wh) // 2)}")

    # ---------------- 状态刷新与退出 ----------------

    def _on_stats(self, st: RunStats) -> None:
        idle = st.state == "idle"
        if idle:
            self.btn_start.configure(text="▶ 开始 (F8)")
            self.var_run_status.set(f"待机 · {st.phase_text}")
            if self._wizard_idx < 0 and not self._capacity_reading and not self._credits_dialog_open:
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
        finally:
            self.root.after(50, self._poll_ui_queue)

    def _poll_live_status(self) -> None:
        x, y = get_cursor_pos()
        sw, sh = get_screen_size()
        title = get_foreground_window_title()
        short_title = title if len(title) <= 20 else title[:17] + "..."
        self.var_footer.set(f"作者：{APP_AUTHOR} | {sw}×{sh} | 鼠标({x},{y}) | {short_title or '无'}")
        if 0 <= self._wizard_idx < len(self._wizard_steps):
            try:
                client = get_game_client(self.var_window_kw.get().strip() or "Marathon")
                self.hud.reposition(client)
                self.var_footer.set(f"游戏 {client[2]}×{client[3]}  |  窗口内 ({x-client[0]}, {y-client[1]})")
            except ValueError:
                self.hud.reposition()
        self.root.after(150, self._poll_live_status)

    def _on_close(self) -> None:
        try:
            self.hotkey_monitor.stop()
            self.engine.stop("关闭程序")
            self.driver.release_all()
            self._save_config()
            self.hud.destroy()
            if self._credits_dialog is not None and self._credits_dialog.winfo_exists():
                self._credits_dialog.destroy()
        except Exception:
            pass
        self.root.destroy()


def main() -> None:
    enable_dpi_awareness()
    root = tk.Tk()
    app = MarathonSimpleApp(root, show_startup_disclaimer=True)
    if "--guide" in sys.argv and app.config.disclaimer_accepted:
        root.after(300, app._start_guide)
    root.mainloop()


if __name__ == "__main__":
    main()
