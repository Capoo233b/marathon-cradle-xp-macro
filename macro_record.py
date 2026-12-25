"""操作录制与极速回放：首轮完整流程录制驱动事件与等待，后续轮直接按倍速压缩回放。

设计要点：
- 录制发生在驱动层（move / mouse_down / mouse_up / key_down / key_up / scroll）以及引擎的
  `_sleep` 等待（等待可带标签：`ui` 界面切换、`scroll` 滚动后等待，其余为空）；识图、截图、OCR、
  菜单校验等观察类操作不会进入录制。
- 回放时跳过全部识图与 OCR，只重放动作；普通等待按倍速压缩并设置安全下限，
  `ui` 等待使用可调的界面切换间隔，`scroll` 等待与滚轮每格间隔使用可调的滚动安全间隔；
  长按类关键等待（如长按 C 确认转化、Ctrl+长按购买）保留原时长。
- 购买动作按「购买块」分段，轮次目标件数少于首轮时只回放前 N 个购买块，
  其余动作（入队/滚动/转化）完整保留，因此最后一轮不足整仓也能安全回放。
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Iterator, List, Optional, Tuple


@dataclass(frozen=True)
class MacroOp:
    kind: str  # wait | move | mouse_down | mouse_up | scroll | key_down | key_up
    args: Tuple[Any, ...] = ()


class MacroRecorder:
    """收集一轮完整流程中的驱动事件与显式等待。"""

    def __init__(self) -> None:
        self.ops: List[MacroOp] = []
        self.buy_ranges: List[Tuple[int, int]] = []
        self.convert_starts: List[int] = []
        self._stack: List[Tuple[str, int]] = []

    def record(self, kind: str, *args: Any) -> None:
        if kind == "wait" and (not args or float(args[0]) <= 0.0):
            return
        self.ops.append(MacroOp(kind, args))

    def begin_block(self, kind: str) -> None:
        self._stack.append((kind, len(self.ops)))

    def end_block(self, kind: str) -> None:
        for idx in range(len(self._stack) - 1, -1, -1):
            if self._stack[idx][0] == kind:
                _, start = self._stack.pop(idx)
                if kind == "buy":
                    self.buy_ranges.append((start, len(self.ops)))
                elif kind == "convert":
                    self.convert_starts.append(start)
                return

    @contextmanager
    def block(self, kind: str) -> Iterator[None]:
        self.begin_block(kind)
        try:
            yield
        finally:
            self.end_block(kind)

    def finish(self) -> "RoundMacro":
        return RoundMacro(list(self.ops), list(self.buy_ranges), list(self.convert_starts))


class RoundMacro:
    """一轮可回放的录制结果。"""

    def __init__(
        self,
        ops: List[MacroOp],
        buy_ranges: List[Tuple[int, int]],
        convert_starts: List[int],
    ) -> None:
        self.ops = ops
        self.buy_ranges = sorted(buy_ranges)
        self.convert_starts = set(convert_starts)
        self.recorded_bought = 0
        self.recorded_converted = 0

    def iter_for_buy(self, buy_count: int) -> Iterator[Tuple[int, MacroOp, Optional[int]]]:
        """依次产出 (op下标, op, 所属购买块编号或 None)；超出 buy_count 的购买块被跳过。"""
        buy_of = [-1] * len(self.ops)
        for block_idx, (start, end) in enumerate(self.buy_ranges):
            for i in range(start, end):
                buy_of[i] = block_idx
        skipped = set()
        for block_idx, (start, end) in enumerate(self.buy_ranges):
            if block_idx >= buy_count:
                skipped.update(range(start, end))
        for i, op in enumerate(self.ops):
            if i in skipped:
                continue
            yield i, op, (buy_of[i] if buy_of[i] >= 0 else None)


class RecordingDriver:
    """驱动代理：转发真实驱动并记录所有输入事件，观察类方法不记录。"""

    def __init__(self, inner: Any, recorder: MacroRecorder) -> None:
        self.inner = inner
        self._rec = recorder

    def move_mouse(self, x: int, y: int, duration: float = 0.06) -> None:
        self._rec.record("move", int(x), int(y), float(duration))
        self.inner.move_mouse(x, y, duration=duration)

    def mouse_down(self, button: str = "left") -> None:
        self._rec.record("mouse_down", str(button))
        self.inner.mouse_down(button)

    def mouse_up(self, button: str = "left") -> None:
        self._rec.record("mouse_up", str(button))
        self.inner.mouse_up(button)

    def scroll_wheel(self, notches: int, step_delay: float = 0.035) -> None:
        self._rec.record("scroll", int(notches), float(step_delay))
        self.inner.scroll_wheel(notches, step_delay=step_delay)

    def key_down(self, key_name: str) -> None:
        self._rec.record("key_down", str(key_name))
        self.inner.key_down(key_name)

    def key_up(self, key_name: str) -> None:
        self._rec.record("key_up", str(key_name))
        self.inner.key_up(key_name)

    # ---- 观察/安全方法直接透传，不进入录制 ----

    def get_cursor_pos(self) -> Tuple[int, int]:
        return self.inner.get_cursor_pos()

    def get_foreground_window_title(self) -> str:
        return self.inner.get_foreground_window_title()

    def get_game_client(self, keyword: str) -> Tuple[int, int, int, int]:
        return self.inner.get_game_client(keyword)

    def release_all(self) -> None:
        self.inner.release_all()
