# coding: utf-8
#
# Copyright (C) 2026-present Sam-Fic
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.

'''Editor-page group and dialogs for user-defined LaTeX snippets.'''

from __future__ import annotations

import json
import os
import tempfile

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Gtk, Adw, Gdk, Gio

from setzer.app.ui_zoom import UIZoomManager

from setzer.app.service_locator import ServiceLocator
from setzer.helpers import a11y
from setzer.helpers.accelerators import (
    MODIFIER_KEYVAL_NAMES, is_acceptable_shortcut, normalize_accelerator)
from setzer.helpers.text_input_card import create_text_input_card
from setzer.helpers.clamp import create_scaled_preferences_page
from setzer.keyboard_shortcuts import shortcut_tooltips
from setzer.keyboard_shortcuts.reserved_shortcuts import (
    SNIPPET, action_owners, completion_owners, find_shortcut_owner,
    snippet_owners)
from setzer.snippets.importers import literal_only_constructs, parse_import
from setzer.snippets.placeholders import unclosed_placeholder_count
from setzer.snippets.preview import render_snippet_preview
from setzer.snippets.snippet_search import search_snippets
from setzer.snippets.starter_pack import starter_snippets
from setzer.dialogs.preferences.pages.import_preview_dialog import (
    ImportPreviewDialog)
from setzer.dialogs.preferences.pages.snippet_guide import SnippetGuideDialog
from setzer.snippets.user_snippets import (
    UserSnippet, UserSnippetStore, SnippetStoreError)
from setzer.widgets.inline_warning import InlineWarning
from setzer.widgets.search_highlight import (
    escape_markup, highlight_words, query_terms)


