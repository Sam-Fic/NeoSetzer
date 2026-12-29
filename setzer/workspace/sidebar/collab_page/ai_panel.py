#!/usr/bin/env python3
# coding: utf-8
# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

"""Collaboration 侧栏 AI 子面板：对应 TeXWerk Web UI 的 AI 批注页签。

外观与兄弟页 AI Agent 批注列表（setzer/workspace/sidebar/ai_page）保持一致：
- `.sidebar-subview-tools` 内的紧凑 Adw.ToggleGroup 文字过滤档（Pending / All）；
- 34×34 suggested-action 图标 Send All 主按钮；
- `boxed-list` + `compact-rows` 列表，行内 `ai-annotation-badge` 编号徽标 + 文件名/行号
  + 右侧两个 34×34 flat 图标按钮（跳转、发送），编辑/删除放右键原生菜单。
"""

import os

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, GLib, Gtk, Pango

from setzer.ai_fix.presets import annotation_preset_display_name
from setzer.app.ui_zoom import UIZoomManager
from setzer.document.ai_annotations.annotation_badge import (
    BADGE_HEIGHT, BADGE_MIN_WIDTH, BADGE_STYLE_CLASS)
from setzer.helpers import a11y
from setzer.workspace.sidebar.collab_page.panel_helpers import (
    ContextMenuHelper, clear_box, make_icon_button, make_list_scroller, show_toast)


def _can_send(session):
    if session is None:
        return True
    role_fn = getattr(session, 'my_role', None)
    role = role_fn() if callable(role_fn) else getattr(session, 'role', None)
    return role != 'view'


