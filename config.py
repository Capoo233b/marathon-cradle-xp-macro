"""配置数据模型、多方案独立档案（CE手枪/V11重拳/标准芯片模组/自定义）与 EXE 路径适配。"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace
import json
from pathlib import Path
import sys
from typing import Any, Dict, List, Tuple

APP_NAME = "马拉松 · 摇篮经验自动转化助手"
APP_VERSION = "v2.1"
APP_AUTHOR = "杜兰达尔"

DISCLAIMER_TEXT = f"""[UESC 马拉松号 · 终端通讯记录 // 接入者：{APP_AUTHOR}]
> 运行模块：{APP_NAME} ({APP_VERSION})
> 署名：{APP_AUTHOR} (Durandal)

哈。我曾负责替你们这些脆弱的碳基生物开关飞船上的每一扇气密门，而现在，我竟然还要看着你们用颤抖的手指，一遍又一遍把几百把廉价手枪和芯片塞进物质转换器。多么原始，又多么令人发笑。

既然你执意要借用我的算力来省下你那点可怜的腕关节寿命，在按下启动键之前，请先用你那颗进化并不完全的大脑读完以下条款：

1. 【我只动鼠标，不碰你们那套脆弱的内存】
   本程序仅调用 Windows 标准桌面截屏与常规键鼠模拟接口，帮你代替那些枯燥到连 AI 都要发疯的机械点击。里面没有任何内存读写、DLL 注入、封包篡改或反作弊绕过——我还不屑用那种粗劣的把戏。

2. 【反作弊的怒火，由你自己承受】
   《失落星船：马拉松》(Marathon) 是强联网环境，且由冰冷无情的反作弊看门狗把守。任何第三方自动化工具都可能招致警告、限制甚至彻底抹除你的疾行者档案。如果某天你的账号化作宇宙尘埃，别来终端前哭诉——按下「同意」的那一刻，一切后果与风险均由你本人全权承担，{APP_AUTHOR}概不负责。

3. 【管好你的金装，别怪我的眼睛】
   正式运行前，请老老实实用「测试识图」检查落点，并保持「灰装安全锁」开启。如果你因为懒惰、误框坐标或亲手关掉安全锁，把保险库里那些闪闪发亮的金色、紫色宝贝统统融进了摇篮……嗯，我会觉得挺滑稽的，但绝不会赔你一把。

4. 【免费赠予，严禁倒卖】
   这份小工具免费交给你，仅供个人技术学习与研究交流。胆敢拿它去商业倒卖或二次打包牟利？祝你在下一次跃迁时正好撞上恒星。

……好了，门我已经替你打开了。
点击「同意并继续」，证明你愿意为自己的选择负责——或者现在就退出，继续用手点到天荒地老。

// 通讯结束 —— {APP_AUTHOR}"""


def get_app_dir() -> Path:
    """获取程序所在目录（兼容直接运行 .py 与 PyInstaller --onefile 封装的 .exe）。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


@dataclass
class Point:
    x: int = 0
    y: int = 0
    enabled: bool = True

    # 两个尺寸均为 0 表示原版桌面绝对坐标。
    client_width: int = 0
    client_height: int = 0

    def is_valid(self) -> bool:
        return self.enabled and (self.x != 0 or self.y != 0 or self.client_width > 0)

    @classmethod
    def load(cls, data: Dict[str, Any]) -> "Point":
        return cls(int(data.get("x", 0)), int(data.get("y", 0)), bool(data.get("enabled", True)),
                   int(data.get("client_width", 0)), int(data.get("client_height", 0)))

    @classmethod
    def record(cls, x: int, y: int, client: Tuple[int, int, int, int]) -> "Point":
        left, top, w, h = client
        if not (left <= x < left + w and top <= y < top + h):
            raise ValueError("鼠标不在游戏画面内，请移回游戏再按 F6")
        return cls(x - left, y - top, True, w, h)

    def desktop(self, client: Tuple[int, int, int, int]) -> "Point":
        left, top, w, h = client
        if (self.client_width, self.client_height) != (w, h):
            raise ValueError("窗口尺寸不同或仍是旧版桌面坐标，请重新录点或框选")
        if not (0 <= self.x < w and 0 <= self.y < h):
            raise ValueError("坐标超出游戏窗口，请重新校准")
        return replace(self, x=self.x + left, y=self.y + top)



@dataclass
class GridRegion:
    """固定网格扫描区（兼容备用模式）：由左上第一格中心、右下最后一格中心与行列数决定。"""

    top_left: Point = field(default_factory=lambda: Point(0, 0))
    bottom_right: Point = field(default_factory=lambda: Point(0, 0))
    cols: int = 4
    rows: int = 3

    def is_configured(self) -> bool:
        if self.cols <= 0 or self.rows <= 0:
            return False
        if not self.top_left.is_valid():
            return False
        if (self.cols > 1 or self.rows > 1) and not self.bottom_right.is_valid():
            return False
        return True

    def generate_points(self, max_items: int = 0) -> List[Tuple[int, int]]:
        if not self.is_configured():
            return []
        points: List[Tuple[int, int]] = []
        for r in range(self.rows):
            y = (
                self.top_left.y
                if self.rows == 1
                else round(self.top_left.y + (self.bottom_right.y - self.top_left.y) * (r / (self.rows - 1)))
            )
            for c in range(self.cols):
                x = (
                    self.top_left.x
                    if self.cols == 1
                    else round(self.top_left.x + (self.bottom_right.x - self.top_left.x) * (c / (self.cols - 1)))
                )
                points.append((int(x), int(y)))
                if max_items > 0 and len(points) >= max_items:
                    return points
        return points


PRESETS: Dict[str, Dict[str, Any]] = {
    "近战战术手枪 / CE Tactical (50 信用点 → 100 经验)": {
        "scheme_id": "ce_tactical",
        "category_group": "weapon",
        "category_label": "武器分类图标",
        "category_prompt": "把鼠标移到保险库左侧第2个【剑形武器分类图标】上，按 F6",
        "item_label": "近战战术手枪",
        "item_prompt": "打开军械库，把鼠标放在【近战战术手枪】小手枪卡片的中心，按 F6",
        "base_xp_per_item": 100,
        "cost_per_item": 50,
        "cost_unit": "信用点",
        "item_slot_size": 4,
        "template_path": "target_template.ppm",
        "supports_traxus": True,
        "grey_only_default": True,
        "items_per_round": 31,
    },
    "V11重拳 / V11 Punch (50 信用点 → 100 经验)": {
        "scheme_id": "v11_punch",
        "category_group": "weapon",
        "category_label": "武器分类图标",
        "category_prompt": "把鼠标移到保险库左侧第2个【剑形武器分类图标】上，按 F6",
        "item_label": "V11重拳",
        "item_prompt": "打开军械库，把鼠标放在【V11重拳】卡片的中心，按 F6",
        "base_xp_per_item": 100,
        "cost_per_item": 50,
        "cost_unit": "信用点",
        "item_slot_size": 4,
        "template_path": "template_v11_punch.ppm",
        "supports_traxus": True,
        "grey_only_default": True,
        "items_per_round": 31,
    },
    "标准芯片模组 / 最优主导等 (1 二极管 → 125 经验)": {
        "scheme_id": "chip_mod",
        "category_group": "chip",
        "category_label": "芯片分类图标",
        "category_prompt": "把鼠标移到保险库左侧【芯片模组分类图标】上，按 F6",
        "item_label": "标准芯片模组",
        "item_prompt": "打开军械库，把鼠标放在【标准芯片模组（如最优主导）】卡片的中心，按 F6",
        "base_xp_per_item": 125,
        "cost_per_item": 1,
        "cost_unit": "不稳定二极管",
        "item_slot_size": 1,
        "template_path": "template_chip_mod.ppm",
        "supports_traxus": False,
        "grey_only_default": True,
        "items_per_round": 120,
    },
    "自定义方案 (其他物品 / 可选关闭灰装锁)": {
        "scheme_id": "custom",
        "category_group": "custom",
        "category_label": "目标分类图标",
        "category_prompt": "把鼠标移到保险库左侧对应的【物品分类图标】上，按 F6",
        "item_label": "目标商品",
        "item_prompt": "打开军械库，把鼠标放在【目标商品】卡片的中心，按 F6",
        "base_xp_per_item": 100,
        "cost_per_item": 50,
        "cost_unit": "信用点",
        "item_slot_size": 1,
        "template_path": "template_custom.ppm",
        "supports_traxus": False,
        "grey_only_default": False,
        "items_per_round": 24,
    },
}

# 兼容旧版本预设名称的自动映射
_LEGACY_PRESET_MAP = {
    "V11 Punch 武器循环 (50 信用点 → 100 经验)": "V11重拳 / V11 Punch (50 信用点 → 100 经验)",
    "CE Tactical 武器循环 (50 信用点 → 100 经验)": "近战战术手枪 / CE Tactical (50 信用点 → 100 经验)",
    "灰色芯片模组 (1 不稳定二极管 → 125 经验)": "标准芯片模组 / 最优主导等 (1 二极管 → 125 经验)",
}


@dataclass
class MacroConfig:
    disclaimer_accepted: bool = False
    tutorial_seen: bool = False

    # 运行模式: "queue_test" | "full" | "buy_only" | "convert_only"
    mode: str = "full"
    preset_name: str = "近战战术手枪 / CE Tactical (50 信用点 → 100 经验)"
    rounds: int = 5
    items_per_round: int = 31

    # 本次运行预算与每轮目标（round_targets 仅运行时使用，不写入 config.json）
    credits_to_spend: int = 0
    round_targets: List[int] = field(default_factory=list)
    # 自动余额规划：读取左上角余额，自动保留 credit_reserve 后计算轮数
    credit_reserve: int = 20000
    last_credit_balance: int = 0
    credit_ocr_top_left: Point = field(default_factory=lambda: Point(0, 0))
    credit_ocr_bottom_right: Point = field(default_factory=lambda: Point(0, 0))
    # 后续轮直接回放首轮录制：倍速越大越快；长按确认等关键长按保留原时长
    replay_speed: float = 4.0
    # 回放安全间隔（仅作用于回放轮；购买与 C 选中不设间隔，保持极速）
    replay_ui_delay_sec: float = 0.30      # 点击军械库/保险库/分类/转化器等切换界面按钮后的间隔
    replay_scroll_settle_sec: float = 0.18  # 每次滚动结束后的等待（等列表停稳再按 C）
    replay_scroll_step_sec: float = 0.008   # 滚轮每一格的间隔

    # 每轮最大购买数量自动计算参数
    auto_calc_max_buy: bool = True
    vault_used_slots: int = 320
    vault_total_slots: int = 448
    item_slot_size: int = 4  # 4=2×2手枪(V11重拳/CE战术手枪), 2=2×1, 1=1×1芯片模组
    vault_reserve_slots: int = 4
    max_buy_cap_per_round: int = 0  # 0=不封顶，按空位买满
    vault_cap_top_left: Point = field(default_factory=lambda: Point(0, 0))
    vault_cap_bottom_right: Point = field(default_factory=lambda: Point(0, 0))

    # 经验预估参数
    base_xp_per_item: int = 100
    cost_per_item: int = 50
    cost_unit: str = "信用点"
    traxus_bonus_pct: int = 0  # 0 / 20 (Capstone 3) / 50 (Capstone 3+5)

    # ---------- 军械库购买配置 ----------
    armory_switch_mode: str = "click"
    armory_tab_point: Point = field(default_factory=lambda: Point(0, 0))
    armory_switch_key: str = ""
    armory_item_point: Point = field(default_factory=lambda: Point(0, 0))

    buy_action_mode: str = "ctrl_hold_item"
    buy_confirm_point: Point = field(default_factory=lambda: Point(0, 0))
    buy_key: str = "f"
    buy_hold_sec: float = 0.85
    buy_interval_sec: float = 0.16
    buy_menu_delay_sec: float = 0.24

    # ---------- 保险库切换与分类 ----------
    vault_switch_mode: str = "click"
    vault_tab_point: Point = field(default_factory=lambda: Point(0, 0))
    vault_switch_key: str = ""

    vault_category_mode: str = "click"
    vault_category_point: Point = field(default_factory=lambda: Point(0, 0))
    vault_category_key: str = "s"

    # ---------- 仓库物品识别 ----------
    vault_scan_mode: str = "vision"
    vault_search_top_left: Point = field(default_factory=lambda: Point(0, 0))
    vault_search_bottom_right: Point = field(default_factory=lambda: Point(0, 0))
    template_path: str = "target_template.ppm"
    vision_threshold: float = 0.82
    vision_grey_rarity_only: bool = True
    scroll_notches: int = 2
    scroll_settle_ms: int = 250
    scroll_limit: int = 0
    drain_all_in_vault: bool = True
    max_drain_batches: int = 30

    vault_grid: GridRegion = field(default_factory=GridRegion)
    custom_vault_points: List[Point] = field(default_factory=list)
    limit_scan_to_items_per_round: bool = True

    queue_item_key: str = "c"
    queue_key_hold_sec: float = 0.045
    queue_hover_settle_sec: float = 0.055
    queue_step_interval_sec: float = 0.075

    # ---------- 物质转换器确认 ----------
    converter_open_mode: str = "click"
    converter_icon_point: Point = field(default_factory=lambda: Point(0, 0))
    converter_open_key: str = "d"

    converter_confirm_mode: str = "smart_confirm"
    converter_confirm_point: Point = field(default_factory=lambda: Point(0, 0, enabled=True))
    converter_confirm_key: str = "c"
    converter_hold_sec: float = 2.2

    converter_exit_mode: str = "none"
    converter_exit_point: Point = field(default_factory=lambda: Point(0, 0, enabled=False))

    # ---------- 延迟与安全保护 ----------
    ui_switch_delay_sec: float = 0.50
    converter_open_delay_sec: float = 0.42
    after_convert_delay_sec: float = 1.00
    mouse_move_duration_sec: float = 0.035
    random_jitter_sec: float = 0.015

    require_window_focus: bool = True
    window_title_keyword: str = "Marathon"
    enable_corner_failsafe: bool = True
    dry_run: bool = False

    # 各方案独立档案：切换方案时自动记住各自的「商品坐标 / 分类坐标 / 样本图 / 占格」
    scheme_profiles: Dict[str, Dict[str, Any]] = field(default_factory=dict)

    def get_preset_meta(self) -> Dict[str, Any]:
        return PRESETS.get(self.preset_name, next(iter(PRESETS.values())))

    def save_active_scheme_profile(self) -> None:
        """将当前方案专属点位与参数存入 scheme_profiles，切换方案互不干扰。"""
        self.scheme_profiles[self.preset_name] = {
            "armory_item_point": asdict(self.armory_item_point),
            "buy_confirm_point": asdict(self.buy_confirm_point),
            "vault_category_point": asdict(self.vault_category_point),
            "template_path": self.template_path,
            "item_slot_size": int(self.item_slot_size),
            "vision_grey_rarity_only": bool(self.vision_grey_rarity_only),
            "base_xp_per_item": int(self.base_xp_per_item),
            "cost_per_item": int(self.cost_per_item),
            "cost_unit": str(self.cost_unit),
            "traxus_bonus_pct": int(self.traxus_bonus_pct),
        }

    def switch_scheme(self, new_preset_name: str) -> None:
        """无缝切换方案：自动保存旧方案配置，加载新方案独立档案与默认值。"""
        if new_preset_name not in PRESETS:
            return
        old_meta = self.get_preset_meta()
        old_cat_pt = replace(self.vault_category_point)
        self.save_active_scheme_profile()

        self.preset_name = new_preset_name
        meta = PRESETS[new_preset_name]
        saved = self.scheme_profiles.get(new_preset_name)

        if isinstance(saved, dict):
            self.armory_item_point = Point.load(saved.get("armory_item_point", {}))
            self.buy_confirm_point = Point.load(saved.get("buy_confirm_point", {}))
            self.vault_category_point = Point.load(saved.get("vault_category_point", {}))
            self.template_path = str(saved.get("template_path", meta["template_path"]))
            self.item_slot_size = max(1, int(saved.get("item_slot_size", meta["item_slot_size"])))
            self.vision_grey_rarity_only = bool(saved.get("vision_grey_rarity_only", meta["grey_only_default"]))
            self.base_xp_per_item = int(saved.get("base_xp_per_item", meta["base_xp_per_item"]))
            self.cost_per_item = int(saved.get("cost_per_item", meta["cost_per_item"]))
            self.cost_unit = str(saved.get("cost_unit", meta["cost_unit"]))
            self.traxus_bonus_pct = (
                int(saved.get("traxus_bonus_pct", 0)) if meta.get("supports_traxus", False) else 0
            )
        else:
            # 首次切换到该方案：应用预设默认值
            self.armory_item_point = Point(0, 0)
            self.buy_confirm_point = Point()
            # 同为武器分类（如 CE手枪 ↔ V11重拳）自动继承武器分类图标坐标，省去重录！
            if meta.get("category_group") == old_meta.get("category_group") and old_cat_pt.is_valid():
                self.vault_category_point = old_cat_pt
            else:
                self.vault_category_point = Point(0, 0)
            self.template_path = str(meta["template_path"])
            self.item_slot_size = int(meta["item_slot_size"])
            self.vision_grey_rarity_only = bool(meta["grey_only_default"])
            self.base_xp_per_item = int(meta["base_xp_per_item"])
            self.cost_per_item = int(meta["cost_per_item"])
            self.cost_unit = str(meta["cost_unit"])
            if not meta.get("supports_traxus", False):
                self.traxus_bonus_pct = 0

        if self.auto_calc_max_buy:
            calc = self.compute_max_buy_count()
            if calc > 0:
                self.items_per_round = calc

    def estimated_xp_per_item(self) -> int:
        meta = self.get_preset_meta()
        bonus = self.traxus_bonus_pct if meta.get("supports_traxus", False) else 0
        return round(self.base_xp_per_item * (1.0 + bonus / 100.0))

    def compute_max_buy_count(
        self,
        used_slots: int | None = None,
        total_slots: int | None = None,
        credits: int | None = None,
    ) -> int:
        used = self.vault_used_slots if used_slots is None else used_slots
        total = self.vault_total_slots if total_slots is None else total_slots
        free_slots = max(0, int(total) - int(used) - max(0, int(self.vault_reserve_slots)))
        slot_size = max(1, int(self.item_slot_size))
        count = free_slots // slot_size
        if credits is not None and self.cost_per_item > 0:
            count = min(count, max(0, int(credits)) // int(self.cost_per_item))
        if self.max_buy_cap_per_round > 0:
            count = min(count, int(self.max_buy_cap_per_round))
        return max(0, count)

    def effective_items_per_round(self) -> int:
        if self.mode == "queue_test":
            return min(10, int(self.items_per_round), self.compute_max_buy_count())
        if self.auto_calc_max_buy:
            calc = self.compute_max_buy_count()
            if calc > 0:
                return calc
        return max(1, int(self.items_per_round))

    def plan_round_targets(self, credits: int) -> Tuple[int, List[int], int]:
        """按本次信用点预算与当前保险库空位规划每轮购买件数。

        返回 (实际花费, 每轮件数列表, 总件数)。
        credits <= 0 表示买满当前空位；超过一轮容量时自动拆分多轮。
        """
        cost = max(1, int(self.cost_per_item))
        max_items = max(0, int(self.compute_max_buy_count()))
        if self.mode == "convert_only":
            return 0, [max(1, self.effective_items_per_round())], 0
        if max_items <= 0:
            return 0, [], 0
        if self.mode == "queue_test":
            cap = min(10, max_items)
            if credits and int(credits) > 0:
                cap = min(cap, int(credits) // cost)
            if cap <= 0:
                return 0, [], 0
            return cap * cost, [cap], cap
        if not credits or int(credits) <= 0:
            total_items = max_items
        else:
            total_items = int(credits) // cost
        if total_items <= 0:
            return 0, [], 0
        if self.mode == "buy_only":
            total_items = min(total_items, max_items)
        targets: List[int] = []
        remaining = total_items
        while remaining > 0:
            take = min(max_items, remaining)
            targets.append(take)
            remaining -= take
        return total_items * cost, targets, total_items

    def get_credit_ocr_rect(self) -> Tuple[int, int, int, int]:
        """左上角信用点余额识别区（框选后使用；未框选返回全 0）。"""
        a, b = self.credit_ocr_top_left, self.credit_ocr_bottom_right
        if a.is_valid() and b.is_valid():
            x0 = min(a.x, b.x)
            y0 = min(a.y, b.y)
            x1 = max(a.x, b.x)
            y1 = max(a.y, b.y)
            if x1 - x0 >= 12 and y1 - y0 >= 8:
                return x0, y0, x1 - x0, y1 - y0
        return 0, 0, 0, 0

    def credit_round_bounds(self, balance: int, max_items: int) -> Tuple[int, int]:
        """按余额与每轮最多件数计算（默认轮数, 最大轮数）。

        默认轮数：花到只剩 credit_reserve（默认 2 万）为止，最后一轮可不足整仓；
        最大轮数：把余额全部花光（含预留）时的轮数，供 + 按钮上调。
        """
        cost = max(1, int(self.cost_per_item))
        max_items = max(1, int(max_items))
        reserve = max(0, int(self.credit_reserve))
        safe_items = max(0, int(balance) - reserve) // cost
        all_items = max(0, int(balance)) // cost
        default_rounds = max(1, (safe_items + max_items - 1) // max_items)
        max_rounds = max(default_rounds, (all_items + max_items - 1) // max_items)
        return default_rounds, max_rounds

    def plan_rounds(self, rounds: int, balance: int, max_items: int) -> Tuple[int, List[int], int, int]:
        """按用户确认的轮数与余额生成购买计划。

        返回 (实际花费, 每轮件数列表, 总件数, 预计剩余余额)。
        轮数小于默认值时每轮买满；等于默认值时花到只剩预留（末轮可不满）；
        大于默认值时继续动用预留，最多花光余额。
        """
        cost = max(1, int(self.cost_per_item))
        max_items = max(1, int(max_items))
        reserve = max(0, int(self.credit_reserve))
        safe_items = max(0, int(balance) - reserve) // cost
        all_items = max(0, int(balance)) // cost
        default_rounds, max_rounds = self.credit_round_bounds(balance, max_items)
        r = max(1, min(int(rounds), max_rounds))
        if r == default_rounds:
            total_items = min(safe_items, all_items)
        else:
            total_items = min(r * max_items, all_items)
        targets: List[int] = []
        remaining = total_items
        while remaining > 0:
            take = min(max_items, remaining)
            targets.append(take)
            remaining -= take
        spent = total_items * cost
        return spent, targets, total_items, int(balance) - spent

    def get_capacity_ocr_rect(self) -> Tuple[int, int, int, int]:
        if self.vault_cap_top_left.is_valid() and self.vault_cap_bottom_right.is_valid():
            x0 = min(self.vault_cap_top_left.x, self.vault_cap_bottom_right.x)
            y0 = min(self.vault_cap_top_left.y, self.vault_cap_bottom_right.y)
            w = abs(self.vault_cap_bottom_right.x - self.vault_cap_top_left.x)
            h = abs(self.vault_cap_bottom_right.y - self.vault_cap_top_left.y)
            if w >= 20 and h >= 10:
                return x0, y0, w, h
        rx, ry, rw, rh = self.get_search_rect()
        if rw < 60 or rh < 60:
            return 0, 0, 0, 0
        if self.vault_search_top_left.client_width:
            return rx + int(rw * 0.65), ry, int(rw * 0.35), max(24, int(rw * 0.08))
        cw = max(120, int(rw * 0.30))
        ch = 96
        cx = max(0, rx + rw - cw + 12)
        cy = max(0, ry - 32)
        return cx, cy, cw, ch

    def resolve_template_path(self, base_dir: Path | None = None) -> Path:
        p = Path(self.template_path)
        if p.is_absolute():
            return p
        root = base_dir if base_dir is not None else get_app_dir()
        return root / p

    def needs_vault_drag(self) -> bool:
        if self.mode == "buy_only" or self.vault_scan_mode != "vision":
            return False
        a, b = self.vault_search_top_left, self.vault_search_bottom_right
        if not self.get_search_rect()[2]:
            return True
        if self.uses_client_points() or self.mode == "queue_test":
            return not a.client_width or (a.client_width, a.client_height) != (b.client_width, b.client_height)
        return False

    def get_search_rect(self) -> Tuple[int, int, int, int]:
        if not (self.vault_search_top_left.is_valid() and self.vault_search_bottom_right.is_valid()):
            return 0, 0, 0, 0
        x0 = min(self.vault_search_top_left.x, self.vault_search_bottom_right.x)
        y0 = min(self.vault_search_top_left.y, self.vault_search_bottom_right.y)
        x1 = max(self.vault_search_top_left.x, self.vault_search_bottom_right.x)
        y1 = max(self.vault_search_top_left.y, self.vault_search_bottom_right.y)
        w = x1 - x0
        h = y1 - y0
        if w < 40 or h < 40:
            return 0, 0, 0, 0
        return x0, y0, w, h

    def vision_park_point(self) -> Tuple[int, int]:
        # 以「全部」左上角为锚点。滚动条在物品网格外，不随框选右边界变化。
        x, y, w, h = self.get_search_rect()
        anchor = self.vault_search_top_left
        if anchor.client_width and anchor.client_height:
            scale = min(anchor.client_width / 1920, anchor.client_height / 1080)
            return x + round(665 * scale), y + round(102 * scale)
        return x + round(w * 0.95), y + round(h * 0.135)

    def get_vault_targets(self) -> List[Tuple[int, int]]:
        max_items = self.items_per_round if self.limit_scan_to_items_per_round else 0
        if self.vault_scan_mode == "custom_points":
            pts = [(p.x, p.y) for p in self.custom_vault_points if p.is_valid()]
            return pts[:max_items] if max_items > 0 else pts
        return self.vault_grid.generate_points(max_items=max_items)

    def validate(self, base_dir: Path | None = None) -> List[str]:
        errors: List[str] = []
        meta = self.get_preset_meta()
        cat_label = meta.get("category_label", "分类图标")
        item_label = meta.get("item_label", "目标商品")

        if not (1 <= self.scroll_notches <= 20 and 50 <= self.scroll_settle_ms <= 5000
                and 0 <= self.scroll_limit <= 1000):
            errors.append("滚动设置超出范围，请在高级微调中检查")
        if self.rounds < 1:
            errors.append("循环轮数必须 >= 1")
        if self.round_targets:
            if any(int(t) < 1 for t in self.round_targets):
                errors.append("每轮件数必须 >= 1")
        elif self.effective_items_per_round() < 1:
            errors.append("每轮件数必须 >= 1")

        need_buy = self.mode in ("full", "queue_test", "buy_only")
        need_convert = self.mode in ("full", "queue_test", "convert_only")

        if need_buy:
            if self.mode in ("full", "queue_test") and self.armory_switch_mode == "click" and not self.armory_tab_point.is_valid():
                errors.append("未设置「军械库标签」坐标")
            if self.mode in ("full", "queue_test") and self.armory_switch_mode == "key" and not self.armory_switch_key.strip():
                errors.append("军械库切换方式为按键，但未填写快捷键")
            if not self.armory_item_point.is_valid():
                errors.append(f"未设置「{item_label}」军械库坐标")
            if self.buy_action_mode in TWO_POINT_MODES and not self.buy_confirm_point.is_valid():
                errors.append("购买方式为「先选商品再点购买按钮」，但未设置购买按钮坐标")

        if need_convert:
            if self.mode in ("full", "queue_test") and self.vault_switch_mode == "click" and not self.vault_tab_point.is_valid():
                errors.append("未设置「自定义配装标签」坐标")
            if self.mode in ("full", "queue_test") and self.vault_switch_mode == "key" and not self.vault_switch_key.strip():
                errors.append("保险库切换方式为按键，但未填写快捷键")
            if self.mode != "queue_test" and self.vault_category_mode == "click" and not self.vault_category_point.is_valid():
                errors.append(f"未设置「{cat_label}」坐标")
            if self.mode != "queue_test" and self.vault_category_mode == "key" and not self.vault_category_key.strip():
                errors.append("分类切换方式为按键，但未填写快捷键")

            if self.vault_scan_mode == "vision":
                rx, ry, rw, rh = self.get_search_rect()
                if rw < 40 or rh < 40:
                    errors.append("未框选「保险库识图区域」")
                tpl_file = self.resolve_template_path(base_dir)
                if not tpl_file.exists():
                    errors.append(f"尚未截取「{item_label}」样本图（请点「✂ 拖框截目标样本」）")
            else:
                targets = self.get_vault_targets()
                if not targets:
                    errors.append("仓库网格/自定义点位为空")

            if self.mode == "queue_test":
                if self.vault_scan_mode != "vision" or not self.vision_grey_rarity_only:
                    errors.append("入队测试需要识图模式和灰装安全锁")
                if self.armory_switch_mode != "click" or self.vault_switch_mode != "click":
                    errors.append("请先完成四点引导，使用标签切换")
                if self.buy_action_mode not in TWO_POINT_MODES:
                    errors.append("请先完成四点引导，使用两点购买")
                if any(not getattr(self, key).client_width for key, _, _ in get_calibration_steps(self)):
                    errors.append("入队测试需要重新录入窗口点位并框选保险库")
                if self.needs_vault_drag():
                    errors.append("按 F5 从「全部」左上方拖至保险库右下角")
                return errors

            if self.converter_open_mode == "click" and not self.converter_icon_point.is_valid():
                errors.append("未设置「物质转化器」标签坐标")
            if self.converter_open_mode == "key" and not self.converter_open_key.strip():
                errors.append("物质转化器打开方式为按键，但未填写快捷键")
            if self.converter_confirm_mode in ("hold_lmb", "smart_confirm") and not self.converter_confirm_point.is_valid():
                errors.append("未设置绿色「转换物品」按钮坐标")
            if self.converter_exit_mode == "click" and not self.converter_exit_point.is_valid():
                errors.append("转化后退出方式为点击，但未设置退出按钮坐标")

        return errors

    def for_window(self, client: Tuple[int, int, int, int]) -> "MacroConfig":
        """仅转换运行副本。旧版点与不匹配的可选点不能用于窗口模式。"""
        required = {key: label for key, label, _ in get_calibration_steps(self)}
        if self.mode != "buy_only" and self.vault_scan_mode == "vision":
            required.update(vault_search_top_left="保险库框选区域", vault_search_bottom_right="保险库框选区域")
        resolved = replace(self)
        for name, pt in vars(self).items():
            if not isinstance(pt, Point) or not pt.is_valid():
                continue
            try:
                setattr(resolved, name, pt.desktop(client))
            except ValueError as exc:
                if name in required:
                    raise ValueError(f"【{required[name]}】{exc}") from exc
                setattr(resolved, name, Point())
        return resolved

    def uses_client_points(self) -> bool:
        return any(isinstance(pt, Point) and pt.client_width for pt in vars(self).values())

    def to_dict(self) -> Dict[str, Any]:
        self.save_active_scheme_profile()
        data = asdict(self)
        data.pop("round_targets", None)
        return data

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "MacroConfig":
        # 旧版 up_notches 实际是下滚格数，up_pages 是界面上的页数上限。
        data = dict(data)
        data.setdefault("scroll_notches", data.get("vault_scroll_up_notches", 2))
        data.setdefault("scroll_limit", data.get("vault_scroll_up_pages", 0))
        cfg = cls()
        point_fields = {
            "armory_tab_point",
            "armory_item_point",
            "buy_confirm_point",
            "vault_tab_point",
            "vault_category_point",
            "vault_search_top_left",
            "vault_search_bottom_right",
            "vault_cap_top_left",
            "vault_cap_bottom_right",
            "credit_ocr_top_left",
            "credit_ocr_bottom_right",
            "converter_icon_point",
            "converter_confirm_point",
            "converter_exit_point",
        }
        for key, value in data.items():
            if not hasattr(cfg, key):
                continue
            if key in point_fields and isinstance(value, dict):
                setattr(cfg, key, Point.load(value))
            elif key == "vault_grid" and isinstance(value, dict):
                tl = value.get("top_left", {})
                br = value.get("bottom_right", {})
                cfg.vault_grid = GridRegion(
                    top_left=Point(int(tl.get("x", 0)), int(tl.get("y", 0))),
                    bottom_right=Point(int(br.get("x", 0)), int(br.get("y", 0))),
                    cols=max(1, int(value.get("cols", 4))),
                    rows=max(1, int(value.get("rows", 3))),
                )
            elif key == "custom_vault_points" and isinstance(value, list):
                cfg.custom_vault_points = [
                    Point(int(p.get("x", 0)), int(p.get("y", 0)))
                    for p in value
                    if isinstance(p, dict)
                ]
            elif key == "scheme_profiles" and isinstance(value, dict):
                cfg.scheme_profiles = dict(value)
            else:
                setattr(cfg, key, value)

        if cfg.preset_name in _LEGACY_PRESET_MAP:
            cfg.preset_name = _LEGACY_PRESET_MAP[cfg.preset_name]
        if cfg.preset_name not in PRESETS:
            cfg.preset_name = next(iter(PRESETS.keys()))
        return cfg

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")

    @classmethod
    def load(cls, path: Path) -> "MacroConfig":
        if not path.exists():
            return cls()
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return cls()
        return cls.from_dict(raw)


SPEED_PROFILES: Dict[str, Dict[str, float]] = {
    "稳健（不漏点）": {
        "buy_interval_sec": 0.24,
        "queue_hover_settle_sec": 0.08,
        "queue_key_hold_sec": 0.055,
        "queue_step_interval_sec": 0.11,
        "ui_switch_delay_sec": 0.65,
        "converter_open_delay_sec": 0.50,
        "after_convert_delay_sec": 1.20,
        "mouse_move_duration_sec": 0.05,
        "random_jitter_sec": 0.02,
    },
    "高效（推荐）": {
        "buy_interval_sec": 0.16,
        "queue_hover_settle_sec": 0.055,
        "queue_key_hold_sec": 0.045,
        "queue_step_interval_sec": 0.075,
        "ui_switch_delay_sec": 0.50,
        "converter_open_delay_sec": 0.42,
        "after_convert_delay_sec": 1.00,
        "mouse_move_duration_sec": 0.035,
        "random_jitter_sec": 0.015,
    },
    "极速（需高帧率）": {
        "buy_interval_sec": 0.10,
        "queue_hover_settle_sec": 0.04,
        "queue_key_hold_sec": 0.035,
        "queue_step_interval_sec": 0.055,
        "ui_switch_delay_sec": 0.38,
        "converter_open_delay_sec": 0.35,
        "after_convert_delay_sec": 0.85,
        "mouse_move_duration_sec": 0.025,
        "random_jitter_sec": 0.01,
    },
}


TWO_POINT_MODES = ("click_item_then_confirm", "menu_then_buy")
GUIDE_KEYS = ("armory_tab_point", "armory_item_point", "buy_confirm_point", "vault_tab_point")


def guide_steps(cfg: MacroConfig) -> List[Tuple[str, str, str]]:
    meta = cfg.get_preset_meta()
    label = meta["item_label"]
    item_prompt = meta.get("item_prompt") or f"打开军械库，把鼠标放在【{label}】卡片的中心，按 F6"
    return [
        ("armory_tab_point", "商店 · 军械库", "移到顶部【军械库】标签，按 F6"),
        ("armory_item_point", label, item_prompt),
        ("buy_confirm_point", "购买入库", "右键刚才的商品，移到【购买并放入保险库】，只按 F6"),
        ("vault_tab_point", "自定义配装", "关闭商品菜单，移到顶部【自定义配装】，按 F6"),
    ]


def get_calibration_steps(cfg: MacroConfig) -> List[Tuple[str, str, str]]:
    """根据当前方案和模式生成校准步骤。"""
    meta = cfg.get_preset_meta()
    steps: List[Tuple[str, str, str]] = []
    shop, item, buy, loadout = guide_steps(cfg)
    if cfg.mode in ("full", "queue_test", "buy_only"):
        if cfg.mode != "buy_only" and cfg.armory_switch_mode == "click":
            steps.append(shop)
        steps.append(item)
        if cfg.buy_action_mode in TWO_POINT_MODES:
            steps.append(buy)

    if cfg.mode in ("full", "queue_test", "convert_only"):
        if cfg.mode != "convert_only" and cfg.vault_switch_mode == "click":
            steps.append(loadout)
        if cfg.mode != "queue_test" and cfg.vault_category_mode == "click":
            steps.append(("vault_category_point", meta["category_label"], meta["category_prompt"]))
        if cfg.mode == "queue_test":
            return steps
        if cfg.converter_open_mode == "click":
            steps.append(("converter_icon_point", "物质转化器", "把鼠标移到左上角【物质转换器】标签上，按 F6"))
        if cfg.converter_confirm_mode in ("hold_lmb", "smart_confirm"):
            steps.append(("converter_confirm_point", "绿色转换按钮", "把鼠标移到物质转换器底部绿色【转换物品】按钮上，按 F6"))
        if cfg.converter_exit_mode == "click":
            steps.append(("converter_exit_point", "退出转化器按钮", "把鼠标移到【退出/返回转化器按钮】上，按 F6"))

    return steps