class PageSnippets:
    '''Controller for the user snippet preference group.'''

    def __init__(self, preferences, settings, view=None):
        self.preferences = preferences
        self.settings = settings
        self.store = UserSnippetStore(ServiceLocator.get_config_folder())
        self.view = view if view is not None else SnippetsGroupView()
        self.list_view = SnippetsListGroup()
        self.list_page = SnippetsListPage(self.list_view)
        self._editor = None
        self._delete_identifier = None
        self._export_snippets = None
        self._resume_toast = None

    def init(self):
        self.view.manage_row.connect('activated', self.on_manage_clicked)
        self.list_view.add_button.connect('clicked', self.on_add_clicked)
        self.list_view.import_button.connect('clicked', self.on_import_clicked)
        self.list_view.export_button.connect('clicked', self.on_export_clicked)
        self.list_view.starter_button.connect('clicked', self.on_add_starter_clicked)
        self.list_view.guide_button.connect('clicked', self.on_guide_clicked)
        self.view.tab_switch.set_active(
            self.settings.get_value('preferences', 'enable_snippet_tab_expansion'))
        self.view.tab_switch.connect('notify::active', self.on_tab_expansion_toggled)
        self.view.set_completion_mode(
            self.settings.get_value('preferences', 'snippet_completion_mode'))
        self.view.completion_mode_row.connect(
            'notify::selected', self.on_completion_mode_changed)
        self._refresh_autocomplete_labels()
        self.refresh()

    def _autocomplete_key_labels(self):
        manual_label = shortcut_tooltips.format_shortcut(
            self.settings.get_value('preferences', 'autocomplete_manual_trigger'))
        accept_label = shortcut_tooltips.format_shortcut(
            self.settings.get_value('preferences', 'autocomplete_accept'))
        return manual_label, accept_label

    def _refresh_autocomplete_labels(self):
        if self.settings is None:
            return
        manual_label, accept_label = self._autocomplete_key_labels()
        self.view.set_autocomplete_key_labels(manual_label, accept_label)

    def on_manage_clicked(self, row):
        # 偏好对话框是长生命周期单例，二级页控件不随关闭销毁：进入片段库前
        # 丢掉上次的过滤词，否则重开设置列表仍是筛着的。
        self.list_view.reset_search()
        self._refresh_autocomplete_labels()
        self.preferences.view.push_subpage(self.list_page)

    def on_tab_expansion_toggled(self, switch, pspec):
        self.settings.set_value(
            'preferences', 'enable_snippet_tab_expansion', switch.get_active())

    def on_completion_mode_changed(self, row, pspec):
        index = row.get_selected()
        if 0 <= index < len(self.view.completion_modes):
            self.settings.set_value(
                'preferences', 'snippet_completion_mode',
                self.view.completion_modes[index])

    def refresh(self):
        error = None
        try:
            snippets = self.store.list_snippets()
        except SnippetStoreError as store_error:
            snippets = []
            error = str(store_error)
        self.view.set_error(error)
        self.view.set_summary(len(snippets))
        self.list_view.set_error(error)
        self.list_view.populate(snippets, self.on_edit_clicked, self.on_delete_clicked)

    @staticmethod
    def _add_file_filter(filters, name, patterns):
        file_filter = Gtk.FileFilter()
        file_filter.set_name(name)
        for pattern in patterns:
            file_filter.add_pattern(pattern)
        filters.append(file_filter)
        return file_filter

    def on_import_clicked(self, button):
        dialog = Gtk.FileDialog()
        dialog.set_title(_('Import Snippets'))
        filters = Gio.ListStore.new(Gtk.FileFilter)
        all_filter = self._add_file_filter(
            filters, _('Supported snippet files (all)'),
            ('*.json', '*.code-snippets', '*.cfg', '*.snippets',
             '*.yasnippet', '*.txt'))
        self._add_file_filter(
            filters, _('NeoSetzer / VS Code / Raycast JSON (.json, .code-snippets)'),
            ('*.json', '*.code-snippets'))
        self._add_file_filter(
            filters, _('Gummi snippets (.cfg)'), ('*.cfg',))
        self._add_file_filter(
            filters, _('snipMate / UltiSnips snippets (.snippets)'),
            ('*.snippets',))
        self._add_file_filter(
            filters, _('yasnippet snippets (.yasnippet)'), ('*.yasnippet',))
        self._add_file_filter(filters, _('Text files (.txt)'), ('*.txt',))
        dialog.set_filters(filters)
        dialog.set_default_filter(all_filter)
        dialog.open(self.preferences.main_window, None, self._on_import_file_chosen)

    def _on_import_file_chosen(self, dialog, result):
        try:
            file = dialog.open_finish(result)
        except Exception:
            return
        if file is None:
            return
        path = file.get_path()
        if not path:
            self._show_toast(_('The selected file could not be read'))
            return
        try:
            with open(path, 'r', encoding='utf-8') as snippet_file:
                text = snippet_file.read()
        except (OSError, UnicodeDecodeError):
            self._show_toast(_('The selected file could not be read'))
            return

        import_result = parse_import(text, file.get_basename() or path)
        if not import_result.snippets:
            self._show_import_errors(import_result.errors)
            return
        self._present_import_preview(import_result)

    def _show_import_errors(self, errors):
        body = '\n'.join(errors[:8]) or _('The file contains no snippets')
        if len(errors) > 8:
            body += '\n' + _('…and {count} more problems').format(
                count=len(errors) - 8)
        dialog = Adw.AlertDialog(
            heading=_('Nothing to Import'),
            body=body)
        dialog.add_response('close', _('Close'))
        dialog.set_close_response('close')
        dialog.present(self.preferences.view)

    def _present_import_preview(self, import_result):
        try:
            existing = self.store.list_snippets()
        except SnippetStoreError as error:
            self._show_toast(str(error))
            return
        # 干跑一遍真实的合并逻辑，不写库：这样预览给出的「将丢弃的快捷键」
        # 与实际导入完全同源，不用在对话框里复制一份冲突判断。
        try:
            preview = self.store.import_snippets(
                import_result.snippets, reserved_shortcuts=self._reserved_shortcuts(),
                dry_run=True)
        except SnippetStoreError as error:
            self._show_toast(str(error))
            return
        existing_triggers = {snippet.trigger for snippet in existing}
        duplicates = 0
        invalid = 0
        seen = set()
        errors = list(import_result.errors)
        for entry in import_result.snippets:
            # 触发器大小写敏感（\pi 与 \Pi 是两条片段），预览必须与入库同规则。
            key = entry.trigger.strip()
            if key in existing_triggers or key in seen:
                duplicates += 1
            seen.add(key)
            try:
                self.store.validate_name(entry.name)
                self.store.validate_trigger(entry.trigger)
                self.store.validate_body(entry.body)
            except SnippetStoreError as error:
                invalid += 1
                errors.append('{}: {}'.format(entry.trigger, error))

        lines = [_('Parsed {count} snippets').format(count=len(import_result.snippets))]
        if duplicates:
            lines.append(_(
                '{count} already exist or repeat in this file').format(count=duplicates))
        if invalid:
            lines.append(_('{count} cannot be imported').format(count=invalid))
        if preview.dropped_shortcuts:
            lines.append(_(
                '{count} shortcuts could not be imported and were dropped; '
                'their bodies and triggers are kept'
            ).format(count=preview.dropped_shortcuts))
        if errors:
            lines.append('')
            lines.extend(errors[:6])
            if len(errors) > 6:
                lines.append(_('…and {count} more problems').format(
                    count=len(errors) - 6))
        if import_result.warnings:
            lines.append('')
            lines.append(_(
                '{count} snippets use syntax that will be inserted literally'
            ).format(count=len(import_result.warnings)))
            lines.extend('    ' + warning
                         for warning in import_result.warnings[:6])
            if len(import_result.warnings) > 6:
                lines.append(_('…and {count} more warnings').format(
                    count=len(import_result.warnings) - 6))

        self._dismiss_resume_toast()
        owner_objects = {}
        for owner in self._structured_owners(include_snippets=False):
            key = normalize_accelerator(owner.accelerator)
            if key and key not in owner_objects:
                owner_objects[key] = owner

        entries = import_result.snippets

        def _confirm(response):
            self._perform_import(entries, response)

        def _open_shortcut(kind, identifier):
            self._dismiss_resume_toast()
            self.preferences.reveal_page('shortcuts')
            page_shortcuts = getattr(self.preferences, 'page_shortcuts', None)
            if page_shortcuts is not None:
                page_shortcuts.focus_shortcut_target(kind, identifier)
            self._show_resume_import_toast(import_result)

        dialog = ImportPreviewDialog(
            '\n'.join(lines), preview, entries, owner_objects, duplicates,
            _confirm, _open_shortcut)
        dialog.present(self.preferences.view)
        return dialog

    def _dismiss_resume_toast(self):
        toast = self._resume_toast
        self._resume_toast = None
        if toast is not None:
            toast.dismiss()

    def _show_resume_import_toast(self, import_result):
        self._dismiss_resume_toast()
        toast = Adw.Toast.new(_('Adjust the shortcut, then resume the import'))
        toast.set_timeout(0)
        toast.set_button_label(_('Resume Import'))

        def _resume(clicked_toast):
            if self._resume_toast is clicked_toast:
                self._resume_toast = None
            clicked_toast.dismiss()
            self._present_import_preview(import_result)

        def _dismissed(dismissed_toast):
            if self._resume_toast is dismissed_toast:
                self._resume_toast = None

        toast.connect('button-clicked', _resume)
        toast.connect('dismissed', _dismissed)
        self._resume_toast = toast
        view = getattr(self.preferences, 'view', None)
        if view is not None and hasattr(view, 'add_toast'):
            view.add_toast(toast)

    def on_add_starter_clicked(self, button):
        try:
            summary = self.store.import_snippets(
                starter_snippets(), overwrite=False)
        except SnippetStoreError as error:
            self.list_view.set_error(str(error))
            return
        self.refresh()
        if summary.imported == 0 and summary.skipped:
            self._show_toast(_('All example snippets already exist in the library'))

    def on_guide_clicked(self, button):
        manual_label, accept_label = self._autocomplete_key_labels()
        dialog = SnippetGuideDialog(manual_label, accept_label)
        dialog.present(self.preferences.view)

    def _perform_import(self, entries, response):
        if response not in ('import', 'skip', 'overwrite'):
            return
        self._dismiss_resume_toast()
        try:
            summary = self.store.import_snippets(
                entries, overwrite=response == 'overwrite',
                reserved_shortcuts=self._reserved_shortcuts())
        except SnippetStoreError as error:
            self._show_toast(str(error))
            return
        self.refresh()
        message = _(
            'Imported {imported}, updated {updated}, skipped {skipped}, invalid {invalid}'
        ).format(
            imported=summary.imported, updated=summary.updated,
            skipped=summary.skipped, invalid=summary.invalid)
        if summary.dropped_shortcuts:
            message += ' ' + _(
                '{count} shortcuts could not be imported and were dropped'
            ).format(count=summary.dropped_shortcuts)
        self._show_toast(message)

    def on_export_clicked(self, button):
        try:
            snippets = self.store.list_snippets()
        except SnippetStoreError as error:
            self._show_toast(str(error))
            return
        if not snippets:
            self._show_toast(_('There are no snippets to export'))
            return

        dialog = Gtk.FileDialog()
        dialog.set_title(_('Export Snippets'))
        dialog.set_initial_name('neosetzer-snippets.json')
        json_filter = Gtk.FileFilter()
        json_filter.set_name(_('JSON files'))
        json_filter.add_pattern('*.json')
        dialog.set_default_filter(json_filter)
        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(json_filter)
        dialog.set_filters(filters)
        self._export_snippets = snippets
        dialog.save(self.preferences.main_window, None, self._on_export_file_chosen)

    def _on_export_file_chosen(self, dialog, result):
        try:
            file = dialog.save_finish(result)
        except Exception:
            self._export_snippets = None
            return
        snippets = self._export_snippets
        self._export_snippets = None
        if file is None or snippets is None:
            return
        path = file.get_path()
        if not path:
            self._show_toast(_('The selected file could not be written'))
            return
        content = json.dumps({
            'format': 'neosetzer-snippets',
            'version': 1,
            'snippets': [snippet.to_export_dict() for snippet in snippets],
        }, ensure_ascii=False, indent=2, sort_keys=True) + '\n'
        # 与片段库同一套原子写：覆盖已有分享文件时中途失败不会留下半截 JSON。
        temporary_path = None
        try:
            descriptor, temporary_path = tempfile.mkstemp(
                prefix='.neosetzer-snippets-', suffix='.json',
                dir=os.path.dirname(os.path.abspath(path)), text=True)
            with os.fdopen(descriptor, 'w', encoding='utf-8', newline='\n') as output_file:
                output_file.write(content)
                output_file.flush()
                os.fsync(output_file.fileno())
            os.replace(temporary_path, path)
            temporary_path = None
        except OSError:
            self._show_toast(_('The selected file could not be written'))
            return
        finally:
            if temporary_path is not None:
                try:
                    os.unlink(temporary_path)
                except OSError:
                    pass
        self._show_toast(_('Snippets exported to “{}”').format(
            file.get_basename() or path))

    def _show_toast(self, message):
        # Adw.Toast title 按 Pango markup 解析，导出文件名等用户内容必须转义。
        toast = Adw.Toast.new(escape_markup(message))
        toast.set_timeout(5)
        view = getattr(self.preferences, 'view', None)
        if view is not None and hasattr(view, 'add_toast'):
            view.add_toast(toast)

    def on_add_clicked(self, button):
        self._open_editor(None)

    def on_edit_clicked(self, button, snippet):
        self._open_editor(snippet)

    def _open_editor(self, snippet):
        editor = SnippetEditorDialog(
            snippet, self.on_editor_save, self._shortcut_conflict)
        self._editor = editor
        editor.present(self.preferences.view)

    def _list_existing_snippets(self):
        try:
            return self.store.list_snippets()
        except SnippetStoreError:
            return []

    def _structured_owners(self, include_snippets=True):
        '''ShortcutOwner entries with specific action / completion labels.'''
        page_shortcuts = getattr(self.preferences, 'page_shortcuts', None)
        action_labels = getattr(page_shortcuts, 'get_action_title', None)
        completion_labels = getattr(
            page_shortcuts, 'completion_owner_label', None)
        main_window = getattr(self.preferences, 'main_window', None)
        app = getattr(main_window, 'app', None)
        owners = action_owners(
            self.settings, app, label_resolver=action_labels)
        owners += completion_owners(
            self.settings, label_resolver=completion_labels)
        if include_snippets:
            owners += snippet_owners(self._list_existing_snippets())
        return owners

    def _shortcut_conflict(self, shortcut, identifier):
        if not shortcut:
            return None
        owners = self._structured_owners(include_snippets=True)
        owner = find_shortcut_owner(
            shortcut, owners, ignore_kind=SNIPPET, ignore_identifier=identifier)
        return owner.label if owner is not None else None

    def _reserved_shortcuts(self):
        '''Return ``{accelerator: owner}`` for shortcuts owned outside the library.

        带占用者标签而非裸集合：导入预览要能说清「Alt+Shift+L 被谁占了」，
        否则用户只看到「快捷键被丢弃」却不知道去偏好设置里改哪一项。
        库内片段快捷键仍由 import_snippets 的 used_shortcuts 处理。
        '''
        owners = {}
        for owner in self._structured_owners(include_snippets=False):
            accelerator = normalize_accelerator(owner.accelerator)
            if accelerator and accelerator not in owners:
                owners[accelerator] = owner.label
        return owners

    def on_editor_save(self, editor, snippet, name, trigger, body, shortcut,
                       enabled=True):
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
                self.store.create(name, trigger, body, shortcut, enabled=enabled)
            else:
                self.store.update(
                    snippet.identifier, name, trigger, body, shortcut,
                    enabled=enabled)
        except SnippetStoreError as error:
            editor.set_error(str(error))
            return
        editor.close_after_save()
        self.refresh()

    def on_delete_clicked(self, button, snippet):
        dialog = Adw.AlertDialog(
            heading=_('Delete Snippet?'),
            body=_('The snippet “{}” will be permanently removed').format(snippet.name))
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
            self.list_view.set_error(str(error))
        self.refresh()


