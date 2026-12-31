#!/usr/bin/env python3
# Copyright (C) 2026-present Sam-Fic

# coding: utf-8

# 单元测试：setzer.helpers.zoom_math（纯逻辑）+ setzer.app.ui_zoom（接管语义）
#
# zoom_math 无 gi 依赖，直接导入。UIZoomManager 依赖 Gtk.Settings 与
# preferences 持久化：测试注入最小 gi 桩（真实 gi 已加载时让位）并把模块级
# Gtk 名字替换为可控伪造对象，覆盖：
# - 100% 不写 dpi（不接管系统设置）；
# - 非 100% 写入 原始dpi × 倍率（-1 哨兵基准按 96×1024 换算）；
# - reset 把原始值（含 -1）原样写回；
# - 阶梯边界（约 51%–236%）、边界内往返精确还原、损坏持久化值规范化；
# - 惰性自举（TestUIZoomLazyBootstrap）：即使 setzer.in 的 init() 因入口脚本
#   陈旧而未执行，缩放仍真接管 dpi（不只变百分比）；
# - 图标 px 镜像样式表的装载与卸载（TestUIZoomIconCss）；
# - 倍率变化的副作用回调（TestUIZoomObservers）。

import sys
import types
import unittest

from setzer.helpers import zoom_math


# 最小 gi 桩：仅满足 setzer.app.ui_zoom 模块头的
# `import gi / from gi.repository import Gtk, Gdk`（同 conftest_stub 的让位策略）。
if 'gi' not in sys.modules:
    _gi = types.ModuleType('gi')
    _gi.require_version = lambda *a, **kw: None
    _repo = types.ModuleType('gi.repository')
    _repo.Gtk = types.ModuleType('Gtk')
    _repo.Gdk = types.ModuleType('Gdk')
    _gi.repository = _repo
    sys.modules['gi'] = _gi
    sys.modules['gi.repository'] = _repo

# discover 模式下，字母序靠前的测试（如 test_settings*）可能已通过
# conftest_stub 注入了无 Gdk 的桩，令上面的让位分支失效、下面的导入因缺
# Gdk 失败（真 gi / CI 单文件进程不受影响）。幂等补齐缺失的模块名即可：
# ui_zoom 导入期只要求名字存在，测试运行期统一用伪造对象替换 ui_zoom.Gtk/Gdk。
_repo = sys.modules.get('gi.repository')
if _repo is not None:
    for _name in ('Gtk', 'Gdk'):
        if not hasattr(_repo, _name):
            setattr(_repo, _name, types.ModuleType(_name))

import setzer.app.ui_zoom as ui_zoom  # 桩必须在导入前就位


class FakeCssProvider(object):
    '''可观测的 Gtk.CssProvider 伪造：记录每次 load_from_string 的样式表文本。'''

    raise_on_load = False

    def __init__(self):
        self.texts = []

    def load_from_string(self, text):
        if FakeCssProvider.raise_on_load:
            raise RuntimeError('CSS parse error')
        self.texts.append(text)


class FakeStyleContext(object):
    '''可观测的 Gtk.StyleContext 伪造：记录 display 级 provider 的装卸。'''

    added = []
    removed = []

    @staticmethod
    def add_provider_for_display(display, provider, priority):
        FakeStyleContext.added.append((display, provider, priority))

    @staticmethod
    def remove_provider_for_display(display, provider):
        FakeStyleContext.removed.append((display, provider))


class FakeDisplay(object):
    '''Gdk.Display 占位（只用作 provider 归属的标识）。'''


def make_gtk(gtk_settings):
    '''组装 ui_zoom 需要的 Gtk 命名空间（Settings/CssProvider/StyleContext）。

    不直接替整块 Gtk：那样会让「只供 Settings 的用例」意外抛 AttributeError，
    被 _apply() 的 try 吞掉而掩盖真实行为。'''
    return types.SimpleNamespace(
        Settings=types.SimpleNamespace(get_default=lambda: gtk_settings),
        CssProvider=FakeCssProvider,
        StyleContext=FakeStyleContext,
        STYLE_PROVIDER_PRIORITY_USER=800)


def make_gdk(display):
    '''组装 Gdk 命名空间；display=None 模拟 headless / 主窗口未建。'''
    return types.SimpleNamespace(
        Display=types.SimpleNamespace(get_default=lambda: display))


class FakeGtkSettings(object):
    '''可观测的 Gtk.Settings 伪造（仅实现 gtk-xft-dpi 属性）。'''

    def __init__(self, initial_dpi):
        self.dpi = initial_dpi
        self.written = []

    def get_property(self, name):
        assert name == 'gtk-xft-dpi'
        return self.dpi

    def set_property(self, name, value):
        assert name == 'gtk-xft-dpi'
        self.dpi = value
        self.written.append(value)


class FakePreferences(object):
    '''最小 preferences 伪造（get_value / set_value）。缺省值同真实
    Settings：键不存在时返回 defaults 中的 1.0。'''
    def __init__(self, values=None):
        self.values = dict(values or {})
        self.writes = []

    def get_value(self, section, item):
        assert section == 'preferences'
        return self.values.get(item, 1.0)

    def set_value(self, section, item, value):
        assert section == 'preferences'
        self.values[item] = value
        self.writes.append((item, value))


