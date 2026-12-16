"""单元测试：验证配置、视觉识图、品质防误拆安全锁、Ctrl+左键购买与完整引擎状态机。"""

from __future__ import annotations

from pathlib import Path
import tempfile
import time
import unittest

from config import GridRegion, MacroConfig, Point, SPEED_PROFILES, get_calibration_steps
from engine import MacroEngine
from vision import (
    RGBImage,
    badge_max_saturation,
    diagnose_best_match,
    find_template_matches,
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

    def test_vision_mode_engine_end_to_end(self) -> None:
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
            cfg.vault_scroll_to_bottom = True
            cfg.vault_scroll_down_notches = 12
            cfg.vault_scroll_up_notches = 4
            cfg.drain_all_in_vault = True
            cfg.convert_batch_size = 6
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

            self.assertEqual(engine.stats.converted_count, 6)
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

        # 验证物质转换器物理格子上限（8x5=40小格：4格手枪最多8把，2格最多16个，1格最多40个）
        cfg_batch = MacroConfig(item_slot_size=4, convert_batch_size=28)
        self.assertEqual(cfg_batch.effective_convert_batch_size(), 8)
        cfg_batch.item_slot_size = 2
        self.assertEqual(cfg_batch.effective_convert_batch_size(), 16)
        cfg_batch.item_slot_size = 1
        self.assertEqual(cfg_batch.effective_convert_batch_size(), 28)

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
        self.assertEqual(cfg.effective_convert_batch_size(), 8)
        cfg.armory_item_point = Point(1400, 1046)

        # 切换到标准芯片模组：1 格、40 个/批、125 经验、不吃 Traxus 加成、独立芯片分类坐标
        chip_name = "标准芯片模组 / 最优主导等 (1 二极管 → 125 经验)"
        cfg.switch_scheme(chip_name)
        self.assertEqual(cfg.item_slot_size, 1)
        self.assertEqual(cfg.effective_convert_batch_size(), 40)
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

    def test_final_round_flushes_leftover_green_button(self) -> None:
        """验证转换器里残留 8 把（绿色按钮亮着）时，会自动检测到并补执行最终转化直到熄灭。"""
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
            cfg.convert_batch_size = 8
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
            # 确认自动移到绿色按钮并执行了补转化
            self.assertIn(("move", 716, 1232), driver.events)
            self.assertGreaterEqual(engine.stats.converted_count, 8)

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
            cfg.vault_scroll_up_pages = 1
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
                "vault_search_top_left",
                "vault_search_bottom_right",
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


if __name__ == "__main__":
    unittest.main()