class SnippetsGroupView(Adw.PreferencesGroup):
    '''Compact snippet section embedded in the Editor preferences page.'''

    def __init__(self):
        Adw.PreferencesGroup.__init__(self)
        self.set_title(_('LaTeX Snippets'))
        self.set_description(_(
            'Expand snippets with Tab, their own shortcut, the completion list, '
            'or the Insert Snippet picker'))

        self.tab_switch = Adw.SwitchRow()
        self.tab_switch.set_title(_('Expand Snippets With Tab'))
        self.tab_switch.set_subtitle(_(
            'Type a snippet trigger and press Tab to expand it'))
        self.add(self.tab_switch)

        self.completion_modes = ('automatic', 'manual')
        self.completion_mode_row = Adw.ComboRow()
        self.completion_mode_row.set_title(_('Suggest snippets in autocomplete'))
        self.completion_mode_row.set_subtitle(_(
            'Manual only shows snippets when you open autocomplete yourself'))
        self.completion_mode_row.set_model(Gtk.StringList.new([
            _('Automatically'), _('Manual only')]))
        self.add(self.completion_mode_row)

        self.manage_row = Adw.ActionRow()
        self.manage_row.set_title(_('Manage Snippets'))
        self.manage_row.set_subtitle(_('No snippets yet'))
        self.manage_row.set_activatable(True)
        arrow = Gtk.Image.new_from_icon_name('go-next-symbolic')
        arrow.set_valign(Gtk.Align.CENTER)
        arrow.add_css_class('dimmed')
        self.manage_row.add_suffix(arrow)
        self.add(self.manage_row)

        self.error_row = Adw.ActionRow()
        self.error_row.add_css_class('error')
        self.error_row.set_visible(False)
        self.add(self.error_row)

    def set_autocomplete_key_labels(self, manual_label, accept_label):
        self.completion_mode_row.set_subtitle(_(
            'Manual shows snippets after {manual}; accept with {accept}'
        ).format(manual=manual_label, accept=accept_label))

    def set_summary(self, count):
        if count <= 0:
            subtitle = _('No snippets yet')
        else:
            subtitle = ngettext(
                '{count} snippet', '{count} snippets', count).format(count=count)
        self.manage_row.set_subtitle(subtitle)

    def set_completion_mode(self, mode):
        try:
            index = self.completion_modes.index(mode)
        except ValueError:
            index = 1
        self.completion_mode_row.set_selected(index)

    def set_error(self, message):
        self.error_row.set_visible(bool(message))
        # 错误串可能含用户目录路径，行标题按 markup 解析，需转义。
        self.error_row.set_title(escape_markup(message) if message else '')


