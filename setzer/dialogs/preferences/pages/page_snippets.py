# coding: utf-8
#
# Copyright (C) 2026-present Sam-Fic
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.

'''Editor-page group and dialogs for user-defined LaTeX snippets.'''

from __future__ import annotations

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Gtk, Adw, Gdk

from setzer.app.service_locator import ServiceLocator
from setzer.helpers import a11y
from setzer.helpers.accelerators import (
    find_accelerator_conflict, is_acceptable_shortcut, normalize_accelerator)
from setzer.helpers.text_input_card import create_text_input_card
from setzer.keyboard_shortcuts import shortcut_tooltips
from setzer.keyboard_shortcuts.reserved_shortcuts import collect_reserved_accelerators
from setzer.snippets.user_snippets import UserSnippet, UserSnippetStore, SnippetStoreError


class PageSnippets:
    '''Controller for the user snippet preference group.'''

    def __init__(self, preferences, settings, view=None):
        self.preferences = preferences
        self.settings = settings
        self.store = UserSnippetStore(ServiceLocator.get_config_folder())
        self.view = view if view is not None else SnippetsGroupView()
        self._editor = None
        self._delete_identifier = None

    def init(self):
        self.view.add_button.connect('clicked', self.on_add_clicked)
        self.view.tab_switch.set_active(
            self.settings.get_value('preferences', 'enable_snippet_tab_expansion'))
        self.view.tab_switch.connect('notify::active', self.on_tab_expansion_toggled)
        self.refresh()

    def on_tab_expansion_toggled(self, switch, pspec):
        self.settings.set_value(
            'preferences', 'enable_snippet_tab_expansion', switch.get_active())

    def refresh(self):
        try:
            snippets = self.store.list_snippets()
            self.view.set_error(None)
        except SnippetStoreError as error:
            snippets = []
            self.view.set_error(str(error))
        self.view.populate(snippets, self.on_edit_clicked, self.on_delete_clicked)

    def on_add_clicked(self, button):
        self._open_editor(None)

    def on_edit_clicked(self, button, snippet):
        self._open_editor(snippet)

    def _open_editor(self, snippet):
        editor = SnippetEditorDialog(
            snippet, self.on_editor_save, self._shortcut_conflict)
        self._editor = editor
        editor.present(self.preferences.view)

    def _shortcut_conflict(self, shortcut, identifier):
        if not shortcut:
            return None
        try:
            snippets = self.store.list_snippets()
        except SnippetStoreError:
            snippets = []
        main_window = getattr(self.preferences, 'main_window', None)
        app = getattr(main_window, 'app', None)
        reserved = collect_reserved_accelerators(
            self.settings, app, snippets, ignore_identifier=identifier)
        return find_accelerator_conflict(shortcut, reserved)

    def on_editor_save(self, editor, snippet, name, trigger, body, shortcut):
        conflict = self._shortcut_conflict(
            shortcut, snippet.identifier if snippet is not None else None)
        if conflict is not None:
            editor.set_error(_(
                '“{shortcut}” is already used by {owner}. Choose another shortcut.'
            ).format(
                shortcut=shortcut_tooltips.format_shortcut(shortcut),
                owner=conflict))
            return
        try:
            if snippet is None:
                self.store.create(name, trigger, body, shortcut)
            else:
                self.store.update(
                    snippet.identifier, name, trigger, body, shortcut)
        except SnippetStoreError as error:
            editor.set_error(str(error))
            return
        editor.close()
        self.refresh()

    def on_delete_clicked(self, button, snippet):
        dialog = Adw.AlertDialog(
            heading=_('Delete snippet?'),
            body=_('The snippet “{}” will be permanently removed.').format(snippet.name))
        dialog.add_response('cancel', _('Cancel'))
        dialog.add_response('delete', _('Delete'))
        dialog.set_default_response('cancel')
        dialog.set_close_response('cancel')
        dialog.set_response_appearance('delete', Adw.ResponseAppearance.DESTRUCTIVE)
        self._delete_identifier = snippet.identifier
        dialog.choose(self.preferences.view, None, self._on_delete_response)

    def _on_delete_response(self, dialog, result):
        try:
            response = dialog.choose_finish(result)
        except Exception:
            return
        if response != 'delete':
            return
        try:
            self.store.delete(self._delete_identifier)
        except SnippetStoreError as error:
            self.view.set_error(str(error))
        self.refresh()