class TestZoomMath(unittest.TestCase):

    def test_ladder_spans_expected_range(self):
        # K_MAX=9（235.8%），K_MIN=-7（51.3%）；覆盖设计目标 50%–250%
        self.assertEqual(zoom_math.K_MAX, 9)
        self.assertEqual(zoom_math.K_MIN, -7)
        self.assertTrue(0.5 < zoom_math.level_from_index(zoom_math.K_MIN) < 0.6)
        self.assertTrue(2.3 < zoom_math.level_from_index(zoom_math.K_MAX) < 2.4)

    def test_ladder_index_zero_is_exactly_default(self):
        self.assertEqual(zoom_math.level_from_index(0), 1.0)

    def test_step_in_from_default(self):
        self.assertAlmostEqual(zoom_math.next_zoom_in(1.0), 1.1)

    def test_step_out_from_default(self):
        self.assertAlmostEqual(zoom_math.next_zoom_out(1.0), 1.0 / 1.1)

    def test_step_in_at_top_is_noop(self):
        top = zoom_math.level_from_index(zoom_math.K_MAX)
        self.assertEqual(zoom_math.next_zoom_in(top), top)

    def test_step_out_at_bottom_is_noop(self):
        bottom = zoom_math.level_from_index(zoom_math.K_MIN)
        self.assertEqual(zoom_math.next_zoom_out(bottom), bottom)

    def test_roundtrip_within_bounds_is_exact(self):
        # 阶梯互逆性：索引 ±k 任意往返精确还原（k 取到边界 K_MAX）
        for steps in (1, 5, 9):
            level = 1.0
            for _ in range(steps):
                level = zoom_math.next_zoom_in(level)
            for _ in range(steps):
                level = zoom_math.next_zoom_out(level)
            self.assertEqual(level, 1.0)

    def test_clamp_normalizes_out_of_range_persisted_values(self):
        # 手改配置写进 99.0 / 0.01：吸附到阶梯边界，而非崩溃或原样通过
        self.assertEqual(zoom_math.clamp_level(99.0),
                         zoom_math.level_from_index(zoom_math.K_MAX))
        self.assertEqual(zoom_math.clamp_level(0.01),
                         zoom_math.level_from_index(zoom_math.K_MIN))

    def test_clamp_rejects_corrupt_values(self):
        # NaN / Inf / 非正数 / 非数值 → 1.0
        self.assertEqual(zoom_math.clamp_level(float('nan')), 1.0)
        self.assertEqual(zoom_math.clamp_level(float('inf')), 1.0)
        self.assertEqual(zoom_math.clamp_level(0), 1.0)
        self.assertEqual(zoom_math.clamp_level(-1.5), 1.0)
        self.assertEqual(zoom_math.clamp_level('abc'), 1.0)
        self.assertEqual(zoom_math.clamp_level(None), 1.0)

    def test_clamp_snaps_off_ladder_values_to_nearest_step(self):
        # 1.03 更近 k=0（1.0）→ 吸附为 1.0；1.14 更近 k=1（1.1）
        self.assertEqual(zoom_math.clamp_level(1.03), 1.0)
        self.assertAlmostEqual(zoom_math.clamp_level(1.14), 1.1)

    def test_is_default(self):
        self.assertTrue(zoom_math.is_default(1.0))
        self.assertFalse(zoom_math.is_default(1.1))
        self.assertFalse(zoom_math.is_default(0.9))

    def test_can_zoom_bounds(self):
        self.assertTrue(zoom_math.can_zoom_in(1.0))
        self.assertFalse(zoom_math.can_zoom_in(
            zoom_math.level_from_index(zoom_math.K_MAX)))
        self.assertTrue(zoom_math.can_zoom_out(1.0))
        self.assertFalse(zoom_math.can_zoom_out(
            zoom_math.level_from_index(zoom_math.K_MIN)))

    def test_zoomed_dpi_positive_base(self):
        # 96 dpi 基准（Windows 入口强制值）：k=2（1.21×）→ 98304×1.1² = 118948
        self.assertEqual(zoom_math.zoomed_dpi(96 * 1024, 1.21), 118948)

    def test_zoomed_dpi_sentinel_base_uses_96(self):
        # -1 / None 哨兵基准：按 96 dpi 换算，与系统默认视觉一致
        self.assertEqual(zoom_math.zoomed_dpi(-1, 1.0), 96 * 1024)
        self.assertEqual(zoom_math.zoomed_dpi(None, 1.1), 108134)

    def test_zoomed_dpi_hidpi_base_preserved(self):
        # 144 dpi（1.5× HiDPI 文字）基准：缩放乘在系统基准之上，不覆盖它。
        # 倍率取阶梯值 k=7（1.9487×）——非阶梯值会先被 clamp_level 吸附。
        k7 = zoom_math.level_from_index(7)
        self.assertEqual(zoom_math.zoomed_dpi(144 * 1024, 1.0), 144 * 1024)
        self.assertEqual(zoom_math.zoomed_dpi(144 * 1024, k7),
                         int(round(144 * 1024 * k7)))

    def test_format_percent(self):
        self.assertEqual(zoom_math.format_percent(1.0), '100%')
        self.assertEqual(zoom_math.format_percent(1.1), '110%')
        self.assertEqual(zoom_math.format_percent(1.0 / 1.1), '91%')

    def test_effective_level_multiplies_continuous_system_scale(self):
        # 系统分数缩放补偿（如 Windows 150% 的 1.5）是连续值，不吸附 1.1^k 阶梯
        self.assertAlmostEqual(zoom_math.effective_level(1.0, 1.5), 1.5)
        self.assertAlmostEqual(zoom_math.effective_level(1.1, 1.5), 1.65)

    def test_effective_level_clamps_bad_system_scale(self):
        for bad in (None, 'abc', float('nan'), float('inf'), 0, 0.5, -1):
            self.assertEqual(zoom_math.effective_level(1.0, bad), 1.0, bad)
        self.assertEqual(zoom_math.effective_level(1.0, 99),
                         zoom_math.MAX_SYSTEM_SCALE)

    def test_effective_dpi(self):
        self.assertEqual(zoom_math.effective_dpi(96 * 1024, 1.0, 1.5), 144 * 1024)
        self.assertEqual(zoom_math.effective_dpi(96 * 1024, 1.1, 1.5),
                         int(round(96 * 1024 * 1.65)))


def reset_manager_state():
    """UIZoomManager 是纯 static class，跨用例必须整体重置——含三个一次性
    初始化标志与镜像样式表 provider 的状态。"""
    ui_zoom.UIZoomManager.zoom_level = 1.0
    ui_zoom.UIZoomManager.system_scale = 1.0
    ui_zoom.UIZoomManager._settings = None
    ui_zoom.UIZoomManager._base_dpi = None
    ui_zoom.UIZoomManager._dpi_ready = False
    ui_zoom.UIZoomManager._level_restored = False
    ui_zoom.UIZoomManager._explicit_init = False
    ui_zoom.UIZoomManager._css_provider = None
    ui_zoom.UIZoomManager._css_installed = False
    ui_zoom.UIZoomManager._theme_css_provider = None
    ui_zoom.UIZoomManager._theme_css_installed = False
    ui_zoom.UIZoomManager._scaled_app_css_provider = None
    ui_zoom.UIZoomManager._scaled_app_css_installed = False
    ui_zoom.UIZoomManager._theme_css_text = None
    ui_zoom.UIZoomManager._app_css_text = None
    ui_zoom.UIZoomManager._app_declarations = None
    # 默认让两份整表源都读不到：单测不应依赖运行环境是否注册了 libadwaita
    # gresource / 真实 style_gtk.css（同一进程里别的测试 import Adw 后会改变
    # 结果）。需要几何镜像的用例自行 _use_fake_sources() 覆盖。
    ui_zoom.UIZoomManager._load_theme_css = staticmethod(lambda: None)
    ui_zoom.UIZoomManager._load_app_css = staticmethod(lambda: None)
    ui_zoom.UIZoomManager._observers = []
    FakeStyleContext.added = []
    FakeStyleContext.removed = []


