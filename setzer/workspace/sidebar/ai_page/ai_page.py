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

"""侧栏 AI 页控制器：批注列表 + Agent 终端（工具栏档位切换）。

批注跨所有打开文档收集、按添加顺序平铺，并由批注档内 Current / History
分段标签按是否已发送拆分；行内只留两个主操作按钮（跳转源码 / 发送或重发单条），
编辑、复制提示词、重发上次、查看上次 prompt 与删除收进批注行的右键菜单
（实现路线同 Git 页改动文件行：每行 GestureClick + Gtk.PopoverMenu，
菜单动作注册在 main_window 的 win.* 上）。批注列表与终端两档内容单栈
不同屏展现（同 Git 页 Changes/Commits），工具栏档位是事实源；终端区由
AgentSessions 管理器 + AgentTerminalTabs（一个会话一个标签页）提供，
弹出独立窗口经 workspace.pop_out_agent_terminal / pop_in_agent_terminal，
发送成功经 reveal_terminal 亮出终端。
"""

import os

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Gtk, Adw, Gdk, Gio, GLib, Pango

from setzer.app.ui_zoom import UIZoomManager

from setzer.app.service_locator import ServiceLocator
from setzer.ai_fix.agent_terminal_tabs import AgentTerminalTabs
from setzer.ai_fix.presets import annotation_preset_display_name
from setzer.helpers import a11y
from setzer.helpers.text_input_card import create_text_input_card
from setzer.document.ai_annotations.annotation_badge import (
    BADGE_HEIGHT,
    BADGE_MIN_WIDTH,
    BADGE_STYLE_CLASS,
)
from setzer.document.ai_annotations.annotation_popover import AnnotationPopover
from setzer.widgets.search_highlight import escape_markup
from setzer.workspace.sidebar.ai_page.ai_page_viewgtk import AiPageView


