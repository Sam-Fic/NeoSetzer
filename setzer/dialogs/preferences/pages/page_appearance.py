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
# along with this program, see <http://www.gnu.org/licenses/

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Gtk, Adw, GLib, Gdk, Gio

from setzer.app.ui_zoom import UIZoomManager
import copy
import json
import os
import threading

from setzer.app.service_locator import ServiceLocator
from setzer.ai_fix import agent_runner
from setzer.collab import server as texwerk_server
from setzer.ai_fix.presets import (
    annotation_preset_is_read_only, default_tools, builtin_names)
from setzer.helpers import a11y, animation_prefs, install_guide, install_prompts, sandbox
from setzer.helpers import path as path_helpers
from setzer.helpers.text_input_card import create_text_input_card
from setzer.helpers import system_language
from setzer.helpers.ellipsize import ellipsize_row_subtitle, ellipsize_row_title
from setzer.helpers.split_widths import (
    SIDEBAR_MIN_FRACTION, SIDEBAR_MAX_FRACTION,
    PREVIEW_MIN_FRACTION, PREVIEW_MAX_FRACTION,
)
from setzer.helpers.clamp import (
    create_scaled_preferences_page,
    scale_adw_clamps,
)
from setzer.settings.settings import (
    SETTINGS_FILE_FORMAT, SETTINGS_FILE_VERSION,
)
from setzer.widgets.search_highlight import escape_markup


# theme mode: display name -> stored value -> Adw.ColorScheme
# 注意：模块顶层不允许调用 _()，因为 gettext.install 尚未执行；
# 翻译在 init()/view.__init__ 构建模型时进行（运行时已注入 _）。
#
# 维护契约：此处的英文字符串（'System'/'Light'/'Dark'）是 .po 文件中的
# 翻译 msgid。显示名经 _theme_mode_label() 里的字面量 _() 调用翻译并顺带
# 让 xgettext 提取到 POT——元组元素本身是变量，xgettext 提不出来。新增模式
# 时必须在那个字典里补一条字面量，否则该选项永远显示英文。
THEME_MODES = [
    ('System', 'system', Adw.ColorScheme.DEFAULT),
    ('Light', 'light', Adw.ColorScheme.FORCE_LIGHT),
    ('Dark', 'dark', Adw.ColorScheme.FORCE_DARK),
]

# language: display name -> stored value (locale code); 通过 gettext 的 languages 参数在重启后生效
# 同 THEME_MODES：英文名是翻译 msgid，修改需同步 .po 文件。
# 首位 'system' = 跟随宿主系统界面语言（新装用户默认值），运行时由
# helpers/system_language 解析成具体语言代码；其余项是显式选择，优先于系统。
LANGUAGES = [
    ('System', system_language.SYSTEM),
    ('English', 'en'),
    ('简体中文', 'zh_CN'),
    ('繁體中文', 'zh_TW'),
    ('Deutsch', 'de'),
    ('Español', 'es'),
    ('Français', 'fr'),
    ('Italiano', 'it'),
    ('Português (Brasil)', 'pt_BR'),
]

def _theme_mode_label(value, display_name):
    '''主题模式的本地化显示名。

    字典里的字面量 ``_()`` 调用同时充当 xgettext 提取锚点：THEME_MODES 的
    显示名是元组元素，xgettext 只认字面量，运行时按变量查表翻译的写法提不出
    msgid，译文就永远落空。未登记的模式回退到元组里的英文名。
    '''
    labels = {
        'system': _('System'),
        'light': _('Light'),
        'dark': _('Dark'),
    }
    return labels.get(value, _(display_name))


def _system_language_suffix():
    '''「跟随系统」解析出的语言在 LANGUAGES 里的原生自名（如「简体中文」）。

    只用于在选项里显示「跟随系统（简体中文）」，让用户知道选了它实际会得到
    哪种界面语言——语言名是各语言的自称，本身不翻译。解析不出来（系统
    locale 缺失、语言不在列表里）返回语言代码本身，完全无法判定返回空串。
    '''
    code = system_language.primary()
    if not code:
        return ''
    # primary() 给的是完整 locale（如 de_DE），而 LANGUAGES 里登记的是基
    # 语言码（如 de）。先按完整码找，找不到再退到基语言码——否则系统是
    # de_DE.UTF-8 时下拉里显示的是「System (de_DE)」而不是「System (Deutsch)」。
    for candidate in (code, code.split('_', 1)[0]):
        for name, value in LANGUAGES:
            if value == candidate:
                return name
    return code