class TestUIZoomManager(unittest.TestCase):

    def setUp(self):
        reset_manager_state()
        self.gtk_settings = FakeGtkSettings(96 * 1024)
        self.prefs = FakePreferences()
        self.display = FakeDisplay()
        self._orig_gtk = ui_zoom.Gtk
        self._orig_gdk = ui_zoom.Gdk
        ui_zoom.Gtk = make_gtk(self.gtk_settings)
        ui_zoom.Gdk = make_gdk(self.display)

    def tearDown(self):
        ui_zoom.Gtk = self._orig_gtk
        ui_zoom.Gdk = self._orig_gdk

    def test_init_at_default_does_not_touch_dpi(self):
        # 100% 不接管：不写 gtk-xft-dpi，也不写持久化
        ui_zoom.UIZoomManager.init(self.prefs)
        self.assertEqual(self.gtk_settings.written, [])
        self.assertEqual(self.prefs.writes, [])
        self.assertFalse(ui_zoom.UIZoomManager.is_zoomed())

    def test_init_restores_persisted_zoom(self):
        # 96×1024 × 1.1² = 118948（1.21 吸附到阶梯 k=2）
        ui_zoom.UIZoomManager.init(FakePreferences({'ui_zoom_level': 1.21}))
        self.assertEqual(self.gtk_settings.dpi, 118948)
        self.assertAlmostEqual(ui_zoom.UIZoomManager.zoom_level, 1.21)

    def test_init_clamps_corrupt_persisted_value(self):
        ui_zoom.UIZoomManager.init(FakePreferences({'ui_zoom_level': 'broken'}))
        self.assertEqual(ui_zoom.UIZoomManager.zoom_level, 1.0)
        self.assertEqual(self.gtk_settings.written, [])

    def test_zoom_in_applies_and_persists(self):
        ui_zoom.UIZoomManager.init(self.prefs)
        ui_zoom.UIZoomManager.zoom_in()
        expected_dpi = int(round(96 * 1024 * 1.1))
        self.assertEqual(self.gtk_settings.dpi, expected_dpi)
        self.assertEqual(ui_zoom.UIZoomManager.get_zoom_percent(), '110%')
        self.assertAlmostEqual(self.prefs.values['ui_zoom_level'], 1.1, places=6)

    def test_reset_writes_back_original_raw_value(self):
        ui_zoom.UIZoomManager.init(self.prefs)
        ui_zoom.UIZoomManager.zoom_in()
        ui_zoom.UIZoomManager.reset()
        # 原样写回启动时读到的 96×1024
        self.assertEqual(self.gtk_settings.dpi, 96 * 1024)
        self.assertEqual(self.prefs.values['ui_zoom_level'], 1.0)
        self.assertEqual(ui_zoom.UIZoomManager.get_zoom_percent(), '100%')

    def test_sentinel_base_restored_on_reset(self):
        # Wayland 常见的 -1（未设置）哨兵：缩放后 reset 应写回 -1 本身
        self.gtk_settings = FakeGtkSettings(-1)
        ui_zoom.Gtk = make_gtk(self.gtk_settings)
        ui_zoom.UIZoomManager.init(self.prefs)
        ui_zoom.UIZoomManager.zoom_in()
        # -1 基准按 96 dpi 换算：96×1024×1.1
        self.assertEqual(self.gtk_settings.dpi, int(round(96 * 1024 * 1.1)))
        ui_zoom.UIZoomManager.reset()
        self.assertEqual(self.gtk_settings.dpi, -1)

    def test_hidpi_base_is_multiplied_not_replaced(self):
        # HiDPI 文字基准（144×1024）之上叠加，不吞掉系统缩放
        self.gtk_settings = FakeGtkSettings(144 * 1024)
        ui_zoom.Gtk = make_gtk(self.gtk_settings)
        ui_zoom.UIZoomManager.init(self.prefs)
        ui_zoom.UIZoomManager.zoom_in()
        self.assertEqual(self.gtk_settings.dpi, int(round(144 * 1024 * 1.1)))
        ui_zoom.UIZoomManager.reset()
        self.assertEqual(self.gtk_settings.dpi, 144 * 1024)

    def test_bounds_stop_at_limits(self):
        ui_zoom.UIZoomManager.init(self.prefs)
        for _ in range(40):
            ui_zoom.UIZoomManager.zoom_in()
        top = zoom_math.level_from_index(zoom_math.K_MAX)
        self.assertEqual(ui_zoom.UIZoomManager.zoom_level, top)
        self.assertFalse(ui_zoom.UIZoomManager.can_zoom_in())
        self.assertTrue(ui_zoom.UIZoomManager.can_zoom_out())
        for _ in range(80):
            ui_zoom.UIZoomManager.zoom_out()
        bottom = zoom_math.level_from_index(zoom_math.K_MIN)
        self.assertEqual(ui_zoom.UIZoomManager.zoom_level, bottom)
        self.assertFalse(ui_zoom.UIZoomManager.can_zoom_out())
        self.assertTrue(ui_zoom.UIZoomManager.can_zoom_in())

    def test_full_roundtrip_lands_exactly_on_default(self):
        # 阶梯范围内（9 步到顶）in/out 往返恰回 100%，dpi 同步写回基准
        ui_zoom.UIZoomManager.init(self.prefs)
        for _ in range(9):
            ui_zoom.UIZoomManager.zoom_in()
        for _ in range(9):
            ui_zoom.UIZoomManager.zoom_out()
        self.assertEqual(ui_zoom.UIZoomManager.zoom_level, 1.0)
        self.assertFalse(ui_zoom.UIZoomManager.is_zoomed())
        self.assertEqual(self.gtk_settings.dpi, 96 * 1024)

    def test_noop_at_bounds_does_not_persist(self):
        # 已在顶端时再 zoom_in：级别不变，不写 dpi、不落盘
        ui_zoom.UIZoomManager.init(self.prefs)
        top = zoom_math.level_from_index(zoom_math.K_MAX)
        ui_zoom.UIZoomManager.zoom_level = top
        writes_before = len(self.prefs.writes)
        dpi_writes_before = len(self.gtk_settings.written)
        ui_zoom.UIZoomManager.zoom_in()
        self.assertEqual(ui_zoom.UIZoomManager.zoom_level, top)
        self.assertEqual(len(self.prefs.writes), writes_before)
        self.assertEqual(len(self.gtk_settings.written), dpi_writes_before)

    def test_missing_gtk_settings_degrades_gracefully(self):
        # 无 Display（headless）：读不到 Gtk.Settings → 不崩溃，倍率照常维护
        ui_zoom.Gtk = make_gtk(None)
        ui_zoom.UIZoomManager.init(self.prefs)
        ui_zoom.UIZoomManager.zoom_in()
        self.assertAlmostEqual(ui_zoom.UIZoomManager.zoom_level, 1.1)
        self.assertAlmostEqual(self.prefs.values['ui_zoom_level'], 1.1, places=6)

    def test_no_settings_persists_nothing(self):
        # init 未注入 settings（极端防御路径）：zoom 仍可工作，只是不落盘
        ui_zoom.UIZoomManager.init(None)
        ui_zoom.UIZoomManager.zoom_in()
        self.assertAlmostEqual(ui_zoom.UIZoomManager.zoom_level, 1.1)


