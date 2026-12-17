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

'''光标处 LaTeX 命令的速查（Shift+F1）。

用途：写到 ``\tabular`` 这类命令时，不必离开编辑器去帮助窗口里翻页——
在原地弹一个小 popover 显示「命令名 + 手册页标题/章节 + 打开完整页」。
这是命令面板帮助搜索源的补充：面板适合「我记得名字但不知道在哪」，
速查适合「手已经在命令上」。

锚点：popover 挂在源码视图上，``set_pointing_to`` 需要**控件坐标**，而
``get_iter_location`` 给的是缓冲坐标（不含滚动量），必须经
``helpers/text_view_geometry.iter_widget_rect`` 换算——见
docs/dev/gtk-pitfalls.md §4.4 的坐标一致性要求。不启用逐帧重锚：这是
瞬态速查，滚动或编辑时直接收起（见 ``_close_on_change``），比钉在一个
已经漂走的位置上更诚实。
'''

import gi
gi.require_version('Gtk', '4.0')
from gi.repository import Gtk
from setzer.app.ui_zoom import UIZoomManager

from setzer.helpers import toast
from setzer.helpers.latex_command_at_cursor import command_at_offset
from setzer.helpers.text_view_geometry import iter_widget_rect


class CommandPeek(object):

    def __init__(self, workspace):
        self.workspace = workspace
        self.popover = None
        self._source_view = None
        self._handlers = []

    # ---- 对外入口 ----

    def toggle(self):
        '''Shift+F1：已经弹着就收起，否则在光标处打开。'''
        if self.popover is not None:
            self.popdown()
            return
        self.open()

    def open(self):
        target = self._resolve_target()
        if target is None:
            return
        source_view, insert, name, is_environment = target
        page = self._lookup(name)
        if page is None:
            toast.show(
                _('No help found for {command}').format(
                    command=self._display_name(name, is_environment)),
                timeout=3, key='command_peek_missing')
            return
        self._present(source_view, insert, name, is_environment, page)

    def popdown(self):
        popover = self.popover
        if popover is None:
            return
        popover.popdown()
        # popdown 同步发 closed，正常已由 _on_closed 清理；这里再调一次是
        # 幂等的兜底（例如 popover 尚未 map 完就被要求收起）。
        self._teardown()

    # ---- 解析 ----

    def _resolve_target(self):
        '''返回 (source_view, insert_iter, name, is_environment)；否则 None。'''
        document = self.workspace.get_active_document()
        if document is None or not document.is_latex_document():
            return None
        source_view = getattr(document, 'source_view', None)
        if source_view is None:
            return None
        buffer = source_view.get_buffer()
        insert = buffer.get_iter_at_mark(buffer.get_insert())

        # 只取当前行：控制词不会跨行，环境的 {} 也按同行惯例处理。
        # 扫描整份缓冲会把「按一下快捷键」变成 O(文件大小)。
        line_start = insert.copy()
        line_start.set_line_offset(0)
        line_end = insert.copy()
        line_end.forward_to_line_end()
        line = buffer.get_text(line_start, line_end, False)
        found = command_at_offset(line, insert.get_line_offset())
        if found is None:
            toast.show(_('No LaTeX command at the cursor'),
                       timeout=3, key='command_peek_none')
            return None
        name, is_environment = found
        return source_view, insert, name, is_environment

    def _lookup(self, name):
        '''查手册索引，返回 ``[uri_ending, title, section]``；没有则 None。

        用精确页查找而不是模糊搜索：``\\tabular`` 的模糊结果里会混进同一章节
        下的 ``\\arrayrulewidth`` 之类条目，速查不该把它们当成「这条命令」。
        '''
        help_panel = getattr(self.workspace, 'help_panel', None)
        if help_panel is None:
            return None
        page = help_panel.find_page(name)
        if page is not None:
            return page
        # 索引里没有同名页时退回模糊搜索的头一条：``\aligned`` 只作为 align
        # 环境的一部分出现，能跳到那页仍远好于只弹一句「没找到」。
        pages = help_panel.search_pages(name, limit=1)
        return pages[0] if pages else None

    @staticmethod
    def _display_name(name, is_environment):
        '''展示用的写法：控制词带反斜杠，环境写成 ``\\begin{...}``。'''
        if is_environment:
            return '\\begin{%s}' % name
        return '\\' + name

    # ---- 弹窗 ----

    def _present(self, source_view, insert, name, is_environment, page):
        uri_ending, page_title, section = page
        popover = Gtk.Popover()
        popover.set_autohide(True)
        popover.set_has_arrow(True)
        # 方向交给 GTK：下方放不下时它会翻到光标上方，速查框很矮，
        # 不会出现 §4.4 里那种「贴顶边」的观感问题。
        popover.set_position(Gtk.PositionType.BOTTOM)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=UIZoomManager.scale_px(6))
        box.set_margin_top(UIZoomManager.scale_px(12))
        box.set_margin_bottom(UIZoomManager.scale_px(12))
        box.set_margin_start(UIZoomManager.scale_px(12))
        box.set_margin_end(UIZoomManager.scale_px(12))

        title = Gtk.Label(label=self._display_name(name, is_environment))
        title.add_css_class('heading')
        title.set_xalign(0.0)
        box.append(title)

        # 手册页标题/章节是文档原文（英文），不翻译：硬翻会与页面正文对不上。
        # 索引里两者常常同名（标题 "tabular environment"、章节 "tabular"），
        # 同义时只留一个，别把副标题变成复读。
        if not section or section.lower() == page_title.lower():
            subtitle_text = page_title
        else:
            subtitle_text = '%s — %s' % (page_title, section)
        subtitle = Gtk.Label(label=subtitle_text)
        subtitle.add_css_class('dimmed')
        subtitle.set_xalign(0.0)
        subtitle.set_wrap(True)
        subtitle.set_max_width_chars(36)
        box.append(subtitle)

        open_button = Gtk.Button(label=_('Open Full Page'))
        open_button.set_halign(Gtk.Align.START)
        open_button.add_css_class('flat')
        open_button.connect('clicked', self._on_open_page, uri_ending)
        box.append(open_button)

        popover.set_child(box)
        popover.connect('closed', self._on_closed)
        popover.connect('destroy', self._on_destroy)

        if popover.get_parent() is not None:
            popover.unparent()
        popover.set_parent(source_view)
        popover.set_pointing_to(iter_widget_rect(source_view, insert))

        self.popover = popover
        self._source_view = source_view
        self._close_on_change(source_view)
        popover.popup()

    def _close_on_change(self, source_view):
        '''滚动或编辑即收起：锚点已经不在原处，留着只会指错行。'''
        buffer = source_view.get_buffer()
        self._handlers = [
            (buffer, buffer.connect('changed', self._on_anchor_changed)),
        ]
        for adjustment in (source_view.get_vadjustment(),
                           source_view.get_hadjustment()):
            if adjustment is None:
                continue
            self._handlers.append(
                (adjustment,
                 adjustment.connect('value-changed', self._on_anchor_changed)))

    def _on_anchor_changed(self, *_args):
        self.popdown()

    def _on_open_page(self, button, uri_ending):
        # 先收起速查框再开窗口：帮助窗口在 map 后抢焦点，两者同一帧里
        # 各自 grab_focus 会互相打断。
        self.popdown()
        self.workspace.open_help_window(uri_ending)

    def _on_closed(self, popover):
        self._teardown()

    def _on_destroy(self, popover):
        '''自毁（如文档关闭带走源码视图）时只放手，不再碰已销毁的控件。'''
        self._disconnect_handlers()
        if self.popover is popover:
            self.popover = None
        self._source_view = None

    def _disconnect_handlers(self):
        for emitter, handler_id in self._handlers:
            try:
                emitter.disconnect(handler_id)
            except (TypeError, AttributeError):
                pass
        self._handlers = []

    def _teardown(self):
        popover = self.popover
        if popover is None:
            return
        self.popover = None
        self._disconnect_handlers()
        if popover.get_parent() is not None:
            popover.unparent()
        source_view = self._source_view
        self._source_view = None
        # 焦点回编辑器：收起后继续打字不该落在已销毁的 popover 里。
        if source_view is not None and source_view.get_mapped():
            source_view.grab_focus()
