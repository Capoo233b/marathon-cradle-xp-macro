"""Windows 底层键鼠输入与窗口查询模块（零第三方依赖，基于 Win32 SendInput 硬件扫描码）。"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import math
import time
from typing import Iterable, Set, Tuple

# ---------------- Win32 常量 ----------------

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_SCANCODE = 0x0008

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_ABSOLUTE = 0x8000

MAPVK_VK_TO_VSC = 0

SM_CXSCREEN = 0
SM_CYSCREEN = 1

# 常用虚拟键码映射（不区分大小写）
VK_MAP = {
    "esc": 0x1B,
    "escape": 0x1B,
    "tab": 0x09,
    "enter": 0x0D,
    "return": 0x0D,
    "space": 0x20,
    "backspace": 0x08,
    "shift": 0x10,
    "lshift": 0xA0,
    "ctrl": 0x11,
    "lctrl": 0xA2,
    "alt": 0x12,
    "lalt": 0xA4,
    "up": 0x26,
    "down": 0x28,
    "left": 0x25,
    "right": 0x27,
    "f1": 0x70,
    "f2": 0x71,
    "f3": 0x72,
    "f4": 0x73,
    "f5": 0x74,
    "f6": 0x75,
    "f7": 0x76,
    "f8": 0x77,
    "f9": 0x78,
    "f10": 0x79,
    "f11": 0x7A,
    "f12": 0x7B,
}

# 添加 0-9 和 A-Z
for _c in "0123456789":
    VK_MAP[_c] = ord(_c)
for _c in "abcdefghijklmnopqrstuvwxyz":
    VK_MAP[_c] = ord(_c.upper())

EXTENDED_VKS = {0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E, 0x21, 0x22, 0x23, 0x24}

# ---------------- ctypes 结构体定义 ----------------

ULONG_PTR = ctypes.c_uint64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_uint32


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("mi", MOUSEINPUT),
        ("ki", KEYBDINPUT),
        ("hi", HARDWAREINPUT),
    ]


class INPUT(ctypes.Structure):
    _anonymous_ = ("_u",)
    _fields_ = [
        ("type", wintypes.DWORD),
        ("_u", _INPUT_UNION),
    ]


class POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


user32 = ctypes.WinDLL("user32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)

user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
user32.SendInput.restype = wintypes.UINT
user32.MapVirtualKeyW.argtypes = (wintypes.UINT, wintypes.UINT)
user32.MapVirtualKeyW.restype = wintypes.UINT
user32.GetCursorPos.argtypes = (ctypes.POINTER(POINT),)
user32.GetCursorPos.restype = wintypes.BOOL
user32.SetCursorPos.argtypes = (ctypes.c_int, ctypes.c_int)
user32.SetCursorPos.restype = wintypes.BOOL
user32.GetAsyncKeyState.argtypes = (ctypes.c_int,)
user32.GetAsyncKeyState.restype = wintypes.SHORT
user32.GetForegroundWindow.argtypes = ()
user32.GetForegroundWindow.restype = wintypes.HWND
user32.GetWindowTextLengthW.argtypes = (wintypes.HWND,)
user32.GetWindowTextLengthW.restype = ctypes.c_int
user32.GetWindowTextW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
user32.GetWindowTextW.restype = ctypes.c_int
user32.GetSystemMetrics.argtypes = (ctypes.c_int,)
user32.GetSystemMetrics.restype = ctypes.c_int

GWL_EXSTYLE = -20
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_NOACTIVATE = 0x08000000
WS_EX_TOOLWINDOW = 0x00000080


def make_window_clickthrough(hwnd: int) -> None:
    """将指定窗口设为鼠标穿透且不抢夺焦点（用于游戏上方悬浮提示条）。"""
    try:
        style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        new_style = style | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW
        user32.SetWindowLongW(hwnd, GWL_EXSTYLE, new_style)
    except Exception:
        pass


def enable_dpi_awareness() -> None:
    """启用 Per-Monitor-V2 DPI 感知，确保 125%/150%/200% 缩放下坐标完全精准。"""
    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        return
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        return
    except Exception:
        pass
    try:
        user32.SetProcessDPIAware()
    except Exception:
        pass


def is_admin() -> bool:
    """检测当前进程是否具有管理员权限。"""
    try:
        return bool(shell32.IsUserAnAdmin())
    except Exception:
        return False


def resolve_vk(key_name: str) -> int:
    """将可读键名解析为 Windows 虚拟键码。"""
    normalized = key_name.strip().lower()
    if normalized in VK_MAP:
        return VK_MAP[normalized]
    if len(normalized) == 1:
        code = ord(normalized.upper())
        if 0x30 <= code <= 0x5A:
            return code
    raise ValueError(f"不支持的按键名称: {key_name!r}")


def get_cursor_pos() -> Tuple[int, int]:
    """获取当前鼠标物理像素坐标。"""
    pt = POINT()
    if user32.GetCursorPos(ctypes.byref(pt)):
        return int(pt.x), int(pt.y)
    return 0, 0


def get_screen_size() -> Tuple[int, int]:
    """获取主显示器物理分辨率。"""
    return int(user32.GetSystemMetrics(SM_CXSCREEN)), int(user32.GetSystemMetrics(SM_CYSCREEN))


def is_key_pressed(vk_code: int) -> bool:
    """检查某个虚拟键当前是否处于按下状态。"""
    return bool(user32.GetAsyncKeyState(vk_code) & 0x8000)


def get_foreground_window_title() -> str:
    """获取当前前台活动窗口标题。"""
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return ""
    length = user32.GetWindowTextLengthW(hwnd)
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buf, length + 1)
    return buf.value


class WinInputDriver:
    """负责发送硬件扫描码键盘事件与鼠标操作，并追踪已按下状态确保安全释放。"""

    def __init__(self) -> None:
        self._held_keys: Set[int] = set()
        self._held_mouse: Set[str] = set()

    def get_cursor_pos(self) -> Tuple[int, int]:
        return get_cursor_pos()

    def get_foreground_window_title(self) -> str:
        return get_foreground_window_title()

    def move_mouse(self, x: int, y: int, duration: float = 0.06) -> None:
        """移动鼠标到指定物理坐标（支持短平滑插值，避免部分游戏忽略瞬移）。"""
        target_x, target_y = int(round(x)), int(round(y))
        if duration <= 0.005:
            user32.SetCursorPos(target_x, target_y)
            self._nudge_mouse()
            return

        start_x, start_y = get_cursor_pos()
        dist = math.hypot(target_x - start_x, target_y - start_y)
        steps = max(2, min(14, int(dist / 35) + 2))
        step_sleep = duration / steps
        for i in range(1, steps + 1):
            t = i / steps
            # 平滑缓动
            ease = t * t * (3.0 - 2.0 * t)
            nx = int(round(start_x + (target_x - start_x) * ease))
            ny = int(round(start_y + (target_y - start_y) * ease))
            user32.SetCursorPos(nx, ny)
            time.sleep(step_sleep)
        user32.SetCursorPos(target_x, target_y)
        self._nudge_mouse()

    def _nudge_mouse(self) -> None:
        """发送零偏移相对移动事件，触发部分游戏 UI 的 hover 刷新。"""
        inp = INPUT(
            type=INPUT_MOUSE,
            mi=MOUSEINPUT(dx=0, dy=0, mouseData=0, dwFlags=MOUSEEVENTF_MOVE, time=0, dwExtraInfo=0),
        )
        user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))

    def mouse_down(self, button: str = "left") -> None:
        btn = button.lower()
        flag = MOUSEEVENTF_LEFTDOWN if btn == "left" else MOUSEEVENTF_RIGHTDOWN
        inp = INPUT(
            type=INPUT_MOUSE,
            mi=MOUSEINPUT(dx=0, dy=0, mouseData=0, dwFlags=flag, time=0, dwExtraInfo=0),
        )
        user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))
        self._held_mouse.add(btn)

    def mouse_up(self, button: str = "left") -> None:
        btn = button.lower()
        flag = MOUSEEVENTF_LEFTUP if btn == "left" else MOUSEEVENTF_RIGHTUP
        inp = INPUT(
            type=INPUT_MOUSE,
            mi=MOUSEINPUT(dx=0, dy=0, mouseData=0, dwFlags=flag, time=0, dwExtraInfo=0),
        )
        user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))
        self._held_mouse.discard(btn)

    def scroll_wheel(self, notches: int, step_delay: float = 0.035) -> None:
        """滚动鼠标滚轮：正数向上滚，负数向下滚。"""
        if notches == 0:
            return
        direction = 1 if notches > 0 else -1
        count = abs(int(notches))
        delta_dword = ctypes.c_uint32(direction * 120).value
        for _ in range(count):
            inp = INPUT(
                type=INPUT_MOUSE,
                mi=MOUSEINPUT(
                    dx=0,
                    dy=0,
                    mouseData=delta_dword,
                    dwFlags=MOUSEEVENTF_WHEEL,
                    time=0,
                    dwExtraInfo=0,
                ),
            )
            user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))
            if step_delay > 0:
                time.sleep(step_delay)

    def key_down(self, key_name: str) -> None:
        vk = resolve_vk(key_name)
        self._send_key_vk(vk, key_up=False)
        self._held_keys.add(vk)

    def key_up(self, key_name: str) -> None:
        vk = resolve_vk(key_name)
        self._send_key_vk(vk, key_up=True)
        self._held_keys.discard(vk)

    def _send_key_vk(self, vk: int, key_up: bool) -> None:
        scan = user32.MapVirtualKeyW(vk, MAPVK_VK_TO_VSC)
        flags = 0
        if scan:
            flags |= KEYEVENTF_SCANCODE
            w_vk = 0
        else:
            w_vk = vk
        if vk in EXTENDED_VKS:
            flags |= KEYEVENTF_EXTENDEDKEY
        if key_up:
            flags |= KEYEVENTF_KEYUP
        inp = INPUT(
            type=INPUT_KEYBOARD,
            ki=KEYBDINPUT(wVk=w_vk, wScan=scan, dwFlags=flags, time=0, dwExtraInfo=0),
        )
        user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))

    def release_all(self) -> None:
        """强制释放所有尚未抬起的按键与鼠标按钮，避免中断后卡键。"""
        for btn in list(self._held_mouse):
            try:
                self.mouse_up(btn)
            except Exception:
                pass
        for vk in list(self._held_keys):
            try:
                self._send_key_vk(vk, key_up=True)
            except Exception:
                pass
            self._held_keys.discard(vk)

    def supported_keys(self) -> Iterable[str]:
        return sorted(VK_MAP.keys())