class TestUIZoomLazyBootstrap(unittest.TestCase):
    '''惰性自举：即使 setzer.in（meson configure_file 模板）的 init() 调用因
    入口脚本陈旧而未执行，缩放也必须真生效（不能只变百分比）。'''

    def setUp(self):
        reset_manager_state()
        self.gtk_settings = FakeGtkSettings(96 * 1024)
        self.prefs = FakePreferences()
        self.display = FakeDisplay()
        self._orig_gtk = ui_zoom.Gtk
        self._orig_gdk = ui_zoom.Gdk
        # 默认堵住 ServiceLocator 兜底路径，避免单测写用户配置（各例按需改）
        self._orig_locate = ui_zoom.UIZoomManager.__dict__['_locate_settings']
        ui_zoom.UIZoomManager._locate_settings = lambda: None
        ui_zoom.Gtk = make_gtk(self.gtk_settings)
        ui_zoom.Gdk = make_gdk(self.display)

    def tearDown(self):
        ui_zoom.Gtk = self._orig_gtk
        ui_zoom.Gdk = self._orig_gdk
        ui_zoom.UIZoomManager._locate_settings = self._orig_locate

    def test_zoom_in_without_init_still_writes_dpi(self):
        ui_zoom.UIZoomManager._locate_settings = lambda: self.prefs
        ui_zoom.UIZoomManager.zoom_in()
        self.assertEqual(self.gtk_settings.dpi, int(round(96 * 1024 * 1.1)))
        self.assertEqual(ui_zoom.UIZoomManager.get_zoom_percent(), '110%')
        self.assertAlmostEqual(self.prefs.values['ui_zoom_level'], 1.1, places=6)

    def test_read_only_entry_restores_persisted_zoom(self):
        # 状态栏/菜单只是读百分比，也应触发自举并恢复上一次的缩放
        ui_zoom.UIZoomManager._locate_settings = lambda: FakePreferences({'ui_zoom_level': 1.21})
        self.assertEqual(ui_zoom.UIZoomManager.get_zoom_percent(), '121%')
        self.assertEqual(self.gtk_settings.dpi, int(round(96 * 1024 * 1.21)))

    def test_lazy_step_from_restored_level_is_relative_to_restored(self):
        # 自举在计算新级别前完成：从持久化的 110% 放大一步得 121%，而非 110%
        ui_zoom.UIZoomManager._locate_settings = lambda: FakePreferences({'ui_zoom_level': 1.1})
        ui_zoom.UIZoomManager.zoom_in()
        self.assertAlmostEqual(ui_zoom.UIZoomManager.zoom_level, 1.21, places=6)
        self.assertEqual(self.gtk_settings.dpi, int(round(96 * 1024 * 1.21)))

    def test_explicit_init_none_does_not_autolocate(self):
        # 显式 init(None) = 故意不落盘，不得被 ServiceLocator 兜底覆盖
        called = []
        ui_zoom.UIZoomManager._locate_settings = lambda: called.append(1) or self.prefs
        ui_zoom.UIZoomManager.init(None)
        ui_zoom.UIZoomManager.zoom_in()
        self.assertEqual(called, [])
        self.assertIsNone(ui_zoom.UIZoomManager._settings)
        self.assertEqual(self.prefs.writes, [])
        # 不接管不影响 dpi 通道：基准仍正常写入
        self.assertEqual(self.gtk_settings.dpi, int(round(96 * 1024 * 1.1)))

    def test_no_display_yet_retries_later(self):
        # 主窗口/Display 未就绪：不固化基准，但倍率与百分比照常
        ui_zoom.UIZoomManager._locate_settings = lambda: self.prefs
        ui_zoom.Gtk = make_gtk(None)
        ui_zoom.UIZoomManager.zoom_in()
        self.assertAlmostEqual(ui_zoom.UIZoomManager.zoom_level, 1.1)
        self.assertFalse(ui_zoom.UIZoomManager._dpi_ready)
        self.assertEqual(self.gtk_settings.written, [])
        # Display 就绪后下一次调用补上基准并接管
        ui_zoom.Gtk = make_gtk(self.gtk_settings)
        ui_zoom.UIZoomManager.zoom_in()
        self.assertTrue(ui_zoom.UIZoomManager._dpi_ready)
        self.assertEqual(self.gtk_settings.written[0], int(round(96 * 1024 * 1.1)))
        self.assertEqual(self.gtk_settings.dpi, int(round(96 * 1024 * 1.21)))

    def test_base_not_recaptured_after_external_dpi_change(self):
        # 接管后基准只读一次：系统 dpi 中途变化不会把我们的写入当成新基准
        ui_zoom.UIZoomManager._locate_settings = lambda: self.prefs
        ui_zoom.UIZoomManager.zoom_in()
        self.gtk_settings.dpi = 144 * 1024      # 外部（如 GNOME 文本缩放）改变
        ui_zoom.UIZoomManager.zoom_in()
        self.assertEqual(self.gtk_settings.dpi, int(round(96 * 1024 * 1.21)))


