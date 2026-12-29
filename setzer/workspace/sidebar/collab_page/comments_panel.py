#!/usr/bin/env python3
# coding: utf-8
# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

"""Collaboration 侧栏 Comments 子面板：与 TeXWerk Web UI Comments 对齐。

功能：Open / All 过滤、选区/光标行新建评论（含行级评论）、线程跳转、回复、
解决/重开、编辑/删除消息（首条删除即删除整串线程，带确认）、多选生成 Prompt
（预设模板、复制、发 Chat、生成 AI 批注）。
"""

import os

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gdk, GLib, Gtk, Pango

from setzer.app.ui_zoom import UIZoomManager
from setzer.helpers import a11y
from setzer.helpers.text_input_card import create_text_input_card
from setzer.workspace.sidebar.collab_page.panel_helpers import (
    ContextMenuHelper, copy_text, build_action_menu, clear_box, make_icon_button, make_list_scroller,
    make_menu_button, session_usable, set_menu_action_handler, show_toast)


def _format_time(ts_ms):
    import time
    return time.strftime('%H:%M', time.localtime(ts_ms / 1000.0)) if ts_ms else ''


def _quote_preview(text, limit=160):
    clean = ' '.join((text or '').split())
    if len(clean) > limit:
        return '“' + clean[:limit] + '…”'
    return '“' + clean + '”' if clean else ''