class SnippetsListGroup(Adw.PreferencesGroup):
    '''Full snippet library, shown on its own navigation page.'''

    def __init__(self):
        Adw.PreferencesGroup.__init__(self)
        self.set_title(_('Snippet Library'))
        self.set_description(_(
            'Add, edit, import, or export snippets. Changes apply to every LaTeX document.'))

        self.import_button = Gtk.Button.new_from_icon_name('import-symbolic')
        self.import_button.set_tooltip_text(_('Import Snippets'))
        a11y.label_widget(self.import_button, _('Import Snippets'))
        self.import_button.set_valign(Gtk.Align.CENTER)
        self.import_button.add_css_class('flat')

        self.export_button = Gtk.Button.new_from_icon_name('export-symbolic')
        self.export_button.set_tooltip_text(_('Export Snippets'))
        a11y.label_widget(self.export_button, _('Export Snippets'))
        self.export_button.set_valign(Gtk.Align.CENTER)
        self.export_button.add_css_class('flat')

        self.add_button = Gtk.Button.new_from_icon_name('list-add-symbolic')
        self.add_button.set_tooltip_text(_('Add Snippet'))
        a11y.label_widget(self.add_button, _('Add Snippet'))
        self.add_button.set_valign(Gtk.Align.CENTER)

        header_buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=UIZoomManager.scale_px(6))
        header_buttons.append(self.import_button)
        header_buttons.append(self.export_button)
        header_buttons.append(self.add_button)
        self.set_header_suffix(header_buttons)

        self.search_entry = Gtk.SearchEntry()
        self.search_entry.set_placeholder_text(
            _('Search snippets by name or trigger'))
        self.search_entry.set_hexpand(True)
        self.search_entry.connect('search-changed', self.on_search_changed)
        # PreferencesGroup 会把非 AdwPreferencesRow 子件排到列表之后，
        # 搜索框单独成组置于列表上方（同 document_switcher）。
        self.search_group = Adw.PreferencesGroup()
        self.search_group.add(self.search_entry)

        self.error_row = Adw.ActionRow()
        self.error_row.add_css_class('error')
        self.error_row.set_visible(False)
        self.add(self.error_row)

        self.empty_row = Adw.ActionRow()
        self.empty_row.set_title(_('No Snippets Yet'))
        self.empty_row.set_subtitle(self._default_empty_subtitle())
        self.empty_row.set_activatable(False)
        self.add(self.empty_row)
        self.rows = []
        self._snippets = []
        self._on_edit = None
        self._on_delete = None

        self.guide_button = Gtk.Button(label=_('Guide'))
        self.guide_button.set_valign(Gtk.Align.CENTER)

        self.tools_group = Adw.PreferencesGroup()
        self.starter_row = Adw.ActionRow()
        self.starter_row.set_title(_('Example Snippets'))
        self.starter_row.set_subtitle(_(
            'Add basic LaTeX snippets using triggers only, with no keyboard '
            'shortcuts. Existing triggers are kept.'))
        self.starter_button = Gtk.Button(label=_('Add'))
        self.starter_button.set_valign(Gtk.Align.CENTER)
        self.starter_row.add_suffix(self.starter_button)
        self.starter_row.set_activatable_widget(self.starter_button)
        self.tools_group.add(self.starter_row)

    @staticmethod
    def _default_empty_subtitle():
        return _(
            'Add a snippet, import a file, or try the example snippets below')

    def set_error(self, message):
        self.error_row.set_visible(bool(message))
        # 错误串可能含用户目录路径，行标题按 markup 解析，需转义。
        self.error_row.set_title(escape_markup(message) if message else '')

    def on_search_changed(self, entry):
        self._render()

    def reset_search(self):
        '''丢掉过滤词并恢复完整列表，供每次进入片段库时调用。

        不依赖 ``set_text`` 是否会触发 ``search-changed``，显式重画一次；
        文本已为空时直接返回，避免白白重建行（会打断列表滚动位置）。
        '''
        if not self.search_entry.get_text():
            return
        self.search_entry.set_text('')
        self._render()

    def populate(self, snippets, on_edit, on_delete):
        self._snippets = list(snippets)
        self._on_edit = on_edit
        self._on_delete = on_delete
        self.search_entry.set_sensitive(bool(snippets))
        self._render()

    def _render(self):
        for row in self.rows:
            self.remove(row)
        self.rows = []

        query = self.search_entry.get_text()
        terms = query_terms(query)
        matches = search_snippets(self._snippets, query)
        if not matches:
            if query.strip() and self._snippets:
                self.empty_row.set_title(_('No Matching Snippets'))
                self.empty_row.set_subtitle(_('Try a different search'))
            else:
                self.empty_row.set_title(_('No Snippets Yet'))
                self.empty_row.set_subtitle(self._default_empty_subtitle())
            self.empty_row.set_visible(True)
            return
        self.empty_row.set_visible(False)

        for snippet in matches:
            row = Adw.ActionRow()
            # title/subtitle 默认按 Pango markup 解析（use_markup = TRUE）：
            # 片段名与正文里的 `&` / `<` / `>` 必须先转义，否则整行文本
            # 被 set_markup 丢弃。highlight_words 内部已转义并加粗命中词。
            row.set_use_markup(True)
            row.set_title(highlight_words(snippet.name, terms))
            parts = []
            if not getattr(snippet, 'enabled', True):
                parts.append(_('Disabled'))
            parts.append(snippet.trigger)
            parts.append(self._body_summary(snippet.body))
            row.set_subtitle(highlight_words('  ·  '.join(parts), terms))
            row.set_activatable(True)
            row.connect('activated',
                        lambda _row, value=snippet: self._on_edit(None, value))

            # 快捷键在行尾用 Adw.ShortcutLabel 渲染成键帽（对齐命令面板
            # 与 Insert Snippet 弹窗），删除按钮紧随其后。
            if snippet.shortcut:
                shortcut_label = Adw.ShortcutLabel(
                    accelerator=snippet.shortcut)
                shortcut_label.set_valign(Gtk.Align.CENTER)
                row.add_suffix(shortcut_label)

            delete_button = Gtk.Button.new_from_icon_name('user-trash-symbolic')
            delete_button.set_tooltip_text(_('Delete Snippet'))
            a11y.label_widget(delete_button, _('Delete Snippet'))
            delete_button.set_valign(Gtk.Align.CENTER)
            delete_button.add_css_class('flat')
            delete_button.connect('clicked', self._on_delete, snippet)
            row.add_suffix(delete_button)
            self.add(row)
            self.rows.append(row)

    @staticmethod
    def _body_summary(body):
        summary = ' '.join(body.strip().split())
        return summary[:72] + ('…' if len(summary) > 72 else '')


