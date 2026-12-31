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
# along with this program. If not, write to the Free Software
# Foundation, Inc., 51 Franklin Street, Fifth Floor, Boston, MA 02110-1301 USA

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Gtk, Adw, Gio, Gdk, GLib
import json

from setzer.ai_fix.availability import is_ai_agent_enabled
from setzer.app.service_locator import ServiceLocator
from setzer.helpers.accelerators import (
    ACTION_ALIAS_DEFAULTS, MODIFIER_KEYVAL_NAMES, normalize_accelerator)
from setzer.helpers.clamp import scale_adw_clamps
from setzer.keyboard_shortcuts import shortcut_tooltips
from setzer.keyboard_shortcuts.reserved_shortcuts import (
    ACTION, COMPLETION, SNIPPET, action_owners, completion_owners,
    find_shortcut_owner, snippet_owners)
from setzer.keyboard_shortcuts.shortcut_accels import (
    ACTION_ALIAS_BINDINGS, ACTION_ALIAS_OWNERS, FIXED_SHORTCUTS,
    action_uses_accelerator, is_fixed_shortcut_enabled,
    iter_shortcut_bindings)
from setzer.snippets.user_snippets import SnippetStoreError, UserSnippetStore


# 兼容旧调用点；归一逻辑与片段快捷键共用 helpers.accelerators。
_normalize_shortcut = normalize_accelerator


def _ai_group_visible(settings):
    '''AI 快捷键分类是否展示：总开关关闭时整组隐藏（行与绑定仍保留）。'''
    return is_ai_agent_enabled(settings)


def fixed_shortcut_titles():
    '''偏好页 Fixed Shortcuts 的 ActionRow 标题（Header Case）。

    FIXED_SHORTCUTS 与快捷键窗口共用 sentence case 原文；这里用字面量
    _() 映射，既满足 ActionRow 的 Header Case，也让 xgettext 能提取 msgid。
    '''
    return {
        'Find next match': _('Find Next Match'),
        'Find previous match': _('Find Previous Match'),
        'Zoom in': _('Zoom In'),
        'Zoom out': _('Zoom Out'),
        'Redo': _('Redo'),
        'Commit': _('Commit'),
        'Toggle insert / overwrite': _('Toggle Insert / Overwrite'),
        'Previous section': _('Previous Section'),
        'Next section': _('Next Section'),
    }


def fixed_shortcut_subtitles():
    '''偏好页 Fixed Shortcuts 的副标题，字面量 _() 供 xgettext 提取。'''
    return {
        'Extra alias until reassigned': _('Extra alias until reassigned'),
        'Extra alias, the unshifted key on US layouts':
            _('Extra alias, the unshifted key on US layouts'),
        'Extra alias, keypad plus': _('Extra alias, keypad plus'),
        'Extra alias, keypad minus': _('Extra alias, keypad minus'),
        'Extra alias, always bound': _('Extra alias, always bound'),
        'Commit message': _('Commit message'),
        'Built into the source view': _('Built into the source view'),
        'Only while the editor is not focused':
            _('Only while the editor is not focused'),
    }


