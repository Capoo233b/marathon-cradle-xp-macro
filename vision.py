"""零第三方依赖的 Windows 截屏与武器图标视觉识别模块（Win32 BitBlt + 粗精两级匹配 + 品质颜色安全锁）。"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
import re
import subprocess
import tempfile
from typing import List, Optional, Tuple
import unicodedata

# ---------------- Win32 GDI 结构体与函数 ----------------

SRCCOPY = 0x00CC0020
BI_RGB = 0
DIB_RGB_COLORS = 0


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [
        ("bmiHeader", BITMAPINFOHEADER),
        ("bmiColors", wintypes.DWORD * 3),
    ]


user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

user32.GetDC.argtypes = (wintypes.HWND,)
user32.GetDC.restype = wintypes.HDC
user32.ReleaseDC.argtypes = (wintypes.HWND, wintypes.HDC)
user32.ReleaseDC.restype = ctypes.c_int

gdi32.CreateCompatibleDC.argtypes = (wintypes.HDC,)
gdi32.CreateCompatibleDC.restype = wintypes.HDC
gdi32.CreateCompatibleBitmap.argtypes = (wintypes.HDC, ctypes.c_int, ctypes.c_int)
gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
gdi32.SelectObject.argtypes = (wintypes.HDC, wintypes.HGDIOBJ)
gdi32.SelectObject.restype = wintypes.HGDIOBJ
gdi32.BitBlt.argtypes = (
    wintypes.HDC,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.HDC,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.DWORD,
)
gdi32.BitBlt.restype = wintypes.BOOL
gdi32.GetDIBits.argtypes = (
    wintypes.HDC,
    wintypes.HBITMAP,
    wintypes.UINT,
    wintypes.UINT,
    ctypes.c_void_p,
    ctypes.POINTER(BITMAPINFO),
    wintypes.UINT,
)
gdi32.GetDIBits.restype = ctypes.c_int
gdi32.DeleteObject.argtypes = (wintypes.HGDIOBJ,)
gdi32.DeleteObject.restype = wintypes.BOOL
gdi32.DeleteDC.argtypes = (wintypes.HDC,)
gdi32.DeleteDC.restype = wintypes.BOOL


# ---------------- 图像容器与 PPM 读写（tkinter.PhotoImage 原生支持） ----------------


@dataclass
class RGBImage:
    width: int
    height: int
    data: bytes  # 紧密排列的 RGB 字节流，长度 = width * height * 3

    def get_rgb(self, x: int, y: int) -> Tuple[int, int, int]:
        idx = (y * self.width + x) * 3
        d = self.data
        return d[idx], d[idx + 1], d[idx + 2]

    def crop(self, x: int, y: int, w: int, h: int) -> "RGBImage":
        x0 = max(0, min(self.width - 1, x))
        y0 = max(0, min(self.height - 1, y))
        w = max(1, min(w, self.width - x0))
        h = max(1, min(h, self.height - y0))
        row_stride = self.width * 3
        out = bytearray(w * h * 3)
        dst = 0
        for row in range(y0, y0 + h):
            src_start = row * row_stride + x0 * 3
            out[dst : dst + w * 3] = self.data[src_start : src_start + w * 3]
            dst += w * 3
        return RGBImage(width=w, height=h, data=bytes(out))

    def resize_nearest(self, new_w: int, new_h: int) -> "RGBImage":
        new_w = max(1, int(new_w))
        new_h = max(1, int(new_h))
        out = bytearray(new_w * new_h * 3)
        d = self.data
        sw, sh = self.width, self.height
        dst = 0
        for ny in range(new_h):
            sy = (ny * sh) // new_h
            row_base = sy * sw
            for nx in range(new_w):
                sx = (nx * sw) // new_w
                si = (row_base + sx) * 3
                out[dst] = d[si]
                out[dst + 1] = d[si + 1]
                out[dst + 2] = d[si + 2]
                dst += 3
        return RGBImage(width=new_w, height=new_h, data=bytes(out))

    def save_ppm(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        header = f"P6\n{self.width} {self.height}\n255\n".encode("ascii")
        path.write_bytes(header + self.data)

    @classmethod
    def load_ppm(cls, path: Path) -> "RGBImage":
        raw = path.read_bytes()
        if not raw.startswith(b"P6"):
            raise ValueError("不是有效的 P6 PPM 模板文件")
        # 跳过魔数、注释与空白，解析 width height maxval
        i = 2
        tokens: List[bytes] = []
        n = len(raw)
        while len(tokens) < 3 and i < n:
            b = raw[i]
            if b in (9, 10, 13, 32):
                i += 1
                continue
            if b == 35:  # '#'
                while i < n and raw[i] != 10:
                    i += 1
                continue
            start = i
            while i < n and raw[i] not in (9, 10, 13, 32):
                i += 1
            tokens.append(raw[start:i])
        if len(tokens) < 3:
            raise ValueError("PPM 文件头损坏")
        # maxval 后固定 1 个空白字节分隔像素数据
        i += 1
        w, h = int(tokens[0]), int(tokens[1])
        expected = w * h * 3
        pixels = raw[i : i + expected]
        if len(pixels) != expected:
            raise ValueError(f"PPM 数据长度不匹配：期望 {expected}，实际 {len(pixels)}")
        return cls(width=w, height=h, data=pixels)

    def is_mostly_black(self) -> bool:
        """检测截屏是否几乎全黑（常见于游戏开启了独占全屏或 HDR 导致 GDI 抓屏黑屏）。"""
        if not self.data:
            return True
        step = max(3, (len(self.data) // 600) * 3)
        max_val = 0
        for i in range(0, len(self.data), step):
            v = self.data[i]
            if v > max_val:
                max_val = v
                if max_val >= 12:
                    return False
        return max_val < 12


def images_nearly_identical(
    img_a: RGBImage,
    img_b: RGBImage,
    max_changed_ratio: float = 0.08,
    pixel_diff_threshold: int = 45,
) -> bool:
    """用「显著变化像素比例」判断两次截屏是否实质未滚动（用于精准检测触顶/触底）。

    即使游戏画面存在细微背景光效、抗锯齿抖动或右下角弹出提示框，
    只要主体区域（左上 72%×72%）变化像素比例 < 8%，即可立刻判定已触顶/触底；
    而只要真正滚动了半行以上，变化比例通常会 > 50%，绝不误判。
    """
    if img_a.width != img_b.width or img_a.height != img_b.height:
        return False
    w, h = img_a.width, img_a.height
    if w < 10 or h < 10:
        return True
    da, db = img_a.data, img_b.data
    changed = 0
    total = 0
    x0, x1 = int(w * 0.06), int(w * 0.72)
    y0, y1 = int(h * 0.06), int(h * 0.72)
    sx = max(1, (x1 - x0) // 12)
    sy = max(1, (y1 - y0) // 12)
    for y in range(y0, y1, sy):
        row = y * w
        for x in range(x0, x1, sx):
            idx = (row + x) * 3
            dr = da[idx] - db[idx]
            dg = da[idx + 1] - db[idx + 1]
            db_ = da[idx + 2] - db[idx + 2]
            diff = (dr if dr >= 0 else -dr) + (dg if dg >= 0 else -dg) + (db_ if db_ >= 0 else -db_)
            if diff > pixel_diff_threshold:
                changed += 1
            total += 1
    if total == 0:
        return True
    return (changed / total) <= max_changed_ratio


def _parse_bmp_24_or_32(raw: bytes) -> RGBImage:
    """快速解析 24-bit / 32-bit BI_RGB BMP 为 RGBImage。"""
    if len(raw) < 54 or raw[:2] != b"BM":
        raise ValueError("不是有效的 BMP 数据")
    pixel_offset = int.from_bytes(raw[10:14], "little")
    w = int.from_bytes(raw[18:22], "little", signed=True)
    h_signed = int.from_bytes(raw[22:26], "little", signed=True)
    bpp = int.from_bytes(raw[28:30], "little")
    if w <= 0 or h_signed == 0 or bpp not in (24, 32):
        raise ValueError(f"不支持的 BMP 格式: {w}x{h_signed}, {bpp}bpp")
    h = abs(h_signed)
    top_down = h_signed < 0
    bytes_per_px = bpp // 8
    row_stride = ((w * bytes_per_px + 3) // 4) * 4

    out = bytearray(w * h * 3)
    for y in range(h):
        src_y = y if top_down else (h - 1 - y)
        row_start = pixel_offset + src_y * row_stride
        row_end = row_start + w * bytes_per_px
        row_bytes = raw[row_start:row_end]
        dst_start = y * w * 3
        dst_end = dst_start + w * 3
        out[dst_start:dst_end:3] = row_bytes[2::bytes_per_px]
        out[dst_start + 1 : dst_end : 3] = row_bytes[1::bytes_per_px]
        out[dst_start + 2 : dst_end : 3] = row_bytes[0::bytes_per_px]
    return RGBImage(width=w, height=h, data=bytes(out))


def load_image_any(path: Path) -> RGBImage:
    """加载 .ppm / .png / .jpg / .jpeg / .bmp 图片为 RGBImage（零 Python 第三方依赖，毫秒级）。"""
    suffix = path.suffix.lower()
    if suffix == ".ppm":
        return RGBImage.load_ppm(path)
    if suffix == ".bmp":
        try:
            return _parse_bmp_24_or_32(path.read_bytes())
        except Exception:
            pass

    with tempfile.TemporaryDirectory() as tmp:
        out_bmp = Path(tmp) / "converted.bmp"
        src_escaped = str(path).replace("'", "''")
        dst_escaped = str(out_bmp).replace("'", "''")
        ps_code = (
            "Add-Type -AssemblyName System.Drawing; "
            f"$src = New-Object System.Drawing.Bitmap('{src_escaped}'); "
            "$bmp = New-Object System.Drawing.Bitmap($src.Width, $src.Height, "
            "[System.Drawing.Imaging.PixelFormat]::Format24bppRgb); "
            "$g = [System.Drawing.Graphics]::FromImage($bmp); "
            "$g.DrawImage($src, 0, 0, $src.Width, $src.Height); "
            "$g.Dispose(); $src.Dispose(); "
            f"$bmp.Save('{dst_escaped}', [System.Drawing.Imaging.ImageFormat]::Bmp); "
            "$bmp.Dispose()"
        )
        res = subprocess.run(
            ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps_code],
            capture_output=True,
            text=True,
            timeout=15,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if res.returncode != 0 or not out_bmp.exists():
            raise RuntimeError(f"图片解码失败：{res.stderr.strip() or '不支持的格式'}")
        return _parse_bmp_24_or_32(out_bmp.read_bytes())


def capture_screen_region(x: int, y: int, width: int, height: int) -> RGBImage:
    """截取桌面指定物理矩形区域并转换为 RGBImage。"""
    w = max(1, int(width))
    h = max(1, int(height))
    x = int(x)
    y = int(y)

    hdc_screen = user32.GetDC(None)
    if not hdc_screen:
        raise RuntimeError("无法获取桌面 DC")
    hdc_mem = None
    hbmp = None
    old_obj = None
    try:
        hdc_mem = gdi32.CreateCompatibleDC(hdc_screen)
        hbmp = gdi32.CreateCompatibleBitmap(hdc_screen, w, h)
        old_obj = gdi32.SelectObject(hdc_mem, hbmp)

        ok = gdi32.BitBlt(hdc_mem, 0, 0, w, h, hdc_screen, x, y, SRCCOPY)
        if not ok:
            raise RuntimeError("BitBlt 截屏失败")

        bmi = BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = w
        bmi.bmiHeader.biHeight = -h  # 负值表示自顶向下扫描行
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = BI_RGB

        buf = ctypes.create_string_buffer(w * h * 4)
        lines = gdi32.GetDIBits(hdc_mem, hbmp, 0, h, buf, ctypes.byref(bmi), DIB_RGB_COLORS)
        if lines == 0:
            raise RuntimeError("GetDIBits 读取像素失败")

        bgra = buf.raw
        # 快速将 BGRA 切片重排为 RGB（C 级字节步进切片，毫秒级）
        rgb = bytearray(w * h * 3)
        rgb[0::3] = bgra[2::4]
        rgb[1::3] = bgra[1::4]
        rgb[2::3] = bgra[0::4]
        return RGBImage(width=w, height=h, data=bytes(rgb))
    finally:
        if hdc_mem and old_obj:
            gdi32.SelectObject(hdc_mem, old_obj)
        if hbmp:
            gdi32.DeleteObject(hbmp)
        if hdc_mem:
            gdi32.DeleteDC(hdc_mem)
        user32.ReleaseDC(None, hdc_screen)


# ---------------- 视觉匹配与品质安全锁 ----------------


@dataclass
class MatchResult:
    x: int  # 相对源图左上角 X
    y: int  # 相对源图左上角 Y
    width: int
    height: int
    score: float  # 0.0 ~ 1.0，越接近 1 越一致

    @property
    def center_x(self) -> int:
        return self.x + self.width // 2

    @property
    def center_y(self) -> int:
        return self.y + self.height // 2


def has_queue_marker(frame: RGBImage, match: MatchResult) -> bool:
    """检测卡片中心入队符号的右上、左下空心方框和另一对折角。"""
    size = min(match.width, match.height)
    data, stride = frame.data, frame.width * 3
    # 样本裁剪可能不居中，在卡片中央的小范围内搜索；按 UI 尺寸缩放。
    radius = max(5, round(size * 0.065))
    base = max(6, round(size * 0.08))
    for r in (base, base + 1, base - 1, base + 2, base - 2):
        def offset(x, y):
            return round(y * r / 11) * stride + round(x * r / 11) * 3

        bright = [offset(x, y) for x, y in (
            (5,-8), (11,-8), (8,-11), (8,-5), (-5,8), (-11,8), (-8,11), (-8,5),
            (-11,-5), (-5,-11), (11,5), (5,11))]
        dark = [offset(8,-8), offset(-8,8), 0]
        for y in range(max(r, match.center_y-radius), min(frame.height-r, match.center_y+radius+1)):
            for x in range(max(r, match.center_x-radius), min(frame.width-r, match.center_x+radius+1)):
                i = y * stride + x * 3 + 1
                bg = max(data[i+d] for d in dark)
                if bg < 85 and sum(data[i+d] >= bg + 25 for d in bright) >= 10:
                    return True
    return False


def badge_max_saturation(img: RGBImage, x: int, y: int, w: int, h: int) -> int:
    """检查卡片左上角品质角标区域的高饱和度像素（用于识别金/紫/红/蓝/绿装备并拒拆）。

    返回角标区前 12% 最鲜艳像素的饱和度下界（0~255）。
    灰色/白色标准装备的角标为中性灰（通常 < 28），金/紫/红/蓝/绿装备通常 > 85。
    """
    x0 = max(0, x - 2)
    x1 = min(img.width, x + max(6, int(w * 0.45)))
    y0 = max(0, y - 2)
    y1 = min(img.height, y + max(6, int(h * 0.28)))
    if x1 <= x0 or y1 <= y0:
        return 0

    step_x = max(1, (x1 - x0) // 12)
    step_y = max(1, (y1 - y0) // 8)
    sats: List[int] = []
    d = img.data
    iw = img.width
    for py in range(y0, y1, step_y):
        row = py * iw
        for px in range(x0, x1, step_x):
            idx = (row + px) * 3
            r, g, b = d[idx], d[idx + 1], d[idx + 2]
            hi = r if r >= g and r >= b else (g if g >= b else b)
            lo = r if r <= g and r <= b else (g if g <= b else b)
            sats.append(hi - lo)
    if not sats:
        return 0
    sats.sort(reverse=True)
    k = min(len(sats) - 1, max(0, len(sats) // 8))
    return sats[k]


def _luma_ncc(
    d: bytes,
    base: int,
    fine_offsets: List[Tuple[int, int, int, int]],
    tpl_lumas: List[float],
    tpl_mean: float,
    tpl_norm: float,
) -> float:
    """计算候选窗口与模板的亮度归一化互相关系数 (NCC, -1.0 ~ 1.0)，彻底排除暗背景误匹配。"""
    if tpl_norm <= 1e-6:
        return 1.0
    n = len(fine_offsets)
    src_lumas = [0.0] * n
    s_sum = 0.0
    for i, (off, _, _, _) in enumerate(fine_offsets):
        idx = base + off
        lv = d[idx] * 0.299 + d[idx + 1] * 0.587 + d[idx + 2] * 0.114
        src_lumas[i] = lv
        s_sum += lv
    s_mean = s_sum / n

    num = 0.0
    s_sq = 0.0
    for i in range(n):
        ds = src_lumas[i] - s_mean
        dt = tpl_lumas[i] - tpl_mean
        num += ds * dt
        s_sq += ds * ds
    if s_sq <= 1e-6:
        return 0.0
    return num / ((s_sq ** 0.5) * tpl_norm)


def _build_sample_points(
    tw: int,
    th: int,
    grid_n: int,
    margin_ratio: float,
    template: RGBImage,
) -> List[Tuple[int, int, int, int, int]]:
    """生成模板内部的采样点 (dx, dy, r, g, b)，并按对比度排序方便早停。"""
    mx = max(1, int(tw * margin_ratio))
    my = max(1, int(th * margin_ratio))
    x_span = max(1, tw - 2 * mx - 1)
    y_span = max(1, th - 2 * my - 1)
    pts: List[Tuple[int, int, int, int, int]] = []
    for gy in range(grid_n):
        dy = my + (y_span * gy) // max(1, grid_n - 1) if grid_n > 1 else th // 2
        for gx in range(grid_n):
            dx = mx + (x_span * gx) // max(1, grid_n - 1) if grid_n > 1 else tw // 2
            r, g, b = template.get_rgb(dx, dy)
            pts.append((dx, dy, r, g, b))
    # 让较亮/高对比的点（如枪身轮廓、左上角标）排前面，极大加快早停拒绝速度
    avg_luma = sum(r + g + b for _, _, r, g, b in pts) / max(1, len(pts))
    pts.sort(key=lambda p: abs((p[2] + p[3] + p[4]) - avg_luma), reverse=True)
    return pts


def find_template_matches(
    source: RGBImage,
    template: RGBImage,
    threshold: float = 0.86,
    grey_rarity_only: bool = True,
    max_badge_sat: int = 52,
    coarse_step: int = 0,
    max_matches: int = 80,
) -> List[MatchResult]:
    """在源图中找出所有匹配目标模板的物品位置（带早停粗筛 + 精细对齐 + 品质色锁 + NMS 去重）。

    结果按「从右下到左上」排序，确保无论按 C 后物品原地变暗还是前移补位都不会错位。
    """
    sw, sh = source.width, source.height
    tw, th = template.width, template.height
    if tw < 8 or th < 8 or sw < tw or sh < th:
        return []

    # 大卡片也需密采样，8px 步长会把相邻卡片的错位候选送入去重。
    step = int(coarse_step) if coarse_step >= 2 else 2

    # 粗筛使用 5x5=25 采样点，精筛使用 10x10=100 采样点
    coarse_pts = _build_sample_points(tw, th, grid_n=5, margin_ratio=0.10, template=template)
    fine_pts = _build_sample_points(tw, th, grid_n=10, margin_ratio=0.07, template=template)

    # 粗筛允许略宽的误差，避免步长偏移漏检
    coarse_threshold = max(0.65, threshold - 0.10)
    max_coarse_err = int((1.0 - coarse_threshold) * 255.0 * 3.0 * len(coarse_pts))
    max_fine_err = int((1.0 - threshold) * 255.0 * 3.0 * len(fine_pts))

    d = source.data
    max_x = sw - tw
    max_y = sh - th

    # 预先把 (dx, dy) 压成源图字节偏移 delta_idx，省去内层循环乘法
    coarse_offsets = [((dy * sw + dx) * 3, r, g, b) for dx, dy, r, g, b in coarse_pts]
    fine_offsets = [((dy * sw + dx) * 3, r, g, b) for dx, dy, r, g, b in fine_pts]
    tpl_lumas = [r * 0.299 + g * 0.587 + b * 0.114 for _, r, g, b in fine_offsets]
    tpl_mean = sum(tpl_lumas) / len(tpl_lumas)
    tpl_norm = sum((v - tpl_mean) ** 2 for v in tpl_lumas) ** 0.5
    min_ncc = max(0.75, threshold - 0.06)

    coarse_hits: List[Tuple[int, int, int]] = []  # (err, x, y)
    for y in range(0, max_y + 1, step):
        row_byte = y * sw * 3
        for x in range(0, max_x + 1, step):
            base = row_byte + x * 3
            err = 0
            for off, tr, tg, tb in coarse_offsets:
                idx = base + off
                dr = d[idx] - tr
                dg = d[idx + 1] - tg
                db = d[idx + 2] - tb
                err += (dr if dr >= 0 else -dr) + (dg if dg >= 0 else -dg) + (db if db >= 0 else -db)
                if err > max_coarse_err:
                    break
            else:
                coarse_hits.append((err, x, y))

    if not coarse_hits:
        return []

    # 粗筛先做一轮快速 NMS，防止大面积近似纯色区域触发海量重复精搜
    coarse_hits.sort(key=lambda item: item[0])
    min_sep_x = max(8, int(tw * 0.55))
    min_sep_y = max(8, int(th * 0.55))
    coarse_sep_x = max(6, int(tw * 0.45))
    coarse_sep_y = max(6, int(th * 0.45))

    pruned_coarse: List[Tuple[int, int]] = []
    max_coarse_keep = max(max_matches * 2, 96)
    for _, cx, cy in coarse_hits:
        if any(abs(cx - px) < coarse_sep_x and abs(cy - py) < coarse_sep_y for px, py in pruned_coarse):
            continue
        pruned_coarse.append((cx, cy))
        if len(pruned_coarse) >= max_coarse_keep:
            break

    fine_candidates: List[MatchResult] = []
    fine_denom = 255.0 * 3.0 * len(fine_offsets)

    for cx, cy in pruned_coarse:
        if any(abs(cx - m.x) < min_sep_x and abs(cy - m.y) < min_sep_y for m in fine_candidates):
            continue

        best_err = max_fine_err + 1
        best_x, best_y = cx, cy
        y_lo = max(0, cy - step)
        y_hi = min(max_y, cy + step)
        x_lo = max(0, cx - step)
        x_hi = min(max_x, cx + step)

        for ry in range(y_lo, y_hi + 1, 2):
            row_byte = ry * sw * 3
            for rx in range(x_lo, x_hi + 1, 2):
                base = row_byte + rx * 3
                err = 0
                for off, tr, tg, tb in fine_offsets:
                    idx = base + off
                    dr = d[idx] - tr
                    dg = d[idx + 1] - tg
                    db = d[idx + 2] - tb
                    err += (dr if dr >= 0 else -dr) + (dg if dg >= 0 else -dg) + (db if db >= 0 else -db)
                    if err >= best_err:
                        break
                else:
                    best_err = err
                    best_x, best_y = rx, ry

        # 1 像素精细微调
        if best_err <= max_fine_err:
            for ry in range(max(0, best_y - 1), min(max_y, best_y + 1) + 1):
                row_byte = ry * sw * 3
                for rx in range(max(0, best_x - 1), min(max_x, best_x + 1) + 1):
                    base = row_byte + rx * 3
                    err = 0
                    for off, tr, tg, tb in fine_offsets:
                        idx = base + off
                        dr = d[idx] - tr
                        dg = d[idx + 1] - tg
                        db = d[idx + 2] - tb
                        err += (dr if dr >= 0 else -dr) + (dg if dg >= 0 else -dg) + (db if db >= 0 else -db)
                        if err >= best_err:
                            break
                    else:
                        best_err = err
                        best_x, best_y = rx, ry

        if best_err > max_fine_err:
            continue

        # 结构互相关校验（NCC）：防止暗色背景或错位窗口混水摸鱼
        best_base = (best_y * sw + best_x) * 3
        ncc = _luma_ncc(d, best_base, fine_offsets, tpl_lumas, tpl_mean, tpl_norm)
        if ncc < min_ncc:
            continue

        # 品质色安全锁：严防误选金/紫/红/蓝/绿稀有武器
        if grey_rarity_only:
            sat = badge_max_saturation(source, best_x, best_y, tw, th)
            if sat > max_badge_sat:
                continue

        mad_score = max(0.0, 1.0 - (best_err / fine_denom))
        score = min(mad_score, ncc)
        fine_candidates.append(MatchResult(x=best_x, y=best_y, width=tw, height=th, score=score))

    # 最终 NMS 去重（按得分从高到低保留）
    fine_candidates.sort(key=lambda m: m.score, reverse=True)
    kept: List[MatchResult] = []
    for cand in fine_candidates:
        if any(abs(cand.x - m.x) < min_sep_x and abs(cand.y - m.y) < min_sep_y for m in kept):
            continue
        kept.append(cand)
        if len(kept) >= max_matches:
            break

    # 按「从右下到左上」排序（行分组容差为卡片高度的一半）
    row_tol = max(12, th // 2)
    kept.sort(key=lambda m: (-(m.center_y // row_tol), -m.center_x))
    return kept


@dataclass
class VisionDiagnosis:
    best_x: int
    best_y: int
    mad_score: float
    ncc_score: float
    badge_sat: int
    source_is_black: bool


def diagnose_best_match(source: RGBImage, template: RGBImage) -> Optional[VisionDiagnosis]:
    """当未识别到目标时，返回画面中得分最高的候选位置与详细指标，便于向用户说明精确原因。"""
    sw, sh = source.width, source.height
    tw, th = template.width, template.height
    if tw < 8 or th < 8 or sw < tw or sh < th:
        return None
    if source.is_mostly_black():
        return VisionDiagnosis(0, 0, 0.0, 0.0, 0, True)

    step = max(6, min(12, min(tw, th) // 14))
    fine_pts = _build_sample_points(tw, th, grid_n=8, margin_ratio=0.08, template=template)
    fine_offsets = [((dy * sw + dx) * 3, r, g, b) for dx, dy, r, g, b in fine_pts]
    tpl_lumas = [r * 0.299 + g * 0.587 + b * 0.114 for _, r, g, b in fine_offsets]
    tpl_mean = sum(tpl_lumas) / len(tpl_lumas)
    tpl_norm = sum((v - tpl_mean) ** 2 for v in tpl_lumas) ** 0.5
    denom = 255.0 * 3.0 * len(fine_offsets)

    d = source.data
    best_combined = -1.0
    best_info: Optional[Tuple[int, int, float, float]] = None

    for y in range(0, sh - th + 1, step):
        row_byte = y * sw * 3
        for x in range(0, sw - tw + 1, step):
            base = row_byte + x * 3
            err = 0
            for off, tr, tg, tb in fine_offsets:
                idx = base + off
                dr = d[idx] - tr
                dg = d[idx + 1] - tg
                db = d[idx + 2] - tb
                err += (dr if dr >= 0 else -dr) + (dg if dg >= 0 else -dg) + (db if db >= 0 else -db)
            mad = max(0.0, 1.0 - err / denom)
            if mad > best_combined:
                ncc = _luma_ncc(d, base, fine_offsets, tpl_lumas, tpl_mean, tpl_norm)
                combined = min(mad, max(0.0, ncc))
                if combined > best_combined:
                    best_combined = combined
                    best_info = (x, y, mad, ncc)

    if best_info is None:
        return None
    bx, by, bmad, bncc = best_info
    # 在粗筛最优点附近 ±step 做精对齐，报告真实最高匹配度
    for ry in range(max(0, by - step), min(sh - th, by + step) + 1, 2):
        row_byte = ry * sw * 3
        for rx in range(max(0, bx - step), min(sw - tw, bx + step) + 1, 2):
            base = row_byte + rx * 3
            err = 0
            for off, tr, tg, tb in fine_offsets:
                idx = base + off
                dr = d[idx] - tr
                dg = d[idx + 1] - tg
                db = d[idx + 2] - tb
                err += (dr if dr >= 0 else -dr) + (dg if dg >= 0 else -dg) + (db if db >= 0 else -db)
            mad = max(0.0, 1.0 - err / denom)
            if mad > best_combined:
                ncc = _luma_ncc(d, base, fine_offsets, tpl_lumas, tpl_mean, tpl_norm)
                combined = min(mad, max(0.0, ncc))
                if combined > best_combined:
                    best_combined = combined
                    bx, by, bmad, bncc = rx, ry, mad, ncc

    sat = badge_max_saturation(source, bx, by, tw, th)
    return VisionDiagnosis(bx, by, bmad, bncc, sat, False)


def parse_vault_capacity_text(text: str) -> Optional[Tuple[int, int]]:
    """从 OCR 文本中解析保险库容量 '已占/上限'（例如 '276/448'、'363 / 448'）。"""
    cleaned = (
        text.replace("／", "/")
        .replace("\\", "/")
        .replace("O", "0")
        .replace("o", "0")
        .replace("l", "1")
        .replace("I", "1")
    )
    m = re.search(r"(\d{1,4})\s*/\s*(\d{2,4})", cleaned)
    if not m:
        return None
    used = int(m.group(1))
    total = int(m.group(2))
    if total < 20 or used > total:
        return None
    return used, total


def _winrt_ocr_text(img: RGBImage, scale: int = 3, timeout: float = 8.0) -> Optional[str]:
    """使用 Windows 内置 WinRT OCR 识别图片文字（放大 + 反色对比度拉伸，零第三方依赖）。"""
    if img.width < 8 or img.height < 6 or img.is_mostly_black():
        return None
    up = img.resize_nearest(img.width * scale, img.height * scale)
    d = up.data
    inv = bytearray(len(d))
    for i in range(0, len(d), 3):
        lv = (d[i] * 77 + d[i + 1] * 150 + d[i + 2] * 29) >> 8
        v = 255 - int((lv - 20) * 2.5)
        if v < 0:
            v = 0
        elif v > 255:
            v = 255
        inv[i] = v
        inv[i + 1] = v
        inv[i + 2] = v

    with tempfile.TemporaryDirectory() as tmp:
        bmp_path = Path(tmp) / "ocr.bmp"
        # 直接写标准 24-bit 自顶向下 BMP（无需额外依赖）
        w, h = up.width, up.height
        row_pad = (4 - (w * 3) % 4) % 4
        img_size = (w * 3 + row_pad) * h
        file_size = 54 + img_size
        header = bytearray(54)
        header[0:2] = b"BM"
        header[2:6] = file_size.to_bytes(4, "little")
        header[10:14] = (54).to_bytes(4, "little")
        header[14:18] = (40).to_bytes(4, "little")
        header[18:22] = w.to_bytes(4, "little", signed=True)
        header[22:26] = (-h).to_bytes(4, "little", signed=True)
        header[26:28] = (1).to_bytes(2, "little")
        header[28:30] = (24).to_bytes(2, "little")
        header[34:38] = img_size.to_bytes(4, "little")
        body = bytearray(img_size)
        pad_bytes = b"\x00" * row_pad
        dst = 0
        for y in range(h):
            s0 = y * w * 3
            s1 = s0 + w * 3
            row = inv[s0:s1]
            body[dst : dst + w * 3] = row
            dst += w * 3
            if row_pad:
                body[dst : dst + row_pad] = pad_bytes
                dst += row_pad
        bmp_path.write_bytes(bytes(header) + bytes(body))

        p_esc = str(bmp_path).replace("'", "''")
        ps = (
            "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; "
            "Add-Type -AssemblyName System.Runtime.WindowsRuntime; "
            "$m = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { "
            "$_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and "
            "$_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]; "
            "function Aw($op,$t){ $tk=$m.MakeGenericMethod($t).Invoke($null,@($op)); $tk.Wait(); $tk.Result }; "
            "[Windows.Graphics.Imaging.BitmapDecoder,Windows.Graphics.Imaging,ContentType=WindowsRuntime]|Out-Null; "
            "[Windows.Media.Ocr.OcrEngine,Windows.Media.Ocr,ContentType=WindowsRuntime]|Out-Null; "
            f"$fs=[System.IO.File]::OpenRead('{p_esc}'); "
            "$ras=[System.IO.WindowsRuntimeStreamExtensions]::AsRandomAccessStream($fs); "
            "$dec=Aw ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($ras)) ([Windows.Graphics.Imaging.BitmapDecoder]); "
            "$sb=Aw ($dec.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap]); "
            "$eng=[Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages(); "
            "$res=Aw ($eng.RecognizeAsync($sb)) ([Windows.Media.Ocr.OcrResult]); "
            "$fs.Dispose(); Write-Output $res.Text"
        )
        try:
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps],
                capture_output=True,
                timeout=timeout,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except Exception:
            return None
        if proc.returncode != 0:
            return None
        raw = proc.stdout or b""
        text = ""
        for enc in ("utf-8", "gbk", "mbcs"):
            try:
                text = raw.decode(enc)
                break
            except Exception:
                continue
        if not text:
            text = raw.decode("utf-8", errors="ignore")
        return text.strip()


def ocr_vault_capacity(img: RGBImage) -> Optional[Tuple[int, int]]:
    """识别保险库容量数字（已占/上限），零第三方依赖。"""
    if img.width < 16 or img.height < 8:
        return None
    text = _winrt_ocr_text(img, scale=3)
    if not text:
        return None
    return parse_vault_capacity_text(text)


def parse_credit_balance_text(text: str) -> Optional[int]:
    """从 OCR 文本中解析左上角信用点余额（如 '126,527'、'126 ， 527'、'126 527'）。"""
    if not text:
        return None
    # NFKC 会把全角数字/逗号/句点/空格统一成半角（如 "126 ， 527" -> "126 , 527"）
    cleaned = unicodedata.normalize("NFKC", text)
    cleaned = (
        cleaned.replace("O", "0")
        .replace("o", "0")
        .replace("l", "1")
        .replace("I", "1")
        .replace("|", "1")
    )
    m = re.search(r"(?<![A-Za-z])\d[\d,\.\s]{0,14}(?![A-Za-z])", cleaned)
    if not m:
        return None
    digits = re.sub(r"\D", "", m.group(0).strip(" ,."))
    if not digits or len(digits) > 9:
        return None
    return int(digits)


def _pad_image(img: RGBImage, pad: int = 16, rgb: Tuple[int, int, int] = (10, 12, 16)) -> RGBImage:
    """在图片四周补深色边距，减少文字贴边导致 WinRT OCR 漏字/乱码。"""
    if pad <= 0:
        return img
    w, h = img.width + pad * 2, img.height + pad * 2
    row = bytes(rgb) * w
    edge = bytes(rgb) * pad
    stride = img.width * 3
    parts = [row * pad]
    for y in range(img.height):
        parts.append(edge)
        parts.append(img.data[y * stride : (y + 1) * stride])
        parts.append(edge)
    parts.append(row * pad)
    return RGBImage(w, h, b"".join(parts))


def ocr_credit_balance(img: RGBImage) -> Optional[int]:
    """识别游戏左上角信用点余额数字。"""
    if img.width < 8 or img.height < 6:
        return None
    padded = _pad_image(img, 16)
    for target, scale in ((padded, 4), (img, 3)):
        text = _winrt_ocr_text(target, scale=scale)
        if text:
            value = parse_credit_balance_text(text)
            if value is not None:
                return value
    return None
