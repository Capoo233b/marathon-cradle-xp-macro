"""核心自动化状态机引擎：军械库购买 → 切换武器分类 → 滚底视觉识图 → 转换物质 → 长按转化。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import random
import threading
import time
from typing import Callable, Optional, Protocol, Tuple

from config import MacroConfig
from vision import (
    RGBImage,
    capture_screen_region,
    find_template_matches,
    images_nearly_identical,
    ocr_vault_capacity,
)


class InputDriverProtocol(Protocol):
    def get_cursor_pos(self) -> Tuple[int, int]: ...
    def get_foreground_window_title(self) -> str: ...
    def move_mouse(self, x: int, y: int, duration: float = 0.06) -> None: ...
    def mouse_down(self, button: str = "left") -> None: ...
    def mouse_up(self, button: str = "left") -> None: ...
    def scroll_wheel(self, notches: int, step_delay: float = 0.035) -> None: ...
    def key_down(self, key_name: str) -> None: ...
    def key_up(self, key_name: str) -> None: ...
    def release_all(self) -> None: ...


CaptureFn = Callable[[int, int, int, int], RGBImage]


class _StopRequested(Exception):
    """内部中断信号，用于即时跳出执行循环并触发安全释放。"""


@dataclass
class RunStats:
    state: str = "idle"  # idle | running | paused | stopping
    current_round: int = 0
    total_rounds: int = 0
    bought_count: int = 0
    converted_count: int = 0
    estimated_xp: int = 0
    phase_text: str = "待机"


class MacroEngine:
    def __init__(
        self,
        driver: InputDriverProtocol,
        on_log: Optional[Callable[[str], None]] = None,
        on_stats: Optional[Callable[[RunStats], None]] = None,
        capture_fn: Optional[CaptureFn] = None,
        base_dir: Optional[Path] = None,
        ocr_capacity_fn: Optional[Callable[[RGBImage], Optional[Tuple[int, int]]]] = None,
        on_capacity: Optional[Callable[[int, int], None]] = None,
    ) -> None:
        self.driver = driver
        self._on_log = on_log or (lambda msg: None)
        self._on_stats = on_stats or (lambda stats: None)
        self._capture_fn: CaptureFn = capture_fn or capture_screen_region
        self._ocr_capacity_fn = ocr_capacity_fn or ocr_vault_capacity
        self._on_capacity = on_capacity
        self._base_dir = base_dir

        self._stop_event = threading.Event()
        self._pause_event = threading.Event()  # set = paused
        self._worker: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self.stats = RunStats()

    @property
    def is_running(self) -> bool:
        return self._worker is not None and self._worker.is_alive()

    @property
    def is_paused(self) -> bool:
        return self._pause_event.is_set()

    def start(self, config: MacroConfig, countdown_sec: float = 2.0) -> Tuple[bool, str]:
        with self._lock:
            if self.is_running:
                return False, "脚本正在运行中"

            errors = config.validate(base_dir=self._base_dir)
            if errors:
                return False, "配置不完整：\n- " + "\n- ".join(errors)

            self._stop_event.clear()
            self._pause_event.clear()
            self.stats = RunStats(
                state="running",
                current_round=0,
                total_rounds=config.rounds,
                bought_count=0,
                converted_count=0,
                estimated_xp=0,
                phase_text="准备启动...",
            )
            self._emit_stats()

            self._worker = threading.Thread(
                target=self._run_loop,
                args=(config, countdown_sec),
                daemon=True,
                name="MarathonMacroWorker",
            )
            self._worker.start()
            return True, "已启动"

    def toggle_pause(self) -> bool:
        """切换暂停/继续状态，返回切换后是否处于暂停。"""
        if not self.is_running:
            return False
        if self._pause_event.is_set():
            self._pause_event.clear()
            self.stats.state = "running"
            self._log("▶ 已恢复运行")
        else:
            self._pause_event.set()
            self.driver.release_all()
            self.stats.state = "paused"
            self.stats.phase_text = "已暂停（按 F8 继续 / F9 停止）"
            self._log("⏸ 已暂停，并已安全释放所有按键")
        self._emit_stats()
        return self._pause_event.is_set()

    def stop(self, reason: str = "用户手动停止") -> None:
        if not self.is_running and self.stats.state == "idle":
            return
        self._stop_event.set()
        self._pause_event.clear()
        self.stats.state = "stopping"
        self.stats.phase_text = f"正在停止: {reason}"
        self._emit_stats()
        self._log(f"⏹ 触发停止：{reason}")

    def join(self, timeout: Optional[float] = None) -> None:
        worker = self._worker
        if worker is not None:
            worker.join(timeout=timeout)

    # ---------------- 内部执行逻辑 ----------------

    def _log(self, message: str) -> None:
        ts = time.strftime("%H:%M:%S")
        self._on_log(f"[{ts}] {message}")

    def _emit_stats(self) -> None:
        snapshot = RunStats(
            state=self.stats.state,
            current_round=self.stats.current_round,
            total_rounds=self.stats.total_rounds,
            bought_count=self.stats.bought_count,
            converted_count=self.stats.converted_count,
            estimated_xp=self.stats.estimated_xp,
            phase_text=self.stats.phase_text,
        )
        self._on_stats(snapshot)

    def _jitter(self, base: float, cfg: MacroConfig) -> float:
        if cfg.random_jitter_sec <= 0:
            return max(0.0, base)
        delta = random.uniform(-cfg.random_jitter_sec, cfg.random_jitter_sec)
        return max(0.01, base + delta)

    def _check_safety(self, cfg: MacroConfig) -> None:
        if self._stop_event.is_set():
            raise _StopRequested()

        if cfg.enable_corner_failsafe:
            cx, cy = self.driver.get_cursor_pos()
            if cx <= 4 and cy <= 4:
                self._stop_event.set()
                self._log("🛑 触发左上角甩鼠标紧急停止！")
                raise _StopRequested()

        while self._pause_event.is_set():
            if self._stop_event.is_set():
                raise _StopRequested()
            time.sleep(0.05)

        if cfg.require_window_focus and cfg.window_title_keyword.strip():
            kw = cfg.window_title_keyword.strip().lower()
            warned = False
            while True:
                if self._stop_event.is_set():
                    raise _StopRequested()
                title = self.driver.get_foreground_window_title()
                if kw in title.lower():
                    if warned:
                        self._log(f"✔ 目标窗口已回到前台（{title}），继续执行")
                        self.stats.state = "running"
                        self._emit_stats()
                    break
                if not warned:
                    warned = True
                    self.driver.release_all()
                    self.stats.state = "paused"
                    self.stats.phase_text = f"等待窗口「{cfg.window_title_keyword}」回到前台..."
                    self._emit_stats()
                    self._log(
                        f"⚠ 前台窗口为「{title or '无'}」，不包含「{cfg.window_title_keyword}」，自动暂停等待切回游戏..."
                    )
                time.sleep(0.2)

    def _sleep(self, seconds: float, cfg: MacroConfig) -> None:
        end_time = time.monotonic() + max(0.0, seconds)
        while True:
            self._check_safety(cfg)
            remaining = end_time - time.monotonic()
            if remaining <= 0:
                return
            time.sleep(min(0.025, remaining))

    def _move(self, x: int, y: int, cfg: MacroConfig) -> None:
        self._check_safety(cfg)
        self.driver.move_mouse(x, y, duration=cfg.mouse_move_duration_sec)

    def _click_or_hold_mouse(self, x: int, y: int, hold_sec: float, cfg: MacroConfig, label: str) -> None:
        self._move(x, y, cfg)
        self._sleep(0.03, cfg)
        if cfg.dry_run:
            self._log(f"[预演] 鼠标左键({hold_sec:.2f}s) → {label} ({x}, {y})")
            self._sleep(max(0.04, min(hold_sec, 0.25)), cfg)
            return
        self.driver.mouse_down("left")
        try:
            self._sleep(max(0.03, hold_sec), cfg)
        finally:
            self.driver.mouse_up("left")

    def _ctrl_hold_mouse(self, x: int, y: int, hold_sec: float, cfg: MacroConfig, label: str) -> None:
        """按住左 Ctrl + 长按鼠标左键（游戏内「购买并放入保险库」默认操作）。"""
        self._move(x, y, cfg)
        self._sleep(0.04, cfg)
        if cfg.dry_run:
            self._log(f"[预演] 按住 Ctrl + 左键长按({hold_sec:.2f}s) → {label} ({x}, {y})")
            self._sleep(max(0.06, min(hold_sec, 0.25)), cfg)
            return
        self.driver.key_down("lctrl")
        try:
            self._sleep(0.05, cfg)
            self.driver.mouse_down("left")
            try:
                self._sleep(max(0.08, hold_sec), cfg)
            finally:
                self.driver.mouse_up("left")
            self._sleep(0.04, cfg)
        finally:
            self.driver.key_up("lctrl")

    def _press_or_hold_key(self, key_name: str, hold_sec: float, cfg: MacroConfig, label: str) -> None:
        self._check_safety(cfg)
        if cfg.dry_run:
            self._log(f"[预演] 按键 [{key_name.upper()}] ({hold_sec:.2f}s) → {label}")
            self._sleep(max(0.04, min(hold_sec, 0.35)), cfg)
            return
        self.driver.key_down(key_name)
        try:
            self._sleep(max(0.03, hold_sec), cfg)
        finally:
            self.driver.key_up(key_name)

    def _scroll_vault(
        self,
        x: int,
        y: int,
        notches: int,
        cfg: MacroConfig,
        label: str,
        step_delay: float = 0.02,
    ) -> None:
        self._move(x, y, cfg)
        self._sleep(0.04, cfg)
        if cfg.dry_run:
            self._log(f"[预演] 滚轮滚动 ({notches:+d} 格) → {label}")
            self._sleep(0.12, cfg)
            return
        self.driver.scroll_wheel(notches, step_delay=step_delay)
        self._sleep(0.18, cfg)

    def _scroll_to_exact_top(
        self,
        center_x: int,
        center_y: int,
        park_x: int,
        park_y: int,
        rx: int,
        ry: int,
        rw: int,
        rh: int,
        cfg: MacroConfig,
    ) -> None:
        """分段快速上滚并自动检测触顶，确保满仓 448 格也能 100% 回到武器列表最顶端第 1 排。"""
        if cfg.dry_run:
            self._scroll_vault(center_x, center_y, 24, cfg, "回到武器最顶部", step_delay=0.01)
            return
        burst = max(16, cfg.vault_scroll_down_notches)
        prev_img: Optional[RGBImage] = None
        for _ in range(5):
            self._check_safety(cfg)
            self._scroll_vault(center_x, center_y, burst, cfg, "快速回顶", step_delay=0.008)
            self._move(park_x, park_y, cfg)
            self._sleep(0.10, cfg)
            cur_img = self._capture_fn(rx, ry, rw, rh)
            if prev_img is not None and images_nearly_identical(prev_img, cur_img):
                break
            prev_img = cur_img

    def _run_loop(self, cfg: MacroConfig, countdown_sec: float) -> None:
        try:
            mode_label = {
                "full": "完整循环（军械库购买 → 武器分类识图转化）",
                "buy_only": "仅军械库批量购买",
                "convert_only": "仅保险库武器分类识图转化",
            }.get(cfg.mode, cfg.mode)
            target_buy = cfg.effective_items_per_round()
            dry_prefix = "【预演模式-不实际按键】" if cfg.dry_run else ""
            auto_tag = (
                f"（自动按空位算满：{cfg.vault_used_slots}/{cfg.vault_total_slots}，预留{cfg.vault_reserve_slots}格）"
                if cfg.auto_calc_max_buy
                else ""
            )
            self._log(
                f"🚀 {dry_prefix}启动模式：{mode_label} | 共 {cfg.rounds} 轮，每轮目标 {target_buy} 件{auto_tag} | 每批满载转化={cfg.effective_convert_batch_size()}件"
            )

            if countdown_sec > 0:
                steps = max(1, int(round(countdown_sec)))
                for sec in range(steps, 0, -1):
                    self.stats.phase_text = f"倒计时 {sec} 秒，请切回游戏窗口..."
                    self._emit_stats()
                    self._log(f"⏳ {sec} 秒后开始执行...")
                    end = time.monotonic() + 1.0
                    while time.monotonic() < end:
                        if self._stop_event.is_set():
                            raise _StopRequested()
                        time.sleep(0.03)

            for r in range(1, cfg.rounds + 1):
                self._check_safety(cfg)
                self.stats.current_round = r
                self._emit_stats()
                self._log(f"========== 第 {r}/{cfg.rounds} 轮 ==========")

                if cfg.mode in ("full", "buy_only"):
                    self._phase_buy(cfg, r)

                if cfg.mode in ("full", "convert_only"):
                    self._phase_convert(cfg, r)

            self.stats.phase_text = (
                f"全部完成！共购买 {self.stats.bought_count} 件，转化 {self.stats.converted_count} 件"
                f"（预计 +{self.stats.estimated_xp:,} 摇篮经验）"
            )
            self._log(f"🎉 {self.stats.phase_text}")
        except _StopRequested:
            self.stats.phase_text = "已安全停止"
            self._log("✔ 执行已终止，所有按键已安全释放")
        except Exception as exc:
            self.stats.phase_text = f"异常停止: {exc}"
            self._log(f"❌ 执行异常：{exc}")
        finally:
            self.driver.release_all()
            self.stats.state = "idle"
            self._emit_stats()

    def _phase_buy(self, cfg: MacroConfig, round_idx: int) -> None:
        if cfg.mode == "full":
            if cfg.armory_switch_mode == "click" and cfg.armory_tab_point.is_valid():
                self.stats.phase_text = f"第 {round_idx} 轮：切换到军械库..."
                self._emit_stats()
                self._click_or_hold_mouse(
                    cfg.armory_tab_point.x,
                    cfg.armory_tab_point.y,
                    0.05,
                    cfg,
                    "军械库标签",
                )
                self._sleep(self._jitter(cfg.ui_switch_delay_sec, cfg), cfg)
            elif cfg.armory_switch_mode == "key" and cfg.armory_switch_key.strip():
                self.stats.phase_text = f"第 {round_idx} 轮：按键切换军械库..."
                self._emit_stats()
                self._press_or_hold_key(cfg.armory_switch_key, 0.06, cfg, "军械库快捷键")
                self._sleep(self._jitter(cfg.ui_switch_delay_sec, cfg), cfg)

        buy_target = cfg.effective_items_per_round()
        if buy_target <= 0:
            self._log("⚠ 当前保险库剩余空位不足（计算结果为 0 件），跳过本轮购买，直接进入转化清仓！")
            return

        self._log(f"🛒 军械库批量购买：本轮自动目标 {buy_target} 件（模式：{cfg.buy_action_mode}）")
        for i in range(1, buy_target + 1):
            self._check_safety(cfg)
            self.stats.phase_text = f"第 {round_idx} 轮：购买第 {i}/{buy_target} 件"
            self._emit_stats()

            if cfg.buy_action_mode == "ctrl_hold_item":
                self._ctrl_hold_mouse(
                    cfg.armory_item_point.x,
                    cfg.armory_item_point.y,
                    cfg.buy_hold_sec,
                    cfg,
                    f"购买并放入保险库#{i}",
                )
            elif cfg.buy_action_mode == "click_item":
                self._click_or_hold_mouse(
                    cfg.armory_item_point.x,
                    cfg.armory_item_point.y,
                    0.05,
                    cfg,
                    f"商品#{i}",
                )
            elif cfg.buy_action_mode == "hold_item":
                self._click_or_hold_mouse(
                    cfg.armory_item_point.x,
                    cfg.armory_item_point.y,
                    cfg.buy_hold_sec,
                    cfg,
                    f"长按商品#{i}",
                )
            elif cfg.buy_action_mode == "click_item_then_confirm":
                self._click_or_hold_mouse(
                    cfg.armory_item_point.x,
                    cfg.armory_item_point.y,
                    0.05,
                    cfg,
                    f"选中商品#{i}",
                )
                self._sleep(0.08, cfg)
                self._click_or_hold_mouse(
                    cfg.buy_confirm_point.x,
                    cfg.buy_confirm_point.y,
                    cfg.buy_hold_sec,
                    cfg,
                    f"确认购买#{i}",
                )
            elif cfg.buy_action_mode == "hover_press_key":
                self._move(cfg.armory_item_point.x, cfg.armory_item_point.y, cfg)
                self._sleep(0.05, cfg)
                self._press_or_hold_key(cfg.buy_key, cfg.buy_hold_sec, cfg, f"按键购买#{i}")
            else:
                raise ValueError(f"未知购买模式: {cfg.buy_action_mode}")

            self.stats.bought_count += 1
            self._emit_stats()
            self._sleep(self._jitter(cfg.buy_interval_sec, cfg), cfg)

    def _phase_convert(self, cfg: MacroConfig, round_idx: int) -> None:
        # 1. 切换到保险库
        if cfg.mode == "full":
            if cfg.vault_switch_mode == "click" and cfg.vault_tab_point.is_valid():
                self.stats.phase_text = f"第 {round_idx} 轮：切换到保险库..."
                self._emit_stats()
                self._click_or_hold_mouse(
                    cfg.vault_tab_point.x,
                    cfg.vault_tab_point.y,
                    0.05,
                    cfg,
                    "保险库标签",
                )
                self._sleep(self._jitter(cfg.ui_switch_delay_sec, cfg), cfg)
            elif cfg.vault_switch_mode == "key" and cfg.vault_switch_key.strip():
                self.stats.phase_text = f"第 {round_idx} 轮：按键切换保险库..."
                self._emit_stats()
                self._press_or_hold_key(cfg.vault_switch_key, 0.06, cfg, "保险库快捷键")
                self._sleep(self._jitter(cfg.ui_switch_delay_sec, cfg), cfg)

        # 2. 切换到当前方案对应的分类（武器分类 / 芯片分类 / 自定义分类）
        meta = cfg.get_preset_meta()
        cat_label = meta.get("category_label", "目标分类")
        if cfg.vault_category_mode == "click" and cfg.vault_category_point.is_valid():
            self.stats.phase_text = f"第 {round_idx} 轮：选择{cat_label}..."
            self._emit_stats()
            self._click_or_hold_mouse(
                cfg.vault_category_point.x,
                cfg.vault_category_point.y,
                0.05,
                cfg,
                cat_label,
            )
            self._sleep(self._jitter(max(0.35, cfg.ui_switch_delay_sec * 0.7), cfg), cfg)
        elif cfg.vault_category_mode == "key" and cfg.vault_category_key.strip():
            self.stats.phase_text = f"第 {round_idx} 轮：按键切换{cat_label}..."
            self._emit_stats()
            self._press_or_hold_key(cfg.vault_category_key, 0.06, cfg, f"{cat_label}快捷键")
            self._sleep(self._jitter(max(0.35, cfg.ui_switch_delay_sec * 0.7), cfg), cfg)

        # 3. 识别、加入物质转化器并执行转化（识图模式下支持单轮自动清仓循环，直到清空所有目标武器）
        if cfg.vault_scan_mode == "vision":
            self._drain_convert_via_vision(cfg, round_idx)
            return

        queued_count = self._queue_items_via_grid(cfg, round_idx)
        if queued_count <= 0:
            self._log("⚠ 本轮未识别到可转化的目标武器，已安全跳过转化（零误拆）")
            return

        self._open_and_confirm_converter(cfg, round_idx, queued_count, need_open=True)
        self._exit_converter_if_needed(cfg)

    def _open_and_confirm_converter(
        self, cfg: MacroConfig, round_idx: int, batch_count: int, need_open: bool
    ) -> bool:
        """打开物质转化器（若未打开）并长按确认转化。返回 True 表示转化已成功执行。"""
        pt = cfg.converter_confirm_point
        # 如果绿色「转换物品」按钮已经在屏幕上亮起，说明物质转换器本就开着，无需重复点标签
        already_open = (
            not need_open
            and not cfg.dry_run
            and pt.is_valid()
            and self._is_point_bright_green(pt.x, pt.y)
        )
        if not already_open:
            self.stats.phase_text = f"第 {round_idx} 轮：打开物质转化器..."
            self._emit_stats()
            if cfg.converter_open_mode == "click":
                self._click_or_hold_mouse(
                    cfg.converter_icon_point.x,
                    cfg.converter_icon_point.y,
                    0.05,
                    cfg,
                    "物质转化器图标",
                )
            else:
                self._press_or_hold_key(cfg.converter_open_key, 0.06, cfg, "打开物质转化器")
            self._sleep(self._jitter(cfg.converter_open_delay_sec, cfg), cfg)

        self.stats.phase_text = f"第 {round_idx} 轮：长按确认转化（{cfg.converter_hold_sec:.1f}s）..."
        self._emit_stats()
        ok = self._confirm_conversion(cfg)

        self.stats.converted_count += batch_count
        self.stats.estimated_xp += batch_count * cfg.estimated_xp_per_item()
        self._emit_stats()
        self._sleep(self._jitter(cfg.after_convert_delay_sec, cfg), cfg)
        return ok

    def _exit_converter_if_needed(self, cfg: MacroConfig) -> None:
        if cfg.converter_exit_mode == "esc":
            self._press_or_hold_key("esc", 0.06, cfg, "退出物质转化器")
            self._sleep(self._jitter(cfg.ui_switch_delay_sec, cfg), cfg)
        elif cfg.converter_exit_mode == "click" and cfg.converter_exit_point.is_valid():
            self._click_or_hold_mouse(
                cfg.converter_exit_point.x,
                cfg.converter_exit_point.y,
                0.05,
                cfg,
                "关闭物质转化器",
            )
            self._sleep(self._jitter(cfg.ui_switch_delay_sec, cfg), cfg)

    def _is_point_bright_green(self, x: int, y: int) -> bool:
        """检测绿色「转换物品」按钮区域是否仍处于亮绿色（可点击/未转化）状态。"""
        try:
            patch = self._capture_fn(max(0, x - 6), max(0, y - 6), 12, 12)
        except Exception:
            return True
        d = patch.data
        n = len(d) // 3
        if n <= 0:
            return False
        g_sum = sum(d[1::3])
        b_sum = sum(d[2::3])
        avg_g = g_sum / n
        avg_b = b_sum / n
        return avg_g > 125 and (avg_g - avg_b) > 70

    def _confirm_conversion(self, cfg: MacroConfig) -> bool:
        """执行物质转换器最终确认：支持智能双保险（悬停绿色按钮长按左键，若仍亮绿自动补长按 C）。"""
        pt = cfg.converter_confirm_point
        if cfg.converter_confirm_mode == "smart_confirm":
            if pt.is_valid():
                self._move(pt.x, pt.y, cfg)
                self._sleep(0.14, cfg)
                self._log(
                    f"⚡ 移到绿色「转换物品」按钮 ({pt.x}, {pt.y})，长按左键 {cfg.converter_hold_sec:.2f}s..."
                )
                self._click_or_hold_mouse(pt.x, pt.y, cfg.converter_hold_sec, cfg, "绿色「转换物品」按钮")
                self._sleep(0.32, cfg)

                if not cfg.dry_run and self._is_point_bright_green(pt.x, pt.y):
                    self._log(
                        f"🔄 检测到绿色「转换物品」按钮仍高亮，继续在按钮上长按 [{cfg.converter_confirm_key.upper()}] {cfg.converter_hold_sec:.2f}s..."
                    )
                    self._move(pt.x, pt.y, cfg)
                    self._sleep(0.06, cfg)
                    self._press_or_hold_key(
                        cfg.converter_confirm_key,
                        cfg.converter_hold_sec,
                        cfg,
                        f"长按 {cfg.converter_confirm_key.upper()} 确认转化",
                    )
                    self._sleep(0.28, cfg)
                    if self._is_point_bright_green(pt.x, pt.y):
                        self._log("⚠ 警告：转化后绿色按钮依然亮起，请检查绿色按钮坐标或长按时长")
                        return False
                else:
                    self._log("✔ 绿色「转换物品」按钮已完成转化！")
                return True
            self._press_or_hold_key(
                cfg.converter_confirm_key,
                cfg.converter_hold_sec,
                cfg,
                "长按确认转化",
            )
            return True
        if cfg.converter_confirm_mode == "hold_lmb":
            self._log(
                f"⚡ 长按鼠标左键 {cfg.converter_hold_sec:.2f}s 确认转化 ({pt.x}, {pt.y})"
            )
            self._click_or_hold_mouse(pt.x, pt.y, cfg.converter_hold_sec, cfg, "长按确认转化按钮")
            return True
        if pt.enabled and pt.is_valid():
            self._move(pt.x, pt.y, cfg)
            self._sleep(0.08, cfg)
        self._log(
            f"⚡ 长按 [{cfg.converter_confirm_key.upper()}] {cfg.converter_hold_sec:.2f}s 确认转化为摇篮经验"
        )
        self._press_or_hold_key(
            cfg.converter_confirm_key,
            cfg.converter_hold_sec,
            cfg,
            "长按确认转化",
        )
        return True

    def _try_refresh_vault_capacity(self, cfg: MacroConfig) -> None:
        """在保险库页面自动 OCR 读取当前 '已占/上限'，动态更新下轮最大可购买件数。"""
        if not cfg.auto_calc_max_buy or cfg.dry_run:
            return
        cx, cy, cw, ch = cfg.get_capacity_ocr_rect()
        if cw < 20 or ch < 10:
            return
        try:
            cap_img = self._capture_fn(cx, cy, cw, ch)
            parsed = self._ocr_capacity_fn(cap_img)
            if parsed is not None:
                used, total = parsed
                cfg.vault_used_slots = used
                cfg.vault_total_slots = total
                if self._on_capacity is not None:
                    self._on_capacity(used, total)
                next_max = cfg.compute_max_buy_count(used, total)
                self._log(
                    f"🧮 实时读取保险库容量：{used}/{total}（余 {max(0, total - used)} 格，预留 {cfg.vault_reserve_slots} 格）→ 下轮自动买满 {next_max} 件"
                )
        except Exception:
            pass

    def _drain_convert_via_vision(self, cfg: MacroConfig, round_idx: int) -> None:
        """高速「攒批从顶到底」清仓循环：
        1. 先回到武器分类最顶部，绝不漏最上方；
        2. 逐屏向下扫描，发现目标立刻按 C 攒进左侧物质转换器，**攒满一整批（默认 28 把）或滚到最底部**才长按转化一次，彻底告别一行一转！
        3. 攒满转化后下方武器会自动上移，微调回滚复查并继续清仓，直到触底清空为止；
        4. 清空后自动 OCR 刷新保险库剩余空位，为下一轮动态计算最大购买数！
        """
        tpl_path = cfg.resolve_template_path(self._base_dir)
        template = RGBImage.load_ppm(tpl_path)
        rx, ry, rw, rh = cfg.get_search_rect()
        center_x = rx + rw // 2
        center_y = ry + rh // 2

        if cfg.vault_tab_point.is_valid():
            park_x, park_y = cfg.vault_tab_point.x, cfg.vault_tab_point.y
        else:
            park_x, park_y = max(30, rx - 40), max(30, ry)

        # 1. 先确保 100% 滚到武器列表最顶部（分段上滚并检测触顶），绝不遗漏最上方任何 CE
        if cfg.vault_scroll_to_bottom:
            self.stats.phase_text = f"第 {round_idx} 轮：正在回到武器列表最顶部..."
            self._emit_stats()
            self._scroll_to_exact_top(center_x, center_y, park_x, park_y, rx, ry, rw, rh, cfg)

        batch_limit = cfg.effective_convert_batch_size()
        max_batches = 1 if (cfg.dry_run or not cfg.drain_all_in_vault) else max(1, cfg.max_drain_batches)
        max_scroll_steps = 1 if cfg.dry_run else max(8, cfg.vault_scroll_up_pages * 3)
        step_notches = max(2, cfg.vault_scroll_up_notches)
        is_last_round = round_idx >= cfg.rounds

        round_converted = 0
        batch_num = 0
        queued_in_converter = 0
        scroll_steps_done = 0
        first_target_step: Optional[int] = None
        saw_target_in_pass = False
        empty_after_target = 0
        converter_opened = False
        prev_scroll_img: Optional[RGBImage] = None
        reached_bottom = False

        # 若上一轮转换器里已有未转化的残留物品（绿色按钮亮着），先直接清空转化器！
        pt_confirm = cfg.converter_confirm_point
        if (
            not cfg.dry_run
            and pt_confirm.is_valid()
            and self._is_point_bright_green(pt_confirm.x, pt_confirm.y)
        ):
            self._log("🔎 检测到物质转换器内已有残留物品，先清空转化...")
            self._open_and_confirm_converter(cfg, round_idx, batch_limit, need_open=False)
            converter_opened = True

        while batch_num < max_batches and scroll_steps_done <= max_scroll_steps:
            self._check_safety(cfg)

            self._move(park_x, park_y, cfg)
            self._sleep(0.14, cfg)
            self.stats.phase_text = (
                f"第 {round_idx} 轮：扫描第 {scroll_steps_done + 1} 屏（已攒 {queued_in_converter}/{batch_limit} 把）"
            )
            self._emit_stats()

            region_img = self._capture_fn(rx, ry, rw, rh)
            matches = find_template_matches(
                source=region_img,
                template=template,
                threshold=cfg.vision_threshold,
                grey_rarity_only=cfg.vision_grey_rarity_only,
                max_matches=max(48, batch_limit),
            )

            if matches:
                prev_scroll_img = None
                saw_target_in_pass = True
                empty_after_target = 0
                if first_target_step is None:
                    first_target_step = scroll_steps_done

                space_left = max(1, batch_limit - queued_in_converter)
                has_more_on_same_screen = len(matches) > space_left
                to_queue = matches[:space_left]
                top_score = max(m.score for m in to_queue)
                self._log(
                    f"⚡ 第 {scroll_steps_done + 1} 屏识别到 {len(matches)} 把，送入 {len(to_queue)} 把"
                    f"（已攒 {queued_in_converter + len(to_queue)}/{batch_limit}，最高匹配 {top_score * 100:.0f}%）"
                )

                for idx, m in enumerate(to_queue, start=1):
                    self._check_safety(cfg)
                    tx = rx + m.center_x
                    ty = ry + m.center_y
                    queued_in_converter += 1
                    self.stats.phase_text = (
                        f"第 {round_idx} 轮：高速送入转化器（已攒 {queued_in_converter}/{batch_limit}）"
                    )
                    self._emit_stats()

                    self._move(tx, ty, cfg)
                    self._sleep(self._jitter(cfg.queue_hover_settle_sec, cfg), cfg)
                    self._press_or_hold_key(
                        cfg.queue_item_key,
                        cfg.queue_key_hold_sec,
                        cfg,
                        f"攒批#{queued_in_converter} ({tx},{ty})",
                    )
                    self._sleep(self._jitter(cfg.queue_step_interval_sec, cfg), cfg)

                # 情况 A：已装满物质转换器（例如 4格手枪满载 8 把）→ 立刻一口气转化！
                if queued_in_converter >= batch_limit or not cfg.drain_all_in_vault or cfg.dry_run:
                    batch_num += 1
                    confirmed = self._open_and_confirm_converter(
                        cfg, round_idx, queued_in_converter, need_open=(not converter_opened)
                    )
                    converter_opened = True
                    round_converted += queued_in_converter
                    queued_in_converter = 0

                    if not confirmed:
                        self._log("⏹ 检测到转化未生效，停止本轮后续批次以防空转")
                        break
                    if not cfg.drain_all_in_vault or cfg.dry_run:
                        break

                    # 如果这一屏刚才还有没拿完的 CE（> batch_limit），无需滚动，原地立刻抓下一批 8 把！
                    if has_more_on_same_screen:
                        prev_scroll_img = None
                        continue

                    # 本屏已拿完且整批转化消失后，回到目标区上方一屏（或最顶部）防漏掉上移的行
                    resume_step = max(0, (first_target_step or 0) - 1)
                    if resume_step == 0:
                        self._scroll_to_exact_top(center_x, center_y, park_x, park_y, rx, ry, rw, rh, cfg)
                    else:
                        back_steps = max(2, scroll_steps_done - resume_step + 1)
                        self._scroll_vault(
                            center_x,
                            center_y,
                            back_steps * step_notches + 4,
                            cfg,
                            f"转化后回到目标区上方(回退{back_steps}屏)",
                            step_delay=0.01,
                        )
                    scroll_steps_done = resume_step
                    saw_target_in_pass = False
                    empty_after_target = 0
                    prev_scroll_img = None
                    continue

                # 情况 B：本屏未攒满一整批 → 继续向下翻页攒更多
                if scroll_steps_done >= max_scroll_steps:
                    reached_bottom = True
                    break

                self._move(park_x, park_y, cfg)
                self._sleep(0.08, cfg)
                prev_scroll_img = self._capture_fn(rx, ry, rw, rh)
                scroll_steps_done += 1
                self._scroll_vault(
                    center_x, center_y, -step_notches, cfg, f"未满批({queued_in_converter}/{batch_limit})，向下继续攒"
                )
                continue

            # 当前屏没有目标武器：
            if prev_scroll_img is not None and images_nearly_identical(prev_scroll_img, region_img):
                reached_bottom = True
                self._log(f"📍 画面已无滚动变化，精准触底停止（共扫描 {scroll_steps_done + 1} 屏）")
                break

            if saw_target_in_pass:
                empty_after_target += 1
                if empty_after_target >= 2:
                    reached_bottom = True
                    self._log("📍 目标武器区已扫描完毕（连续 2 屏无目标），立即结束下滚")
                    break

            prev_scroll_img = region_img
            if cfg.dry_run or scroll_steps_done >= max_scroll_steps:
                reached_bottom = True
                break

            scroll_steps_done += 1
            self.stats.phase_text = f"第 {round_idx} 轮：向下翻页（第 {scroll_steps_done + 1} 屏，已攒 {queued_in_converter}）"
            self._emit_stats()
            self._scroll_vault(center_x, center_y, -step_notches, cfg, f"向下翻页({step_notches}格)")

        # 扫到底部后，把转换器里最后攒着的零头（如最后 7~8 把）一次性结算掉！
        if queued_in_converter > 0:
            batch_num += 1
            self._log(f"⚡ 收尾结算转换器中剩余的 {queued_in_converter} 把目标武器！")
            confirmed = self._open_and_confirm_converter(
                cfg, round_idx, queued_in_converter, need_open=(not converter_opened)
            )
            converter_opened = True
            if confirmed:
                round_converted += queued_in_converter
            queued_in_converter = 0

        # 终极兜底防遗漏检测：
        # 1) 检查绿色「转换物品」按钮是否依然亮绿（例如转换器里还留着 8 把未结算），若有则立刻补转！
        if (
            not cfg.dry_run
            and pt_confirm.is_valid()
            and self._is_point_bright_green(pt_confirm.x, pt_confirm.y)
        ):
            self._log("🔍 检测到绿色「转换物品」按钮仍亮着（转换器仍有残留），自动补执行最终转化！")
            self._open_and_confirm_converter(cfg, round_idx, batch_limit, need_open=False)

        # 2) 在最后一个轮次，额外回到顶部再做一次全量复查，确保 0 把残留！
        if is_last_round and not cfg.dry_run and cfg.drain_all_in_vault:
            extra_cleared = self._final_round_sweep(
                cfg, round_idx, template, rx, ry, rw, rh, center_x, center_y, park_x, park_y, batch_limit
            )
            if extra_cleared > 0:
                round_converted += extra_cleared
                self._log(f"✨ 末轮终极复查又清理并转化了 {extra_cleared} 把残留目标武器！")

        if round_converted == 0:
            self._log("⚠ 从顶到底扫描完毕，未识别到可转化的目标武器（零误拆）")
        else:
            self._log(
                f"🎉 本轮清仓完毕！共 {batch_num} 批清空转化 {round_converted} 把目标武器！"
            )

        if reached_bottom or round_converted > 0:
            self._try_refresh_vault_capacity(cfg)

        self._exit_converter_if_needed(cfg)

    def _final_round_sweep(
        self,
        cfg: MacroConfig,
        round_idx: int,
        template: RGBImage,
        rx: int,
        ry: int,
        rw: int,
        rh: int,
        center_x: int,
        center_y: int,
        park_x: int,
        park_y: int,
        batch_limit: int,
    ) -> int:
        """最后一个轮次的终极防漏复查：回顶扫一遍 + 确认绿色转换按钮彻底熄灭，保证 100% 零残留。"""
        self._log("🔎 进入末轮终极防漏复查：确认保险库与物质转换器 100% 零残留...")
        total_extra = 0
        pt_confirm = cfg.converter_confirm_point
        step_notches = max(2, cfg.vault_scroll_up_notches)

        for _attempt in range(6):
            self._check_safety(cfg)
            if cfg.vault_scroll_to_bottom:
                self._scroll_to_exact_top(center_x, center_y, park_x, park_y, rx, ry, rw, rh, cfg)

            queued = 0
            prev_img: Optional[RGBImage] = None
            for _step in range(max(6, cfg.vault_scroll_up_pages * 2)):
                self._check_safety(cfg)
                self._move(park_x, park_y, cfg)
                self._sleep(0.14, cfg)
                cur_img = self._capture_fn(rx, ry, rw, rh)
                matches = find_template_matches(
                    source=cur_img,
                    template=template,
                    threshold=cfg.vision_threshold,
                    grey_rarity_only=cfg.vision_grey_rarity_only,
                    max_matches=batch_limit,
                )
                if matches:
                    take = matches[: max(1, batch_limit - queued)]
                    for m in take:
                        tx, ty = rx + m.center_x, ry + m.center_y
                        self._move(tx, ty, cfg)
                        self._sleep(self._jitter(cfg.queue_hover_settle_sec, cfg), cfg)
                        self._press_or_hold_key(cfg.queue_item_key, cfg.queue_key_hold_sec, cfg, "末轮复查入队")
                        self._sleep(self._jitter(cfg.queue_step_interval_sec, cfg), cfg)
                        queued += 1
                    if queued >= batch_limit:
                        break
                    self._move(park_x, park_y, cfg)
                    self._sleep(0.08, cfg)
                    prev_img = self._capture_fn(rx, ry, rw, rh)
                    self._scroll_vault(center_x, center_y, -step_notches, cfg, "末轮复查下滚")
                    continue

                if prev_img is not None and images_nearly_identical(prev_img, cur_img):
                    break
                prev_img = cur_img
                self._scroll_vault(center_x, center_y, -step_notches, cfg, "末轮复查下滚")

            green_active = pt_confirm.is_valid() and self._is_point_bright_green(pt_confirm.x, pt_confirm.y)
            if queued == 0 and not green_active:
                self._log("✔ 末轮复查通过：保险库与转换器已 100% 清空！")
                break

            ok = self._open_and_confirm_converter(cfg, round_idx, max(queued, 1), need_open=(not green_active))
            total_extra += queued
            if not ok:
                break

        return total_extra

    def _queue_items_via_grid(self, cfg: MacroConfig, round_idx: int) -> int:
        targets = cfg.get_vault_targets()
        self._log(
            f"♻ 固定网格送入物质转化器：共 {len(targets)} 个目标格（按 [{cfg.queue_item_key.upper()}]）"
        )
        for idx, (tx, ty) in enumerate(targets, start=1):
            self._check_safety(cfg)
            self.stats.phase_text = f"第 {round_idx} 轮：加入转化器 {idx}/{len(targets)}"
            self._emit_stats()

            self._move(tx, ty, cfg)
            self._sleep(self._jitter(cfg.queue_hover_settle_sec, cfg), cfg)
            self._press_or_hold_key(
                cfg.queue_item_key,
                cfg.queue_key_hold_sec,
                cfg,
                f"格#{idx} ({tx},{ty})",
            )
            self._sleep(self._jitter(cfg.queue_step_interval_sec, cfg), cfg)
        return len(targets)
