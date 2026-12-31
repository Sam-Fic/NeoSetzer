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

'''长文本省略：路径、文件名等需要保留头尾信息的内容用中间省略。

规则见 docs/ui-guidelines.md「长文本省略」。正文摘录这类只需要开头
信息的内容仍用 END，不经过本模块。
'''

import gi
gi.require_version('Gtk', '4.0')
from gi.repository import Gtk, Pango


def find_label_with_class(widget, css_class):
    '''递归查找带指定 CSS 类的 Gtk.Label。

    Adw.ActionRow / Adw.WindowTitle 把 .title / .subtitle 标签藏在模板
    内部，只能靠遍历子控件取到；它们的 subtitle-lines 属性只支持结尾
    省略，需要拿到标签对象才能改成中间省略。
    '''
    child = widget.get_first_child()
    while child is not None:
        if isinstance(child, Gtk.Label) and child.has_css_class(css_class):
            return child
        found = find_label_with_class(child, css_class)
        if found is not None:
            return found
        child = child.get_next_sibling()
    return None


def ellipsize_middle(label):
    '''单行 + 中间省略：长路径/文件名保留开头与结尾。

    Adw.ActionRow 的 title/subtitle 模板默认 lines=0 且允许换行；只关
    wrap 还不够，显式把 lines 设为 1，避免不同 GTK 版本对 0 的解释
    影响单行高度。
    '''
    label.set_wrap(False)
    label.set_lines(1)
    label.set_ellipsize(Pango.EllipsizeMode.MIDDLE)


def ellipsize_row_subtitle(row):
    '''把 Adw.ActionRow 的副标题改成单行中间省略。

    调用方仍需设置 tooltip，给出完整文本。
    '''
    subtitle = find_label_with_class(row, 'subtitle')
    if subtitle is not None:
        ellipsize_middle(subtitle)


def cap_row_subtitle_width(row, chars=36):
    '''限制偏好行副标题参与布局的自然宽度。

    Adw.ComboRow 的标题盒与右侧下拉共享同一行水平空间。副标题默认
    按整段不换行的宽度上报 natural width，窗口较窄时 Gtk.Box 会按比例
    压缩右侧后缀，把当前选中的下拉值挤成省略号。这里只收窄副标题的
    自然宽度上限；实际显示仍按分配宽度正常换行，文案不截断。
    '''
    subtitle = find_label_with_class(row, 'subtitle')
    if subtitle is not None:
        subtitle.set_max_width_chars(chars)


def _find_descendant(widget, widget_type, css_class):
    child = widget.get_first_child()
    while child is not None:
        if isinstance(child, widget_type) and child.has_css_class(css_class):
            return child
        found = _find_descendant(child, widget_type, css_class)
        if found is not None:
            return found
        child = child.get_next_sibling()
    return None


def _label_natural_width(text):
    label = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END, width_chars=1)
    label.set_label(text)
    return label.measure(Gtk.Orientation.HORIZONTAL, -1).natural


def set_combo_row_value_factory(row):
    '''让 Adw.ComboRow 的当前值不再被提前省略，且不留下多余空白。

    两处默认行为叠在一起会把值挤成省略号：
      1. libadwaita 默认 factory 给标签设了 ellipsize=END、max_width_chars=20
         与 width_chars=1（行内当前值和弹层共用）；
      2. 行内标题/副标题盒 hexpand，空间不足时按比例压缩右侧的当前值列表。
    这里换成不设 max_width_chars 的 factory，并按当前选中项给当前值列表设
    最小宽度（不能用最长选项，否则短值右侧会空出一大块），使其不会被副标题
    挤扁；同时在整行上挂随选中项更新的 tooltip（#current 列表
    can-target=False，挂在内部标签的 tooltip 不可靠）。
    '''
    def setup(factory, list_item):
        label = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END, width_chars=1)
        label.set_valign(Gtk.Align.CENTER)
        list_item.set_child(label)

    def bind(factory, list_item):
        text = list_item.get_item().get_string()
        label = list_item.get_child()
        label.set_label(text)

    factory = Gtk.SignalListItemFactory()
    factory.connect('setup', setup)
    factory.connect('bind', bind)
    row.set_factory(factory)

    def sync_selected(*args):
        item = row.get_selected_item()
        text = item.get_string() if item is not None and hasattr(item, 'get_string') else None
        row.set_tooltip_text(text)
        current = _find_descendant(row, Gtk.ListView, 'inline')
        if current is None:
            return
        if text:
            current.set_size_request(_label_natural_width(text), -1)
        else:
            current.set_size_request(-1, -1)

    row.connect('notify::selected-item', sync_selected)
    sync_selected()


def ellipsize_row_title(row):
    '''把 Adw.ActionRow 的标题改成单行中间省略（文件名等）。'''
    title = find_label_with_class(row, 'title')
    if title is not None:
        ellipsize_middle(title)


def ellipsize_row(row):
    '''标题与副标题都改成单行中间省略。'''
    ellipsize_row_title(row)
    ellipsize_row_subtitle(row)


def ellipsize_window_title_subtitle(title_widget):
    '''把 Adw.WindowTitle 的副标题改成单行中间省略（标题栏里的文档路径）。'''
    ellipsize_row_subtitle(title_widget)


def ellipsize_window_title(title_widget):
    '''Adw.WindowTitle 的标题与副标题都改成单行中间省略。'''
    ellipsize_row(title_widget)
