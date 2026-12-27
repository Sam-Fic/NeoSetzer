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
# along with this program, if not, write to the Free Software
# Foundation, Inc., 51 Franklin Street, Fifth Floor, Boston, MA 02110-1301 USA

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Gtk, Adw, GLib, Gdk

import os
import subprocess
import sys
import threading

from gi.repository import Gio
from setzer.app.ui_zoom import UIZoomManager

from setzer.app.service_locator import ServiceLocator
from setzer.collab import server as texwerk_server
from setzer.helpers import a11y, install_guide, install_prompts, sandbox
from setzer.helpers.clamp import scale_adw_clamps
from setzer.helpers.ellipsize import ellipsize_row_title, cap_row_subtitle_width
import setzer.document.build_system.phitex_session.phitex_session as phitex_session
from setzer.typst import toolchain
from setzer.widgets.search_highlight import escape_markup


class PageBuildSystem(object):

    autoshow_values = ['errors', 'errors_warnings', 'all', 'never']
    shell_values = ['disable', 'restricted', 'enable']
    output_chain_values = ['pdf', 'pdfps']
    build_timer_values = ['auto', 'always', 'never']
    session_retention_values = ['preview', 'all', 'none']
    texwerk_scope_values = ['lan', 'tailscale', 'local']
    texwerk_web_compile_values = ['auto', 'ask', 'deny']
    phitex_engine_values = ['auto', 'pdflatex', 'xelatex']
    # PhiTeX live 接管期间的固定延迟（秒），与 workspace/auto_build.AutoBuild
    # 的 PHITEX_DELAY_MS（150 ms）一致——偏好页显示的值必须就是运行时实际
    # 生效的值，否则数字行展示的是一条没在用的旧偏好。
    PHITEX_FORCED_DELAY_S = 0.15

    def __init__(self, preferences, settings):
        self.view = PageBuildSystemView()
        self.preferences = preferences
        self.settings = settings
        self.main_window = ServiceLocator.get_main_window()
        self.latex_interpreters = list()
        self.latexmk_available = False
        self.typst_probe_serials = {'typst': 0, 'tinymist': 0}
        self.typst_probe_sources = dict()
        self.typst_results = dict()
        self._texwerk_probe_source = None
        self._texwerk_probe_serial = 0
        self.typst_rows = {
            'typst': {
                'command': 'typst',
                'name': 'Typst',
                'row_attr': 'option_typst_executable',
            },
            'tinymist': {
                'command': 'tinymist',
                'name': 'Tinymist',
                'row_attr': 'option_tinymist_executable',
            },
        }

    def init(self):
        self.view.option_cleanup_build_files.set_active(self.settings.get_value('preferences', 'cleanup_build_files'))
        self.view.option_cleanup_build_files.connect('notify::active', self.on_switch_toggled, 'cleanup_build_files')

        self.view.option_enable_synctex.set_active(self.settings.get_value('preferences', 'enable_synctex'))
        self.view.option_enable_synctex.connect('notify::active', self.on_switch_toggled, 'enable_synctex')

        self.view.option_phitex_live_build.set_active(
            self.settings.get_value('preferences', 'phitex_live_build'))
        self.view.option_phitex_live_build.connect(
            'notify::active', self.on_switch_toggled, 'phitex_live_build')

        self.view.option_phitex_shadow_synctex.set_active(
            self.settings.get_value('preferences', 'phitex_shadow_synctex'))
        self.view.option_phitex_shadow_synctex.connect(
            'notify::active', self.on_switch_toggled, 'phitex_shadow_synctex')

        retention = self.settings.get_value('preferences', 'phitex_session_retention')
        if retention not in self.session_retention_values:
            retention = 'preview'
        self.view.option_phitex_session_retention.set_selected(
            self.session_retention_values.index(retention))
        self.view.option_phitex_session_retention.connect(
            'notify::selected', self.on_session_retention_selected)

        engine = self.settings.get_value('preferences', 'phitex_engine')
        if engine not in self.phitex_engine_values:
            engine = 'auto'
        self.view.option_phitex_engine.set_selected(
            self.phitex_engine_values.index(engine))
        self.view.option_phitex_engine.connect(
            'notify::selected', self.on_phitex_engine_selected)

        # LaTeX interpreter combo
        self.view.option_latex_interpreter.connect('notify::selected', self.on_interpreter_selected)

        # Typst：空值 = PATH 探测；写入即生效（下次构建读取）。
        for row, key in (
                (self.view.option_typst_executable, 'typst_executable'),
                (self.view.option_typst_arguments, 'typst_arguments'),
                (self.view.option_typst_font_paths, 'typst_font_paths'),
                (self.view.option_tinymist_executable, 'tinymist_executable')):
            row.set_text(self.settings.get_value('preferences', key) or '')
            row.connect('notify::text', self.on_typst_text_changed, key)
        for tool in self.typst_rows:
            row = getattr(self.view, self.typst_rows[tool]['row_attr'])
            row.connect('notify::text', self.on_typst_executable_changed, tool)
        self.view.option_enable_typst_lsp.set_active(
            bool(self.settings.get_value('preferences', 'enable_typst_lsp')))
        self.view.option_enable_typst_lsp.connect(
            'notify::active', self.on_typst_lsp_toggled)
        self.view.typst_browse_button.connect(
            'clicked', self.on_typst_browse_clicked, 'typst')
        self.view.tinymist_browse_button.connect(
            'clicked', self.on_typst_browse_clicked, 'tinymist')
        self.view.typst_clear_button.connect(
            'clicked', self.on_typst_clear_clicked, 'typst')
        self.view.tinymist_clear_button.connect(
            'clicked', self.on_typst_clear_clicked, 'tinymist')
        self.view.typst_add_font_button.connect(
            'clicked', self.on_typst_add_font_directory)
        self.view.typst_font_clear_button.connect(
            'clicked', self.on_typst_clear_fonts_clicked)
        self.refresh_typst_advanced_state()
        # 先按已有配置/打开的 .typ 文档立即判定（老配置用户不等探测、不闪隐），
        # 探测结果回来后在 _set_typst_status 再更新一次。
        self._update_typst_group_visibility()
        self.refresh_typst_tool_states()

        # TeXWerk：用户自装的 checkout 目录 + 昵称 + 共享可达范围。
        for row, key in (
                (self.view.option_texwerk_directory, 'texwerk_directory'),
                (self.view.option_texwerk_user_name, 'texwerk_user_name')):
            row.set_text(self.settings.get_value('preferences', key) or '')
            row.connect('notify::text', self.on_texwerk_text_changed, key)
        scope = self.settings.get_value('preferences', 'texwerk_share_scope')
        if scope not in self.texwerk_scope_values:
            scope = 'lan'
        self.view.option_texwerk_share_scope.set_selected(
            self.texwerk_scope_values.index(scope))
        self.view.option_texwerk_share_scope.connect(
            'notify::selected', self.on_texwerk_scope_changed)
        port = self.settings.get_value('preferences', 'texwerk_share_port') or 0
        if not isinstance(port, int) or isinstance(port, bool) or not 0 <= port <= 65535:
            port = 0
        self.view.option_texwerk_share_port.set_value(port)
        self.view.option_texwerk_share_port.connect(
            'notify::value', self.on_texwerk_port_changed)
        wc = self.settings.get_value('preferences', 'texwerk_web_compile')
        if wc not in self.texwerk_web_compile_values:
            wc = 'auto'
        self.view.option_texwerk_web_compile.set_selected(
            self.texwerk_web_compile_values.index(wc))
        self.view.option_texwerk_web_compile.connect(
            'notify::selected', self.on_texwerk_web_compile_changed)
        self.view.option_show_collab_share_button.set_active(
            bool(self.settings.get_value('preferences', 'show_collab_share_button')))
        self.view.option_show_collab_share_button.connect(
            'notify::active', self.on_switch_toggled, 'show_collab_share_button')
        self.view.texwerk_browse_button.connect(
            'clicked', self.on_texwerk_browse_clicked)
        self.view.texwerk_prompt_button.connect(
            'clicked', self.on_texwerk_prompt_clicked)
        self._schedule_texwerk_probe(0)

        # 构建日志弹窗：两条构建路径各自一个阈值下拉。
        self.view.option_autoshow_build_log.set_selected(
            self.autoshow_values.index(self.settings.get_value('preferences', 'autoshow_build_log')))
        self.view.option_autoshow_build_log.connect('notify::selected', self.on_autoshow_selected)

        # Embedded system commands combo
        self.view.option_system_commands.set_selected(
            self.shell_values.index(self.settings.get_value('preferences', 'build_option_system_commands')))
        self.view.option_system_commands.connect('notify::selected', self.on_shell_selected)

        # Auto build
        self.view.option_auto_build.set_active(self.settings.get_value('preferences', 'auto_build'))
        self.view.option_auto_build.connect('notify::active', self.on_auto_build_toggled)
        self.view.option_auto_build_delay.set_property('value', self.settings.get_value('preferences', 'auto_build_delay'))
        self.view.option_auto_build_delay.connect('notify::value', self.on_delay_changed, 'auto_build_delay')
        # 初值态的置灰同步在 init 末尾统一做（_sync_auto_build_rows 要 block
        # 各行回调，必须在全部 connect 之后调用）。

        # 输出链（issue #223，仅 latexmk 生效）与个人 TeX 树（issue #182）
        output_chain = self.settings.get_value('preferences', 'latexmk_output_chain')
        if output_chain not in self.output_chain_values:
            output_chain = 'pdf'
        self.view.option_output_chain.set_selected(self.output_chain_values.index(output_chain))
        self.view.option_output_chain.connect('notify::selected', self.on_output_chain_selected)
        self.view.option_texmf_home.set_text(self.settings.get_value('preferences', 'texmf_home') or '')
        # set_text 在 connect 之前调用：初始化回填不触发写入
        self.view.option_texmf_home.connect('changed', self.on_texmf_home_changed)

        # 自动构建的日志弹窗阈值：仅在 auto_build 开启时有意义，故 sensitivity
        # 跟随（与延迟行同一套置灰/恢复逻辑）。
        self.view.option_auto_build_autoshow_log.set_selected(
            self.autoshow_values.index(
                self.settings.get_value('preferences', 'auto_build_autoshow_log')))
        self.view.option_auto_build_autoshow_log.connect(
            'notify::selected', self.on_auto_build_autoshow_selected)

        # PhiTeX live 开关切换会进入/退出强制接管态，四行状态随之重算
        # （on_switch_toggled 只负责写偏好）。
        self.view.option_phitex_live_build.connect(
            'notify::active', lambda *args: self._sync_auto_build_rows(self._phitex_active()))

        # 初值态按"非 PhiTeX live"同步（auto_build 关闭时 delay/autoshow 置灰
        # 带原因）。必须在全部 connect 之后：_sync 要 block 各行回调。
        self._sync_auto_build_rows(False)

        build_timer = self.settings.get_value('preferences', 'build_timer')
        if build_timer not in self.build_timer_values:
            build_timer = 'auto'
        self.view.option_build_timer.set_selected(self.build_timer_values.index(build_timer))
        self.view.option_build_timer.connect('notify::selected', self.on_build_timer_selected)

        self.setup_latex_interpreters()

        self.view.copy_phitex_prompt_button.connect(
            'clicked', self.on_copy_install_prompt_clicked)
        self.view.typst_prompt_button.connect(
            'clicked', self.on_typst_prompt_clicked, 'typst')
        self.view.tinymist_prompt_button.connect(
            'clicked', self.on_typst_prompt_clicked, 'tinymist')
        self.view.phitex_update_check_switch.connect(
            'notify::active', self.on_phitex_update_check_toggled)
        self.view.phitex_upgrade_button.connect('clicked', self.on_phitex_upgrade_clicked)

        self.view.reset_button.connect('clicked', self.on_reset_clicked)

        self._project_folder_rows = []
        self.view.clear_project_folders_button.connect(
            'clicked', self.on_clear_project_folders_clicked)
        self._rebuild_project_folders_list()

    def on_auto_build_toggled(self, switch, pspec):
        self.settings.set_value('preferences', 'auto_build', switch.get_active())
        # 主开关只影响这组行的置灰/恢复；PhiTeX 强制接管语义集中在
        # _sync_auto_build_rows，两处共用同一条状态计算路径。
        self._sync_auto_build_rows(self._phitex_active())

    def on_delay_changed(self, spin, pspec, preference_name):
        self.settings.set_value('preferences', preference_name, float(spin.get_property('value')))

    def on_switch_toggled(self, switch, pspec, preference_name):
        self.settings.set_value('preferences', preference_name, switch.get_active())
        if preference_name == 'phitex_live_build':
            self._update_session_retention_sensitivity(self._phitex_active())

    def on_typst_text_changed(self, row, pspec, preference_name):
        self.settings.set_value('preferences', preference_name, row.get_text())
        if preference_name == 'typst_font_paths':
            self._update_typst_clear_buttons()

    def on_typst_executable_changed(self, row, pspec, tool):
        self._schedule_typst_probe(tool)
        self._update_typst_clear_buttons()

    def on_typst_lsp_toggled(self, switch, pspec):
        self.settings.set_value('preferences', 'enable_typst_lsp', switch.get_active())
        self._update_tinymist_visibility()

    def refresh_typst_from_settings(self):
        '''打开对话框时重读 Typst 值，兼容“全部恢复默认值”等外部重置。'''
        for row, key in (
                (self.view.option_typst_executable, 'typst_executable'),
                (self.view.option_typst_arguments, 'typst_arguments'),
                (self.view.option_typst_font_paths, 'typst_font_paths'),
                (self.view.option_tinymist_executable, 'tinymist_executable')):
            row.set_text(self.settings.get_value('preferences', key) or '')
        self.view.option_enable_typst_lsp.set_active(
            bool(self.settings.get_value('preferences', 'enable_typst_lsp')))
        self.refresh_typst_advanced_state()
        self._update_typst_group_visibility()
        self.refresh_typst_tool_states()

    def refresh_typst_advanced_state(self):
        '''老用户已有高级配置时自动展开，避免以为设置项消失。'''
        has_advanced_values = any((
            self.settings.get_value('preferences', 'typst_arguments'),
            self.settings.get_value('preferences', 'typst_font_paths'),
            self.settings.get_value('preferences', 'tinymist_executable'),
        ))
        self.view.typst_advanced.set_expanded(bool(has_advanced_values))
        self._update_tinymist_visibility()
        self._update_typst_clear_buttons()

    def refresh_typst_tool_states(self):
        '''每次重新打开首选项时重新探测，识别安装/删除工具后的变化。'''
        for tool in self.typst_rows:
            source = self.typst_probe_sources.pop(tool, None)
            if source is not None:
                GLib.source_remove(source)
            self._begin_typst_probe(tool)

    def _typst_context_relevant(self):
        '''用户是否明显在用 Typst：有自定义配置、主动关过 LSP（默认开）、
        或当前开着 .typ 文档。

        .typ 构建因引擎缺失失败时 toast 会把用户引进偏好页，那一刻文档必然
        开着——这是整组默认隐藏后不留死胡同的保证。'''
        for key in ('typst_executable', 'typst_arguments',
                    'typst_font_paths', 'tinymist_executable'):
            if self.settings.get_value('preferences', key):
                return True
        if not self.settings.get_value('preferences', 'enable_typst_lsp'):
            return True
        for document in ServiceLocator.get_workspace().open_documents:
            if document.is_typst_document():
                return True
        return False

    def _update_typst_group_visibility(self):
        '''Typst 整组只对用得上的人出现：有上下文线索立即显示，否则等探测
        找到可执行文件。timeout/unavailable 也算"装了但有问题"——组必须可见
        才给得出修复入口。checking 占位不参与判定，否则开页瞬间组会闪隐。'''
        relevant = self._typst_context_relevant() or any(
            result.get('status') in ('ok', 'timeout', 'unavailable')
            for result in self.typst_results.values())
        self.view.group_typst.set_visible(relevant)

    def _schedule_typst_probe(self, tool):
        source = self.typst_probe_sources.pop(tool, None)
        if source is not None:
            GLib.source_remove(source)
        self.typst_probe_serials[tool] += 1
        serial = self.typst_probe_serials[tool]
        self.typst_probe_sources[tool] = GLib.timeout_add(
            350, self._begin_typst_probe, tool, serial)

    def _begin_typst_probe(self, tool, serial=None):
        self.typst_probe_sources.pop(tool, None)
        if serial is None:
            self.typst_probe_serials[tool] += 1
            serial = self.typst_probe_serials[tool]
        row = getattr(self.view, self.typst_rows[tool]['row_attr'])
        configured = row.get_text()
        self._set_typst_status(tool, {'status': 'checking', 'path': None})
        thread = threading.Thread(
            target=self._probe_typst_worker,
            args=(tool, serial, configured), daemon=True)
        thread.start()
        return False

    def _probe_typst_worker(self, tool, serial, configured):
        result = toolchain.probe_executable(
            configured, self.typst_rows[tool]['command'])
        GLib.idle_add(self._on_typst_probe_finished, tool, serial, result)

    def _on_typst_probe_finished(self, tool, serial, result):
        if serial != self.typst_probe_serials[tool]:
            return False
        self._set_typst_status(tool, result)
        return False

    def _set_typst_status(self, tool, result):
        self.typst_results[tool] = result
        view = self.view
        row = getattr(view, self.typst_rows[tool]['row_attr'])
        icon = getattr(view, tool + '_status_icon')
        install_row = getattr(view, tool + '_install_row')
        install_link = getattr(view, tool + '_install_link')
        prompt_button = getattr(view, tool + '_prompt_button')
        command = self.typst_rows[tool]['command']
        name = self.typst_rows[tool]['name']
        status = result.get('status', 'missing')
        path = result.get('path')
        version = result.get('version', '')

        if status == 'checking':
            icon.set_from_icon_name('content-loading-symbolic')
            tooltip = _('Checking whether {command} is available…').format(command=command)
            install_row.set_visible(False)
        elif status == 'ok':
            icon.set_from_icon_name('circle-check-symbolic')
            if version:
                tooltip = _('{version}\nPath: {path}').format(version=version, path=path)
            else:
                tooltip = _('Found: {path}').format(path=path)
            install_row.set_visible(False)
        elif status == 'timeout':
            icon.set_from_icon_name('dialog-warning-symbolic')
            tooltip = _('{command} was found at {path}, but its version check timed out').format(
                command=command, path=path)
            install_row.set_visible(False)
        else:
            icon.set_from_icon_name('dialog-warning-symbolic')
            configured = row.get_text().strip()
            if status == 'unavailable':
                tooltip = _('The selected {command} file cannot be started. Check the file and its permissions.').format(
                    command=command)
                title = _('{name} Cannot Be Started').format(name=name)
                subtitle = _('Choose another executable or clear the custom path to use PATH again')
            elif configured:
                tooltip = _('The selected {command} file was not found. Choose another file or clear the custom path.').format(
                    command=command)
                title = _('Custom {name} Path Not Found').format(name=name)
                subtitle = _('Choose the executable, or clear the path to search PATH again')
            else:
                tooltip = _('{command} was not found on PATH').format(command=command)
                title = _('{name} Not Found').format(name=name)
                subtitle = _('Install it, choose its executable, or add its directory to PATH')
            install_row.set_title(title)
            install_row.set_subtitle(subtitle)
            install_link.set_visible(status == 'missing' and not configured)
            prompt_button.set_visible(status == 'missing' and not configured)
            if tool == 'tinymist':
                self._update_tinymist_visibility()
            else:
                install_row.set_visible(True)

        icon.set_tooltip_text(tooltip)
        icon.update_property([Gtk.AccessibleProperty.LABEL], [tooltip])
        icon.set_visible(True)
        if status != 'checking':
            self._update_typst_group_visibility()

    def _update_tinymist_visibility(self):
        enabled = self.view.option_enable_typst_lsp.get_active()
        self.view.option_tinymist_executable.set_visible(enabled)
        result = self.typst_results.get('tinymist', {})
        show_problem = enabled and result.get('status') in ('missing', 'unavailable')
        self.view.tinymist_install_row.set_visible(show_problem)

    def _update_typst_clear_buttons(self):
        for tool in self.typst_rows:
            row = getattr(self.view, self.typst_rows[tool]['row_attr'])
            button = getattr(self.view, tool + '_clear_button')
            button.set_visible(bool(row.get_text().strip()))
        self.view.typst_font_clear_button.set_visible(
            bool(self.view.option_typst_font_paths.get_text().strip()))

    def on_typst_clear_clicked(self, button, tool):
        row = getattr(self.view, self.typst_rows[tool]['row_attr'])
        row.set_text('')

    def on_typst_clear_fonts_clicked(self, button):
        self.view.option_typst_font_paths.set_text('')

    def on_typst_browse_clicked(self, button, tool):
        row = getattr(self.view, self.typst_rows[tool]['row_attr'])
        title = (_('Choose the Typst executable') if tool == 'typst'
                 else _('Choose the Tinymist executable'))
        dialog = Gtk.FileDialog()
        dialog.set_title(title)
        dialog.set_modal(True)
        raw_path = row.get_text().strip()
        if raw_path:
            path = os.path.expanduser(raw_path)
            if os.path.isfile(path):
                dialog.set_initial_file(Gio.File.new_for_path(path))
            else:
                parent = os.path.dirname(path)
                if parent and os.path.isdir(parent):
                    dialog.set_initial_folder(Gio.File.new_for_path(parent))
        # Gtk.FileDialog 的 parent 只接受 Gtk.Window。
        parent = self.main_window
        dialog.open(parent, None, self._on_typst_file_chosen, tool)

    def _on_typst_file_chosen(self, dialog, result, tool):
        try:
            selected = dialog.open_finish(result)
        except GLib.Error:
            return
        if selected is None:
            return
        path = selected.get_path()
        if path is None:
            self._show_toast(_('The selected location is not a local file'))
            return
        row = getattr(self.view, self.typst_rows[tool]['row_attr'])
        row.set_text(path)

    def on_typst_add_font_directory(self, button):
        dialog = Gtk.FileDialog()
        dialog.set_title(_('Add a Font Directory'))
        dialog.set_modal(True)
        current = toolchain.split_font_directories(
            self.view.option_typst_font_paths.get_text())
        for directory in current:
            path = os.path.expanduser(directory)
            if os.path.isdir(path):
                dialog.set_initial_folder(Gio.File.new_for_path(path))
                break
        # Gtk.FileDialog 的 parent 只接受 Gtk.Window。
        parent = self.main_window
        dialog.select_folder(parent, None, self._on_typst_font_folder_chosen)

    def _on_typst_font_folder_chosen(self, dialog, result):
        try:
            selected = dialog.select_folder_finish(result)
        except GLib.Error:
            return
        if selected is None:
            return
        path = selected.get_path()
        if path is None:
            self._show_toast(_('The selected location is not a local folder'))
            return
        row = self.view.option_typst_font_paths
        row.set_text(toolchain.append_font_directories(row.get_text(), [path]))

    def _phitex_active(self):
        '''当前选中的解释器是否为 phitex（检测未完成/列表为空时为 False）。'''
        selected = self.view.option_latex_interpreter.get_selected()
        return (selected != Gtk.INVALID_LIST_POSITION
                and selected < len(self.latex_interpreters)
                and self.latex_interpreters[selected] == 'phitex')

    # ---- auto build 四行状态：PhiTeX live 强制接管 / auto_build 置灰 ----
    #
    # 运行时语义见 workspace/auto_build.AutoBuild._auto_build_values：live 下
    # auto_build 强制开、延迟固定 150 ms、helper files 强制保留；日志弹窗
    # 不再强制关——底部面板只露摘要条，按 auto_build_autoshow_log 的用户
    # 设置生效。此前偏好页只置灰不改值，开关显示的状态与实际生效值相反
    # （用户看到"关"却总在自动构建）。这里统一：接管期间把显示值同步为强制值
    # （block 回调防写回），退出接管恢复存储值；非接管时 auto_build 关闭的从属
    # 行置灰并写明原因（HIG：禁用要解释为什么）。

    def _sync_auto_build_rows(self, phitex_active):
        live = (phitex_active and
                self.settings.get_value('preferences', 'phitex_live_build'))
        stored_auto_build = self.settings.get_value('preferences', 'auto_build')
        if live:
            self._force_switch_row(
                self.view.option_auto_build, True, self.on_auto_build_toggled,
                _('PhiTeX rebuilds as you type, which needs each edit written to disk first — auto build is always on for it'))
            self._force_delay_row(
                _('PhiTeX uses a short fixed delay: an incremental rebuild takes about 20 ms, so a longer wait only delays the preview'))
            self._force_switch_row(
                self.view.option_cleanup_build_files, False, self.on_switch_toggled,
                _('A running PhiTeX session needs the helper files it writes (.aux, .toc, .bbl) to know what an edit affects, so they are kept'))
            self._restore_combo_row(
                self.view.option_auto_build_autoshow_log,
                self.settings.get_value('preferences', 'auto_build_autoshow_log'),
                self.on_auto_build_autoshow_selected, None)
        else:
            off_reason = None if stored_auto_build else _('Auto build is turned off')
            self._restore_switch_row(
                self.view.option_auto_build, stored_auto_build, self.on_auto_build_toggled)
            self._restore_delay_row(
                self.settings.get_value('preferences', 'auto_build_delay'), off_reason)
            self._restore_switch_row(
                self.view.option_cleanup_build_files,
                self.settings.get_value('preferences', 'cleanup_build_files'),
                self.on_switch_toggled)
            self._restore_combo_row(
                self.view.option_auto_build_autoshow_log,
                self.settings.get_value('preferences', 'auto_build_autoshow_log'),
                self.on_auto_build_autoshow_selected, off_reason)

    def _force_switch_row(self, row, value, handler, reason):
        row.handler_block_by_func(handler)
        try:
            row.set_active(value)
        finally:
            row.handler_unblock_by_func(handler)
        row.set_sensitive(False)
        row.set_tooltip_text(reason)

    def _restore_switch_row(self, row, value, handler):
        row.handler_block_by_func(handler)
        try:
            row.set_active(value)
        finally:
            row.handler_unblock_by_func(handler)
        row.set_sensitive(True)
        row.set_tooltip_text(None)

    def _restore_combo_row(self, row, value, handler, reason=None):
        # reason 非空 = 从属行被禁用，同时用 tooltip 解释原因（HIG）。
        row.handler_block_by_func(handler)
        try:
            row.set_selected(self.autoshow_values.index(value))
        finally:
            row.handler_unblock_by_func(handler)
        row.set_sensitive(reason is None)
        row.set_tooltip_text(reason)

    def _force_delay_row(self, reason):
        row = self.view.option_auto_build_delay
        row.handler_block_by_func(self.on_delay_changed)
        try:
            # SpinRow 调整下限 0.5 s 装不下 0.15 s 的固定延迟：接管期间临时
            # 放宽下限并切两位小数，恢复时按存储值还原。
            adjustment = row.get_adjustment()
            adjustment.configure(
                self.PHITEX_FORCED_DELAY_S, self.PHITEX_FORCED_DELAY_S,
                30.0, 0.5, 1.0, 0.0)
            row.set_digits(2)
            row.set_value(self.PHITEX_FORCED_DELAY_S)
        finally:
            row.handler_unblock_by_func(self.on_delay_changed)
        row.set_sensitive(False)
        row.set_tooltip_text(reason)

    def _restore_delay_row(self, value, reason):
        row = self.view.option_auto_build_delay
        row.handler_block_by_func(self.on_delay_changed)
        try:
            adjustment = row.get_adjustment()
            adjustment.configure(value, 0.5, 30.0, 0.5, 1.0, 0.0)
            row.set_digits(1)
            row.set_value(value)
        finally:
            row.handler_unblock_by_func(self.on_delay_changed)
        row.set_sensitive(reason is None)
        row.set_tooltip_text(reason)

    def on_interpreter_selected(self, combo, pspec):
        selected = combo.get_selected()
        if selected == Gtk.INVALID_LIST_POSITION:
            return
        interpreter = self.latex_interpreters[selected]
        self.settings.set_value('preferences', 'latex_interpreter', interpreter)
        self.update_engine_specific_visibility()

    def on_autoshow_selected(self, combo, pspec):
        selected = combo.get_selected()
        if selected == Gtk.INVALID_LIST_POSITION:
            return
        self.settings.set_value('preferences', 'autoshow_build_log', self.autoshow_values[selected])

    def on_auto_build_autoshow_selected(self, combo, pspec):
        selected = combo.get_selected()
        if selected == Gtk.INVALID_LIST_POSITION:
            return
        self.settings.set_value(
            'preferences', 'auto_build_autoshow_log', self.autoshow_values[selected])

    def on_shell_selected(self, combo, pspec):
        selected = combo.get_selected()
        if selected == Gtk.INVALID_LIST_POSITION:
            return
        self.settings.set_value('preferences', 'build_option_system_commands', self.shell_values[selected])

    def on_output_chain_selected(self, combo, pspec):
        selected = combo.get_selected()
        if selected == Gtk.INVALID_LIST_POSITION:
            return
        self.settings.set_value('preferences', 'latexmk_output_chain', self.output_chain_values[selected])

    def on_build_timer_selected(self, combo, pspec):
        selected = combo.get_selected()
        if selected == Gtk.INVALID_LIST_POSITION:
            return
        self.settings.set_value('preferences', 'build_timer', self.build_timer_values[selected])

    def on_session_retention_selected(self, combo, pspec):
        selected = combo.get_selected()
        if selected == Gtk.INVALID_LIST_POSITION:
            return
        self.settings.set_value(
            'preferences', 'phitex_session_retention',
            self.session_retention_values[selected])

    def on_phitex_engine_selected(self, combo, pspec):
        selected = combo.get_selected()
        if selected == Gtk.INVALID_LIST_POSITION:
            return
        self.settings.set_value(
            'preferences', 'phitex_engine',
            self.phitex_engine_values[selected])

    def on_texmf_home_changed(self, entry):
        self.settings.set_value('preferences', 'texmf_home', entry.get_text().strip())

    def _update_session_retention_sensitivity(self, phitex_active):
        # 没有常驻 session 就没有可保留的 watch；置灰并写明原因（HIG）。
        live = (phitex_active and
                self.settings.get_value('preferences', 'phitex_live_build'))
        row = self.view.option_phitex_session_retention
        row.set_sensitive(live)
        row.set_tooltip_text(
            None if live
            else _('Only applies while PhiTeX keeps a session running'))

    def update_output_chain_sensitivity(self):
        # 输出链只在 latexmk 路线下有意义（直接引擎路线硬编码直出 PDF）；
        # 置灰时写明原因（HIG：禁用要解释为什么）。
        active = self.view.option_use_latexmk.get_active()
        self.view.option_output_chain.set_sensitive(active)
        self.view.option_output_chain.set_tooltip_text(
            None if active
            else _('Output chain only applies when latexmk builds the document'))

    def _rebuild_project_folders_list(self):
        group = self.view.group_project_folders
        for row in self._project_folder_rows:
            group.remove(row)
        group.remove(self.view.clear_project_folders_button)
        self._project_folder_rows = []

        directories = list(ServiceLocator.get_workspace().project_directories)
        if directories:
            for path in directories:
                row = Adw.ActionRow()
                row.set_title(escape_markup(path))
                row.set_tooltip_text(path)
                ellipsize_row_title(row)
                if not os.path.isdir(path):
                    row.set_subtitle(_('Folder no longer exists'))
                remove_label = _('Remove {path} from project folders').format(
                    path=path)
                remove_button = Gtk.Button(icon_name='window-close-symbolic')
                remove_button.set_has_frame(False)
                remove_button.set_valign(Gtk.Align.CENTER)
                remove_button.add_css_class('flat')
                remove_button.set_tooltip_text(_('Remove Project Folder'))
                a11y.label_widget(remove_button, remove_label)
                remove_button.connect(
                    'clicked', self.on_remove_project_folder_clicked, path)
                row.add_suffix(remove_button)
                group.add(row)
                self._project_folder_rows.append(row)
        else:
            empty = Adw.ActionRow()
            empty.set_title(_('No project folders'))
            empty.set_sensitive(False)
            group.add(empty)
            self._project_folder_rows.append(empty)

        self.view.clear_project_folders_button.set_visible(bool(directories))
        group.add(self.view.clear_project_folders_button)

    def on_remove_project_folder_clicked(self, button, path):
        ServiceLocator.get_workspace().unregister_project_directory(path)
        self._rebuild_project_folders_list()

    def on_clear_project_folders_clicked(self, button):
        dialog = Adw.AlertDialog(
            heading=_('Clear Project Folders?'),
            body=_('All folders recorded by Open a Folder… will be forgotten as '
                   'project boundaries. Open documents stay open and no files '
                   'are deleted.'))
        dialog.add_response('cancel', _('Cancel'))
        dialog.add_response('clear', _('Clear All'))
        dialog.set_response_appearance(
            'clear', Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response('cancel')
        dialog.set_close_response('cancel')
        dialog.choose(self.main_window, None,
                      self.on_clear_project_folders_confirmed)

    def on_clear_project_folders_confirmed(self, dialog, result):
        if dialog.choose_finish(result) != 'clear':
            return
        ServiceLocator.get_workspace().clear_project_directories()
        self._rebuild_project_folders_list()

    def on_reset_clicked(self, button):
        dialog = Adw.AlertDialog(
            heading=_('Reset Build Settings?'),
            body=_('This restores global build defaults. Project-specific build '
                   'profiles and their overrides are not changed.'))
        dialog.add_response('cancel', _('Cancel'))
        dialog.add_response('reset', _('Reset'))
        dialog.set_response_appearance('reset', Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response('cancel')
        dialog.set_close_response('cancel')
        dialog.choose(self.main_window, None, self.on_reset_confirmed)

    def on_reset_confirmed(self, dialog, result):
        response_id = dialog.choose_finish(result)
        if response_id == 'reset':
            defaults = self.settings.defaults['preferences']
            self.view.option_cleanup_build_files.set_active(defaults['cleanup_build_files'])
            self.view.option_enable_synctex.set_active(defaults['enable_synctex'])
            self._reset_latex_interpreter(defaults['latex_interpreter'])
            self.view.option_autoshow_build_log.set_selected(
                self.autoshow_values.index(defaults['autoshow_build_log']))
            self.view.option_system_commands.set_selected(
                self.shell_values.index(defaults['build_option_system_commands']))
            self.view.option_auto_build.set_active(defaults['auto_build'])
            self.view.option_auto_build_delay.set_property('value', defaults['auto_build_delay'])
            self.view.option_auto_build_autoshow_log.set_selected(
                self.autoshow_values.index(defaults['auto_build_autoshow_log']))
            if self.latexmk_available:
                self.view.option_use_latexmk.set_active(defaults['use_latexmk'])
            self.view.option_output_chain.set_selected(
                self.output_chain_values.index(defaults['latexmk_output_chain']))
            self.view.option_phitex_live_build.set_active(defaults['phitex_live_build'])
            self.view.option_phitex_shadow_synctex.set_active(defaults['phitex_shadow_synctex'])
            self.view.option_phitex_session_retention.set_selected(
                self.session_retention_values.index(defaults['phitex_session_retention']))
            engine = defaults.get('phitex_engine', 'auto')
            if engine not in self.phitex_engine_values:
                engine = 'auto'
            self.view.option_phitex_engine.set_selected(
                self.phitex_engine_values.index(engine))
            self.view.option_build_timer.set_selected(
                self.build_timer_values.index(defaults['build_timer']))
            # set_text/set_active 触发 notify 回调 → 自动写回设置。
            for row, key in (
                    (self.view.option_typst_executable, 'typst_executable'),
                    (self.view.option_typst_arguments, 'typst_arguments'),
                    (self.view.option_typst_font_paths, 'typst_font_paths'),
                    (self.view.option_tinymist_executable, 'tinymist_executable')):
                row.set_text(defaults[key])
            self.view.option_enable_typst_lsp.set_active(defaults['enable_typst_lsp'])
            self.refresh_typst_advanced_state()
            self.refresh_typst_tool_states()
            # set_text 触发 changed 回调 → 自动写回设置
            self.view.option_texmf_home.set_text(defaults['texmf_home'])
            # 重置只改控件与存储值；PhiTeX live 接管会强制 auto_build /
            # cleanup 的显示值，必须重跑一次状态同步，否则会出现「显示值、
            # 存储值、实际构建策略」三者不一致。探测尚未完成时下拉框为空，
            # 等 _apply_interpreter_results 回填后自会同步。
            if self.latex_interpreters:
                self.update_engine_specific_visibility()
            self.update_output_chain_sensitivity()

    def _reset_latex_interpreter(self, default_interpreter):
        '''把解释器下拉复位到默认引擎。

        默认引擎（xelatex）可能未安装：与 init 的回填规则一致，回落到
        列表首项；set_selected 经 on_interpreter_selected 把实际选择写回
        设置，避免显示值与存储值分叉。解释器探测尚未完成（列表为空）时
        只复位存储值，探测结果回来后会按 stored 选中。
        '''
        if not self.latex_interpreters:
            self.settings.set_value('preferences', 'latex_interpreter', default_interpreter)
            return
        combo = self.view.option_latex_interpreter
        if default_interpreter in self.latex_interpreters:
            combo.set_selected(self.latex_interpreters.index(default_interpreter))
        else:
            combo.set_selected(0)

    def setup_latex_interpreters(self):
        # 异步检测：5 个 subprocess（xelatex/pdflatex/lualatex/tectonic/latexmk
        # --version）串行执行约 250–750ms。原实现同步阻塞主线程，打开 Preferences
        # 时窗口冻结。改为后台线程检测，完成后 idle 回主线程更新 UI。
        # 检测期间解释器选择器暂时不可见（保持初始空状态）。
        threading.Thread(target=self._detect_interpreters, daemon=True).start()

    def _detect_interpreters(self):
        '''后台线程：检测可用 LaTeX 解释器和 latexmk。

        只关心 returncode，从不读取 stdout。原用 PIPE 但不 communicate()：
        若 --version 输出填满管道缓冲（约 64KB，tectonic 等会打印冗长版本
        信息），子进程阻塞在写管道上，process.wait() 永久挂起——后台线程
        泄漏且 UI 永远等不到检测结果。改用 DEVNULL 让内核直接丢弃输出，
        既消除死锁风险又省去管道分配。配合 PreferencesDialog 的视图缓存，
        缓存期间整个会话仅检测一次；导入/全部重置后重建视图时会再检测一次。
        '''
        latex_interpreters = []
        # Windows 上设 CREATE_NO_WINDOW 避免弹出控制台窗口
        popen_kwargs = dict(stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if sys.platform == 'win32':
            popen_kwargs['creationflags'] = subprocess.CREATE_NO_WINDOW
        for interpreter in ['xelatex', 'pdflatex', 'lualatex', 'tectonic', 'phitex']:
            try:
                # Flatpak 里沙盒内没有的引擎可能装在宿主上；host_fallback_argv
                # 会把它转成 flatpak-spawn --host，让宿主 TeX 也能出现在列表里。
                process = subprocess.Popen(
                    sandbox.host_fallback_argv([interpreter, '--version']),
                    **popen_kwargs)
            except FileNotFoundError:
                pass
            else:
                process.wait()
                if process.returncode == 0:
                    latex_interpreters.append(interpreter)

        latexmk_available = False
        try:
            process = subprocess.Popen(
                sandbox.host_fallback_argv(['latexmk', '--version']),
                **popen_kwargs)
        except FileNotFoundError:
            pass
        else:
            process.wait()
            latexmk_available = (process.returncode == 0)

        GLib.idle_add(self._apply_interpreter_results, latex_interpreters, latexmk_available)

    def _apply_interpreter_results(self, latex_interpreters, latexmk_available):
        '''主线程 idle 回调：用检测结果更新 UI。'''
        self.latex_interpreters = latex_interpreters
        self.latexmk_available = latexmk_available
        # 必须在动任何控件之前读：set_model 会把下拉重置到第 0 项并发出
        # notify::selected，而那个回调会把这个"选择"写回设置。
        stored = self.settings.get_value('preferences', 'latex_interpreter')

        if len(self.latex_interpreters) == 0:
            self.view.set_interpreter_note(self.view.no_interpreter_note)
            self.view.option_latex_interpreter.set_visible(False)
        else:
            self.view.option_latex_interpreter.set_visible(True)
            if stored not in self.latex_interpreters:
                stored = self.latex_interpreters[0]
                self.settings.set_value('preferences', 'latex_interpreter', stored)

            if self.latexmk_available:
                self.view.option_use_latexmk.set_visible(True)
                self.view.option_output_chain.set_visible(True)
            else:
                self.view.option_use_latexmk.set_visible(False)
                self.view.option_output_chain.set_visible(False)
                self.settings.set_value('preferences', 'use_latexmk', False)
            self.view.option_use_latexmk.set_active(self.settings.get_value('preferences', 'use_latexmk'))
            self.view.option_use_latexmk.connect('notify::active', self.on_switch_toggled, 'use_latexmk')
            # 输出链置灰跟随 latexmk 开关（顺序：先同步一次初值，再挂回调）
            self.update_output_chain_sensitivity()
            self.view.option_use_latexmk.connect('notify::active', lambda *args: self.update_output_chain_sensitivity())

            # 填充 interpreter 下拉列表
            string_list = Gtk.StringList()
            for interpreter in self.latex_interpreters:
                string_list.append(interpreter)
            combo = self.view.option_latex_interpreter
            # 回填期间断开 notify：set_model 的一次重置会被当成用户选择写盘，
            # 于是每打开一次偏好页就把保存的引擎换成第一个可用引擎。
            combo.handler_block_by_func(self.on_interpreter_selected)
            try:
                combo.set_model(string_list)
                combo.set_selected(self.latex_interpreters.index(stored))
            finally:
                combo.handler_unblock_by_func(self.on_interpreter_selected)

            self.update_engine_specific_visibility()
        return False

    def update_engine_specific_visibility(self):
        selected = self.view.option_latex_interpreter.get_selected()
        interpreter = (None if selected == Gtk.INVALID_LIST_POSITION
                       else self.latex_interpreters[selected])
        phitex_available = 'phitex' in self.latex_interpreters
        # 没装才给安装入口；一个解释器都没检测到时（下拉框隐藏、列表为空），
        # 也要能走到这里，否则 install row 永远出不来。
        self.view.install_phitex_row.set_visible(not phitex_available)
        # 装了才给版本与更新入口；每次进这一页都重读一次（PhiTeX 可能被用户
        # 在终端里升级过，或改过 update-check）。
        self.view.group_phitex.set_visible(phitex_available)
        if phitex_available:
            self.refresh_phitex_state()
        if interpreter is None:
            return

        tectonic_active = (interpreter == 'tectonic')
        phitex_active = (interpreter == 'phitex')
        if tectonic_active:
            self.view.set_interpreter_note(self.view.tectonic_note)
        elif phitex_active:
            self.view.set_interpreter_note(self.view.phitex_note)
        else:
            self.view.set_interpreter_note('')
        self.view.option_phitex_live_build.set_visible(phitex_active)
        self.view.option_phitex_shadow_synctex.set_visible(phitex_active)
        self.view.option_phitex_session_retention.set_visible(phitex_active)
        self.view.option_phitex_engine.set_visible(phitex_active)
        self._update_session_retention_sensitivity(phitex_active)
        self.view.option_system_commands.set_visible(not tectonic_active)
        # latexmk 路线与其输出链对两个自带编排的引擎都没有意义：tectonic
        # 走自己的构建图，phitex 一次调用即跑到不动点（BibTeX/biber/makeindex
        # 在进程内）。构建时 builder 也按引擎分支跳过 latexmk，与此处的
        # 隐藏一致，不会出现在开关开着但实际没生效的错觉。
        hide_latexmk = tectonic_active or phitex_active
        self.view.option_use_latexmk.set_visible(not hide_latexmk)
        # tectonic 不参与 latexmk 路线；latexmk 不可用时同样隐藏
        self.view.option_output_chain.set_visible(
            self.latexmk_available and not hide_latexmk)

        # PhiTeX live 接管态：四行（auto_build/延迟/cleanup/报错弹窗）的显示
        # 值、置灰与原因统一交给 _sync_auto_build_rows——它同时覆盖非接管时
        # auto_build 主开关关闭的置灰路径（隐藏会让人以为设置丢了，置灰配上
        # 原因能读出"这个引擎接管了它"）。
        self._sync_auto_build_rows(phitex_active)

        # 这几项对 PhiTeX 有效，但只在 watch 启动那一刻读入；改动会结束当前
        # session，下一轮构建按新设置重起（付一次完整构建），见 config_signature。
        # 没有 live session（live_build 关闭）时无 session 可结束，不提示。
        live = (phitex_active and
                self.settings.get_value('preferences', 'phitex_live_build'))
        restart_note = _('Changing this ends the running PhiTeX session; the next build starts a new one with the new setting')
        for row in (self.view.option_enable_synctex, self.view.option_system_commands):
            row.set_tooltip_text(restart_note if live else None)
        self.view.option_texmf_home.set_tooltip_text(restart_note if live else None)

    def _copy_agent_prompt(self, button, text):
        '''复制提示词并就地把按钮图标换成对勾，2 秒后还原。

        就地反馈：不弹 toast。"Copied" 这类瞬时提示会盖住紧接着要看的开关，
        而按钮本身就在鼠标下，换图标既不打断视线也不用等它消失。
        '''
        clipboard = Gdk.Display.get_default().get_clipboard()
        clipboard.set_content(Gdk.ContentProvider.new_for_value(text))
        button.set_icon_name('object-select-symbolic')
        GLib.timeout_add_seconds(2, self._reset_copy_button, button)

    def on_copy_install_prompt_clicked(self, button):
        '''把安装 PhiTeX 的说明复制进剪贴板，交给用户的 AI Agent 执行。'''
        self._copy_agent_prompt(button, install_prompts.phitex())

    def on_typst_prompt_clicked(self, button, tool):
        '''把安装 typst/tinymist 的说明复制给用户的 AI Agent。'''
        prompts = {
            'typst': install_prompts.typst(),
            'tinymist': install_prompts.tinymist(),
        }
        self._copy_agent_prompt(button, prompts[tool])

    def _reset_copy_button(self, button):
        button.set_icon_name('edit-copy-symbolic')
        return False

    # —— TeXWerk 实时协作（用户自装 checkout，NeoSetzer 不下载/安装） ——

    def on_texwerk_text_changed(self, row, pspec, preference_name):
        self.settings.set_value('preferences', preference_name, row.get_text())
        if preference_name == 'texwerk_directory':
            self._schedule_texwerk_probe()

    def on_texwerk_scope_changed(self, row, pspec):
        index = row.get_selected()
        if 0 <= index < len(self.texwerk_scope_values):
            self.settings.set_value(
                'preferences', 'texwerk_share_scope',
                self.texwerk_scope_values[index])

    def on_texwerk_port_changed(self, row, pspec):
        port = int(round(row.get_value()))
        if not 0 <= port <= 65535:
            port = 0
        self.settings.set_value('preferences', 'texwerk_share_port', port)

    def on_texwerk_web_compile_changed(self, row, pspec):
        index = row.get_selected()
        if 0 <= index < len(self.texwerk_web_compile_values):
            self.settings.set_value(
                'preferences', 'texwerk_web_compile',
                self.texwerk_web_compile_values[index])

    def on_texwerk_browse_clicked(self, button):
        dialog = Gtk.FileDialog()
        dialog.set_modal(True)
        dialog.set_title(_('Choose TeXWerk Folder'))
        current = (self.settings.get_value('preferences', 'texwerk_directory') or '').strip()
        initial = current if current and os.path.isdir(os.path.expanduser(current)) else ''
        if initial:
            dialog.set_initial_folder(Gio.File.new_for_path(os.path.expanduser(initial)))
        dialog.select_folder(self.main_window, None, self._on_texwerk_folder_selected)

    def _on_texwerk_folder_selected(self, dialog, result):
        try:
            folder = dialog.select_folder_finish(result)
        except GLib.Error:
            return
        path = folder.get_path() if folder is not None else ''
        if path:
            self.view.option_texwerk_directory.set_text(path)

    def on_texwerk_prompt_clicked(self, button):
        self._copy_agent_prompt(button, install_prompts.texwerk())

    def _schedule_texwerk_probe(self, delay_ms=350):
        if self._texwerk_probe_source is not None:
            GLib.Source.remove(self._texwerk_probe_source)
            self._texwerk_probe_source = None
        self._texwerk_probe_serial += 1
        serial = self._texwerk_probe_serial
        if delay_ms <= 0:
            self._run_texwerk_probe(serial)
        else:
            self._texwerk_probe_source = GLib.timeout_add(
                delay_ms, self._on_texwerk_probe_timeout, serial)

    def _on_texwerk_probe_timeout(self, serial):
        self._texwerk_probe_source = None
        self._run_texwerk_probe(serial)
        return False

    def _run_texwerk_probe(self, serial):
        directory = self.view.option_texwerk_directory.get_text()
        node_path = self.settings.get_value('preferences', 'texwerk_node_path') or ''

        def worker():
            info = texwerk_server.probe_texwerk(directory, node_path)
            GLib.idle_add(self._apply_texwerk_probe, serial, info)

        threading.Thread(target=worker, daemon=True).start()

    def _apply_texwerk_probe(self, serial, info):
        if serial != self._texwerk_probe_serial:
            return False
        ok = bool(info.get('ok'))
        self.view.texwerk_status_icon.set_from_icon_name(
            'object-select-symbolic' if ok else 'action-unavailable-symbolic')
        if ok:
            tooltip = _('Ready: TeXWerk checkout and Node.js found')
            if info.get('node_version'):
                tooltip += ' ({})'.format(info['node_version'])
        else:
            reasons = {
                'empty': _('Choose the folder where you cloned and built TeXWerk'),
                'not_directory': _('Folder not found'),
                'package': _('This does not look like a TeXWerk checkout'),
                'server_entry': _('TeXWerk server entry (src/server/main.ts) is missing'),
                'client_build': _('TeXWerk web client is not built yet (run its build step, not npm run serve)'),
                'dependencies': _('TeXWerk npm dependencies are not installed yet'),
                'bwrap_missing': _('bubblewrap (bwrap) is required to isolate the shared project directory'),
                'node_missing': _('Node.js >= 22.18 was not found'),
                'node_broken': _('The Node.js executable could not run'),
                'node_too_old': _('Node.js 22.18 or newer is required'),
            }
            tooltip = reasons.get(info.get('reason'), _('TeXWerk is not ready yet'))
        self.view.option_texwerk_directory.set_tooltip_text(tooltip)
        self.view.texwerk_install_row.set_visible(not ok)
        self.view.texwerk_install_row.set_subtitle(tooltip)
        return False

    # —— PhiTeX 版本与更新 ——
    #
    # 三条控制命令都是子进程（实测约 4 ms），升级要下载所以慢且必须后台跑。
    # 版本与开关状态在后台读、idle 回主线程回填，避免打开偏好时卡住。

    def refresh_phitex_state(self):
        # 用户可能在应用外装了/升级了 PhiTeX：重新探测能力，别让旧缓存
        # 把 Diff 档位锁在不可用状态。
        phitex_session.PhitexSession.reset_capabilities_cache()
        threading.Thread(target=self._read_phitex_state, daemon=True).start()

    def _read_phitex_state(self):
        version = phitex_session.PhitexSession.installed_version()
        update_check = phitex_session.PhitexSession.update_check_enabled()
        GLib.idle_add(self._apply_phitex_state, version, update_check)

    def _apply_phitex_state(self, version, update_check):
        if version is None:
            self.view.phitex_version_row.set_subtitle(_('Not found'))
            self.view.phitex_upgrade_row.set_sensitive(False)
            self.view.phitex_update_check_switch.set_sensitive(False)
            return False
        self.view.phitex_version_row.set_subtitle(version)
        # 回填前先断开：set_active 会触发 notify::active，回调会去写配置文件。
        self.view.phitex_update_check_switch.handler_block_by_func(
            self.on_phitex_update_check_toggled)
        self.view.phitex_update_check_switch.set_active(update_check)
        self.view.phitex_update_check_switch.handler_unblock_by_func(
            self.on_phitex_update_check_toggled)
        self.view.phitex_upgrade_row.set_sensitive(True)
        self.view.phitex_update_check_switch.set_sensitive(True)
        return False

    def on_phitex_update_check_toggled(self, switch, pspec):
        '''把开关状态写进 PhiTeX 的用户级配置。

        走 PhiTeX 自己的 `phitex config` 而不是改它的 toml：键写法、注释保留、
        项目级覆盖的优先级都是它的职责，我们重复实现就是未来的漂移点。
        默认不开（`refresh_phitex_state` 只读不写），这一写只发生在用户点击时。
        '''
        enabled = switch.get_active()
        def apply():
            ok = phitex_session.PhitexSession.set_update_check(enabled)
            if not ok:
                GLib.idle_add(self._show_toast,
                              _('Could not change PhiTeX’s update check setting'))
        threading.Thread(target=apply, daemon=True).start()

    def on_phitex_upgrade_clicked(self, button):
        '''确认后让 PhiTeX 自己升级，成功后结束所有常驻 session。

        必须显式 `-y`：非终端环境下（我们这里 stdout 是管道）`phitex upgrade`
        什么都不问、也什么都不装，界面上会看起来成功而二进制纹丝不动。
        下载、SHA256 校验和替换自身都由 PhiTeX 完成，NeoSetzer 只触发它——
        这与"应用不下载/不执行远程脚本"的立场一致：联网的是用户自己装的二进制。
        '''
        dialog = Adw.AlertDialog(
            heading=_('Upgrade PhiTeX?'),
            body=_('PhiTeX will download its latest release, verify it and replace its own binary. NeoSetzer does not download anything. Running sessions are ended so the next build uses the new version.'))
        dialog.add_response('cancel', _('Cancel'))
        dialog.add_response('upgrade', _('Upgrade'))
        dialog.set_response_appearance('upgrade', Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response('cancel')
        dialog.set_close_response('cancel')
        # 父窗口取偏好对话框而非主窗口：后者此时被设置窗口盖住，确认框会
        # 出现在它背后。libadwaita 1.5+ 支持 dialog 以 dialog 为父。
        parent = getattr(self.preferences, 'view', None) or self.main_window
        dialog.choose(parent, None, self._on_upgrade_confirmed)

    def _on_upgrade_confirmed(self, dialog, result):
        if dialog.choose_finish(result) != 'upgrade':
            return
        self.view.phitex_upgrade_row.set_sensitive(False)
        threading.Thread(target=self._run_upgrade, daemon=True).start()

    def _run_upgrade(self):
        returncode, stdout = phitex_session.PhitexSession.upgrade()
        output = (stdout or '').strip()
        if returncode == 0:
            # 升级可能刚好跨过 compare 最低版本（或装上后能力探测曾缓存
            # False）：清掉缓存，Diff 档位不用重启就能出现。
            phitex_session.PhitexSession.reset_capabilities_cache()
            GLib.idle_add(self._end_phitex_sessions)
            message = (_('PhiTeX upgraded: {message}').format(message=output.splitlines()[0])
                       if output.splitlines() else _('PhiTeX upgraded'))
        elif returncode is None:
            message = _('PhiTeX could not be upgraded: the command did not run')
        else:
            message = _('PhiTeX could not be upgraded: {message}').format(
                message=output.splitlines()[-1] if output.splitlines() else str(returncode))
        GLib.idle_add(self._show_toast, message)
        GLib.idle_add(self.refresh_phitex_state)

    def _end_phitex_sessions(self):
        '''升级后结束所有文档的常驻 watch，否则新版本要等重启才生效。

        session 进程是升级前的二进制，还在跑就仍在用旧引擎；下一次构建会按
        新配置重新 start。stop 是子进程调用，放后台线程避免批量关 session
        时卡主循环。
        '''
        self.view.group_phitex.set_description(self.view.phitex_restart_note)
        workspace = ServiceLocator.get_workspace()
        builders = []
        for document in workspace.open_documents:
            build_system = getattr(document, 'build_system', None)
            if build_system is None:
                continue
            builder = build_system.builders.get('build_latex')
            if builder is not None and builder.phitex_session is not None:
                builders.append(builder)
        for builder in builders:
            threading.Thread(target=builder.stop_phitex_session, daemon=True).start()
        return False

    def _show_toast(self, text, timeout=4):
        '''在偏好对话框内弹 toast，而不是主窗口。

        升级、写配置都发生在设置窗口里，用户的眼睛也在这里。发到主窗口就是
        错位的：设置窗口盖在主窗口之上，toast 会凭空出现在它背后，用户既
        看不到也点不到。Adw.PreferencesDialog 自带 add_toast（libadwaita
        1.5+），不需要我们自己包一层 ToastOverlay。
        '''
        # toast 标题按 Pango markup 解析，见 gtk-pitfalls §4.8。
        toast = Adw.Toast.new(escape_markup(text))
        toast.set_timeout(timeout)
        preferences_view = getattr(self.preferences, 'view', None)
        if preferences_view is not None and hasattr(preferences_view, 'add_toast'):
            preferences_view.add_toast(toast)
        elif hasattr(self.main_window, 'toast_overlay'):
            self.main_window.toast_overlay.add_toast(toast)
        return False


class PageBuildSystemView(Adw.PreferencesPage):

    @staticmethod
    def _create_icon_button(icon_name, label):
        button = Gtk.Button()
        button.set_icon_name(icon_name)
        button.set_valign(Gtk.Align.CENTER)
        button.set_tooltip_text(label)
        button.update_property([Gtk.AccessibleProperty.LABEL], [label])
        return button

    @staticmethod
    def _autoshow_model():
        '''两条构建路径共用的四档日志弹窗阈值文案。'''
        model = Gtk.StringList()
        for label in [_('Only when errors occur'),
                      _('On errors and warnings'),
                      _('On errors, warnings and badboxes'),
                      _('Never')]:
            model.append(label)
        return model

    def _create_install_button(self, label, uri):
        '''与 PhiTeX「Upgrade」同款的普通按钮；点击用系统默认方式打开链接。'''
        button = Gtk.Button(label=label)
        button.set_valign(Gtk.Align.CENTER)
        button.connect('clicked', self.on_install_button_clicked, uri)
        return button

    def on_install_button_clicked(self, button, uri):
        Gtk.show_uri(button.get_root(), uri, Gdk.CURRENT_TIME)

    def set_interpreter_note(self, text):
        '''组级说明用 PreferencesGroup 的 description。

        裸 Gtk.Label 加进组会被当成列表行、套上卡片背景；description 是
        libadwaita 给组级说明留的槽位（dim 小字、不占卡片），项目里其它
        页也一律这么写。
        '''
        self.group_interpreter.set_description(text)

    def __init__(self):
        Adw.PreferencesPage.__init__(self)
        scale_adw_clamps(self)
        # 顶层分类页签使用短标题，避免默认宽度下与其他页签互相挤压；
        # 完整名称仍保留在文档属性、菜单及构建相关操作中。
        self.set_title(_('Build'))
        self.set_icon_name('system-run-symbolic')

        self.group_interpreter = Adw.PreferencesGroup()
        self.group_interpreter.set_title(_('LaTeX Interpreter'))
        self.add(self.group_interpreter)

        # 引擎说明走组的 description，而不是往组里塞裸 Gtk.Label：后者会被
        # 当成列表行、套上卡片背景，一段话看起来像设置项。
        # 判据与「LaTeX 解释器缺失」弹窗共用 sandbox.is_flatpak()：只认
        # FLATPAK_ID / /.flatpak-info，不依赖 Xdp 这个可选 typelib。
        if sandbox.is_flatpak():
            # 分支号必须与仓库根 manifest 的 add-extensions version 一致
            # （org.gnome.Platform//51 的底座是 freedesktop-sdk 26.08）。漏写
            # 分支时 flatpak 会自己挑一个，挑错就是「装了 4 GB 扩展还报找不到
            # 解释器」；写成别的大版本则连挂载都失败。test_app_identity.py 有
            # 断言把这段文案与 manifest 钉在一起，改一边必须改另一边。
            self.no_interpreter_note = _('''No LaTeX interpreter found. To install interpreters in Flatpak, open a terminal and run the following command:
flatpak install org.freedesktop.Sdk.Extension.texlive//26.08

Projects outside Documents, Downloads or Desktop: open them with Main Menu ▸ Open a Folder… so the sandbox can access the whole project tree.''')
        else:
            self.no_interpreter_note = install_guide.missing_latex_note()
        self.tectonic_note = _('Please note: the Tectonic backend uses only the V1 command-line interface. Tectonic.toml configuration files are ignored. For custom build configuration, switch to another interpreter (see the <a href="https://tectonic-typesetting.github.io/tectonic/">Tectonic documentation</a>).')
        # 组级说明只留两条用户决策需要的事实（fixpoint → latexmk 选项不适用；
        # LuaLaTeX 不支持）。"session 之外编辑不再即时"属运行时观感，四句段落
        # 做说明文字超出 HIG 对描述长度的预期，删。
        self.phitex_note = _('PhiTeX builds once to a fixpoint (BibTeX, biber and makeindex included), so the latexmk options below do not apply. Its PDF is byte-identical to pdfLaTeX’s, but LuaLaTeX is not supported yet. By default PhiTeX picks the engine from the document; the Engine option below overrides that.')

        self.option_latex_interpreter = Adw.ComboRow()
        self.option_latex_interpreter.set_title(_('Interpreter'))
        self.group_interpreter.add(self.option_latex_interpreter)

        # 未检测到 phitex 时才出现（由 update_engine_specific_visibility 控制）：
        # 提供一段可复制给 AI Agent 的安装提示词，而不是让 NeoSetzer 自己去
        # 下载执行远程脚本。
        self.install_phitex_row = Adw.ActionRow()
        self.install_phitex_row.set_title(_('Install PhiTeX'))
        self.install_phitex_row.set_subtitle(_('Not found on this machine. Copy the instructions and hand them to an AI agent, or open the project page to install it yourself.'))
        self.copy_phitex_prompt_button = Gtk.Button()
        self.copy_phitex_prompt_button.set_icon_name('edit-copy-symbolic')
        self.copy_phitex_prompt_button.set_valign(Gtk.Align.CENTER)
        self.copy_phitex_prompt_button.set_tooltip_text(_('Copy the installation instructions to the clipboard'))
        # 此按钮是行的 activatable widget，读屏对该行的朗读名依赖它（§4.3）。
        self.copy_phitex_prompt_button.update_property(
            [Gtk.AccessibleProperty.LABEL],
            [_('Copy the installation instructions to the clipboard')])
        self.install_phitex_row.add_suffix(self.copy_phitex_prompt_button)
        self.install_phitex_row.set_activatable_widget(self.copy_phitex_prompt_button)
        # 手动安装入口：打开项目页自己下载，与提示词路径二选一。
        self.phitex_website_button = self._create_install_button(
            _('Get PhiTeX'), 'https://github.com/accl-kaust/PhiTeX')
        self.install_phitex_row.add_suffix(self.phitex_website_button)
        # 同上：检测结果回来之前先藏起来。
        self.install_phitex_row.set_visible(False)
        self.group_interpreter.add(self.install_phitex_row)

        # PhiTeX 自身的版本与更新入口。只在检测到时整组出现，见
        # _apply_interpreter_results。版本读本地 `phitex --version`，零网络。
        # 三条行为行（live/shadow/retention）也归本组：组显隐 = 装了，
        # 行显隐 = 被选为解释器，双层条件由 update_engine_specific_visibility 驱动。
        group_phitex = Adw.PreferencesGroup()
        group_phitex.set_title(_('PhiTeX'))
        group_phitex.set_visible(False)
        self.group_phitex = group_phitex
        # 位置在常用组之后：add 调用推迟到 Build Log 组创建处，版本/升级
        # 与行为开关不是日常项，不该把 Options/Auto Build 顶下去。

        self.phitex_version_row = Adw.ActionRow()
        self.phitex_version_row.set_title(_('Version'))
        group_phitex.add(self.phitex_version_row)

        # 底层引擎：auto 不传 --engine，保留 PhiTeX 自判（fontspec 等包、
        # % !TEX program 注释、phitex.toml）；显式值以 --engine 强制覆盖。
        self.option_phitex_engine = Adw.ComboRow()
        self.option_phitex_engine.set_title(_('Engine'))
        self.option_phitex_engine.set_subtitle(_('Automatic follows the document: its packages (fontspec, unicode-math, polyglossia), a % !TEX program comment, or phitex.toml. Choosing an engine here overrides those.'))
        cap_row_subtitle_width(self.option_phitex_engine)
        engine_model = Gtk.StringList()
        for label in [_('Automatic (from document)'), 'PDFLaTeX', 'XeLaTeX']:
            engine_model.append(label)
        self.option_phitex_engine.set_model(engine_model)
        self.option_phitex_engine.set_visible(False)
        group_phitex.add(self.option_phitex_engine)

        self.option_phitex_live_build = Adw.SwitchRow()
        self.option_phitex_live_build.set_title(_('Keep a PhiTeX Session Running'))
        self.option_phitex_live_build.set_subtitle(_('Rebuild only what the edit affects by reusing one running PhiTeX process per document. Turning this off re-starts PhiTeX for every build, which recompiles the whole document each time.'))
        # 仅对 PhiTeX 有意义，初值隐藏，由 update_engine_specific_visibility
        # 在检测结果回来后按需显示（与 option_use_latexmk 的处理一致）。
        self.option_phitex_live_build.set_visible(False)
        group_phitex.add(self.option_phitex_live_build)

        # 影子 synctex：phitex 呈现 + 原生引擎后台精确定位。仅对 PhiTeX
        # 有意义，初值隐藏，与 option_phitex_live_build 同条件显示。
        self.option_phitex_shadow_synctex = Adw.SwitchRow()
        # 行标题统一 sentence case（旧串 "…in Background" 大小写不齐）。
        self.option_phitex_shadow_synctex.set_title(_('Precise SyncTeX in the Background'))
        self.option_phitex_shadow_synctex.set_subtitle(_('Only when the PhiTeX session is off: rebuild SyncTeX with the native TeX engine in the background for accurate PDF-selection mapping. Jumping uses PhiTeX\'s own source map while the session runs.'))
        self.option_phitex_shadow_synctex.set_visible(False)
        group_phitex.add(self.option_phitex_shadow_synctex)

        # 退出后的 watch 保留策略：留一个活进程是唯一秒开的路径（复用 35 ms，
        # 持久化 graph 重新载入 5 s 起），但大文档的 watch 会常驻内存。
        # 'none' 同时关闭 systemd 独立 scope，让 watch 随应用一起退出。
        self.option_phitex_session_retention = Adw.ComboRow()
        self.option_phitex_session_retention.set_title(_('PhiTeX sessions after quitting'))
        self.option_phitex_session_retention.set_subtitle(_('A running session makes the next build start instantly. A kept session stays in the background until you close the document.'))
        cap_row_subtitle_width(self.option_phitex_session_retention)
        session_retention_model = Gtk.StringList()
        for label in [_('Keep only the preview document'),
                      _('Keep every open document'),
                      _('Stop all sessions')]:
            session_retention_model.append(label)
        self.option_phitex_session_retention.set_model(session_retention_model)
        self.option_phitex_session_retention.set_visible(False)
        group_phitex.add(self.option_phitex_session_retention)

        self.phitex_update_check_switch = Adw.SwitchRow()
        self.phitex_update_check_switch.set_title(_('Let PhiTeX Check for Updates'))
        self.phitex_update_check_switch.set_subtitle(_('PhiTeX checks at most once a day, on its own, from its own binary. NeoSetzer never downloads or queries anything for it.'))
        group_phitex.add(self.phitex_update_check_switch)

        self.phitex_upgrade_row = Adw.ActionRow()
        self.phitex_upgrade_row.set_title(_('Upgrade to the Latest Release'))
        # "replaces its binary by rename" 是实现细节；用户关心谁下载、谁验证、
        # 应用本身做什么。
        self.phitex_upgrade_row.set_subtitle(_('PhiTeX downloads and verifies its own release. NeoSetzer only runs the command.'))
        self.phitex_upgrade_button = Gtk.Button(label=_('Upgrade'))
        self.phitex_upgrade_button.set_valign(Gtk.Align.CENTER)
        self.phitex_upgrade_row.add_suffix(self.phitex_upgrade_button)
        self.phitex_upgrade_row.set_activatable_widget(self.phitex_upgrade_button)
        group_phitex.add(self.phitex_upgrade_row)

        # 与升级并列的浏览入口：升级由 PhiTeX 自己做，这一行只把用户带到
        # GitHub，看每个版本的发行说明或手动下载安装包。
        self.phitex_releases_row = Adw.ActionRow()
        self.phitex_releases_row.set_title(_('Release Notes and Downloads'))
        self.phitex_releases_row.set_subtitle(_('Read what changed in each version, or download an installer yourself'))
        self.phitex_releases_button = self._create_install_button(
            _('Open Releases Page'), 'https://github.com/accl-kaust/PhiTeX/releases')
        self.phitex_releases_row.add_suffix(self.phitex_releases_button)
        self.phitex_releases_row.set_activatable_widget(self.phitex_releases_button)
        group_phitex.add(self.phitex_releases_row)

        self.phitex_restart_note = _('Running PhiTeX sessions are ended after an upgrade, so the next build starts on the new version')

        # 初值隐藏：探测到 typst/tinymist、有 Typst 自定义配置、或开着
        # .typ 文档时才显示，见 _update_typst_group_visibility（与 group_phitex 同模式）。
        group_typst = Adw.PreferencesGroup()
        group_typst.set_title(_('Typst'))
        group_typst.set_description(_(
            'No configuration is needed when typst and tinymist are on PATH. '
            'Leave an executable field empty to find it automatically.'))
        group_typst.set_visible(False)
        self.group_typst = group_typst

        self.option_typst_executable = Adw.EntryRow()
        self.option_typst_executable.set_title(_('Typst executable'))
        self.option_typst_executable.set_tooltip_text(
            _('Leave empty to search PATH for typst'))
        group_typst.add(self.option_typst_executable)

        self.typst_status_icon = Gtk.Image()
        self.typst_status_icon.set_from_icon_name('content-loading-symbolic')
        self.typst_status_icon.set_valign(Gtk.Align.CENTER)
        self.option_typst_executable.add_suffix(self.typst_status_icon)

        self.typst_clear_button = self._create_icon_button(
            'edit-clear-symbolic', _('Clear Custom Path and Search PATH'))
        self.option_typst_executable.add_suffix(self.typst_clear_button)

        self.typst_browse_button = self._create_icon_button(
            'document-open-symbolic', _('Choose Executable'))
        self.option_typst_executable.add_suffix(self.typst_browse_button)

        self.typst_install_row = Adw.ActionRow()
        self.typst_install_row.set_title(_('Typst Not Found'))
        self.typst_install_row.set_subtitle(
            _('Install it, choose its executable, or add its directory to PATH'))
        self.typst_prompt_button = self._create_icon_button(
            'edit-copy-symbolic', _('Copy the installation instructions to the clipboard'))
        self.typst_install_row.add_suffix(self.typst_prompt_button)
        self.typst_install_link = self._create_install_button(
            _('Get Typst'), 'https://github.com/typst/typst/releases')
        self.typst_install_row.add_suffix(self.typst_install_link)
        self.typst_install_row.set_activatable_widget(self.typst_install_link)
        self.typst_install_row.set_visible(False)
        group_typst.add(self.typst_install_row)

        self.option_enable_typst_lsp = Adw.SwitchRow()
        self.option_enable_typst_lsp.set_title(_('Use Tinymist Language Server'))
        self.option_enable_typst_lsp.set_subtitle(_(
            'Adds completion, hover, go-to-definition, live diagnostics and live preview for Typst documents'))
        group_typst.add(self.option_enable_typst_lsp)

        self.tinymist_install_row = Adw.ActionRow()
        self.tinymist_install_row.set_title(_('Tinymist Not Found'))
        self.tinymist_install_row.set_subtitle(
            _('Typst builds still work without Tinymist. Install it for language features and live preview.'))
        self.tinymist_prompt_button = self._create_icon_button(
            'edit-copy-symbolic', _('Copy the installation instructions to the clipboard'))
        self.tinymist_install_row.add_suffix(self.tinymist_prompt_button)
        self.tinymist_install_link = self._create_install_button(
            _('Get Tinymist'), 'https://github.com/Myriad-Dreamin/tinymist')
        self.tinymist_install_row.add_suffix(self.tinymist_install_link)
        self.tinymist_install_row.set_activatable_widget(self.tinymist_install_link)
        self.tinymist_install_row.set_visible(False)
        group_typst.add(self.tinymist_install_row)

        self.typst_advanced = Adw.ExpanderRow()
        self.typst_advanced.set_title(_('Advanced Typst Options'))
        self.typst_advanced.set_subtitle(
            _('Additional compile arguments, font directories and Tinymist path'))
        group_typst.add(self.typst_advanced)

        self.option_tinymist_executable = Adw.EntryRow()
        self.option_tinymist_executable.set_title(_('Tinymist executable'))
        self.option_tinymist_executable.set_tooltip_text(
            _('Leave empty to search PATH for tinymist. Changes apply to newly started language server sessions.'))
        # —— TeXWerk 协作：独立于编译工具链，但同属外部服务配置 ——
        group_texwerk = Adw.PreferencesGroup()
        group_texwerk.set_title(_('TeXWerk Live Collaboration'))
        group_texwerk.set_description(_(
            'Share your current project folder for real-time browser editing via TeXWerk. '
            'Your folder stays in place. Install TeXWerk yourself; NeoSetzer only starts it.'))
        group_texwerk.set_visible(True)
        self.group_texwerk = group_texwerk

        self.option_texwerk_directory = Adw.EntryRow()
        self.option_texwerk_directory.set_title(_('TeXWerk Checkout Folder'))
        self.option_texwerk_directory.set_tooltip_text(
            _('Folder containing the built TeXWerk source tree'))
        group_texwerk.add(self.option_texwerk_directory)

        self.texwerk_status_icon = Gtk.Image()
        self.texwerk_status_icon.set_from_icon_name('content-loading-symbolic')
        self.texwerk_status_icon.set_valign(Gtk.Align.CENTER)
        self.option_texwerk_directory.add_suffix(self.texwerk_status_icon)

        self.texwerk_browse_button = self._create_icon_button(
            'document-open-symbolic', _('Choose TeXWerk Folder'))
        self.option_texwerk_directory.add_suffix(self.texwerk_browse_button)

        self.texwerk_install_row = Adw.ActionRow()
        self.texwerk_install_row.set_title(_('TeXWerk Not Ready'))
        self.texwerk_install_row.set_subtitle(
            _('Point to a built checkout, or install it with your AI Agent'))
        self.texwerk_prompt_button = self._create_icon_button(
            'edit-copy-symbolic', _('Copy the installation prompt for your AI Agent'))
        self.texwerk_install_row.add_suffix(self.texwerk_prompt_button)
        self.texwerk_install_link = self._create_install_button(
            _('Get TeXWerk'), texwerk_server.TEXWERK_URL)
        self.texwerk_install_row.add_suffix(self.texwerk_install_link)
        self.texwerk_install_row.set_activatable_widget(self.texwerk_install_link)
        group_texwerk.add(self.texwerk_install_row)

        self.option_texwerk_user_name = Adw.EntryRow()
        self.option_texwerk_user_name.set_title(_('Collaboration Display Name'))
        self.option_texwerk_user_name.set_tooltip_text(
            _('Name shown next to your cursor in TeXWerk. Leave empty to use your account name.'))
        group_texwerk.add(self.option_texwerk_user_name)

        self.option_texwerk_share_scope = Adw.ComboRow()
        self.option_texwerk_share_scope.set_title(_('Share Link Reachability'))
        self.option_texwerk_share_scope.set_subtitle(
            _('Anyone with the link can edit without a password. LAN for Wi-Fi/Ethernet sharing.'))
        scope_model = Gtk.StringList()
        scope_model.append(_('LAN / Same Network (local-only if no LAN IP is found)'))
        scope_model.append(_('Tailscale Network (falls back to LAN if Tailscale is unavailable)'))
        scope_model.append(_('This Computer Only (127.0.0.1)'))
        self.option_texwerk_share_scope.set_model(scope_model)
        group_texwerk.add(self.option_texwerk_share_scope)

        self.option_texwerk_share_port = Adw.SpinRow()
        self.option_texwerk_share_port.set_title(_('Fixed Share Port'))
        self.option_texwerk_share_port.set_subtitle(
            _('0 = auto (starts at 5810); set 1024-65535 so bookmarks never break. Applies next start.'))
        port_adjustment = Gtk.Adjustment(
            value=0, lower=0, upper=65535, step_increment=1, page_increment=10)
        self.option_texwerk_share_port.set_adjustment(port_adjustment)
        self.option_texwerk_share_port.set_digits(0)
        self.option_texwerk_share_port.set_numeric(True)
        group_texwerk.add(self.option_texwerk_share_port)

        self.option_texwerk_web_compile = Adw.ComboRow()
        self.option_texwerk_web_compile.set_title(_('Web Compile Requests (Fork)'))
        self.option_texwerk_web_compile.set_subtitle(
            _('Only NeoSetzer on this computer compiles; choose how browser compile clicks are handled'))
        wc_model = Gtk.StringList()
        wc_model.append(_('Auto: NeoSetzer Compiles on Request'))
        wc_model.append(_('Ask Me Before Compiling'))
        wc_model.append(_('Disabled: Host NeoSetzer Only'))
        self.option_texwerk_web_compile.set_model(wc_model)
        group_texwerk.add(self.option_texwerk_web_compile)

        self.option_show_collab_share_button = Adw.SwitchRow()
        self.option_show_collab_share_button.set_title(
            _('Show Share Button in Header Bar'))
        self.option_show_collab_share_button.set_subtitle(
            _('Add a share shortcut to the main title bar; sharing is always available from the main menu'))
        group_texwerk.add(self.option_show_collab_share_button)

        self.typst_advanced.add_row(self.option_tinymist_executable)

        self.tinymist_status_icon = Gtk.Image()
        self.tinymist_status_icon.set_from_icon_name('content-loading-symbolic')
        self.tinymist_status_icon.set_valign(Gtk.Align.CENTER)
        self.option_tinymist_executable.add_suffix(self.tinymist_status_icon)

        self.tinymist_clear_button = self._create_icon_button(
            'edit-clear-symbolic', _('Clear Custom Path and Search PATH'))
        self.option_tinymist_executable.add_suffix(self.tinymist_clear_button)

        self.tinymist_browse_button = self._create_icon_button(
            'document-open-symbolic', _('Choose Executable'))
        self.option_tinymist_executable.add_suffix(self.tinymist_browse_button)

        self.option_typst_arguments = Adw.EntryRow()
        self.option_typst_arguments.set_title(_('Additional compile arguments'))
        self.option_typst_arguments.set_tooltip_text(
            _('Shell-style arguments appended to typst compile, for example: --input stage=final'))
        self.typst_advanced.add_row(self.option_typst_arguments)

        self.option_typst_font_paths = Adw.EntryRow()
        self.option_typst_font_paths.set_title(_('Font directories'))
        self.option_typst_font_paths.set_tooltip_text(
            _('Directories to search for fonts, separated by the system path separator. Use the folder button to add one.'))
        self.typst_advanced.add_row(self.option_typst_font_paths)

        self.typst_font_clear_button = self._create_icon_button(
            'edit-clear-symbolic', _('Clear Font Directories'))
        self.option_typst_font_paths.add_suffix(self.typst_font_clear_button)

        self.typst_add_font_button = self._create_icon_button(
            'folder-open-symbolic', _('Add Font Directory'))
        self.option_typst_font_paths.add_suffix(self.typst_add_font_button)

        group_options = Adw.PreferencesGroup()
        group_options.set_title(_('Options'))
        self.add(group_options)

        self.option_cleanup_build_files = Adw.SwitchRow()
        # 整句做标题会换行、破坏行高一致；标题用动宾短语，文件清单下沉副标题。
        self.option_cleanup_build_files.set_title(_('Remove Helper Files After Building'))
        self.option_cleanup_build_files.set_subtitle(_(
            'The .log, .dvi and similar helper files are deleted once the PDF is built'))
        group_options.add(self.option_cleanup_build_files)

        self.option_use_latexmk = Adw.SwitchRow()
        self.option_use_latexmk.set_title(_('Use latexmk'))
        group_options.add(self.option_use_latexmk)

        # 输出链（上游 issue #223）：仅 latexmk 路线可切换。'pdfps' 让 latexmk
        # 编排 latex → dvips → ps2pdf，PSTricks/psfrag 等只在 PostScript 阶段
        # 生效的宏包才能工作；最终产物仍是 PDF，预览不受影响。
        self.option_output_chain = Adw.ComboRow()
        self.option_output_chain.set_title(_('Output chain'))
        # 副标题只描述选中第二档才发生的事，选 "Direct PDF" 时读起来是错位的；
        # 改为两档通用的适用条件，链路细节已在第二档选项标签里。
        self.option_output_chain.set_subtitle(_('Needed by PSTricks and psfrag; the interpreter choice is bypassed on this route'))
        cap_row_subtitle_width(self.option_output_chain)
        output_chain_model = Gtk.StringList()
        for label in [_('Direct PDF'),
                      _('PDF via PostScript (DVI → dvips → ps2pdf)')]:
            output_chain_model.append(label)
        self.option_output_chain.set_model(output_chain_model)
        group_options.add(self.option_output_chain)

        self.option_enable_synctex = Adw.SwitchRow()
        self.option_enable_synctex.set_title(_('Generate SyncTeX for Preview Sync'))
        self.option_enable_synctex.set_subtitle(_('Enables forward/reverse sync between editor and PDF preview. Disabling makes builds slightly faster.'))
        group_options.add(self.option_enable_synctex)

        self.option_build_timer = Adw.ComboRow()
        self.option_build_timer.set_title(_('Elapsed-time counter on the build button'))
        # 旧副标题解释"为什么 auto 存在"（开发者理由），却没说明默认档 auto
        # 的语义；改为描述 auto 实际做什么。
        self.option_build_timer.set_subtitle(_('Shown automatically for slower interpreters; hidden with PhiTeX live builds'))
        cap_row_subtitle_width(self.option_build_timer)
        build_timer_model = Gtk.StringList()
        for label in [_('Show once the build passes a second'),
                      _('Always show'),
                      _('Never show')]:
            build_timer_model.append(label)
        self.option_build_timer.set_model(build_timer_model)
        group_options.add(self.option_build_timer)

        group_auto_build = Adw.PreferencesGroup()
        group_auto_build.set_title(_('Auto Build'))
        self.add(group_auto_build)

        self.option_auto_build = Adw.SwitchRow()
        self.option_auto_build.set_title(_('Automatically Build and Save After Changes'))
        self.option_auto_build.set_subtitle(_('When you stop typing, the document is saved and rebuilt after a short delay'))
        group_auto_build.add(self.option_auto_build)

        self.option_auto_build_delay = Adw.SpinRow()
        self.option_auto_build_delay.set_title(_('Delay (seconds)'))
        self.option_auto_build_delay.set_digits(1)
        self.option_auto_build_delay.set_subtitle(_('Shorter delays update the preview faster but use more CPU while typing'))
        adjustment_auto_build = Gtk.Adjustment(value=2, lower=0.5, upper=30, step_increment=0.5)
        self.option_auto_build_delay.set_adjustment(adjustment_auto_build)
        group_auto_build.add(self.option_auto_build_delay)

        # 两条构建路径各有一个独立的四档下拉，互不覆盖：
        #   手动构建（F5/F6）——默认 errors_warnings；
        #   自动构建（打字停顿触发）——默认 errors_warnings，只露摘要条，
        #   不抢焦点；成功构建后自动消失。
        # 旧版是「手动阈值下拉 + 自动构建是否跟随的开关」，两层语义嵌套，
        # 读起来像重复；同构的两行让每个下拉只负责一条路径。
        group_build_log = Adw.PreferencesGroup()
        group_build_log.set_title(_('Build Log Pop-Ups'))
        self.add(group_build_log)

        # 引擎管理类分组（PhiTeX / Typst）沉到常用设置之后：解释器选择仍在
        # 最顶，但版本升级、工具链路径属低频操作，不该把 Options/Auto Build
        # 顶出首屏。两组自身的显隐条件不变。
        self.add(group_phitex)
        self.add(group_typst)
        self.add(group_texwerk)

        self.option_autoshow_build_log = Adw.ComboRow()
        self.option_autoshow_build_log.set_title(_('Show build log after manual builds'))
        self.option_autoshow_build_log.set_model(self._autoshow_model())
        group_build_log.add(self.option_autoshow_build_log)

        self.option_auto_build_autoshow_log = Adw.ComboRow()
        self.option_auto_build_autoshow_log.set_title(_('Show build log during auto-build'))
        self.option_auto_build_autoshow_log.set_model(self._autoshow_model())
        group_build_log.add(self.option_auto_build_autoshow_log)

        group_shell_escape = Adw.PreferencesGroup()
        group_shell_escape.set_title(_('Embedded System Commands'))
        self.add(group_shell_escape)

        # 警示说明用「警告图标 + 左对齐警告色文字」的行内说明，不用 Adw.Banner：
        # Banner 在本组里渲染成整幅灰底粗体居中文字，既没有警告图标、也不染警告色，
        # 辨识度反而不如内联说明（用户反馈观感倒退，已回退）。
        shell_warning_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=UIZoomManager.scale_px(6))
        shell_warning_box.set_margin_start(UIZoomManager.scale_px(12))
        shell_warning_box.set_margin_end(UIZoomManager.scale_px(12))
        shell_warning_box.set_margin_top(UIZoomManager.scale_px(12))
        shell_warning_box.set_margin_bottom(UIZoomManager.scale_px(4))
        shell_warning_icon = Gtk.Image.new_from_icon_name('dialog-warning-symbolic')
        shell_warning_icon.set_valign(Gtk.Align.START)
        # 2px：图标盒顶与多行 wrap 文字首行顶的视觉对齐（图标盒比字体 em 高，
        # §2.2 光学例外）。
        shell_warning_icon.set_margin_top(UIZoomManager.scale_px(2))
        shell_warning_icon.add_css_class('warning')
        shell_warning_label = Gtk.Label()
        shell_warning_label.set_wrap(True)
        shell_warning_label.set_text(_('Warning: enable this only if you have to. It can cause security problems when building files from untrusted sources.'))
        shell_warning_label.set_xalign(0)
        shell_warning_label.add_css_class('warning')
        shell_warning_box.append(shell_warning_icon)
        shell_warning_box.append(shell_warning_label)
        group_shell_escape.add(shell_warning_box)

        self.option_system_commands = Adw.ComboRow()
        self.option_system_commands.set_title(_('System commands'))
        shell_model = Gtk.StringList()
        for label in [_('Disable') + ' (' + _('recommended') + ')',
                      _('Enable restricted \\write18{SHELL COMMAND}'),
                      _('Fully enable \\write18{SHELL COMMAND}')]:
            shell_model.append(label)
        self.option_system_commands.set_model(shell_model)
        group_shell_escape.add(self.option_system_commands)

        # —— 个人 TeX 树（上游 issue #182）——
        group_texmf = Adw.PreferencesGroup()
        group_texmf.set_title(_('Personal TeX Tree'))
        texmf_description = _('Directory with your own packages, classes and bibliography styles (kpathsea TEXMFHOME). Applied to every build; leave empty to use your environment or the TeX Live default (~/texmf).')
        if sandbox.is_flatpak():
            texmf_description += '\n\n' + _('The Flatpak build reads ~/texmf and the standard document folders directly. A custom path outside them needs Flatseal or a flatpak override; the first-run guide has a copyable command.')
        group_texmf.set_description(texmf_description)
        self.add(group_texmf)

        self.option_texmf_home = Adw.EntryRow()
        self.option_texmf_home.set_title(_('TEXMFHOME directory'))
        self.option_texmf_home.set_tooltip_text(_('A leading "~" is expanded to your home folder. Example: ~/.texmf'))
        group_texmf.add(self.option_texmf_home)

        group_project_folders = Adw.PreferencesGroup()
        group_project_folders.set_title(_('Project Folders'))
        group_project_folders.set_description(_(
            'Folders opened with Main Menu ▸ Open a Folder…. They mark where a '
            'project and its build boundaries begin. Removing a folder does not '
            'close its documents or delete files.'))
        self.add(group_project_folders)
        self.group_project_folders = group_project_folders

        self.clear_project_folders_button = Gtk.Button(label=_('Clear All'))
        self.clear_project_folders_button.set_halign(Gtk.Align.END)
        self.clear_project_folders_button.add_css_class('destructive-action')
        group_project_folders.add(self.clear_project_folders_button)

        group_reset = Adw.PreferencesGroup()
        self.add(group_reset)

        self.reset_button = Gtk.Button(label=_('Reset Build Settings'))
        self.reset_button.set_halign(Gtk.Align.END)
        group_reset.add(self.reset_button)