class TestUIZoomIconCss(unittest.TestCase):
    '''图标 px 的镜像样式表（gtk-xft-dpi 不缩放 CSS px，见 helpers/zoom_css）。'''

    def setUp(self):
        reset_manager_state()
        self.gtk_settings = FakeGtkSettings(96 * 1024)
        self.prefs = FakePreferences()
        self.display = FakeDisplay()
        self._orig_gtk = ui_zoom.Gtk
        self._orig_gdk = ui_zoom.Gdk
        self._orig_raise = FakeCssProvider.raise_on_load
        FakeCssProvider.raise_on_load = False
        ui_zoom.Gtk = make_gtk(self.gtk_settings)
        ui_zoom.Gdk = make_gdk(self.display)

    def tearDown(self):
        ui_zoom.Gtk = self._orig_gtk
        ui_zoom.Gdk = self._orig_gdk
        FakeCssProvider.raise_on_load = self._orig_raise

    def _css(self):
        provider = ui_zoom.UIZoomManager._css_provider
        return provider.texts[-1] if provider is not None else ''

    def test_default_zoom_installs_nothing(self):
        # 100% 零干预：不建 provider、不装 display 级样式
        ui_zoom.UIZoomManager.init(self.prefs)
        ui_zoom.UIZoomManager.is_zoomed()
        self.assertIsNone(ui_zoom.UIZoomManager._css_provider)
        self.assertEqual(FakeStyleContext.added, [])

    def test_zoom_in_installs_scaled_icon_sizes(self):
        ui_zoom.UIZoomManager.init(self.prefs)
        ui_zoom.UIZoomManager.zoom_in()
        css = self._css()
        self.assertIn('* { -gtk-icon-size: 18px; }', css)          # 16 × 1.1
        self.assertIn('.large-icons { -gtk-icon-size: 35px; }', css)  # 32 × 1.1 = 35.2
        self.assertIn('check, radio { -gtk-icon-size: 15px; }', css)   # 14 × 1.1 = 15.4
        self.assertEqual(len(FakeStyleContext.added), 1)
        self.assertEqual(FakeStyleContext.added[0][0], self.display)
        # 必须高于 USER(800)：Setzer 自研样式表也装在 USER，否则压不住
        self.assertGreater(FakeStyleContext.added[0][2], 800)

    def test_repeated_zoom_reuses_single_provider(self):
        # provider 只装一次，刷新靠 load_from_string 换内容（不堆积 display 级 provider）
        ui_zoom.UIZoomManager.init(self.prefs)
        ui_zoom.UIZoomManager.zoom_in()
        ui_zoom.UIZoomManager.zoom_in()
        self.assertEqual(len(FakeStyleContext.added), 1)
        self.assertIn('* { -gtk-icon-size: 19px; }', self._css())  # 16 × 1.21

    def test_reset_uninstalls_provider(self):
        ui_zoom.UIZoomManager.init(self.prefs)
        ui_zoom.UIZoomManager.zoom_in()
        ui_zoom.UIZoomManager.reset()
        self.assertEqual(len(FakeStyleContext.removed), 1)
        self.assertIsNone(ui_zoom.UIZoomManager._css_provider)
        self.assertFalse(ui_zoom.UIZoomManager._css_installed)
        # 文字缩放同步交还系统（原始 dpi 原样写回）
        self.assertEqual(self.gtk_settings.dpi, 96 * 1024)

    def test_app_css_declarations_are_mirrored(self):
        # 自研样式（style_gtk.css）里的 48px 图标按同一倍率跟随；font-size
        # 的 em/pt 交给 gtk-xft-dpi，不再镜像以免双重放大。
        ui_zoom.UIZoomManager._app_declarations = (
            ('.sidebar-empty-state image', '-gtk-icon-size', 48.0),
            ('.drop-label', 'font-size', 1.1),
        )
        ui_zoom.UIZoomManager.init(self.prefs)
        ui_zoom.UIZoomManager.zoom_in()
        css = self._css()
        self.assertIn('.sidebar-empty-state image { -gtk-icon-size: 53px; }', css)
        self.assertNotIn('.drop-label', css)
        self.assertNotIn('calc(', css)

    def test_no_display_skips_css_without_breaking_text_zoom(self):
        # headless / 主窗口未建：dpi 照写（Gtk.Settings 可用），CSS 不装
        ui_zoom.Gdk = make_gdk(None)
        ui_zoom.UIZoomManager.init(self.prefs)
        ui_zoom.UIZoomManager.zoom_in()
        self.assertEqual(self.gtk_settings.dpi, int(round(96 * 1024 * 1.1)))
        self.assertEqual(FakeStyleContext.added, [])

    def test_css_parse_failure_degrades_to_text_only_zoom(self):
        # 主题升级导致选择器非法等：图标不随动，文字缩放/百分比/落盘照常
        FakeCssProvider.raise_on_load = True
        ui_zoom.UIZoomManager.init(self.prefs)
        ui_zoom.UIZoomManager.zoom_in()
        self.assertEqual(self.gtk_settings.dpi, int(round(96 * 1024 * 1.1)))
        self.assertAlmostEqual(ui_zoom.UIZoomManager.zoom_level, 1.1)
        self.assertFalse(ui_zoom.UIZoomManager._css_installed)
        self.assertEqual(FakeStyleContext.added, [])


class FakeMonitor(object):
    '''只暴露 get_scale_factor 的 GdkMonitor 伪造。'''

    def __init__(self, scale_factor=1):
        self.scale_factor = scale_factor

    def get_scale_factor(self):
        return self.scale_factor


class FakeMonitorDisplay(FakeDisplay):
    '''带 monitors 列表的 Gdk.Display 伪造（供 Windows 分数缩放探测）。'''

    def __init__(self, scale_factor=1):
        self.monitor = FakeMonitor(scale_factor)

    def get_monitors(self):
        return types.SimpleNamespace(
            get_n_items=lambda: 1,
            get_item=lambda index: self.monitor if index == 0 else None)


