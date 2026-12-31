#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2017-present Robert Griesel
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


import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw

from setzer.ai_fix.availability import is_ai_agent_enabled
from setzer.app.service_locator import ServiceLocator
from setzer.keyboard_shortcuts.shortcut_accels import (
    FIXED_SHORTCUTS, is_fixed_shortcut_enabled)


class KeyboardShortcutsDialog(object):
    '''键盘快捷键弹窗（Adw.ShortcutsDialog，libadwaita 1.8）。

    采用编程构建而非官方的静态 shortcuts-dialog.ui 资源约定（AdwApplication
    自动接线 app.shortcuts）：快捷键数据须运行时从设置读取（用户可改键），
    标题是可翻译字符串，静态 UI 文件无法表达。
    '''

    def __init__(self, main_window):
        self.main_window = main_window
        self.settings = ServiceLocator.get_settings()
        
        self.data = self.build_shortcuts_data()

    def build_shortcuts_data(self):
        shortcuts = self.settings.get_value('keyboard_shortcuts', None)
        if shortcuts is None:
            shortcuts = self.settings.defaults['keyboard_shortcuts']
        
        data = list()

        section = {'title': _('Documents'), 'items': list()}
        section['items'].append({'title': _('Create new document'), 'shortcut': shortcuts.get('new_document', '<ctrl>N')})
        section['items'].append({'title': _('Open a document'), 'shortcut': shortcuts.get('open_document', '<ctrl>O')})
        section['items'].append({'title': _('Show recent documents'), 'shortcut': shortcuts.get('show_document_chooser', '<ctrl><shift>O')})
        section['items'].append({'title': _('Show open documents'), 'shortcut': shortcuts.get('show_open_docs', '<ctrl>T')})
        # VS Code 风格：按最近使用顺序循环，Shift 反向。
        section['items'].append({'title': _('Switch to a recent document'), 'shortcut': shortcuts.get('switch_document', '<ctrl>Tab')})
        section['items'].append({'title': _('Switch to a recent document in reverse'), 'shortcut': shortcuts.get('switch_document_reverse', '<ctrl><shift>Tab')})
        section['items'].append({'title': _('Save the current document'), 'shortcut': shortcuts.get('save', '<ctrl>S')})
        section['items'].append({'title': _('Save the document with a new filename'), 'shortcut': shortcuts.get('save_as', '<ctrl><shift>S')})
        section['items'].append({'title': _('Close the current document'), 'shortcut': shortcuts.get('close_document', '<ctrl>W')})
        section['items'].append({'title': _('Close all open documents'), 'shortcut': shortcuts.get('close_all_documents', '<ctrl><shift>W')})
        section['items'].append({'title': _('Open a saved workspace'), 'shortcut': shortcuts.get('restore_session', '<ctrl><shift>J')})
        # 重开最近关闭的文档：现为可配置项（默认 Ctrl+Shift+T，浏览器惯例），
        # 从设置读取以反映用户改键；与 show_open_docs (Ctrl+T) 仅差一个 Shift。
        section['items'].append({'title': _('Reopen the last closed document'), 'shortcut': shortcuts.get('reopen_last_closed_document', '<ctrl><shift>T')})
        section['items'].append({'title': _('Pin or unpin the active document tab'), 'shortcut': shortcuts.get('pin_tab', '<ctrl><alt>P')})
        data.append(section)

        section = {'title': _('Tools'), 'items': list()}
        section['items'].append({'title': _('Save and build .pdf-file from document'), 'shortcut': shortcuts.get('save_and_build', 'F5')})
        section['items'].append({'title': _('Build PDF without saving'), 'shortcut': shortcuts.get('build', 'F6')})
        section['items'].append({'title': _('View PDF'), 'shortcut': shortcuts.get('view_pdf', 'F7')})
        section['items'].append({'title': _('Show current position in PDF'), 'shortcut': shortcuts.get('forward_sync', '<shift>F7')})
        # print 此前未列入快捷键窗口（Ctrl+P 已在 app 控制器注册）。
        section['items'].append({'title': _('Print the current document'), 'shortcut': shortcuts.get('print', '<ctrl>P')})
        data.append(section)

        section = {'title': _('Find and Replace'), 'items': list()}
        section['items'].append({'title': _('Find'), 'shortcut': shortcuts.get('find', '<ctrl>F')})
        section['items'].append({'title': _('Find the next match'), 'shortcut': shortcuts.get('find_next', '<ctrl>G')})
        section['items'].append({'title': _('Find the previous match'), 'shortcut': shortcuts.get('find_previous', '<ctrl><shift>G')})
        # F3 / Shift+F3 是这两个动作的固定别名，列在末尾的 Fixed shortcuts 段
        # （与偏好页同源，见 FIXED_SHORTCUTS）。
        section['items'].append({'title': _('Find and replace'), 'shortcut': shortcuts.get('find_and_replace', '<ctrl>H')})
        data.append(section)

        section = {'title': _('Zoom'), 'items': list()}
        # Ctrl+= 与小键盘 +/- 是缩放动作的固定别名，同样列在 Fixed shortcuts
        # 段（见 shortcut_accels.ACTION_ALIASES）。
        section['items'].append({'title': _('Zoom in'), 'shortcut': shortcuts.get('zoom_in', '<ctrl>plus')})
        section['items'].append({'title': _('Zoom out'), 'shortcut': shortcuts.get('zoom_out', '<ctrl>minus')})
        section['items'].append({'title': _('Reset zoom'), 'shortcut': shortcuts.get('reset_zoom', '<ctrl>0')})
        data.append(section)

        section = {'title': _('Copy and Paste'), 'items': list()}
        section['items'].append({'title': _('Copy selected text to clipboard'), 'shortcut': shortcuts.get('copy', '<ctrl>C')})
        section['items'].append({'title': _('Cut selected text to clipboard'), 'shortcut': shortcuts.get('cut', '<ctrl>X')})
        section['items'].append({'title': _('Paste text from clipboard'), 'shortcut': shortcuts.get('paste', '<ctrl>V')})
        data.append(section)

        section = {'title': _('Undo and Redo'), 'items': list()}
        section['items'].append({'title': _('Undo previous text edit'), 'shortcut': shortcuts.get('undo', '<ctrl>Z')})
        section['items'].append({'title': _('Redo previous text edit'), 'shortcut': shortcuts.get('redo', '<ctrl><shift>Z')})
        # Ctrl+Y 是"重做"的额外别名，列在末尾的 Fixed shortcuts 段。
        data.append(section)

        section = {'title': _('Selection'), 'items': list()}
        section['items'].append({'title': _('Select all text'), 'shortcut': shortcuts.get('select_all', '<ctrl>A')})
        # 多光标此前未列入快捷键窗口（均已注册，默认值与控制器一致）。
        section['items'].append({'title': _('Select next occurrence of the current word'), 'shortcut': shortcuts.get('select_next_occurrence', '<ctrl>D')})
        section['items'].append({'title': _('Select all occurrences of the current word'), 'shortcut': shortcuts.get('select_all_occurrences', '<ctrl><shift>L')})
        section['items'].append({'title': _('Add cursor above'), 'shortcut': shortcuts.get('add_cursor_above', '<Alt><Shift>Up')})
        section['items'].append({'title': _('Add cursor below'), 'shortcut': shortcuts.get('add_cursor_below', '<Alt><Shift>Down')})
        section['items'].append({'title': _('Clear extra cursors'), 'shortcut': shortcuts.get('clear_multi_cursor', 'Escape')})
        data.append(section)

        section = {'title': _('Editing'), 'items': list()}
        # Insert（覆写切换）列在末尾的 Fixed shortcuts 段。
        # move_line_up/down 是可配置快捷键，从设置读取以反映用户改键
        section['items'].append({'title': _('Move current line up'), 'shortcut': shortcuts.get('move_line_up', '<Alt>Up')})
        section['items'].append({'title': _('Move current line down'), 'shortcut': shortcuts.get('move_line_down', '<Alt>Down')})
        # 注：Alt+Up/Down 在编辑器外（如侧栏聚焦时）还用于章节导航（prev/next section），
        # 由 app 控制器在编辑态返回 False 后交由文档控制器处理，二者上下文互斥；
        # 章节导航那一对列在 Fixed shortcuts 段。
        # 删除原先「移动单词 / 增减数字」四项：它们在代码里从未注册，属于无效快捷键。
        # 跳转到行现为可配置键（go_to_line，默认 Ctrl+L），从设置读取。
        section['items'].append({'title': _('Go to line'), 'shortcut': shortcuts.get('go_to_line', '<Control>l')})
        section['items'].append({'title': _('Delete current line'), 'shortcut': shortcuts.get('delete_line', '<ctrl><shift>K')})
        # duplicate_line / 书签三项此前未列入快捷键窗口（均已注册）。
        section['items'].append({'title': _('Duplicate current line'), 'shortcut': shortcuts.get('duplicate_line', '<Alt><Shift>d')})
        section['items'].append({'title': _('Toggle bookmark on current line'), 'shortcut': shortcuts.get('toggle_bookmark', '<Control>F2')})
        section['items'].append({'title': _('Go to next bookmark'), 'shortcut': shortcuts.get('next_bookmark', 'F2')})
        section['items'].append({'title': _('Go to previous bookmark'), 'shortcut': shortcuts.get('previous_bookmark', '<Control><Shift>F2')})
        data.append(section)

        section = {'title': _('Windows and Panels'), 'items': list()}
        section['items'].append({'title': _('Open the preferences dialog'), 'shortcut': shortcuts.get('show_preferences_dialog', '<ctrl>comma')})
        # show_about_dialog 默认未绑定快捷键（About 对话框菜单可达）；
        # 仅当用户在偏好页手动绑定后才在对话框里显示，避免空白行。
        about_shortcut = shortcuts.get('show_about_dialog')
        if about_shortcut:
            section['items'].append({'title': _('Show the about dialog'), 'shortcut': about_shortcut})
        section['items'].append({'title': _('Open help for the current document'), 'shortcut': shortcuts.get('help', 'F1')})
        section['items'].append({'title': _('Show the manual page for the command at the cursor'), 'shortcut': shortcuts.get('command_help', '<Shift>F1')})
        section['items'].append({'title': _('Toggle fullscreen'), 'shortcut': shortcuts.get('fullscreen', 'F11')})
        section['items'].append({'title': _('Toggle left sidebar'), 'shortcut': shortcuts.get('sidebar_left', 'F9')})
        section['items'].append({'title': _('Toggle right sidebar'), 'shortcut': shortcuts.get('sidebar_right', '<Shift>F9')})
        section['items'].append({'title': _('Toggle document structure panel'), 'shortcut': shortcuts.get('document_structure', '<ctrl><shift>B')})
        # symbols 默认已改为 F12（F8 让给次级菜单）、build_log 为 F4（避开
        # \\left），fallback 必须与设置里的默认值一致，否则老配置缺键时
        # 会显示一个按不出来的键。
        section['items'].append({'title': _('Toggle symbols panel'), 'shortcut': shortcuts.get('symbols', 'F12')})
        section['items'].append({'title': _('Toggle build log'), 'shortcut': shortcuts.get('build_log', 'F4')})
        section['items'].append({'title': _('Toggle preview panel'), 'shortcut': shortcuts.get('preview', '<ctrl><shift>P')})
        section['items'].append({'title': _('Toggle fullscreen PDF preview'), 'shortcut': shortcuts.get('preview_presentation', '<ctrl><shift>F')})
        # 跳转到页面默认不占键位，绑了才列（空 accelerator 会渲染成空行）。
        goto_page_shortcut = shortcuts.get('pdf_goto_page')
        if goto_page_shortcut:
            section['items'].append({'title': _('Jump to a page in the preview'), 'shortcut': goto_page_shortcut})
        git_refresh_shortcut = shortcuts.get('git_refresh')
        if git_refresh_shortcut:
            section['items'].append({'title': _('Refresh the Git panel status'), 'shortcut': git_refresh_shortcut})
        section['items'].append({'title': _('Open command palette'), 'shortcut': shortcuts.get('command_palette', '<ctrl>period')})
        section['items'].append({'title': _('Show global menu'), 'shortcut': shortcuts.get('hamburger_menu', 'F10')})
        section['items'].append({'title': _('Show context menu'), 'shortcut': shortcuts.get('context_menu', 'F8')})
        section['items'].append({'title': _('Show keyboard shortcuts'), 'shortcut': shortcuts.get('show_shortcuts', '<ctrl>question')})
        section['items'].append({'title': _('Quit the application'), 'shortcut': shortcuts.get('quit', '<ctrl>Q')})
        data.append(section)

        section = {'title': _('LaTeX Shortcuts'), 'items': list()}
        section['items'].append({'title': _('Comment or uncomment current lines'), 'shortcut': shortcuts.get('toggle_comment', '<ctrl>slash')})
        section['items'].append({'title': _('New line'), 'shortcut': shortcuts.get('new_line', '<ctrl>Return')})
        section['items'].append({'title': _('Bold text'), 'shortcut': shortcuts.get('bold', '<ctrl>B')})
        section['items'].append({'title': _('Italic text'), 'shortcut': shortcuts.get('italic', '<ctrl>I')})
        section['items'].append({'title': _('Underlined text'), 'shortcut': shortcuts.get('underline', '<ctrl>U')})
        # typewriter 默认已改为 Ctrl+Shift+Y（原 Ctrl+Shift+T 被重开标签页占用）
        section['items'].append({'title': _('Typewriter text'), 'shortcut': shortcuts.get('typewriter', '<ctrl><shift>Y')})
        section['items'].append({'title': _('Emphasized text'), 'shortcut': shortcuts.get('emphasized', '<ctrl><shift>E')})
        section['items'].append({'title': _('Quotation marks'), 'shortcut': shortcuts.get('quotation_marks', '<ctrl>quotedbl')})
        section['items'].append({'title': _('List item'), 'shortcut': shortcuts.get('list_item', '<ctrl><shift>I')})
        section['items'].append({'title': _('Environment'), 'shortcut': shortcuts.get('environment', '<ctrl>E')})
        # 插入表格 / 矩阵默认不占键，但用户可在偏好页绑定；偏好页已有这两行，
        # 快捷键窗口此前缺失——绑了以后在这里查不到，正是本窗口存在的意义。
        # 未绑定时不追加条目（Adw.ShortcutsItem 的空 accelerator 会渲染成空行）。
        for settings_key, title in (('insert_table_dialog', _('Insert table')),
                                    ('insert_matrix_dialog', _('Insert matrix')),
                                    ('insert_snippet_dialog', _('Insert snippet'))):
            accelerator = shortcuts.get(settings_key, '')
            if accelerator:
                section['items'].append({'title': title, 'shortcut': accelerator})
        data.append(section)

        section = {'title': _('Math Shortcuts'), 'items': list()}
        section['items'].append({'title': _('Inline math section'), 'shortcut': shortcuts.get('inline_math', '<ctrl>M')})
        section['items'].append({'title': _('Display math section'), 'shortcut': shortcuts.get('display_math', '<ctrl><shift>M')})
        section['items'].append({'title': _('Equation'), 'shortcut': shortcuts.get('equation', '<ctrl><shift>N')})
        section['items'].append({'title': _('Subscript'), 'shortcut': shortcuts.get('subscript', '<ctrl><shift>D')})
        section['items'].append({'title': _('Superscript'), 'shortcut': shortcuts.get('superscript', '<ctrl><shift>U')})
        section['items'].append({'title': _('Fraction'), 'shortcut': shortcuts.get('fraction', '<alt><shift>F')})
        # \left/\right 默认已迁到 <Alt><Shift>l/r（原 Ctrl+Shift+l/r 让给多光标），
        # fallback 必须与设置里的新默认值一致。
        section['items'].append({'title': '\\left', 'shortcut': shortcuts.get('left', '<alt><shift>L')})
        section['items'].append({'title': '\\right', 'shortcut': shortcuts.get('right', '<alt><shift>R')})
        data.append(section)

        section = {'title': _('AI Agent'), 'items': list()}
        # 仅当 AI agent 总开关开启时展示本组（关闭时入口从界面消失）。
        if is_ai_agent_enabled():
            section['items'].append({'title': _('Annotate selection for AI agent'), 'shortcut': shortcuts.get('ai_add_annotation', '<ctrl><alt>A')})
            section['items'].append({'title': _('Send selection to AI agent'), 'shortcut': shortcuts.get('ai_send_selection', '<ctrl><alt>Return')})
            data.append(section)

        # 固定键与默认别名单列一段，与偏好页读同一张表；已在冲突重分配中
        # 移除的别名会被过滤，两个入口看到的地图才与实际注册一致。
        section = {'title': _('Fixed Shortcuts'), 'items': list()}
        # ShortcutsItem 标题用 sentence case；字面量 _() 供 xgettext 提取 msgid。
        fixed_titles = {
            'Find next match': _('Find next match'),
            'Find previous match': _('Find previous match'),
            'Zoom in': _('Zoom in'),
            'Zoom out': _('Zoom out'),
            'Redo': _('Redo'),
            'Commit': _('Commit'),
            'Toggle insert / overwrite': _('Toggle insert / overwrite'),
            'Previous section': _('Previous section'),
            'Next section': _('Next section'),
        }
        for accelerator, title, _subtitle in FIXED_SHORTCUTS:
            if not is_fixed_shortcut_enabled(shortcuts, accelerator):
                continue
            section['items'].append({'title': fixed_titles[title], 'shortcut': accelerator})
        data.append(section)

        return data

    def run(self):
        self.data = self.build_shortcuts_data()
        self.setup()
        self.view.present(self.main_window)

    def setup(self):
        dialog = Adw.ShortcutsDialog()
        for section in self.data:
            sec = Adw.ShortcutsSection(title=section['title'])
            for item in section['items']:
                shortcut = Adw.ShortcutsItem(title=item['title'], accelerator=item['shortcut'])
                sec.add(shortcut)
            dialog.add(sec)
        self.view = dialog
