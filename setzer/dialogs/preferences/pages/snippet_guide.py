# coding: utf-8
#
# Copyright (C) 2026-present Sam-Fic
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.

'''In-app reference dialog for LaTeX snippet features and placeholder syntax.'''

from __future__ import annotations

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw

from setzer.app.ui_zoom import UIZoomManager
from setzer.helpers.clamp import (
    create_scaled_preferences_page, scale_dialog_clamps_on_map)
from setzer.widgets.search_highlight import escape_markup


class SnippetGuideDialog(Adw.Dialog):
    '''Read-only guide: insertion methods, placeholders, math dollars, import.'''

    def __init__(self, manual_trigger_label='Ctrl+Space', accept_key_label='Return'):
        Adw.Dialog.__init__(self)
        self.set_title(_('Snippet Guide'))
        # M 档 600（docs/ui-guidelines.md §6.5）；高度容纳分组列表，内部 PreferencesPage 滚动。
        self.set_content_width(UIZoomManager.scale_px(600))
        self.set_content_height(UIZoomManager.scale_px(640))

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        toolbar.add_top_bar(header)
        # 信息阅读弹窗不设手动 Close：保留右上角默认关闭按钮作为唯一关闭入口（§6.1）。
        toolbar.set_content(self._build_page(
            manual_trigger_label, accept_key_label))
        self.set_child(toolbar)
        scale_dialog_clamps_on_map(self)

    @staticmethod
    def _add_row(group, title, subtitle):
        row = Adw.ActionRow()
        row.set_title(title)
        # 正文里可能出现 <Alt> 或 LaTeX 尖括号，统一转义防止被当 Pango markup 吞掉。
        row.set_subtitle(escape_markup(subtitle))
        row.set_subtitle_lines(0)
        group.add(row)
        return row

    def _build_page(self, manual_trigger_label, accept_key_label):
        page = create_scaled_preferences_page()

        methods = Adw.PreferencesGroup(title=_('Ways to Insert a Snippet'))
        self._add_row(
            methods, _('Trigger and Tab'),
            _('Type the trigger at a word boundary and press Tab. Requires '
              '“Expand Snippets With Tab”. Tab expansion steps aside when text '
              'is selected, during multi-cursor editing or input-method '
              'composition, and inside verbatim-like environments.'))
        self._add_row(
            methods, _('Snippet Shortcut'),
            _('An optional shortcut for each snippet. Shortcuts also work when '
              'Tab expansion is turned off, and they can wrap the current '
              'selection when the body uses $SELECTED_TEXT.'))
        self._add_row(
            methods, _('Autocomplete'),
            _('Current keys: open autocomplete manually with {manual}, accept '
              'a suggestion with {accept}. Whether snippets are listed is set '
              'by “Suggest snippets in autocomplete”. While the completion '
              'popup is open in command contexts, Tab belongs to the popup.'
             ).format(manual=manual_trigger_label, accept=accept_key_label))
        self._add_row(
            methods, _('Insert Snippet Picker'),
            _('Open Insert ▸ Snippet, or run “Insert Snippet” from the Command '
              'Palette, to search and insert from a list. You can bind a key '
              'to “Insert Snippet” in Keyboard Shortcuts.'))
        page.add(methods)

        placeholders = Adw.PreferencesGroup(title=_('Placeholders and Navigation'))
        self._add_row(
            placeholders, '$1  /  ${1}',
            _('Jump stop 1. Tab visits stops in numeric order ($1 before $2), '
              'not order of appearance. Repeated numbers are mirrored: typing '
              'at one updates all of them, for example '
              '\\begin{$1} … \\end{$1}.'))
        self._add_row(
            placeholders, '${1:default}',
            _('Stop 1 with default text pre-filled and selected'))
        self._add_row(
            placeholders, '$0',
            _('Final cursor position. Optional: when omitted, a final stop is '
              'added at the end of the snippet so Tab can leave the text.'))
        self._add_row(
            placeholders, '•',
            _('Legacy zero-width stop from Gummi-style templates; never written '
              'to the document. When mixed with numbered stops, • is numbered '
              'after all explicit numbers. Prefer $1-style numbers in new snippets.'))
        self._add_row(
            placeholders, '$SELECTED_TEXT',
            _('Replaced by the current selection verbatim (or by nothing when '
              'nothing is selected). Placeholders inside the selection are not '
              'parsed. Insert via a shortcut or the Insert Snippet picker: Tab '
              'expansion does not trigger while text is selected.'))
        self._add_row(
            placeholders, '${1|first,second|}',
            _('VS Code choice syntax: inserts the first choice (“first”) as the '
              'default value. No choice list or choice-cycling shortcut is provided.'))
        self._add_row(
            placeholders, _('Moving Between Stops'),
            _('While a snippet session is active: Tab goes to the next stop, '
              'Shift+Tab to the previous stop, and Esc leaves the session early. '
              'Clicking outside the inserted text also ends it. The status bar '
              'shows progress such as “Tab Stop 2/3”.'))
        page.add(placeholders)

        math = Adw.PreferencesGroup(title=_('Dollar Signs in LaTeX'))
        self._add_row(
            math, '$1$  /  $2x$',
            _('Kept verbatim as inline math, not read as placeholders. A $ '
              'followed by a digit after another $ (as in $1$0) is treated as '
              'the next placeholder instead, so $1$0 means stop 1 then cursor 0.'))
        self._add_row(
            math, _('Stops Inside Math'),
            _('Use $•$ or $${1}$ inside math: $${1}$ becomes a real $, stop 1, '
              'and a closing $. \\frac{$1}{$2} works with plain $1 because the '
              'text between the two dollars is not a valid inline formula.'))
        self._add_row(
            math, r'\$',
            _('An escaped dollar stays literal and is never parsed as a placeholder'))
        page.add(math)

        rules = Adw.PreferencesGroup(title=_('Triggers and Indentation'))
        self._add_row(
            rules, _('Trigger Rules'),
            _('Plain triggers start with a letter and use 2–24 letters or '
              'digits, or use a LaTeX command like \\tau. Triggers are '
              'case-sensitive (pi and Pi are different) and must form a whole '
              'word: data does not trigger ta, and \\ta does not trigger plain '
              'ta. Chinese and other non-Latin text count as a word boundary.'))
        self._add_row(
            rules, _('Multi-line Indentation'),
            _('Lines of the body are aligned to the insertion line’s indentation. '
              'When every body line starts flush-left, LaTeX environment depth '
              'is also indented automatically, and tabs become spaces when '
              '“Spaces instead of tabs” is on. If any body line already has '
              'leading indentation, the body’s own indentation is kept.'))
        page.add(rules)

        importing = Adw.PreferencesGroup(title=_('Importing and Sharing'))
        self._add_row(
            importing, _('Supported Formats'),
            _('NeoSetzer JSON, VS Code (.json / .code-snippets), Raycast JSON, '
              'Gummi (.cfg), snipMate / UltiSnips (.snippets), and yasnippet (.yasnippet)'))
        self._add_row(
            importing, 'Gummi .cfg',
            _('Each body line must start with a Tab, and an empty line ends the '
              'snippet. Shortcuts use GDK keysym names: lowercase letters, and '
              'names such as semicolon or asterisk for punctuation.'))
        self._add_row(
            importing, _('What Is Not Evaluated'),
            _('External variables such as $TM_FILENAME, $FILENAME, or $BASENAME '
              'and dynamic code snippets are inserted literally; import preview '
              'warns you first. Nested defaults such as ${1:${2:inner}} are not '
              'parsed recursively.'))
        self._add_row(
            importing, _('Merge and Conflict Rules'),
            _('Import merges by trigger (case-sensitive): existing triggers are '
              'skipped or overwritten. Conflicting shortcuts are dropped while '
              'the body and trigger are kept. Export writes a shareable JSON file.'))
        page.add(importing)

        return page
