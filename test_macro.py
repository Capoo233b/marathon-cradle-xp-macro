"""单元测试：验证配置、视觉识图、品质防误拆安全锁、Ctrl+左键购买与完整引擎状态机。"""

from __future__ import annotations

from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from config import GridRegion, MacroConfig, Point, SPEED_PROFILES, get_calibration_steps, guide_steps
from engine import MacroEngine
from vision import (
    RGBImage,
    badge_max_saturation,
    diagnose_best_match,
    find_template_matches,
    parse_credit_balance_text,
    parse_vault_capacity_text,
)
from win_input import resolve_vk


class FakeDriver:
    """无副作用的模拟键鼠驱动，用于确定性自动化测试。"""

    def __init__(self, window_title: str = "Marathon - PC") -> None:
        self.window_title = window_title
        self.cursor = (500, 500)
        self.events: list[tuple] = []
        self.held_keys: set[str] = set()
        self.held_mouse: set[str] = set()

    def get_cursor_pos(self) -> tuple[int, int]:
        return self.cursor

    def get_foreground_window_title(self) -> str:
        return self.window_title

    def move_mouse(self, x: int, y: int, duration: float = 0.06) -> None:
        self.cursor = (x, y)
        self.events.append(("move", x, y))

    def mouse_down(self, button: str = "left") -> None:
        self.held_mouse.add(button)
        self.events.append(("mouse_down", button))

    def mouse_up(self, button: str = "left") -> None:
        self.held_mouse.discard(button)
        self.events.append(("mouse_up", button))

    def scroll_wheel(self, notches: int, step_delay: float = 0.035) -> None:
        self.events.append(("scroll", notches))

    def key_down(self, key_name: str) -> None:
        self.held_keys.add(key_name)
        self.events.append(("key_down", key_name))

    def key_up(self, key_name: str) -> None:
        self.held_keys.discard(key_name)
        self.events.append(("key_up", key_name))

    def release_all(self) -> None:
        self.held_keys.clear()
        self.held_mouse.clear()
        self.events.append(("release_all",))


def _paint_rect(buf: bytearray, iw: int, x0: int, y0: int, w: int, h: int, rgb: tuple[int, int, int]) -> None:
    r, g, b = rgb
    for y in range(y0, y0 + h):
        row = y * iw
        for x in range(x0, x0 + w):
            idx = (row + x) * 3
            buf[idx] = r
            buf[idx + 1] = g
            buf[idx + 2] = b


def _draw_weapon_card(
    buf: bytearray,
    iw: int,
    x0: int,
    y0: int,
    badge_rgb: tuple[int, int, int],
    body_rgb: tuple[int, int, int] = (150, 152, 156),
) -> None:
    """绘制一张 80x80 的模拟武器卡片（含左上品质角标 + 枪身轮廓）。"""
    _paint_rect(buf, iw, x0, y0, 80, 80, (32, 34, 38))
    _paint_rect(buf, iw, x0 + 3, y0 + 3, 28, 14, badge_rgb)  # 左上角品质标签
    _paint_rect(buf, iw, x0 + 16, y0 + 32, 48, 12, body_rgb)  # 枪身横杆
    _paint_rect(buf, iw, x0 + 20, y0 + 44, 14, 20, body_rgb)  # 握把


def _make_synthetic_vault_scene() -> tuple[RGBImage, RGBImage]:
    """构造含 金/紫/红 稀有武器 + 3 把灰色目标手枪的模拟保险库画面与目标手枪模板。"""
    sw, sh = 400, 300
    buf = bytearray([18, 20, 22] * (sw * sh))

    # 第一排：金武器、紫武器、红武器（绝不能被识别/误拆）
    _draw_weapon_card(buf, sw, 20, 20, badge_rgb=(245, 228, 40))   # 金
    _draw_weapon_card(buf, sw, 120, 20, badge_rgb=(200, 75, 245))  # 紫
    _draw_weapon_card(buf, sw, 220, 20, badge_rgb=(235, 55, 55))   # 红

    # 第二排：3 把灰色目标手枪（应全部被精准识别）
    grey_badge = (195, 197, 200)
    _draw_weapon_card(buf, sw, 20, 140, badge_rgb=grey_badge)
    _draw_weapon_card(buf, sw, 120, 140, badge_rgb=grey_badge)
    _draw_weapon_card(buf, sw, 220, 140, badge_rgb=grey_badge)

    scene = RGBImage(width=sw, height=sh, data=bytes(buf))
    tpl = scene.crop(20, 140, 80, 80)
    return scene, tpl


def _make_grid_config() -> MacroConfig:
    return MacroConfig(
        mode="full",
        rounds=2,
        items_per_round=4,
        auto_calc_max_buy=False,
        armory_switch_mode="click",
        armory_tab_point=Point(200, 80),
        armory_item_point=Point(400, 300),
        buy_action_mode="click_item",
        buy_hold_sec=0.01,
        buy_interval_sec=0.01,
        vault_switch_mode="click",
        vault_tab_point=Point(320, 80),
        vault_category_mode="none",
        vault_scan_mode="grid",
        vault_grid=GridRegion(
            top_left=Point(100, 200),
            bottom_right=Point(200, 300),
            cols=2,
            rows=2,
        ),
        queue_item_key="c",
        queue_key_hold_sec=0.01,
        queue_hover_settle_sec=0.01,
        queue_step_interval_sec=0.01,
        converter_open_mode="click",
        converter_icon_point=Point(150, 120),
        converter_confirm_mode="hold_key",
        converter_confirm_key="c",
        converter_hold_sec=0.03,
        converter_exit_mode="esc",
        ui_switch_delay_sec=0.01,
        converter_open_delay_sec=0.01,
        after_convert_delay_sec=0.01,
        mouse_move_duration_sec=0.0,
        random_jitter_sec=0.0,
        require_window_focus=True,
        window_title_keyword="Marathon",
        enable_corner_failsafe=True,
        dry_run=False,
    )


