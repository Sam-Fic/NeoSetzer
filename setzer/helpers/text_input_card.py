#!/usr/bin/env python3
# coding: utf-8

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

"""圆角文本输入卡片：多行文本输入框的统一外观。

AI 批注 popover 与「发送到 AI Agent」弹窗的 prompt 编辑区共用同一套
「6% 前景色填充 + 9px 圆角 + 内缩文字」的输入框外观，避免各处各写
一份 CSS 导致观感漂移（旧 popover 直接给 ScrolledWindow 挂 .card，
TextView 自身背景是直角方块，会盖住圆角）。9px 对齐 libadwaita 默认
按钮/输入框圆角——这些卡片周边的控件（对话框按钮等）都是这个值。
Git 页 commit message 输入框除外：它的邻居是 boxed-list 卡片（12px），
见 style_gtk.css 的 .git-commit-message。

用法::

    scrolled = create_text_input_card(text_view, min_height=80, max_height=160)
    box.append(scrolled)

返回值就是包裹 TextView 的 Gtk.ScrolledWindow，调用方负责放进布局。
"""

import gi
gi.require_version('Gtk', '4.0')
from gi.repository import Gtk, Gdk

from setzer.app.ui_zoom import UIZoomManager
from setzer.helpers import zoom_css


VIEW_CSS_CLASS = 'setzer-text-input'
SCROLL_CSS_CLASS = 'setzer-text-input-scroll'

_CSS = '''
textview.setzer-text-input {
    background-color: @setzer_input_fill;
    border: none;
    border-radius: 9px;
}
textview.setzer-text-input:focus,
textview.setzer-text-input:focus-within {
    /* 填充与聚焦环强度统一由 style_gtk.css 的颜色令牌控制。 */
    box-shadow: inset 0 0 0 2px @setzer_focus_ring;
}
/* overshoot/undershoot 提示条画在 ScrolledWindow 边缘、不受子件 overflow
   裁剪，滚动时会溢出圆角外框，因此整体关掉——圆角卡片本身已足够提示
   这是可滚动区域。 */
scrolledwindow.setzer-text-input-scroll overshoot,
scrolledwindow.setzer-text-input-scroll undershoot {
    background-image: none;
    background-color: transparent;
    border: none;
    box-shadow: none;
}
/* 高对比度：6% 填充几乎不可见，补 1px 边框；聚焦环用不透明 accent。 */
@media (prefers-contrast: more) {
    textview.setzer-text-input {
        box-shadow: inset 0 0 0 1px @borders;
    }
    textview.setzer-text-input:focus,
    textview.setzer-text-input:focus-within {
        box-shadow: inset 0 0 0 2px @theme_selected_bg_color;
    }
}
'''

_css_provider = None


def _css_for_current_zoom():
    '''当前缩放下的样式表正文。

    zoom_css.scale_css_lengths 在 100% 时按约定返回空串（调用方据此不装
    provider，原文样式继续生效）。这里没有可依赖的「原文」：本模块的样式表
    只在自己这里装载，喂空串会让卡片彻底失去填充与圆角，变成白底直角方块。
    因此 100% 回落到未缩放的 _CSS。
    '''
    scaled = zoom_css.scale_css_lengths(
        _CSS, UIZoomManager.get_zoom_level())
    return scaled or _CSS


def _load_css(provider, css):
    if hasattr(provider, 'load_from_string'):  # GTK 4.12+，无弃用警告
        provider.load_from_string(css)
    else:
        provider.load_from_data(css.encode())


def _reload_css(level=None):
    '''缩放倍率变化后按新倍率重写 provider（圆角与聚焦环是 px 量）。'''
    if _css_provider is None:
        return
    try:
        _load_css(_css_provider, _css_for_current_zoom())
    except Exception:
        pass


def _ensure_css():
    '''把卡片样式注册到 display（全局只注册一次）。

    display 级 provider 重复 add 会堆积，因此用模块级单例守卫；display
    尚未可用（无 GUI 环境单测）时直接跳过，控件仍可构建，只是没有填充与焦点环。
    '''
    global _css_provider
    if _css_provider is not None:
        return
    display = Gdk.Display.get_default()
    if display is None:
        return
    provider = Gtk.CssProvider()
    _load_css(provider, _css_for_current_zoom())
    Gtk.StyleContext.add_provider_for_display(
        display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    _css_provider = provider
    # provider 只装一次，但里面的 px 几何量要随缩放走，否则圆角与聚焦环
    # 停在首次装载时的倍率。
    UIZoomManager.add_observer(_reload_css)


def style_text_input(text_view, text_margin=12):
    '''把多行输入框样式落实到 text_view 本身，不创建滚动容器。

    适合已经处在唯一主滚动区里的表单：直接调用本函数后再把
    text_view 放进布局，避免为垂直滚动再套一层 ScrolledWindow。
    '''
    _ensure_css()
    for setter in (text_view.set_left_margin, text_view.set_right_margin,
                   text_view.set_top_margin, text_view.set_bottom_margin):
        setter(UIZoomManager.scale_px(text_margin))
    text_view.add_css_class(VIEW_CSS_CLASS)


def create_text_input_card(text_view, min_height=None, max_height=None,
                           min_width=None, hexpand=False, vexpand=False,
                           text_margin=12, hscroll=False):
    '''用圆角卡片外框包住 text_view，返回外层 ScrolledWindow。

    可编辑输入与只读预览（LaTeX 预览、BibTeX 详情等）共用同一外观。

    Args:
        text_view: 待包装的 Gtk.TextView。
        min_height: ScrolledWindow 最小内容高度（None / 0 = 不设）。
        max_height: ScrolledWindow 最大内容高度（None / 0 = 不设）。
        min_width: ScrolledWindow 最小内容宽度（None / 0 = 不设）。
        hexpand / vexpand: 外框是否随容器扩展。
        text_margin: 文字与边框之间的内缩（四边一致），默认 12。
        hscroll: 是否允许横向滚动（WrapMode.NONE 的代码预览需要）。
    '''
    style_text_input(text_view, text_margin=text_margin)

    scrolled = Gtk.ScrolledWindow()
    scrolled.set_policy(
        Gtk.PolicyType.AUTOMATIC if hscroll else Gtk.PolicyType.NEVER,
        Gtk.PolicyType.AUTOMATIC)
    # 把 TextView 的背景裁到圆角内，否则直角背景会盖住外框的四个角。
    scrolled.set_overflow(Gtk.Overflow.HIDDEN)
    scrolled.set_hexpand(hexpand)
    scrolled.set_vexpand(vexpand)
    if min_width:
        scrolled.set_min_content_width(UIZoomManager.scale_px(min_width))
    if min_height:
        scrolled.set_min_content_height(UIZoomManager.scale_px(min_height))
    if max_height:
        scrolled.set_max_content_height(UIZoomManager.scale_px(max_height))
    scrolled.add_css_class(SCROLL_CSS_CLASS)
    scrolled.set_child(text_view)
    return scrolled