class CommentThreadCard(Gtk.ListBoxRow):
    """内嵌评论线程行：与兄弟页 boxed-list 列表行同款内边距（上下 6、左右 12），消息编辑/删除放右键菜单。"""

    def __init__(self, thread, on_jump, on_resolve, on_reply, on_edit, on_delete, on_select, is_selected=False):
        super().__init__()
        # 标准 boxed-list 可激活行：悬停/按下反馈（组件库 3% / 8% 前景叠加）与
        # 键盘回车激活由 libadwaita + GtkListBox 原生提供，整行点击走 row-activated。
        self.set_activatable(True)
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.set_child(outer)
        inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=UIZoomManager.scale_px(6))
        inner.set_margin_top(UIZoomManager.scale_px(6))      # --setzer-spacing-sm
        inner.set_margin_bottom(UIZoomManager.scale_px(6))   # --setzer-spacing-sm
        inner.set_margin_start(UIZoomManager.scale_px(12))   # --setzer-spacing-md（对齐 Adw.ActionRow 12px 内边距）
        inner.set_margin_end(UIZoomManager.scale_px(12))     # --setzer-spacing-md
        outer.append(inner)

        self.thread_id = thread.get('id')
        self._thread = thread
        self._on_jump = on_jump
        self._on_resolve = on_resolve
        self._on_reply = on_reply
        self._on_edit = on_edit
        self._on_delete = on_delete
        self._on_select = on_select
        self._sig = None
        self._updating_select = False
        self._editing = False

        head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=UIZoomManager.scale_px(6))
        self.select_check = Gtk.CheckButton()
        self.select_check.set_valign(Gtk.Align.CENTER)
        self.select_check.set_active(bool(is_selected))
        self.select_check.set_tooltip_text(_('Select this comment for a prompt'))
        a11y.label_widget(self.select_check, _('Select comment {id}').format(id=self.thread_id or ''))
        self.select_check.connect('toggled', self._on_select_toggled)
        head.append(self.select_check)

        # 标题只做普通文字标签，不再是小按钮；整行点击跳转到对应源码位置。
        self._loc_label = Gtk.Label(xalign=0)
        self._loc_label.add_css_class('caption-heading')
        self._loc_label.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        self._loc_label.set_hexpand(True)
        self.loc_label = self._loc_label
        self.loc_btn = self._loc_label  # 兼容旧引用（现为普通 Label）
        head.append(self._loc_label)

        self.resolve_btn = make_icon_button('circle-symbolic', _('Resolve'))
        self.resolve_btn.connect('clicked', lambda *_a: self._on_resolve(self.thread_id, not bool(self._thread.get('resolved'))))
        head.append(self.resolve_btn)
        inner.append(head)

        self.quote_label = Gtk.Label(xalign=0)
        self.quote_label.set_wrap(True)
        self.quote_label.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        self.quote_label.set_max_width_chars(38)
        self.quote_label.add_css_class('caption')
        self.quote_label.add_css_class('dimmed')
        inner.append(self.quote_label)

        self.messages_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=UIZoomManager.scale_px(6))
        inner.append(self.messages_box)
        self._msg_ctx = ContextMenuHelper('collab-msg', [('copy', _('Copy Text')), ('edit', _('Edit')), ('delete', _('Delete'))])
        # 右键菜单挂在整个卡片内容区：消息文字块只覆盖文字本身，行距、卡片
        # 内边距和标题/摘录区都是死区。改为统一在卡片上命中，按纵坐标解析
        # 命中的消息（空白处取最近的一条），输入框/按钮保留各自原生右键。
        self._outer = outer
        self._msg_slots = []
        self._msg_gesture = Gtk.GestureClick()
        self._msg_gesture.set_button(Gdk.BUTTON_SECONDARY)
        self._msg_gesture.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        self._msg_gesture.connect('pressed', self._on_msg_right_press)
        outer.add_controller(self._msg_gesture)

        reply_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=UIZoomManager.scale_px(6))
        self.reply_entry = Gtk.Entry()
        # 占位符按线程状态在 update_from() 里设置（每张卡片各自一个输入框）。
        self.reply_entry.set_hexpand(True)
        self.reply_entry.connect('activate', lambda *_a: self._submit_reply())
        reply_row.append(self.reply_entry)
        self.send_btn = make_icon_button('paper-plane-symbolic', _('Reply'))
        self.send_btn.connect('clicked', lambda *_a: self._submit_reply())
        reply_row.append(self.send_btn)
        inner.append(reply_row)
        self.set_focusable(True)
        self.set_tooltip_text(_('Click anywhere in the card to jump to this comment in the editor'))
        self.update_from(thread)

    def _on_select_toggled(self, *_a):
        if not self._updating_select:
            self._on_select(self.thread_id, self.select_check.get_active())

    def set_selected(self, selected):
        selected = bool(selected)
        if self.select_check.get_active() != selected:
            self._updating_select = True
            self.select_check.set_active(selected)
            self._updating_select = False

    def _submit_reply(self):
        text = self.reply_entry.get_text().strip()
        if text and self._on_reply(self.thread_id, text):
            self.reply_entry.set_text('')

    def update_from(self, thread):
        self._thread = thread
        path = thread.get('path') or ''
        line = thread.get('line')
        if thread.get('from') is None:
            label = _('{path} · text deleted').format(path=path)
        else:
            label = '{path}:{line}'.format(path=path, line=line) if line else path
        self._loc_label.set_label(label)
        self._loc_label.set_tooltip_text(label)
        resolved = bool(thread.get('resolved'))
        self.reply_entry.set_placeholder_text(
            _('Reply (reopens resolved thread)…') if resolved else _('Reply'))
        resolve_tip = _('Reopen') if resolved else _('Resolve')
        self.resolve_btn.set_icon_name('circle-check-symbolic' if resolved else 'circle-symbolic')
        self.resolve_btn.set_tooltip_text(resolve_tip)
        a11y.label_widget(self.resolve_btn, resolve_tip)
        self.quote_label.set_label(_quote_preview(thread.get('quote')))
        self.quote_label.set_visible(bool(thread.get('quote')))

        msgs = thread.get('messages') or []
        sig = (resolved, thread.get('from'), thread.get('to'), line, path,
               tuple((m.get('id'), m.get('text'), m.get('author'), m.get('ts')) for m in msgs))
        if sig == self._sig:
            return
        self._sig = sig
        if self._editing:
            # 会话刷新重绘了消息区，编辑框已随之移除，恢复正常整行激活。
            self._editing = False
            self.set_activatable(True)
        while True:
            child = self.messages_box.get_first_child()
            if child is None:
                break
            self.messages_box.remove(child)
        self._msg_slots = []
        for index, m in enumerate(msgs):
            m_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=UIZoomManager.scale_px(4))
            meta = Gtk.Label(xalign=0)
            meta.set_label('{author} · {time}{edited}'.format(
                author=m.get('author') or '?', time=_format_time(m.get('ts')),
                edited=' · ' + _('edited') if m.get('edited') else ''))
            meta.add_css_class('caption')
            meta.add_css_class('dimmed')
            m_box.append(meta)

            body = Gtk.Label(label=m.get('text') or '', xalign=0)
            body.set_wrap(True)
            body.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
            body.set_max_width_chars(38)
            body.set_selectable(False)
            m_box.append(body)
            self._editing_box = None
            self.messages_box.append(m_box)
            self._msg_slots.append((m_box, m, index == 0))

    def _picked_interactive(self, x, y):
        """右键落在输入框/文本视图/按钮等原生交互控件上时，不抢它的右键菜单。"""
        node = self._outer.pick(x, y, Gtk.PickFlags.DEFAULT)
        while node is not None and node is not self._outer:
            if isinstance(node, (Gtk.Editable, Gtk.TextView, Gtk.Button, Gtk.CheckButton)):
                return True
            node = node.get_parent()
        return False

    def _message_at(self, y):
        """按卡片坐标系里的纵坐标找目标消息；空白处取纵向最近的一条。"""
        if not self._msg_slots:
            return None
        best = None
        best_distance = None
        for box, msg, is_first in self._msg_slots:
            ok, bounds = box.compute_bounds(self._outer)
            if not ok:
                continue
            top = bounds.origin.y
            bottom = top + bounds.size.height
            if top <= y <= bottom:
                return msg, is_first
            distance = top - y if y < top else y - bottom
            if best_distance is None or distance < best_distance:
                best_distance = distance
                best = (msg, is_first)
        return best if best is not None else self._msg_slots[0][1:]

    def _on_msg_right_press(self, gesture, n_press, x, y):
        if n_press != 1:
            gesture.set_state(Gtk.EventSequenceState.CLAIMED)
            return
        if self._picked_interactive(x, y):
            return
        target = self._message_at(y)
        if target is None:
            return
        msg, is_first = target
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        self._msg_ctx.popup_at(
            self._outer, x, y,
            {
                'copy': lambda: copy_text(self, msg.get('text') or ''),
                'edit': lambda: self._start_edit(msg),
                'delete': lambda: self._confirm_delete(msg, is_first),
            },
            [[('copy', _('Copy Text'))],
             [('edit', _('Edit'))],
             [('delete', _('Delete the whole thread') if is_first else _('Delete this reply'))]])

    def activate_jump(self):
        """整行激活跳转；正在编辑或焦点还在卡片内的输入/按钮上时不抢焦点。"""
        if self._editing:
            return
        root = self.get_root()
        focus = root.get_focus() if isinstance(root, Gtk.Window) else None
        if focus is not None and focus is not self and focus.is_ancestor(self):
            return
        self._on_jump(self._thread)

    def _start_edit(self, message):
        self._editing = True
        # 编辑期间整卡暂不可激活：否则点输入框会被 GtkListBox 当成整行点击，
        # 触发跳转并把焦点抢回编辑器。
        self.set_activatable(False)
        self._msg_slots = []
        for child in list(self.messages_box):
            self.messages_box.remove(child)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=UIZoomManager.scale_px(6))
        view = Gtk.TextView()
        view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        view.get_buffer().set_text(message.get('text') or '')
        box.append(create_text_input_card(view, min_height=60, max_height=160))
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=UIZoomManager.scale_px(6))
        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        row.append(spacer)
        cancel = make_icon_button('window-close-symbolic', _('Cancel'))
        cancel.connect('clicked', lambda *_a: self._force_render())
        row.append(cancel)
        save = make_icon_button('object-select-symbolic', _('Save'), suggested=True)

        def do_save(*_a):
            buf = view.get_buffer()
            text = buf.get_text(buf.get_start_iter(), buf.get_end_iter(), True).strip()
            if text and self._on_edit(self.thread_id, message.get('id'), text):
                self._force_render()

        save.connect('clicked', do_save)
        row.append(save)
        box.append(row)
        self.messages_box.append(box)
        view.grab_focus()

    def _force_render(self):
        self._editing = False
        self.set_activatable(True)
        self._sig = None
        self.update_from(self._thread)

    def _confirm_delete(self, message, is_first):
        heading = _('Delete thread') if is_first else _('Delete reply')
        body = _('Delete this comment and all its replies?') if is_first else _('Delete this reply?')
        alert = Adw.AlertDialog(heading=heading, body=body)
        alert.add_response('cancel', _('Cancel'))
        alert.add_response('delete', _('Delete'))
        alert.set_response_appearance('delete', Adw.ResponseAppearance.DESTRUCTIVE)
        alert.set_default_response('cancel')
        alert.set_close_response('cancel')
        root = self.get_root()
        alert.connect('response', lambda _d, response: (
            self._on_delete(self.thread_id, message.get('id')) if response == 'delete' else None))
        alert.present(root if isinstance(root, Gtk.Window) else None)


