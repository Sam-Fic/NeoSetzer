#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2017-present Robert Griesel
# Copyright (C) 2026-present Sam-Fic
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
# 
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# GNU General Public License for more details.
# 
# You should have received a copy of the GNU General Public License
# along with this program. If not, see <http://www.gnu.org/licenses/>

'''应用级 UI 缩放管理器（Ctrl+加/减/0，及右键菜单缩放按钮）。

机制三部分，缺一不可（实测 GTK 4.22 + libadwaita 1.9）：

1. 文字：GtkSettings:gtk-xft-dpi（单位 1024 × dpi，-1 = 后端默认）。它与 GNOME
   「文本缩放」同源，影响未声明 font-size 的默认字体以及所有 pt/em/% 字号
   （菜单、标签、按钮、编辑器等），这部分随 dpi 自动缩放，不能再手动乘。
2. 图标与显式 px 几何：CSS px 是设备无关量，**不随 dpi 变化**，而 pt/em/%
   字号已经随 gtk-xft-dpi 放大 —— 只写 dpi 会得到「文字变大、图标与 px 组件
   原地不动」的错位。故按同一倍率生成一份镜像样式表（见 helpers/zoom_css），
   以高于 USER 的优先级装载：主题的全部 -gtk-icon-size 声明按倍率取整重写，
   自研样式里的 -gtk-icon-size px 自动抽出镜像；整表 px 几何由
   scale_css_lengths 处理。100% 时不装 provider（与未启用缩放零差异）。
3. 编辑器：字号由 FontManager 以显式 pt 写进 CSS，随 gtk-xft-dpi 自动缩放，
   不要再乘本模块倍率（否则双重放大）；它监听 add_observer 只用于必要时重发
   样式表。

px 几何量（按钮高度、内边距、圆角、标题栏等）由 helpers/zoom_css 的
scale_css_lengths 对主题与自研样式表整表乘倍率，Python 侧布局常量用 scale_px；
pt/em/% 字号随 gtk-xft-dpi 自动缩放，不可重复乘。

与编辑器字号缩放（FontManager，Ctrl+滚轮）正交、可叠加：
编辑器有效字号 = 基准字号 × FontManager.zoom_level × UIZoomManager.zoom_level。

接管原则（尽量少干预系统设置）：
- 恰为 100% 时不写 dpi、不装 provider，系统 DPI / 文本缩放的后续变化仍由系统接管；
- 进入非 100% 时以 init 时读到的原始值为基准（含 Windows 入口强制写的
  96×1024，见 setzer.in），写入 原始值 × 倍率；
- 回到 100% 时把原始值原样写回（保留 -1 哨兵），彻底交还系统。

惰性自举（_ensure_init）：init() 的唯一显式调用点在 setzer.in —— 那是 meson
configure_file 的**模板**，生成的 builddir/setzer[_dev].py 若未重新构建就会是
旧副本（Python 包本身走 PYTHONPATH 实时生效，入口脚本却不会），届时本模块
的 init 从未被调用 → _base_dpi 为 None → _apply() 静默 no-op，表现为「快捷键
有反应、百分比在变、界面缩放纹丝不动」。故所有公开方法都先 _ensure_init()：
未显式 init 时自行从 ServiceLocator 取 Settings、读基准 dpi 并恢复持久化倍率，
使本特性不再依赖入口脚本的新旧。

已知取舍：若用户在应用打开期间修改系统文本缩放/DPI，非 100% 状态下不会
实时跟随（我们的写入会覆盖系统值）；回到 100% 即恢复接管前读到的原始值。

Windows 分数缩放（125% / 150% / 175%…）：GTK4 Win32 后端只按整数除法取
scale_factor（150% → 1×，见 helpers/win_dpi），小数部分由本模块的
system_scale 补偿：有效倍率 = 用户 zoom_level × system_scale，同时作用于
gtk-xft-dpi 与镜像样式表（编辑器/标签的 pt/em 字号随 dpi 自动跟随；帮助
面板的 WebKit CSS 不走 GTK dpi，经 get_zoom_level() 手动乘总倍率）。
此时界面显示/快捷键的百分比仍以用户 zoom_level 计（相对
系统默认 = 100%），reset 回到的是「系统缩放」而不是 1×。整数倍缩放
（200% 等）由 GTK 自己处理，system_scale 为 1.0，不重复补偿。
'''