class PageShortcuts(object):

    # 分类与快捷键窗口（dialogs/keyboard_shortcuts）保持同一套命名与归组，
    # 偏好页和快捷键窗口看到的是同一张地图。标题在 load_shortcuts 里翻译
    # （类体求值时 _ 尚未注入）。未归组的键兜底进 Other，未来新键不会漏显。
    SHORTCUT_CATEGORIES = [
        ('Documents', (
            'new_document', 'open_document', 'show_document_chooser',
            'show_open_docs', 'switch_document', 'switch_document_reverse',
            'save', 'save_as',
            'close_document', 'close_all_documents', 'restore_session',
            'reopen_last_closed_document', 'pin_tab')),
        ('Tools', ('print', 'save_and_build', 'build', 'view_pdf', 'forward_sync')),
        ('Find and Replace', ('find', 'find_and_replace', 'find_next',
                              'find_previous')),
        ('Zoom', ('zoom_in', 'zoom_out', 'reset_zoom')),
        ('Copy and Paste', ('copy', 'cut', 'paste')),
        ('Undo and Redo', ('undo', 'redo')),
        ('Selection', ('select_all', 'select_next_occurrence',
                       'select_all_occurrences', 'add_cursor_above',
                       'add_cursor_below', 'clear_multi_cursor')),
        ('Editing', ('delete_line', 'duplicate_line', 'move_line_up',
                     'move_line_down', 'go_to_line', 'toggle_bookmark',
                     'next_bookmark', 'previous_bookmark')),
        ('Windows and Panels', (
            'show_preferences_dialog', 'show_about_dialog', 'help',
            'command_help',
            'sidebar_left', 'sidebar_right',
            'document_structure', 'symbols', 'build_log', 'preview', 'diff_view',
            'git_refresh', 'preview_presentation', 'pdf_goto_page',
            'command_palette', 'hamburger_menu', 'context_menu',
            'show_shortcuts', 'quit', 'fullscreen')),
        ('LaTeX Shortcuts', ('toggle_comment', 'new_line', 'bold', 'italic',
                             'underline', 'typewriter', 'emphasized',
                             'quotation_marks', 'list_item', 'environment',
                             'insert_table_dialog', 'insert_matrix_dialog',
                             'insert_snippet_dialog')),
        ('Math Shortcuts', ('inline_math', 'display_math', 'equation',
                            'subscript', 'superscript', 'fraction', 'left',
                            'right')),
        ('AI Agent', ('ai_add_annotation', 'ai_send_selection')),
    ]

    TRIGGER_IGNORED_KEYVALS = (
        'Tab', 'ISO_Left_Tab', 'Return', 'KP_Enter', 'Up', 'Down',
        'Left', 'Right', 'Page_Up', 'Page_Down', 'Home', 'End',
        'BackSpace', 'Delete',
    )

    def __init__(self, preferences, settings):
        self.view = PageShortcutsView()
        self.preferences = preferences
        self.settings = settings
        self.main_window = ServiceLocator.get_main_window()
        self.shortcut_entries = dict()
        self.completion_entries = dict()
        self.current_shortcut_button = None
        self.current_action_name = None
        self._capture_kind = 'action'
        self.key_controller = None
        self._pending_assignment = None
        self._pending_owner_assignment = None
        self._pending_import = None
        self._ai_group = None
        self._fixed_shortcut_rows = {}
        self._snippet_store_instance = None
        # title/description 字典懒加载缓存：首次调用 get_action_title/
        # get_action_description 时构建（此时 _() 已由 gettext 注入），
        # 后续直接读缓存，不再每次 add_shortcut_row 重建 ~100 项的字典。
        self._action_titles = None
        self._action_descriptions = None

    def init(self):
        self.load_shortcuts()
        # 偏好页常开时用户可在 Appearance 页切总开关，这里跟着隐藏/恢复 AI 组。
        self.settings.connect('settings_changed', self.on_settings_changed)
        self.view.reset_button.connect('clicked', self.on_reset_clicked)
        self.view.import_button.connect('clicked', self.on_import_clicked)
        self.view.export_button.connect('clicked', self.on_export_clicked)

    def load_shortcuts(self):
        shortcuts = self.settings.get_value('keyboard_shortcuts', None)
        if shortcuts is None:
            shortcuts = self.settings.defaults['keyboard_shortcuts']

        # 分类组动态创建，插在导出/导入与重置组之前（display 顺序由 add
        # 先后决定，操作组最后 add，保证"列表在前、操作在后"）。
        categorized = set()
        for category_title, action_names in self.SHORTCUT_CATEGORIES:
            group = Adw.PreferencesGroup()
            group.set_title(_(category_title))
            self.view.add(group)
            if category_title == 'AI Agent':
                # 仍建组与行（其键因此已 categorized，不会掉进 Other 兜底组），
                # 只在总开关关闭时整组隐藏。
                self._ai_group = group
                group.set_visible(_ai_group_visible(self.settings))
            for action_name in action_names:
                if action_name in shortcuts:
                    self.add_shortcut_row(action_name, shortcuts[action_name], group)
                    categorized.add(action_name)

        # 兜底：不在分类里的键（未来新增/导入的未知键）不能凭空消失。
        # 别名是主动作的一部分，单独显示会造成同一功能的重复行。
        leftover = [
            a for a in shortcuts
            if a not in categorized and a not in ACTION_ALIAS_OWNERS
        ]
        if leftover:
            group = Adw.PreferencesGroup()
            group.set_title(_('Other'))
            self.view.add(group)
            for action_name in leftover:
                self.add_shortcut_row(action_name, shortcuts[action_name], group)

        # 可改键的 Autocomplete 组紧随分类之后；只读的 Fixed Shortcuts
        # 作为最后一个参考组，其后是导入/导出与重置操作。
        self._build_completion_group()
        self._build_fixed_group()
        self.view.add(self.view.group_actions)
        self.view.add(self.view.group_reset)

    def on_settings_changed(self, settings, parameter):
        section, item, _value = parameter
        if section == 'keyboard_shortcuts':
            shortcuts = self.settings.get_value('keyboard_shortcuts', None)
            if shortcuts is None:
                shortcuts = self.settings.defaults['keyboard_shortcuts']
            for accelerator, row in self._fixed_shortcut_rows.items():
                row.set_visible(is_fixed_shortcut_enabled(shortcuts, accelerator))
            return
        if section != 'preferences' or item not in ('ai_fix_enabled', None):
            return
        if self._ai_group is not None:
            self._ai_group.set_visible(_ai_group_visible(self.settings))

    def teardown(self):
        '''断开挂在 settings 上的 handler，使重建时旧页面可被回收。'''
        try:
            self.settings.disconnect('settings_changed', self.on_settings_changed)
        except Exception:
            pass

    def add_shortcut_row(self, action_name, shortcut, group):
        row = Adw.ActionRow()
        row.set_title(self.get_action_title(action_name))
        # 副标题只对有信息增量的条目显示（裁剪后多数为空），空串不设。
        description = self.get_action_description(action_name)
        if description:
            row.set_subtitle(description)

        shortcut_button = Gtk.Button()
        shortcut_button.set_label(self.format_shortcut(shortcut))
        shortcut_button.set_valign(Gtk.Align.CENTER)
        shortcut_button.connect('clicked', self.on_shortcut_button_clicked, action_name)
        row.add_suffix(shortcut_button)
        row.set_activatable_widget(shortcut_button)

        self.shortcut_entries[action_name] = {
            'row': row,
            'button': shortcut_button,
            'shortcut': shortcut
        }

        group.add(row)

    def _completion_key_rows(self):
        '''补全弹窗的上下文键，读写 preferences 段；末位标记触发键。'''
        return [
            ('autocomplete_manual_trigger', _('Manual Trigger Key'),
             _('Press to capture a shortcut that opens the completion popup'), True),
            ('autocomplete_previous', _('Select Previous Suggestion'), '', False),
            ('autocomplete_next', _('Select Next Suggestion'), '', False),
            ('autocomplete_previous_page', _('Previous Page'), '', False),
            ('autocomplete_next_page', _('Next Page'), '', False),
            ('autocomplete_accept', _('Accept Suggestion'), '', False),
            ('autocomplete_cancel', _('Dismiss Popup'), '', False),
        ]

    def _build_fixed_group(self):
        '''不可改绑键位的只读组：别名与内建键，按得出来但改不掉。

        用 Adw.ShortcutLabel 键帽展示（与命令面板、片段列表、libadwaita
        快捷键窗口同款），而不是可捕获按钮，避免用户点了发现没反应；数据
        来自 shortcut_accels.FIXED_SHORTCUTS，快捷键窗口读同一张表。
        '''
        group = Adw.PreferencesGroup()
        group.set_title(_('Fixed Shortcuts'))
        group.set_description(
            _('These built-in keys and extra aliases have no separate row. '
              'If an alias is reassigned to another action, it disappears here.'))
        self.view.add(group)

        shortcuts = self.settings.get_value('keyboard_shortcuts', None)
        if shortcuts is None:
            shortcuts = self.settings.defaults['keyboard_shortcuts']
        titles = fixed_shortcut_titles()
        subtitles = fixed_shortcut_subtitles()
        for accelerator, title, subtitle in FIXED_SHORTCUTS:
            if not is_fixed_shortcut_enabled(shortcuts, accelerator):
                continue
            row = Adw.ActionRow()
            row.set_title(titles[title])
            if subtitle:
                row.set_subtitle(subtitles[subtitle])
            shortcut_label = Adw.ShortcutLabel(accelerator=accelerator)
            shortcut_label.set_valign(Gtk.Align.CENTER)
            row.add_suffix(shortcut_label)
            group.add(row)
            if accelerator in ACTION_ALIAS_DEFAULTS.values():
                self._fixed_shortcut_rows[accelerator] = row

    def _build_completion_group(self):
        group = Adw.PreferencesGroup()
        group.set_title(_('Autocomplete'))
        group.set_description(
            _('Keys used to move and confirm within the completion popup'))
        self.view.add(group)

        for row_spec in self._completion_key_rows():
            setting_name, title, subtitle, is_trigger = row_spec
            row = Adw.ActionRow()
            row.set_title(title)
            if subtitle:
                row.set_subtitle(subtitle)

            value = self.settings.get_value('preferences', setting_name)
            button = Gtk.Button()
            button.set_valign(Gtk.Align.CENTER)
            button.set_label(self.format_shortcut(value))
            button.connect('clicked', self.on_completion_button_clicked, setting_name)
            row.add_suffix(button)
            row.set_activatable_widget(button)
            group.add(row)

            self.completion_entries[setting_name] = {
                'row': row,
                'button': button,
                'value': value,
                'is_trigger': is_trigger,
                'title': title,
            }

    def focus_shortcut_target(self, kind, identifier):
        '''Reveal and focus the capture button for an action or completion key.

        Used by snippet import preview so a user can jump straight to the
        binding that blocked a snippet shortcut. Unknown or non-bindable
        targets (fixed keys) leave the Shortcuts page shown without focusing
        an unrelated row.
        '''
        target = None
        if kind == ACTION:
            action_name = ACTION_ALIAS_OWNERS.get(identifier, identifier)
            entry = self.shortcut_entries.get(action_name)
            if entry is not None and entry['row'].get_visible():
                target = entry['button']
        elif kind == COMPLETION:
            entry = self.completion_entries.get(identifier)
            if entry is not None:
                target = entry['button']
        if target is None:
            return False

        def _focus():
            root = target.get_root()
            if root is not None:
                target.grab_focus()
            return False

        GLib.idle_add(_focus)
        return True

    def get_action_title(self, action_name):
        if self._action_titles is None:
            self._action_titles = {
                'new_document': _('New Document'),
                'open_document': _('Open Document'),
                'save': _('Save'),
                'save_as': _('Save As'),
                'print': _('Print'),
                'close_document': _('Close Document'),
                'quit': _('Quit'),
                'show_shortcuts': _('Show Keyboard Shortcuts'),
                'show_open_docs': _('Show Open Documents'),
                'switch_document': _('Switch to Recent Document'),
                'switch_document_reverse': _('Switch to Recent Document in Reverse'),
                'show_document_chooser': _('Show Document Chooser'),
                'zoom_in': _('Zoom In'),
                'zoom_out': _('Zoom Out'),
                'reset_zoom': _('Reset Zoom'),
                'find': _('Find'),
                'find_and_replace': _('Find and Replace'),
                'find_next': _('Find Next'),
                'find_previous': _('Find Previous'),
                'help': _('Help'),
                'command_help': _('Command Help at Cursor'),
                'sidebar_left': _('Left Sidebar'),
                'sidebar_right': _('Right Sidebar'),
                'document_structure': _('Document Structure'),
                'symbols': _('Symbols'),
                'save_and_build': _('Save and Build'),
                'build': _('Build'),
                'view_pdf': _('View PDF'),
                'forward_sync': _('Show Current Position in PDF'),
                'build_log': _('Build Log'),
                'preview': _('Preview'),
                'preview_presentation': _('Fullscreen PDF Preview'),
                'diff_view': _('Diff View'),
                'git_refresh': _('Refresh Git Status'),
                'pdf_goto_page': _('Go to Page in PDF'),
                'command_palette': _('Command Palette'),
                'hamburger_menu': _('Hamburger Menu'),
                'context_menu': _('Context Menu'),
                'cut': _('Cut'),
                'copy': _('Copy'),
                'paste': _('Paste'),
                'undo': _('Undo'),
                'redo': _('Redo'),
                'select_all': _('Select All'),
                'toggle_comment': _('Toggle Comment'),
                'delete_line': _('Delete Line'),
                'duplicate_line': _('Duplicate Line'),
                'move_line_up': _('Move Line Up'),
                'move_line_down': _('Move Line Down'),
                'go_to_line': _('Go to Line'),
                'new_line': _('New Line'),
                'bold': _('Bold'),
                'italic': _('Italic'),
                'underline': _('Underline'),
                'typewriter': _('Typewriter'),
                'emphasized': _('Emphasized'),
                'quotation_marks': _('Quotation Marks'),
                'list_item': _('List Item'),
                'environment': _('Environment'),
                'inline_math': _('Inline Math'),
                'display_math': _('Display Math'),
                'equation': _('Equation'),
                'subscript': _('Subscript'),
                'superscript': _('Superscript'),
                'fraction': _('Fraction'),
                'left': _('Left'),
                'right': _('Right'),
                'show_preferences_dialog': _('Preferences'),
                'show_about_dialog': _('About NeoSetzer'),
                'insert_table_dialog': _('Insert Table'),
                'insert_matrix_dialog': _('Insert Matrix'),
                'insert_snippet_dialog': _('Insert Snippet'),
                'close_all_documents': _('Close All Documents'),
                'restore_session': _('Open Workspace'),
                'reopen_last_closed_document': _('Reopen Last Closed Document'),
                'pin_tab': _('Pin Tab'),
                'select_next_occurrence': _('Select Next Occurrence'),
                'select_all_occurrences': _('Select All Occurrences'),
                'add_cursor_above': _('Add Cursor Above'),
                'add_cursor_below': _('Add Cursor Below'),
                'clear_multi_cursor': _('Clear Multi-Cursor'),
                # 这四行此前一直缺标题，偏好页把行名渲染成 settings 里的
                # snake_case 键名（fullscreen / *_bookmark）。文案与汉堡菜单、
                # 命令面板同源，复用同一 po 条目。
                'fullscreen': _('Toggle Fullscreen'),
                'toggle_bookmark': _('Toggle Bookmark'),
                'next_bookmark': _('Next Bookmark'),
                'previous_bookmark': _('Previous Bookmark'),
                'ai_add_annotation': _('Add AI Annotation'),
                'ai_send_selection': _('Send Selection to Agent')
            }
        return self._action_titles.get(action_name, action_name)

    def get_action_description(self, action_name):
        '''行副标题：只保留有信息增量的描述。

        纯复述标题的条目（quit → "Quit the application" 之类）一律删：73 行
        全配副标题只会稀释真正需要解释的那几条（build 与 save_and_build 的
        区别、forward_sync 的方向、multi-cursor 标注等），也拖慢整页扫描。
        标题本身仍是搜索入口，删副标题不影响搜索命中。
        '''
        if self._action_descriptions is None:
            self._action_descriptions = {
                'save_and_build': _('Save and build PDF'),
                'build': _('Build PDF without saving'),
                'forward_sync': _('Sync editor position to PDF'),
                'zoom_in': _('Zoom in the whole application'),
                'zoom_out': _('Zoom out the whole application'),
                'reset_zoom': _('Reset the application zoom to 100%'),
                'help': _('Open help for the current document'),
                'command_help': _('Show the manual page for the LaTeX command at the cursor'),
                'sidebar_left': _('Toggle left sidebar (Document Structure / Symbols)'),
                'sidebar_right': _('Toggle right sidebar (PDF Preview)'),
                'document_structure': _('Toggle document structure panel'),
                'symbols': _('Toggle symbols panel'),
                'build_log': _('Toggle build log panel'),
                'preview': _('Toggle preview panel'),
                'preview_presentation': _('Show the PDF preview across the whole window'),
                'diff_view': _('Toggle the Diff view of document changes'),
                'git_refresh': _('Refresh the Git panel status'),
                'pdf_goto_page': _('Jump to a page while the preview is focused'),
                'command_palette': _('Search and run application commands'),
                'toggle_comment': _('Comment/uncomment lines'),
                'pin_tab': _('Pin or unpin the active document tab'),
                'select_next_occurrence': _('Select the next occurrence of the selected text or word (multi-cursor)'),
                'select_all_occurrences': _('Select all occurrences of the selected text or word (multi-cursor)'),
                'add_cursor_above': _('Add a cursor on the line above (multi-cursor)'),
                'add_cursor_below': _('Add a cursor on the line below (multi-cursor)'),
                'clear_multi_cursor': _('Clear all additional cursors (multi-cursor)'),
                'ai_add_annotation': _('Annotate the selected text for the AI agent'),
                'ai_send_selection': _('Choose a task and send the selected text to the AI agent')
            }
        return self._action_descriptions.get(action_name, '')

    def format_shortcut(self, shortcut):
        # 与 tooltip 共用同一渲染逻辑（shortcut_tooltips.format_shortcut），
        # 保证偏好页按钮标签和各控件 tooltip 显示完全一致；并且能把
        # '<Control>quotedbl' 这类 keysym 渲染成 'Ctrl+"' 而非 'CTRL + QUOTEDBL'。
        if not shortcut:
            return _('Not Set')
        return shortcut_tooltips.format_shortcut(shortcut)

    def on_shortcut_button_clicked(self, button, action_name):
        self._start_capture(button, 'action', action_name)

    def on_completion_button_clicked(self, button, setting_name):
        self._start_capture(button, 'preference', setting_name)

    def _start_capture(self, button, kind, name):
        if self.current_shortcut_button:
            self.cancel_shortcut_capture()

        self.current_shortcut_button = button
        self.current_action_name = name
        self._capture_kind = kind

        button.set_label(_('Press Shortcut…'))
        button.add_css_class('suggested-action')
        # tooltip 补充 Escape 取消提示：group description 已提及，但用户
        # 点击按钮后视线聚焦在按钮上，可能看不到顶部的 group 描述。
        button.set_tooltip_text(_('Press desired key combination, or Escape to cancel'))

        # EventControllerKey 加到按钮本身（而非 main_window）：作用域限定在
        # 对话框内，避免用户切换到其他窗口时仍被拦截按键。按钮被点击后
        # 自动获得焦点，CAPTURE 阶段让控制器在按钮处理（如 Space 激活）前
        # 拿到 key-pressed 事件。
        self.key_controller = Gtk.EventControllerKey()
        self.key_controller.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        self.key_controller.connect('key-pressed', self.on_key_pressed)
        button.add_controller(self.key_controller)
        button.grab_focus()

    def on_key_pressed(self, controller, keyval, keycode, state):
        if keyval == Gdk.KEY_Escape:
            self.cancel_shortcut_capture()
            return True

        shortcut = self.event_to_shortcut(keyval, state)
        if shortcut:
            if self._capture_kind == 'preference':
                if self._rejects_completion_key(keyval, state):
                    return True
                conflict = self.find_completion_conflict(
                    self.current_action_name, shortcut)
                if conflict is not None:
                    self._show_completion_conflict_dialog(
                        self.current_action_name, shortcut, conflict)
                else:
                    # 补全键只在弹窗打开时生效，但 application accel 在焦点
                    # 控件之前处理：与动作同键会让补全键永远收不到事件。
                    self._assign_shortcut_value(
                        COMPLETION, self.current_action_name, shortcut)
                self.cancel_shortcut_capture()
                return True

            # 重申自己当前的绑定不算冲突（用户只是确认了原键）。
            shortcuts = self.settings.get_value('keyboard_shortcuts', None)
            if shortcuts is None:
                shortcuts = self.settings.defaults['keyboard_shortcuts']
            if not action_uses_accelerator(
                    self.current_action_name, shortcut, shortcuts):
                hardcoded = self.find_hardcoded_conflict(shortcut)
                if hardcoded is not None:
                    # 固定功能不可夺走：提示换键，不落盘。
                    self._show_hardcoded_conflict_dialog(shortcut, hardcoded)
                    self.cancel_shortcut_capture()
                    return True
            conflict = self.find_conflicting_action(self.current_action_name, shortcut)
            if conflict is not None:
                # 有冲突：弹确认对话框，让用户决定是否从其他操作夺走此快捷键。
                # cancel_shortcut_capture 在对话框弹出后立即执行，但
                # _pending_assignment 已保存待分配信息，对话框回调中使用。
                conflicting_action, _binding_id = conflict
                self._show_conflict_dialog(
                    self.current_action_name, shortcut, conflicting_action,
                    conflict)
            else:
                # 应用动作此前从不检查片段占用：同一组合键可以同时属于动作
                # 与片段，实际谁生效取决于焦点与事件传播顺序。
                self._assign_shortcut_value(
                    ACTION, self.current_action_name, shortcut)
            self.cancel_shortcut_capture()
            return True

        return False

    def _rejects_completion_key(self, keyval, state):
        '''补全键的录入限制：裸空格一律拒绝；触发键再拒绝编辑用的按键。'''
        entry = self.completion_entries.get(self.current_action_name)
        if entry is not None and entry['is_trigger']:
            if Gdk.keyval_name(keyval) in self.TRIGGER_IGNORED_KEYVALS:
                return True
        mask = Gtk.accelerator_get_default_mod_mask()
        return keyval == Gdk.keyval_from_name('space') and (state & mask) == 0

    def set_completion_key(self, setting_name, shortcut):
        '''Write a completion-popup shortcut and refresh its row.'''
        self.settings.set_value('preferences', setting_name, shortcut)
        entry = self.completion_entries.get(setting_name)
        if entry is not None:
            entry['value'] = shortcut
            entry['button'].set_label(self.format_shortcut(shortcut))

    def find_completion_conflict(self, setting_name, shortcut):
        '''Return another completion action using the same key.

        These bindings are active in the same popup, so duplicates make one
        action unreachable. Conflicts with application actions and snippets
        are deliberately handled by ``find_cross_source_owner``: they need
        the shared ownership labels and a different reassignment path.
        '''
        target = _normalize_shortcut(shortcut)
        for other_name, entry in self.completion_entries.items():
            if other_name == setting_name:
                continue
            if _normalize_shortcut(entry.get('value') or '') == target:
                return other_name
        return None

    def _show_completion_conflict_dialog(self, setting_name, shortcut, conflict):
        other_title = self.completion_entries[conflict]['title']
        self._pending_assignment = (setting_name, shortcut, conflict)
        dialog = Adw.AlertDialog(
            heading=_('Completion Shortcut Already in Use'),
            body=_('“{other}” already uses this shortcut in the completion popup. '
                   'Reassigning it will clear the shortcut from that action.').format(
                       other=other_title))
        dialog.add_response('cancel', _('Cancel'))
        dialog.add_response('reassign', _('Reassign'))
        dialog.set_response_appearance('reassign', Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response('cancel')
        dialog.set_close_response('cancel')
        dialog.choose(self.preferences.view, None,
                      self.on_completion_conflict_response)

    def on_completion_conflict_response(self, dialog, result):
        response_id = dialog.choose_finish(result)
        if response_id == 'reassign' and self._pending_assignment is not None:
            setting_name, shortcut, conflict = self._pending_assignment
            self.set_completion_key(conflict, '')
            self._assign_shortcut_value(COMPLETION, setting_name, shortcut)
        self._pending_assignment = None

    def find_hardcoded_conflict(self, shortcut):
        """Return the display label of a fixed (non-rebindable) function bound
        to ``shortcut``, or ``None``.

        Ctrl+Y（重做别名）与 Insert（覆写切换）不在 keyboard_shortcuts
        设置里、无法重绑定，常规冲突检测看不到它们——不拦的话用户可以把
        可配置键绑上去，改了却不生效。F3 / Shift+F3 是可单独清空的隐藏
        绑定项，find_conflicting_action 的统一迭代器会覆盖它们，无需硬列；
        Ctrl+L 也已进设置（go_to_line），走同一条常规检测。Alt+Up/Down 不在此列：编辑态语义
        （移动行）本身就是可配置项，常规检测已覆盖；非编辑态的章节导航与
        编辑态互斥。"""
        labels = (
            ('<Control>y', _('Redo')),
            ('Insert', _('Toggle insert / overwrite')),
        )
        for hardcoded, label in labels:
            if shortcut == hardcoded:
                return label
        return None

    def _show_hardcoded_conflict_dialog(self, shortcut, label):
        dialog = Adw.AlertDialog(
            heading=_('Shortcut Already in Use'),
            body=_('“{shortcut}” is reserved for “{function}”, which cannot be rebound. Choose a different key combination.').format(
                shortcut=shortcut, function=label))
        dialog.add_response('close', _('Close'))
        dialog.set_default_response('close')
        dialog.set_close_response('close')
        dialog.choose(self.preferences.view, None, None)

    def find_conflicting_action(self, action_name, shortcut):
        '''Return ``(owner_action, binding_id)`` for another action's key.

        ``binding_id`` differs from ``owner_action`` for removable aliases.
        Primary and alias settings entries are scanned directly so the result
        identifies the exact entry to clear.  All entries belonging to the
        action being edited are exempt, including its aliases.
        '''
        shortcuts = self.settings.get_value('keyboard_shortcuts', None)
        if shortcuts is None:
            shortcuts = self.settings.defaults['keyboard_shortcuts']
        target = _normalize_shortcut(shortcut)
        owner_action = ACTION_ALIAS_OWNERS.get(action_name, action_name)
        for binding_id, other_action, configured in iter_shortcut_bindings(shortcuts):
            if other_action == owner_action or not configured:
                continue
            # Check the entry's own value rather than the action's combined
            # accel array: the array contains the primary binding and every
            # alias, so scanning it from the primary entry would attribute an
            # alias collision to the wrong settings ID.
            if _normalize_shortcut(configured) == target:
                return other_action, binding_id
        return None

    def _completion_owner_label(self, setting_name):
        return self.completion_owner_label(setting_name)

    def completion_owner_label(self, setting_name):
        entry = self.completion_entries.get(setting_name)
        title = entry.get('title') if entry is not None else None
        if not title:
            return _('the completion popup')
        return '{} ({})'.format(title, _('the completion popup'))

    def _snippet_store(self):
        '''共用 Editor 页的片段存储，避免两份缓存看到不同的 revision。'''
        page_snippets = getattr(self.preferences, 'page_snippets', None)
        store = getattr(page_snippets, 'store', None)
        if store is not None:
            return store
        if self._snippet_store_instance is None:
            self._snippet_store_instance = UserSnippetStore(
                ServiceLocator.get_config_folder())
        return self._snippet_store_instance

    def _list_snippets(self):
        try:
            return self._snippet_store().list_snippets()
        except SnippetStoreError:
            return []

    def find_cross_source_owner(self, shortcut, kind, identifier):
        '''Return an owner outside the group currently being edited.

        动作改键时检查补全键与片段；补全键改键时检查动作与片段。同组内的
        重名仍由各自的专用检测处理，提示文案更贴切。
        '''
        owners = []
        if kind == COMPLETION:
            owners.extend(action_owners(
                self.settings, self.main_window.app,
                label_resolver=self.get_action_title))
        else:
            owners.extend(completion_owners(
                self.settings, label_resolver=self._completion_owner_label))
        owners.extend(snippet_owners(self._list_snippets()))
        return find_shortcut_owner(
            shortcut, owners, ignore_kind=kind, ignore_identifier=identifier)

    def _assign_shortcut_value(self, kind, identifier, shortcut):
        '''落盘前再查一次同组与跨组占用，冲突则继续询问而不是静默覆盖。'''
        if kind == ACTION:
            shortcuts = self.settings.get_value('keyboard_shortcuts', None)
            if shortcuts is None:
                shortcuts = self.settings.defaults['keyboard_shortcuts']
            if action_uses_accelerator(identifier, shortcut, shortcuts):
                # Re-confirming an alias is not a request to promote it to
                # the primary binding.  Writing it there would register the
                # same accelerator twice and replace the visible primary key.
                return
        if kind == COMPLETION:
            conflict = self.find_completion_conflict(identifier, shortcut)
            if conflict is not None:
                self._show_completion_conflict_dialog(identifier, shortcut, conflict)
                return
        else:
            conflict = self.find_conflicting_action(identifier, shortcut)
            if conflict is not None:
                conflicting_action, _binding_id = conflict
                self._show_conflict_dialog(
                    identifier, shortcut, conflicting_action, conflict)
                return
        owner = self.find_cross_source_owner(shortcut, kind, identifier)
        if owner is not None:
            self._handle_cross_source_owner(kind, identifier, shortcut, owner)
            return
        if kind == COMPLETION:
            self.set_completion_key(identifier, shortcut)
        else:
            self.set_shortcut(identifier, shortcut)

    def _handle_cross_source_owner(self, kind, identifier, shortcut, owner):
        if owner.kind == ACTION and not owner.identifier:
            # 固定键（Ctrl+Y / Insert）不可夺走，只提示换键。
            self._show_hardcoded_conflict_dialog(shortcut, owner.label)
            return
        self._show_owner_conflict_dialog(kind, identifier, shortcut, owner)

    def _show_owner_conflict_dialog(self, kind, identifier, shortcut, owner):
        self._pending_owner_assignment = (kind, identifier, shortcut, owner)
        dialog = Adw.AlertDialog(
            heading=_('Shortcut Already in Use'),
            body=_('This shortcut is currently assigned to {owner}. '
                   'Reassigning it will remove the shortcut from the previous '
                   'owner.').format(owner=owner.label))
        dialog.add_response('cancel', _('Cancel'))
        if owner.kind == SNIPPET:
            dialog.add_response('reassign', _('Remove from Snippet'))
        else:
            dialog.add_response('reassign', _('Reassign'))
        dialog.set_response_appearance('reassign', Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response('cancel')
        dialog.set_close_response('cancel')
        dialog.choose(self.preferences.view, None,
                      self.on_owner_conflict_response)

    def on_owner_conflict_response(self, dialog, result):
        response_id = dialog.choose_finish(result)
        pending = self._pending_owner_assignment
        self._pending_owner_assignment = None
        if response_id != 'reassign' or pending is None:
            return
        kind, identifier, shortcut, owner = pending
        if not self._clear_shortcut_owner(owner):
            return
        self._assign_shortcut_value(kind, identifier, shortcut)

    def _clear_shortcut_owner(self, owner):
        '''清掉冲突方的绑定；写不进去时返回 False，调用方不落新键。'''
        if owner.kind == SNIPPET:
            return self.clear_snippet_shortcut(owner.identifier)
        if owner.kind == COMPLETION:
            self.set_completion_key(owner.identifier, '')
            return True
        if owner.kind == ACTION and owner.identifier:
            self.set_shortcut(owner.identifier, '')
            return True
        return False

    def clear_snippet_shortcut(self, identifier):
        '''Remove one snippet's shortcut and refresh the snippet library.'''
        store = self._snippet_store()
        try:
            snippet = next(
                (item for item in store.list_snippets()
                 if item.identifier == identifier),
                None)
            if snippet is None:
                return True
            store.update(
                snippet.identifier, snippet.name, snippet.trigger,
                snippet.body, '')
        except (SnippetStoreError, OSError) as error:
            self._show_toast(str(error))
            return False
        page_snippets = getattr(self.preferences, 'page_snippets', None)
        if page_snippets is not None:
            page_snippets.refresh()
        return True

    def _show_conflict_dialog(self, action_name, shortcut, conflicting_action,
                              conflict=None):
        if conflict is None:
            conflict = (conflicting_action, conflicting_action)
        self._pending_assignment = (action_name, shortcut, conflict)
        other_title = self.get_action_title(conflicting_action)
        dialog = Adw.AlertDialog(
            heading=_('Shortcut Already in Use'),
            body=_('This shortcut is currently assigned to "{other}". '
                   'Reassigning it will remove the shortcut from that action.').format(other=other_title))
        dialog.add_response('cancel', _('Cancel'))
        dialog.add_response('reassign', _('Reassign'))
        dialog.set_response_appearance('reassign', Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response('cancel')
        dialog.set_close_response('cancel')
        dialog.choose(self.preferences.view, None, self.on_conflict_dialog_response)

    def on_conflict_dialog_response(self, dialog, result):
        response_id = dialog.choose_finish(result)
        if response_id == 'reassign' and self._pending_assignment is not None:
            action_name, shortcut, conflict = self._pending_assignment
            conflicting_action, binding_id = conflict
            self.set_shortcut(binding_id, '')
            self._assign_shortcut_value(ACTION, action_name, shortcut)
        self._pending_assignment = None

    def event_to_shortcut(self, keyval, state):
        '''把一次按键事件转换成与 settings 中存储格式一致的快捷键串。

        必须用 Gtk.accelerator_name（返回 '<Control>c' / 'F5' 这类规范串），
        绝不能用 Gtk.accelerator_get_label（后者返回 'Ctrl+C' 这种含修饰符的
        展示标签）。旧实现把展示标签当键名拼接，得到的串形如
        '<Control><Ctrl+C>'，既无法被 Gtk.ShortcutTrigger.parse_string 解析，
        也和已存的 '<Control>c' 对不上——这导致 find_conflicting_action
        永远匹配不到冲突，即用户能静默制造重复绑定（偏好页“没有冲突检测”
        的真正根因）。'''
        # 单独按下修饰键（Ctrl / Shift / Alt / …）不算完成，等待主键。
        if Gdk.keyval_name(keyval) in MODIFIER_KEYVAL_NAMES:
            return None

        # 忽略 CapsLock / NumLock 等锁存修饰符，它们不应构成快捷键的一部分。
        state &= Gtk.accelerator_get_default_mod_mask()

        raw = Gtk.accelerator_name(keyval, state)
        if not raw:
            return None

        # 无实际修饰键（Control/Alt/Super）时拒绝一切会输入字符的键。
        # 旧规则按键名长度 len(key)==1 过滤，只能拦住 'a'、'1' 这类单字符
        # 键名；裸 minus / space / slash 的 keysym 名是多字符，Shift+可打印键
        # （如 Shift+A，state 非零且键名为大写 'A'）也绕过长度判断，最终都被
        # 写进 keyboard_shortcuts 并注册成全局动作。
        # Gdk.keyval_to_unicode 以"是否产出字符"判断可打印性，与键名长度无
        # 关；但它同时给 Tab/Return/BackSpace/Delete 返回对应控制字符，这些
        # 键不输入文本、且是补全键的默认值（如 Return），必须放行——只拦
        # 空格（0x20）起的可见字符，Delete 的 0x7F 例外。
        # 不直接复用 is_acceptable_shortcut()：那是片段键规则，会把 Ctrl+Tab、
        # Alt+Up、Ctrl+Return 这些动作路径的合法默认键一并拦掉。
        keyval_unicode = Gdk.keyval_to_unicode(keyval)
        real_mods = state & ~Gdk.ModifierType.SHIFT_MASK
        # dead_ 死键 unicode 映射为 0，但裸按会启动重音组合、产出组合字符，
        # 与可打印键同类，一并拒绝（Gdk.keyval_name 对未知名返回 None）。
        printable = (keyval_unicode >= 0x20 and keyval_unicode != 0x7f) \
            or (Gdk.keyval_name(keyval) or '').startswith('dead_')
        if not real_mods and printable:
            return None

        return _normalize_shortcut(raw)

    def set_shortcut(self, action_name, shortcut):
        stored = self.settings.get_value('keyboard_shortcuts', None)
        if not isinstance(stored, dict):
            stored = self.settings.defaults['keyboard_shortcuts']
        # get_value(item=None) may return defaults directly when data has no
        # such section.  Copy before mutating so removing an alias cannot
        # permanently change the in-memory defaults used by Reset.
        shortcuts = dict(stored)

        shortcuts[action_name] = shortcut
        # 写设置即触发 settings_changed：ShortcutAccels 随之重注册
        # application accel、Shortcuts 重建 document 层控制器，无需在此
        # 手动同步（批量导入/重置也走同一路径）。
        self.settings.set_value('keyboard_shortcuts', None, shortcuts)

        if action_name in self.shortcut_entries:
            self.shortcut_entries[action_name]['shortcut'] = shortcut
            self.shortcut_entries[action_name]['button'].set_label(self.format_shortcut(shortcut))

    def cancel_shortcut_capture(self):
        if self.key_controller and self.current_shortcut_button:
            self.current_shortcut_button.remove_controller(self.key_controller)
        self.key_controller = None

        if self.current_shortcut_button:
            self.current_shortcut_button.remove_css_class('suggested-action')
            self.current_shortcut_button.set_tooltip_text('')
            name = self.current_action_name
            if self._capture_kind == 'preference':
                entry = self.completion_entries.get(name)
                value = entry['value'] if entry is not None else ''
            else:
                entry = self.shortcut_entries.get(name)
                value = entry['shortcut'] if entry is not None else ''
            self.current_shortcut_button.set_label(self.format_shortcut(value))

        self.current_shortcut_button = None
        self.current_action_name = None

    def _write_shortcuts(self, shortcuts):
        '''一次性写入整张键位表（重置/导入用）并刷新全部行。

        单次 settings_changed 触发一次 accel 重注册 + document 控制器重建；
        若逐键 set_value 会把这两步各重复 N 遍。'''
        self.settings.set_value('keyboard_shortcuts', None, shortcuts)
        for action_name, entry in self.shortcut_entries.items():
            shortcut = shortcuts.get(action_name, '')
            entry['shortcut'] = shortcut
            entry['button'].set_label(self.format_shortcut(shortcut))

    def on_reset_clicked(self, button):
        dialog = Adw.AlertDialog(
            heading=_('Reset Keyboard Shortcuts?'),
            body=_('This restores the application and completion shortcuts on this page. '
                   'Other preferences are not affected.'))
        dialog.add_response('cancel', _('Cancel'))
        dialog.add_response('reset', _('Reset'))
        dialog.set_response_appearance('reset', Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response('cancel')
        dialog.set_close_response('cancel')
        dialog.choose(self.preferences.view, None, self.on_reset_confirmed)

    def on_reset_confirmed(self, dialog, result):
        response_id = dialog.choose_finish(result)
        if response_id == 'reset':
            defaults = dict(self.settings.defaults['keyboard_shortcuts'])
            defaults.update(ACTION_ALIAS_DEFAULTS)
            self._write_shortcuts(defaults)
            # 上下文键与全局动作分两套存储，重置按钮覆盖本页可见的全部键。
            for row_spec in self._completion_key_rows():
                setting_name, _title, _subtitle, _is_trigger = row_spec
                value = self.settings.defaults['preferences'][setting_name]
                self.settings.set_value('preferences', setting_name, value)
                entry = self.completion_entries.get(setting_name)
                if entry is not None:
                    entry['value'] = value
                    entry['button'].set_label(self.format_shortcut(value))

    def on_import_clicked(self, button):
        dialog = Gtk.FileDialog()
        dialog.set_title(_('Import Keyboard Shortcuts'))
        
        filter_json = Gtk.FileFilter()
        filter_json.set_name(_('JSON files'))
        filter_json.add_pattern('*.json')
        
        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(filter_json)
        dialog.set_filters(filters)

        # FileDialog 挂到偏好对话框而非主窗口：主窗口此刻被设置窗口盖住，
        # 选择器会出现在它背后（与 build 页升级确认框同一约定）。
        dialog.open(self.main_window, None, self.on_import_response)

    def on_import_response(self, dialog, result):
        try:
            file = dialog.open_finish(result)
            if file:
                with open(file.get_path(), 'r', encoding='utf-8') as f:
                    raw = json.load(f)

                # 仅保留已知 action；未知 action 跳过。导入串统一规范化为存储
                # 格式（也顺带校验：无法解析的串视为无效而跳过），保证后续冲突
                # 比较基于一致的字符串。
                imported = {}
                skipped_unknown = 0
                skipped_invalid = 0
                for action_name, shortcut in raw.items():
                    if (action_name not in self.settings.defaults['keyboard_shortcuts']
                            and action_name not in ACTION_ALIAS_DEFAULTS):
                        skipped_unknown += 1
                        continue
                    normalized = self._normalize_imported_shortcut(shortcut)
                    if normalized is None:
                        skipped_invalid += 1
                        continue
                    imported[action_name] = normalized

                # 合并“当前设置 + 导入覆盖”，检测重复绑定冲突。冲突可能来自
                # 导入文件内部（两个 action 同键），也可能来自导入项与“未参与
                # 导入的现有项”相撞。
                current = dict(self.settings.get_value('keyboard_shortcuts', None)
                               or self.settings.defaults['keyboard_shortcuts'])
                merged = dict(current)
                merged.update(imported)
                conflicts = self._find_conflicts_in_set(merged)

                if conflicts:
                    self._pending_import = (imported, skipped_unknown, skipped_invalid, conflicts)
                    self._show_import_conflict_dialog(conflicts)
                    return

                self._apply_import(imported, skipped_unknown, skipped_invalid, resolve=False)
        except Exception as e:
            self._show_toast(_('Failed to import shortcuts: {error}').format(error=str(e)))

    def _normalize_imported_shortcut(self, shortcut):
        '''把导入的快捷键串规范化为存储格式；无法解析则返回 None（无效）。'''
        if not shortcut:
            return ''  # 未分配
        _ok, keyval, mods = Gtk.accelerator_parse(shortcut)
        if keyval == 0:
            return None
        return _normalize_shortcut(Gtk.accelerator_name(keyval, mods))

    def _find_conflicts_in_set(self, shortcuts):
        '''Return accelerator collisions across primary and alias bindings.

        Each entry is ``(shortcut, [binding_id, ...])``.  Hidden aliases are
        included even when absent from an imported partial table because the
        runtime would otherwise restore their default value after import.
        '''
        by_shortcut = {}
        for binding_id, owner, shortcut in iter_shortcut_bindings(shortcuts):
            if not shortcut:
                continue
            normalized = _normalize_shortcut(shortcut)
            entries = by_shortcut.setdefault(normalized, [])
            if owner not in {entry_owner for _entry_id, entry_owner in entries}:
                entries.append((binding_id, owner))
        return [
            (sc, entries)
            for sc, entries in by_shortcut.items() if len(entries) > 1
        ]

    def _resolve_conflicts(self, merged, imported):
        '''Clear losing action owners, including all their alias entries.'''
        for _sc, entries in self._find_conflicts_in_set(merged):
            winner = None
            for binding_id, owner in entries:
                if binding_id in imported:
                    winner = owner  # 最后一个导入项胜出
            if winner is None:
                winner = entries[-1][1]
            for binding_id, owner in entries:
                if owner != winner:
                    merged[binding_id] = ''
        return merged

    def _apply_import(self, imported, skipped_unknown, skipped_invalid, resolve):
        current = dict(self.settings.get_value('keyboard_shortcuts', None)
                       or self.settings.defaults['keyboard_shortcuts'])
        merged = dict(current)
        merged.update(imported)
        if resolve:
            merged = self._resolve_conflicts(merged, imported)

        self._write_shortcuts(merged)

        if skipped_unknown and skipped_invalid:
            self._show_toast(_('Imported {n} shortcuts, skipped {m} unknown actions '
                               'and {k} invalid shortcuts').format(
                n=len(imported), m=skipped_unknown, k=skipped_invalid))
        elif skipped_unknown:
            self._show_toast(_('Imported {n} shortcuts, skipped {m} unknown actions').format(
                n=len(imported), m=skipped_unknown))
        elif skipped_invalid:
            self._show_toast(_('Imported {n} shortcuts, skipped {m} invalid shortcuts').format(
                n=len(imported), m=skipped_invalid))
        else:
            self._show_toast(_('Imported {n} shortcuts').format(n=len(imported)))

    def _show_import_conflict_dialog(self, conflicts):
        details = '\n'.join(
            '• ' + self.format_shortcut(sc) + ': ' +
            ', '.join(self.get_action_title(a) for a in acts)
            for sc, acts in conflicts)
        body = _('The imported file conflicts with existing or other imported '
                 'shortcuts ({n} conflict(s)). Proceeding will assign each '
                 'conflicting shortcut to the imported action and clear it from '
                 'the other action(s).').format(n=len(conflicts))
        dialog = Adw.AlertDialog(
            heading=_('Shortcut Conflicts in Import'),
            body=body + '\n\n' + details)
        dialog.add_response('cancel', _('Cancel'))
        dialog.add_response('resolve', _('Import and Resolve'))
        dialog.set_response_appearance('resolve', Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response('cancel')
        dialog.set_close_response('cancel')
        dialog.choose(self.preferences.view, None, self.on_import_conflict_response)

    def on_import_conflict_response(self, dialog, result):
        response_id = dialog.choose_finish(result)
        if response_id == 'resolve' and self._pending_import is not None:
            imported, skipped_unknown, skipped_invalid, _conflicts = self._pending_import
            self._apply_import(imported, skipped_unknown, skipped_invalid, resolve=True)
        self._pending_import = None

    def on_export_clicked(self, button):
        dialog = Gtk.FileDialog()
        dialog.set_title(_('Export Keyboard Shortcuts'))

        filter_json = Gtk.FileFilter()
        filter_json.set_name(_('JSON files'))
        filter_json.add_pattern('*.json')

        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(filter_json)
        dialog.set_filters(filters)

        # 同导入：父窗口取偏好对话框，避免选择器被设置窗口盖住。
        dialog.save(self.main_window, None, self.on_export_response)

    def on_export_response(self, dialog, result):
        try:
            file = dialog.save_finish(result)
            if file:
                shortcuts = dict(self.settings.get_value('keyboard_shortcuts', None)
                                 or self.settings.defaults['keyboard_shortcuts'])
                for binding_id, (_owner, accelerator) in ACTION_ALIAS_BINDINGS.items():
                    shortcuts.setdefault(binding_id, accelerator)

                with open(file.get_path(), 'w', encoding='utf-8') as f:
                    json.dump(shortcuts, f, indent=2)
                # 导出成功不发 toast：选择器关闭即确认（非必要不打扰）
        except Exception as e:
            self._show_toast(_('Failed to export shortcuts: {error}').format(error=str(e)))

    def _show_toast(self, message):
        '''显示 toast 通知（导入/导出结果反馈）。

        发到偏好对话框：主窗口被设置窗口盖住，发过去等于用户看不见。
        '''
        toast = Adw.Toast.new(message)
        toast.set_timeout(5)
        view = getattr(self.preferences, 'view', None)
        if view is not None and hasattr(view, 'add_toast'):
            view.add_toast(toast)
            return
        main_window = ServiceLocator.get_main_window()
        if main_window and hasattr(main_window, 'toast_overlay'):
            main_window.toast_overlay.add_toast(toast)


class PageShortcutsView(Adw.PreferencesPage):

    def __init__(self):
        Adw.PreferencesPage.__init__(self)
        scale_adw_clamps(self)
        # 顶层分类页签使用短标题；菜单、命令面板和独立快捷键窗口仍用
        # 完整的 “Keyboard Shortcuts”。
        self.set_title(_('Shortcuts'))
        self.set_icon_name('input-keyboard-symbolic')

        # 分类组由控制器 load_shortcuts 动态创建（与快捷键窗口同一套分类），
        # 此处只创建导出/导入与重置组；display 顺序由控制器在分类组之后
        # add，保证"列表在前、操作在后"。
        self.group_actions = Adw.PreferencesGroup()
        self.group_actions.set_title(_('Actions'))
        self.group_actions.set_description(
            _('Click a shortcut button to change it. Press Escape to cancel.'))

        export_row = Adw.ActionRow()
        export_row.set_title(_('Export Shortcuts'))
        self.export_button = Gtk.Button(label=_('Export'))
        self.export_button.set_valign(Gtk.Align.CENTER)
        export_row.add_suffix(self.export_button)
        export_row.set_activatable_widget(self.export_button)
        self.group_actions.add(export_row)

        import_row = Adw.ActionRow()
        import_row.set_title(_('Import Shortcuts'))
        self.import_button = Gtk.Button(label=_('Import'))
        self.import_button.set_valign(Gtk.Align.CENTER)
        import_row.add_suffix(self.import_button)
        import_row.set_activatable_widget(self.import_button)
        self.group_actions.add(import_row)

        # 卡片内 ActionRow 形态，与 General 页的重置行一致；裸 Gtk.Button
        # 直接加进 PreferencesGroup 会浮在卡片外，与卡片下沿间距错位。
        self.group_reset = Adw.PreferencesGroup()
        self.reset_row = Adw.ActionRow()
        self.reset_row.set_title(_('Reset Keyboard Shortcuts'))
        self.reset_button = Gtk.Button(label=_('Reset'))
        self.reset_button.set_valign(Gtk.Align.CENTER)
        self.reset_row.add_suffix(self.reset_button)
        self.reset_row.set_activatable_widget(self.reset_button)
        self.group_reset.add(self.reset_row)