class TestWindowsFractionalCompensation(unittest.TestCase):
    '''Windows 分数缩放：system_scale = (dpix / 96) / GTK 整数 scale_factor。

    只模拟探测输入（Gdk monitor 的整数缩放因子 + win_dpi.system_dpi），
    跨平台可跑；实际 Windows 上 system_dpi 走 ctypes，见 helpers/win_dpi.py。
    '''

    def setUp(self):
        reset_manager_state()
        self.gtk_settings = FakeGtkSettings(96 * 1024)
        self.prefs = FakePreferences()
        self.display = FakeMonitorDisplay(1)
        self._orig_gtk = ui_zoom.Gtk
        self._orig_gdk = ui_zoom.Gdk
        self._orig_system_dpi = ui_zoom.win_dpi.system_dpi
        self._orig_load_theme_css = ui_zoom.UIZoomManager.__dict__['_load_theme_css']
        self._orig_load_app_css = ui_zoom.UIZoomManager.__dict__['_load_app_css']
        ui_zoom.Gtk = make_gtk(self.gtk_settings)
        ui_zoom.Gdk = make_gdk(self.display)
        ui_zoom.win_dpi.system_dpi = lambda: 144

    def tearDown(self):
        ui_zoom.Gtk = self._orig_gtk
        ui_zoom.Gdk = self._orig_gdk
        ui_zoom.win_dpi.system_dpi = self._orig_system_dpi
        ui_zoom.UIZoomManager._load_theme_css = self._orig_load_theme_css
        ui_zoom.UIZoomManager._load_app_css = self._orig_load_app_css

    def test_150_percent_scales_default_zoom(self):
        # 用户倍率仍是 100%，实际写入的 dpi 与图标 CSS 补到 1.5×
        ui_zoom.UIZoomManager.init(self.prefs)
        self.assertAlmostEqual(ui_zoom.UIZoomManager.system_scale, 1.5)
        self.assertEqual(self.gtk_settings.dpi, 144 * 1024)
        self.assertEqual(self.gtk_settings.written, [144 * 1024])
        self.assertAlmostEqual(ui_zoom.UIZoomManager.get_zoom_level(), 1.5)
        self.assertEqual(ui_zoom.UIZoomManager.get_zoom_percent(), '100%')
        self.assertFalse(ui_zoom.UIZoomManager.is_zoomed())
        css = ui_zoom.UIZoomManager._css_provider.texts[-1]
        self.assertIn('* { -gtk-icon-size: 24px; }', css)  # 16 × 1.5
        self.assertEqual(len(FakeStyleContext.added), 1)

    def test_reset_keeps_system_compensation(self):
        ui_zoom.UIZoomManager.init(self.prefs)
        ui_zoom.UIZoomManager.zoom_in()
        self.assertEqual(self.gtk_settings.dpi,
                         int(round(96 * 1024 * 1.5 * 1.1)))
        self.assertEqual(ui_zoom.UIZoomManager.get_zoom_percent(), '110%')
        ui_zoom.UIZoomManager.reset()
        # 回到的是「系统缩放 150%」而不是 1×：不能写回 96×1024
        self.assertEqual(self.gtk_settings.dpi, 144 * 1024)
        self.assertEqual(ui_zoom.UIZoomManager.get_zoom_percent(), '100%')
        self.assertFalse(ui_zoom.UIZoomManager.is_zoomed())
        self.assertIsNotNone(ui_zoom.UIZoomManager._css_provider)

    def test_saved_user_zoom_multiplies_system_scale(self):
        ui_zoom.UIZoomManager.init(FakePreferences({'ui_zoom_level': 1.1}))
        self.assertEqual(self.gtk_settings.dpi,
                         int(round(96 * 1024 * 1.5 * 1.1)))
        self.assertAlmostEqual(ui_zoom.UIZoomManager.get_zoom_level(), 1.5 * 1.1)

    def test_system_text_dpi_is_normalized_to_96_baseline(self):
        # 入口脚本未能压回 96 时，GTK 原始默认是系统 DPI（144×1024）；
        # 补偿前先归一到 96 基线，避免 144×1024 再乘 1.5 变成 2.25×。
        self.gtk_settings = FakeGtkSettings(144 * 1024)
        ui_zoom.Gtk = make_gtk(self.gtk_settings)
        ui_zoom.UIZoomManager.init(self.prefs)
        self.assertEqual(self.gtk_settings.dpi, 144 * 1024)

    def test_integer_200_percent_needs_no_compensation(self):
        # 192 dpi @ scale_factor 2：GTK 自己放大 2×，不重复补偿
        self.display.monitor.scale_factor = 2
        ui_zoom.win_dpi.system_dpi = lambda: 192
        ui_zoom.UIZoomManager.init(self.prefs)
        self.assertEqual(ui_zoom.UIZoomManager.system_scale, 1.0)
        self.assertEqual(self.gtk_settings.written, [])
        self.assertIsNone(ui_zoom.UIZoomManager._css_provider)

    def test_250_percent_only_compensates_fraction(self):
        # 240 dpi @ scale_factor 2 → 2.5 / 2 = 1.25，只补小数部分
        self.display.monitor.scale_factor = 2
        ui_zoom.win_dpi.system_dpi = lambda: 240
        ui_zoom.UIZoomManager.init(self.prefs)
        self.assertAlmostEqual(ui_zoom.UIZoomManager.system_scale, 1.25)
        self.assertEqual(self.gtk_settings.dpi, 120 * 1024)  # 96 × 1.25
        self.assertAlmostEqual(ui_zoom.UIZoomManager.get_zoom_level(), 1.25)

    def test_missing_monitor_info_falls_back_to_one(self):
        # 既有单测的 FakeDisplay 无 get_monitors：探测失败回落 1.0，不触碰 dpi
        ui_zoom.Gdk = make_gdk(FakeDisplay())
        ui_zoom.UIZoomManager.init(self.prefs)
        self.assertEqual(ui_zoom.UIZoomManager.system_scale, 1.0)
        self.assertEqual(self.gtk_settings.written, [])

    def test_geometry_css_mirrors_theme_and_app_css(self):
        # 按钮高度/内边距等几何量随有效倍率整表放大，而非只放大文字图标
        self._use_fake_sources()
        ui_zoom.UIZoomManager.init(self.prefs)
        theme_provider = ui_zoom.UIZoomManager._theme_css_provider
        app_provider = ui_zoom.UIZoomManager._scaled_app_css_provider
        self.assertIsNotNone(theme_provider)
        self.assertIsNotNone(app_provider)
        self.assertIn('min-height: 36px;', theme_provider.texts[-1])    # 24 × 1.5
        self.assertIn('padding: 8px 15px;', theme_provider.texts[-1])   # 5/10 × 1.5
        self.assertIn('min-height: 51px;', app_provider.texts[-1])      # 34 × 1.5
        self.assertIn('--setzer-spacing-md: 18px;', app_provider.texts[-1])
        # 装载优先级：主题镜像 750（高于 libadwaita 主题）、自研镜像 801
        # （必须高于 800 的自研原表，后者在 WorkspaceView 里更晚装载）、
        # 图标镜像 900；三个 provider 都挂在同一 display 上。
        priorities = {id(p): pr for (_, p, pr) in FakeStyleContext.added}
        self.assertEqual(priorities[id(theme_provider)], 750)
        self.assertEqual(priorities[id(app_provider)], 801)
        self.assertEqual(
            priorities[id(ui_zoom.UIZoomManager._css_provider)], 900)

    def test_geometry_providers_survive_reset_at_fractional_scale(self):
        # reset 在 150% 屏上回到「系统缩放」1.5×，几何镜像仍须保持安装
        self._use_fake_sources()
        ui_zoom.UIZoomManager.init(self.prefs)
        ui_zoom.UIZoomManager.zoom_in()
        ui_zoom.UIZoomManager.reset()
        self.assertIsNotNone(ui_zoom.UIZoomManager._theme_css_provider)
        self.assertIsNotNone(ui_zoom.UIZoomManager._scaled_app_css_provider)
        self.assertIn('min-height: 36px;',
                      ui_zoom.UIZoomManager._theme_css_provider.texts[-1])

    def test_geometry_providers_uninstalled_at_default_level(self):
        # 有效倍率回到 1.0（非 Windows）：图标 + 主题 + 自研三个 provider 全卸
        self._use_fake_sources()
        ui_zoom.win_dpi.system_dpi = lambda: 96
        self.display.monitor.scale_factor = 1
        ui_zoom.UIZoomManager.init(self.prefs)
        ui_zoom.UIZoomManager.zoom_in()
        self.assertIsNotNone(ui_zoom.UIZoomManager._theme_css_provider)
        ui_zoom.UIZoomManager.reset()
        self.assertIsNone(ui_zoom.UIZoomManager._css_provider)
        self.assertIsNone(ui_zoom.UIZoomManager._theme_css_provider)
        self.assertIsNone(ui_zoom.UIZoomManager._scaled_app_css_provider)
        self.assertEqual(len(FakeStyleContext.removed), 3)

    def _use_fake_sources(self):
        ui_zoom.UIZoomManager._load_theme_css = staticmethod(
            lambda: '.t { min-height: 24px; padding: 5px 10px; }')
        ui_zoom.UIZoomManager._load_app_css = staticmethod(
            lambda: '.a { min-height: 34px; --setzer-spacing-md: 12px; }')

    def test_scale_px_follows_effective_level(self):
        # Python 侧 layout 像素（spacing/margin/measurement 预算）按总倍率换算
        ui_zoom.UIZoomManager.init(self.prefs)
        self.assertEqual(ui_zoom.UIZoomManager.scale_px(22), 33)  # 1.5×
        self.assertEqual(ui_zoom.UIZoomManager.scale_px(12), 18)
        self.assertEqual(ui_zoom.UIZoomManager.scale_px(0), 0)
        self.assertEqual(ui_zoom.UIZoomManager.scale_px(-1), -2)  # 半数远离零