class MacroUnitTests(unittest.TestCase):
    def test_snip_square_constraint_and_tutorial_content(self) -> None:
        from app import ScreenSnipOverlay
        from tutorial import TUTORIAL_SECTIONS

        snap = ScreenSnipOverlay.__new__(ScreenSnipOverlay)
        snap.screenshot = RGBImage(1920, 1080, b"")
        self.assertEqual(snap._square_end(100, 100, 250, 180), (250, 250))
        self.assertEqual(snap._square_end(100, 100, 120, 40), (160, 40))
        self.assertEqual(snap._square_end(1900, 1000, 1920, 1080), (1919, 1019))
        text = "\n".join(t + "\n" + b for t, b in TUTORIAL_SECTIONS)
        self.assertIn("1:1", text)
        self.assertIn("滚动条中部", text)
        self.assertIn("64 格", text)
        self.assertIn("小手枪卡片的中心", text)
        cfg = MacroConfig()
        self.assertFalse(cfg.tutorial_seen)
        self.assertTrue(MacroConfig.from_dict({**cfg.to_dict(), "tutorial_seen": True}).tutorial_seen)

    def test_unified_wizard_steps_cover_points_and_regions(self):
        from app import MarathonSimpleApp

        ui = MarathonSimpleApp.__new__(MarathonSimpleApp)
        cfg = MacroConfig(
            mode="full",
            buy_action_mode="menu_then_buy",
            armory_switch_mode="click",
            vault_switch_mode="click",
            vault_category_mode="click",
            converter_open_mode="click",
            converter_confirm_mode="smart_confirm",
            converter_exit_mode="none",
        )
        steps = ui._build_wizard_steps(cfg)
        self.assertEqual(
            [k for _, k, _, _ in steps],
            [
                "armory_tab_point", "armory_item_point", "buy_confirm_point", "vault_tab_point",
                "vault_search", "template", "credit_ocr",
                "vault_category_point", "converter_icon_point", "converter_confirm_point",
            ],
        )
        self.assertEqual(
            [kind for kind, *_ in steps],
            ["point"] * 4 + ["vault_area", "sample", "credit_area"] + ["point"] * 3,
        )
        prompts = {k: prompt for _, k, _, prompt in steps}
        self.assertIn("小手枪卡片的中心", prompts["armory_item_point"])
        self.assertIn("滚动条中部", prompts["vault_search"])
        self.assertIn("64 格", prompts["vault_search"])
        self.assertIn("1:1", prompts["template"])
        self.assertIn("从仓库里选一把小手枪", prompts["template"])
        # 仅入队测试：四点 + 保险库区 + 样本，不含余额/分类/转化器
        q = MacroConfig(mode="queue_test", buy_action_mode="menu_then_buy")
        self.assertEqual(
            [k for _, k, _, _ in ui._build_wizard_steps(q)],
            [
                "armory_tab_point", "armory_item_point", "buy_confirm_point", "vault_tab_point",
                "vault_search", "template",
            ],
        )
        # 仅转化：不录购买点/不录余额，但需要保险库区、样本与分类/转化器点位
        c = MacroConfig(
            mode="convert_only",
            buy_action_mode="menu_then_buy",
            vault_category_mode="click",
            converter_open_mode="click",
            converter_confirm_mode="smart_confirm",
            converter_exit_mode="none",
        )
        self.assertEqual(
            [k for _, k, _, _ in ui._build_wizard_steps(c)],
            ["vault_search", "template", "vault_category_point", "converter_icon_point", "converter_confirm_point"],
        )

    def test_wizard_point_recording_saves_and_advances(self):
        from app import MarathonSimpleApp

        ui = MarathonSimpleApp.__new__(MarathonSimpleApp)
        ui.config = MacroConfig(disclaimer_accepted=True, buy_action_mode="menu_then_buy")
        ui.engine = Mock(is_running=False)
        ui.hud = Mock()
        ui.root = Mock()
        ui.var_window_kw = Mock()
        ui.var_window_kw.get.return_value = "Marathon"
        ui.var_run_status = Mock()
        ui.var_action_hint = Mock()
        ui._collect_config = lambda: MacroConfig.from_dict(ui.config.to_dict())
        ui._refresh_calib_summary = Mock()
        ui._append_log = Mock()
        ui._snip_active = False
        ui._wizard_steps = [
            ("point", "armory_tab_point", "商店 · 军械库", "移到军械库标签，右键标记"),
            ("point", "buy_confirm_point", "购买入库", "移到购买并放入保险库，右键标记"),
        ]
        ui._wizard_idx = 0
        ui._wizard_client_size = None
        with tempfile.TemporaryDirectory() as folder, patch("app._beep"), \
                patch("app.get_game_client", return_value=(80, 50, 1280, 720)), \
                patch("app.get_cursor_pos", side_effect=[(10, 10), (150, 70), (430, 450)]), \
                patch("app.CONFIG_PATH", Path(folder) / "test.json") as path:
            # 鼠标不在游戏画面内：不保存、不前进
            ui._record_wizard_point()
            self.assertEqual(ui._wizard_idx, 0)
            self.assertFalse(path.exists())
            ui._record_wizard_point()
            self.assertEqual(ui._wizard_idx, 1)
            self.assertEqual(ui.config.armory_tab_point, Point(70, 20, True, 1280, 720))
            ui._record_wizard_point()
            self.assertEqual(ui._wizard_idx, -1)
            saved = MacroConfig.load(path)
            self.assertEqual(saved.buy_action_mode, "menu_then_buy")
            self.assertEqual(saved.buy_confirm_point, Point(350, 400, True, 1280, 720))
            self.assertEqual(saved.armory_tab_point, Point(70, 20, True, 1280, 720))
            ui.engine.start.assert_not_called()

    def test_vision_park_point(self):
        cfg = MacroConfig(vault_search_top_left=Point(100, 200), vault_search_bottom_right=Point(766, 967))
        self.assertEqual(cfg.vision_park_point(), (733, 304))
        cfg.vault_search_top_left = Point(300, 50)
        cfg.vault_search_bottom_right = Point(633, 434)
        self.assertEqual(cfg.vision_park_point(), (616, 102))
        cfg.vault_search_top_left = Point(1193, 201, True, 1920, 1080)
        cfg.vault_search_bottom_right = Point(1842, 955, True, 1920, 1080)
        self.assertEqual(cfg.vision_park_point(), (1858, 303))
        self.assertEqual(cfg.for_window((20, 30, 1920, 1080)).vision_park_point(), (1878, 333))

    def test_wizard_y_arms_and_n_skips(self):
        from app import MarathonSimpleApp

        ui = MarathonSimpleApp.__new__(MarathonSimpleApp)
        ui.engine = Mock(is_running=False)
        ui.config = MacroConfig(disclaimer_accepted=True, buy_action_mode="menu_then_buy")
        ui._snip_active = False
        ui._credits_dialog_open = False
        ui._capacity_reading = False
        ui._rmouse_block_until = 0.0
        ui._wizard_armed = False
        ui.hud = Mock()
        ui.root = Mock()
        ui._append_log = Mock()
        ui.var_action_hint = Mock()
        ui.var_run_status = Mock()
        ui._refresh_calib_summary = Mock()
        ui._collect_config = lambda: MacroConfig.from_dict(ui.config.to_dict())
        ui._wizard_steps = [
            ("point", "armory_tab_point", "商店 · 军械库", "移到军械库标签，右键标记"),
            ("vault_area", "vault_search", "保险库识图区", "画面定格后左键拖框"),
        ]
        ui._wizard_idx = 0
        ui._wizard_client_size = None
        ui._wizard_start_region_snip = Mock()
        ui._record_wizard_point = Mock()
        with patch("app._beep"):
            # 未按 Y 开始录入时，右键不标记（避免在游戏里右键开菜单时误采点）
            ui._on_rmouse_click()
            self.assertFalse(ui._record_wizard_point.called)
            # 按 Y 开始录入后，右键才标记
            ui._on_hotkey_y()
            self.assertTrue(ui._wizard_armed)
            ui._on_rmouse_click()
            ui._record_wizard_point.assert_called_once()
            # 未录入时按 N 不能跳过
            ui._on_hotkey_n()
            self.assertEqual(ui._wizard_idx, 0)
            # 已录入后按 N 跳过，进入拖框步骤（未开始录入，不自动定格）
            ui.config.armory_tab_point = Point(10, 10, True, 1280, 720)
            ui._on_hotkey_n()
            self.assertEqual(ui._wizard_idx, 1)
            self.assertFalse(ui._wizard_armed)
            self.assertFalse(ui._wizard_start_region_snip.called)
            # 拖框步骤：按 Y 开始录入 → 自动定格屏幕
            ui._on_hotkey_y()
            self.assertTrue(ui._wizard_armed)
            ui._wizard_start_region_snip.assert_called_once_with("vault_area")
            # 已录入的拖框步骤同样可以按 N 跳过
            ui._wizard_steps = [("vault_area", "vault_search", "保险库识图区", "画面定格后左键拖框")]
            ui._wizard_idx = 0
            ui._wizard_armed = True
            ui._snip_active = False
            ui._snip_overlay = None
            ui.config.vault_search_top_left = Point(794, 130, True, 1280, 720)
            ui.config.vault_search_bottom_right = Point(1240, 589, True, 1280, 720)
            ui._on_hotkey_n()
            self.assertEqual(ui._wizard_idx, -1)
        cfg = MacroConfig(mode="queue_test", buy_action_mode="menu_then_buy")
        for key, _, _ in guide_steps(cfg):
            setattr(cfg, key, Point(100, 50, True, 1920, 1080))
        cfg.vault_search_top_left = Point(1190, 195, True, 1920, 1080)
        cfg.vault_search_bottom_right = Point(1860, 960, True, 1920, 1080)
        self.assertFalse(cfg.needs_vault_drag())
        self.assertEqual(cfg.get_capacity_ocr_rect()[1], 195)

    def test_switch_keys_may_be_empty(self):
        cfg = MacroConfig(
            mode="full",
            buy_action_mode="menu_then_buy",
            armory_switch_mode="key",
            armory_switch_key="",
            vault_switch_mode="key",
            vault_switch_key="",
            vault_category_mode="key",
            vault_category_key="",
            converter_open_mode="key",
            converter_open_key="d",
        )
        errors = cfg.validate(base_dir=Path("."))
        self.assertFalse([e for e in errors if "快捷键" in e], errors)
        self.assertEqual(MacroConfig.from_dict({**cfg.to_dict(), "vault_switch_key": ""}).vault_switch_key, "")

    def test_converter_open_key_may_be_empty(self):
        from engine import MacroEngine

        cfg = MacroConfig(
            mode="full",
            buy_action_mode="menu_then_buy",
            converter_open_mode="key",
            converter_open_key="",
            converter_confirm_mode="hold_lmb",
            converter_exit_mode="none",
        )
        errors = cfg.validate(base_dir=Path("."))
        self.assertFalse([e for e in errors if "快捷键" in e], errors)

        driver = FakeDriver("Marathon")
        eng = MacroEngine(driver=driver)
        cfg.converter_hold_sec = 0.4
        cfg.converter_open_delay_sec = 0.0
        cfg.after_convert_delay_sec = 0.0
        cfg.random_jitter_sec = 0.0
        eng._confirm_conversion = lambda c: True
        self.assertTrue(eng._open_and_confirm_converter(cfg, 1, 3, need_open=True))
        self.assertFalse([e for e in driver.events if e[0] == "key_down"], driver.events)
        self.assertEqual(eng.stats.converted_count, 3)

    def test_window_guide_and_scheme_roundtrip(self):
        cfg = MacroConfig(buy_action_mode="menu_then_buy")
        self.assertEqual([k for k, _, _ in guide_steps(cfg)],
                         ["armory_tab_point", "armory_item_point", "buy_confirm_point", "vault_tab_point"])
        client = (100, 200, 1280, 720)
        for i, (key, _, _) in enumerate(guide_steps(cfg)):
            setattr(cfg, key, Point.record(200 + i, 220, client))
        with self.assertRaises(ValueError):
            Point.record(99, 205, client)
        other = MacroConfig.from_dict(cfg.to_dict())
        old = other.preset_name
        other.switch_scheme("V11重拳 / V11 Punch (50 信用点 → 100 经验)")
        self.assertFalse(other.buy_confirm_point.is_valid())
        other.switch_scheme(old)
        self.assertEqual(other.buy_confirm_point, cfg.buy_confirm_point)
        self.assertEqual(other.for_window((300, 400, 1280, 720)).buy_confirm_point.x, 402)
        self.assertEqual(other.buy_confirm_point.x, 102)
        with self.assertRaises(ValueError):
            other.for_window((300, 400, 1920, 1080))

    def test_queue_trial_isolated_from_conversion(self):
        scene, tpl = _make_synthetic_vault_scene()
        with tempfile.TemporaryDirectory() as folder:
            tpl.save_ppm(Path(folder) / "target_template.ppm")
            cfg = MacroConfig(mode="queue_test", rounds=50, items_per_round=51,
                              buy_action_mode="menu_then_buy")
            client = (0, 0, 1280, 720)
            for i, (key, _, _) in enumerate(get_calibration_steps(cfg)):
                setattr(cfg, key, Point.record(100 + i * 60, 100, client))
            cfg.vault_search_top_left = Point.record(700, 100, client)
            cfg.vault_search_bottom_right = Point.record(1100, 400, client)
            driver = FakeDriver()
            driver.get_game_client = lambda kw: client
            menu = iter([45, 135] * 10)
            def capture(x, y, w, h):
                return scene if w != 64 else RGBImage(w, h, bytes([next(menu)]) * (w*h*3))
            eng = MacroEngine(driver, capture_fn=capture, base_dir=Path(folder))
            from vision import MatchResult
            matches = [MatchResult(i % 4 * 90, i // 4 * 90, 80, 80, 1) for i in range(10)]
            with patch.object(eng, "_sleep"), patch("engine.find_template_matches", side_effect=[[], matches]), \
                    patch.object(eng, "_open_and_confirm_converter") as convert:
                ok, msg = eng.start(cfg, countdown_sec=0)
                self.assertTrue(ok, msg)
                eng.join(2)
                convert.assert_not_called()
            self.assertEqual(eng.stats.bought_count, 10, eng.stats.phase_text)
            self.assertEqual(driver.events.count(("mouse_down", "right")), 10)
            self.assertEqual(driver.events.count(("key_down", "c")), 10)
            self.assertEqual(eng.stats.converted_count, 0)
            self.assertEqual(eng.stats.total_rounds, 1)
            self.assertFalse(driver.held_keys or driver.held_mouse)

            # 购买前已有同款，不能把旧库存算作新购入的物品。
            driver.events.clear()
            with patch.object(eng, "_sleep"), patch("engine.find_template_matches", return_value=matches):
                ok, msg = eng.start(cfg, countdown_sec=0)
                self.assertTrue(ok, msg)
                eng.join(2)
            self.assertEqual(eng.stats.bought_count, 0)
            self.assertIn("已有同款", eng.stats.phase_text)
            self.assertNotIn(("key_down", "c"), driver.events)

            # 当菜单正常打开但入库数对不上，不能按 C 或执行转换。
            menu = iter([45, 135] * 10)
            driver.events.clear()
            with patch.object(eng, "_sleep"), patch("engine.find_template_matches", side_effect=[[], matches[:9]]):
                ok, msg = eng.start(cfg, countdown_sec=0)
                self.assertTrue(ok, msg)
                eng.join(2)
            self.assertIn("匹配 9 件", eng.stats.phase_text)
            self.assertNotIn(("key_down", "c"), driver.events)
            self.assertEqual(eng.stats.converted_count, 0)

    def test_vk_resolution(self) -> None:
        self.assertEqual(resolve_vk("c"), ord("C"))
        self.assertEqual(resolve_vk("D"), ord("D"))
        self.assertEqual(resolve_vk("f8"), 0x77)
        self.assertEqual(resolve_vk("esc"), 0x1B)
        with self.assertRaises(ValueError):
            resolve_vk("invalid_key_name")

    def test_ppm_save_load_and_rarity_color_guard(self) -> None:
        scene, tpl = _make_synthetic_vault_scene()
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "tpl.ppm"
            tpl.save_ppm(p)
            reloaded = RGBImage.load_ppm(p)
            self.assertEqual((reloaded.width, reloaded.height), (80, 80))
            self.assertEqual(reloaded.data, tpl.data)

        # 金/紫/红角标高饱和度，灰装低饱和度
        self.assertGreater(badge_max_saturation(scene, 20, 20, 80, 80), 150)
        self.assertGreater(badge_max_saturation(scene, 120, 20, 80, 80), 120)
        self.assertLess(badge_max_saturation(scene, 20, 140, 80, 80), 20)

        # 开启品质安全锁后，只命中 3 把灰装，绝对不命中金/紫/红
        matches = find_template_matches(scene, tpl, threshold=0.88, grey_rarity_only=True)
        self.assertEqual(len(matches), 3)
        # 结果按从右下到左上排序
        xs = [m.center_x for m in matches]
        self.assertEqual(xs, [260, 160, 60])
        self.assertTrue(all(abs(m.center_y - 180) <= 2 for m in matches))

    @patch("engine.has_queue_marker", side_effect=lambda frame, match: frame.get_rgb(40, 177)[0] < 60)
    def test_vision_mode_engine_end_to_end(self, marker) -> None:
        scene, tpl = _make_synthetic_vault_scene()
        # 模拟从顶到底扫描：
        # 第 1 屏（顶部金紫区）：无目标 → 自动向下滚一页
        # 第 2 屏（灰装区）：扫到第 1 批 3 把并转化 → 原地复查扫到顶上来的第 2 批 3 把并转化 → 原地复查已空 → 向下滚
        # 第 3 屏（已触底）：画面与前一空屏相同 → 自动检测触底并结束
        sw, sh = 400, 300
        top_rare_buf = bytearray([18, 20, 22] * (sw * sh))
        _draw_weapon_card(top_rare_buf, sw, 20, 20, badge_rgb=(245, 228, 40))
        _draw_weapon_card(top_rare_buf, sw, 120, 20, badge_rgb=(200, 75, 245))
        top_rare_scene = RGBImage(width=sw, height=sh, data=bytes(top_rare_buf))

        bottom_empty_buf = bytearray([22, 24, 28] * (sw * sh))
        _draw_weapon_card(bottom_empty_buf, sw, 220, 20, badge_rgb=(235, 55, 55))
        bottom_empty_scene = RGBImage(width=sw, height=sh, data=bytes(bottom_empty_buf))

        dark_patch = RGBImage(width=12, height=12, data=bytes([30, 32, 34] * 144))

        # 模拟攒批提速 + 自动触顶 + 精准触底不空滚：convert_batch_size=6
        # 1-2: 分段回顶触顶检测(top_rare, top_rare)
        # 3: 第1屏顶部金紫(0把) → 下滚
        # 4: 第2屏灰装(3把,已攒3/6) → 5:入队后快照 → 下滚
        # 6: 第3屏灰装(3把,攒满6/6 → 1次长按全转!) → 回顶(7-8: bottom_empty, bottom_empty)
        # 9-10: 回顶后空屏 + 下滚触底(均空) → 结束
        scan_frames = [
            top_rare_scene,
            top_rare_scene,
            top_rare_scene,
            scene,
            bottom_empty_scene,
            scene,
            bottom_empty_scene,
            bottom_empty_scene,
            bottom_empty_scene,
            bottom_empty_scene,
        ]
        vault_scans = {"n": 0}

        def fake_capture(x: int, y: int, w: int, h: int) -> RGBImage:
            if w <= 20 and h <= 20:
                return dark_patch
            if h == 96:  # OCR 容量区
                return dark_patch
            idx = min(vault_scans["n"], len(scan_frames) - 1)
            vault_scans["n"] += 1
            return scan_frames[idx]

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            tpl_file = tmp_dir / "target_template.ppm"
            tpl.save_ppm(tpl_file)

            driver = FakeDriver("Marathon")
            cfg = _make_grid_config()
            cfg.mode = "convert_only"
            cfg.rounds = 1
            cfg.items_per_round = 6
            cfg.auto_calc_max_buy = True
            cfg.vault_used_slots = 300
            cfg.vault_total_slots = 448
            cfg.vault_reserve_slots = 4
            cfg.vault_category_mode = "click"
            cfg.vault_category_point = Point(90, 260)
            cfg.vault_scan_mode = "vision"
            cfg.vault_search_top_left = Point(1000, 200)
            cfg.vault_search_bottom_right = Point(1400, 500)
            cfg.scroll_notches = 4
            cfg.drain_all_in_vault = True
            cfg.vision_grey_rarity_only = True
            cfg.converter_confirm_mode = "smart_confirm"
            cfg.converter_confirm_point = Point(716, 1232, enabled=True)

            engine = MacroEngine(
                driver=driver,
                capture_fn=fake_capture,
                base_dir=tmp_dir,
                ocr_capacity_fn=lambda _img: (272, 448),
            )
            ok, msg = engine.start(cfg, countdown_sec=0)
            self.assertTrue(ok, msg)
            engine.join(timeout=12.0)
            self.assertEqual(engine.stats.state, "idle")

            self.assertEqual(engine.stats.converted_count, 6, engine.stats.phase_text)
            self.assertEqual(engine.stats.estimated_xp, 600)
            # 确认攒满 6 把只按了 1 次绿色「转换物品」按钮（而非每 3 把转一次）
            confirm_moves = [e for e in driver.events if e == ("move", 716, 1232)]
            # smart_confirm 内部在移到按钮后 _click_or_hold_mouse 会再 move 一次，1 次转化正好 2 次 move
            self.assertEqual(len(confirm_moves), 2)
            # 确认清仓结束后自动 OCR 更新了保险库容量供下轮计算最大购买数（4格手枪：(448-272-4)//4 = 43）
            self.assertEqual(cfg.vault_used_slots, 272)
            self.assertEqual(cfg.vault_total_slots, 448)
            self.assertEqual(cfg.effective_items_per_round(), 43)

    def test_capacity_parse_and_max_buy_calculation(self) -> None:
        self.assertEqual(parse_vault_capacity_text("276/448"), (276, 448))
        self.assertEqual(parse_vault_capacity_text("全部  363 ／ 448 "), (363, 448))
        self.assertIsNone(parse_vault_capacity_text("no numbers"))

        cfg = MacroConfig(
            auto_calc_max_buy=True,
            vault_used_slots=276,
            vault_total_slots=448,
            item_slot_size=1,
            vault_reserve_slots=4,
            max_buy_cap_per_round=0,
        )
        self.assertEqual(cfg.effective_items_per_round(), 168)
        cfg.item_slot_size = 2
        self.assertEqual(cfg.effective_items_per_round(), 84)
        cfg.max_buy_cap_per_round = 50
        self.assertEqual(cfg.effective_items_per_round(), 50)
        self.assertEqual(cfg.compute_max_buy_count(credits=1000), 20)

    def test_queue_marker_requires_both_hollow_squares(self):
        from vision import has_queue_marker, MatchResult
        buf = bytearray([45,46,55] * (160*160))
        match = MatchResult(5, 4, 143, 147, 1)
        def detected():
            return has_queue_marker(RGBImage(160,160,bytes(buf)),match)
        self.assertFalse(detected())
        for x,y in [(88,72),(72,88)]:
            _paint_rect(buf,160,x-4,y-4,9,9,(102,106,118))
            _paint_rect(buf,160,x-2,y-2,5,5,(45,46,55))
        for x,y in [(69,75),(75,69),(91,85),(85,91)]:
            _paint_rect(buf,160,x-1,y-1,3,3,(102,106,118))
        self.assertTrue(detected())
        scene, _ = _make_synthetic_vault_scene()
        self.assertFalse(has_queue_marker(scene,MatchResult(20,140,80,80,1)))

    def test_over_eight_and_late_first_row_only_confirm_once(self):
        _, tpl = _make_synthetic_vault_scene()
        def scene(n):
            buf = bytearray([25, 28, 31] * (400 * 300))
            for i in range(n):
                _draw_weapon_card(buf, 400, 10 + (i % 4) * 98, 2 + (i // 4) * 95, (195, 197, 200))
            return RGBImage(400, 300, bytes(buf))

        empty = scene(0)
        frames = iter([scene(12), empty, empty, empty, scene(1), empty])
        with tempfile.TemporaryDirectory() as folder:
            tpl.save_ppm(Path(folder) / "target_template.ppm")
            driver = FakeDriver()
            cfg = MacroConfig(mode="convert_only", scroll_notches=5, vault_tab_point=Point(1900,30), vault_search_top_left=Point(500, 200),
                              vault_search_bottom_right=Point(900, 500))
            engine = MacroEngine(driver, base_dir=Path(folder), capture_fn=lambda *args: next(frames, empty))
            with patch("engine.has_queue_marker", side_effect=lambda frame, m: frame is empty), patch.object(engine, "_sleep"), \
                    patch.object(engine, "_try_refresh_vault_capacity"), \
                    patch.object(engine, "_open_and_confirm_converter", return_value=True) as confirm:
                engine._drain_convert_via_vision(cfg, 1)
                self.assertEqual(driver.events.count(("key_down", "c")), 13)
                confirm.assert_called_once_with(cfg, 1, 13, need_open=True)
                first = next(i for i, e in enumerate(driver.events) if e[0] == "scroll")
                self.assertEqual(driver.events[:first].count(("key_down", "c")), 12)
                self.assertNotIn(("move", 1900, 30), driver.events)
                self.assertEqual({e[1] for e in driver.events if e[0] == "scroll"}, {-5, 5})
                self.assertFalse(any(e[0] == "mouse_down" for e in driver.events))

    def test_full_stops_scrolling_at_round_target(self):
        scene, tpl = _make_synthetic_vault_scene()
        empty = RGBImage(400, 300, bytes([35, 36, 37] * 120000))
        with tempfile.TemporaryDirectory() as folder:
            tpl.save_ppm(Path(folder) / "target_template.ppm")
            for count, scrolls in [(2, 0), (5, 1)]:
                with self.subTest(count=count):
                    cfg = MacroConfig(mode="full", auto_calc_max_buy=False, items_per_round=count,
                                      scroll_limit=1, vault_search_top_left=Point(500, 200),
                                      vault_search_bottom_right=Point(900, 500))
                    driver = FakeDriver()
                    frames = iter([scene, empty, scene, empty])
                    engine = MacroEngine(driver, base_dir=Path(folder), capture_fn=lambda *args: next(frames))
                    engine.stats.bought_count = 55 + count
                    with patch("engine.has_queue_marker", side_effect=lambda frame, m: frame is empty), \
                            patch.object(engine, "_sleep"), patch.object(engine, "_try_refresh_vault_capacity"), \
                            patch.object(engine, "_open_and_confirm_converter", return_value=True) as confirm:
                        engine._drain_convert_via_vision(cfg, 2)
                        self.assertEqual(driver.events.count(("key_down", "c")), count)
                        self.assertEqual(sum(e[0] == "scroll" for e in driver.events), scrolls)
                        confirm.assert_called_once_with(cfg, 2, count, need_open=True)

    def test_multi_scheme_profile_switching(self) -> None:
        """验证 CE手枪 / V11重拳 / 标准芯片模组 多方案切换独立保存与武器分类自动继承。"""
        cfg = MacroConfig()
        cfg.armory_item_point = Point(1251, 1046)
        cfg.vault_category_point = Point(1531, 499)
        cfg.traxus_bonus_pct = 20

        # 切换到 V11重拳：同属武器分类，应自动继承武器分类坐标，同时使用独立样本与商品坐标
        v11_name = "V11重拳 / V11 Punch (50 信用点 → 100 经验)"
        cfg.switch_scheme(v11_name)
        self.assertEqual(cfg.vault_category_point, Point(1531, 499))
        self.assertEqual(cfg.armory_item_point, Point(0, 0))
        self.assertEqual(cfg.template_path, "template_v11_punch.ppm")
        self.assertEqual(cfg.item_slot_size, 4)
        cfg.armory_item_point = Point(1400, 1046)

        # 切换到标准芯片模组：1 格、40 个/批、125 经验、不吃 Traxus 加成、独立芯片分类坐标
        chip_name = "标准芯片模组 / 最优主导等 (1 二极管 → 125 经验)"
        cfg.switch_scheme(chip_name)
        self.assertEqual(cfg.item_slot_size, 1)
        self.assertEqual(cfg.base_xp_per_item, 125)
        self.assertEqual(cfg.traxus_bonus_pct, 0)
        self.assertEqual(cfg.vault_category_point, Point(0, 0))
        self.assertEqual(cfg.template_path, "template_chip_mod.ppm")

        # 切回 CE 手枪：原坐标、原样本与 Traxus 加成全部完整恢复
        ce_name = "近战战术手枪 / CE Tactical (50 信用点 → 100 经验)"
        cfg.switch_scheme(ce_name)
        self.assertEqual(cfg.armory_item_point, Point(1251, 1046))
        self.assertEqual(cfg.vault_category_point, Point(1531, 499))
        self.assertEqual(cfg.template_path, "target_template.ppm")
        self.assertEqual(cfg.traxus_bonus_pct, 20)

    def test_no_targets_skips_existing_converter(self) -> None:
        """没有目标时不提前转换已有物品。"""
        sw, sh = 400, 300
        empty_buf = bytearray([18, 20, 22] * (sw * sh))
        _draw_weapon_card(empty_buf, sw, 20, 20, badge_rgb=(245, 228, 40))
        empty_scene = RGBImage(width=sw, height=sh, data=bytes(empty_buf))
        _, tpl = _make_synthetic_vault_scene()

        green_patch = RGBImage(width=12, height=12, data=bytes([146, 190, 9] * 144))
        dark_patch = RGBImage(width=12, height=12, data=bytes([30, 32, 34] * 144))
        green_checks = {"n": 0}

        def fake_capture(x: int, y: int, w: int, h: int) -> RGBImage:
            if w <= 20 and h <= 20:
                green_checks["n"] += 1
                # 第 1 次检查发现绿色按钮亮着（残留 8 把），转化之后变暗
                return green_patch if green_checks["n"] == 1 else dark_patch
            return empty_scene

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            tpl.save_ppm(tmp_dir / "target_template.ppm")

            driver = FakeDriver("Marathon")
            cfg = _make_grid_config()
            cfg.mode = "convert_only"
            cfg.rounds = 1
            cfg.item_slot_size = 4
            cfg.vault_category_mode = "none"
            cfg.vault_scan_mode = "vision"
            cfg.vault_search_top_left = Point(1000, 200)
            cfg.vault_search_bottom_right = Point(1400, 500)
            cfg.converter_confirm_mode = "smart_confirm"
            cfg.converter_confirm_point = Point(716, 1232, enabled=True)

            engine = MacroEngine(driver=driver, capture_fn=fake_capture, base_dir=tmp_dir)
            ok, msg = engine.start(cfg, countdown_sec=0)
            self.assertTrue(ok, msg)
            engine.join(timeout=12.0)
            self.assertEqual(engine.stats.state, "idle")
            self.assertNotIn(("move", 716, 1232), driver.events)
            self.assertEqual(engine.stats.converted_count, 0)

    def test_vision_mode_skips_convert_when_zero_matches(self) -> None:
        # 画面里只有金/紫/红武器，没有灰装目标
        sw, sh = 320, 140
        buf = bytearray([18, 20, 22] * (sw * sh))
        _draw_weapon_card(buf, sw, 20, 20, badge_rgb=(245, 228, 40))
        _draw_weapon_card(buf, sw, 120, 20, badge_rgb=(200, 75, 245))
        only_rare_scene = RGBImage(width=sw, height=sh, data=bytes(buf))
        _, grey_tpl = _make_synthetic_vault_scene()

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            grey_tpl.save_ppm(tmp_dir / "target_template.ppm")

            driver = FakeDriver("Marathon")
            cfg = _make_grid_config()
            cfg.mode = "convert_only"
            cfg.rounds = 1
            cfg.vault_category_mode = "click"
            cfg.vault_category_point = Point(90, 260)
            cfg.vault_scan_mode = "vision"
            cfg.vault_search_top_left = Point(1000, 200)
            cfg.vault_search_bottom_right = Point(1320, 340)
            cfg.scroll_limit = 10
            cfg.vision_grey_rarity_only = True

            engine = MacroEngine(
                driver=driver,
                capture_fn=lambda x, y, w, h: only_rare_scene,
                base_dir=tmp_dir,
            )
            ok, msg = engine.start(cfg, countdown_sec=0)
            self.assertTrue(ok, msg)
            engine.join(timeout=12.0)
            self.assertEqual(engine.stats.state, "idle")

            self.assertEqual(engine.stats.converted_count, 0)
            # 零匹配时绝对不按 C
            self.assertFalse(any(e == ("key_down", "c") for e in driver.events))

    def test_ctrl_hold_item_buy_sequence(self) -> None:
        driver = FakeDriver("Marathon")
        engine = MacroEngine(driver=driver)
        cfg = _make_grid_config()
        cfg.mode = "buy_only"
        cfg.rounds = 1
        cfg.items_per_round = 2
        cfg.buy_action_mode = "ctrl_hold_item"
        cfg.buy_hold_sec = 0.05

        ok, msg = engine.start(cfg, countdown_sec=0)
        self.assertTrue(ok, msg)
        engine.join(timeout=3.0)

        self.assertEqual(engine.stats.bought_count, 2)
        self.assertEqual(len(driver.held_keys), 0)
        self.assertEqual(len(driver.held_mouse), 0)
        seq = [e for e in driver.events if e[0] in ("key_down", "mouse_down", "mouse_up", "key_up")]
        self.assertEqual(
            seq,
            [
                ("key_down", "lctrl"),
                ("mouse_down", "left"),
                ("mouse_up", "left"),
                ("key_up", "lctrl"),
                ("key_down", "lctrl"),
                ("mouse_down", "left"),
                ("mouse_up", "left"),
                ("key_up", "lctrl"),
            ],
        )

    def test_dynamic_calibration_steps_vision_mode(self) -> None:
        cfg = MacroConfig(mode="full", vault_scan_mode="vision")
        keys = [k for k, _, _ in get_calibration_steps(cfg)]
        self.assertEqual(
            keys,
            [
                "armory_tab_point",
                "armory_item_point",
                "vault_tab_point",
                "vault_category_point",
                "converter_icon_point",
                "converter_confirm_point",
            ],
        )
        self.assertIn("高效（推荐）", SPEED_PROFILES)

    def test_corner_failsafe_and_focus_pause(self) -> None:
        driver = FakeDriver("Notepad")
        engine = MacroEngine(driver=driver)
        cfg = _make_grid_config()

        ok, msg = engine.start(cfg, countdown_sec=0)
        self.assertTrue(ok, msg)
        time.sleep(0.12)
        self.assertEqual(engine.stats.state, "paused")
        engine.stop("测试中断")
        engine.join(timeout=3.0)
        self.assertEqual(engine.stats.state, "idle")

    def test_diagnosis_reports_black_screen_and_best_candidate(self) -> None:
        black = RGBImage(width=120, height=120, data=bytes([0] * (120 * 120 * 3)))
        _, tpl = _make_synthetic_vault_scene()
        self.assertTrue(black.is_mostly_black())
        diag_black = diagnose_best_match(black, tpl)
        self.assertIsNotNone(diag_black)
        assert diag_black is not None
        self.assertTrue(diag_black.source_is_black)

        scene, _ = _make_synthetic_vault_scene()
        self.assertFalse(scene.is_mostly_black())
        diag_ok = diagnose_best_match(scene, tpl)
        self.assertIsNotNone(diag_ok)
        assert diag_ok is not None
        self.assertFalse(diag_ok.source_is_black)
        self.assertGreater(diag_ok.mad_score, 0.90)
        self.assertGreater(diag_ok.ncc_score, 0.90)

    def test_smart_confirm_lmb_and_fallback_key(self) -> None:
        # 情况 1：长按左键后绿色按钮变暗（已转化），不再多余补按 C
        dark_patch = RGBImage(width=12, height=12, data=bytes([30, 32, 34] * 144))
        driver1 = FakeDriver("Marathon")
        cfg1 = _make_grid_config()
        cfg1.mode = "convert_only"
        cfg1.rounds = 1
        cfg1.items_per_round = 1
        cfg1.vault_grid = GridRegion(top_left=Point(100, 200), bottom_right=Point(100, 200), cols=1, rows=1)
        cfg1.converter_confirm_mode = "smart_confirm"
        cfg1.converter_confirm_point = Point(716, 1232, enabled=True)
        cfg1.converter_hold_sec = 0.03

        eng1 = MacroEngine(driver=driver1, capture_fn=lambda x, y, w, h: dark_patch)
        ok, msg = eng1.start(cfg1, countdown_sec=0)
        self.assertTrue(ok, msg)
        eng1.join(timeout=3.0)
        self.assertIn(("move", 716, 1232), driver1.events)
        # 只有 1 次按 C（加入转化器），没有多余补按 C
        self.assertEqual(len([e for e in driver1.events if e == ("key_down", "c")]), 1)

        # 情况 2：长按左键后绿色按钮依然亮绿，自动在按钮上补长按 C
        green_patch = RGBImage(width=12, height=12, data=bytes([146, 190, 9] * 144))
        driver2 = FakeDriver("Marathon")
        eng2 = MacroEngine(driver=driver2, capture_fn=lambda x, y, w, h: green_patch)
        ok, msg = eng2.start(cfg1, countdown_sec=0)
        self.assertTrue(ok, msg)
        eng2.join(timeout=3.0)
        # 1 次按 C 加入转化器 + 1 次补长按 C 确认 = 2 次
        self.assertEqual(len([e for e in driver2.events if e == ("key_down", "c")]), 2)


    def test_credit_plan_fills_warehouse_and_splits_rounds(self) -> None:
        cfg = MacroConfig(
            mode="full",
            auto_calc_max_buy=True,
            vault_used_slots=292,
            vault_total_slots=480,
            item_slot_size=4,
            vault_reserve_slots=0,
            cost_per_item=50,
        )
        self.assertEqual(cfg.compute_max_buy_count(), 47)
        self.assertEqual(cfg.plan_round_targets(0), (2350, [47], 47))
        self.assertEqual(cfg.plan_round_targets(2350), (2350, [47], 47))
        self.assertEqual(cfg.plan_round_targets(5000), (5000, [47, 47, 6], 100))
        self.assertEqual(cfg.plan_round_targets(2350 + 150), (2500, [47, 3], 50))
        self.assertEqual(cfg.plan_round_targets(30), (0, [], 0))
        self.assertNotIn("round_targets", cfg.to_dict())
        self.assertEqual(cfg.round_targets, [])

        cfg.mode = "queue_test"
        self.assertEqual(cfg.plan_round_targets(0), (500, [10], 10))
        cfg.mode = "buy_only"
        self.assertEqual(cfg.plan_round_targets(0), (2350, [47], 47))
        self.assertEqual(cfg.plan_round_targets(5000), (2350, [47], 47))

    def test_record_round_captures_driver_ops_and_blocks(self) -> None:
        driver = FakeDriver()
        engine = MacroEngine(driver)
        cfg = MacroConfig()

        def fake_run(c, _round_idx, _target):
            with engine._recorder.block("buy"):
                engine.driver.move_mouse(10, 20, 0.0)
                engine._sleep(0.01, c)
                engine.driver.key_down("c")
                engine.driver.key_up("c")
            engine._sleep(0.01, c)

        with patch.object(engine, "_run_round", side_effect=fake_run):
            macro = engine._record_round(cfg, 1, 1)
        self.assertEqual([op.kind for op in macro.ops], ["move", "wait", "key_down", "key_up", "wait"])
        self.assertEqual(macro.buy_ranges, [(0, 4)])
        self.assertIs(engine.driver, driver)
        self.assertIsNone(engine._recorder)

    def test_replay_round_truncates_buys_and_compresses_waits(self) -> None:
        from macro_record import MacroOp, RoundMacro

        ops = [
            MacroOp("wait", (0.03,)),                       # 0 通用等待
            MacroOp("move", (100, 100, 0.025)),             # 1 瞬移
            MacroOp("mouse_down", ("left",)),               # 2
            MacroOp("wait", (0.05,)),                       # 3 短按压缩
            MacroOp("mouse_up", ("left",)),                 # 4
            MacroOp("wait", (0.72,)),                       # 5 页面切换
            MacroOp("mouse_down", ("right",)),              # 6 buy#0
            MacroOp("wait", (0.02,)),                       # 7
            MacroOp("mouse_up", ("right",)),                # 8
            MacroOp("mouse_down", ("left",)),               # 9
            MacroOp("wait", (0.06,)),                       # 10
            MacroOp("mouse_up", ("left",)),                 # 11
            MacroOp("mouse_down", ("right",)),              # 12 buy#1
            MacroOp("wait", (0.02,)),                       # 13
            MacroOp("mouse_up", ("right",)),                # 14
            MacroOp("mouse_down", ("left",)),               # 15
            MacroOp("wait", (0.06,)),                       # 16
            MacroOp("mouse_up", ("left",)),                 # 17
            MacroOp("key_down", ("c",)),                    # 18 convert
            MacroOp("wait", (2.2,)),                        # 19 长按确认保留
            MacroOp("key_up", ("c",)),                      # 20
            MacroOp("wait", (0.85,)),                       # 21 转化后等待
        ]
        macro = RoundMacro(ops, [(6, 12), (12, 18)], [18])
        driver = FakeDriver()
        engine = MacroEngine(driver)
        engine.stats.total_rounds = 2
        cfg = MacroConfig(mode="full", replay_speed=4.0)
        delays: list[float] = []
        with patch.object(engine, "_sleep", side_effect=lambda s, _c: delays.append(s)):
            engine._replay_round(macro, cfg, 2, 1)

        # 只回放第 1 个购买块（共 2 个）
        self.assertEqual(driver.events.count(("mouse_down", "right")), 1)
        self.assertEqual(driver.events.count(("mouse_down", "left")), 2)
        self.assertEqual(driver.events.count(("key_down", "c")), 1)
        # 4 倍速：0.03→0.015(下限)、0.05→0.02(下限)、0.72→0.18、长按 2.2 原样保留、0.85→0.2125
        self.assertAlmostEqual(delays[0], 0.015)
        self.assertAlmostEqual(delays[1], 0.02)
        self.assertAlmostEqual(delays[2], 0.18)
        self.assertAlmostEqual(delays[3], 0.02)
        self.assertAlmostEqual(delays[4], 0.02)
        self.assertAlmostEqual(delays[5], 2.2)
        self.assertAlmostEqual(delays[6], 0.2125)
        self.assertEqual(engine.stats.bought_count, 1)
        self.assertEqual(engine.stats.converted_count, 1)
        self.assertEqual(engine.stats.estimated_xp, cfg.estimated_xp_per_item())
        # 移动全部为瞬时（duration=0）
        self.assertTrue(all(e == ("move", 100, 100) for e in driver.events if e[0] == "move"))


    def test_credit_balance_parse_region_and_round_planning(self) -> None:
        self.assertEqual(parse_credit_balance_text("126,527"), 126527)
        self.assertEqual(parse_credit_balance_text("126 ， 527"), 126527)
        self.assertEqual(parse_credit_balance_text("C 126 ， 527"), 126527)
        self.assertEqual(parse_credit_balance_text("126.527"), 126527)
        self.assertEqual(parse_credit_balance_text("余额 20,000"), 20000)
        self.assertEqual(parse_credit_balance_text("126 527"), 126527)
        self.assertEqual(parse_credit_balance_text("O,527"), 527)
        self.assertIsNone(parse_credit_balance_text("no digits"))
        self.assertIsNone(parse_credit_balance_text(""))

        cfg = MacroConfig(
            mode="full",
            cost_per_item=50,
            credit_reserve=20000,
            credit_ocr_top_left=Point(400, 10, True, 1920, 1080),
            credit_ocr_bottom_right=Point(580, 52, True, 1920, 1080),
        )
        self.assertEqual(cfg.get_credit_ocr_rect(), (400, 10, 180, 42))
        self.assertEqual(
            MacroConfig.from_dict(cfg.to_dict()).credit_ocr_top_left,
            Point(400, 10, True, 1920, 1080),
        )
        # 余额 126,527，保留 2 万，每轮最多 39 件 -> 默认 55 轮，最多 65 轮
        self.assertEqual(cfg.credit_round_bounds(126527, 39), (55, 65))
        spent, targets, total, remain = cfg.plan_rounds(55, 126527, 39)
        self.assertEqual((spent, total, remain, len(targets)), (106500, 2130, 20027, 55))
        self.assertEqual(targets[-1], 24)
        self.assertEqual(targets[:-1], [39] * 54)
        # 减少轮数：每轮买满
        spent, targets, total, remain = cfg.plan_rounds(54, 126527, 39)
        self.assertEqual((spent, total, len(targets)), (105300, 2106, 54))
        # 增加轮数：动用预留
        spent, targets, total, remain = cfg.plan_rounds(56, 126527, 39)
        self.assertEqual((spent, total, remain), (109200, 2184, 17327))
        # 最大轮数：花光余额（按 50 取整）
        spent, targets, total, remain = cfg.plan_rounds(65, 126527, 39)
        self.assertEqual((spent, total, remain), (126500, 2530, 27))
        # 余额低于预留：默认轮数买不起，可按 + 动用预留
        low = MacroConfig(mode="full", cost_per_item=50, credit_reserve=20000)
        self.assertEqual(low.credit_round_bounds(15000, 39), (1, 8))
        self.assertEqual(low.plan_rounds(1, 15000, 39)[1], [])
        spent, targets, total, remain = low.plan_rounds(2, 15000, 39)
        self.assertEqual((spent, total, remain), (3900, 78, 11100))

    def test_convert_only_start_skips_capacity_reading(self) -> None:
        from app import MarathonSimpleApp

        cfg = MacroConfig(disclaimer_accepted=True, mode="convert_only", rounds=5, items_per_round=6)
        ui = MarathonSimpleApp.__new__(MarathonSimpleApp)
        ui.config = cfg
        ui.engine = Mock(is_running=False)
        ui.engine.start.return_value = (True, "已启动")
        ui._collect_config = lambda: MacroConfig.from_dict(cfg.to_dict())
        ui._cancel_calibration = Mock()
        ui._read_start_data = Mock()
        ui._append_log = Mock()
        ui.btn_start = Mock()
        ui._snip_active = False
        ui._capacity_reading = False
        ui._credits_dialog_open = False
        with patch.object(MacroConfig, "validate", return_value=[]), patch("app._beep"):
            ui._request_start()
        ui._read_start_data.assert_not_called()
        ui.engine.start.assert_called_once()
        started_cfg = ui.engine.start.call_args[0][0]
        self.assertEqual(started_cfg.mode, "convert_only")
        self.assertEqual(started_cfg.rounds, 1)
        self.assertEqual(started_cfg.credits_to_spend, 0)

    def test_first_round_purchase_uses_fast_timing(self) -> None:
        class TimedDriver(FakeDriver):
            def __init__(self) -> None:
                super().__init__("Marathon")
                self.move_durations: list[float] = []

            def move_mouse(self, x: int, y: int, duration: float = 0.06) -> None:
                self.move_durations.append(duration)
                super().move_mouse(x, y, duration)

        driver = TimedDriver()
        menu_frames = iter([45, 135, 45, 135, 45, 135])

        def capture(x: int, y: int, w: int, h: int) -> RGBImage:
            return RGBImage(w, h, bytes([next(menu_frames)]) * (w * h * 3))

        engine = MacroEngine(driver, capture_fn=capture)
        cfg = _make_grid_config()
        cfg.mode = "buy_only"
        cfg.buy_action_mode = "menu_then_buy"
        cfg.buy_confirm_point = Point(420, 320)
        cfg.buy_menu_delay_sec = 0.02
        cfg.buy_interval_sec = 0.0
        delays: list[float] = []
        with patch.object(engine, "_sleep", side_effect=lambda s, _c, *a: delays.append(s)):
            engine._phase_buy(cfg, 1, 2)

        self.assertEqual(engine.stats.bought_count, 2)
        # 第一次购买也瞬时移动、短按 0.02s、菜单等待 0.02s
        self.assertEqual(driver.move_durations, [0.0, 0.0, 0.0, 0.0])
        self.assertEqual(delays, [0.015, 0.02, 0.02, 0.015, 0.02, 0.0] * 2)
        # 长按购买保留原时长；短按压缩到下限
        self.assertAlmostEqual(MacroEngine._fast_hold(0.85, cfg, 0.02), 0.85)
        self.assertAlmostEqual(MacroEngine._fast_hold(0.05, cfg, 0.02), 0.02)

    def test_replay_applies_configurable_ui_and_scroll_safety_delays(self) -> None:
        from macro_record import MacroOp, RoundMacro

        ops = [
            MacroOp("mouse_down", ("left",)),      # 0
            MacroOp("wait", (0.05, "")),           # 1 短按 -> 下限
            MacroOp("mouse_up", ("left",)),        # 2
            MacroOp("wait", (0.72, "ui")),         # 3 界面切换 -> 用可调间隔
            MacroOp("scroll", (10, 0.02)),         # 4 滚动 -> 用可调每格间隔
            MacroOp("wait", (0.05, "scroll")),     # 5 滚动后 -> 用可调等待
            MacroOp("key_down", ("c",)),           # 6
            MacroOp("wait", (0.035, "")),          # 7 C 短按 -> 下限（不设间隔）
            MacroOp("key_up", ("c",)),             # 8
        ]
        macro = RoundMacro(ops, [], [])
        driver = FakeDriver()
        engine = MacroEngine(driver)
        cfg = MacroConfig(
            mode="full",
            replay_speed=4.0,
            replay_ui_delay_sec=0.45,
            replay_scroll_settle_sec=0.26,
            replay_scroll_step_sec=0.012,
        )
        delays: list[float] = []
        scrolls: list[tuple[int, float]] = []
        original_scroll = driver.scroll_wheel

        def fake_scroll(notches: int, step_delay: float = 0.035) -> None:
            scrolls.append((notches, step_delay))
            original_scroll(notches, step_delay)

        driver.scroll_wheel = fake_scroll  # type: ignore[method-assign]
        with patch.object(engine, "_sleep", side_effect=lambda s, _c: delays.append(s)):
            engine._replay_round(macro, cfg, 2, 0)

        self.assertEqual(delays, [0.02, 0.45, 0.26, 0.022])
        self.assertEqual(scrolls, [(10, 0.012)])

    def test_replay_scroll_uses_configured_values_even_without_recorded_wait(self) -> None:
        from macro_record import MacroOp, RoundMacro

        # 首轮滚动等待为 0 时不会录制 wait(scroll)；回放仍必须严格按“滚动后”设置等待
        ops = [MacroOp("scroll", (10, 0.02)), MacroOp("scroll", (-10, 0.02))]
        macro = RoundMacro(ops, [], [])
        driver = FakeDriver()
        engine = MacroEngine(driver)
        cfg = MacroConfig(
            mode="full",
            replay_speed=4.0,
            replay_scroll_settle_sec=0.5,
            replay_scroll_step_sec=0.0,
        )
        delays: list[float] = []
        scrolls: list[tuple[int, float]] = []
        orig = driver.scroll_wheel
        driver.scroll_wheel = lambda n, step_delay=0.035: (scrolls.append((n, step_delay)), orig(n, step_delay))
        with patch.object(engine, "_sleep", side_effect=lambda s, _c: delays.append(s)):
            engine._replay_round(macro, cfg, 2, 0)
        # 每格 0 就是 0，不再回退成 0.0067；每次滚动后严格等待 0.5s
        self.assertEqual(scrolls, [(10, 0.0), (-10, 0.0)])
        self.assertEqual(delays, [0.5, 0.5])

        # 首轮 _scroll_vault 也按同一个“每格”设置滚动（原来硬编码 0.02）
        driver2 = FakeDriver()
        eng2 = MacroEngine(driver2)
        cfg2 = MacroConfig(replay_scroll_step_sec=0.004, scroll_settle_ms=50)
        scrolls2: list[tuple[int, float]] = []
        orig2 = driver2.scroll_wheel
        driver2.scroll_wheel = lambda n, step_delay=0.035: (scrolls2.append((n, step_delay)), orig2(n, step_delay))
        eng2._scroll_vault(100, 100, 10, cfg2, "上滚")
        self.assertEqual(scrolls2, [(10, 0.004)])

    def test_run_loop_records_first_round_and_replays_next(self) -> None:
        from contextlib import nullcontext

        driver = FakeDriver("Marathon")
        engine = MacroEngine(driver)
        cfg = MacroConfig(
            mode="full",
            rounds=2,
            round_targets=[2, 1],
            auto_calc_max_buy=False,
            items_per_round=2,
            require_window_focus=True,
            window_title_keyword="Marathon",
            enable_corner_failsafe=False,
            replay_speed=4.0,
            dry_run=False,
        )
        calls = []

        def fake_round(c, r, target):
            calls.append((r, target))
            for i in range(target):
                cm = engine._recorder.block("buy") if engine._recorder else nullcontext()
                with cm:
                    engine.driver.move_mouse(50 + i, 60, 0.0)
                    engine._sleep(0.01, c)
                    engine.driver.mouse_down("left")
                    engine._sleep(0.01, c)
                    engine.driver.mouse_up("left")
                engine.stats.bought_count += 1
            cm2 = engine._recorder.block("convert") if engine._recorder else nullcontext()
            with cm2:
                engine.driver.key_down("c")
                engine._sleep(0.01, c)
                engine.driver.key_up("c")
            engine.stats.converted_count += target
            engine.stats.estimated_xp += target * 100

        with patch.object(engine, "_run_round", side_effect=fake_round):
            engine._run_loop(cfg, countdown_sec=0)

        # 第 1 轮完整执行并录制；第 2 轮直接回放且按目标 1 件截断购买块
        self.assertEqual(calls, [(1, 2)])
        self.assertEqual(engine.stats.state, "idle")
        self.assertEqual(engine.stats.bought_count, 3)
        self.assertEqual(engine.stats.converted_count, 3)
        self.assertEqual(engine.stats.estimated_xp, 300)
        self.assertEqual(driver.events.count(("key_down", "c")), 2)
        self.assertEqual(driver.events.count(("mouse_down", "left")), 3)
        self.assertEqual(driver.events.count(("move", 50, 60)), 2)
        self.assertEqual(driver.events.count(("move", 51, 60)), 1)
        self.assertIs(engine.driver, driver)


if __name__ == "__main__":
    unittest.main()