class SnippetsGroupView(Adw.PreferencesGroup):
    '''Group embedded in the Editor page listing the user snippet library.'''

    def __init__(self):
        Adw.PreferencesGroup.__init__(self)
        self.set_title(_('LaTeX snippets'))
        self.set_description(_(
            'Create reusable LaTeX text. Expand it from the completion list, '
            'by pressing Tab after its trigger, or with its own shortcut.'))

        self.tab_switch = Adw.SwitchRow()
        self.tab_switch.set_title(_('Expand snippets with Tab'))
        self.tab_switch.set_subtitle(_(
            'Type a snippet trigger and press Tab to expand it.'))
        self.add(self.tab_switch)

        self.add_button = Gtk.Button.new_from_icon_name('list-add-symbolic')
        self.add_button.set_tooltip_text(_('Add snippet'))
        a11y.label_widget(self.add_button, _('Add snippet'))
        self.add_button.set_valign(Gtk.Align.CENTER)
        self.set_header_suffix(self.add_button)

        self.error_row = Adw.ActionRow()
        self.error_row.add_css_class('error')
        self.error_row.set_visible(False)
        self.add(self.error_row)

        self.empty_row = Adw.ActionRow()
        self.empty_row.set_title(_('No snippets yet'))
        self.empty_row.set_subtitle(_(
            'Add a snippet to type a short trigger and press Tab, or bind a shortcut.'))
        self.empty_row.set_activatable(False)
        self.add(self.empty_row)
        self.rows = []

    def set_error(self, message):
        self.error_row.set_visible(bool(message))
        self.error_row.set_title(message or '')

    def populate(self, snippets, on_edit, on_delete):
        for row in self.rows:
            self.remove(row)
        self.rows = []
        self.empty_row.set_visible(not snippets)

        for snippet in snippets:
            row = Adw.ActionRow()
            row.set_title(snippet.name)
            parts = [snippet.trigger]
            shortcut = shortcut_tooltips.format_shortcut(snippet.shortcut)
            if shortcut:
                parts.append(shortcut)
            parts.append(self._body_summary(snippet.body))
            row.set_subtitle('  ·  '.join(parts))
            row.set_activatable(True)
            row.connect('activated', lambda _row, value=snippet: on_edit(None, value))

            delete_button = Gtk.Button.new_from_icon_name('user-trash-symbolic')
            delete_button.set_tooltip_text(_('Delete snippet'))
            a11y.label_widget(delete_button, _('Delete snippet'))
            delete_button.set_valign(Gtk.Align.CENTER)
            delete_button.add_css_class('flat')
            delete_button.connect('clicked', on_delete, snippet)
            row.add_suffix(delete_button)
            self.add(row)
            self.rows.append(row)

    @staticmethod
    def _body_summary(body):
        summary = ' '.join(body.strip().split())
        return summary[:72] + ('…' if len(summary) > 72 else '')