class TestUIZoomObservers(unittest.TestCase):
    '''倍率变化的副作用回调（FontManager 靠它重发编辑器字号 CSS）。'''

    def setUp(self):
        reset_manager_state()
        self.gtk_settings = FakeGtkSettings(96 * 1024)
        self.prefs = FakePreferences()
        self.display = FakeDisplay()
        self._orig_gtk = ui_zoom.Gtk
        self._orig_gdk = ui_zoom.Gdk
        ui_zoom.Gtk = make_gtk(self.gtk_settings)
        ui_zoom.Gdk = make_gdk(self.display)
        self.calls = []

    def tearDown(self):
        ui_zoom.Gtk = self._orig_gtk
        ui_zoom.Gdk = self._orig_gdk

    def test_observer_called_with_new_level(self):
        ui_zoom.UIZoomManager.add_observer(self.calls.append)
        ui_zoom.UIZoomManager.init(self.prefs)
        ui_zoom.UIZoomManager.zoom_in()
        ui_zoom.UIZoomManager.zoom_in()
        self.assertEqual(len(self.calls), 2)
        self.assertAlmostEqual(self.calls[0], 1.1, places=6)
        self.assertAlmostEqual(self.calls[1], 1.21, places=6)

    def test_noop_does_not_notify(self):
        ui_zoom.UIZoomManager.init(self.prefs)
        ui_zoom.UIZoomManager.add_observer(self.calls.append)
        ui_zoom.UIZoomManager.reset()
        self.assertEqual(self.calls, [])

    def test_restored_zoom_notifies_at_init(self):
        # 启动恢复非 100% 也要通知（编辑器 CSS 需在首帧就乘上倍率）
        ui_zoom.UIZoomManager.add_observer(self.calls.append)
        ui_zoom.UIZoomManager.init(FakePreferences({'ui_zoom_level': 1.21}))
        self.assertEqual(len(self.calls), 1)
        self.assertAlmostEqual(self.calls[0], 1.21, places=6)

    def test_broken_observer_does_not_break_zoom(self):
        def broken(level):
            raise RuntimeError('main window not ready')
        ui_zoom.UIZoomManager.add_observer(broken)
        ui_zoom.UIZoomManager.add_observer(self.calls.append)
        ui_zoom.UIZoomManager.init(self.prefs)
        ui_zoom.UIZoomManager.zoom_in()
        self.assertAlmostEqual(ui_zoom.UIZoomManager.zoom_level, 1.1)
        self.assertEqual(len(self.calls), 1)

    def test_add_observer_is_idempotent(self):
        ui_zoom.UIZoomManager.add_observer(self.calls.append)
        ui_zoom.UIZoomManager.add_observer(self.calls.append)
        self.assertEqual(len(ui_zoom.UIZoomManager._observers), 1)