class PageGeneral(object):
    '''通用设置页：合并原 Appearance / First Run / Settings Data 三页，
    并承载 AI 代理设置与 TeXWerk 实时协作设置（自 Build System 页迁入，
    前者供 AI Fix 与 Agent 终端按钮等入口共用）。'''

    texwerk_scope_values = ['lan', 'tailscale', 'local']
    texwerk_web_compile_values = ['auto', 'ask', 'deny']

    def __init__(self, preferences, settings, main_window=None):
        self.view = PageGeneralView()
        self.preferences = preferences
        self.settings = settings
        self.main_window = main_window
        # AI 代理设置列表缓存（自 page_build_system 迁入）
        self._tool_names = []
        self._tool_rows = []
        self._annotation_preset_rows = []
        self._trusted_rows = []
        self._rebuilding_trusted = False
        self.tools_list_group = AgentToolsListGroup()
        self.tools_list_page = AgentToolsListPage(self.tools_list_group)
        self.annotation_presets_group = AnnotationPresetsListGroup()
        self.annotation_presets_page = AnnotationPresetsListPage(
            self.annotation_presets_group)
        self.trusted_dirs_group = TrustedDirsListGroup(
            _('Compile Error Fixes'),
            _('Project locations where AI Fix skips the prompt before running.'),
            'ai_fix_trusted_dirs')
        self.annotation_trusted_group = TrustedDirsListGroup(
            _('AI Annotations'),
            _('Project locations where sending selected annotations skips the prompt.'),
            'ai_fix_annotation_trusted_dirs')
        self.git_ai_trusted_group = TrustedDirsListGroup(
            _('AI Commit Messages'),
            _('Repository locations where AI-generated commit prompts skip the preview. '
              'This is separate from permission to run Git write operations.'),
            'ai_fix_git_trusted_dirs')
        self.git_repos_group = TrustedDirsListGroup(
            _('Git Write Operations'),
            _('Repository locations trusted for pull, commit and push. Git hooks in '
              'these repositories may execute commands.'),
            'git_trusted_repos')
        self._trusted_groups = {
            'ai_fix_trusted_dirs': self.trusted_dirs_group,
            'ai_fix_annotation_trusted_dirs': self.annotation_trusted_group,
            'ai_fix_git_trusted_dirs': self.git_ai_trusted_group,
            'git_trusted_repos': self.git_repos_group,
        }
        self.trusted_dirs_page = TrustedDirsListPage((
            self.trusted_dirs_group,
            self.annotation_trusted_group,
            self.git_ai_trusted_group,
            self.git_repos_group,
        ))
        # 重建工具下拉框期间抑制 on_tool_selected 写回：
        # Adw.ComboRow.set_model 会同步自动选中第 0 项并触发 notify::selected，
        # 不加守卫会把用户已保存的 active tool 冲掉为列表第 1 项。
        self._rebuilding_combo = False
        # 外部拖动侧栏会经 settings_changed 回填滑杆；程序性 set_value
        # 不得再触发一次写设置，避免百分比取整回写。
        self._syncing_width_scales = False
        # refresh_external_state() 回填控件期间抑制自身回调写回/弹窗。
        self._refreshing = False
        self._texwerk_probe_source = None
        self._texwerk_probe_serial = 0

    def init(self):
        # theme mode
        current_theme = self.settings.get_value('preferences', 'app_theme_mode')
        theme_index = next((i for i, m in enumerate(THEME_MODES) if m[1] == current_theme), 0)
        self.view.theme_combo.set_selected(theme_index)
        self.view.theme_combo.connect('notify::selected', self.on_theme_changed)

        # reduce animations
        self.view.option_reduce_animations.set_active(
            self.settings.get_value('preferences', 'reduce_animations'))
        self.view.option_reduce_animations.connect(
            'notify::active', self.on_switch_toggled, 'reduce_animations')

        # language
        current_lang = self.settings.get_value('preferences', 'language')
        lang_index = next((i for i, l in enumerate(LANGUAGES) if l[1] == current_lang), 0)
        self.view.language_combo.set_selected(lang_index)
        self.view.language_combo.connect('notify::selected', self.on_language_changed)

        # on startup（应用级/界面设置，归属此通用页）：布尔开关，不是模式选择。
        self.view.option_restore_last_session.set_active(
            self._restore_last_session_enabled())
        self.view.option_restore_last_session.connect(
            'notify::active', self.on_restore_last_session_toggled)

        # 欢迎页最近文档显隐：布尔开关，走通用写回。
        self.view.option_show_recent_documents.set_active(
            bool(self.settings.get_value('preferences', 'show_recent_documents')))
        self.view.option_show_recent_documents.connect(
            'notify::active', self.on_switch_toggled, 'show_recent_documents')

        # preview width fraction
        fraction = self.settings.get_value('window_state', 'preview_width_fraction')
        self.view.preview_width_scale.set_value(int(fraction * 100))
        self.view.preview_width_scale.connect('value-changed', self.on_preview_width_changed)

        # sidebar width fraction
        fraction = self.settings.get_value('window_state', 'sidebar_width_fraction')
        self.view.sidebar_width_scale.set_value(int(fraction * 100))
        self.view.sidebar_width_scale.connect('value-changed', self.on_sidebar_width_changed)

        # 偏好页保持打开时，外部拖动分栏也会更新设置；同步两个百分比滑杆。
        self.settings.connect('settings_changed', self.on_settings_changed)

        # recolor_pdf
        self.view.option_recolor_pdf.set_active(
            self.settings.get_value('preferences', 'recolor_pdf'))
        self.view.option_recolor_pdf.connect(
            'notify::active', self.on_recolor_pdf_toggled)

        self.view.option_pdf_single_page.set_active(
            bool(self.settings.get_value('preferences', 'pdf_single_page')))
        self.view.option_pdf_single_page.connect(
            'notify::active', self.on_pdf_single_page_toggled)

        self.view.option_pdf_block_selection.set_active(
            bool(self.settings.get_value('preferences', 'pdf_block_selection')))
        self.view.option_pdf_block_selection.connect(
            'notify::active', self.on_switch_toggled, 'pdf_block_selection')

        self.view.preview_zoom_values = ['fit_to_width', 'fit_to_text_width', 'fit_to_height', 'manual']
        idx = self.view.preview_zoom_values.index(
            self.settings.get_value('preferences', 'preview_zoom'))
        self.view.option_preview_zoom.set_selected(idx)
        self.view.option_preview_zoom.connect(
            'notify::selected', self.on_preview_zoom_changed)

        # Guide（来自 First Run 页）
        self.view.show_again_button.connect('clicked', self.on_show_again_clicked)

        # Backup and Restore（来自 Settings Data 页）
        self.main_window = ServiceLocator.get_main_window()
        self.shortcuts = ServiceLocator.get_shortcuts()
        self.view.toast_overlay = getattr(self.main_window, 'toast_overlay', None)
        self.view.option_export.connect('clicked', self.on_export_clicked)
        self.view.option_import.connect('clicked', self.on_import_clicked)
        self.view.option_reset_all.connect('clicked', self.on_reset_all_clicked)

        self.view.reset_button.connect('clicked', self.on_reset_clicked)

        # ---- AI 代理设置（自 Build System 页迁入）----
        self.view.option_enabled.set_active(self.settings.get_value('preferences', 'ai_fix_enabled'))
        self.view.option_enabled.connect('notify::active', self.on_switch_toggled, 'ai_fix_enabled')
        self.view.option_enabled.connect('notify::active', self.on_ai_enabled_toggled)
        self.on_ai_enabled_toggled(self.view.option_enabled, None)

        self.view.option_embedded_terminal.set_active(
            self.settings.get_value('preferences', 'ai_fix_embedded_terminal'))
        self.view.option_embedded_terminal.connect(
            'notify::active', self.on_switch_toggled, 'ai_fix_embedded_terminal')

        self.view.option_tool.connect('notify::selected', self.on_tool_selected)
        self._rebuild_tool_combo()

        self.view.pdf_annotation_images_row.connect(
            'notify::selected', self.on_pdf_annotation_image_mode_changed)
        self._rebuild_pdf_annotation_image_mode_combo()

        self.view.option_terminal_cmd.set_text(self.settings.get_value('preferences', 'ai_fix_terminal_cmd') or '')
        self.view.option_terminal_cmd.connect('changed', self.on_terminal_cmd_changed)

        self.view.agent_tools_row.connect('activated', self.on_manage_tools_clicked)
        self.view.annotation_presets_row.connect(
            'activated', self.on_manage_annotation_presets_clicked)
        self.view.trusted_dirs_row.connect('activated', self.on_manage_trusted_dirs_clicked)
        self.tools_list_group.add_button.connect('clicked', self.on_add_tool_clicked)
        self.annotation_presets_group.add_button.connect(
            'clicked', self.on_add_annotation_preset_clicked)
        self.annotation_presets_page.restore_button.connect(
            'clicked', self.on_restore_annotation_presets_clicked)
        self._rebuild_tools_list()
        self._rebuild_annotation_presets_list()

        for setting_key, group in self._trusted_groups.items():
            group.add_button.connect(
                'clicked', self.on_add_trusted_clicked, setting_key)
        self._rebuild_trusted_dirs_list()

        self.view.ai_reset_button.connect('clicked', self.on_ai_reset_clicked)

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
        self._update_texwerk_tooltips()
        self.view.option_collab_enabled.set_active(
            bool(self.settings.get_value('preferences', 'collab_enabled')))
        self.view.option_collab_enabled.connect(
            'notify::active', self.on_switch_toggled, 'collab_enabled')
        self.view.option_collab_enabled.connect(
            'notify::active', self.on_collab_enabled_toggled)
        self.view.option_collab_auto_start.set_active(
            bool(self.settings.get_value('preferences', 'collab_auto_start')))
        self.view.option_collab_auto_start.connect(
            'notify::active', self.on_switch_toggled, 'collab_auto_start')
        self.on_collab_enabled_toggled(self.view.option_collab_enabled, None)
        self.view.texwerk_browse_button.connect(
            'clicked', self.on_texwerk_browse_clicked)
        self.view.texwerk_prompt_button.connect(
            'clicked', self.on_texwerk_prompt_clicked)
        self._schedule_texwerk_probe(0)

    # ---- theme ----
    def refresh_external_state(self):
        '''回填对话框关闭期间可能被其它入口改写的偏好。

        目前绕过本对话框写设置、且本页有对应控件的入口有四处：
        主题选择器（app_theme_mode）、预览工具栏（recolor_pdf）、
        AI 修复 / 批注 / Git AI 提交的“不再询问”与 Git 仓库信任列表、
        欢迎页标题行的最近文档显隐按钮（show_recent_documents）。其余偏好
        只能在本对话框内修改，无需刷新。整表改写（导入/全部重置）走
        invalidate() 重建。
        '''
        self._refreshing = True
        try:
            current_theme = self.settings.get_value('preferences', 'app_theme_mode')
            theme_index = next((i for i, m in enumerate(THEME_MODES) if m[1] == current_theme), 0)
            self.view.theme_combo.set_selected(theme_index)
            self.view.option_recolor_pdf.set_active(
                bool(self.settings.get_value('preferences', 'recolor_pdf')))
            self.view.option_pdf_single_page.set_active(
                bool(self.settings.get_value('preferences', 'pdf_single_page')))
            self.view.option_show_recent_documents.set_active(
                bool(self.settings.get_value('preferences', 'show_recent_documents')))
            # 工具可能在两次打开之间被安装/删除，副标题里的 installed 状态需要重算。
            self._rebuild_tools_list()
            self._rebuild_annotation_presets_list()
            self._rebuild_trusted_dirs_list()
            self._rebuild_pdf_annotation_image_mode_combo()
        finally:
            self._refreshing = False

    def teardown(self):
        '''断开挂在 settings 上的 handler，使重建时旧页面可被回收。'''
        if self._texwerk_probe_source is not None:
            GLib.Source.remove(self._texwerk_probe_source)
            self._texwerk_probe_source = None
        # Settings 是 Observable（非 GObject）：connect 不返回 handler id，
        # disconnect 需要 (change_code, callback)。
        try:
            self.settings.disconnect('settings_changed', self.on_settings_changed)
        except Exception:
            pass

    def on_theme_changed(self, combo, pspec=None):
        if self._refreshing:
            return
        value = THEME_MODES[combo.get_selected()][1]
        self.settings.set_value('preferences', 'app_theme_mode', value)
        self.apply_theme(value)
        # 注：编辑器配色方案网格已移至 Editor 页（Appearance 分组），其网格
        # 重建与预览刷新由 preferences.py 在 theme_combo 变化时统一驱动。

    def on_language_changed(self, combo, pspec=None):
        value = LANGUAGES[combo.get_selected()][1]
        self.settings.set_value('preferences', 'language', value)
        self.settings.pickle()
        self.show_restart_dialog()

    def _restore_last_session_enabled(self):
        '''启动开关状态。存储值沿用 last_session / empty 两个字符串：旧设置
        文件与 workspace_controller 的启动分支都按这两个值判断，换存储类型
        会让已有用户配置失配。'''
        return self.settings.get_value('preferences', 'on_startup') != 'empty'

    def on_restore_last_session_toggled(self, switch_row, pspec=None):
        value = 'last_session' if switch_row.get_active() else 'empty'
        self.settings.set_value('preferences', 'on_startup', value)

    def show_restart_dialog(self):
        dialog = Adw.AlertDialog(
            heading=_('Restart Required'),
            body=_('Save your work before restarting. If documents have unsaved changes, '
                   'NeoSetzer will ask what to do first.'))
        dialog.add_response('later', _('Restart Later'))
        dialog.add_response('restart', _('Restart'))
        dialog.set_response_appearance('restart', Adw.ResponseAppearance.SUGGESTED)
        # 默认响应仍在安全侧：Enter 不会直接退出或重启。
        dialog.set_default_response('later')
        dialog.set_close_response('later')
        dialog.choose(self.preferences.view, None, self.on_restart_response)

    def on_restart_response(self, dialog, result):
        response_id = dialog.choose_finish(result)
        if response_id != 'restart':
            return
        self.settings.pickle()
        app = getattr(self.main_window, 'app', None)
        restart = getattr(app, 'request_language_restart', None)
        if callable(restart):
            # Close preferences first: its modal dialog must not remain over
            # the save confirmation or block the normal quit sequence.
            self.preferences.view.close()
            restart()

    @staticmethod
    def apply_theme(value):
        scheme = next((m[2] for m in THEME_MODES if m[1] == value), Adw.ColorScheme.DEFAULT)
        Adw.StyleManager.get_default().set_color_scheme(scheme)

    # ---- preview / sidebar width ----
    def on_settings_changed(self, settings, parameter):
        section, item, value = parameter
        if section == 'preferences':
            # 欢迎页标题行的显隐按钮可能在偏好对话框打开时改设置：只在值真的
            # 不同的时候回填，避免与 on_switch_toggled 互相触发。
            if item in (None, 'show_recent_documents'):
                enabled = bool(self.settings.get_value(
                    'preferences', 'show_recent_documents'))
                if self.view.option_show_recent_documents.get_active() != enabled:
                    self.view.option_show_recent_documents.set_active(enabled)
            return
        if section != 'window_state':
            return
        if item == 'preview_width_fraction':
            self._sync_width_scale(self.view.preview_width_scale, value)
        elif item == 'sidebar_width_fraction':
            self._sync_width_scale(self.view.sidebar_width_scale, value)

    def _sync_width_scale(self, scale, fraction):
        if not isinstance(fraction, (int, float)):
            return
        self._syncing_width_scales = True
        try:
            # 滑杆以 1% 为步长；只更新显示，不把取整值写回设置。
            scale.set_value(round(fraction * 100))
        finally:
            self._syncing_width_scales = False

    def on_preview_width_changed(self, scale):
        if self._syncing_width_scales:
            return
        fraction = scale.get_value() / 100.0
        self.settings.set_value('window_state', 'preview_width_fraction', fraction)
        if self.main_window is not None:
            self.main_window.preview_split.set_sidebar_width_fraction(fraction)

    def on_sidebar_width_changed(self, scale):
        if self._syncing_width_scales:
            return
        fraction = scale.get_value() / 100.0
        self.settings.set_value('window_state', 'sidebar_width_fraction', fraction)
        if self.main_window is not None:
            self.main_window.sidebar_split.set_sidebar_width_fraction(fraction)

    def on_recolor_pdf_toggled(self, switch, pspec=None):
        if self._refreshing:
            return
        self.settings.set_value('preferences', 'recolor_pdf', switch.get_active())

    def on_pdf_single_page_toggled(self, switch, pspec=None):
        if self._refreshing:
            return
        self.settings.set_value('preferences', 'pdf_single_page', switch.get_active())

    def on_preview_zoom_changed(self, combo_row, pspec):
        value = self.view.preview_zoom_values[combo_row.get_selected()]
        self.settings.set_value('preferences', 'preview_zoom', value)

    # ---- guide（来自 First Run 页） ----
    def on_show_again_clicked(self, button):
        # 延迟导入避免与 dialog_locator 循环依赖。
        from setzer.dialogs.dialog_locator import DialogLocator
        DialogLocator.get_dialog('first_run_tutorial').show_again()

    # ---- backup and restore（来自 Settings Data 页） ----
    def on_export_clicked(self, button):
        dialog = Gtk.FileDialog()
        dialog.set_title(_('Export Settings'))
        dialog.set_initial_name('neosetzer-settings.json')
        filter_json = Gtk.FileFilter()
        filter_json.set_name('JSON')
        filter_json.add_mime_type('application/json')
        filter_json.add_pattern('*.json')
        dialog.set_default_filter(filter_json)
        # Gtk.FileDialog 的 parent 只接受 Gtk.Window；偏好对话框是 Adw.Dialog。
        dialog.save(self.main_window, None, self.on_export_response)

    def on_export_response(self, dialog, result):
        try:
            file = dialog.save_finish(result)
        except Exception:
            return
        if file is None:
            return
        data = {
            'format': SETTINGS_FILE_FORMAT,
            'version': SETTINGS_FILE_VERSION,
            'preferences': self.settings.get_value('preferences', None),
            'keyboard_shortcuts': self.settings.get_value('keyboard_shortcuts', None),
        }
        try:
            with open(file.get_path(), 'w', encoding='utf-8') as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
        except Exception as e:
            self._show_toast(_('Could not export settings: {}').format(e))
            return
        # 导出成功不发 toast：选择器关闭即确认（非必要不打扰）

    def on_import_clicked(self, button):
        dialog = Gtk.FileDialog()
        dialog.set_title(_('Import Settings'))
        filter_json = Gtk.FileFilter()
        filter_json.set_name('JSON')
        filter_json.add_mime_type('application/json')
        filter_json.add_pattern('*.json')
        dialog.set_default_filter(filter_json)
        # 同导出：Gtk.FileDialog 只接受 Gtk.Window。
        dialog.open(self.main_window, None, self.on_import_response)

    def on_import_response(self, dialog, result):
        try:
            file = dialog.open_finish(result)
        except Exception:
            return
        if file is None:
            return
        try:
            with open(file.get_path(), 'r', encoding='utf-8') as f:
                incoming = json.load(f)
        except Exception as e:
            self._show_toast(_('Could not read settings file: {}').format(e))
            return
        if not isinstance(incoming, dict):
            self._show_toast(_('Invalid settings file'))
            return
        # 格式/版本判断：导出的文件带头部标识；手工编辑的文件可能没有，
        # 按旧格式兼容处理。更高版本的文件结构未知，拒绝而不是半吞半吐。
        file_format = incoming.get('format')
        if file_format is not None and file_format != SETTINGS_FILE_FORMAT:
            self._show_toast(_('Invalid settings file'))
            return
        version = incoming.get('version')
        if version is not None:
            if isinstance(version, bool) or not isinstance(version, int):
                self._show_toast(_('Invalid settings file'))
                return
            if version > SETTINGS_FILE_VERSION:
                self._show_toast(_(
                    'This settings file was created by a newer version of NeoSetzer.'))
                return

        imported = 0
        skipped = 0
        for section in ('preferences', 'keyboard_shortcuts'):
            section_data = incoming.get(section)
            if not isinstance(section_data, dict):
                continue
            for key, value in section_data.items():
                if self.settings.is_valid_imported_value(section, key, value):
                    self.settings.set_value(section, key, value)
                    imported += 1
                else:
                    skipped += 1

        if imported == 0:
            self._show_toast(_('Invalid settings file'))
            return

        self.settings.pickle()
        # 导入会整表改写主题、配色方案、AI 与构建等跨页设置，逐控件同步
        # 既冗长又易漏；标记缓存视图失效，关闭后下次打开时重建。
        self.preferences.invalidate()
        # 键位改动经 settings_changed 由 ShortcutAccels 自行重注册，无需手动同步。
        if skipped:
            self._show_toast(_(
                'Imported settings, skipped {skipped} invalid entries. '
                'Reopen preferences to see all changes.').format(skipped=skipped))
        else:
            self._show_toast(_('Settings imported. Reopen preferences to see all changes.'))

    def on_reset_all_clicked(self, button):
        confirm = Adw.AlertDialog()
        confirm.set_heading(_('Reset All Preferences?'))
        confirm.set_body(_('Keyboard shortcuts and window layout are kept'))
        confirm.add_response('cancel', _('Cancel'))
        confirm.add_response('reset', _('Reset'))
        confirm.set_response_appearance('reset', Adw.ResponseAppearance.DESTRUCTIVE)
        confirm.set_default_response('cancel')
        confirm.set_close_response('cancel')
        confirm.choose(self.main_window, None, self.on_reset_all_response)

    def on_reset_all_response(self, dialog, result):
        if dialog.choose_finish(result) != 'reset':
            return
        self.settings.reset_preferences()
        self.settings.pickle()
        # 整表重置后缓存视图与设置不一致；标记失效，关闭后下次打开重建，
        # 与下方 toast 的 “Reopen preferences” 提示保持一致。
        self.preferences.invalidate()
        self._show_toast(_('Preferences reset. Reopen preferences to see all changes.'))

    def _show_toast(self, message):
        # 先试偏好对话框：它在主窗口之上，走主窗口的 overlay 会被挡住。
        preferences_view = getattr(self.preferences, 'view', None)
        if preferences_view is not None and hasattr(preferences_view, 'add_toast'):
            preferences_view.add_toast(Adw.Toast(title=escape_markup(message)))
        elif self.view.toast_overlay is not None:
            self.view.toast_overlay.add_toast(
                Adw.Toast(title=escape_markup(message)))

    # ---- reset ----
    def on_reset_clicked(self, button):
        dialog = Adw.AlertDialog(
            heading=_('Reset to Defaults?'))
        # 范围写进确认框：本页 reset 与 Backup 组的 "Reset all preferences"
        # 口径不同（这里含窗口布局宽度、不含 AI），不写清楚用户无法区分
        # 两个同名按钮各自重置什么。
        dialog.set_body(_(
            'This resets the settings on this page, including the preview and '
            'sidebar widths. AI settings and keyboard shortcuts are not affected.'))
        dialog.add_response('cancel', _('Cancel'))
        dialog.add_response('reset', _('Reset'))
        dialog.set_response_appearance('reset', Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response('cancel')
        dialog.set_close_response('cancel')
        dialog.choose(self.main_window, None, self.on_reset_confirmed)

    def on_reset_confirmed(self, dialog, result):
        response_id = dialog.choose_finish(result)
        if response_id == 'reset':
            previous_language = self.settings.get_value('preferences', 'language')
            defaults = self.settings.defaults['preferences']
            current_theme = defaults['app_theme_mode']
            theme_index = next((i for i, m in enumerate(THEME_MODES) if m[1] == current_theme), 0)
            self.view.theme_combo.set_selected(theme_index)
            self.view.option_reduce_animations.set_active(defaults['reduce_animations'])
            # editor_style_scheme 默认 '' = 跟随系统主题。写回设置即可，
            # Editor 页监听 settings_changed 会重建方案网格并刷新预览配色。
            ServiceLocator.set_style_scheme_name('')
            current_lang = defaults['language']
            lang_index = next((i for i, l in enumerate(LANGUAGES) if l[1] == current_lang), 0)
            # 程序性回填语言要 block 掉 on_language_changed：否则 reset 会
            # 弹"需要重启"对话框——重置操作不应附带模态打断；语言确实变化
            # 时改在 toast 里提示重启。
            self.view.language_combo.handler_block_by_func(self.on_language_changed)
            try:
                self.view.language_combo.set_selected(lang_index)
            finally:
                self.view.language_combo.handler_unblock_by_func(self.on_language_changed)
            self.settings.set_value('preferences', 'language', current_lang)
            self.settings.pickle()
            self.view.option_restore_last_session.set_active(
                defaults['on_startup'] != 'empty')
            self.view.option_show_recent_documents.set_active(
                bool(defaults.get('show_recent_documents', True)))
            # 直接写设置并驱动分栏：拖动保存的是连续小数，即使滑杆整数
            # 显示恰好不变、不触发 value-changed，也必须恢复精确默认值。
            preview_default = self.settings.defaults['window_state']['preview_width_fraction']
            sidebar_default = self.settings.defaults['window_state']['sidebar_width_fraction']
            self._sync_width_scale(self.view.preview_width_scale, preview_default)
            self._sync_width_scale(self.view.sidebar_width_scale, sidebar_default)
            self.settings.set_value('window_state', 'preview_width_fraction', preview_default)
            self.settings.set_value('window_state', 'sidebar_width_fraction', sidebar_default)
            if self.main_window is not None:
                self.main_window.preview_split.set_sidebar_width_fraction(preview_default)
                self.main_window.sidebar_split.set_sidebar_width_fraction(sidebar_default)
            self.view.option_recolor_pdf.set_active(defaults['recolor_pdf'])
            self.view.option_pdf_single_page.set_active(defaults['pdf_single_page'])
            self.view.option_pdf_block_selection.set_active(
                bool(defaults.get('pdf_block_selection', True)))
            self.view.option_preview_zoom.set_selected(
                self.view.preview_zoom_values.index(defaults['preview_zoom']))
            self.view.option_collab_enabled.set_active(
                bool(defaults.get('collab_enabled', False)))
            self.view.option_collab_auto_start.set_active(
                bool(defaults.get('collab_auto_start', False)))
            self.view.option_texwerk_directory.set_text(defaults['texwerk_directory'])
            self.view.option_texwerk_user_name.set_text(defaults['texwerk_user_name'])
            scope = defaults.get('texwerk_share_scope', 'lan')
            if scope not in self.texwerk_scope_values:
                scope = 'lan'
            self.view.option_texwerk_share_scope.set_selected(
                self.texwerk_scope_values.index(scope))
            port = defaults.get('texwerk_share_port', 0)
            if not isinstance(port, int) or isinstance(port, bool) or not 0 <= port <= 65535:
                port = 0
            self.view.option_texwerk_share_port.set_value(port)
            web_compile = defaults.get('texwerk_web_compile', 'auto')
            if web_compile not in self.texwerk_web_compile_values:
                web_compile = 'auto'
            self.view.option_texwerk_web_compile.set_selected(
                self.texwerk_web_compile_values.index(web_compile))
            if defaults['language'] != previous_language:
                self._show_toast(_('Preferences reset. Restart the application to apply the language change.'))
            else:
                self._show_toast(_('Preferences reset. Reopen preferences to see all changes.'))

    # —— TeXWerk 实时协作（用户自装 checkout，NeoSetzer 不下载/安装） ——

    def _copy_agent_prompt(self, button, text):
        '''复制提示词并就地把按钮图标换成对勾，2 秒后还原。'''
        clipboard = Gdk.Display.get_default().get_clipboard()
        clipboard.set_content(Gdk.ContentProvider.new_for_value(text))
        button.set_icon_name('object-select-symbolic')
        GLib.timeout_add_seconds(2, self._reset_copy_button, button)

    def _reset_copy_button(self, button):
        button.set_icon_name('edit-copy-symbolic')
        return False

    def on_texwerk_text_changed(self, row, pspec, preference_name):
        self.settings.set_value('preferences', preference_name, row.get_text())
        if preference_name == 'texwerk_directory':
            self._schedule_texwerk_probe()

    def _update_texwerk_tooltips(self):
        '''下拉框当前值可能因行宽不足被截断：tooltip 给出完整说明。'''
        scope_row = self.view.option_texwerk_share_scope
        scope_tips = [
            _('LAN / Same Network (local-only if no LAN IP is found)'),
            _('Tailscale Network (falls back to LAN if Tailscale is unavailable)'),
            _('This Computer Only (127.0.0.1)'),
        ]
        scope_index = scope_row.get_selected()
        if 0 <= scope_index < len(scope_tips):
            scope_row.set_tooltip_text(scope_tips[scope_index])
        wc_row = self.view.option_texwerk_web_compile
        wc_tips = [
            _('NeoSetzer on this computer compiles automatically for browser requests'),
            _('You approve or reject each compile request from browsers'),
            _('Browser compile requests are rejected; only NeoSetzer on this computer compiles'),
        ]
        wc_index = wc_row.get_selected()
        if 0 <= wc_index < len(wc_tips):
            wc_row.set_tooltip_text(wc_tips[wc_index])

    def on_texwerk_scope_changed(self, row, pspec):
        index = row.get_selected()
        if 0 <= index < len(self.texwerk_scope_values):
            self.settings.set_value(
                'preferences', 'texwerk_share_scope',
                self.texwerk_scope_values[index])
        self._update_texwerk_tooltips()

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
        self._update_texwerk_tooltips()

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
        # 本页是首开落地页：探测结果会改可见行显隐/副标题，落在对话框滑入
        # 动画中会让页面重排重绘掉帧；推迟到动画结束后回填，结果不变。
        if animation_prefs.run_after_dialog_animation(
                self._apply_texwerk_probe, serial, info):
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
                'unsupported_platform': _('Live collaboration is only available on Linux.') + ' ' + _('On Windows, run NeoSetzer inside WSL2 to use live collaboration.'),
                'node_missing': _('Node.js >= 22.18 was not found'),
                'node_broken': _('The Node.js executable could not run'),
                'node_too_old': _('Node.js 22.18 or newer is required'),
            }
            tooltip = reasons.get(info.get('reason'), _('TeXWerk is not ready yet'))
        if not self.view.option_collab_enabled.get_active():
            tooltip = _('Live collaboration is turned off')
        self.view.option_texwerk_directory.set_tooltip_text(tooltip)
        self.view.texwerk_install_row.set_visible(not ok)
        self.view.texwerk_install_row.set_subtitle(tooltip)
        return False

    def on_collab_enabled_toggled(self, switch, pspec):
        enabled = switch.get_active()
        # 总开关关闭时所有子项置灰并写明原因（与 AI Agent 总开关同一范式）。
        reason = None if enabled else _('Live collaboration is turned off')
        for widget in (self.view.option_texwerk_directory,
                       self.view.option_collab_auto_start,
                       self.view.texwerk_install_row,
                       self.view.option_texwerk_user_name,
                       self.view.option_texwerk_share_scope,
                       self.view.option_texwerk_share_port,
                       self.view.option_texwerk_web_compile):
            widget.set_sensitive(enabled)
            widget.set_tooltip_text(reason)
        if enabled:
            self._schedule_texwerk_probe()

    def on_switch_toggled(self, switch, pspec, preference_name):
        self.settings.set_value('preferences', preference_name, switch.get_active())

    # ---------- AI 代理设置（自 Build System 页迁入） ----------

    def _get_tools(self):
        '''读 ai_fix_tools；确保是非空 list（防御旧版 settings 缺失字段，
        以及异常落盘/旧实例回写导致的空列表——空时自愈回内置预设）。'''
        tools = self.settings.get_value('preferences', 'ai_fix_tools')
        if not isinstance(tools, list) or not tools:
            tools = default_tools()
            self._save_tools(tools)
        return tools

    def _save_tools(self, tools):
        self.settings.set_value('preferences', 'ai_fix_tools', tools)

    def _rebuild_tool_combo(self):
        '''同步「当前工具」下拉框选项与当前选中项。

        必须在 set_model 之前先读出 active：set_model 会同步自动选中第 0 项
        并触发 on_tool_selected，若先 set_model 再读会把 active_tool 冲成
        第 1 项（重启后用户选择丢失的根因）。重建期间用 _rebuilding_combo
        守卫抑制写回。
        '''
        tools = self._get_tools()
        self._tool_names = [t.get('name', '?') for t in tools]
        active = self.settings.get_value('preferences', 'ai_fix_active_tool')
        try:
            active_index = self._tool_names.index(active)
        except ValueError:
            active_index = 0 if self._tool_names else Gtk.INVALID_LIST_POSITION

        self._rebuilding_combo = True
        try:
            model = Gtk.StringList()
            for name in self._tool_names:
                model.append(name)
            self.view.option_tool.set_model(model)
            if active_index != Gtk.INVALID_LIST_POSITION:
                self.view.option_tool.set_selected(active_index)
            # 当前激活工具不在列表里（如被删除）→ 回退第一个
            if active not in self._tool_names and self._tool_names:
                self.settings.set_value('preferences', 'ai_fix_active_tool', self._tool_names[0])
        finally:
            self._rebuilding_combo = False

    def _rebuild_tools_list(self):
        '''清空并重建工具列表 group。

        用自维护的 _tool_rows 列表 remove 旧 row，再 append 新 row。
        Adw.PreferencesGroup 的 get_first_child 返回内部 Gtk.Box（非用户行），
        不能直接遍历 remove；故维护列表显式管理（与 welcome_screen 范式一致）。
        '''
        group = self.tools_list_group
        for row in self._tool_rows:
            try:
                group.remove(row)
            except Exception:
                pass
        self._tool_rows = []

        tools = self._get_tools()
        active_name = self.settings.get_value('preferences', 'ai_fix_active_tool')
        builtin_set = set(builtin_names())
        for tool in tools:
            row = self._make_tool_row(tool, active_name, builtin_set)
            group.add(row)
            self._tool_rows.append(row)
        self.view.set_agent_tools_summary(len(tools))

    def _make_tool_row(self, tool, active_name, builtin_set):
        name = tool.get('name', '?')
        executable = tool.get('executable', '')
        is_builtin = tool.get('builtin', False) or name in builtin_set
        is_active = (name == active_name)

        row = Adw.ActionRow()
        title = name + ('  ' + _('(active)') if is_active else '')
        row.set_title(escape_markup(title))
        subtitle_parts = [executable] if executable else []
        if is_builtin:
            subtitle_parts.append(_('built-in'))
        else:
            subtitle_parts.append(_('custom'))
        # 检测可用性（同步，subprocess --version 太慢；仅 PATH 检测）
        if agent_runner.check_tool_available(tool):
            subtitle_parts.append(_('installed'))
        else:
            subtitle_parts.append(_('not installed'))
        row.set_subtitle(escape_markup(' · '.join(subtitle_parts)))
        # 可执行文件路径可能很长：中间省略保留命令名与末尾参数。
        ellipsize_row_subtitle(row)
        row.set_tooltip_text(' · '.join(subtitle_parts) or None)

        # 内置名称不可改，但可执行文件和命令模板与自定义工具一样可编辑。
        edit_label = _('Edit Tool')
        edit_btn = Gtk.Button(icon_name='document-edit-symbolic')
        edit_btn.set_has_frame(False)
        edit_btn.set_valign(Gtk.Align.CENTER)
        edit_btn.add_css_class('flat')
        edit_btn.set_tooltip_text(edit_label)
        a11y.label_widget(edit_btn, edit_label)
        edit_btn.connect('clicked', self.on_edit_tool_clicked, name)
        row.add_suffix(edit_btn)

        if not is_builtin:
            del_btn = Gtk.Button(icon_name='window-close-symbolic')
            del_btn.set_has_frame(False)
            del_btn.set_valign(Gtk.Align.CENTER)
            del_btn.add_css_class('flat')
            del_btn.set_tooltip_text(_('Remove This Custom Tool'))
            del_btn.update_property(
                [Gtk.AccessibleProperty.LABEL], [_('Remove This Custom Tool')])
            del_btn.connect('clicked', self.on_delete_tool_clicked, name)
            row.add_suffix(del_btn)
        return row

    def _get_annotation_presets(self):
        presets = self.settings.get_value(
            'preferences', 'ai_annotation_presets')
        return presets if isinstance(presets, list) else []

    def _save_annotation_presets(self, presets):
        self.settings.set_value('preferences', 'ai_annotation_presets', presets)

    def _rebuild_annotation_presets_list(self):
        group = self.annotation_presets_group
        for row in self._annotation_preset_rows:
            group.remove(row)
        self._annotation_preset_rows = []
        presets = self._get_annotation_presets()
        for preset in presets:
            if not isinstance(preset, dict):
                continue
            reference = preset.get('id') or preset.get('name')
            row = Adw.ActionRow()
            row.set_title(escape_markup(
                preset.get('name') or _('Untitled Preset')))
            instruction = (preset.get('instruction') or '').strip()
            if instruction:
                row.set_subtitle(escape_markup(instruction))
                row.set_tooltip_text(instruction)
                ellipsize_row_subtitle(row)
            if annotation_preset_is_read_only(presets, reference):
                read_only_label = Gtk.Label(label=_('Chat only'))
                read_only_label.add_css_class('caption')
                read_only_label.add_css_class('dimmed')
                read_only_label.set_valign(Gtk.Align.CENTER)
                row.add_suffix(read_only_label)

            edit_label = _('Edit Annotation Preset')
            edit_btn = Gtk.Button(icon_name='document-edit-symbolic')
            edit_btn.set_has_frame(False)
            edit_btn.set_valign(Gtk.Align.CENTER)
            edit_btn.add_css_class('flat')
            edit_btn.set_tooltip_text(edit_label)
            a11y.label_widget(edit_btn, edit_label)
            edit_btn.connect(
                'clicked', self.on_edit_annotation_preset_clicked, reference)
            row.add_suffix(edit_btn)

            delete_label = _('Delete Annotation Preset')
            delete_btn = Gtk.Button(icon_name='user-trash-symbolic')
            delete_btn.set_has_frame(False)
            delete_btn.set_valign(Gtk.Align.CENTER)
            delete_btn.add_css_class('flat')
            delete_btn.set_tooltip_text(delete_label)
            a11y.label_widget(delete_btn, delete_label)
            delete_btn.connect(
                'clicked', self.on_delete_annotation_preset_clicked, reference)
            row.add_suffix(delete_btn)
            group.add(row)
            self._annotation_preset_rows.append(row)

        if not presets:
            empty = Adw.ActionRow()
            empty.set_title(_('No instruction presets'))
            empty.set_sensitive(False)
            group.add(empty)
            self._annotation_preset_rows.append(empty)

        from setzer.ai_fix.presets import missing_builtin_annotation_presets
        missing = missing_builtin_annotation_presets(presets)
        self.annotation_presets_page.restore_button.set_sensitive(bool(missing))
        self.annotation_presets_page.restore_button.set_tooltip_text(
            _('Restore Missing Built-in Presets') if missing
            else _('All built-in presets are available'))
        self.view.set_annotation_presets_summary(len(presets))

    def on_manage_annotation_presets_clicked(self, row):
        self.preferences.view.push_subpage(self.annotation_presets_page)

    def on_add_annotation_preset_clicked(self, button):
        dialog = AnnotationPresetDialog(self.main_window)
        dialog.present_for(on_save=self.on_annotation_preset_added)

    def on_edit_annotation_preset_clicked(self, button, reference):
        presets = self._get_annotation_presets()
        preset = next((item for item in presets
                       if isinstance(item, dict)
                       and (item.get('id') == reference
                            or item.get('name') == reference)), None)
        if preset is None:
            return
        dialog = AnnotationPresetDialog(self.main_window, preset=preset)
        dialog.present_for(
            on_save=lambda updated: self.on_annotation_preset_updated(
                reference, updated))

    def _annotation_preset_name_exists(self, name, ignore_reference=None):
        return any(
            isinstance(preset, dict)
            and preset.get('name', '').casefold() == name.casefold()
            and (preset.get('id') or preset.get('name')) != ignore_reference
            for preset in self._get_annotation_presets())

    def on_annotation_preset_added(self, preset):
        if not preset:
            return False
        if self._annotation_preset_name_exists(preset['name']):
            return False
        from setzer.ai_fix.presets import new_annotation_preset_id
        preset['id'] = new_annotation_preset_id()
        preset['legacy_names'] = []
        presets = self._get_annotation_presets()
        presets.append(preset)
        self._save_annotation_presets(presets)
        self._rebuild_annotation_presets_list()
        return True

    def on_annotation_preset_updated(self, reference, updated):
        if not updated:
            return False
        if self._annotation_preset_name_exists(updated['name'], reference):
            return False
        presets = self._get_annotation_presets()
        for index, preset in enumerate(presets):
            if not isinstance(preset, dict):
                continue
            if (preset.get('id') or preset.get('name')) != reference:
                continue
            previous_name = preset.get('name')
            aliases = preset.get('legacy_names')
            if not isinstance(aliases, list):
                aliases = []
            if (isinstance(previous_name, str) and previous_name
                    and previous_name != updated['name']
                    and previous_name not in aliases):
                aliases.append(previous_name)
            merged = dict(preset)
            merged.update(updated)
            merged['id'] = preset.get('id') or reference
            merged['legacy_names'] = aliases
            presets[index] = merged
            self._save_annotation_presets(presets)
            self._rebuild_annotation_presets_list()
            return True
        return False

    def on_delete_annotation_preset_clicked(self, button, reference):
        presets = self._get_annotation_presets()
        preset = next((item for item in presets
                       if isinstance(item, dict)
                       and (item.get('id') == reference
                            or item.get('name') == reference)), None)
        if preset is None:
            return
        name = preset.get('name') or _('this preset')
        dialog = Adw.AlertDialog(
            heading=_('Delete Annotation Preset?'),
            body=_('“{name}” will be removed. Annotations using it will have no '
                   'preset, but their comments and selected text will be kept.'
                   ).format(name=name))
        dialog.add_response('cancel', _('Cancel'))
        dialog.add_response('delete', _('Delete'))
        dialog.set_response_appearance(
            'delete', Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response('cancel')
        dialog.set_close_response('cancel')
        dialog.choose(
            self.main_window, None, self.on_delete_annotation_preset_confirmed,
            reference)

    def on_delete_annotation_preset_confirmed(self, dialog, result, reference):
        if dialog.choose_finish(result) != 'delete':
            return
        presets = self._get_annotation_presets()
        kept = [preset for preset in presets
                if not isinstance(preset, dict)
                or (preset.get('id') or preset.get('name')) != reference]
        if len(kept) == len(presets):
            return
        self._save_annotation_presets(kept)
        self._rebuild_annotation_presets_list()

    def on_restore_annotation_presets_clicked(self, button):
        from setzer.ai_fix.presets import restored_builtin_annotation_presets
        presets = self._get_annotation_presets()
        additions = restored_builtin_annotation_presets(presets)
        if not additions:
            return
        presets.extend(additions)
        self._save_annotation_presets(presets)
        self._rebuild_annotation_presets_list()

    def _rebuild_trusted_dirs_list(self):
        '''Rebuild each trust list with path, scope and revocation controls.'''
        # A row belongs to exactly one group; keep (group, row) pairs so the
        # next rebuild removes it from the correct container.
        self._rebuilding_trusted = True
        try:
            for group, row in self._trusted_rows:
                group.remove(row)
            self._trusted_rows = []

            total = 0
            for setting_key, group in self._trusted_groups.items():
                entries = self.settings.get_value(
                    'preferences', setting_key) or []
                valid_entries = []
                seen_paths = {}
                for entry in entries:
                    parsed = path_helpers.parse_trusted_location(entry)
                    if parsed is None:
                        continue
                    path, recursive = parsed
                    if path in seen_paths:
                        if recursive:
                            seen_paths[path][1] = True
                        continue
                    normalized_entry = [path, recursive]
                    seen_paths[path] = normalized_entry
                    valid_entries.append(normalized_entry)
                total += len(valid_entries)
                if not valid_entries:
                    empty = Adw.ActionRow()
                    empty.set_title(_('No trusted locations'))
                    empty.set_sensitive(False)
                    group.add(empty)
                    self._trusted_rows.append((group, empty))
                    continue

                for path, recursive in valid_entries:
                    row = Adw.ComboRow()
                    row.set_title(path)
                    # Long paths keep their beginning and end visible; tooltip
                    # exposes the complete location.
                    ellipsize_row_title(row)
                    row.set_tooltip_text(path)
                    model = Gtk.StringList.new([
                        _('Only this location'),
                        _('This location and its subfolders'),
                    ])
                    row.set_model(model)
                    row.set_selected(1 if recursive else 0)
                    row.connect(
                        'notify::selected', self.on_trusted_scope_changed,
                        setting_key, path)

                    remove_label = _('Remove {path} from trusted locations').format(
                        path=path)
                    del_btn = Gtk.Button(icon_name='window-close-symbolic')
                    del_btn.set_has_frame(False)
                    del_btn.set_valign(Gtk.Align.CENTER)
                    del_btn.add_css_class('flat')
                    del_btn.set_tooltip_text(_('Remove From Trusted List'))
                    a11y.label_widget(del_btn, remove_label)
                    del_btn.connect(
                        'clicked', self.on_delete_trusted_clicked,
                        setting_key, path)
                    row.add_suffix(del_btn)
                    group.add(row)
                    self._trusted_rows.append((group, row))

            self.view.set_trusted_dirs_summary(total)
        finally:
            self._rebuilding_trusted = False

    def on_ai_enabled_toggled(self, switch, pspec):
        enabled = switch.get_active()
        # 总开关关闭时所有子项置灰并写明原因（HIG：禁用要解释为什么）。
        # Diff 不在此列：基线可以是 Git 提交或手动快照，AI 关闭后仍可用。
        reason = None if enabled else _('The AI agent is turned off')
        for w in (self.view.option_tool, self.view.option_terminal_cmd,
                  self.view.option_embedded_terminal,
                  self.view.agent_tools_row, self.tools_list_group,
                  self.view.annotation_presets_row, self.annotation_presets_group,
                  self.view.pdf_annotation_images_row,
                  self.annotation_presets_page.restore_group,
                  self.trusted_dirs_group,
                  self.annotation_trusted_group, self.git_ai_trusted_group):
            w.set_sensitive(enabled)
            w.set_tooltip_text(reason)

    def on_tool_selected(self, combo, pspec):
        if self._rebuilding_combo:
            return  # set_model 自动选中第 0 项等程序性变更，不写回设置
        selected = combo.get_selected()
        if selected == Gtk.INVALID_LIST_POSITION or selected >= len(self._tool_names):
            return
        name = self._tool_names[selected]
        self.settings.set_value('preferences', 'ai_fix_active_tool', name)
        self._rebuild_tools_list()

    def _rebuild_pdf_annotation_image_mode_combo(self):
        modes = ('off', 'area', 'all')
        mode = self.settings.get_value(
            'preferences', 'ai_annotation_pdf_image_mode')
        if mode not in modes:
            mode = 'area'
        self._rebuilding_pdf_image_combo = True
        try:
            self.view.pdf_annotation_images_row.set_selected(modes.index(mode))
        finally:
            self._rebuilding_pdf_image_combo = False

    def on_pdf_annotation_image_mode_changed(self, combo, pspec=None):
        if getattr(self, '_rebuilding_pdf_image_combo', False):
            return
        modes = ('off', 'area', 'all')
        selected = combo.get_selected()
        if selected == Gtk.INVALID_LIST_POSITION or selected >= len(modes):
            return
        self.settings.set_value(
            'preferences', 'ai_annotation_pdf_image_mode', modes[selected])

    def on_terminal_cmd_changed(self, entry):
        self.settings.set_value('preferences', 'ai_fix_terminal_cmd', entry.get_text().strip())

    def on_delete_tool_clicked(self, button, name):
        tools = self._get_tools()
        new_tools = [t for t in tools if t.get('name') != name]
        self._save_tools(new_tools)
        # 若删除的是当前激活工具，回退第一个
        if self.settings.get_value('preferences', 'ai_fix_active_tool') == name:
            if new_tools:
                self.settings.set_value('preferences', 'ai_fix_active_tool', new_tools[0].get('name'))
        self._rebuild_tool_combo()
        self._rebuild_tools_list()

    def on_trusted_scope_changed(self, row, pspec, setting_key, path):
        if self._rebuilding_trusted or setting_key not in self._trusted_groups:
            return
        selected = row.get_selected()
        if selected not in (0, 1):
            return
        entries = self.settings.get_value('preferences', setting_key) or []
        updated = path_helpers.set_trusted_location_recursive(
            entries, path, selected == 1)
        if updated != list(entries):
            self.settings.set_value('preferences', setting_key, updated)
            self.settings.pickle()

    def on_delete_trusted_clicked(self, button, setting_key, path):
        if setting_key not in self._trusted_groups:
            return
        entries = self.settings.get_value('preferences', setting_key) or []
        updated = path_helpers.remove_trusted_location(entries, path)
        if updated != list(entries):
            self.settings.set_value('preferences', setting_key, updated)
            self.settings.pickle()
        self._rebuild_trusted_dirs_list()

    def on_add_trusted_clicked(self, button, setting_key):
        if setting_key not in self._trusted_groups:
            return
        dialog = Gtk.FileDialog()
        dialog.set_title(_('Add Trusted Project Location'))
        dialog.set_modal(True)
        # Gtk.FileDialog 的 parent 只接受 Gtk.Window；偏好对话框是 Adw.Dialog。
        dialog.select_folder(
            self.main_window, None, self._on_trusted_folder_chosen, setting_key)

    def _on_trusted_folder_chosen(self, dialog, result, setting_key):
        try:
            selected = dialog.select_folder_finish(result)
        except Exception:
            return
        if selected is None:
            return
        path = selected.get_path()
        if path is None:
            self._show_toast(_('The selected location is not a local folder'))
            return
        entries = self.settings.get_value('preferences', setting_key) or []
        updated = path_helpers.add_trusted_location(entries, path)
        if updated == list(entries):
            self._show_toast(_('This location is already trusted'))
            return
        self.settings.set_value('preferences', setting_key, updated)
        self.settings.pickle()
        self._rebuild_trusted_dirs_list()

    def on_manage_tools_clicked(self, row):
        self.preferences.view.push_subpage(self.tools_list_page)

    def on_manage_trusted_dirs_clicked(self, row):
        self.preferences.view.push_subpage(self.trusted_dirs_page)

    def on_add_tool_clicked(self, button):
        '''打开「添加自定义工具」对话框。'''
        existing_names = [tool.get('name') for tool in self._get_tools()]
        dialog = AddCustomToolDialog(
            self.main_window, existing_names=existing_names)
        dialog.present_for(on_save=self.on_custom_tool_added)

    def on_edit_tool_clicked(self, button, name):
        tool = next((item for item in self._get_tools()
                     if item.get('name') == name), None)
        if tool is None:
            return
        existing_names = [item.get('name') for item in self._get_tools()]
        dialog = AddCustomToolDialog(
            self.main_window, tool=tool, existing_names=existing_names)
        dialog.present_for(
            on_save=lambda updated: self.on_custom_tool_updated(name, updated))

    def on_custom_tool_updated(self, original_name, tool_dict):
        if not tool_dict or not tool_dict.get('name'):
            return False
        tools = self._get_tools()
        new_name = tool_dict['name']
        for index, existing in enumerate(tools):
            if existing.get('name') != original_name and existing.get('name') == new_name:
                return False
        for index, existing in enumerate(tools):
            if existing.get('name') == original_name:
                active_name = self.settings.get_value(
                    'preferences', 'ai_fix_active_tool')
                tools[index] = agent_runner.edited_tool_config(
                    existing, new_name, tool_dict.get('executable', ''),
                    tool_dict.get('headed_template'),
                    tool_dict.get('message_template'))
                saved_name = tools[index].get('name', original_name)
                self._save_tools(tools)
                if active_name == original_name and saved_name != original_name:
                    self.settings.set_value(
                        'preferences', 'ai_fix_active_tool', saved_name)
                self._rebuild_tool_combo()
                self._rebuild_tools_list()
                return True
        return False

    def on_custom_tool_added(self, tool_dict):
        '''AddCustomToolDialog callback for a genuinely new custom tool.'''
        if not tool_dict or not tool_dict.get('name'):
            return False
        tools = self._get_tools()
        if any(tool.get('name') == tool_dict['name'] for tool in tools):
            return False
        tools.append(tool_dict)
        self._save_tools(tools)
        self._rebuild_tool_combo()
        self._rebuild_tools_list()
        return True

    def on_ai_reset_clicked(self, button):
        dialog = Adw.AlertDialog(
            heading=_('Reset to Defaults?'),
            body=_('All AI agent settings will be restored to their default values. '
                   'Custom tools and trusted directories will be removed.'))
        dialog.add_response('cancel', _('Cancel'))
        dialog.add_response('reset', _('Reset'))
        dialog.set_response_appearance('reset', Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response('cancel')
        dialog.set_close_response('cancel')
        dialog.choose(self.main_window, None, self.on_ai_reset_confirmed)

    def on_ai_reset_confirmed(self, dialog, result):
        response_id = dialog.choose_finish(result)
        if response_id == 'reset':
            defaults = self.settings.defaults['preferences']
            # 深拷贝：ai_fix_tools / ai_fix_trusted_dirs 是列表。直接写默认
            # 对象会让 data 与 defaults 共享同一列表，之后添加自定义工具就
            # 是往默认值里追加，「重置 AI 设置后自定义工具又回来了」。
            for key in ('ai_fix_enabled', 'ai_fix_active_tool',
                        'ai_fix_terminal_cmd', 'ai_fix_trusted_dirs',
                        'ai_fix_annotation_trusted_dirs',
                        'ai_fix_git_trusted_dirs', 'ai_fix_tools',
                        'ai_fix_embedded_terminal',
                        'ai_annotation_pdf_image_mode'):
                self.settings.set_value('preferences', key, copy.deepcopy(defaults[key]))
            # 恢复默认指令，但保留仍存在内置项的稳定引用。
            from setzer.ai_fix.presets import reset_annotation_presets
            current_presets = self._get_annotation_presets()
            self.settings.set_value(
                'preferences', 'ai_annotation_presets',
                reset_annotation_presets(current_presets))
            self.settings.pickle()
            self.view.option_enabled.set_active(defaults['ai_fix_enabled'])
            self.view.option_embedded_terminal.set_active(defaults['ai_fix_embedded_terminal'])
            self.view.option_terminal_cmd.set_text(defaults['ai_fix_terminal_cmd'] or '')
            self._rebuild_tool_combo()
            self._rebuild_tools_list()
            self._rebuild_annotation_presets_list()
            self._rebuild_pdf_annotation_image_mode_combo()
            self._rebuild_trusted_dirs_list()


class PageGeneralView(Adw.PreferencesPage):

    @staticmethod
    def _create_icon_button(icon_name, label):
        button = Gtk.Button()
        button.set_icon_name(icon_name)
        button.set_valign(Gtk.Align.CENTER)
        button.set_tooltip_text(label)
        button.update_property([Gtk.AccessibleProperty.LABEL], [label])
        return button

    @staticmethod
    def _create_install_button(label, uri):
        button = Gtk.Button(label=label)
        button.set_valign(Gtk.Align.CENTER)
        button.connect('clicked', PageGeneralView.on_install_button_clicked, uri)
        return button

    @staticmethod
    def on_install_button_clicked(button, uri):
        Gtk.show_uri(button.get_root(), uri, Gdk.CURRENT_TIME)

    def __init__(self):
        Adw.PreferencesPage.__init__(self)
        scale_adw_clamps(self)
        self.set_title(_('General'))
        self.set_icon_name('preferences-system-symbolic')
        self.toast_overlay = None

        # theme mode
        group_theme = Adw.PreferencesGroup()
        group_theme.set_title(_('Theme'))
        self.add(group_theme)

        self.theme_combo = Adw.ComboRow()
        self.theme_combo.set_title(_('Color scheme'))
        theme_model = Gtk.StringList()
        for name, mode_value, _scheme in THEME_MODES:
            theme_model.append(_theme_mode_label(mode_value, name))
        self.theme_combo.set_model(theme_model)
        group_theme.add(self.theme_combo)

        # animations
        group_animations = Adw.PreferencesGroup()
        group_animations.set_title(_('Animations'))
        self.add(group_animations)

        self.option_reduce_animations = Adw.SwitchRow()
        self.option_reduce_animations.set_title(_('Reduce Animations'))
        self.option_reduce_animations.set_subtitle(
            _('Turn off sidebar sliding, fading and list scrolling animations. '
              'Window opening and closing animations are not affected.'))
        group_animations.add(self.option_reduce_animations)

        # language
        group_language = Adw.PreferencesGroup()
        group_language.set_title(_('Language'))
        self.add(group_language)

        self.language_combo = Adw.ComboRow()
        self.language_combo.set_title(_('Interface language'))
        self.language_combo.set_subtitle(_('Changes take effect after the application is restarted'))
        language_model = Gtk.StringList()
        for name, value in LANGUAGES:
            if value == system_language.SYSTEM:
                # 字面量 _('System') 同时充当 xgettext 提取锚点：其余显示名是
                # 各语言原生自名（English、Deutsch…），不需要也不该翻译；只有
                # 这一项是真正的 UI 文案。删掉这个字面量会让译名退回英文。
                label = _('System')
                suffix = _system_language_suffix()
                if suffix:
                    label = '{} ({})'.format(label, suffix)
                language_model.append(label)
            else:
                language_model.append(_(name))
        self.language_combo.set_model(language_model)
        group_language.add(self.language_combo)

        # 启动与欢迎页合并为一组：都是「打开应用时看到什么」的偏好，不再拆成
        # 两个单项组。
        # GNOME 惯例是直接恢复上次的工作状态，没有「会话模式」可选。这里只
        # 留一个开关覆盖唯一的例外：想留着文档但下次启动不重开（关掉所有
        # 文档再退出本来就是空工作区，不需要为此再设一个模式）。
        group_startup = Adw.PreferencesGroup()
        group_startup.set_title(_('Startup and Welcome'))
        self.add(group_startup)

        self.option_restore_last_session = Adw.SwitchRow()
        self.option_restore_last_session.set_title(_('Reopen Documents From Last Time'))
        self.option_restore_last_session.set_subtitle(
            _('Otherwise NeoSetzer starts with an empty workspace'))
        group_startup.add(self.option_restore_last_session)

        # 欢迎页「最近文档」区块的显隐开关。原先它是汉堡菜单 Recent Documents
        # 子菜单里的一个勾选项——一个持久显示偏好挤在文件列表里，既不好找也
        # 不属于那个列表的语境。欢迎页标题行保留就地切换按钮，这里补上
        # 偏好设置里的常驻入口（标签页模式下也能改）。
        self.option_show_recent_documents = Adw.SwitchRow()
        self.option_show_recent_documents.set_title(_('Show Recent Documents'))
        self.option_show_recent_documents.set_subtitle(
            _('List recently opened documents on the welcome page'))
        group_startup.add(self.option_show_recent_documents)

        # 两个面板宽度滑杆相邻成组：此前分别埋在 Preview / Sidebar 两组里，
        # 中间隔着四条 PDF 选项，便于一起调整的布局设置被拆散。
        group_layout = Adw.PreferencesGroup()
        group_layout.set_title(_('Layout'))
        self.add(group_layout)

        self.preview_width_scale = Gtk.Scale.new_with_range(
            Gtk.Orientation.HORIZONTAL,
            PREVIEW_MIN_FRACTION * 100, PREVIEW_MAX_FRACTION * 100, 1)
        self.preview_width_scale.set_valign(Gtk.Align.CENTER)
        self.preview_width_scale.set_hexpand(True)
        self.preview_width_scale.set_draw_value(True)
        self.preview_width_scale.set_value_pos(Gtk.PositionType.RIGHT)
        self.preview_width_scale.add_mark(50, Gtk.PositionType.BOTTOM, None)
        self.preview_width_row = Adw.ActionRow()
        self.preview_width_row.set_title(_('Preview Sidebar Width'))
        self.preview_width_row.set_subtitle(_('Percentage of the window width allocated to the PDF preview'))
        self.preview_width_row.add_suffix(self.preview_width_scale)
        group_layout.add(self.preview_width_row)

        self.sidebar_width_scale = Gtk.Scale.new_with_range(
            Gtk.Orientation.HORIZONTAL,
            SIDEBAR_MIN_FRACTION * 100, SIDEBAR_MAX_FRACTION * 100, 1)
        self.sidebar_width_scale.set_valign(Gtk.Align.CENTER)
        self.sidebar_width_scale.set_hexpand(True)
        self.sidebar_width_scale.set_draw_value(True)
        self.sidebar_width_scale.set_value_pos(Gtk.PositionType.RIGHT)
        self.sidebar_width_scale.add_mark(20, Gtk.PositionType.BOTTOM, None)
        self.sidebar_width_row = Adw.ActionRow()
        self.sidebar_width_row.set_title(_('Sidebar Width'))
        self.sidebar_width_row.set_subtitle(_('Percentage of the window width allocated to the sidebar'))
        self.sidebar_width_row.add_suffix(self.sidebar_width_scale)
        group_layout.add(self.sidebar_width_row)

        group_preview = Adw.PreferencesGroup()
        group_preview.set_title(_('PDF Preview'))
        self.add(group_preview)

        # 预览 PDF 配色随主题：深色模式下把 PDF 前景/背景重着色以匹配编辑器
        # 深浅色（recolor_pdf）。该值在 preview 工具栏有快速切换按钮，此处暴露
        # 为偏好以便持久化与重置。
        self.option_recolor_pdf = Adw.SwitchRow()
        # 副标题与标题同一句话，纯复述，删（HIG：不为开关写复述性副标题）。
        self.option_recolor_pdf.set_title(_('Match PDF Colors to Theme'))
        group_preview.add(self.option_recolor_pdf)

        self.option_pdf_single_page = Adw.SwitchRow()
        self.option_pdf_single_page.set_title(_('Single Page View'))
        self.option_pdf_single_page.set_subtitle(
            _('Show one PDF page at a time instead of scrolling through all pages'))
        group_preview.add(self.option_pdf_single_page)

        # 单击 PDF 预览里的元素（图片 / 公式 / 浮动体）显示块选框。
        self.option_pdf_block_selection = Adw.SwitchRow()
        self.option_pdf_block_selection.set_title(_('Select PDF Elements on Click'))
        self.option_pdf_block_selection.set_subtitle(
            _('Highlight a figure, formula, or table when clicked in the preview'))
        group_preview.add(self.option_pdf_block_selection)

        self.option_preview_zoom = Adw.ComboRow()
        # 标题限定新文档，副标题说明已有文档的独立记忆；四档模式的差异
        # 说明保留在 tooltip（Fit width 与 Fit text width 不看说明分不清）。
        self.option_preview_zoom.set_title(_('Default zoom for new documents'))
        self.option_preview_zoom.set_subtitle(_(
            'Existing documents keep their remembered zoom'))
        self.option_preview_zoom.set_tooltip_text(_(
            'Zoom mode used when a document has no remembered preview zoom. '
            'Fit width fills the preview width; Fit text width fits the text column; '
            'Fit height fills the preview height; Manual starts at 100%.'))
        zoom_model = Gtk.StringList.new([
            _('Fit width'),
            _('Fit text width'),
            _('Fit height'),
            _('Manual (100%)'),
        ])
        self.option_preview_zoom.set_model(zoom_model)
        group_preview.add(self.option_preview_zoom)

        # ---- AI 代理设置（自 Build System 页迁入：AI Fix / Agent 终端按钮等
        #      多个入口共用的配置）。置于 Tutorial/Backup 之前——功能配置区
        #      在前，备份/重置等档案性操作统一放页面末尾。----
        group_ai_main = Adw.PreferencesGroup()
        group_ai_main.set_title(_('AI Settings'))
        self.add(group_ai_main)

        self.option_enabled = Adw.SwitchRow()
        self.option_enabled.set_title(_('Enable AI Agent'))
        self.option_enabled.set_subtitle(_('Enables AI Fix in the build log dialog and the agent terminal button in the header bar'))
        group_ai_main.add(self.option_enabled)

        self.option_embedded_terminal = Adw.SwitchRow()
        self.option_embedded_terminal.set_title(_('Embed Agent Terminal in the Sidebar'))
        from setzer.ai_fix.agent_session import VTE_AVAILABLE
        if VTE_AVAILABLE:
            self.option_embedded_terminal.set_subtitle(
                _('Run the agent in the AI Agent sidebar page and keep one session across sends'))
        else:
            self.option_embedded_terminal.set_subtitle(
                _('Embedded terminal (VTE) is not available on this system; an external terminal is used instead'))
        group_ai_main.add(self.option_embedded_terminal)

        self.option_tool = Adw.ComboRow()
        self.option_tool.set_title(_('Active agent tool'))
        self.option_tool.set_subtitle(_('Used by AI Fix and the agent terminal'))
        group_ai_main.add(self.option_tool)

        self.option_terminal_cmd = Adw.EntryRow()
        # EntryRow 没有 subtitle 槽位："(optional)" 与自动检测说明只能走
        # tooltip（合并为一条，避免拆两条悬停提示）。
        self.option_terminal_cmd.set_title(_('Terminal command'))
        self.option_terminal_cmd.set_tooltip_text(install_guide.terminal_command_tooltip())
        group_ai_main.add(self.option_terminal_cmd)

        self.agent_tools_row = Adw.ActionRow()
        self.agent_tools_row.set_title(_('Agent Tools'))
        self.agent_tools_row.set_activatable(True)
        arrow = Gtk.Image.new_from_icon_name('go-next-symbolic')
        arrow.set_valign(Gtk.Align.CENTER)
        arrow.add_css_class('dimmed')
        self.agent_tools_row.add_suffix(arrow)
        group_ai_main.add(self.agent_tools_row)

        self.annotation_presets_row = Adw.ActionRow()
        self.annotation_presets_row.set_title(_('Annotation Presets'))
        self.annotation_presets_row.set_subtitle(
            _('Custom instructions for AI annotations and selected text'))
        self.annotation_presets_row.set_activatable(True)
        preset_arrow = Gtk.Image.new_from_icon_name('go-next-symbolic')
        preset_arrow.set_valign(Gtk.Align.CENTER)
        preset_arrow.add_css_class('dimmed')
        self.annotation_presets_row.add_suffix(preset_arrow)
        group_ai_main.add(self.annotation_presets_row)

        self.pdf_annotation_images_row = Adw.ComboRow()
        self.pdf_annotation_images_row.set_title(_('PDF annotation images'))
        self.pdf_annotation_images_row.set_subtitle(
            _('Attach a rendered image of the PDF selection to the annotation'))
        pdf_image_model = Gtk.StringList()
        for label in (_('Off'), _('Area and image blocks'),
                      _('All PDF selections')):
            pdf_image_model.append(label)
        self.pdf_annotation_images_row.set_model(pdf_image_model)
        group_ai_main.add(self.pdf_annotation_images_row)

        # AI 设置独立重置按钮（通用页自身的 reset_button 不含 AI 项）。
        # 做成卡片内的 ActionRow，与 Backup and Restore 的操作行同形态：
        # 裸 Gtk.Button 直接加进 PreferencesGroup 会被排到圆角卡片外，
        # 与卡片下沿贴得过近，看起来像错位间距。
        # 重置不是立即执行的破坏操作；确认对话框中的最终响应再使用 destructive。
        self.ai_reset_row = Adw.ActionRow()
        self.ai_reset_row.set_title(_('Reset AI Settings'))
        self.ai_reset_button = Gtk.Button(label=_('Reset'))
        self.ai_reset_button.set_valign(Gtk.Align.CENTER)
        self.ai_reset_row.add_suffix(self.ai_reset_button)
        self.ai_reset_row.set_activatable_widget(self.ai_reset_button)
        group_ai_main.add(self.ai_reset_row)

        # 受信任项目独立成组：其 Git Write Operations 与 AI 无关，不应归入 AI 设置。
        group_security = Adw.PreferencesGroup()
        group_security.set_title(_('Security'))
        self.add(group_security)

        self.trusted_dirs_row = Adw.ActionRow()
        self.trusted_dirs_row.set_title(_('Trusted Projects'))
        self.trusted_dirs_row.set_subtitle(_(
            'Manage AI prompts and Git write-operation trust'))
        self.trusted_dirs_row.set_activatable(True)
        arrow = Gtk.Image.new_from_icon_name('go-next-symbolic')
        arrow.set_valign(Gtk.Align.CENTER)
        arrow.add_css_class('dimmed')
        self.trusted_dirs_row.add_suffix(arrow)
        group_security.add(self.trusted_dirs_row)

        # —— TeXWerk 协作：独立于编译工具链与 AI 设置，属应用级协作功能 ——
        group_texwerk = Adw.PreferencesGroup()
        group_texwerk.set_title(_('TeXWerk Live Collaboration'))
        group_texwerk.set_description(_(
            'Share your current project folder for real-time browser editing via TeXWerk. '
            'Your folder stays in place. Install TeXWerk yourself; NeoSetzer only starts it.'))
        self.group_texwerk = group_texwerk
        self.add(group_texwerk)

        self.option_collab_enabled = Adw.SwitchRow()
        self.option_collab_enabled.set_title(_('Enable Live Collaboration'))
        self.option_collab_enabled.set_subtitle(
            _('Show Collaboration in the sidebar, Share Project in the menu and the header share button. Off hides every entry and stops active sharing.'))
        group_texwerk.add(self.option_collab_enabled)

        self.option_collab_auto_start = Adw.SwitchRow()
        self.option_collab_auto_start.set_title(_('Start Live Collaboration on Launch'))
        self.option_collab_auto_start.set_subtitle(
            _('Automatically start sharing the restored project on launch, just like pressing Start Sharing.'))
        group_texwerk.add(self.option_collab_auto_start)

        self.option_texwerk_directory = Adw.EntryRow()
        self.option_texwerk_directory.set_title(_('TeXWerk checkout folder'))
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
        self.option_texwerk_user_name.set_title(_('Collaboration display name'))
        self.option_texwerk_user_name.set_tooltip_text(
            _('Name shown next to your cursor in TeXWerk. Leave empty to use your account name.'))
        group_texwerk.add(self.option_texwerk_user_name)

        self.option_texwerk_share_scope = Adw.ComboRow()
        self.option_texwerk_share_scope.set_title(_('Share link reachability'))
        self.option_texwerk_share_scope.set_subtitle(
            _('Anyone with the link can edit without a password'))
        scope_model = Gtk.StringList()
        # 选项文案必须短到能在行尾完整显示：下拉框值列宽度由选中项决定，
        # 文案过长会被省略号截断（完整语义见行 tooltip）。
        scope_model.append(_('LAN / same network'))
        scope_model.append(_('Tailscale network'))
        scope_model.append(_('This computer only'))
        self.option_texwerk_share_scope.set_model(scope_model)
        group_texwerk.add(self.option_texwerk_share_scope)

        self.option_texwerk_share_port = Adw.SpinRow()
        self.option_texwerk_share_port.set_title(_('Fixed share port'))
        self.option_texwerk_share_port.set_subtitle(
            _('0 = auto (starts at 5810); set 1024-65535 so bookmarks never break. Applies next start.'))
        port_adjustment = Gtk.Adjustment(
            value=0, lower=0, upper=65535, step_increment=1, page_increment=10)
        self.option_texwerk_share_port.set_adjustment(port_adjustment)
        self.option_texwerk_share_port.set_digits(0)
        self.option_texwerk_share_port.set_numeric(True)
        group_texwerk.add(self.option_texwerk_share_port)

        self.option_texwerk_web_compile = Adw.ComboRow()
        self.option_texwerk_web_compile.set_title(_('Web compile requests (fork)'))
        self.option_texwerk_web_compile.set_subtitle(
            _('How browser compile requests are handled'))
        wc_model = Gtk.StringList()
        # 短标签 + tooltip 说明：值列宽度有限，长文案会被省略号截断。
        wc_model.append(_('Automatic'))
        wc_model.append(_('Ask me first'))
        wc_model.append(_('Disabled'))
        self.option_texwerk_web_compile.set_model(wc_model)
        group_texwerk.add(self.option_texwerk_web_compile)

        # ---- 引导入口（首次引导 / Flatpak 设置与疑难解答）----
        group_tutorial = Adw.PreferencesGroup()
        self.add(group_tutorial)

        self.show_again_row = Adw.ActionRow()
        if sandbox.is_flatpak():
            # 名字带 Flatpak 暗示：老用户手动重开时，这里不是“再看一遍
            # 欢迎词”，而是安装与排障入口。
            group_tutorial.set_title(_('Flatpak Setup and Troubleshooting'))
            self.show_again_row.set_title(_('Open the Flatpak Setup Guide'))
            self.show_again_row.set_subtitle(_(
                'TeX Live, PhiTeX, project folders, host tools and known differences'))
        else:
            group_tutorial.set_title(_('Getting Started'))
            self.show_again_row.set_title(_('Open the Getting-Started Guide'))
        self.show_again_button = Gtk.Button(label=_('Open'))
        self.show_again_button.set_valign(Gtk.Align.CENTER)
        self.show_again_row.add_suffix(self.show_again_button)
        self.show_again_row.set_activatable_widget(self.show_again_button)
        group_tutorial.add(self.show_again_row)

        # backup and restore（来自 Settings Data 页）
        group_backup = Adw.PreferencesGroup()
        group_backup.set_title(_('Backup and Restore'))
        group_backup.set_description(_('Export your preferences and keyboard shortcuts to a file, or import them on another machine'))
        self.add(group_backup)

        self.export_row = Adw.ActionRow()
        self.export_row.set_title(_('Export Settings'))
        self.option_export = Gtk.Button(label=_('Export'))
        self.option_export.set_valign(Gtk.Align.CENTER)
        self.export_row.add_suffix(self.option_export)
        self.export_row.set_activatable_widget(self.option_export)
        group_backup.add(self.export_row)

        self.import_row = Adw.ActionRow()
        self.import_row.set_title(_('Import Settings'))
        self.option_import = Gtk.Button(label=_('Import'))
        self.option_import.set_valign(Gtk.Align.CENTER)
        self.import_row.add_suffix(self.option_import)
        self.import_row.set_activatable_widget(self.option_import)
        group_backup.add(self.import_row)

        self.reset_all_row = Adw.ActionRow()
        self.reset_all_row.set_title(_('Reset All Preferences'))
        self.option_reset_all = Gtk.Button(label=_('Reset'))
        self.option_reset_all.set_valign(Gtk.Align.CENTER)
        self.reset_all_row.add_suffix(self.option_reset_all)
        self.reset_all_row.set_activatable_widget(self.option_reset_all)
        group_backup.add(self.reset_all_row)

        # 通用页自身的重置入口：与「Reset All Preferences」同形态同组相邻，
        # 标题写明范围，不额外挂一个卡片外的浮动按钮。
        self.reset_general_row = Adw.ActionRow()
        self.reset_general_row.set_title(_('Reset General Settings'))
        self.reset_button = Gtk.Button(label=_('Reset'))
        self.reset_button.set_valign(Gtk.Align.CENTER)
        self.reset_general_row.add_suffix(self.reset_button)
        self.reset_general_row.set_activatable_widget(self.reset_button)
        group_backup.add(self.reset_general_row)

    def set_agent_tools_summary(self, count):
        self.agent_tools_row.set_subtitle(
            ngettext('{count} tool', '{count} tools', count).format(count=count))

    def set_annotation_presets_summary(self, count):
        self.annotation_presets_row.set_subtitle(
            ngettext('{count} instruction preset', '{count} instruction presets',
                     count).format(count=count))

    def set_trusted_dirs_summary(self, count):
        if count <= 0:
            subtitle = _('No trusted locations')
        else:
            subtitle = ngettext(
                '{count} trusted location', '{count} trusted locations',
                count).format(count=count)
        self.trusted_dirs_row.set_subtitle(subtitle)


class TrustedDirsListGroup(Adw.PreferencesGroup):
    '''One trust category with an add action and independently scoped rows.'''

    def __init__(self, title, description, setting_key):
        Adw.PreferencesGroup.__init__(self)
        self.set_title(title)
        self.set_description(description)
        self.setting_key = setting_key
        self.add_button = Gtk.Button.new_from_icon_name('list-add-symbolic')
        self.add_button.set_tooltip_text(_('Add Trusted Location'))
        a11y.label_widget(self.add_button, _('Add Trusted Location'))
        self.add_button.set_valign(Gtk.Align.CENTER)
        self.set_header_suffix(self.add_button)


class TrustedDirsListPage(Adw.NavigationPage):
    '''Secondary preferences page for all trust categories.'''

    def __init__(self, groups):
        Adw.NavigationPage.__init__(self)
        self.set_title(_('Trusted Projects'))

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        header.set_show_back_button(True)
        header.set_title_widget(Adw.WindowTitle(title=_('Trusted Projects')))
        toolbar.add_top_bar(header)

        page = create_scaled_preferences_page()
        for group in groups:
            page.add(group)
        toolbar.set_content(page)
        self.set_child(toolbar)


class AgentToolsListGroup(Adw.PreferencesGroup):
    '''Full agent tool list, shown on its own navigation page.'''

    def __init__(self):
        Adw.PreferencesGroup.__init__(self)
        self.set_title(_('Tool Library'))
        self.set_description(_(
            'Built-in presets can be edited but not removed. Add a custom '
            'tool to integrate other Agent CLIs.'))

        self.add_button = Gtk.Button.new_from_icon_name('list-add-symbolic')
        self.add_button.set_tooltip_text(_('Add a Custom Tool'))
        a11y.label_widget(self.add_button, _('Add a Custom Tool'))
        self.add_button.set_valign(Gtk.Align.CENTER)
        self.set_header_suffix(self.add_button)


class AgentToolsListPage(Adw.NavigationPage):
    '''Secondary preferences page that owns the full agent tool list.'''

    def __init__(self, group):
        Adw.NavigationPage.__init__(self)
        self.set_title(_('Agent Tools'))

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        header.set_show_back_button(True)
        header.set_title_widget(Adw.WindowTitle(title=_('Agent Tools')))
        toolbar.add_top_bar(header)

        page = create_scaled_preferences_page()
        page.add(group)
        toolbar.set_content(page)
        self.set_child(toolbar)


class AnnotationPresetsListGroup(Adw.PreferencesGroup):
    '''Manage built-in and custom annotation instruction presets.'''

    def __init__(self):
        Adw.PreferencesGroup.__init__(self)
        self.set_title(_('Instruction Library'))
        self.set_description(_(
            'Presets can be edited or removed. Deleting a preset turns existing '
            'annotations using it into custom requests and keeps their comments.'))

        self.add_button = Gtk.Button.new_from_icon_name('list-add-symbolic')
        self.add_button.set_tooltip_text(_('Add Annotation Preset'))
        a11y.label_widget(self.add_button, _('Add Annotation Preset'))
        self.add_button.set_valign(Gtk.Align.CENTER)
        self.set_header_suffix(self.add_button)


class AnnotationPresetsListPage(Adw.NavigationPage):
    '''Secondary preferences page that owns annotation presets.'''

    def __init__(self, group):
        Adw.NavigationPage.__init__(self)
        self.set_title(_('Annotation Presets'))

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        header.set_show_back_button(True)
        header.set_title_widget(
            Adw.WindowTitle(title=_('Annotation Presets')))
        toolbar.add_top_bar(header)

        page = create_scaled_preferences_page()
        page.add(group)
        # 与其余偏好页的重置/恢复入口同形态：卡片内 ActionRow + 按钮后缀，
        # 避免裸 Gtk.Button 浮在组卡片下方造成错位间距。
        self.restore_group = Adw.PreferencesGroup()
        self.restore_row = Adw.ActionRow()
        self.restore_row.set_title(_('Restore Missing Built-ins'))
        self.restore_button = Gtk.Button(label=_('Restore'))
        self.restore_button.set_valign(Gtk.Align.CENTER)
        self.restore_row.add_suffix(self.restore_button)
        self.restore_row.set_activatable_widget(self.restore_button)
        self.restore_group.add(self.restore_row)
        page.add(self.restore_group)
        toolbar.set_content(page)
        self.set_child(toolbar)


class AnnotationPresetDialog(object):
    '''Add or edit one annotation instruction preset.'''

    def __init__(self, main_window, preset=None):
        self.main_window = main_window
        self._on_save_cb = None
        self.view = Adw.Dialog()
        self.view.set_title(
            _('Edit Annotation Preset') if preset is not None
            else _('Add Annotation Preset'))
        # M 档 600：名称行 + 只读开关 + 多行指令；高度容纳约 8 行文本。
        self.view.set_content_width(UIZoomManager.scale_px(600))
        self.view.set_content_height(UIZoomManager.scale_px(440))

        headerbar = Adw.HeaderBar()
        headerbar.set_show_start_title_buttons(False)
        headerbar.set_show_end_title_buttons(False)
        toolbar = Adw.ToolbarView()
        toolbar.add_top_bar(headerbar)

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=UIZoomManager.scale_px(12))
        content.set_margin_top(UIZoomManager.scale_px(12))
        content.set_margin_bottom(UIZoomManager.scale_px(12))
        content.set_margin_start(UIZoomManager.scale_px(12))
        content.set_margin_end(UIZoomManager.scale_px(12))
        toolbar.set_content(content)
        self.view.set_child(toolbar)

        self.cancel_button = Gtk.Button(label=_('Cancel'))
        headerbar.pack_start(self.cancel_button)
        self.save_button = Gtk.Button(label=_('Save'))
        self.save_button.add_css_class('suggested-action')
        headerbar.pack_end(self.save_button)
        self.view.set_default_widget(self.save_button)

        group = Adw.PreferencesGroup()
        content.append(group)
        self.name_entry = Adw.EntryRow()
        self.name_entry.set_title(_('Preset name'))
        self.name_entry.set_activates_default(True)
        group.add(self.name_entry)

        self.read_only_row = Adw.SwitchRow()
        self.read_only_row.set_title(_('Answer in Chat Only'))
        self.read_only_row.set_subtitle(
            _('Do not let the agent edit, create, delete or write files'))
        group.add(self.read_only_row)

        instruction_label = Gtk.Label(label=_('Instruction'))
        instruction_label.set_halign(Gtk.Align.START)
        instruction_label.add_css_class('heading')
        content.append(instruction_label)

        self.instruction_view = Gtk.TextView()
        self.instruction_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.instruction_view.set_accepts_tab(False)
        content.append(create_text_input_card(
            self.instruction_view, min_height=150, hexpand=True, vexpand=True))

        if preset is not None:
            self.name_entry.set_text(preset.get('name') or '')
            reference = preset.get('id') or preset.get('name')
            self.read_only_row.set_active(annotation_preset_is_read_only(
                [preset], reference))
            self.instruction_view.get_buffer().set_text(
                preset.get('instruction') or '')

        self.cancel_button.connect('clicked', lambda button: self.view.close())
        self.save_button.connect('clicked', self._on_save_clicked)
        self.name_entry.connect(
            'notify::text', lambda entry, pspec: self._update_save_sensitivity())
        self.instruction_view.get_buffer().connect(
            'changed', lambda buffer: self._update_save_sensitivity())
        self._update_save_sensitivity()

    def present_for(self, on_save):
        self._on_save_cb = on_save
        self.view.present(self.main_window)

    def _instruction_text(self):
        buffer = self.instruction_view.get_buffer()
        start, end = buffer.get_bounds()
        return buffer.get_text(start, end, False).strip()

    def _update_save_sensitivity(self):
        name = self.name_entry.get_text().strip()
        self.save_button.set_sensitive(bool(name and self._instruction_text()))
        if name:
            self.name_entry.remove_css_class('error')

    def _on_save_clicked(self, button):
        name = self.name_entry.get_text().strip()
        instruction = self._instruction_text()
        if not name or not instruction:
            self._update_save_sensitivity()
            return
        updated = {
            'name': name,
            'instruction': instruction,
            'read_only': self.read_only_row.get_active(),
        }
        callback = self._on_save_cb
        if callback is not None and callback(updated) is False:
            self.name_entry.add_css_class('error')
            return
        self._on_save_cb = None
        self.view.close()


class AddCustomToolDialog(object):
    '''Add or edit an Agent tool.

    模板字段使用 shell 风格引号拆分（如 `claude --prompt "{prompt}"`），
    保存为 argv list；已有列表按同样规则无损回填。
    '''

    def __init__(self, main_window, tool=None, existing_names=None):
        self.main_window = main_window
        self._tool = copy.deepcopy(tool) if isinstance(tool, dict) else None
        self._original_name = None if tool is None else tool.get('name')
        self._existing_names = list(existing_names or [])
        self._is_builtin = bool(
            tool and (tool.get('builtin', False)
                      or tool.get('name') in builtin_names()))
        self.view = Adw.Dialog()
        self.view.set_title(_('Edit Tool') if tool is not None else _('Add Tool'))
        # 宽度 480 = §6.5 特例：四条单行 EntryRow 的窄表单，M 档 600 会把
        # 行拉成空条（长提示文案走 tooltip，不撑行宽）。高度 440：四行 +
        # 内置名称说明/校验错误行 + 头尾控件。
        self.view.set_content_width(UIZoomManager.scale_px(480))
        self.view.set_content_height(UIZoomManager.scale_px(440))

        headerbar = Adw.HeaderBar()
        headerbar.set_show_start_title_buttons(False)
        headerbar.set_show_end_title_buttons(False)
        toolbar = Adw.ToolbarView()
        toolbar.add_top_bar(headerbar)
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=UIZoomManager.scale_px(12))
        content.set_margin_top(UIZoomManager.scale_px(12))
        content.set_margin_bottom(UIZoomManager.scale_px(12))
        content.set_margin_start(UIZoomManager.scale_px(12))
        content.set_margin_end(UIZoomManager.scale_px(12))
        toolbar.set_content(content)
        self.view.set_child(toolbar)

        # 取消 / 保存
        self.cancel_button = Gtk.Button(label=_('Cancel'))
        headerbar.pack_start(self.cancel_button)

        self.save_button = Gtk.Button(label=_('Save'))
        self.save_button.add_css_class('suggested-action')
        headerbar.pack_end(self.save_button)
        # Return 激活主确认（docs/ui-guidelines.md §6.2）。
        self.view.set_default_widget(self.save_button)

        # 表单字段
        group = Adw.PreferencesGroup()
        content.append(group)

        self.name_entry = Adw.EntryRow()
        self.name_entry.set_title(_('Tool name (unique)'))
        self.name_entry.set_editable(not self._is_builtin)
        group.add(self.name_entry)

        self.name_hint_label = Gtk.Label()
        self.name_hint_label.set_xalign(0)
        self.name_hint_label.set_wrap(True)
        self.name_hint_label.add_css_class('dimmed')
        self.name_hint_label.set_margin_start(UIZoomManager.scale_px(12))
        self.name_hint_label.set_margin_end(UIZoomManager.scale_px(12))
        self.name_hint_label.set_margin_top(UIZoomManager.scale_px(6))
        self.name_hint_label.set_margin_bottom(UIZoomManager.scale_px(6))
        self.name_hint_label.set_text(
            _('Built-in tool names cannot be renamed'))
        self.name_hint_row = Adw.PreferencesRow()
        self.name_hint_row.set_activatable(False)
        self.name_hint_row.set_child(self.name_hint_label)
        self.name_hint_row.set_visible(self._is_builtin)
        group.add(self.name_hint_row)

        self.exec_entry = Adw.EntryRow()
        self.exec_entry.set_title(_('Executable (such as aider)'))
        group.add(self.exec_entry)

        self.headed_entry = Adw.EntryRow()
        self.headed_entry.set_title(_('Headed command template'))
        self.headed_entry.set_tooltip_text(
            _('Shell-style arguments; quote values containing spaces or use '
              '"" for an empty argument. Use {prompt} / {file} / {cwd} as '
              'placeholders. Example: aider --message {prompt} '
              '--no-auto-commits. If left blank or without {prompt}, the '
              'prompt is copied to clipboard.'))
        group.add(self.headed_entry)

        self.message_entry = Adw.EntryRow()
        self.message_entry.set_title(_('Commit message template (optional)'))
        self.message_entry.set_tooltip_text(
            _('One-shot command that prints only the commit message and exits. '
              'Use {prompt} as placeholder. Example: pi --print --no-tools {prompt}. '
              'Leave blank to disable AI-generated commit messages for this tool.'))
        group.add(self.message_entry)

        self.error_label = Gtk.Label()
        self.error_label.set_xalign(0)
        self.error_label.set_wrap(True)
        self.error_label.add_css_class('error')
        self.error_label.set_margin_start(UIZoomManager.scale_px(12))
        self.error_label.set_margin_end(UIZoomManager.scale_px(12))
        self.error_label.set_margin_top(UIZoomManager.scale_px(6))
        self.error_label.set_margin_bottom(UIZoomManager.scale_px(6))
        self.error_label.set_text('')
        self.error_row = Adw.PreferencesRow()
        self.error_row.set_activatable(False)
        self.error_row.set_child(self.error_label)
        self.error_row.set_visible(False)
        group.add(self.error_row)

        if tool is not None:
            self.name_entry.set_text(tool.get('name') or '')
            self.exec_entry.set_text(tool.get('executable') or '')
            headed = tool.get('headed_template') or []
            message = tool.get('message_template') or []
            self.headed_entry.set_text(agent_runner.join_command_template(headed))
            self.message_entry.set_text(agent_runner.join_command_template(message))

        self._on_save_cb = None
        # EntryRow 内 Return 直通弹窗主按钮（Adw.EntryRow 自带
        # activates-default，docs/ui-guidelines.md §6.2）。
        for entry in (self.name_entry, self.exec_entry, self.headed_entry,
                      self.message_entry):
            entry.set_activates_default(True)
        self.cancel_button.connect('clicked', lambda b: self.view.close())
        self.save_button.connect('clicked', self._on_save_clicked)
        for entry in (self.name_entry, self.exec_entry, self.headed_entry,
                      self.message_entry):
            entry.connect(
                'notify::text',
                lambda changed_entry, pspec: self._clear_entry_error(changed_entry))

    def _clear_entry_error(self, entry):
        if not entry.has_css_class('error'):
            return
        entry.remove_css_class('error')
        self.error_row.set_visible(False)

    def _show_error(self, entry, message):
        entry.add_css_class('error')
        self.error_label.set_text(message)
        self.error_row.set_visible(True)

    def _name_is_duplicate(self, name):
        return name in self._existing_names and name != self._original_name

    def present_for(self, on_save):
        self._on_save_cb = on_save
        self.view.present(self.main_window)

    def _on_save_clicked(self, button):
        name = self.name_entry.get_text().strip()
        executable = self.exec_entry.get_text().strip()
        headed_text = self.headed_entry.get_text()
        message_text = self.message_entry.get_text()

        for entry in (self.name_entry, self.exec_entry, self.headed_entry,
                      self.message_entry):
            entry.remove_css_class('error')
        self.error_row.set_visible(False)

        if not name:
            self._show_error(self.name_entry, _('Enter a tool name'))
            return
        if not executable:
            self._show_error(self.exec_entry, _('Enter an executable name'))
            return
        if self._name_is_duplicate(name):
            self._show_error(
                self.name_entry, _('A tool with this name already exists'))
            return

        templates = {}
        for field, text, entry, label in (
                ('headed_template', headed_text, self.headed_entry,
                 _('Headed command template')),
                ('message_template', message_text, self.message_entry,
                 _('Commit message template'))):
            try:
                arguments = agent_runner.validate_command_template(
                    agent_runner.split_command_template(text))
            except ValueError:
                self._show_error(
                    entry,
                    _('{field} contains an invalid quoted argument').format(
                        field=label))
                return
            templates[field] = arguments

        tool = agent_runner.edited_tool_config(
            self._tool, name, executable,
            templates['headed_template'] or [executable],
            templates['message_template'])
        cb = self._on_save_cb
        if cb is not None and cb(tool) is False:
            # 配置可能在对话框打开期间变化；保留输入并说明保存未完成。
            self._show_error(
                self.name_entry, _('A tool with this name already exists'))
            return
        self._on_save_cb = None
        self.view.close()