class SnippetEditorDialog(Adw.Dialog):
    '''Modal form used for both creating and editing one snippet.'''

    def __init__(self, snippet: UserSnippet | None, on_save,
                 on_validate_shortcut=None):
        Adw.Dialog.__init__(self)
        self.snippet = snippet
        self.on_save = on_save
        self.on_validate_shortcut = on_validate_shortcut
        self._shortcut = snippet.shortcut if snippet else ''
        self._capture_controller = None
        self.set_title(_('Edit snippet') if snippet else _('Add snippet'))
        # 宽度 M 档 600（docs/ui-guidelines.md §6.5）；高度内容驱动。
        # 表单：固定设计尺寸，不可拖拽。
        self.set_content_width(600)
        self.set_content_height(520)

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        # 底部已有手动 Cancel 按钮，按 ui-guidelines 禁用默认右上角关闭按钮，
        # 只保留单一关闭入口。
        header.set_show_end_title_buttons(False)
        toolbar.add_top_bar(header)
        self.set_child(toolbar)

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        content.set_margin_top(12)
        content.set_margin_bottom(12)
        content.set_margin_start(12)
        content.set_margin_end(12)
        toolbar.set_content(content)

        group = Adw.PreferencesGroup()
        content.append(group)

        self.name_row = Adw.EntryRow()
        self.name_row.set_title(_('Name'))
        self.name_row.set_text(snippet.name if snippet else '')
        group.add(self.name_row)

        self.trigger_row = Adw.EntryRow()
        self.trigger_row.set_title(_('Trigger'))
        self.trigger_row.set_show_apply_button(False)
        self.trigger_row.set_text(snippet.trigger if snippet else '')
        group.add(self.trigger_row)

        self.shortcut_row = Adw.ActionRow()
        self.shortcut_row.set_title(_('Keyboard shortcut'))
        self.shortcut_row.set_subtitle(_(
            'Optional. Click to record a key combination; Backspace clears it.'))
        self.shortcut_button = Gtk.Button()
        self.shortcut_button.set_valign(Gtk.Align.CENTER)
        self._update_shortcut_button()
        self.shortcut_button.connect('clicked', self.on_shortcut_capture_start)
        self.shortcut_row.add_suffix(self.shortcut_button)
        self.shortcut_row.set_activatable_widget(self.shortcut_button)
        group.add(self.shortcut_row)

        body_label = Gtk.Label(label=_('Snippet body'))
        body_label.set_halign(Gtk.Align.START)
        body_label.add_css_class('heading')
        content.append(body_label)

        self.body_buffer = Gtk.TextBuffer()
        self.body_buffer.set_text(snippet.body if snippet else '')
        body_view = Gtk.TextView(buffer=self.body_buffer)
        body_view.set_monospace(True)
        body_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        content.append(create_text_input_card(
            body_view, min_height=150, hexpand=True, vexpand=True,
            text_margin=10))

        hint = Gtk.Label(label=_(
            'Use • to place the cursor after inserting the snippet. '
            'Type a short trigger such as ta, or a command such as \\tau.'))
        hint.set_halign(Gtk.Align.START)
        hint.add_css_class('dimmed')
        hint.add_css_class('caption')
        hint.set_wrap(True)
        content.append(hint)

        self.error_label = Gtk.Label()
        self.error_label.set_halign(Gtk.Align.START)
        self.error_label.set_wrap(True)
        self.error_label.add_css_class('error')
        self.error_label.set_visible(False)
        content.append(self.error_label)

        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        buttons.set_halign(Gtk.Align.END)
        cancel = Gtk.Button(label=_('Cancel'))
        cancel.connect('clicked', lambda _button: self.close())
        self.save_button = Gtk.Button(label=_('Save'))
        self.save_button.add_css_class('suggested-action')
        self.save_button.connect('clicked', self._on_save_clicked)
        buttons.append(cancel)
        buttons.append(self.save_button)
        content.append(buttons)

        # Return 直通主确认（docs/ui-guidelines.md §6.2）：两个 EntryRow 里按
        # Return 即触发保存（Adw.EntryRow 自带 activates-default）。
        self.set_default_widget(self.save_button)
        self.name_row.set_activates_default(True)
        self.trigger_row.set_activates_default(True)

    def _shortcut_label(self):
        if not self._shortcut:
            return _('Set shortcut')
        return shortcut_tooltips.format_shortcut(self._shortcut)

    def _update_shortcut_button(self):
        self.shortcut_button.set_label(self._shortcut_label())

    def on_shortcut_capture_start(self, button):
        if self._capture_controller is not None:
            self._end_shortcut_capture()
            return
        self.set_error('')
        button.set_label(_('Press keys (Esc cancels)'))
        controller = Gtk.EventControllerKey()
        controller.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        controller.connect('key-pressed', self.on_shortcut_keypress)
        button.add_controller(controller)
        self._capture_controller = controller
        button.grab_focus()

    def on_shortcut_keypress(self, controller, keyval, keycode, state):
        if keyval == Gdk.KEY_Escape:
            self.set_error('')
            self._end_shortcut_capture()
            return True
        if Gtk.keyval_is_modifier(keyval):
            return True
        if keyval in (Gdk.keyval_from_name('BackSpace'),
                      Gdk.keyval_from_name('Delete')):
            self._shortcut = ''
            self.set_error('')
            self._end_shortcut_capture()
            return True
        mask = Gtk.accelerator_get_default_mod_mask()
        if keyval == Gdk.keyval_from_name('space') and (state & mask) == 0:
            return True
        accelerator = normalize_accelerator(
            Gtk.accelerator_name(keyval, state & mask))
        if not is_acceptable_shortcut(accelerator):
            self.set_error(_(
                'Use a key combination with Ctrl, Alt, or Super, or a function key.'))
            return True
        owner = None
        if self.on_validate_shortcut is not None:
            owner = self.on_validate_shortcut(
                accelerator,
                self.snippet.identifier if self.snippet is not None else None)
        if owner is not None:
            self.set_error(_(
                '“{shortcut}” is already used by {owner}. Choose another shortcut.'
            ).format(
                shortcut=shortcut_tooltips.format_shortcut(accelerator),
                owner=owner))
            return True
        self._shortcut = accelerator
        self.set_error('')
        self._end_shortcut_capture()
        return True

    def _end_shortcut_capture(self):
        if self._capture_controller is not None:
            self.shortcut_button.remove_controller(self._capture_controller)
            self._capture_controller = None
        self._update_shortcut_button()

    def _on_save_clicked(self, button):
        start, end = self.body_buffer.get_bounds()
        self.on_save(
            self, self.snippet, self.name_row.get_text(), self.trigger_row.get_text(),
            self.body_buffer.get_text(start, end, False), self._shortcut)

    def set_error(self, message):
        self.error_label.set_text(message)
        self.error_label.set_visible(bool(message))
