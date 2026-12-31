# coding: utf-8
#
# Copyright (C) 2026-present Sam-Fic
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.

'''Import preview dialog: summary, merge policy, conflicts, and insertion preview.'''

from __future__ import annotations

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Gtk, Adw, Pango

from setzer.app.ui_zoom import UIZoomManager
from setzer.helpers import a11y
from setzer.helpers.accelerators import normalize_accelerator
from setzer.helpers.clamp import (
    create_scaled_preferences_page, scale_dialog_clamps_on_map)
from setzer.keyboard_shortcuts import shortcut_tooltips
from setzer.snippets.preview import render_snippet_preview
from setzer.widgets.search_highlight import escape_markup


class ImportPreviewDialog(Adw.Dialog):
    '''Decision dialog with scrollable preview content.

    Uses ``Adw.Dialog`` + ``Adw.PreferencesPage`` rather than ``Adw.AlertDialog``
    with a large ``extra_child``: the alert container squeezes wide multi-row
    groups into a narrow strip on short windows and stacks full-width response
    buttons over the content.
    '''

    def __init__(self, summary_text, preview, entries, owner_objects,
                 duplicates, on_confirm, on_open_shortcut):
        Adw.Dialog.__init__(self)
        self.set_title(_('Import Snippets?'))
        # 宽度 M 档 600（docs/ui-guidelines.md §6.5）；高度为偏好页内容锚点，
        # 内容在 PreferencesPage 自带的唯一滚动层里滚动，头栏按钮固定可达。
        self.set_content_width(UIZoomManager.scale_px(600))
        self.set_content_height(UIZoomManager.scale_px(640))

        self._duplicates = duplicates > 0
        self._on_confirm = on_confirm
        self._on_open_shortcut = on_open_shortcut

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        header.set_show_start_title_buttons(False)
        header.set_show_end_title_buttons(False)
        toolbar.add_top_bar(header)

        cancel = Gtk.Button(label=_('Cancel'))
        cancel.connect('clicked', lambda _button: self.close())
        header.pack_start(cancel)

        self.import_button = Gtk.Button(
            label=_('Skip Existing') if self._duplicates else _('Import'))
        self.import_button.add_css_class('suggested-action')
        self.import_button.connect('clicked', self._on_import_clicked)
        header.pack_end(self.import_button)

        page = create_scaled_preferences_page()
        toolbar.set_content(page)
        self.set_child(toolbar)
        scale_dialog_clamps_on_map(self)
        self.set_default_widget(self.import_button)

        summary_group = Adw.PreferencesGroup(title=_('Import Summary'))
        summary_group.set_description(escape_markup(summary_text))
        page.add(summary_group)

        if self._duplicates:
            self._build_policy_group(page)
        if preview.dropped:
            self._build_conflicts_group(page, preview, owner_objects)
        self._build_preview_group(page, entries)

    def _build_policy_group(self, page):
        group = Adw.PreferencesGroup(title=_('Existing Snippets'))
        self.skip_radio = Gtk.CheckButton()
        self.overwrite_radio = Gtk.CheckButton()
        self.overwrite_radio.set_group(self.skip_radio)
        self.skip_radio.set_active(True)

        for radio, title in (
                (self.skip_radio, _('Skip Existing')),
                (self.overwrite_radio, _('Overwrite Existing'))):
            row = Adw.ActionRow()
            row.set_title(title)
            radio.set_valign(Gtk.Align.CENTER)
            a11y.label_widget(radio, title)
            row.add_prefix(radio)
            row.set_activatable_widget(radio)
            group.add(row)

        self.skip_radio.connect('toggled', self._sync_primary_label)
        self.overwrite_radio.connect('toggled', self._sync_primary_label)
        page.add(group)

    def _sync_primary_label(self, *_args):
        if not self._duplicates:
            self.import_button.set_label(_('Import'))
        elif self.overwrite_radio.get_active():
            self.import_button.set_label(_('Overwrite Existing'))
        else:
            self.import_button.set_label(_('Skip Existing'))

    def _build_conflicts_group(self, page, preview, owner_objects):
        group = Adw.PreferencesGroup(title=_('Shortcut Details'))
        shown = 0
        for trigger, shortcut, owner_label in preview.dropped:
            if shown >= 6:
                break
            shown += 1
            row = Adw.ActionRow()
            row.set_title(escape_markup(trigger))
            valid_shortcut = False
            if shortcut:
                parsed = Gtk.accelerator_parse(shortcut)
                valid_shortcut = bool(parsed[0] and parsed[1])
            if owner_label and valid_shortcut:
                row.set_subtitle(escape_markup(owner_label))
                # 有效键用键帽展示（与命令面板 / 片段列表同款），副标题只留占用者。
                shortcut_label = Adw.ShortcutLabel(accelerator=shortcut)
                shortcut_label.set_valign(Gtk.Align.CENTER)
                row.add_suffix(shortcut_label)
            else:
                formatted = shortcut_tooltips.format_shortcut(shortcut) or shortcut
                if owner_label:
                    detail = '{} · {}'.format(formatted, owner_label)
                else:
                    detail = '{} · {}'.format(
                        formatted, _('Invalid key combination'))
                row.set_subtitle(escape_markup(detail))
            owner_obj = owner_objects.get(normalize_accelerator(shortcut))
            if owner_obj is not None:
                button = Gtk.Button(label=_('Open Keyboard Shortcuts'))
                button.set_valign(Gtk.Align.CENTER)
                button.connect(
                    'clicked', self._on_open_shortcut_clicked,
                    owner_obj.kind, owner_obj.identifier)
                row.add_suffix(button)
                row.set_activatable_widget(button)
            group.add(row)

        if len(preview.dropped) > shown:
            more = Adw.ActionRow()
            more.set_title(escape_markup(
                _('…and {count} more').format(count=len(preview.dropped) - shown)))
            group.add(more)
        page.add(group)

    def _build_preview_group(self, page, entries):
        group = Adw.PreferencesGroup(title=_('Insertion Preview'))
        group.set_description(_(
            '⟨n⟩ marks cursor stop n in this preview only and is never '
            'inserted. “selected text” stands in for the current selection.'))
        sample_selection = _('selected text')
        lines = []
        for entry in entries[:10]:
            pv = render_snippet_preview(entry.body, sample_selection)
            sequence = ' → '.join(str(number) for number in pv.stops)
            if pv.mirrored:
                sequence += '  ·  ' + _('Mirrored: {numbers}').format(
                    numbers=', '.join(str(number) for number in pv.mirrored))
            lines.append('{} — {}'.format(entry.trigger, entry.name))
            lines.append(sequence)
            lines.append(pv.annotated_text)
            lines.append('')
        if len(entries) > 10:
            extra_count = len(entries) - 10
            lines.append(ngettext(
                '…and {count} more snippet',
                '…and {count} more snippets',
                extra_count).format(count=extra_count))

        # 纯标签放进 PreferencesPage 的唯一主滚动层，避免再嵌套 TextView 滚动框。
        preview_label = Gtk.Label()
        preview_label.set_xalign(0)
        preview_label.add_css_class('monospace')
        preview_label.set_wrap(True)
        preview_label.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        preview_label.set_selectable(True)
        preview_label.set_text('\n'.join(lines).rstrip('\n'))
        for setter in (preview_label.set_margin_start, preview_label.set_margin_end):
            setter(UIZoomManager.scale_px(12))
        for setter in (preview_label.set_margin_top, preview_label.set_margin_bottom):
            setter(UIZoomManager.scale_px(6))
        group.add(preview_label)
        self.preview_label = preview_label
        page.add(group)

    def _on_open_shortcut_clicked(self, button, kind, identifier):
        self.close()
        self._on_open_shortcut(kind, identifier)

    def _on_import_clicked(self, button):
        if self._duplicates:
            response = 'overwrite' if self.overwrite_radio.get_active() else 'skip'
        else:
            response = 'import'
        self.close()
        self._on_confirm(response)
