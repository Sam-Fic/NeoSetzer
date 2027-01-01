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

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import GLib

import setzer.dialogs.document_properties.document_properties_viewgtk as view
from setzer.dialogs.project_build_configuration import ProjectBuildConfigurationDialog
from setzer.helpers import sandbox
from setzer.helpers.interpreter_labels import interpreter_name, interpreter_source
from setzer.helpers.line_ending import normalize_line_ending
from setzer.settings.document_settings import DocumentSettings
from setzer.app.service_locator import ServiceLocator


class DocumentPropertiesDialog(object):
    '''Per-document properties dialog: lets users override global preferences
    for the active document. Each setting has a "Follow global default" option
    (override = None) alongside explicit values.'''

    def __init__(self, main_window):
        self.main_window = main_window
        self.settings = ServiceLocator.get_settings()
        self.view = None
        self.document = None

        self._indent_options = [
            (_('Follow global default'), None),
            (_('Spaces'), True),
            (_('Tabs'), False),
        ]

        self._tab_width_options = [
            (_('Follow global default'), None),
            ('2', 2),
            ('4', 4),
            ('8', 8),
        ]

        # 换行符是文件属性，没有 "跟随全局默认" 这一档；顺序与视图里的
        # StringList 一致（见 document_properties_viewgtk 的 combo_line_ending）。
        self._line_ending_values = ['\n', '\r\n', '\r']

    def run(self, document):
        self.document = document
        if self.view is None:
            self.setup()
        self._sync_controls()
        self.view.present(self.main_window)

    def setup(self):
        self.view = view.DocumentPropertiesView(self.main_window)
        self.view.connect('closed', self._on_view_closed)

        self.view.close_button.connect('clicked', lambda *a: self.view.close())
        self.view.apply_button.connect('clicked', self._on_apply)

        # Build System group
        self._switch_override_build = self.view.switch_override_build
        self._switch_auto_build = self.view.switch_auto_build
        self._switch_use_latexmk = self.view.switch_use_latexmk
        self._switch_cleanup = self.view.switch_cleanup
        self.view.project_configuration_button.connect(
            'clicked', self._on_project_configuration_clicked)

        # Editor group
        self._combo_indent_mode = self.view.combo_indent_mode
        self._combo_tab_width = self.view.combo_tab_width
        self._combo_line_ending = self.view.combo_line_ending

        self._switch_override_build.connect('notify::active', self._on_build_override_toggled)

    def _on_view_closed(self, view, *_args):
        # 视图对象由 GTK 持有，但控制器是 DialogLocator 中的进程级单例。
        # setup 每次创建新视图；旧视图的延迟 closed 不能清掉新会话的文档。
        if view is self.view:
            self.document = None

    def _on_project_configuration_clicked(self, *_args):
        if self.document is None or self.document.filename is None:
            return
        ProjectBuildConfigurationDialog(self.main_window, self.document).present()

    def _on_build_override_toggled(self, switch, pspec):
        self._sync_build_switches()

    def _sync_controls(self):
        '''Load current overrides (or global defaults) into the UI controls.'''
        doc = self.document
        s = self.settings

        # --- Build System ---
        # Master switch: ON if any per-document build option is overridden
        any_build_override = (
            DocumentSettings.get_document_override(doc, 'auto_build') is not None or
            DocumentSettings.get_document_override(doc, 'use_latexmk') is not None or
            DocumentSettings.get_document_override(doc, 'cleanup_build_files') is not None
        )
        self._switch_override_build.handler_block_by_func(self._on_build_override_toggled)
        self._switch_override_build.set_active(any_build_override)
        self._switch_override_build.handler_unblock_by_func(self._on_build_override_toggled)
        self._sync_build_switches()

        # Interpreter: 只读展示生效值。切换入口在快捷栏「更多 ▸ Document」，
        # Apply 不再写 latex_interpreter。
        self._sync_interpreter_row()
        self._sync_magic_hint()

        # --- Editor ---
        # Indent mode
        use_spaces = DocumentSettings.get_effective_value(doc, s, 'spaces_instead_of_tabs')
        indent_override = DocumentSettings.get_document_override(doc, 'spaces_instead_of_tabs')
        self._sync_combo(self._combo_indent_mode, indent_override, None,
                         self._indent_options, use_spaces)

        # Tab width
        tab_width = DocumentSettings.get_effective_value(doc, s, 'tab_width')
        tab_width_override = DocumentSettings.get_document_override(doc, 'tab_width')
        self._sync_combo(self._combo_tab_width, tab_width_override, None,
                         self._tab_width_options, tab_width)

        # Line ending
        self._sync_line_ending_row()

    def _sync_line_ending_row(self):
        '''显示当前保存目标，并把磁盘上的构成摊开在副标题里。

        混合文件以前会被整篇改写成多数格式而毫无提示（2003 行里 1 行 CRLF
        就是 2003 行 diff）。现在把数字摆出来，用户能看见也能改。
        '''
        doc = self.document
        from setzer.helpers.line_ending import normalize_line_ending
        ending = normalize_line_ending(
            getattr(doc, 'line_ending', '\n') if doc is not None else '\n')
        self._combo_line_ending.set_selected(self._line_ending_values.index(ending))
        counts = getattr(doc, '_line_ending_counts', None) if doc is not None else None
        target = {
            '\n': _('LF'),
            '\r\n': _('CRLF'),
            '\r': _('CR'),
        }[ending]
        if counts is None or counts.total() == 0:
            self._combo_line_ending.set_subtitle(
                _('Saving writes {target}.').format(target=target))
            return
        if not counts.is_mixed:
            self._combo_line_ending.set_subtitle(ngettext(
                '{n} line uses {target}.', '{n} lines use {target}.', counts.total()
            ).format(n=counts.total(), target=target))
            return
        parts = []
        for value, label in ((counts.lf, 'LF'), (counts.crlf, 'CRLF'), (counts.cr, 'CR')):
            if value:
                parts.append('{n} {label}'.format(n=value, label=label))
        self._combo_line_ending.set_subtitle(
            _('Mixed on disk: {counts}. Saving writes {target}.').format(
                counts=', '.join(parts), target=target))

    def _sync_interpreter_row(self):
        '''只读行：显示当前生效的引擎及其来源（注释 / 本文档 / 项目 / 偏好）。'''
        row = self.view.row_interpreter
        doc = self.document
        row.set_visible(False)
        if doc is None or not doc.is_latex_document():
            row.set_subtitle('')
            return
        build_system = getattr(doc, 'build_system', None)
        if build_system is None:
            row.set_subtitle('')
            return
        row.set_visible(True)
        engine, source = build_system.describe_interpreter()
        if not engine:
            row.set_subtitle('')
            return
        source_label = interpreter_source(source)
        engine_label = interpreter_name(engine)
        if source_label:
            subtitle = _('{engine} ({source})').format(
                engine=engine_label, source=source_label)
        else:
            subtitle = engine_label
        row.set_subtitle(subtitle)

    def _sync_magic_hint(self):
        '''注释顶掉了用户选的引擎时，建议改用 PhiTeX——但只在它真能解决时提。

        这条提示说的是一个真实的冲突：`% !TEX program = ...` 优先于为本文档
        选的引擎，用户改完设置、下一次构建仍是注释里那个，看起来像设置没生效。
        PhiTeX 自己读这条注释并据此挑引擎，所以选它冲突就消失了，不用改文档。

        三个不提的条件都是硬事实，说错比不说说更糟：
        - lualatex：PhiTeX 明确还不支持，迁移过去文档直接编不出来
        - pdfps 输出链：PSTricks/psfrag 走 latex→dvips→ps2pdf，PhiTeX 没这条路线
        - 选的就是 PhiTeX 或注释与选择一致：本来就没有冲突
        另外 phitex 不在 PATH 时不提——建议一件这台机器上做不了的事没有意义。
        '''
        doc = self.document
        group = self.view.build_group
        # 说明放组的 description：显隐靠清空文本，不留裸标签那种卡片行。
        group.set_description('')
        if doc is None or not doc.is_latex_document():
            return
        effective = doc.build_system.get_effective_interpreter()
        configured = doc.build_system.get_configured_interpreter()
        # effective == configured 说明没有注释、或注释与选择一致：不存在冲突。
        if effective == configured or effective == 'phitex' or effective == 'lualatex':
            return
        if self.settings.get_value('preferences', 'latexmk_output_chain') == 'pdfps':
            return
        # Flatpak 沙盒里 PhiTeX 装在宿主上，必须问宿主 PATH。
        if sandbox.which_on_host('phitex') is None:
            return
        # description 按 Pango markup 解析，引擎名来自文档内容，必须转义。
        group.set_description(_(
            'This document’s "% !TEX program = {engine}" comment overrides the '
            'interpreter chosen for it. PhiTeX reads that comment itself and chooses '
            'the engine from the document, so selecting PhiTeX in the Document menu '
            'ends the override without editing the file.').format(
                engine=GLib.markup_escape_text(effective, -1)))

    def _sync_combo(self, combo, override, global_value, options, effective):
        '''Set combo box active item based on override state.'''
        if override is None:
            combo.set_selected(0)
        else:
            for i, (label, value) in enumerate(options):
                if value == override:
                    combo.set_selected(i)
                    return
            combo.set_selected(0)

    def _sync_build_switches(self):
        '''Sync the three build option switches based on the master override switch.'''
        doc = self.document
        s = self.settings
        master_active = self._switch_override_build.get_active()

        self._switch_auto_build.set_sensitive(master_active)
        self._switch_use_latexmk.set_sensitive(master_active)
        self._switch_cleanup.set_sensitive(master_active)

        if master_active:
            # Document-level: use override if present, otherwise fall back to global default
            auto_build = DocumentSettings.get_document_override(doc, 'auto_build')
            if auto_build is None:
                auto_build = s.get_value('preferences', 'auto_build')
            self._switch_auto_build.set_active(auto_build)

            use_latexmk = DocumentSettings.get_document_override(doc, 'use_latexmk')
            if use_latexmk is None:
                use_latexmk = s.get_value('preferences', 'use_latexmk')
            self._switch_use_latexmk.set_active(use_latexmk)

            cleanup = DocumentSettings.get_document_override(doc, 'cleanup_build_files')
            if cleanup is None:
                cleanup = s.get_value('preferences', 'cleanup_build_files')
            self._switch_cleanup.set_active(cleanup)
        else:
            # Follow global default: show effective (global) value and disable switches
            self._switch_auto_build.set_active(
                DocumentSettings.get_effective_value(doc, s, 'auto_build'))
            self._switch_use_latexmk.set_active(
                DocumentSettings.get_effective_value(doc, s, 'use_latexmk'))
            self._switch_cleanup.set_active(
                DocumentSettings.get_effective_value(doc, s, 'cleanup_build_files'))

    def _on_apply(self, button):
        '''Save overrides to DocumentSettings.'''
        doc = self.document

        # --- Build System ---
        # Interpreter 不在此保存：每文档引擎由「文档」菜单（或注释）设置，
        # 本对话框只读展示。

        # Build options: either save all three as document overrides or clear them
        if self._switch_override_build.get_active():
            DocumentSettings.set_document_override(doc, 'auto_build',
                                                   self._switch_auto_build.get_active())
            DocumentSettings.set_document_override(doc, 'use_latexmk',
                                                   self._switch_use_latexmk.get_active())
            DocumentSettings.set_document_override(doc, 'cleanup_build_files',
                                                   self._switch_cleanup.get_active())
        else:
            DocumentSettings.set_document_override(doc, 'auto_build', None)
            DocumentSettings.set_document_override(doc, 'use_latexmk', None)
            DocumentSettings.set_document_override(doc, 'cleanup_build_files', None)

        # --- Editor ---
        # Indent mode
        indent_idx = self._combo_indent_mode.get_selected()
        if indent_idx == 0:
            DocumentSettings.set_document_override(doc, 'spaces_instead_of_tabs', None)
        else:
            value = self._indent_options[indent_idx][1]
            DocumentSettings.set_document_override(doc, 'spaces_instead_of_tabs', value)

        # Tab width
        tw_idx = self._combo_tab_width.get_selected()
        if tw_idx == 0:
            DocumentSettings.set_document_override(doc, 'tab_width', None)
        else:
            value = self._tab_width_options[tw_idx][1]
            DocumentSettings.set_document_override(doc, 'tab_width', value)

        # Line ending：只有用户真的换了目标才就地统一缓冲区（单个 undo 步骤）。
        # 打开对话框只为改别的属性时不能顺手把混合行尾的缓冲区改写并置脏，
        # 否则会冒出一个来源不明的 `*`。混合文件的显式转换走命令面板。
        ending_index = self._combo_line_ending.get_selected()
        if 0 <= ending_index < len(self._line_ending_values):
            ending = self._line_ending_values[ending_index]
            current = normalize_line_ending(getattr(doc, 'line_ending', '\n'))
            if ending != current:
                doc.set_line_ending(ending)

        self.view.close()