class TestFixedWindowSizesScale(unittest.TestCase):
    '''弹窗固定宽高必须是设计稿基准值，统一经 UIZoomManager.scale_px 换算。'''

    def test_numeric_dialog_sizes_go_through_scale_px(self):
        import ast
        from pathlib import Path
        root = Path(__file__).resolve().parents[2] / 'setzer'
        attrs = {'set_content_width', 'set_content_height', 'set_default_size'}
        offenders = []
        for path in root.rglob('*.py'):
            tree = ast.parse(path.read_text(encoding='utf-8'))
            for node in ast.walk(tree):
                if not (isinstance(node, ast.Call)
                        and isinstance(node.func, ast.Attribute)
                        and node.func.attr in attrs):
                    continue
                if any(isinstance(arg, ast.Constant)
                       and isinstance(arg.value, int)
                       for arg in node.args):
                    offenders.append(
                        f'{path.relative_to(root)}:{node.lineno}')
        self.assertEqual(offenders, [])

    def test_preferences_dialog_scales_content_width_and_clamps(self):
        from pathlib import Path
        root = Path(__file__).resolve().parents[2] / 'setzer'
        view = (root / 'dialogs/preferences/preferences_viewgtk.py').read_text(
            encoding='utf-8')
        self.assertIn(
            'scale_preferences_dialog_on_map(self, self.DESIGN_CONTENT_WIDTH)',
            view)
        offenders = [str(path.relative_to(root))
                     for path in root.rglob('*.py')
                     if path.name != 'clamp.py'
                     and 'Adw.PreferencesPage()' in path.read_text(encoding='utf-8')]
        self.assertEqual(offenders, [])

    def test_scale_adw_clamps_uses_design_value_without_compounding(self):
        import types
        from setzer.helpers import clamp as clamp_helpers

        class FakeClamp:
            def __init__(self, maximum=600, threshold=400):
                self.maximum = maximum
                self.threshold = threshold
            def get_maximum_size(self):
                return self.maximum
            def set_maximum_size(self, value):
                self.maximum = value
            def get_tightening_threshold(self):
                return self.threshold
            def set_tightening_threshold(self, value):
                self.threshold = value
            def get_first_child(self):
                return None

        repo = sys.modules['gi.repository']
        orig_adw = getattr(repo, 'Adw', None)
        repo.Adw = types.SimpleNamespace(Clamp=FakeClamp)
        old_system = ui_zoom.UIZoomManager.system_scale
        old_zoom = ui_zoom.UIZoomManager.zoom_level
        try:
            ui_zoom.UIZoomManager.system_scale = 1.5
            ui_zoom.UIZoomManager.zoom_level = 1.0
            clamp = FakeClamp()
            clamp_helpers.scale_adw_clamps(clamp)
            self.assertEqual((clamp.maximum, clamp.threshold), (900, 600))
            ui_zoom.UIZoomManager.zoom_level = 1.1
            clamp_helpers.scale_adw_clamps(clamp)
            self.assertEqual((clamp.maximum, clamp.threshold), (990, 660))
        finally:
            ui_zoom.UIZoomManager.system_scale = old_system
            ui_zoom.UIZoomManager.zoom_level = old_zoom
            if orig_adw is None:
                delattr(repo, 'Adw')
            else:
                repo.Adw = orig_adw

    def test_preferences_dialog_map_skips_redundant_clamp_walk(self):
        '''map 每次呈现都触发；倍率没变时不应再遍历整棵控件树。'''
        from setzer.helpers import clamp as clamp_helpers

        calls = []
        original = clamp_helpers.scale_adw_clamps
        old_system = ui_zoom.UIZoomManager.system_scale
        old_zoom = ui_zoom.UIZoomManager.zoom_level
        clamp_helpers.scale_adw_clamps = lambda root: calls.append(root)

        class FakeDialog:
            def __init__(self):
                self.width = 0
                self.handlers = {}

            def get_content_width(self):
                return self.width

            def set_content_width(self, width):
                self.width = width

            def get_child(self):
                return 'root'

            def connect(self, signal, callback):
                self.handlers[signal] = callback

        try:
            ui_zoom.UIZoomManager.system_scale = 1.0
            ui_zoom.UIZoomManager.zoom_level = 1.0
            dialog = FakeDialog()
            clamp_helpers.scale_preferences_dialog_on_map(dialog, 640)
            self.assertEqual(calls, ['root'])
            self.assertEqual(dialog.width, 640)
            dialog.handlers['map'](dialog)
            self.assertEqual(calls, ['root'])
            ui_zoom.UIZoomManager.zoom_level = 1.1
            dialog.handlers['map'](dialog)
            self.assertEqual(len(calls), 2)
            self.assertEqual(dialog.width, ui_zoom.UIZoomManager.scale_px(640))
        finally:
            clamp_helpers.scale_adw_clamps = original
            ui_zoom.UIZoomManager.system_scale = old_system
            ui_zoom.UIZoomManager.zoom_level = old_zoom

    def test_scale_px_never_wraps_int_max_sentinel(self):
        import re
        from pathlib import Path
        root = Path(__file__).resolve().parents[2] / 'setzer'
        pattern = re.compile(
            r'scale_px\s*\(\s*(?:2147483647|G_MAXINT|G_MAXINT32|0x7fffffff)')
        offenders = []
        for path in root.rglob('*.py'):
            text = path.read_text(encoding='utf-8')
            if pattern.search(text):
                offenders.append(str(path.relative_to(root)))
        self.assertEqual(offenders, [])

    def test_scheme_preview_scales_gtksource_hardcoded_dimensions(self):
        from pathlib import Path
        root = Path(__file__).resolve().parents[2]
        page = (root / 'setzer/dialogs/preferences/pages/page_editor.py').read_text(
            encoding='utf-8')
        # 所有预览都必须经统一构造入口，由它换算 C 侧硬编码的 120 宽与 9/6 边距。
        self.assertEqual(
            page.count('GtkSource.StyleSchemePreview.new('), 1)
        self.assertIn(
            'child.set_size_request(UIZoomManager.scale_px(120), -1)', page)
        self.assertIn('child.set_left_margin(UIZoomManager.scale_px(9))', page)
        self.assertIn('child.set_top_margin(UIZoomManager.scale_px(6))', page)
        css = (root / 'data/resources/style_gtk.css').read_text(encoding='utf-8')
        self.assertIn(
            'GtkSourceStyleSchemePreview textview text {\n    font-size: 4px;\n    line-height: 8px;',
            css)
        self.assertIn(
            'GtkSourceStyleSchemePreview textview border.left gutter {\n    padding-left: 2px;',
            css)


if __name__ == '__main__':
    unittest.main()