class AiPage(object):

    def __init__(self, workspace):
        self.workspace = workspace
        # 启动时不预建会话：空标签条 + 「No active session」占位卡片，
        # 首次发送（批注 / Build Log / AI 提交）或点「+」才真正建会话。
        self.sessions = workspace.get_agent_sessions()
        self.sender = workspace.get_annotation_sender()
        self.terminal_tabs = AgentTerminalTabs(self.sessions)
        self.view = AiPageView(self.terminal_tabs)
        # 无障碍名；同时为 sidebar_viewgtk.PANEL_SWITCH_OPTIONS 的 _('AI Agent')
        # 提供字面量 msgid（xgettext 据此提取，切换器 tooltip 运行时查表共用）。
        self.view.update_property([Gtk.AccessibleProperty.LABEL], [_('AI Agent')])
        self.popover = AnnotationPopover()

        # 每文档信号连接记录：{document: (model, buffer_handler_id)}。
        # Observable.connect 不返回 id，断开时按回调本身 disconnect。
        self._annotation_handlers = dict()
        # 编辑去抖：buffer changed 后 400ms 合并刷新行号显示。
        self._refresh_idle_id = None

        # 批注行右键菜单：右键命中的 (document, annotation) 与行由回调记录，
        # 菜单动作不带参数，激活时读这两个字段。GtkPopoverMenu 先 closed 再
        # activate，解挂与清空必须延迟到 idle，否则会断开 win.* 动作组查找。
        # 三个菜单项无状态依赖，模型建一次即可所有行共用。
        self._ctx_entry = None
        self._ctx_row = None
        self._ctx_popover = None
        self._row_menu_model = self._build_row_menu_model()
        # 最近一次删除的批注快照 (document, snapshot)，供 Toast 撤销恢复。
        self._last_deleted = None
        self._undo_toast = None
        self._last_prompt_dialog = None

        self.workspace.connect('new_document', self.on_document_list_changed)
        self.workspace.connect('document_removed', self.on_document_list_changed)

        # 内嵌终端开关（preferences.ai_fix_embedded_terminal）：关闭时页内
        # 摘掉 agent 档与终端面板，只留批注；运行时变更同步视图并收回已
        # 弹出的独立窗口（会话不杀，交标签页关闭按钮管理）。
        self._embedded_terminal_enabled = self._read_embedded_setting()
        self.workspace.settings.connect(
            'settings_changed', self.on_settings_changed)
        self.view.set_agent_panel_visible(self._embedded_terminal_enabled)

        self.view.send_all_button.connect('clicked', self.on_send_all_clicked)
        # 切换器绑定 content_stack 自动切页；这里监听栈的可见页变化处理
        # 弹出态回退（点击 agent 档时抬起独立窗口并弹回批注）。
        self.view.content_stack.connect(
            'notify::visible-child-name', self.on_view_toggle)
        self.view.list_toggle.connect('notify::active', self.on_list_toggle)
        # 会话的关闭交给标签页自身的关闭按钮（AgentTerminalTabs）。
        self.terminal_tabs.new_session_button.connect('clicked', self.on_new_session_clicked)
        self.terminal_tabs.pop_button.connect('clicked', self.on_pop_clicked)

        self.rebuild_list()

    # ---- 批注收集 ----

    def _read_embedded_setting(self):
        '''内嵌终端是否可用：开关开启且 VTE typelib 可用。

        与四处路由判断同一判据（VTE_AVAILABLE and embedded），保证页内
        形态与实际落点一致；VTE 缺失时即使开关开着也不建内嵌档。
        '''
        from setzer.ai_fix import agent_session as agent_session_module
        return (agent_session_module.VTE_AVAILABLE
                and bool(self.workspace.settings.get_value(
                    'preferences', 'ai_fix_embedded_terminal')))

    def on_settings_changed(self, settings, parameter):
        section, item, value = parameter
        if section != 'preferences' or item not in (
                'ai_fix_embedded_terminal', None):
            return
        enabled = self._read_embedded_setting()
        if enabled == self._embedded_terminal_enabled:
            return
        self._embedded_terminal_enabled = enabled
        if not enabled:
            # 内嵌关闭：先收回已弹出的独立窗口（面板随之摘出），再从页内
            # 摘掉档位与面板；会话保留在后台。
            if self.terminal_tabs._popped_out:
                self.workspace.pop_in_agent_terminal()
        self.view.set_agent_panel_visible(enabled)

    def _all_entries(self):
        '''[(document, annotation), ...]，跨打开文档、按工作区可见编号排序。'''
        return self.workspace.get_annotation_entries()

    def on_document_list_changed(self, workspace, document):
        if (self._last_deleted is not None
                and self._last_deleted[0] not in self.workspace.open_documents):
            self._last_deleted = None
        self._sync_annotation_signals()
        self.rebuild_list()

    def _sync_annotation_signals(self):
        '''为新文档补连 annotations_changed / buffer changed，移除已关文档。'''
        open_docs = set(self.workspace.open_documents)
        for document in list(self._annotation_handlers):
            if document not in open_docs:
                model, buf_handler = self._annotation_handlers.pop(document)
                model.disconnect('annotations_changed', self.on_annotations_changed)
                try:
                    document.source_buffer.disconnect(buf_handler)
                except (TypeError, KeyError):
                    pass
        for document in self.workspace.open_documents:
            if document in self._annotation_handlers:
                continue
            model = getattr(document, 'ai_annotations', None)
            if model is None:
                continue
            model.connect('annotations_changed', self.on_annotations_changed)
            buf_handler = document.source_buffer.connect('changed', self.on_buffer_changed)
            self._annotation_handlers[document] = (model, buf_handler)

    def on_annotations_changed(self, model):
        self.rebuild_list()

    def on_buffer_changed(self, buffer):
        '''编辑后行号会漂移：去抖刷新列表显示（发送时另行现算）。'''
        if self._refresh_idle_id is None:
            self._refresh_idle_id = GLib.timeout_add(400, self._deferred_rebuild)

    def _deferred_rebuild(self):
        self._refresh_idle_id = None
        self.rebuild_list()
        return False

    # ---- 列表 ----

    def rebuild_list(self):
        self._sync_annotation_signals()
        list_box = self.view.list_box
        while True:
            row = list_box.get_first_child()
            if row is None:
                break
            list_box.remove(row)

        tab = self.view.get_list_tab()
        entries = [entry for entry in self._all_entries()
                   if bool(entry[1].get('sent')) == (tab == 'history')]
        for document, annotation in entries:
            list_box.append(self._build_row(document, annotation))
        self.view.set_has_annotations(bool(entries), tab=tab)

    def on_list_toggle(self, group, pspec=None):
        if group.get_active_name() is not None:
            self.rebuild_list()

    def _build_row(self, document, annotation):
        row = Gtk.ListBoxRow()
        row.document = document
        row.annotation_id = annotation['id']
        row.set_activatable(False)
        model = document.ai_annotations
        tooltip = model.get_tooltip_text(annotation)
        if annotation.get('focus'):
            tooltip += '\n' + _('From a PDF selection')
        row.set_tooltip_text(tooltip)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=UIZoomManager.scale_px(4))
        # 行内上下留白用 sm=6，与侧栏列表行的紧凑节奏一致。
        box.set_margin_top(UIZoomManager.scale_px(6))
        box.set_margin_bottom(UIZoomManager.scale_px(6))
        # 水平内边距对齐 Adw.ActionRow（document structure 行）的 12px。
        box.set_margin_start(UIZoomManager.scale_px(12))
        box.set_margin_end(UIZoomManager.scale_px(12))

        # 行 1：文件名 + 行区间 + 操作按钮
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=UIZoomManager.scale_px(6))
        number = model.get_number(annotation)
        number_label = Gtk.Label(label=str(number))
        number_label.add_css_class(BADGE_STYLE_CLASS)
        number_label.add_css_class('numeric')
        number_label.set_valign(Gtk.Align.CENTER)
        number_label.set_size_request(
            UIZoomManager.scale_px(BADGE_MIN_WIDTH),
            UIZoomManager.scale_px(BADGE_HEIGHT))
        number_label.update_property(
            [Gtk.AccessibleProperty.LABEL],
            [_('AI Annotation {number}').format(number=number)])
        header.append(number_label)
        name = document.get_displayname() or os.path.basename(document.get_filename() or '')
        file_label = Gtk.Label(label=name)
        file_label.add_css_class('caption')
        file_label.set_xalign(0.0)
        file_label.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        # 行 tooltip 是批注内容，不含可能为完整路径的文件名。
        file_label.set_tooltip_text(name)
        header.append(file_label)

        line_range = model.get_line_range(annotation)
        range_text = '{}–{}'.format(*line_range) if line_range else '?'
        lines_label = Gtk.Label(label=_('lines {range}').format(range=range_text))
        lines_label.add_css_class('caption')
        lines_label.add_css_class('dimmed')
        lines_label.set_hexpand(True)
        lines_label.set_xalign(0.0)
        header.append(lines_label)

        # 行内只留两个主操作，避免按钮堆挤占文件名/行号空间；编辑、复制
        # 提示词、删除进右键菜单（见 on_row_right_click）。
        send_tooltip = (_('Resend this annotation')
                        if annotation.get('sent')
                        else _('Send this annotation'))
        for icon, tooltip, callback in (
                ('go-jump-symbolic', _('Jump to source'), self.on_jump_clicked),
                ('mail-send-symbolic', send_tooltip, self.on_send_one_clicked)):
            button = Gtk.Button(icon_name=icon)
            button.add_css_class('flat')
            button.set_tooltip_text(tooltip)
            # 纯图标按钮：无障碍名复用 tooltip 文案（不新增 msgid）。
            button.update_property(
                [Gtk.AccessibleProperty.LABEL], [tooltip])
            button.connect('clicked', callback, row)
            header.append(button)
        box.append(header)

        # 行 2：选区摘录（单行省略）
        snippet = model.get_text(annotation).replace('\n', ' ⏎ ')
        snippet_label = Gtk.Label(label=snippet)
        snippet_label.add_css_class('dimmed')
        snippet_label.add_css_class('caption')
        snippet_label.set_xalign(0.0)
        snippet_label.set_ellipsize(Pango.EllipsizeMode.END)
        snippet_label.set_max_width_chars(36)
        box.append(snippet_label)

        # 行 3：预制提示词 + 用户批注
        preset = annotation_preset_display_name(
            self._presets(), annotation.get('preset')) or None
        comment = (annotation.get('comment') or '').strip()
        request_text = ' · '.join(part for part in (preset, comment) if part)
        if request_text:
            request_label = Gtk.Label(label=request_text)
            request_label.set_xalign(0.0)
            request_label.set_wrap(True)
            request_label.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
            request_label.set_max_width_chars(36)
            box.append(request_label)

        images = annotation.get('images') or []
        if images:
            attachment_row = Gtk.Box(
                orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
            attachment_icon = Gtk.Image(icon_name='mail-attachment-symbolic')
            attachment_icon.set_pixel_size(14)
            attachment_icon.add_css_class('dimmed')
            attachment_row.append(attachment_icon)
            if len(images) == 1:
                attachment_text = _('1 attached image')
            else:
                attachment_text = _('{count} attached images').format(
                    count=len(images))
            attachment_label = Gtk.Label(label=attachment_text)
            attachment_label.add_css_class('caption')
            attachment_label.add_css_class('dimmed')
            attachment_row.append(attachment_label)
            box.append(attachment_row)

        if annotation.get('sent'):
            sent_label = Gtk.Label(label=_('Sent — waiting for the agent'))
            sent_label.add_css_class('caption')
            sent_label.add_css_class('dimmed')
            sent_label.set_xalign(0.0)
            sent_label.set_wrap(True)
            sent_label.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
            box.append(sent_label)

        row.set_child(box)

        # 右键菜单：Gtk.ListBox 没有 Adw.Sidebar 的 menu-model/setup-menu
        # 机制，按行挂 GestureClick（secondary）+ 每次右键新建 PopoverMenu
        # （同 Git 页改动文件行）。CAPTURE 阶段并 CLAIMED，避免右键事件
        # 继续传给行内子控件。
        gesture = Gtk.GestureClick()
        gesture.set_button(Gdk.BUTTON_SECONDARY)
        gesture.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        gesture.connect('pressed', self.on_row_right_click, row)
        row.add_controller(gesture)
        return row

    # ---- 批注行右键菜单 ----

    def _build_row_menu_model(self):
        '''批注行右键菜单模型：编辑/复制一段，删除单独一段（危险项）。

        动作名用 win. 前缀，实际 action 在 main_window 上注册
        （见 _register_context_actions），菜单项激活时按 _ctx_entry 取目标。
        '''
        menu = Gio.Menu()

        edit_section = Gio.Menu()
        edit_section.append_item(Gio.MenuItem.new(
            _('Edit Annotation'), 'win.ai-ann-ctx-edit'))
        edit_section.append_item(Gio.MenuItem.new(
            _('Copy Prompt for This Annotation'), 'win.ai-ann-ctx-copy'))
        menu.append_section(None, edit_section)

        last_section = Gio.Menu()
        last_section.append_item(Gio.MenuItem.new(
            _('Resend Last Sent'), 'win.ai-ann-ctx-resend-last'))
        last_section.append_item(Gio.MenuItem.new(
            _('View Last Prompt'), 'win.ai-ann-ctx-view-prompt'))
        menu.append_section(None, last_section)

        danger_section = Gio.Menu()
        danger_section.append_item(Gio.MenuItem.new(
            _('Delete Annotation'), 'win.ai-ann-ctx-delete'))
        menu.append_section(None, danger_section)

        return menu

    def _register_context_actions(self):
        '''在 main_window 注册 win.ai-ann-ctx-*（带 win. 前缀才能在
        PopoverMenu 里解析到窗口动作组）。

        惰性注册：初始化顺序不确定，且测试环境没有 main_window；首次右键
        时补注册即可。lookup_action 守卫保证重复调用幂等。
        '''
        main_window = ServiceLocator.get_main_window()
        if main_window is None:
            return
        if main_window.lookup_action('ai-ann-ctx-edit') is not None:
            return  # 已经注册过

        def add(name, callback):
            action = Gio.SimpleAction.new(name, None)
            action.connect('activate', callback)
            main_window.add_action(action)

        add('ai-ann-ctx-edit', self._on_ctx_edit)
        add('ai-ann-ctx-copy', self._on_ctx_copy)
        add('ai-ann-ctx-resend-last', self._on_ctx_resend_last)
        add('ai-ann-ctx-view-prompt', self._on_ctx_view_prompt)
        add('ai-ann-ctx-delete', self._on_ctx_delete)

    def on_row_right_click(self, gesture, n_press, x, y, row):
        '''右键按下：记录目标并弹出菜单。n_press != 1（双击第二下）不弹。'''
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        if n_press != 1:
            return
        entry = self._row_entry(row)
        if entry is None:
            return
        self._register_context_actions()
        self._ctx_entry = entry
        self._ctx_row = row
        self._show_row_menu(row, x, y)

    def _show_row_menu(self, row, x, y):
        '''在行上定位并弹出右键菜单；动作激活后延迟解挂并清空目标。'''
        popover = Gtk.PopoverMenu()
        self._ctx_popover = popover
        popover.set_has_arrow(False)
        popover.set_size_request(UIZoomManager.scale_px(288), -1)
        popover.set_menu_model(self._row_menu_model)
        popover.set_parent(row)
        # 与 document structure 右键菜单一致：用 START 水平锚点让菜单
        # 左上角直接对齐光标，动态宽度不影响定位。
        popover.set_halign(Gtk.Align.START)
        rect = Gdk.Rectangle()
        rect.x = int(x)
        rect.y = int(y)
        rect.width = 1
        rect.height = 1
        popover.set_pointing_to(rect)
        popover.connect('map', lambda p: p.grab_focus())
        popover.connect('closed', self._on_row_menu_closed)
        popover.popup()
        return popover

    def _on_row_menu_closed(self, popover):
        # closed 先于菜单项 activate：立即 unparent 会让 win.* action 失效，
        # 立即清空目标则让回调读到 None。统一等当前事件序列结束后再清理。
        GLib.idle_add(self._cleanup_row_menu, popover)

    def _cleanup_row_menu(self, popover):
        if popover.get_parent() is not None:
            popover.unparent()
        # 旧菜单的延迟清理不能误伤已经弹出的新菜单。
        if self._ctx_popover is popover:
            self._ctx_entry = None
            self._ctx_row = None
            self._ctx_popover = None
        return False

    # ---- 行操作 ----

    def _row_entry(self, row):
        document = row.document
        model = getattr(document, 'ai_annotations', None)
        if model is None:
            return None
        annotation = model.get_by_id(row.annotation_id)
        if annotation is None:
            return None
        return (document, annotation)

    def on_jump_clicked(self, button, row):
        entry = self._row_entry(row)
        if entry is None:
            return
        document, annotation = entry
        iters = document.ai_annotations.get_iters(annotation)
        if iters is None:
            return
        self.workspace.set_active_document(document)

        def scroll():
            # 批注区间若落在折叠区内不可见，先展开再落光标与滚动（保留下方
            # 自定义的 0.1 对齐，不套 reveal_line 以免改滚动语义）。
            document.unfold_for_reveal(iters[0].get_line(), iters[-1].get_line())
            document.source_buffer.place_cursor(iters[0])
            view = document.view.source_view
            view.scroll_to_iter(iters[0], 0.1, False, 0.0, 0.0)
            view.grab_focus()
            return False
        GLib.idle_add(scroll)

    def on_send_one_clicked(self, button, row):
        entry = self._row_entry(row)
        if entry is None:
            return
        self.sender.send_annotations([entry])

    def _on_ctx_edit(self, action, parameter):
        '''编辑批注：锚定整行弹出编辑弹窗。

        GtkPopoverMenu 先 closed 再 activate，菜单清理延迟到 idle；编辑弹窗
        再排到其后，避免 grab 冲突。目标与锚点在 activate 时取出，不依赖
        延迟清理后的 _ctx 字段。
        '''
        entry = self._ctx_entry
        row = self._ctx_row
        if entry is None or row is None:
            return
        document, annotation = entry
        self.popover.set_presets(self._presets())
        GLib.idle_add(self._present_edit_popover, row, document, annotation)

    def _present_edit_popover(self, row, document, annotation):
        def on_save(comment, preset, images=None):
            kwargs = {'comment': comment, 'preset': preset}
            if images is not None:
                kwargs['images'] = images
            document.ai_annotations.update(annotation['id'], **kwargs)

        self.popover.present_for(
            row, None,
            comment=annotation.get('comment', ''),
            preset=annotation.get('preset'),
            images=annotation.get('images'),
            on_save_cb=on_save)
        return False

    def _on_ctx_copy(self, action, parameter):
        if self._ctx_entry is None:
            return
        self.sender.copy_prompt([self._ctx_entry])

    def _on_ctx_resend_last(self, action, parameter):
        self.on_resend_last_clicked(None)

    def _on_ctx_view_prompt(self, action, parameter):
        self.on_view_last_prompt_clicked(None)

    def _on_ctx_delete(self, action, parameter):
        if self._ctx_entry is None:
            return
        document, annotation = self._ctx_entry
        model = document.ai_annotations
        snapshot = None
        snapshot_fn = getattr(model, 'snapshot_for_undo', None)
        if callable(snapshot_fn):
            try:
                snapshot = snapshot_fn(annotation['id'])
            except Exception:
                snapshot = None
        model.remove(annotation['id'])
        if snapshot is not None:
            self._last_deleted = (document, snapshot)
            self._show_undo_delete_toast()

    def _show_undo_delete_toast(self):
        try:
            main_window = ServiceLocator.get_main_window()
            if main_window is None or not hasattr(main_window, 'toast_overlay'):
                return
            if self._undo_toast is not None:
                try:
                    self._undo_toast.dismiss()
                except Exception:
                    pass
            toast = Adw.Toast.new(escape_markup(_('Annotation deleted')))
            toast.set_timeout(5)
            toast.set_button_label(_('Undo'))
            toast.connect('button-clicked', self.on_undo_delete_clicked)
            self._undo_toast = toast
            main_window.toast_overlay.add_toast(toast)
        except Exception:
            pass

    # ---- 工具栏动作 ----

    def on_undo_delete_clicked(self, button=None):
        if self._last_deleted is None:
            return
        document, snapshot = self._last_deleted
        self._last_deleted = None
        model = getattr(document, 'ai_annotations', None)
        restore = getattr(model, 'restore', None)
        restored = None
        if (document in self.workspace.open_documents
                and callable(restore)):
            try:
                restored = restore(snapshot)
            except Exception:
                restored = None
        if restored is None:
            self._toast(_('Could not restore the annotation'))

    def on_resend_last_clicked(self, button=None):
        resend = getattr(self.sender, 'resend_last', None)
        if callable(resend):
            resend()

    def on_view_last_prompt_clicked(self, button=None):
        getter = getattr(self.sender, 'last_prompt', None)
        prompt = getter() if callable(getter) else None
        if not prompt:
            self._toast(_('No prompt has been sent yet'))
            return
        self._present_last_prompt_dialog(prompt)

    def _present_last_prompt_dialog(self, prompt):
        main_window = ServiceLocator.get_main_window()
        if main_window is None:
            return
        dialog = Adw.Dialog()
        dialog.set_title(_('Last Prompt'))
        dialog.set_content_width(UIZoomManager.scale_px(560))
        dialog.set_content_height(UIZoomManager.scale_px(480))
        header = Adw.HeaderBar()
        copy_button = Gtk.Button(icon_name='edit-copy-symbolic')
        copy_tooltip = _('Copy Prompt')
        copy_button.set_tooltip_text(copy_tooltip)
        a11y.label_widget(copy_button, copy_tooltip)
        copy_button.connect('clicked', self._copy_last_prompt, prompt)
        header.pack_end(copy_button)
        toolbar_view = Adw.ToolbarView()
        toolbar_view.add_top_bar(header)
        text_view = Gtk.TextView()
        text_view.set_editable(False)
        text_view.set_cursor_visible(False)
        text_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        text_view.set_monospace(True)
        text_view.get_buffer().set_text(prompt)
        # 只读 prompt 预览与「只读代码预览」同类，走统一的输入卡片外观
        # （docs/ui-guidelines.md §4.1），不要裸 TextView 的白底直角块。
        card = create_text_input_card(
            text_view, hexpand=True, vexpand=True, text_margin=12)
        padded = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        for setter in (padded.set_margin_start, padded.set_margin_end,
                       padded.set_margin_top, padded.set_margin_bottom):
            setter(UIZoomManager.scale_px(12))
        padded.append(card)
        toolbar_view.set_content(padded)
        dialog.set_child(toolbar_view)

        def on_closed(dialog_widget):
            if self._last_prompt_dialog is dialog_widget:
                self._last_prompt_dialog = None
        dialog.connect('closed', on_closed)
        self._last_prompt_dialog = dialog
        dialog.present(main_window)

    def _copy_last_prompt(self, button, prompt):
        try:
            display = Gdk.Display.get_default()
            if display is not None:
                display.get_clipboard().set(prompt)
                self._toast(_('Copied to clipboard'))
        except Exception:
            pass

    # ---- 工具栏 ----

    def _presets(self):
        return self.workspace.settings.get_value('preferences', 'ai_annotation_presets') or []

    def on_view_toggle(self, stack, pspec=None):
        '''内容栈可见页变化：终端已弹出时页内只有占位页，点击 agent 档要
        抬起独立窗口并把档位弹回批注（set_active_view 重入本回调切页）。'''
        name = stack.get_visible_child_name()
        if name is None:
            return
        if name == 'agent' and self.terminal_tabs._popped_out:
            self.workspace.pop_out_agent_terminal()  # 已弹出态 → present()
            self.view.set_active_view('annotations')
            return

    def reveal_terminal(self):
        '''发送成功后亮出终端：页内切到终端档（已弹出则由 workspace 抬窗）。

        内嵌终端关闭/不可用时页内没有 agent 档，路由层此时已走外部终端，
        这里不再切档。'''
        if not self.view.has_agent_view():
            return
        if not self.terminal_tabs._popped_out:
            self.view.set_active_view('agent')

    def on_send_all_clicked(self, button):
        entries = [entry for entry in self._all_entries()
                   if not entry[1].get('sent')]
        self.sender.send_annotations(entries)

    def on_new_session_clicked(self, button):
        '''新建会话标签（不打断已有会话）。'''
        document = self.workspace.get_active_document()
        cwd = document.get_dirname() if document is not None else None
        if not cwd:
            self._toast(_('Save the document first'))
            return
        session = self.sessions.new_session()
        success, message = session.ensure_started(cwd)
        self._toast(_('Started a new agent session') if success else message)

    def on_pop_clicked(self, button):
        if self.terminal_tabs._popped_out:
            self.workspace.pop_in_agent_terminal()
        else:
            self.workspace.pop_out_agent_terminal()

    def _toast(self, message):
        try:
            main_window = ServiceLocator.get_main_window()
            if main_window is not None and hasattr(main_window, 'toast_overlay'):
                main_window.toast_overlay.add_toast(
                    Adw.Toast.new(escape_markup(message)))
        except Exception:
            pass