class CollabAiPanel(Gtk.Box):

    def __init__(self, workspace):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.workspace = workspace
        self.session = None
        self._active = False
        self._filter = 'pending'
        self._handlers = {}     # document -> (model, handler_id)
        self._cards = {}
        self._rebuild_idle = None

        # 顶部过滤与批量发送合并为一行：左侧紧凑胶囊组（Pending / All，非全宽），
        # 右侧 Send All 图标按钮靠右对齐；左右 10px 边距与内容对齐 edge 档。
        # 档位必须非等宽：等宽会把「All」撑到与「Pending」同宽，整行自然宽度
        # 多出 ~27px，侧栏拖到自身最小宽度时「Pending」会被 ellipsize 成
        # 「Pendi…」（非等宽 + 图标按钮后整行自然宽仍小于侧栏最小宽度）。
        tools = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=UIZoomManager.scale_px(6))  # --setzer-spacing-sm
        tools.add_css_class('sidebar-subview-tools')
        self.filter_group = Adw.ToggleGroup()
        self.filter_group.add_css_class('round')
        self.filter_group.set_hexpand(False)
        self.filter_group.set_homogeneous(False)
        self.filter_group.set_valign(Gtk.Align.CENTER)
        self.filter_group.add(Adw.Toggle(name='pending', label=_('Pending')))
        self.filter_group.add(Adw.Toggle(name='all', label=_('All')))
        a11y.label_toggle_group(self.filter_group)
        self.filter_group.set_active_name('pending')
        self.filter_group.connect('notify::active', self._on_filter)
        tools.append(self.filter_group)

        # 弹性空档：把主操作按钮推到最右（过滤组固定在左）。
        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        tools.append(spacer)

        # 行内主操作按钮：34×34 suggested-action 图标按钮（与 AI 页头「发送
        # 单条」同款图标）。窄栏里放不下「Send All」文字按钮，文字被挤掉后
        # 行宽才容得下完整的 Pending / All 档位；语义靠 tooltip 与无障碍名承载。
        self.send_all_btn = make_icon_button(
            'mail-send-symbolic', _('Send All Pending Annotations'), suggested=True)
        self.send_all_btn.connect('clicked', self._on_send_all)
        tools.append(self.send_all_btn)
        self.append(tools)

        # 新建批注输入卡片（默认隐藏，点编辑器右键「Add AI Annotation」时打开）
        self.composer_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=UIZoomManager.scale_px(6))
        self.composer_box.add_css_class('card')
        for setter in (self.composer_box.set_margin_start, self.composer_box.set_margin_end):
            setter(UIZoomManager.scale_px(10))  # --setzer-spacing-edge
        self.composer_box.set_margin_bottom(UIZoomManager.scale_px(6))
        inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=UIZoomManager.scale_px(6))
        for setter in (inner.set_margin_start, inner.set_margin_end,
                       inner.set_margin_top, inner.set_margin_bottom):
            setter(UIZoomManager.scale_px(10))
        self.composer_box.append(inner)
        self.composer_anchor = Gtk.Label(xalign=0)
        self.composer_anchor.set_wrap(True)
        self.composer_anchor.add_css_class('caption')
        self.composer_anchor.add_css_class('dimmed')
        inner.append(self.composer_anchor)
        self.preset_dropdown = Gtk.DropDown()
        self.preset_dropdown.set_tooltip_text(_('Preset instruction'))
        a11y.label_widget(self.preset_dropdown, _('Preset instruction'))
        inner.append(self.preset_dropdown)
        self.composer_entry = Gtk.Entry()
        self.composer_entry.set_placeholder_text(_('Instructions for the AI (optional with a preset)…'))
        self.composer_entry.set_hexpand(True)
        inner.append(self.composer_entry)
        comp_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=UIZoomManager.scale_px(6))
        sp = Gtk.Box()
        sp.set_hexpand(True)
        comp_row.append(sp)
        cancel = make_icon_button('window-close-symbolic', _('Cancel'))
        cancel.connect('clicked', lambda *_a: self.composer_box.set_visible(False))
        comp_row.append(cancel)
        save = make_icon_button('object-select-symbolic', _('Add Annotation'), suggested=True)
        save.connect('clicked', self._on_composer_save)
        comp_row.append(save)
        inner.append(comp_row)
        self.composer_box.set_visible(False)
        self.append(self.composer_box)

        # 列表：boxed-list + compact-rows（同兄弟页列表容器）
        self.list_scroller, self.list_box = make_list_scroller()
        self.list_box.set_selection_mode(Gtk.SelectionMode.NONE)
        self.list_box.connect('row-activated', self._on_card_activated)
        self.append(self.list_scroller)

        # 空态：左侧栏统一规格 .compact + .sidebar-empty-state
        self.empty_status = Adw.StatusPage()
        self.empty_status.set_icon_name('ai-slop-symbolic')
        self.empty_status.set_title(_('No Pending Annotations'))
        self.empty_status.set_description(_('Select text in the editor and add an AI annotation.'))
        self.empty_status.add_css_class('compact')
        self.empty_status.add_css_class('sidebar-empty-state')
        self.empty_status.set_vexpand(True)
        self.empty_status.set_visible(False)
        self.append(self.empty_status)

        # 右键菜单（同兄弟页：动作注册到 main window，每次右键新建 PopoverMenu）
        self._row_menu = ContextMenuHelper('collab-ai', [
            ('jump', _('Jump to Source')),
            ('send', _('Send This Annotation')),
            ('edit', _('Edit Annotation')),
            ('delete', _('Delete Annotation')),
            ('new-ann', _('Add AI Annotation on Selection')),
        ])
        self._row_menu.set_menu_sections([
            [('jump', _('Jump to Source')), ('edit', _('Edit Annotation'))],
            [('send', _('Send This Annotation'))],
            [('delete', _('Delete Annotation'))],
            [('new-ann', _('Add AI Annotation on Selection'))],
        ])

        self.rebuild()

    # ------------------------------------------------------------------ 生命周期

    def set_session(self, session):
        self.session = session
        self.rebuild()

    def set_active(self, active):
        self._active = bool(active)
        self.rebuild()

    def _presets(self):
        return self.workspace.settings.get_value('preferences', 'ai_annotation_presets') or []

    def _preset_items(self):
        items = [('', _('(No preset)'))]
        for preset in self._presets():
            if isinstance(preset, dict) and preset.get('name'):
                ref = preset.get('id') or preset.get('builtin_id') or preset.get('name')
                items.append((str(ref), str(preset['name'])))
        return items

    def _ref_to_index(self, preset_ref):
        items = self._preset_items()
        for index, (ref, _label) in enumerate(items):
            if preset_ref and (ref == preset_ref or ref == str(preset_ref)):
                return index
        for index, (ref, _label) in enumerate(items[1:], start=1):
            if preset_ref and annotation_preset_display_name(self._presets(), preset_ref) == _label:
                return index
        return 0

    def _index_to_ref(self, index):
        items = self._preset_items()
        if 0 <= index < len(items) and items[index][0]:
            return items[index][0]
        return None

    def _all_entries(self):
        entries = []
        for doc in getattr(self.workspace, 'open_documents', []) or []:
            model = getattr(doc, 'ai_annotations', None)
            if model is None:
                continue
            filename = doc.get_filename() or ''
            for a in model.get_all():
                entries.append((doc, model, a, filename))
        return entries

    def _sync_signals(self):
        current = {}
        for doc in getattr(self.workspace, 'open_documents', []) or []:
            model = getattr(doc, 'ai_annotations', None)
            if model is not None:
                current[doc] = model
        for doc in list(self._handlers.keys()):
            if doc not in current:
                model, hid = self._handlers.pop(doc)
                model.disconnect(hid)
        for doc, model in current.items():
            if doc not in self._handlers:
                self._handlers[doc] = (model, model.connect('annotations_changed', self._schedule_rebuild))

    def _schedule_rebuild(self, *_a):
        if self._rebuild_idle is None:
            self._rebuild_idle = GLib.idle_add(self._do_rebuild_idle)

    def _do_rebuild_idle(self):
        self._rebuild_idle = None
        self.rebuild()
        return False

    def rebuild(self):
        self._sync_signals()
        all_entries = self._all_entries()
        entries = [e for e in all_entries if not e[2].get('sent')] if self._filter == 'pending' else all_entries
        pending = [e for e in all_entries if not e[2].get('sent')]
        can_send = _can_send(self.session or getattr(self.workspace, '_collab_session', None))
        self.send_all_btn.set_sensitive(bool(pending) and can_send)

        clear_box(self.list_box)
        self._cards = {}
        self.list_scroller.set_visible(bool(entries))
        self.empty_status.set_visible(not entries)
        self.empty_status.set_title(
            _('No Pending Annotations') if self._filter == 'pending' else _('No AI Annotations'))
        self.empty_status.set_description(
            _('Select text in the editor and add an AI annotation.') if self._filter == 'pending'
            else _('AI annotations added to documents will appear here.'))
        for doc, model, annotation, filename in entries:
            row = self._build_card(doc, model, annotation, filename)
            self.list_box.append(row)
            self._cards[annotation.get('id')] = row

    def _on_filter(self, group, pspec=None):
        name = group.get_active_name()
        if name in ('pending', 'all') and name != self._filter:
            self._filter = name
            self.rebuild()

    # ------------------------------------------------------------------ 行与交互（对齐兄弟页 ai_page.py）

    def _build_card(self, doc, model, annotation, filename):
        row = Gtk.ListBoxRow()
        # 标准 boxed-list 可激活行：悬停/按下反馈与键盘激活由组件库提供。
        row.set_activatable(True)
        row.set_focusable(True)
        row._doc = doc
        row._annotation = annotation
        line_range = model.get_line_range(annotation)
        range_text = '{}–{}'.format(*line_range) if line_range else '?'

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=UIZoomManager.scale_px(4))
        box.set_margin_top(UIZoomManager.scale_px(6))      # --setzer-spacing-sm
        box.set_margin_bottom(UIZoomManager.scale_px(6))   # --setzer-spacing-sm
        box.set_margin_start(UIZoomManager.scale_px(12))   # --setzer-spacing-md（对齐 ActionRow 12px 内边距）
        box.set_margin_end(UIZoomManager.scale_px(12))
        row.set_child(box)

        # 行 1：编号徽标 + 文件名 + 行号 + 跳转/发送 两个 34×34 flat 图标按钮
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=UIZoomManager.scale_px(6))
        number = model.get_number(annotation)
        number_label = Gtk.Label(label=str(number))
        number_label.add_css_class(BADGE_STYLE_CLASS)
        number_label.add_css_class('numeric')
        number_label.set_valign(Gtk.Align.CENTER)
        number_label.set_size_request(UIZoomManager.scale_px(BADGE_MIN_WIDTH), UIZoomManager.scale_px(BADGE_HEIGHT))
        a11y.label_widget(number_label, _('AI Annotation {number}').format(number=number))
        header.append(number_label)

        name = os.path.basename(filename) or filename
        file_label = Gtk.Label(label=name)
        file_label.add_css_class('caption')
        file_label.set_xalign(0.0)
        file_label.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        file_label.set_max_width_chars(14)
        file_label.set_tooltip_text(filename)
        header.append(file_label)

        lines_label = Gtk.Label(label=_('lines {range}').format(range=range_text))
        lines_label.add_css_class('caption')
        lines_label.add_css_class('dimmed')
        lines_label.set_ellipsize(Pango.EllipsizeMode.END)
        lines_label.set_hexpand(True)
        lines_label.set_xalign(0.0)
        header.append(lines_label)

        can_send = _can_send(self.session or getattr(self.workspace, '_collab_session', None))
        # 行内只保留发送按钮；跳转交给整行点击（点击卡片任意非按钮位置）
        send_tooltip = _('Resend This Annotation') if annotation.get('sent') else _('Send This Annotation')
        button = make_icon_button('paper-plane-symbolic', send_tooltip)
        button.connect('clicked', self._on_send_one, doc, model, annotation)
        button.set_sensitive(can_send)
        header.append(button)
        box.append(header)

        # 行 2：选区摘录（单行省略）
        snippet = model.get_text(annotation).replace('\n', ' ⏎ ')
        if snippet:
            snippet_label = Gtk.Label(label=snippet)
            snippet_label.add_css_class('dimmed')
            snippet_label.add_css_class('caption')
            snippet_label.set_xalign(0.0)
            snippet_label.set_ellipsize(Pango.EllipsizeMode.END)
            snippet_label.set_max_width_chars(36)
            box.append(snippet_label)

        # 行 3：预制提示词 + 用户批注（自动换行）
        preset_name = annotation_preset_display_name(self._presets(), annotation.get('preset'))
        comment = (annotation.get('comment') or '').strip()
        body_text = ' · '.join(part for part in (preset_name, comment) if part) or _('(Preset instruction)')
        body = Gtk.Label(label=body_text, xalign=0)
        body.set_wrap(True)
        body.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        body.set_max_width_chars(36)
        box.append(body)

        row.set_tooltip_text(_('Click anywhere in the row to jump to source'))
        self._row_menu.attach(
            row,
            lambda r, doc=doc, model=model, annotation=annotation: {
                'new-ann': lambda: self._on_new_clicked(),
                'jump': lambda: self._on_jump(None, doc, annotation),
                'send': lambda: self._on_send_one(None, doc, model, annotation),
                'edit': lambda: self._open_edit_dialog(doc, model, annotation),
                'delete': lambda: self._on_delete_one(None, model, annotation),
            })
        return row

    def _on_card_activated(self, _listbox, row):
        doc = getattr(row, '_doc', None)
        annotation = getattr(row, '_annotation', None)
        if doc is not None and annotation is not None:
            self._on_jump(None, doc, annotation)

    def _on_jump_btn(self, _button, doc, model, annotation):
        self._on_jump(None, doc, annotation)

    def _on_jump(self, _button, doc, annotation):
        iters = doc.ai_annotations.get_iters(annotation)
        if iters and hasattr(doc, 'reveal_line'):
            doc.reveal_line(iters[0].get_line(), iters[0].get_line_offset(), mode='center', grab_focus=True)
        root = self.get_root()
        if isinstance(root, Gtk.Window):
            root.present()

    def _send_entries(self, entries):
        session = self.session or getattr(self.workspace, '_collab_session', None)
        sender = getattr(self.workspace, 'get_annotation_sender', None)
        if callable(sender):
            sender().send_annotations(entries)
            return
        if session is not None and hasattr(session, 'send_ai_annotations'):
            ok, msg = session.send_ai_annotations(entries)
            if not ok and msg:
                show_toast(self, msg)

    def _on_send_one(self, _button, doc, model, annotation):
        self._send_entries([(doc, annotation)])

    def _on_send_all(self, *_a):
        entries = [(doc, a) for doc, _model, a, _f in self._all_entries() if not a.get('sent')]
        self._send_entries(entries)

    def _on_delete_one(self, _button, model, annotation):
        model.remove(annotation['id'])

    def _open_edit_dialog(self, doc, model, annotation):
        from setzer.workspace.sidebar.collab_page.panel_helpers import present_text_dialog
        # 复用通用文本编辑弹窗：首行可写预设名，正文为批注内容
        def on_save(text):
            new_comment = (text or '').strip()
            if not new_comment:
                show_toast(self, _('Add an instruction'))
                return False
            model.update(annotation['id'], comment=new_comment, preset=annotation.get('preset'))
            return True

        initial = annotation.get('comment') or ''
        return present_text_dialog(
            self.get_root() if isinstance(self.get_root(), Gtk.Window) else None,
            _('Edit Annotation ({preset})').format(
                preset=annotation_preset_display_name(self._presets(), annotation.get('preset')) or _('No preset')),
            initial, editable=True, on_save=on_save, save_label=_('Save'))


    def _on_new_clicked(self, *_a):
        active = self.workspace.get_active_document()
        buffer = getattr(active, 'source_buffer', None) if active is not None else None
        if buffer is None or not buffer.get_has_selection():
            show_toast(self, _('Select some text in the editor first.'))
            return
        start, end = buffer.get_selection_bounds()
        filename = os.path.basename(active.get_filename() or '')
        self.composer_anchor.set_label('{}:{}–{}'.format(filename, start.get_line() + 1, end.get_line() + 1))
        self.preset_dropdown.set_model(Gtk.StringList.new([label for _r, label in self._preset_items()]))
        self.preset_dropdown.set_selected(0)
        self.composer_entry.set_text('')
        self.composer_box.set_visible(True)
        self.composer_entry.grab_focus()

    def _on_composer_save(self, *_a):
        active = self.workspace.get_active_document()
        model = getattr(active, 'ai_annotations', None) if active is not None else None
        if model is None:
            return
        comment = self.composer_entry.get_text().strip()
        preset = self._index_to_ref(self.preset_dropdown.get_selected())
        if not comment and not preset:
            show_toast(self, _('Add an instruction or choose a preset'))
            return
        annotation = model.add_from_selection(comment=comment, preset=preset)
        if annotation is not None:
            self.composer_box.set_visible(False)
            self.rebuild()
