# Copyright (C) 2026-present Sam-Fic
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.

'''Adw.Clamp 限宽档位（docs/ui-guidelines.md §5.2）。

限宽值属于内容宽度锚点，不进 `--setzer-spacing-*` 六档标度。全库收敛为
三类：官方默认（`Adw.Clamp()` 空构造即 600/400，不写常量）、通用档位
（本模块，NARROW / WIDE）、锚点驱动的特殊值（就地手写并注释，如欢迎页
520 与按钮堆叠 breakpoint 协调）。'''

# 紧凑列表/弹层：对齐 libadwaita demo 的 Boxed Lists 页（先例 preamble 弹窗）。
NARROW = 400
NARROW_THRESHOLD = 300

# 并排双列布局：由并排算术推导，装进更宽的 wizard 对话框
# （先例 document_class 页：348 + 366 + 24 = 738，840px 对话框）。
WIDE = 760
WIDE_THRESHOLD = 520


def scale_adw_clamps(root):
    '''把 widget 子树里的 Adw.Clamp 限宽随 UI 倍率等比放大。

    包括 libadwaita 内部创建的默认 Clamp（PreferencesPage/StatusPage 的
    600/400、PreferencesDialog 标题栏搜索框的 400/300）以及手写 Clamp。
    首次访问时记住设计稿基准值，之后倍率变化可按基准重新换算，避免累计缩放。
    '''
    if root is None:
        return
    from gi.repository import Adw
    from setzer.app.ui_zoom import UIZoomManager

    def visit(widget):
        if isinstance(widget, Adw.Clamp):
            maximum = getattr(widget, '_setzer_design_maximum_size', None)
            if maximum is None:
                maximum = widget.get_maximum_size()
                widget._setzer_design_maximum_size = maximum
            threshold = getattr(
                widget, '_setzer_design_tightening_threshold', None)
            if threshold is None:
                threshold = widget.get_tightening_threshold()
                widget._setzer_design_tightening_threshold = threshold
            if maximum > 0:
                scaled_maximum = UIZoomManager.scale_px(maximum)
                if widget.get_maximum_size() != scaled_maximum:
                    widget.set_maximum_size(scaled_maximum)
            if threshold > 0:
                scaled_threshold = UIZoomManager.scale_px(threshold)
                if widget.get_tightening_threshold() != scaled_threshold:
                    widget.set_tightening_threshold(scaled_threshold)
        child = widget.get_first_child()
        while child is not None:
            visit(child)
            child = child.get_next_sibling()

    visit(root)


def scale_clamp_on_map(clamp):
    '''手写 Clamp 创建完成后立即换算，并在每次映射时刷新（应对 UI 缩放变化）。'''
    scale_adw_clamps(clamp)
    clamp.connect(
        'map',
        lambda widget, *_args: scale_adw_clamps(widget))


def create_scaled_clamp(maximum_size=None, tightening_threshold=None):
    '''构造一个已按当前 UI 倍率换算的 Adw.Clamp。'''
    from gi.repository import Adw
    clamp = Adw.Clamp()
    if maximum_size is not None:
        clamp.set_maximum_size(maximum_size)
    if tightening_threshold is not None:
        clamp.set_tightening_threshold(tightening_threshold)
    scale_clamp_on_map(clamp)
    return clamp


def create_scaled_preferences_page():
    '''Adw.PreferencesPage 内建 600/400 限宽，创建时同步按 UI 倍率换算。'''
    from gi.repository import Adw
    page = Adw.PreferencesPage()
    scale_adw_clamps(page)
    return page


def create_preferences_subpage(title, groups=(), header_end=None, page=None):
    '''构造偏好设置二级页（返回按钮 + 标题栏 + 缩放后的 PreferencesPage）。

    偏好设置里的「查看全部」二级页骨架完全一致（Adw.NavigationPage +
    Adw.ToolbarView + 返回按钮标题栏 + 按当前倍率换算的 PreferencesPage），
    统一由此处生成。``page`` 传入已有实例时原地填充（子类保持自身类层次）；
    ``groups`` 依次加入内容页；``header_end`` 为打包进标题栏右端的可选控件。
    '''
    from gi.repository import Adw
    if page is None:
        page = Adw.NavigationPage()
    page.set_title(title)

    toolbar = Adw.ToolbarView()
    header = Adw.HeaderBar()
    header.set_show_back_button(True)
    header.set_title_widget(Adw.WindowTitle(title=title))
    if header_end is not None:
        header.pack_end(header_end)
    toolbar.add_top_bar(header)

    content = create_scaled_preferences_page()
    for group in groups:
        content.add(group)
    toolbar.set_content(content)
    page.set_child(toolbar)
    return page


def scale_dialog_clamps_on_map(dialog):
    '''给自建 Adw.Dialog 的子树接上 Clamp 缩放（含内建 StatusPage/PreferencesPage）。'''
    scale_adw_clamps(dialog.get_child())
    dialog.connect(
        'map',
        lambda widget, *_args: scale_adw_clamps(widget.get_child()))


def scale_preferences_dialog_on_map(dialog, design_width):
    '''Adw.PreferencesDialog 的 640/400 设计宽与内部 Clamp 随 UI 倍率刷新。

    map 在对话框每次呈现（打开动画第一帧）时都会触发；各页与对话框自身的
    内建 Clamp 在构造时已换算过，倍率没变时跳过整棵控件树的遍历（树里含
    所有隐藏页，规模很大），避免在动画首帧做无谓的 Python 递归。
    '''
    from setzer.app.ui_zoom import UIZoomManager

    applied_key = [None]

    def apply(*_args):
        width = UIZoomManager.scale_px(design_width)
        if dialog.get_content_width() != width:
            dialog.set_content_width(width)
        key = (getattr(UIZoomManager, 'zoom_level', 1.0),
               getattr(UIZoomManager, 'system_scale', 1.0))
        if applied_key[0] == key:
            return
        applied_key[0] = key
        scale_adw_clamps(dialog.get_child())

    apply()
    dialog.connect('map', apply)
