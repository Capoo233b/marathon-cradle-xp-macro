"""核心自动化状态机引擎：军械库购买 → 切换武器分类 → 滚底视觉识图 → 转换物质 → 长按转化。"""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
import random
import threading
import time
from typing import Callable, Optional, Protocol, Tuple

from config import MacroConfig, TWO_POINT_MODES
from macro_record import MacroRecorder, RecordingDriver, RoundMacro
from vision import (
    RGBImage,
    capture_screen_region,
    find_template_matches,
    images_nearly_identical,
    has_queue_marker,
    ocr_vault_capacity,
)


class InputDriverProtocol(Protocol):
    def get_game_client(self, keyword: str) -> Tuple[int, int, int, int]: ...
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
        self._client: Optional[Tuple[int, int, int, int]] = None
        self._recorder: Optional[MacroRecorder] = None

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

            self._client = None
            if config.mode == "queue_test":
                config = replace(config, rounds=1, require_window_focus=True)
                try:
                    tpl = RGBImage.load_ppm(config.resolve_template_path(self._base_dir))
                    _, _, w, h = config.get_search_rect()
                    if not (8 <= tpl.width <= w and 8 <= tpl.height <= h):
                        return False, "请按当前窗口大小重新截取样本和识图区"
                except (ValueError, OSError) as exc:
                    return False, f"无法读取样本图：{exc}"
            self._stop_event.clear()
            self._pause_event.clear()
            total_rounds = len(config.round_targets) if config.round_targets else config.rounds
            self.stats = RunStats(
                state="running",
                current_round=0,
                total_rounds=total_rounds,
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

        if self._client is not None:
            if self.driver.get_game_client(cfg.window_title_keyword) != self._client:
                raise ValueError("游戏窗口移动或尺寸改变，已停止。请重新启动或校准")
        elif cfg.require_window_focus and cfg.window_title_keyword.strip():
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

    def _sleep(self, seconds: float, cfg: MacroConfig, tag: str = "") -> None:
        rec = self._recorder
        if rec is not None and seconds > 0:
            rec.record("wait", float(seconds), tag)
        end_time = time.monotonic() + max(0.0, seconds)
        while True:
            self._check_safety(cfg)
            remaining = end_time - time.monotonic()
            if remaining <= 0:
                return
            time.sleep(min(0.025, remaining))

    def _move(self, x: int, y: int, cfg: MacroConfig, fast: bool = False) -> None:
        self._check_safety(cfg)
        self.driver.move_mouse(x, y, duration=0.0 if fast else cfg.mouse_move_duration_sec)

    @staticmethod
    def _fast_hold(hold_sec: float, cfg: MacroConfig, floor: float) -> float:
        """急速操作下的按压时长：短按压到下限，长按（>=0.4s，如 Ctrl+长按购买）保留原时长。"""
        if hold_sec >= 0.4:
            return hold_sec
        speed = max(1.0, min(8.0, float(getattr(cfg, "replay_speed", 4.0) or 4.0)))
        return max(floor, hold_sec / speed)

    def _click_or_hold_mouse(
        self,
        x: int,
        y: int,
        hold_sec: float,
        cfg: MacroConfig,
        label: str,
        button: str = "left",
        fast: bool = False,
    ) -> None:
        self._move(x, y, cfg, fast=fast)
        self._sleep(0.015 if fast else 0.03, cfg)
        if cfg.dry_run:
            self._log(f"[预演] 鼠标 {button}({hold_sec:.2f}s) → {label} ({x}, {y})")
            self._sleep(max(0.04, min(hold_sec, 0.25)), cfg)
            return
        self.driver.mouse_down(button)
        try:
            hold = self._fast_hold(hold_sec, cfg, 0.02) if fast else max(0.03, hold_sec)
            self._sleep(hold, cfg)
        finally:
            self.driver.mouse_up(button)

    def _ctrl_hold_mouse(
        self, x: int, y: int, hold_sec: float, cfg: MacroConfig, label: str, fast: bool = False
    ) -> None:
        """按住左 Ctrl + 长按鼠标左键（游戏内「购买并放入保险库」默认操作）。"""
        self._move(x, y, cfg, fast=fast)
        self._sleep(0.015 if fast else 0.04, cfg)
        if cfg.dry_run:
            self._log(f"[预演] 按住 Ctrl + 左键长按({hold_sec:.2f}s) → {label} ({x}, {y})")
            self._sleep(max(0.06, min(hold_sec, 0.25)), cfg)
            return
        self.driver.key_down("lctrl")
        try:
            self._sleep(0.022 if fast else 0.05, cfg)
            self.driver.mouse_down("left")
            try:
                hold = self._fast_hold(hold_sec, cfg, 0.02) if fast else max(0.08, hold_sec)
                self._sleep(hold, cfg)
            finally:
                self.driver.mouse_up("left")
            self._sleep(0.022 if fast else 0.04, cfg)
        finally:
            self.driver.key_up("lctrl")

    def _press_or_hold_key(
        self, key_name: str, hold_sec: float, cfg: MacroConfig, label: str, fast: bool = False
    ) -> None:
        self._check_safety(cfg)
        if cfg.dry_run:
            self._log(f"[预演] 按键 [{key_name.upper()}] ({hold_sec:.2f}s) → {label}")
            self._sleep(max(0.04, min(hold_sec, 0.35)), cfg)
            return
        self.driver.key_down(key_name)
        try:
            hold = self._fast_hold(hold_sec, cfg, 0.022) if fast else max(0.03, hold_sec)
            self._sleep(hold, cfg)
        finally:
            self.driver.key_up(key_name)

    def _scroll_vault(
        self,
        x: int,
        y: int,
        notches: int,
        cfg: MacroConfig,
        label: str,
        step_delay: Optional[float] = None,
    ) -> None:
        self._check_safety(cfg)
        if self.driver.get_cursor_pos() != (x, y):
            self._move(x, y, cfg)
            self._sleep(0.04, cfg)
        if cfg.dry_run:
            self._log(f"[预演] 滚轮滚动 ({notches:+d} 格) → {label}")
            self._sleep(0.12, cfg)
            return
        if step_delay is None:
            # 与回放共用同一个“滚轮每格间隔”设置（未设置时退回 0.02s）
            step_delay = max(0.0, float(getattr(cfg, "replay_scroll_step_sec", 0.02)))
            if step_delay <= 0:
                step_delay = 0.0
        self.driver.scroll_wheel(notches, step_delay=step_delay)
        self._sleep(cfg.scroll_settle_ms / 1000, cfg, "scroll")

    def _run_loop(self, cfg: MacroConfig, countdown_sec: float) -> None:
        try:
            targets = (
                [max(1, int(t)) for t in cfg.round_targets]
                if cfg.round_targets
                else [cfg.effective_items_per_round()] * max(1, int(cfg.rounds))
            )
            total_rounds = len(targets)
            mode_label = {
                "queue_test": "仅入队测试（不会转化）",
                "full": "完整循环（军械库购买 → 武器分类识图转化）",
                "buy_only": "仅军械库批量购买",
                "convert_only": "仅保险库武器分类识图转化",
            }.get(cfg.mode, cfg.mode)
            dry_prefix = "【预演模式-不实际按键】" if cfg.dry_run else ""
            auto_tag = (
                f"（自动按空位算满：{cfg.vault_used_slots}/{cfg.vault_total_slots}，预留{cfg.vault_reserve_slots}格）"
                if cfg.auto_calc_max_buy
                else ""
            )
            self._log(
                f"🚀 {dry_prefix}启动模式：{mode_label} | 共 {total_rounds} 轮，"
                f"首轮目标 {targets[0]} 件{auto_tag}"
                + (f" | 各轮 {targets}" if total_rounds > 1 else "")
            )
            if total_rounds > 1 and not cfg.dry_run:
                self._log(
                    f"⚡ 首轮完整执行并录制操作，第 2~{total_rounds} 轮直接极速回放"
                    f"（{max(1.0, float(cfg.replay_speed or 4.0)):g}×，跳过识图/OCR）"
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

            if cfg.uses_client_points():
                self._client = self.driver.get_game_client(cfg.window_title_keyword)
                cfg = cfg.for_window(self._client)
            if cfg.mode == "queue_test":
                self.stats.current_round = 1
                self._queue_test(cfg, targets[0])
                return

            recorded_macro: Optional[RoundMacro] = None
            for r in range(1, total_rounds + 1):
                self._check_safety(cfg)
                self.stats.current_round = r
                self._emit_stats()
                target = targets[r - 1]
                self._log(f"========== 第 {r}/{total_rounds} 轮（目标 {target} 件） ==========")

                if r == 1:
                    if total_rounds > 1 and not cfg.dry_run:
                        recorded_macro = self._record_round(cfg, r, target)
                    else:
                        self._run_round(cfg, r, target)
                elif recorded_macro is not None:
                    self._replay_round(recorded_macro, cfg, r, target)
                else:
                    self._run_round(cfg, r, target)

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

    def _run_round(self, cfg: MacroConfig, round_idx: int, target: int) -> None:
        if cfg.mode in ("full", "buy_only"):
            self._phase_buy(cfg, round_idx, target)
        if cfg.mode in ("full", "convert_only"):
            self._phase_convert(cfg, round_idx, target)

    def _rec_begin(self, kind: str) -> None:
        if self._recorder is not None:
            self._recorder.begin_block(kind)

    def _rec_end(self, kind: str) -> None:
        if self._recorder is not None:
            self._recorder.end_block(kind)

    def _record_round(self, cfg: MacroConfig, round_idx: int, target: int) -> RoundMacro:
        """首轮：完整流程照常执行，同时在驱动层记录全部输入与等待。"""
        before_bought = self.stats.bought_count
        before_converted = self.stats.converted_count
        recorder = MacroRecorder()
        proxy = RecordingDriver(self.driver, recorder)
        self._recorder = recorder
        self.driver = proxy
        try:
            self._run_round(cfg, round_idx, target)
            macro = recorder.finish()
        finally:
            self.driver = proxy.inner
            self._recorder = None
        macro.recorded_bought = self.stats.bought_count - before_bought
        macro.recorded_converted = self.stats.converted_count - before_converted
        self._log(
            f"⏺ 首轮录制完成：{len(macro.ops)} 个动作 / {len(macro.buy_ranges)} 个购买块，"
            f"第 2 轮起直接极速回放"
        )
        return macro

    @staticmethod
    def _pop_down(stack: list, kind: str, name: str) -> None:
        for i in range(len(stack) - 1, -1, -1):
            if stack[i][0] == kind and stack[i][1] == name:
                stack.pop(i)
                return

    def _replay_round(self, macro: RoundMacro, cfg: MacroConfig, round_idx: int, target: int) -> None:
        """后续轮：跳过识图/OCR，直接按倍速回放首轮录制的动作。

        安全间隔（可调）：
        - 界面切换类等待（军械库/保险库/分类/转化器开关/转化后）使用 replay_ui_delay_sec；
        - 滚动后的等待使用 replay_scroll_settle_sec，滚轮每格间隔使用 replay_scroll_step_sec；
        - 购买与 C 选中不设固定间隔，只按倍速压缩并保留极短输入下限。
        """
        speed = max(1.0, min(8.0, float(getattr(cfg, "replay_speed", 4.0) or 4.0)))
        ui_delay = max(0.0, float(getattr(cfg, "replay_ui_delay_sec", 0.30)))
        scroll_settle = max(0.0, float(getattr(cfg, "replay_scroll_settle_sec", 0.18)))
        scroll_step = max(0.0, float(getattr(cfg, "replay_scroll_step_sec", 0.008)))
        recorded_buys = len(macro.buy_ranges)
        if cfg.mode in ("full", "buy_only"):
            effective_buy = max(0, min(int(target), recorded_buys))
        else:
            effective_buy = 0
        if cfg.mode == "full" and effective_buy != target:
            self._log(f"⚠ 录制中只有 {recorded_buys} 个购买动作，本轮按 {effective_buy} 件回放")
        convert_inc = (
            effective_buy
            if cfg.mode == "full"
            else (macro.recorded_converted if cfg.mode == "convert_only" else 0)
        )
        self._log(
            f"⚡ 第 {round_idx}/{self.stats.total_rounds} 轮：极速回放录制流程"
            f"（{speed:g}×，跳过识图/OCR，目标 {effective_buy or target} 件）"
        )
        self.stats.phase_text = f"第 {round_idx} 轮（极速回放）：启动..."
        self._emit_stats()

        down_stack: list = []
        last_buy = -1
        convert_done = False
        for idx, op, buy_idx in macro.iter_for_buy(effective_buy):
            self._check_safety(cfg)
            if buy_idx is not None and buy_idx != last_buy:
                last_buy = buy_idx
                self.stats.bought_count += 1
                self.stats.phase_text = (
                    f"第 {round_idx} 轮（极速回放）：购买 {buy_idx + 1}/{max(1, effective_buy)}"
                )
                self._emit_stats()
            if idx in macro.convert_starts and not convert_done and convert_inc > 0:
                convert_done = True
                self.stats.converted_count += convert_inc
                self.stats.estimated_xp += convert_inc * cfg.estimated_xp_per_item()
                self.stats.phase_text = f"第 {round_idx} 轮（极速回放）：转化 +{convert_inc} 件"
                self._emit_stats()

            kind = op.kind
            if kind == "wait":
                original = float(op.args[0])
                tag = str(op.args[1]) if len(op.args) > 1 else ""
                if tag == "ui":
                    delay = ui_delay
                elif tag == "scroll":
                    # 滚动后的等待已经在 scroll 动作里按配置值执行，这里不再重复叠加
                    continue
                else:
                    hold_kind = down_stack[-1][0] if down_stack else ""
                    if hold_kind == "mouse":
                        delay = original if original >= 0.4 else max(0.02, original / speed)
                    elif hold_kind == "key":
                        delay = original if original >= 0.4 else max(0.022, original / speed)
                    else:
                        delay = max(0.015, original / speed)
                self._sleep(delay, cfg)
            elif kind == "move":
                x, y, duration = op.args
                self.driver.move_mouse(
                    int(x), int(y), duration=0.0 if speed >= 2.0 else float(duration) / speed
                )
            elif kind == "mouse_down":
                self.driver.mouse_down(op.args[0])
                down_stack.append(("mouse", op.args[0]))
            elif kind == "mouse_up":
                self.driver.mouse_up(op.args[0])
                self._pop_down(down_stack, "mouse", op.args[0])
            elif kind == "key_down":
                self.driver.key_down(op.args[0])
                down_stack.append(("key", op.args[0]))
            elif kind == "key_up":
                self.driver.key_up(op.args[0])
                self._pop_down(down_stack, "key", op.args[0])
            elif kind == "scroll":
                notches, _recorded_step = op.args
                # 严格按“滚轮每格间隔”设置滚动（0 表示不额外等待），随后严格等待“滚动后”设置
                self.driver.scroll_wheel(int(notches), step_delay=scroll_step)
                self._sleep(scroll_settle, cfg)

    def _phase_buy(self, cfg: MacroConfig, round_idx: int, buy_target: Optional[int] = None) -> None:
        if cfg.mode in ("full", "queue_test"):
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
                self._sleep(self._jitter(cfg.ui_switch_delay_sec, cfg), cfg, "ui")
            elif cfg.armory_switch_mode == "key" and cfg.armory_switch_key.strip():
                self.stats.phase_text = f"第 {round_idx} 轮：按键切换军械库..."
                self._emit_stats()
                self._press_or_hold_key(cfg.armory_switch_key, 0.06, cfg, "军械库快捷键")
                self._sleep(self._jitter(cfg.ui_switch_delay_sec, cfg), cfg, "ui")

        if buy_target is None:
            buy_target = cfg.effective_items_per_round()
        if buy_target <= 0:
            self._log("⚠ 当前保险库剩余空位不足（计算结果为 0 件），跳过本轮购买，直接进入转化清仓！")
            return

        self._log(f"🛒 军械库批量购买：本轮自动目标 {buy_target} 件（模式：{cfg.buy_action_mode}）")
        for i in range(1, buy_target + 1):
            self._check_safety(cfg)
            self.stats.phase_text = f"第 {round_idx} 轮：购买第 {i}/{buy_target} 件"
            self._emit_stats()

            self._rec_begin("buy")
            try:
                if cfg.buy_action_mode == "ctrl_hold_item":
                    self._ctrl_hold_mouse(
                        cfg.armory_item_point.x,
                        cfg.armory_item_point.y,
                        cfg.buy_hold_sec,
                        cfg,
                        f"购买并放入保险库#{i}",
                        fast=True,
                    )
                elif cfg.buy_action_mode == "click_item":
                    self._click_or_hold_mouse(
                        cfg.armory_item_point.x,
                        cfg.armory_item_point.y,
                        0.05,
                        cfg,
                        f"商品#{i}",
                        fast=True,
                    )
                elif cfg.buy_action_mode == "hold_item":
                    self._click_or_hold_mouse(
                        cfg.armory_item_point.x,
                        cfg.armory_item_point.y,
                        cfg.buy_hold_sec,
                        cfg,
                        f"长按商品#{i}",
                        fast=True,
                    )
                elif cfg.buy_action_mode in TWO_POINT_MODES:
                    menu = cfg.buy_action_mode == "menu_then_buy"
                    if menu and not cfg.dry_run:
                        bx, by = cfg.buy_confirm_point.x, cfg.buy_confirm_point.y
                        before = self._capture_fn(bx - 32, by - 10, 64, 20)
                    self._click_or_hold_mouse(
                        cfg.armory_item_point.x,
                        cfg.armory_item_point.y,
                        0.05,
                        cfg,
                        f"选中商品#{i}",
                        button="right" if menu else "left",
                        fast=True,
                    )
                    self._sleep(max(0.015, cfg.buy_menu_delay_sec) if menu else 0.02, cfg)
                    if menu and not cfg.dry_run:
                        after = self._capture_fn(bx - 32, by - 10, 64, 20)
                        if images_nearly_identical(before, after, pixel_diff_threshold=22):
                            # 极速右键后菜单可能尚未绘制完：补等一次再确认，避免误判或误点
                            self._sleep(0.08, cfg)
                            after = self._capture_fn(bx - 32, by - 10, 64, 20)
                            if images_nearly_identical(before, after, pixel_diff_threshold=22):
                                raise ValueError("购买菜单位置没有变化，停止点击。请检查点位或调大菜单等待时间")
                    self._click_or_hold_mouse(
                        cfg.buy_confirm_point.x,
                        cfg.buy_confirm_point.y,
                        0.06 if menu else cfg.buy_hold_sec,
                        cfg,
                        f"确认购买#{i}",
                        fast=True,
                    )
                elif cfg.buy_action_mode == "hover_press_key":
                    self._move(cfg.armory_item_point.x, cfg.armory_item_point.y, cfg, fast=True)
                    self._sleep(0.015, cfg)
                    self._press_or_hold_key(cfg.buy_key, cfg.buy_hold_sec, cfg, f"按键购买#{i}", fast=True)
                else:
                    raise ValueError(f"未知购买模式: {cfg.buy_action_mode}")

                self.stats.bought_count += 1
                self._emit_stats()
                self._sleep(cfg.buy_interval_sec, cfg)
            finally:
                self._rec_end("buy")

    def _switch_to_loadout(self, cfg: MacroConfig, round_idx: int) -> None:
        if cfg.mode in ("full", "queue_test"):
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
                self._sleep(self._jitter(cfg.ui_switch_delay_sec, cfg), cfg, "ui")
            elif cfg.vault_switch_mode == "key" and cfg.vault_switch_key.strip():
                self.stats.phase_text = f"第 {round_idx} 轮：按键切换保险库..."
                self._emit_stats()
                self._press_or_hold_key(cfg.vault_switch_key, 0.06, cfg, "保险库快捷键")
                self._sleep(self._jitter(cfg.ui_switch_delay_sec, cfg), cfg, "ui")

    def _queue_test(self, cfg: MacroConfig, target: Optional[int] = None) -> None:
        """独立的一轮测试，只扫描当前页，不进入清仓、补转或转换器确认流程。"""
        template = RGBImage.load_ppm(cfg.resolve_template_path(self._base_dir))
        rx, ry, rw, rh = cfg.get_search_rect()

        def scan():
            self._move(*cfg.vision_park_point(), cfg)
            self._sleep(0.35, cfg)
            frame = self._capture_fn(rx, ry, rw, rh)
            if frame.is_mostly_black():
                raise ValueError("识图区画面全黑，已停止")
            return find_template_matches(frame, template, threshold=cfg.vision_threshold,
                                         grey_rarity_only=True, max_matches=11)

        self._switch_to_loadout(cfg, 1)
        if scan():
            raise ValueError("购买前当前页已有同款，请先移走，避免误选")
        self._phase_buy(cfg, 1, target)
        self._switch_to_loadout(cfg, 1)
        self._sleep(0.55, cfg)
        matches = scan()
        expected = self.stats.bought_count
        if len(matches) != expected or not expected:
            raise ValueError(f"发出 {expected} 次购买，当前页匹配 {len(matches)} 件，未按 C。请核对库存，勿直接重试")
        for index, m in enumerate(matches, 1):
            self.stats.phase_text = f"仅入队 {index}/{expected}，不转换"
            self._emit_stats()
            self._move(rx + m.center_x, ry + m.center_y, cfg)
            self._sleep(0.12, cfg)
            self._press_or_hold_key("c", 0.045, cfg, "短按 C 入队")
            self._sleep(0.15, cfg)
        self.stats.phase_text = f"测试结束，已发出 {expected} 次入队操作，未转换。请核对游戏"
        self._log(self.stats.phase_text)

    def _phase_convert(self, cfg: MacroConfig, round_idx: int, target: Optional[int] = None) -> None:
        if cfg.mode == "queue_test":
            raise ValueError("入队测试禁止转换")
        self._switch_to_loadout(cfg, round_idx)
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
            self._sleep(self._jitter(max(0.35, cfg.ui_switch_delay_sec * 0.7), cfg), cfg, "ui")
        elif cfg.vault_category_mode == "key" and cfg.vault_category_key.strip():
            self.stats.phase_text = f"第 {round_idx} 轮：按键切换{cat_label}..."
            self._emit_stats()
            self._press_or_hold_key(cfg.vault_category_key, 0.06, cfg, f"{cat_label}快捷键")
            self._sleep(self._jitter(max(0.35, cfg.ui_switch_delay_sec * 0.7), cfg), cfg, "ui")

        # 3. 识别、加入物质转化器并执行转化（识图模式下支持单轮自动清仓循环，直到清空所有目标武器）
        if cfg.vault_scan_mode == "vision":
            self._drain_convert_via_vision(cfg, round_idx, target if cfg.mode == "full" else 0)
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
            elif cfg.converter_open_key.strip():
                self._press_or_hold_key(cfg.converter_open_key, 0.06, cfg, "打开物质转化器")
            else:
                self._log("⏭ 打开转化器快捷键留空，不按键（沿用游戏当前界面）")
            self._sleep(self._jitter(cfg.converter_open_delay_sec, cfg), cfg, "ui")

        self.stats.phase_text = f"第 {round_idx} 轮：长按确认转化（{cfg.converter_hold_sec:.1f}s）..."
        self._emit_stats()
        ok = self._confirm_conversion(cfg)

        if not ok:
            return False
        self.stats.converted_count += batch_count
        self.stats.estimated_xp += batch_count * cfg.estimated_xp_per_item()
        self._emit_stats()
        self._sleep(self._jitter(cfg.after_convert_delay_sec, cfg), cfg, "ui")
        return ok

    def _exit_converter_if_needed(self, cfg: MacroConfig) -> None:
        if cfg.converter_exit_mode == "esc":
            self._press_or_hold_key("esc", 0.06, cfg, "退出物质转化器")
            self._sleep(self._jitter(cfg.ui_switch_delay_sec, cfg), cfg, "ui")
        elif cfg.converter_exit_mode == "click" and cfg.converter_exit_point.is_valid():
            self._click_or_hold_mouse(
                cfg.converter_exit_point.x,
                cfg.converter_exit_point.y,
                0.05,
                cfg,
                "关闭物质转化器",
            )
            self._sleep(self._jitter(cfg.ui_switch_delay_sec, cfg), cfg, "ui")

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

    def _drain_convert_via_vision(
        self, cfg: MacroConfig, round_idx: int, expected: Optional[int] = None
    ) -> None:
        """完整模式达量即转；仅库存模式逐屏清空后转换。"""
        template = RGBImage.load_ppm(cfg.resolve_template_path(self._base_dir))
        rx, ry, rw, rh = cfg.get_search_rect()
        cx, cy = cfg.vision_park_point()
        queued = 0
        if expected is None:
            expected = cfg.effective_items_per_round() if cfg.mode == "full" else 0
        elif cfg.mode != "full":
            expected = 0

        def snapshot(after_scroll=False):
            if self.driver.get_cursor_pos() != (cx, cy):
                self._move(cx, cy, cfg)
            self._sleep(0.06 if after_scroll else 0.18, cfg)
            frame = self._capture_fn(rx, ry, rw, rh)
            if frame.is_mostly_black():
                raise ValueError("保险库截图全黑，未执行转换")
            return frame

        def clear_page(after_scroll=False):
            nonlocal queued
            frame = snapshot(after_scroll)
            for attempt in range(4):
                matches = find_template_matches(
                    frame, template, threshold=cfg.vision_threshold,
                    grey_rarity_only=cfg.vision_grey_rarity_only,
                    coarse_step=2, max_matches=128)
                targets = [m for m in matches if not has_queue_marker(frame, m)]
                if not targets:
                    if attempt and pending:
                        raise ValueError("目标已消失但入队标记未确认，已停止滚动，请检查当前页")
                    return frame
                if attempt == 3:
                    raise ValueError("同屏仍有目标未入队，已停止，未转换")
                targets.sort(key=lambda m: (m.center_y, m.center_x))
                if expected:
                    targets = targets[:expected - queued]
                for m in targets:
                    self._move(rx + m.center_x, ry + m.center_y, cfg)
                    self._sleep(max(0.065, cfg.queue_hover_settle_sec), cfg)
                    self._press_or_hold_key(cfg.queue_item_key, cfg.queue_key_hold_sec, cfg, "添加到转换器")
                    self._sleep(cfg.queue_step_interval_sec, cfg)
                if cfg.dry_run:
                    return frame

                # 只计入实际变成标记的格子。未确认时先等动画，不盲按 C。
                pending = targets
                for _ in range(3):
                    frame = snapshot()
                    pending = [m for m in pending if not has_queue_marker(frame, m)]
                    if not pending:
                        break
                queued += len(targets) - len(pending)
                self.stats.phase_text = f"第 {round_idx} 轮 · 已确认入队 {queued} 件"
                self._emit_stats()
                if expected and queued >= expected:
                    return frame
                if pending:
                    self._log(f"有 {len(pending)} 格未确认入队，重新识别后仅重试仍显示目标的格子")
            raise RuntimeError("无法确认入队结果")

        limit = cfg.scroll_limit or max(32, cfg.vault_total_slots)
        self._log(f"滚动：每次 {cfg.scroll_notches} 格，等待 {cfg.scroll_settle_ms} ms，单向上限 {limit} 次")
        frame = clear_page()
        if cfg.dry_run:
            return
        # 先扫当前页，再逐步上行到顶。此后在两端换向，每次发滚轮前均已清页。
        for sweep in range(5):
            if expected and queued >= expected:
                break
            direction = 1 if sweep % 2 == 0 else -1
            label = "上滚" if direction > 0 else "下滚"
            before = queued
            unchanged = 0
            for page in range(1, limit + 1):
                self._log(f"当前页无待入队目标 · {label} {cfg.scroll_notches} 格 ({page}/{limit})")
                self._scroll_vault(cx, cy, direction * cfg.scroll_notches, cfg, label)
                current = clear_page(after_scroll=True)
                if expected and queued >= expected:
                    break
                unchanged = unchanged + 1 if images_nearly_identical(frame, current) else 0
                frame = current
                if unchanged >= (6 if direction < 0 and queued < expected else 2):
                    break
            else:
                raise ValueError(f"{label}已达 {limit} 次上限，无法确认边界，未转换。请调大单向上限或设为 0")
            self._log(f"{label}结束，新增 {queued-before} 件，累计确认 {queued} 件")
            if (expected and queued >= expected) or (not expected and sweep and queued == before):
                break
        else:
            raise ValueError(f"多次复查后未清空或数量不足，已确认 {queued} 件，目标 {expected} 件，未转换")
        if queued:
            self._log(f"本轮已确认 {queued}/{expected} 件，立即转换" if expected else f"整遍复查无剩余目标，统一转换 {queued} 件")
            self._rec_begin("convert")
            try:
                if not self._open_and_confirm_converter(cfg, round_idx, queued, need_open=True):
                    raise ValueError("转换未确认，停止下一轮购买")
            finally:
                self._rec_end("convert")
            self._exit_converter_if_needed(cfg)
        self._try_refresh_vault_capacity(cfg)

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