class SnippetsListPage(Adw.NavigationPage):
    '''Secondary preferences page that owns the full snippet library.'''

    def __init__(self, group):
        Adw.NavigationPage.__init__(self)
        self.set_title(_('LaTeX Snippets'))

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        header.set_show_back_button(True)
        header.set_title_widget(Adw.WindowTitle(title=_('LaTeX Snippets')))
        header.pack_end(group.guide_button)
        toolbar.add_top_bar(header)

        page = create_scaled_preferences_page()
        page.add(group.search_group)
        page.add(group)
        page.add(group.tools_group)
        toolbar.set_content(page)
        self.set_child(toolbar)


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
        self._allow_close = False
        self.set_title(_('Edit Snippet') if snippet else _('Add Snippet'))
        # 宽度 M 档 600（docs/ui-guidelines.md §6.5）。高度容纳表单 + 正文编辑 +
        # 插入预览标题与图例；正文与预览卡片各自限高滚动，小窗超出部分在框内滚动。
        self.set_content_width(UIZoomManager.scale_px(600))
        self.set_content_height(UIZoomManager.scale_px(700))

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        # 头部栏单一关闭入口：Cancel 左、Save 右；禁用默认窗口按钮。
        header.set_show_start_title_buttons(False)
        header.set_show_end_title_buttons(False)
        toolbar.add_top_bar(header)
        self.set_child(toolbar)

        cancel = Gtk.Button(label=_('Cancel'))
        cancel.connect('clicked', lambda _button: self.close())
        header.pack_start(cancel)
        self.save_button = Gtk.Button(label=_('Save'))
        self.save_button.add_css_class('suggested-action')
        self.save_button.connect('clicked', self._on_save_clicked)
        header.pack_end(self.save_button)

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=UIZoomManager.scale_px(12))
        content.set_margin_top(UIZoomManager.scale_px(12))
        content.set_margin_bottom(UIZoomManager.scale_px(12))
        content.set_margin_start(UIZoomManager.scale_px(12))
        content.set_margin_end(UIZoomManager.scale_px(12))
        scrolled = Gtk.ScrolledWindow()
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scrolled.set_child(content)
        scrolled.set_vexpand(True)
        toolbar.set_content(scrolled)

        group = Adw.PreferencesGroup()
        content.append(group)

        self.name_row = Adw.EntryRow()
        self.name_row.set_title(_('Name'))
        self.name_row.set_text(snippet.name if snippet else '')
        group.add(self.name_row)

        self.trigger_row = Adw.EntryRow()
        self.trigger_row.set_title(_('Trigger'))
        self.trigger_row.set_show_apply_button(False)
        self.trigger_row.set_tooltip_text(_(
            '2–24 letters or digits starting with a letter, or a LaTeX command '
            'such as \\tau; case-sensitive and matched as a whole word'))
        self.trigger_row.set_text(snippet.trigger if snippet else '')
        group.add(self.trigger_row)

        self.shortcut_row = Adw.ActionRow()
        self.shortcut_row.set_title(_('Keyboard Shortcut'))
        self.shortcut_row.set_subtitle(_(
            'Optional. Use Ctrl, Alt, or Super, or F1–F12; click to record, '
            'and press Backspace or Delete to clear'))
        self.shortcut_button = Gtk.Button()
        self.shortcut_button.set_valign(Gtk.Align.CENTER)
        self._update_shortcut_button()
        self.shortcut_button.connect('clicked', self.on_shortcut_capture_start)
        self.shortcut_row.add_suffix(self.shortcut_button)
        self.shortcut_row.set_activatable_widget(self.shortcut_button)
        group.add(self.shortcut_row)

        self.enabled_row = Adw.SwitchRow()
        self.enabled_row.set_title(_('Enabled'))
        self.enabled_row.set_subtitle(_(
            'Allow expansion with Tab, shortcut, autocomplete, and Insert Snippet'))
        self.enabled_row.set_active(snippet.enabled if snippet else True)
        group.add(self.enabled_row)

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
            body_view, min_height=140, max_height=180, hexpand=True,
            vexpand=False, text_margin=10))

        hint = Gtk.Label(label=_(
            'Use $1 for cursor stops, ${1:default} for pre-filled text, and $0 '
            'for the final cursor; matching numbers are mirrored. $SELECTED_TEXT '
            'inserts the current selection. • also works as a legacy stop.'))
        hint.set_halign(Gtk.Align.START)
        hint.add_css_class('dimmed')
        hint.add_css_class('caption')
        hint.set_wrap(True)
        content.append(hint)

        # 行内警告统一组件（§8.3.5）：警告图标 + 警告色文字，默认字号；显隐/改字
        # 由 _update_body_warning 控制，不用无图标纯文字样式。
        self.body_warning = InlineWarning()
        self.body_warning_label = self.body_warning.label
        self.body_warning.set_visible(False)
        content.append(self.body_warning)
        self.body_buffer.connect('changed', self._update_body_warning)

        preview_label = Gtk.Label(label=_('Insertion preview'))
        preview_label.set_halign(Gtk.Align.START)
        preview_label.add_css_class('heading')
        content.append(preview_label)

        self.preview_stops_label = Gtk.Label()
        self.preview_stops_label.set_halign(Gtk.Align.START)
        self.preview_stops_label.set_wrap(True)
        self.preview_stops_label.add_css_class('caption')
        self.preview_stops_label.add_css_class('dimmed')
        content.append(self.preview_stops_label)

        self.preview_note_label = Gtk.Label()
        self.preview_note_label.set_halign(Gtk.Align.START)
        self.preview_note_label.set_wrap(True)
        self.preview_note_label.add_css_class('dimmed')
        self.preview_note_label.add_css_class('caption')
        content.append(self.preview_note_label)

        self.preview_buffer = Gtk.TextBuffer()
        preview_view = Gtk.TextView(buffer=self.preview_buffer)
        preview_view.set_monospace(True)
        preview_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        preview_view.set_editable(False)
        preview_view.set_cursor_visible(False)
        content.append(create_text_input_card(
            preview_view, min_height=80, max_height=130, hexpand=True,
            vexpand=False))
        self._update_preview()

        self.error_label = Gtk.Label()
        self.error_label.set_halign(Gtk.Align.START)
        self.error_label.set_wrap(True)
        self.error_label.add_css_class('error')
        self.error_label.set_visible(False)
        content.append(self.error_label)

        # Return 直通主确认（docs/ui-guidelines.md §6.2）：两个 EntryRow 里按
        # Return 即触发保存（Adw.EntryRow 自带 activates-default）。
        self.set_default_widget(self.save_button)
        self.name_row.set_activates_default(True)
        self.trigger_row.set_activates_default(True)

        self._initial_state = self._current_state()
        self._discard_dialog_open = False
        # Adw.Dialog 的 close-attempt 是 void 信号，不能靠返回值拦截；正确
        # 做法是脏表单时把 can-close 置 False，用户按 Cancel / Esc 时信号
        # 发出、对话框不关，这里再弹确认。保存成功走 close_after_save()。
        self.set_can_close(True)
        self.connect('close-attempt', self._on_close_attempt)
        self.name_row.connect('notify::text', self._on_field_changed)
        self.trigger_row.connect('notify::text', self._on_field_changed)
        self.enabled_row.connect('notify::active', self._on_field_changed)

    def _current_state(self):
        start, end = self.body_buffer.get_bounds()
        return (
            self.name_row.get_text(),
            self.trigger_row.get_text(),
            self.body_buffer.get_text(start, end, False),
            self._shortcut,
            self.enabled_row.get_active(),
        )

    def _is_dirty(self):
        initial = getattr(self, '_initial_state', None)
        return initial is not None and self._current_state() != initial

    def _on_field_changed(self, row, pspec):
        self._sync_can_close()

    def _sync_can_close(self):
        self.set_can_close(self._allow_close or not self._is_dirty())

    def close_after_save(self):
        '''Close from the Save path, bypassing the discard prompt.'''
        self._allow_close = True
        self.set_can_close(True)
        Adw.Dialog.close(self)

    def _on_close_attempt(self, dialog):
        if self._allow_close or not self._is_dirty() or self._discard_dialog_open:
            return
        self._discard_dialog_open = True
        alert = Adw.AlertDialog(
            heading=_('Discard Changes?'),
            body=_('The changes to this snippet will be lost'))
        alert.add_response('cancel', _('Keep Editing'))
        alert.add_response('discard', _('Discard'))
        alert.set_response_appearance('discard', Adw.ResponseAppearance.DESTRUCTIVE)
        alert.set_default_response('cancel')
        alert.set_close_response('cancel')
        alert.choose(self, None, self._on_discard_response)

    def _on_discard_response(self, dialog, result):
        self._discard_dialog_open = False
        try:
            response = dialog.choose_finish(result)
        except Exception:
            return
        if response == 'discard':
            self._allow_close = True
            self.set_can_close(True)
            Adw.Dialog.close(self)

    def _update_body_warning(self, buffer):
        start, end = buffer.get_bounds()
        text = buffer.get_text(start, end, False)
        count = unclosed_placeholder_count(text)
        warnings = []
        if count:
            warnings.append(ngettext(
                '{count} unclosed placeholder will be inserted literally',
                '{count} unclosed placeholders will be inserted literally',
                count).format(count=count))
        literal = literal_only_constructs(text)
        if literal:
            warnings.append(_(
                'Inserted literally without evaluation: {items}'
            ).format(items=', '.join(literal)))
        self.body_warning.set_visible(bool(warnings))
        if warnings:
            self.body_warning_label.set_text('\n'.join(warnings))
        self._update_preview()
        self._sync_can_close()

    def _update_preview(self):
        start, end = self.body_buffer.get_bounds()
        body = self.body_buffer.get_text(start, end, False)
        pv = render_snippet_preview(body, selected_text=_('selected text'))
        sequence = ' → '.join(str(number) for number in pv.stops)
        text = _('Stops (Tab order): {sequence}').format(sequence=sequence)
        if pv.mirrored:
            text += '  ·  ' + _('Mirrored: {numbers}').format(
                numbers=', '.join(str(number) for number in pv.mirrored))
        self.preview_stops_label.set_text(text)
        self.preview_buffer.set_text(pv.annotated_text)
        note = _(
            '⟨n⟩ marks cursor stop n in this preview and is never inserted '
            'into the document')
        if pv.has_selected_text:
            note += ' ' + _('(“selected text” stands in for the current '
                            'selection and becomes empty when nothing is '
                            'selected)')
        self.preview_note_label.set_text(note)

    def _shortcut_label(self):
        if not self._shortcut:
            return _('Set Shortcut')
        return shortcut_tooltips.format_shortcut(self._shortcut)

    def _update_shortcut_button(self):
        self.shortcut_button.set_label(self._shortcut_label())

    def on_shortcut_capture_start(self, button):
        if self._capture_controller is not None:
            self._end_shortcut_capture()
            return
        self.set_error('')
        button.set_label(_('Press Keys (Esc Cancels)'))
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
        if Gdk.keyval_name(keyval) in MODIFIER_KEYVAL_NAMES:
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
                'Use a key combination with Ctrl, Alt, or Super, or a function key'))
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
        self._sync_can_close()

    def _on_save_clicked(self, button):
        start, end = self.body_buffer.get_bounds()
        self.on_save(
            self, self.snippet, self.name_row.get_text(), self.trigger_row.get_text(),
            self.body_buffer.get_text(start, end, False), self._shortcut,
            self.enabled_row.get_active())

    def set_error(self, message):
        self.error_label.set_text(message)
        self.error_label.set_visible(bool(message))