import math
import os

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Gdk', '4.0')
from gi.repository import Gtk, Gdk

from setzer.helpers import win_dpi, zoom_css, zoom_math

# 镜像样式表的装载优先级：必须高于 USER（Setzer 自己的 style_gtk.css 与
# FontManager 的字号 provider 都装在 USER=800），否则我们的 `*` 兜底值无法
# 压过主题/自研声明。不在模块顶层取常量：gi-free 单测里 Gtk 是个空桩模块。
_USER_CSS_PRIORITY_FALLBACK = 800


class UIZoomManager():

    # 当前缩放倍率（1.0 = 100%）。所有读取方（状态栏、右键菜单、动作
    # enable 判定）统一从这里取值。
    zoom_level = 1.0
    # Windows 分数缩放补偿倍率（1.0 = 无补偿）：GTK 整数 scale_factor 之外的
    # 小数部分，如 150% 屏（144 dpi，scale_factor=1）为 1.5。仅影响实际写入
    # dpi / 镜像样式表的「有效倍率」，不改变用户 zoom_level 的百分比语义。
    system_scale = 1.0
    # init 时注入的 Settings 引用（setzer.in activate() 中传入），持久化用。
    # 未经 init 时由 _locate_settings() 延迟 import ServiceLocator 兜底获取。
    _settings = None
    # init 时读到的原始 gtk-xft-dpi（保留 -1 等哨兵原样）；None = 基准未确定。
    _base_dpi = None
    # 基准 dpi 是否已确定（True 后不再重读，避免把我们自己写的值当基准）。
    _dpi_ready = False
    # 持久化倍率是否已恢复到 zoom_level（与 _dpi_ready 分离：headless 下无
    # Gtk.Settings 时仍要能恢复倍率、维护百分比与落盘，只是不接管 dpi）。
    _level_restored = False
    # 是否被显式 init 过。未 init（入口脚本陈旧）才允许走 ServiceLocator 兜底；
    # 显式 init(None) 表示「故意不落盘」，不得被兜底覆盖。
    _explicit_init = False
    # 图标 px 的镜像样式表 provider（None = 未装载；100% 恒为 None）。
    _css_provider = None
    _css_installed = False
    # 整表几何量镜像的 provider（主题与自研 style_gtk.css 各一份；None = 未装载）。
    _theme_css_provider = None
    _theme_css_installed = False
    _scaled_app_css_provider = None
    _scaled_app_css_installed = False
    # 整表镜像的源文本缓存（None = 还没成功读到；读取失败不缓存，下次重试）。
    _theme_css_text = None
    _app_css_text = None
    # 自研样式表里抽出的可镜像声明（None = 尚未读取；读取失败缓存为空元组）。
    _app_declarations = None
    # 倍率变化后的副作用回调（如 FontManager 重发编辑器字号 CSS）。
    _observers = []

    def add_observer(callback):
        '''登记「缩放倍率变化」回调（幂等）。回收入参为新的 zoom_level。

        持强引用、无反登记接口 ⇒ 只给 FontManager / 工作区级帮助面板这类
        全局单例用，临时控件不要登记。'''
        if callback not in UIZoomManager._observers:
            UIZoomManager._observers.append(callback)

    def get_zoom_level():
        '''当前生效的总倍率 = 用户缩放 × 系统分数缩放补偿。

        供 FontManager / 帮助面板等渲染方使用（顺带触发自举）；界面上的
        百分比、reset 判定仍以用户 zoom_level 为准（见 get_zoom_percent /
        is_zoomed）。'''
        return UIZoomManager.get_effective_level()

    def get_effective_level():
        '''同 get_zoom_level，语义更明确：实际写进 dpi/CSS 的总倍率。'''
        UIZoomManager._ensure_init()
        return UIZoomManager._effective_level()

    def scale_px(value):
        '''把设计稿里的逻辑像素换算成当前有效倍率下的像素（取整、非零保底 1）。

        供 Python 侧必须写死像素的几何量使用（布局 measurement 预算、GtkBox
        spacing、set_margin_*、set_pixel_size 等）：主题与 style_gtk.css 里的
        px 已由 scale_css_lengths 整表放大，这些 API 参数不吃 CSS，需要调用方
        显式换算，否则会出现「控件大了、间距/阈值还是 1×」的错位。
        倍率为 1 时原样返回（取整）。
        '''
        try:
            # 不走公开的 get_effective_level()（它会 _ensure_init 并全局写
            # dpi/装 provider）：布局构建期只想读「已经生效的倍率」，不应在
            # 构造一个控件时触发缩放系统接管（也避免无头/测试环境被真实
            # 桌面 DPI 污染）。生产入口已先 init，这里读到的就是总倍率。
            level = UIZoomManager._effective_level()
        except Exception:
            level = 1.0
        if not math.isfinite(level) or level <= 0 or abs(level - 1.0) < 1e-9:
            return int(value)
        magnitude = int(round(abs(value) * level))
        if value and magnitude == 0:
            magnitude = 1
        return -magnitude if value < 0 else magnitude

    def get_system_scale():
        '''Windows 分数缩放补偿倍率；非 Windows / 整数倍 / 检测失败为 1.0。'''
        UIZoomManager._ensure_init()
        return UIZoomManager.system_scale

    def _effective_level():
        '''不触发自举的内部计算（_ensure_init 自身也调用它）。'''
        return zoom_math.effective_level(
            UIZoomManager.zoom_level, UIZoomManager.system_scale)

    def init(settings=None):
        '''启动时恢复持久化的缩放。须在主窗口创建后调用（Gtk.Settings 需
        已有默认 Display），见 setzer.in 的 activate()。

        幂等，且与惰性自举等价 —— 显式调用只是把基准确定得更早（避免首帧
        后文字突然变大的一次跳变）。'''
        UIZoomManager._explicit_init = True
        UIZoomManager._ensure_init(settings)

    def _ensure_init(injected_settings=None):
        '''惰性完成一次性初始化；任何公开方法调用前都先过这里。'''
        if injected_settings is not None and not UIZoomManager._dpi_ready:
            UIZoomManager._settings = injected_settings
        if UIZoomManager._settings is None and not UIZoomManager._explicit_init:
            UIZoomManager._settings = UIZoomManager._locate_settings()
        if not UIZoomManager._level_restored:
            UIZoomManager._level_restored = True
            UIZoomManager.zoom_level = zoom_math.clamp_level(UIZoomManager._read_saved_level())
        if UIZoomManager._dpi_ready:
            return True
        base = UIZoomManager._read_raw_dpi()
        if base is None:
            # 还没有默认 Display（极早期调用 / headless）：不固化基准，下次再试。
            return False
        UIZoomManager._base_dpi = base
        UIZoomManager._dpi_ready = True
        # Windows 分数缩放补偿：必须在应用倍率之前确定，否则 150% 下默认
        # （用户 100%）会被当成「不接管」而保持 1× 偏小。
        UIZoomManager.system_scale = UIZoomManager._detect_system_scale()
        if UIZoomManager.system_scale > 1.0:
            # GTK Win32 的原始 gtk-xft-dpi 默认是系统 DPI（150% 屏即
            # 144×1024），而补偿的前提是文字基线先回到 GTK 逻辑 1×（96 dpi）。
            # 入口 setzer.in 正常情况下已压回 96，但即使入口脚本陈旧/未执行
            # 也在这里统一按 96 基准，避免 144×1024 再乘 1.5 变成 2.25×。
            UIZoomManager._base_dpi = zoom_math.DEFAULT_DPI
        # 有效倍率为 100%（无用户缩放且无系统补偿）时不接管系统设置（见模块
        # docstring）；否则写入 dpi 与镜像样式表。
        if not zoom_math.is_default(UIZoomManager._effective_level()):
            UIZoomManager._apply()
            UIZoomManager._notify_observers()
        return True

    def _detect_system_scale():
        '''探测 GTK 整数 scale_factor 之外的分数缩放补偿倍率。

        仅 win32 启用（win_dpi.system_dpi() 在其它平台直接返回 None）：
        GTK4 Win32 后端用整数 floor(dpi / 96) 做 surface scale，小数部分需
        应用自己补（见 helpers/win_dpi）。其余平台由 GTK 自己处理分数缩放，
        恒为 1.0。任何一步拿不到真实数据（假 Gtk/Gdk 桩、无 display）都回落
        1.0，不干扰既有行为与单测。'''
        try:
            scale_factor = UIZoomManager._read_gtk_scale_factor()
            if scale_factor is None:
                return 1.0
            dpi = win_dpi.system_dpi()
            return win_dpi.fractional_compensation(dpi, scale_factor)
        except Exception:
            return 1.0

    def _read_gtk_scale_factor():
        '''读取主显示器的 GTK 整数缩放因子；取不到返回 None（区别于 1）。'''
        try:
            display = Gdk.Display.get_default()
            if display is None:
                return None
            monitors = display.get_monitors()
            if monitors is None or monitors.get_n_items() < 1:
                return None
            monitor = monitors.get_item(0)
            factor = int(monitor.get_scale_factor())
            return max(1, factor)
        except Exception:
            return None

    def _locate_settings():
        '''未显式 init 时兜底取 Settings 单例（入口脚本陈旧的场景）。
        延迟 import：保持本模块可被 gi-free 单测直接加载。'''
        try:
            from setzer.app.service_locator import ServiceLocator
            return ServiceLocator.get_settings()
        except Exception:
            return None

    def _read_saved_level():
        if UIZoomManager._settings is None:
            return None
        try:
            return UIZoomManager._settings.get_value('preferences', 'ui_zoom_level')
        except Exception:
            return None

    def zoom_in():
        UIZoomManager._ensure_init()
        UIZoomManager._set_level(zoom_math.next_zoom_in(UIZoomManager.zoom_level))

    def zoom_out():
        UIZoomManager._ensure_init()
        UIZoomManager._set_level(zoom_math.next_zoom_out(UIZoomManager.zoom_level))

    def reset():
        UIZoomManager._ensure_init()
        UIZoomManager._set_level(1.0)

    def is_zoomed():
        '''是否偏离 100%（用于 reset 动作的 enable 判定）。'''
        UIZoomManager._ensure_init()
        return not zoom_math.is_default(UIZoomManager.zoom_level)

    def can_zoom_in():
        UIZoomManager._ensure_init()
        return zoom_math.can_zoom_in(UIZoomManager.zoom_level)

    def can_zoom_out():
        UIZoomManager._ensure_init()
        return zoom_math.can_zoom_out(UIZoomManager.zoom_level)

    def get_zoom_percent():
        '''状态栏 / 右键菜单按钮的当前缩放文本（如 '110%'）。'''
        UIZoomManager._ensure_init()
        return zoom_math.format_percent(UIZoomManager.zoom_level)

    def _set_level(level):
        UIZoomManager._ensure_init()
        level = zoom_math.clamp_level(level)
        if level == UIZoomManager.zoom_level:
            return False
        UIZoomManager.zoom_level = level
        UIZoomManager._apply()
        UIZoomManager._persist()
        UIZoomManager._notify_observers()
        return True

    def _notify_observers():
        for callback in list(UIZoomManager._observers):
            try:
                callback(UIZoomManager.zoom_level)
            except Exception:
                # 副作用失败（如主窗口尚未就绪）不影响缩放本身；该读取方下次
                # 重建样式时自然会拿到正确倍率。
                pass

    def _persist():
        if UIZoomManager._settings is None:
            return
        try:
            # round(…, 6) 消除浮点尾差，避免长期反复缩放后存档值漂移。
            UIZoomManager._settings.set_value(
                'preferences', 'ui_zoom_level', round(UIZoomManager.zoom_level, 6))
        except Exception:
            pass

    def _read_raw_dpi():
        try:
            gtk_settings = Gtk.Settings.get_default()
            if gtk_settings is None:
                return None
            return gtk_settings.get_property('gtk-xft-dpi')
        except Exception:
            return None

    def _apply():
        '''把当前倍率写进 gtk-xft-dpi（文字）与镜像样式表（图标 px、组件 px 几何）；
        100% 时把原始 dpi 原样写回并卸掉 provider。'''
        gtk_settings = None
        try:
            gtk_settings = Gtk.Settings.get_default()
        except Exception:
            pass
        if gtk_settings is not None and UIZoomManager._base_dpi is not None:
            try:
                if zoom_math.is_default(UIZoomManager._effective_level()):
                    gtk_settings.set_property('gtk-xft-dpi', UIZoomManager._base_dpi)
                else:
                    gtk_settings.set_property(
                        'gtk-xft-dpi',
                        zoom_math.effective_dpi(
                            UIZoomManager._base_dpi,
                            UIZoomManager.zoom_level,
                            UIZoomManager.system_scale))
            except Exception:
                # 属性不可写（后端限制）等异常下静默降级：文字缩放不生效，但
                # 百分比指示与持久化照常工作，应用不崩溃。
                pass
        UIZoomManager._apply_icon_zoom()

    def _apply_icon_zoom():
        '''装载/刷新/卸载图标 px 的镜像样式表（见 helpers/zoom_css）。'''
        try:
            display = Gdk.Display.get_default()
        except Exception:
            return
        if display is None:
            return
        css = zoom_css.build_css(
            UIZoomManager._effective_level(), UIZoomManager._load_app_declarations())
        try:
            if not css:
                if UIZoomManager._css_provider is not None:
                    Gtk.StyleContext.remove_provider_for_display(
                        display, UIZoomManager._css_provider)
                UIZoomManager._css_provider = None
                UIZoomManager._css_installed = False
            else:
                if UIZoomManager._css_provider is None:
                    UIZoomManager._css_provider = Gtk.CssProvider()
                # load_from_string 整体替换内容 ⇒ 同一 provider 反复装载即是刷新，
                # 不会堆积 display 级 provider。
                UIZoomManager._css_provider.load_from_string(css)
                if not UIZoomManager._css_installed:
                    Gtk.StyleContext.add_provider_for_display(
                        display, UIZoomManager._css_provider,
                        getattr(Gtk, 'STYLE_PROVIDER_PRIORITY_USER',
                                _USER_CSS_PRIORITY_FALLBACK) + 100)
                    UIZoomManager._css_installed = True
        except Exception:
            # 样式解析失败（主题改名导致选择器非法等）：图标不随动，文字缩放、
            # 百分比与持久化照常。丢弃这个 provider，下次缩放重建。
            UIZoomManager._css_provider = None
            UIZoomManager._css_installed = False
        # 同时把主题与自研样式表的几何量（按钮高度/内边距/圆角/标题栏…）
        # 按同一倍率整表放大，避免「文字大了、控件还是小」。
        UIZoomManager._apply_geometry_zoom(display, UIZoomManager._effective_level())

    def _apply_geometry_zoom(display, level):
        '''整表缩放主题与自研样式表的 px 几何量（见 zoom_css）。'''
        user_priority = getattr(
            Gtk, 'STYLE_PROVIDER_PRIORITY_USER', _USER_CSS_PRIORITY_FALLBACK)
        # 主题镜像在原主题（libadwaita APPLICATION 优先级 600）之上、USER(800)
        # 之下：自研样式对主题的微调仍生效。自研样式镜像必须比原表（同为
        # USER=800）高 1 级：原表在 WorkspaceView 创建时才装载，晚于本模块
        # 初始化，同优先级下后装载者胜出会把 app CSS 的几何量打回 1×。
        # （图标镜像仍以 USER+100=900 压在两者之上。）
        UIZoomManager._sync_geometry_provider(
            display, 'theme', UIZoomManager._load_theme_css(),
            user_priority - 50, level)
        UIZoomManager._sync_geometry_provider(
            display, 'app', UIZoomManager._load_app_css(), user_priority + 1, level)

    def _sync_geometry_provider(display, kind, source_text, priority, level):
        '''按倍率装载/刷新/卸载一份整表几何镜像 provider。'''
        if kind == 'theme':
            provider_attr = '_theme_css_provider'
            installed_attr = '_theme_css_installed'
        else:
            provider_attr = '_scaled_app_css_provider'
            installed_attr = '_scaled_app_css_installed'
        provider = getattr(UIZoomManager, provider_attr)
        installed = getattr(UIZoomManager, installed_attr)
        try:
            scaled = zoom_css.scale_css_lengths(source_text, level)
        except Exception:
            scaled = ''
        try:
            if not scaled:
                if provider is not None:
                    Gtk.StyleContext.remove_provider_for_display(display, provider)
                setattr(UIZoomManager, provider_attr, None)
                setattr(UIZoomManager, installed_attr, False)
                return
            if provider is None:
                provider = Gtk.CssProvider()
                setattr(UIZoomManager, provider_attr, provider)
            provider.load_from_string(scaled)
            if not installed:
                Gtk.StyleContext.add_provider_for_display(display, provider, priority)
                setattr(UIZoomManager, installed_attr, True)
        except Exception:
            # 整表解析失败：几何镜像不生效，但文字/图标缩放与持久化照常。
            setattr(UIZoomManager, provider_attr, None)
            setattr(UIZoomManager, installed_attr, False)

    def _load_theme_css():
        '''读取 libadwaita 当前主题 CSS（Adwaita gresource）；拿不到返回 None。'''
        if UIZoomManager._theme_css_text is not None:
            return UIZoomManager._theme_css_text
        try:
            from gi.repository import Gio
            data = Gio.resources_lookup_data('/org/gnome/Adwaita/styles/gtk.css', 0)
            text = data.get_data().decode('utf-8')
            # 缩放副本由 load_from_string 装载、没有 gresource 基准目录，
            # 相对 url("assets/...") 需补成绝对 URI 才能找到主题自带 SVG。
            UIZoomManager._theme_css_text = zoom_css.resolve_resource_urls(
                text, '/org/gnome/Adwaita/styles')
        except Exception:
            return None
        return UIZoomManager._theme_css_text

    def _load_app_css():
        '''读取自研样式表 style_gtk.css 原文；拿不到返回 None。'''
        if UIZoomManager._app_css_text is not None:
            return UIZoomManager._app_css_text
        try:
            from setzer.app.service_locator import ServiceLocator
            path = os.path.join(ServiceLocator.get_resources_path(), 'style_gtk.css')
            with open(path, encoding='utf-8') as handle:
                UIZoomManager._app_css_text = handle.read()
        except Exception:
            return None
        return UIZoomManager._app_css_text

    def _load_app_declarations():
        '''从自研样式表（style_gtk.css）抽取需镜像的声明，读一次缓存。

        与 workspace_viewgtk 装载的是同一份文件；读不到就只用主题基准表，
        代价是那几处自研图标/字号不随动（不会报错）。'''
        if UIZoomManager._app_declarations is not None:
            return UIZoomManager._app_declarations
        declarations = ()
        try:
            from setzer.app.service_locator import ServiceLocator
            path = os.path.join(ServiceLocator.get_resources_path(), 'style_gtk.css')
            with open(path, encoding='utf-8') as handle:
                declarations = tuple(
                    zoom_css.parse_scalable_declarations(handle.read()))
        except Exception:
            declarations = ()
        UIZoomManager._app_declarations = declarations
        return declarations
