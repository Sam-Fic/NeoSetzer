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

import gi
gi.require_version('Gtk', '4.0')
from gi.repository import Pango

import json

from setzer.app.ui_zoom import UIZoomManager


class FontManager():

    main_window = None
    default_font_string = None
    font_string = None
    # 干净的基准字号（不含缩放）：在 workspace_presenter.update_font 中设置为
    # 用户偏好或系统默认，永不被 zoom in/out/reset 污染。zoom_level 以此为准计算，
    # 因此能真实反映累计缩放倍率，而非被「缩放后又写回 settings.font_string」所破坏。
    base_font_string = None
    zoom_level = 1.0
    # 保存的编辑器字号缩放倍率：1.0 = 默认。与 font_string 分离，使 system font 模式
    # 下的缩放偏好也能跨重启持久化。
    saved_zoom_level = 1.0
    # 字体缩放范围与步长：原硬编码在 document_controller.py 的 on_scroll 中
    # （6pt 下限、24pt 上限、1.1× 步长）。提取为模块级常量后，document_controller
    # 与未来其他缩放入口（如菜单项）共用同一份定义，避免值漂移。
    FONT_SIZE_MIN_PT = 6
    FONT_SIZE_MAX_PT = 24
    FONT_ZOOM_FACTOR = 1.1
    # 行号区小图标字号档（ui-guidelines §3.3）：取编辑器字体 em 大小的
    # 0.9 倍。整档略小于字号，比 16px UI 图标档更贴近正文的视觉重量；
    # 随字号/DPI/缩放等比变化（默认 11pt @96dpi ≈ 13px）。
    GUTTER_ICON_EM_RATIO = 0.9
    # font_desc 缓存：get_font_desc 被 actions._update_actions_now（每次光标/字体
    # 变化触发）调用做缩放边界检查，原实现每次 Pango.FontDescription.from_string
    # 重新解析 font_string。font_string 仅在 zoom in/out/reset（经
    # propagate_font_setting）时变化，两次变化间结果恒定。在 propagate_font_setting
    # 中重建缓存，get_font_desc 直接返回。调用者只读 get_size()，无修改风险。
    _font_desc = None

    def init(main_window):
        FontManager.main_window = main_window

        FontManager.default_font_string = 'monospace 11'
        FontManager.font_string = 'monospace 11'
        FontManager.base_font_string = 'monospace 11'
        FontManager._font_desc = None
        # 应用缩放（Ctrl+加/减/0）会改 CSS 里的有效字号（见 propagate_font_setting），
        # 倍率一变就要重发样式表。这里登记回调，使 FontManager 不需要被 ui_zoom
        # 反向 import（避免循环依赖）。
        UIZoomManager.add_observer(FontManager.on_app_zoom_changed)

    def on_app_zoom_changed(zoom_level=None):
        '''UIZoomManager 回调：倍率变化后重发编辑器字号 CSS。

        主窗口 / workspace 尚未建好时（启动早期）provider 还不存在，直接放弃：
        真正的样式在 workspace_presenter.update_font 里会按当时的倍率生成。'''
        try:
            if FontManager.main_window is None:
                return
            FontManager.propagate_font_setting()
        except Exception:
            pass

    def propagate_font_setting():
        # font_string 可能已变（zoom in/out/reset），重建缓存供本方法及后续
        # get_font_desc 调用复用。
        FontManager._font_desc = Pango.FontDescription.from_string(FontManager.font_string)
        font_desc = FontManager._font_desc
        font_size = font_desc.get_size() / Pango.SCALE
        font_family = font_desc.get_family()

        # font_family 直接拼进 CSS 字符串存在注入风险（字体名含 " ; } 等会破坏
        # CSS 结构）。虽然 font_family 来自 Pango 解析后的字体名（通常安全），
        # 但 font_string 是用户偏好（settings.json），攻击者若能改 settings 即
        # 可注入恶意 CSS。用 json.dumps 产生双引号包裹 + 反斜杠/控制字符转义
        # 的字符串，JSON 字符串转义是 CSS 字符串转义的子集，安全且无副作用。
        # 例：json.dumps('Monospace') -> '"Monospace"'，直接拼进 font-family: ...。
        quoted_family = json.dumps(font_family)
        # 不要再乘 UIZoomManager 倍率：CSS font-size 的 pt 已经跟随
        # gtk-xft-dpi 缩放（Windows 分数缩放与 Ctrl+加/减都通过该属性驱动），
        # 这里再乘一次会让编辑器字号双重放大（150% 下 12pt 被渲染成 36px
        # 而不是 24px，和按钮/标签明显不成比例）。font_string 与 zoom_level
        # 只表达编辑器自身的 Ctrl+滚轮缩放轴。
        size_text = '{:.4g}pt'.format(font_size)
        data = ('textview.monospace { font-size: ' + size_text + '; font-family: ' + quoted_family + '; }\n'
                'listbox.monospace row, listbox.monospace row label { font-size: ' + size_text + '; font-family: ' + quoted_family + '; }')
        FontManager.main_window.css_provider_font_size.load_from_string(data)

        # zoom_level = 当前（含缩放）字号 / 干净基准字号。
        # 分子：FontManager.get_font_desc()（基于 FontManager.font_string，含缩放）。
        # 分母：FontManager.base_font_string（在 update_font 中设置为用户偏好或系统
        #       默认，永不被缩放动作改写），代表「无缩放」时的基准字号。
        # 以干净基准为准，可正确反映累计缩放；旧实现用 settings.font_string 作分母，
        # 而 zoom 动作会把缩放后的字号写回 settings.font_string，导致分母始终等于上一
        # 步缩放值，缩放百分比被锁死（见 issue：显示一直保持 100%/卡在某一值）。
        base_desc = Pango.FontDescription.from_string(FontManager.base_font_string)
        FontManager.zoom_level = FontManager.get_font_desc().get_size() / base_desc.get_size()

    def get_char_width(text_view, char='A'):
        context = text_view.get_pango_context()
        layout = Pango.Layout.new(context)
        layout.set_text(char, -1)
        char_width, line_height_1 = layout.get_pixel_size()
        return char_width

    def get_line_height(text_view):
        context = text_view.get_pango_context()
        metrics = context.get_metrics()
        return (metrics.get_ascent() + metrics.get_descent()) / Pango.SCALE

    def get_font_size_px(text_view):
        '''当前字体的 em 尺寸（像素），随字号、gtk-xft-dpi 与编辑器缩放变化。

        GTK4 的 PangoContext 字体描述是绝对像素尺寸（例如 CSS 11pt 在
        96dpi 下为 14.667px），get_size() / PANGO_SCALE 直接得到 px。
        行号区小图标字号档（em × 0.9）以此为准（见 ui-guidelines §3.3）。
        字体描述缺失时返回 0，由调用方兜底。'''
        font_desc = text_view.get_pango_context().get_font_description()
        if font_desc is None or font_desc.get_size() <= 0:
            return 0
        return font_desc.get_size() / Pango.SCALE

    def get_gutter_icon_size(text_view):
        '''行号区小图标统一尺寸（px）：字号 em × GUTTER_ICON_EM_RATIO，取整。

        续行符号、折叠箭头、书签与 diff 行号栏共用这一个入口（ui-guidelines §3.3）。
        最低 8px，避免字号异常时图标消失。'''
        return max(8, round(FontManager.get_font_size_px(text_view)
                            * FontManager.GUTTER_ICON_EM_RATIO))

    def get_font_desc():
        if FontManager._font_desc is None:
            FontManager._font_desc = Pango.FontDescription.from_string(FontManager.font_string)
        return FontManager._font_desc

    def get_system_font():
        return FontManager.default_font_string

    def apply_zoom_to_font(base_font_string, zoom_factor):
        '''Apply a zoom factor (e.g., 1.2 for 120%) to a base font string and return
        the resulting font string. This is used when loading the font on startup
        to restore the saved zoom level.'''
        font_desc = Pango.FontDescription.from_string(base_font_string)
        current_size = font_desc.get_size()
        new_size = int(current_size * zoom_factor)
        # Clamp to valid range
        new_size = max(int(FontManager.FONT_SIZE_MIN_PT * Pango.SCALE),
                       min(int(FontManager.FONT_SIZE_MAX_PT * Pango.SCALE), new_size))
        font_desc.set_size(new_size)
        return font_desc.to_string()