class CollabCommentsView(Gtk.Box):
    """Collaboration 侧栏的 Comments 子页。"""

    def __init__(self, workspace):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.workspace = workspace
        self.session = None
        self._listened_session = None
        self._active = False
        self._comment_filter = 'open'
        self._cards = {}
        self._selected_ids = set()
        self._prompt_dialog = None
        self._anchor = None
        self.main_window = None

        # 工具行：Open / All 图标过滤档 + 新建评论图标 + 生成 Prompt 图标 + 更多菜单（全选 / 清除选择）。
        toolbar = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=UIZoomManager.scale_px(6))
        toolbar.add_css_class('sidebar-subview-tools')
        row1 = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=UIZoomManager.scale_px(6))
        self.filter_group = Adw.ToggleGroup()
        self.filter_group.add_css_class('round')
        self.filter_group.set_valign(Gtk.Align.CENTER)
        self.filter_group.set_homogeneous(True)
        self.filter_group.add(Adw.Toggle(name='open', label=_('Open'), tooltip=_('Open Comments')))
        self.filter_group.add(Adw.Toggle(name='all', label=_('All'), tooltip=_('All Comments (Including Resolved)')))
        a11y.label_toggle_group(self.filter_group)
        self.filter_group.set_active_name('open')
        self.filter_group.connect('notify::active', self._on_filter_changed)
        row1.append(self.filter_group)

        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        row1.append(spacer)
        self.new_comment_btn = make_icon_button(
            'comment-symbolic', _('Comment on Selection'), suggested=True)
        self.new_comment_btn.connect('clicked', self.new_comment_clicked)
        row1.append(self.new_comment_btn)

        self.prompt_btn = make_icon_button(
            'chat-bubble-arrow-symbolic', _('Build Prompt from Selected Comments'))
        self.prompt_btn.connect('clicked', lambda *_a: self.open_prompt_dialog())
        row1.append(self.prompt_btn)

        self.more_btn = make_menu_button(_('Comment Actions'))
        _ag, self._more_actions = build_action_menu(self.more_btn, 'cmt-more', [[
            (_('Select All Shown'), 'select-all', 'object-select-symbolic'),
            (_('Clear Selection'), 'clear-selection', 'action-unavailable-symbolic'),
        ]])
        set_menu_action_handler(self._more_actions, 'select-all', self._select_all_shown)
        set_menu_action_handler(self._more_actions, 'clear-selection', self._clear_selection)
        row1.append(self.more_btn)
        toolbar.append(row1)
        self.append(toolbar)

        # 新建评论输入卡片（默认隐藏，点击展开）
        self.composer_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=UIZoomManager.scale_px(6))
        self.composer_box.add_css_class('card')
        for setter in (self.composer_box.set_margin_start, self.composer_box.set_margin_end):
            setter(UIZoomManager.scale_px(10))
        self.composer_box.set_margin_bottom(UIZoomManager.scale_px(6))
        composer_inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=UIZoomManager.scale_px(6))
        for setter in (composer_inner.set_margin_start, composer_inner.set_margin_end,
                       composer_inner.set_margin_top, composer_inner.set_margin_bottom):
            setter(UIZoomManager.scale_px(10))
        self.composer_box.append(composer_inner)
        self.composer_anchor_label = Gtk.Label(xalign=0)
        self.composer_anchor_label.set_wrap(True)
        self.composer_anchor_label.add_css_class('caption')
        self.composer_anchor_label.add_css_class('dimmed')
        composer_inner.append(self.composer_anchor_label)
        self.composer_view = Gtk.TextView()
        self.composer_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        composer_inner.append(create_text_input_card(self.composer_view, min_height=64, max_height=140))
        comp_btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=UIZoomManager.scale_px(6))
        c_sp = Gtk.Box()
        c_sp.set_hexpand(True)
        comp_btns.append(c_sp)
        comp_cancel = Gtk.Button(label=_('Cancel'))
        comp_cancel.connect('clicked', lambda *_a: self._hide_composer())
        comp_btns.append(comp_cancel)
        comp_send = Gtk.Button(label=_('Post Comment'))
        comp_send.add_css_class('suggested-action')
        comp_send.connect('clicked', self._on_composer_post)
        comp_btns.append(comp_send)
        composer_inner.append(comp_btns)
        self.composer_box.set_visible(False)
        self.append(self.composer_box)

        self.cards_scroller, self.cards_box = make_list_scroller()
        self.cards_box.set_selection_mode(Gtk.SelectionMode.NONE)
        self.cards_box.connect('row-activated', self._on_card_activated)
        self.append(self.cards_scroller)

        self.empty_status = Adw.StatusPage()
        self.empty_status.add_css_class('compact')
        self.empty_status.add_css_class('sidebar-empty-state')
        self.empty_status.set_icon_name('comment-symbolic')
        self.empty_status.set_title(_('No Comments'))
        self.empty_status.set_description(_('Start live collaboration to sync comments and chat here.'))
        self.empty_status.set_vexpand(True)
        self.empty_status.set_visible(False)
        self.append(self.empty_status)
        self.refresh()

    # ------------------------------------------------------------------ 生命周期

    def _current_session(self):
        session = getattr(self.workspace, '_collab_session', None)
        if session is None:
            session = getattr(self, 'session', None)
        return session

    def set_session(self, session):
        self.session = session
        self.refresh()

    def set_active(self, active):
        self._active = bool(active)
        if active:
            self.refresh()
        self._mark_read_if_needed()

    def current_tab(self):
        return 'comments'

    def show_tab(self, tab):
        if tab == 'comments':
            self.refresh()

    def refresh(self):
        # set_session() 会先把 self.session 赋值再调用这里，若跟随 self.session 判断
        # 是否迁移监听，晚于面板创建才建立的会话永远不会被订阅，resolve/新评论后
        # 列表只能等手动切换页签才刷新。单独记录已订阅的会话对象。
        session = self._current_session()
        if session is not self._listened_session:
            if self._listened_session is not None:
                try:
                    self._listened_session.disconnect_listener(self._on_session_changed)
                except Exception:
                    pass
            self._listened_session = session
            if session is not None:
                session.connect_listener(self._on_session_changed)
        self.session = session

        active = session_usable(session)
        for w in (self.filter_group, self.new_comment_btn):
            w.set_sensitive(active)
        self._update_prompt_button()
        if not active:
            self._selected_ids.clear()
            for widget in self._cards.values():
                if widget.get_parent() is self.cards_box:
                    self.cards_box.remove(widget)
            self._cards.clear()
            clear_box(self.cards_box)
            self.composer_box.set_visible(False)
            self.cards_scroller.set_visible(False)
            self.empty_status.set_visible(True)
            return
        self.cards_scroller.set_visible(True)
        self.empty_status.set_visible(False)
        self._render_comments(session)
        self._mark_read_if_needed()

    def _mark_read_if_needed(self):
        # 评论已读由 session._on_discuss 处理；此处保留扩展点供未来评论未读使用。
        return None

    def _on_session_changed(self, session):
        GLib.idle_add(self._refresh_from_signal)

    def _refresh_from_signal(self):
        self.refresh()
        return False

    def _on_filter_changed(self, group, pspec=None):
        name = group.get_active_name()
        if name in ('open', 'all') and name != self._comment_filter:
            self._comment_filter = name
            self.refresh()

    def new_comment_clicked(self, *_a):
        self.start_comment_composer()

    def _select_all_shown(self):
        for tid, card in self._cards.items():
            if card.get_parent() is self.cards_box and card.get_visible():
                card.set_selected(True)
                self._selected_ids.add(tid)
        self._update_prompt_button()

    def _clear_selection(self):
        for card in self._cards.values():
            card.set_selected(False)
        self._selected_ids.clear()
        self._update_prompt_button()

    def _render_comments(self, session):
        threads = []
        for t in session.comment_threads:
            if self._comment_filter == 'open' and t.get('resolved'):
                continue
            threads.append(t)
        threads.sort(key=lambda t: (
            bool(t.get('resolved')), t.get('path') or '',
            t.get('from') if t.get('from') is not None else 10 ** 15))

        desired_ids = [t.get('id') for t in threads]
        all_ids = {t.get('id') for t in session.comment_threads}
        self._selected_ids.intersection_update(all_ids)
        for tid in list(self._cards.keys()):
            if tid not in desired_ids:
                widget = self._cards.pop(tid)
                if widget.get_parent() is self.cards_box:
                    self.cards_box.remove(widget)

        for card in self._cards.values():
            if card.get_parent() is self.cards_box:
                self.cards_box.remove(card)
        clear_box(self.cards_box)
        for t in threads:
            tid = t.get('id')
            card = self._cards.get(tid)
            if card is None:
                card = CommentThreadCard(
                    t, self._jump_to_thread, self._resolve_thread,
                    self._reply_thread, self._edit_message, self._delete_message,
                    self._on_thread_selected, is_selected=tid in self._selected_ids)
                self._cards[tid] = card
            card.update_from(t)
            card.set_selected(tid in self._selected_ids)
            self.cards_box.append(card)

        if getattr(self, '_no_threads_label', None) is None:
            self._no_threads_label = Gtk.Label(xalign=0.5)
            self._no_threads_label.set_wrap(True)
            self._no_threads_label.add_css_class('dimmed')
            self._no_threads_label.set_max_width_chars(36)
            self._no_threads_label.set_margin_top(UIZoomManager.scale_px(24))  # --setzer-spacing-xl
            self._no_threads_label.set_margin_start(UIZoomManager.scale_px(12))
            self._no_threads_label.set_margin_end(UIZoomManager.scale_px(12))
            self.insert_child_after(self._no_threads_label, self.cards_scroller)
        hint_text = (
            _('No open comments. Switch to “All” to see resolved threads.')
            if self._comment_filter == 'open' and session.comment_threads
            else _('No comments yet. Select text in a project file and click “Comment on Selection”.'))
        self._no_threads_label.set_label(hint_text)
        self._sync_no_threads_visibility()
        self._update_prompt_button()

    def _sync_no_threads_visibility(self):
        label = getattr(self, '_no_threads_label', None)
        if label is None:
            return
        has_cards = self.cards_box.get_first_child() is not None
        # libadwaita 给 list.boxed-list 画卡片投影；空列表高度为 0 时投影仍在，
        # 被外层 ScrolledWindow 裁掉上半后就是列表顶部一条横向阴影。空列表时
        # 连列表本体一起隐藏（滚动容器保持可见，继续撑开高度并把提示推到底部）。
        self.cards_box.set_visible(has_cards)
        label.set_visible(not has_cards and not self.composer_box.get_visible())

    def _on_thread_selected(self, thread_id, selected):
        if selected:
            self._selected_ids.add(thread_id)
        else:
            self._selected_ids.discard(thread_id)
        self._update_prompt_button()

    def _on_card_activated(self, _listbox, row):
        if hasattr(row, 'activate_jump'):
            row.activate_jump()
            return
        callback = getattr(row, '_on_jump', None)
        if callable(callback):
            callback(row._thread)

    def _update_prompt_button(self):
        active = session_usable(self._current_session())
        count = len(self._selected_ids)
        tip = (_('Build Prompt from Selected Comments ({count})').format(count=count) if count
               else _('Build Prompt from Selected Comments'))
        self.prompt_btn.set_tooltip_text(tip)
        a11y.label_widget(self.prompt_btn, tip)
        self.prompt_btn.set_sensitive(active and count > 0)
        self._more_actions['select-all'].set_enabled(active)
        self._more_actions['clear-selection'].set_enabled(count > 0)
        tip = (_('Comment Actions · {count} selected').format(count=count) if count else _('Comment Actions'))
        self.more_btn.set_tooltip_text(tip)
        a11y.label_widget(self.more_btn, _('Comment Actions'))

    def open_prompt_dialog(self):
        session = self._current_session()
        if session is None:
            return
        selected = [t for t in session.comment_threads if t.get('id') in self._selected_ids]
        if not selected:
            show_toast(self, _('Select some comments first.'))
            return
        from setzer.collab.comment_prompt_dialog import CommentPromptDialog
        main_window = self.get_root()
        if not isinstance(main_window, Gtk.Window):
            main_window = getattr(self.workspace, 'main_window', None)
        dialog = CommentPromptDialog(main_window, session, selected)
        self._prompt_dialog = dialog
        dialog.connect('closed', lambda *_a: setattr(self, '_prompt_dialog', None))
        dialog.present(main_window)

    # ------------------------------------------------------------------ 评论动作与跳转

    def focus_comment(self, thread_id):
        self._comment_filter = 'all'
        self.filter_group.set_active_name('all')
        self.show_tab('comments')
        self.refresh()
        card = self._cards.get(thread_id)
        if card is not None:
            card.set_focusable(True)
            card.grab_focus()

    def open_comment_on_selection(self):
        self.show_tab('comments')
        self.start_comment_composer()

    def _jump_to_thread(self, thread):
        self.open_project_location(
            thread.get('path'), from_cp=thread.get('from'), to_cp=thread.get('to'),
            line_1=thread.get('line'))

    def open_project_location(self, rel_path, from_cp=None, to_cp=None, line_1=None):
        session = self._current_session()
        if session is None or not rel_path:
            return
        project_root = session.root_dir
        # 多共享项目时评论可能属于附加项目：先按主根目录找，找不到再试 shared_projects
        candidates = [os.path.join(project_root, rel_path)]
        for _pid, directory in (getattr(session, 'shared_projects', None) or []):
            if directory and directory != project_root:
                candidates.insert(0, os.path.join(directory, rel_path))
        abs_path = next((p for p in candidates if os.path.isfile(p)), candidates[0])
        if not os.path.isfile(abs_path):
            show_toast(self, _('File not found: {path}').format(path=rel_path))
            return
        doc = self.workspace.open_document_by_filename(abs_path)
        if doc is None or getattr(doc, 'source_buffer', None) is None:
            return
        buffer = doc.source_buffer
        char_count = buffer.get_char_count()
        if from_cp is not None:
            a = max(0, min(int(from_cp), char_count))
            b = max(a, min(int(to_cp if to_cp is not None else a), char_count))
            start_it = buffer.get_iter_at_offset(a)
            end_it = buffer.get_iter_at_offset(b)
            # 先展开折叠区 + 落光标（place_cursor 会清掉选区，必须放前面）
            if hasattr(doc, 'reveal_line'):
                doc.reveal_line(start_it.get_line(), start_it.get_line_offset(), mode='onscreen', grab_focus=True)
            if b > a:
                try:
                    buffer.select_range(start_it, end_it)
                    if hasattr(doc, 'highlight_section'):
                        doc.highlight_section(start_it, end_it)
                    # 评论的「文字范围高度居中」：与 PDF→源码块级落点同一路径，
                    # 滚动锚点取整段评论区间的垂直中心，而非区间起点——
                    # 长段评论的后半截否则会落到折叠线以下。走 mark 对齐路径
                    # （同 scroll_cursor_to_center）而非直接写 adjustment。
                    if hasattr(doc, 'scroll_range_to_center_by_mark'):
                        doc.scroll_range_to_center_by_mark(start_it, end_it)
                    elif hasattr(doc, 'scroll_range_to_center'):
                        doc.scroll_range_to_center(start_it, end_it)
                except Exception:
                    pass
        elif line_1 is not None and hasattr(doc, 'reveal_line'):
            doc.reveal_line(max(0, int(line_1) - 1), 0, mode='center', grab_focus=True)
        root = self.get_root()
        if isinstance(root, Gtk.Window):
            root.present()

    def _resolve_thread(self, thread_id, resolved):
        session = self._current_session()
        return session.set_comment_resolved(thread_id, resolved) if session is not None else False

    def _reply_thread(self, thread_id, text):
        session = self._current_session()
        return session.reply_comment(thread_id, text) if session is not None else False

    def _edit_message(self, thread_id, message_id, text):
        session = self._current_session()
        return session.edit_comment_message(thread_id, message_id, text) if session is not None else False

    def _delete_message(self, thread_id, message_id):
        session = self._current_session()
        return session.delete_comment_message(thread_id, message_id) if session is not None else False

    def start_comment_composer(self):
        session = self._current_session()
        if not session_usable(session):
            show_toast(self, _('Live collaboration is not active.'))
            return
        anchor = session.get_active_selection_anchor()
        if anchor is None:
            show_toast(self, _('Open a project file before adding a comment.'))
            return
        self._anchor = anchor
        rel, a, b, line_1, quote, _doc = anchor
        if a != b:
            loc_text = _('{path} (line {line}, selected text): {quote}').format(
                path=rel, line=line_1, quote=_quote_preview(quote, limit=80))
        else:
            loc_text = _('{path}, line {line}').format(path=rel, line=line_1)
        self.composer_anchor_label.set_label(loc_text)
        self.composer_box.set_visible(True)
        self._sync_no_threads_visibility()
        self.composer_view.grab_focus()

    def _hide_composer(self):
        self.composer_box.set_visible(False)
        self._sync_no_threads_visibility()
        self._anchor = None

    def _on_composer_post(self, *_a):
        session = self._current_session()
        if session is None or self._anchor is None:
            self._hide_composer()
            return
        buf = self.composer_view.get_buffer()
        text = buf.get_text(buf.get_start_iter(), buf.get_end_iter(), True).strip()
        if not text:
            show_toast(self, _('Write a comment first.'))
            return
        rel, a, b, line_1, _quote, _doc = self._anchor
        ok = session.create_comment(
            rel, a if a < b else None, b if a < b else None, text,
            line=line_1 if a == b else None)
        if ok:
            buf.set_text('', 0)
            self._hide_composer()
