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
# along with this program; if not, write to the Free Software
# Foundation, Inc., 51 Franklin Street, Fifth Floor, Boston, MA 02110-1301 USA

import os
from xml.etree import ElementTree

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
gi.require_version('GtkSource', '5')
from gi.repository import Gtk, Gdk, Adw, GLib
from gi.repository import GtkSource
from gi.repository import Pango

from setzer.app.ui_zoom import UIZoomManager

from setzer.app.service_locator import ServiceLocator
from setzer.helpers import install_prompts
from setzer.helpers import toast as toast_helpers
from setzer.helpers.clamp import scale_adw_clamps
from setzer.app.font_manager import FontManager
from setzer.document.spellchecking.spellchecking import SpellChecker
from setzer.document.chktex.chktex import ChktexLinter
from setzer.dialogs.preferences.pages.page_snippets import SnippetsGroupView


# 编辑器配色方案预览样例：用 LaTeX 代码（而非 Markdown），因为 Setzer 是
# LaTeX 编辑器。样例刻意覆盖 latex.lang 的多种高亮样式——注释、文档/宏包
# 命令、章节、文本格式命令、verbatim、环境、行内/独立公式、数学命令、
# 上下标、特殊字符——以便配色方案预览能充分展示各语法元素的配色。
LATEX_PREVIEW_TEXT = (
    '% Sample LaTeX document\n'
    '\\documentclass{article}\n'
    '\\usepackage{amsmath}\n'
    '\\section{Introduction}\n'
    'Text \\textbf{bold}, \\emph{italic} and\n'
    '\\verb|code| inline.\n'
    '\\begin{equation}\n'
    '  E = mc^2 + \\alpha_i\n'
    '\\end{equation}\n'
)

# 预览样例表（按语言 ID 索引）；当前仅 LaTeX 一项，预留扩展。
LANG_PREVIEWS = {
    'latex': LATEX_PREVIEW_TEXT,
}

# 配色网格白名单：只列出辨识度高、常用的经典方案（按浅色→深色排序），
# 其余系统方案（如 iotas-* 家族的 17 个变体）预览几乎无差别，不再列出。
# 白名单之外、但位于用户自定义 themes 目录（~/.config/.../themes）下的
# 方案仍会追加列出，见 populate_scheme_flowbox()。
SCHEME_WHITELIST = (
    'classic', 'kate', 'tango', 'Yaru', 'solarized-light',   # 浅色
    'cobalt', 'oblivion', 'Yaru-dark', 'solarized-dark',     # 深色
)


def _scheme_id_from_xml(path):
    '''从 style-scheme XML 提取 id；解析失败或无 id 返回 None（跳过坏文件）。'''
    try:
        root = ElementTree.parse(path).getroot()
    except (OSError, ElementTree.ParseError):
        return None
    return root.get('id')


class PageEditor(object):

    def __init__(self, preferences, settings, main_window=None):
        self.view = PageEditorView()
        self.preferences = preferences
        self.settings = settings
        self.main_window = main_window
        self._flowbox_previews = []  # (GtkSource.StyleSchemePreview, scheme_id_or_'')
        # 用户点击网格 tile 时（on_scheme_activated）会写回设置并同步触发
        # settings_changed；为避免该回调重建整个网格造成闪烁，临时屏蔽重建。
        self._suppress_scheme_rebuild = False
        # 主题变化触发的网格重建统一去抖推迟到 idle（见 queue_scheme_grid_
        # rebuild 注释），此标志避免同一主题变化堆叠多个 idle 回调。
        self._scheme_grid_rebuild_pending = False
        # 预览 buffer 与配色网格只服务可见页，首次 map 时构建：
        # 首开对话框时 Editor 不是落地页，这两项约占首开耗时的主要部分。
        self._content_built = False
        self._style_manager_handler_id = None

    def init(self):
        self.view.reset_button.connect('clicked', self.on_reset_clicked)

        # 编辑器配色方案（复刻 gnome-text-editor Appearance 分组）：
        # 顶部 Markdown 预览 + 方案平铺网格。仅列与当前 Adw 主题同深浅的方案。
        self.view.scheme_flowbox.connect('child-activated', self.on_scheme_activated)
        # 预览 buffer / 网格推迟到页面首次 map 时构建（见 _ensure_content_built）。
        self.view.connect('map', self._on_view_mapped)
        # 系统主题（或「System」模式下 OS 深浅）变化时重建网格候选与预览配色。
        # 不能同步重建：notify::dark 在 GTK 主题样式失效的同一布局周期内发出，
        # 此时 remove+insert FlowBox children 会残留旧 allocation，tile 瞬间
        # 变两倍高、滚动触发重新分配才恢复。推迟到 idle，待本帧布局结束后在
        # 干净周期里重建。视图跨 present 复用不销毁（preferences.py 持有
        # view），idle 回调访问控件安全。
        try:
            self._style_manager_handler_id = Adw.StyleManager.get_default().connect(
                'notify::dark', self.queue_scheme_grid_rebuild)
        except Exception:
            pass
        # 外部写回 editor_style_scheme（如 Appearance 页「Reset to Defaults」）
        # 时重建网格并刷新预览配色，保持 Editor 页网格与实际设置同步。
        self.settings.connect('settings_changed', self.on_settings_changed)

        self.view.option_spaces_instead_of_tabs.set_active(self.settings.get_value('preferences', 'spaces_instead_of_tabs'))
        self.view.option_spaces_instead_of_tabs.connect('notify::active', self.on_switch_toggled, 'spaces_instead_of_tabs')

        self.view.tab_width_spinbutton.set_property('value', self.settings.get_value('preferences', 'tab_width'))
        self.view.tab_width_spinbutton.connect('notify::value', self.preferences.spin_button_changed, 'tab_width')

        self.view.max_undo_levels_row.set_property('value', self.settings.get_value('preferences', 'max_undo_levels'))
        self.view.max_undo_levels_row.connect('notify::value', self.preferences.spin_button_changed, 'max_undo_levels')

        self.view.option_show_line_numbers.set_active(self.settings.get_value('preferences', 'show_line_numbers'))
        self.view.option_show_line_numbers.connect('notify::active', self.on_switch_toggled, 'show_line_numbers')

        self.view.option_show_overview_map.set_active(self.settings.get_value('preferences', 'show_overview_map'))
        self.view.option_show_overview_map.connect('notify::active', self.on_switch_toggled, 'show_overview_map')

        self.view.option_show_right_margin.set_active(self.settings.get_value('preferences', 'show_right_margin'))
        self.view.option_show_right_margin.connect('notify::active', self.on_switch_toggled, 'show_right_margin')

        self.view.right_margin_position_row.set_property('value', self.settings.get_value('preferences', 'right_margin_position'))
        self.view.right_margin_position_row.connect('notify::value', self.preferences.spin_button_changed, 'right_margin_position')

        self.view.option_show_shortcuts_bar.set_active(self.settings.get_value('preferences', 'show_shortcuts_bar'))
        self.view.option_show_shortcuts_bar.connect('notify::active', self.on_switch_toggled, 'show_shortcuts_bar')

        self.view.option_show_tab_bar.set_active(self.settings.get_value('preferences', 'show_tab_bar'))
        self.view.option_show_tab_bar.connect('notify::active', self.on_switch_toggled, 'show_tab_bar')

        self.view.option_line_wrapping.set_active(self.settings.get_value('preferences', 'enable_line_wrapping'))
        self.view.option_line_wrapping.connect('notify::active', self.on_switch_toggled, 'enable_line_wrapping')

        self.view.option_code_folding.set_active(self.settings.get_value('preferences', 'enable_code_folding'))
        self.view.option_code_folding.connect('notify::active', self.on_switch_toggled, 'enable_code_folding')

        self.view.option_math_hover_preview.set_active(self.settings.get_value('preferences', 'math_hover_preview'))
        self.view.option_math_hover_preview.connect('notify::active', self.on_switch_toggled, 'math_hover_preview')

        self.view.option_tikz_live_preview.set_active(self.settings.get_value('preferences', 'tikz_live_preview'))
        self.view.option_tikz_live_preview.connect('notify::active', self.on_switch_toggled, 'tikz_live_preview')
        self.view.tikz_preview_delay_row.set_value(self.settings.get_value('preferences', 'tikz_preview_delay'))
        self.view.tikz_preview_delay_row.connect('notify::value', self.on_tikz_preview_delay_changed)
        self._sync_tikz_preview_delay_sensitivity()

        self.view.option_sticky_scroll.set_active(self.settings.get_value('preferences', 'enable_sticky_scroll'))
        self.view.option_sticky_scroll.connect('notify::active', self.on_switch_toggled, 'enable_sticky_scroll')

        self.view.option_highlight_current_line.set_active(self.settings.get_value('preferences', 'highlight_current_line'))
        self.view.option_highlight_current_line.connect('notify::active', self.on_switch_toggled, 'highlight_current_line')

        self.view.option_highlight_matching_brackets.set_active(self.settings.get_value('preferences', 'highlight_matching_brackets'))
        self.view.option_highlight_matching_brackets.connect('notify::active', self.on_switch_toggled, 'highlight_matching_brackets')

        self.view.option_highlight_matching_begin_end.set_active(self.settings.get_value('preferences', 'highlight_matching_begin_end'))
        self.view.option_highlight_matching_begin_end.connect('notify::active', self.on_switch_toggled, 'highlight_matching_begin_end')

        self.view.option_highlight_same_word.set_active(self.settings.get_value('preferences', 'highlight_same_word'))
        self.view.option_highlight_same_word.connect('notify::active', self.on_switch_toggled, 'highlight_same_word')

        self.view.option_show_line_endings.set_active(self.settings.get_value('preferences', 'show_line_endings'))
        self.view.option_show_line_endings.connect('notify::active', self.on_switch_toggled, 'show_line_endings')

        self.view.option_show_whitespace.set_active(self.settings.get_value('preferences', 'show_whitespace'))
        self.view.option_show_whitespace.connect('notify::active', self.on_switch_toggled, 'show_whitespace')

        # ---- 拼写检查（pyenchant 后端，缺库/无词典时整组置灰）----
        self.spellchecking_languages = SpellChecker.available_languages()
        if SpellChecker.is_available() and self.spellchecking_languages:
            self.view.option_spellchecking.set_active(
                self.settings.get_value('preferences', 'spellchecking_enabled'))
            self.view.option_spellchecking.connect(
                'notify::active', self.on_switch_toggled, 'spellchecking_enabled')

            language_model = Gtk.StringList.new([
                SpellChecker.language_display_name(tag)
                for tag in self.spellchecking_languages])
            self.view.spellchecking_language_row.set_model(language_model)
            self.view.spellchecking_language_row.set_selected(
                self._spellchecking_language_index(
                    self.settings.get_value('preferences', 'spellchecking_language')))
            self.view.spellchecking_language_row.connect(
                'notify::selected', self.on_spellchecking_language_changed)
            self.view.spellchecking_words_row.connect(
                'activated', self.on_manage_words_clicked)
            self.view.install_spellchecking_row.set_visible(False)
        else:
            self.view.option_spellchecking.set_active(False)
            self.view.option_spellchecking.set_sensitive(False)
            self.view.spellchecking_language_row.set_sensitive(False)
            self.view.spellchecking_words_row.set_sensitive(False)
            self.view.option_spellchecking.set_subtitle(_(
                'Unavailable: install pyenchant and hunspell dictionaries to enable'))
            self.view.install_spellchecking_row.set_visible(True)
        self.view.copy_spellchecking_prompt_button.connect(
            'clicked', self.on_spellchecking_prompt_clicked)

        # ---- chktex 实时检查（可选外部依赖，缺 chktex 时置灰）----
        # 首次初始化与对话框复用走同一流程，确保先连接 notify::active 再
        # 回填开关：若设置为开而控件此前为关，状态跳变必须广播给 linter。
        self._chktex_switch_handler_id = None
        self.refresh_external_state()
        self.view.copy_chktex_prompt_button.connect(
            'clicked', self.on_chktex_prompt_clicked)

        # 同步到预览 SourceView（初始状态）。
        self._apply_preview_space_drawer()

        self.view.option_auto_save_enabled.set_active(self.settings.get_value('preferences', 'auto_save_enabled'))
        self.view.option_auto_save_enabled.connect('notify::active', self.on_switch_toggled, 'auto_save_enabled')

        self.view.option_auto_reload_on_external_change.set_active(
            self.settings.get_value('preferences', 'auto_reload_on_external_change'))
        self.view.option_auto_reload_on_external_change.connect(
            'notify::active', self.on_switch_toggled, 'auto_reload_on_external_change')

        # 查找栏「在选区中搜索」的自动启用策略（never / always / multiline）。
        search_scope_values = self.view.search_scope_values
        current_strategy = self.settings.get_value('preferences', 'auto_find_in_selection')
        try:
            strategy_index = search_scope_values.index(current_strategy)
        except ValueError:
            strategy_index = 0
        self.view.option_auto_find_in_selection.set_selected(strategy_index)
        self.view.option_auto_find_in_selection.connect(
            'notify::selected', self.on_auto_find_in_selection_changed)

        # ---- Git 集成（#216 / #443）----
        self.view.option_git_integration.set_active(
            self.settings.get_value('preferences', 'git_integration'))
        self.view.option_git_integration.connect(
            'notify::active', self.on_switch_toggled, 'git_integration')

        self.view.option_git_gutter_diff.set_active(
            self.settings.get_value('preferences', 'git_gutter_diff'))
        self.view.option_git_gutter_diff.set_sensitive(
            self.settings.get_value('preferences', 'git_integration'))
        self.view.option_git_gutter_diff.connect(
            'notify::active', self.on_switch_toggled, 'git_gutter_diff')

        self.view.option_git_sidebar_panel.set_active(
            self.settings.get_value('preferences', 'git_sidebar_panel'))
        self.view.option_git_sidebar_panel.set_sensitive(
            self.settings.get_value('preferences', 'git_integration'))
        self.view.option_git_sidebar_panel.connect(
            'notify::active', self.on_switch_toggled, 'git_sidebar_panel')
        # 总开关关闭时两个子开关置灰并说明原因（tooltip），见 _sync_git_sub_sensitivity。
        self._sync_git_sub_sensitivity()

        self.view.auto_save_delay_row.set_property('value', self.settings.get_value('preferences', 'auto_save_delay'))
        self.view.auto_save_delay_row.connect('notify::value', self.preferences.spin_button_changed, 'auto_save_delay')
        self._sync_auto_save_delay_sensitivity()

        # Default encoding / line ending
        self.view.encoding_values = ['utf-8', 'iso-8859-1', 'windows-1252', 'utf-16']
        self.view.line_ending_values = ['\n', '\r\n', '\r']
        current_encoding = self.settings.get_value('preferences', 'default_encoding')
        try:
            encoding_index = self.view.encoding_values.index(current_encoding)
        except ValueError:
            encoding_index = 0
        self.view.option_default_encoding.set_selected(encoding_index)
        self.view.option_default_encoding.connect('notify::selected',
            lambda combo, _ps: self.settings.set_value('preferences', 'default_encoding',
                self.view.encoding_values[combo.get_selected()]))
        current_line_ending = self.settings.get_value('preferences', 'default_line_ending')
        try:
            line_ending_index = self.view.line_ending_values.index(current_line_ending)
        except ValueError:
            line_ending_index = 0
        self.view.option_default_line_ending.set_selected(line_ending_index)
        self.view.option_default_line_ending.connect('notify::selected',
            lambda combo, _ps: self.settings.set_value('preferences', 'default_line_ending',
                self.view.line_ending_values[combo.get_selected()]))

        # ---- 字体（从 Appearance 页移入，配合上方预览 SourceView 实时预览）----
        self.view.option_use_system_font.set_active(
            self.settings.get_value('preferences', 'use_system_font'))
        self.view.font_chooser_button.set_font_desc(
            Pango.FontDescription.from_string(self.settings.get_value('preferences', 'font_string')))
        self.view.font_chooser_row.set_sensitive(not self.view.option_use_system_font.get_active())
        self._sync_font_chooser_row()
        self.view.option_use_system_font.connect('notify::active', self.on_use_system_font_toggled)
        self.view.font_chooser_button.connect('notify::font-desc', self.on_font_set)
        self.view.line_spacing_spin.set_value(
            self.settings.get_value('preferences', 'line_spacing'))
        self.view.line_spacing_spin.connect('notify::value', self.on_line_spacing_changed)
        # 行距需手动作用于预览 SourceView；字体本身随全局 CSS 实时生效。
        # 与 document_presenter 保持一致：均分到上下 + pixels_inside_wrap。
        ls = UIZoomManager.scale_px(
            self.settings.get_value('preferences', 'line_spacing'))
        self.view.preview_source_view.set_pixels_above_lines(ls // 2)
        self.view.preview_source_view.set_pixels_below_lines(ls - ls // 2)
        self.view.preview_source_view.set_pixels_inside_wrap(ls)

        # 自动补全设置初始化
        self.view.option_autocomplete.set_active(self.settings.get_value('preferences', 'enable_autocomplete'))
        self.view.option_autocomplete.connect('notify::active', self.on_switch_toggled, 'enable_autocomplete')

        self.view.option_bracket_completion.set_active(self.settings.get_value('preferences', 'enable_bracket_completion'))
        self.view.option_bracket_completion.connect('notify::active', self.on_switch_toggled, 'enable_bracket_completion')

        self.view.option_selection_brackets.set_active(self.settings.get_value('preferences', 'bracket_selection'))
        self.view.option_selection_brackets.connect('notify::active', self.on_switch_toggled, 'bracket_selection')

        self.view.option_tab_jump_brackets.set_active(self.settings.get_value('preferences', 'tab_jump_brackets'))
        self.view.option_tab_jump_brackets.connect('notify::active', self.on_switch_toggled, 'tab_jump_brackets')

        self.view.option_update_matching_blocks.set_active(self.settings.get_value('preferences', 'update_matching_blocks'))
        self.view.option_update_matching_blocks.connect('notify::active', self.on_switch_toggled, 'update_matching_blocks')

        self.view.option_environment_autocomplete.set_active(self.settings.get_value('preferences', 'enable_environment_autocomplete'))
        self.view.option_environment_autocomplete.connect('notify::active', self.on_switch_toggled, 'enable_environment_autocomplete')

        self.view.option_smart_quotes.set_active(self.settings.get_value('preferences', 'enable_smart_quotes'))
        self.view.option_smart_quotes.connect('notify::active', self.on_switch_toggled, 'enable_smart_quotes')

        self.view.option_auto_subscript.set_active(self.settings.get_value('preferences', 'enable_auto_subscript'))
        self.view.option_auto_subscript.connect('notify::active', self.on_switch_toggled, 'enable_auto_subscript')

        # ---- 多光标编辑（标准编辑功能，各项可单独开关）----
        self.view.option_multicursor.set_enable_expansion(
            self.settings.get_value('preferences', 'multicursor_enabled'))
        self.view.option_multicursor.connect('notify::enable-expansion',
            self.on_multicursor_master_toggled)
        self._sync_multicursor_sub_sensitivity()

        for setting_name in self.view.multicursor_switches:
            switch = self.view.multicursor_switches[setting_name]
            switch.set_active(self.settings.get_value('preferences', setting_name))
            switch.connect('notify::active', self.on_switch_toggled, setting_name)

    def _setup_combo_row(self, combo_row, pref_key, values):
        idx = values.index(self.settings.get_value('preferences', pref_key))
        combo_row.set_selected(idx)
        combo_row.connect('notify::selected', self.on_combo_row_changed, pref_key, values)

    def on_combo_row_changed(self, combo_row, pspec, pref_key, values):
        value = values[combo_row.get_selected()]
        self.settings.set_value('preferences', pref_key, value)

    def on_auto_find_in_selection_changed(self, combo_row, pspec):
        index = combo_row.get_selected()
        values = self.view.search_scope_values
        if 0 <= index < len(values):
            self.settings.set_value(
                'preferences', 'auto_find_in_selection', values[index])

    def _spellchecking_language_index(self, tag):
        '''词典 tag → 下拉索引；保存值不可用时回退 en_US → 首项。'''
        if tag in self.spellchecking_languages:
            return self.spellchecking_languages.index(tag)
        if 'en_US' in self.spellchecking_languages:
            return self.spellchecking_languages.index('en_US')
        return 0

    def on_spellchecking_language_changed(self, combo_row, pspec):
        index = combo_row.get_selected()
        if 0 <= index < len(self.spellchecking_languages):
            self.settings.set_value('preferences', 'spellchecking_language',
                                    self.spellchecking_languages[index])

    def on_manage_words_clicked(self, row):
        '''推入「管理词表」二级页：用户词典与会话忽略词。'''
        if getattr(self, 'spellchecking_words_page', None) is None:
            from setzer.dialogs.spellchecking_words.spellchecking_words \
                import SpellCheckingWordsPageController
            self.spellchecking_words_page = SpellCheckingWordsPageController()
        # 右键菜单可能在设置关闭期间新增忽略词或词典词，每次推入前重载。
        self.spellchecking_words_page.refresh()
        self.preferences.view.push_subpage(self.spellchecking_words_page.view)

    def on_switch_toggled(self, switch, pspec, preference_name):
        self.settings.set_value('preferences', preference_name, switch.get_active())
        # 实时同步到预览 SourceView，让用户在偏好设置界面就能看到效果。
        if preference_name in ('show_line_endings', 'show_whitespace'):
            self._apply_preview_space_drawer()
        elif preference_name == 'tikz_live_preview':
            self._sync_tikz_preview_delay_sensitivity()
        elif preference_name == 'git_integration':
            self._sync_git_sub_sensitivity()
        elif preference_name == 'auto_save_enabled':
            self._sync_auto_save_delay_sensitivity()

    def on_tikz_preview_delay_changed(self, spin_row, pspec):
        # 单位是秒（0.3–10.0，一位小数）：TikzPreview 侧按浮点读取。
        self.settings.set_value('preferences', 'tikz_preview_delay',
                                round(float(spin_row.get_property('value')), 2))

    def _sync_tikz_preview_delay_sensitivity(self):
        '''总开关关闭时延迟输入无意义：置灰并写明原因，避免用户调一个不起作用的旋钮。'''
        enabled = self.view.option_tikz_live_preview.get_active()
        self.view.tikz_preview_delay_row.set_sensitive(enabled)
        self.view.tikz_preview_delay_row.set_tooltip_text(
            None if enabled else _('Live TikZ preview is turned off'))

    def _sync_auto_save_delay_sensitivity(self):
        '''总开关关闭后，间隔控件不应继续表现为可生效。'''
        enabled = self.view.option_auto_save_enabled.get_active()
        self.view.auto_save_delay_row.set_sensitive(enabled)
        self.view.auto_save_delay_row.set_tooltip_text(
            None if enabled else _('Auto Save is turned off'))

    def _sync_git_sub_sensitivity(self):
        '''Git 总开关关闭时两个子开关置灰并写明原因（HIG：禁用要解释为什么）。'''
        enabled = self.view.option_git_integration.get_active()
        for row in (self.view.option_git_gutter_diff, self.view.option_git_sidebar_panel):
            row.set_sensitive(enabled)
            row.set_tooltip_text(None if enabled else _('Git integration is turned off'))

    def _sync_font_chooser_row(self):
        '''系统字体接管时字体选择行置灰，原因做成常显副标题而非 tooltip。'''
        if self.view.option_use_system_font.get_active():
            self.view.font_chooser_row.set_subtitle(
                _('Disabled while the system fixed width font is used'))
        else:
            self.view.font_chooser_row.set_subtitle('')

    def on_multicursor_master_toggled(self, expander, pspec):
        '''多光标总开关写回设置并联动子开关的可用状态。'''
        self.settings.set_value('preferences', 'multicursor_enabled',
                                expander.get_enable_expansion())
        self._sync_multicursor_sub_sensitivity()

    def _sync_multicursor_sub_sensitivity(self):
        enabled = self.view.option_multicursor.get_enable_expansion()
        for switch in self.view.multicursor_switches.values():
            switch.set_sensitive(enabled)

    def _apply_preview_space_drawer(self):
        '''将 show_line_endings / show_whitespace 设置同步到预览 SourceView。

        与 document_presenter._apply_space_drawer_settings 保持一致：
        必须调用 set_enable_matrix(True) 才会实际绘制。
        '''
        sd = self.view.preview_source_view.get_space_drawer()
        show_le = self.settings.get_value('preferences', 'show_line_endings')
        show_ws = self.settings.get_value('preferences', 'show_whitespace')
        types = 0
        if show_le:
            types |= GtkSource.SpaceTypeFlags.NEWLINE
        if show_ws:
            types |= GtkSource.SpaceTypeFlags.SPACE | GtkSource.SpaceTypeFlags.TAB
        sd.set_enable_matrix(types != 0)
        sd.set_types_for_locations(GtkSource.SpaceLocationFlags.ALL, types)

    # ---- 字体（实时预览于 Appearance 组的预览 SourceView）----
    def on_use_system_font_toggled(self, switch, pspec):
        self.view.font_chooser_row.set_sensitive(not switch.get_active())
        self._sync_font_chooser_row()
        self.settings.set_value('preferences', 'use_system_font', switch.get_active())

    def on_font_set(self, button, pspec=None):
        font_desc = button.get_font_desc()
        size = font_desc.get_size()
        clamped = False
        if size < 6 * Pango.SCALE:
            font_desc.set_size(6 * Pango.SCALE)
            button.set_font_desc(font_desc)
            clamped = 'min'
        elif size > 24 * Pango.SCALE:
            font_desc.set_size(24 * Pango.SCALE)
            button.set_font_desc(font_desc)
            clamped = 'max'
        self.settings.set_value('preferences', 'font_string', font_desc.to_string())
        if clamped:
            if clamped == 'min':
                msg = _('Font size is too small; clamped to 6pt minimum')
            else:
                msg = _('Font size is too large; clamped to 24pt maximum')
            # 拖动字体选择器会连续触发 adjustment 事件，按消息文本节流，
            # 同一句钳制提示窗口期内只弹一次（「非必要不打扰」）。
            if toast_helpers.should_show(msg, throttle_ms=2500):
                self._show_toast(msg)

    def on_line_spacing_changed(self, spin, pspec=None):
        value = int(spin.get_value())
        self.settings.set_value('preferences', 'line_spacing', value)
        # 实时刷新预览 SourceView 行距（字体随全局 CSS 自动生效，行距需手动应用）。
        scaled = UIZoomManager.scale_px(value)
        self.view.preview_source_view.set_pixels_above_lines(scaled // 2)
        self.view.preview_source_view.set_pixels_below_lines(scaled - scaled // 2)
        self.view.preview_source_view.set_pixels_inside_wrap(scaled)

    def _show_toast(self, message):
        # 偏好对话框盖在主窗口之上，发到主窗口的 toast 用户看不见。
        toast = Adw.Toast.new(message)
        toast.set_timeout(4)
        view = getattr(self.preferences, 'view', None)
        if view is not None and hasattr(view, 'add_toast'):
            view.add_toast(toast)
            return
        main_window = self.main_window or ServiceLocator.get_main_window()
        if main_window is not None and hasattr(main_window, 'toast_overlay'):
            main_window.toast_overlay.add_toast(toast)

    # ---- editor color scheme grid (复刻 gnome-text-editor) ----
    def _on_view_mapped(self, widget):
        self._ensure_content_built()

    def prewarm_content(self):
        '''对话框打开动画结束后的空闲期预构建内容（幂等）。

        首次打开仍推迟到动画之后（不拖慢打开与滑入动画）；预先建好后，
        用户首次切到 Editor 页时不再在页面切换过渡中同步构建导致卡顿。
        '''
        self._ensure_content_built()

    def _ensure_content_built(self):
        '''惰性构建预览 buffer 与配色网格（首次 map 或首次重置前调用）。

        两项都只在页面可见时有意义；首开对话框落在 General 页，提前构建
        会让打开过程多付一次性语言编译与 10 个 StyleSchemePreview 的构造。
        '''
        if self._content_built:
            return
        self.setup_preview_buffer()
        self.populate_scheme_flowbox()
        self._content_built = True

    def _connect_chktex_switch(self):
        if self._chktex_switch_handler_id is None:
            self._chktex_switch_handler_id = self.view.option_chktex.connect(
                'notify::active', self.on_switch_toggled, 'chktex_enabled')

    def _reset_chktex_preference(self, value):
        '''重置开关并确保设置落盘，即使控件因缺依赖无法发出通知。'''
        handler_id = self._chktex_switch_handler_id
        if handler_id is not None:
            self.view.option_chktex.handler_block(handler_id)
        try:
            self.view.option_chktex.set_active(value)
        finally:
            if handler_id is not None:
                self.view.option_chktex.handler_unblock(handler_id)
        # 不可用时回调已断开且控件可能本来就是 False，set_active(False)
        # 不会产生 notify::active；必须按底层值判断是否需要显式写回。
        if self.settings.get_value('preferences', 'chktex_enabled') != value:
            self.settings.set_value('preferences', 'chktex_enabled', value)

    def refresh_external_state(self):
        '''对话框复用时重新探测可选工具：chktex 可能在两次打开之间装好。'''
        if ChktexLinter.is_available():
            self.view.option_chktex.set_sensitive(True)
            self.view.option_chktex.set_subtitle(_(
                'Run chktex in the background and underline possible problems'))
            # 先连回调再回填：若开关此前因缺依赖显示为 False，而设置里仍是
            # True，这次 False→True 会写回并广播，让已存在但停用的文档
            # linter 立即重新探测并启动，无需重启或手动来回切换。
            self._connect_chktex_switch()
            self.view.option_chktex.set_active(
                self.settings.get_value('preferences', 'chktex_enabled'))
            self.view.install_chktex_row.set_visible(False)
        else:
            if self._chktex_switch_handler_id is not None:
                self.view.option_chktex.disconnect(self._chktex_switch_handler_id)
                self._chktex_switch_handler_id = None
            self.view.option_chktex.set_active(False)
            self.view.option_chktex.set_sensitive(False)
            self.view.option_chktex.set_subtitle(_(
                'Unavailable: install chktex to enable'))
            self.view.install_chktex_row.set_visible(True)

    def on_chktex_prompt_clicked(self, button):
        '''把安装 chktex 的说明复制进剪贴板，交给用户的 AI Agent 执行。'''
        self._copy_agent_prompt(button, install_prompts.chktex())

    def on_spellchecking_prompt_clicked(self, button):
        '''把启用拼写检查（pyenchant + hunspell 词典）的说明复制给 AI Agent。'''
        self._copy_agent_prompt(button, install_prompts.spellchecking())

    def _copy_agent_prompt(self, button, text):
        '''复制提示词并就地把按钮图标换成对勾，2 秒后还原（与构建页同款）。'''
        clipboard = Gdk.Display.get_default().get_clipboard()
        clipboard.set_content(Gdk.ContentProvider.new_for_value(text))
        button.set_icon_name('object-select-symbolic')
        GLib.timeout_add_seconds(2, self._reset_copy_button, button)

    def _reset_copy_button(self, button):
        button.set_icon_name('edit-copy-symbolic')
        return False

    def teardown(self):
        '''断开挂在长生命周期对象上的 handler，使重建时旧页面可被回收。'''
        # Settings 是 Observable（非 GObject）：connect 不返回 handler id，
        # disconnect 需要 (change_code, callback)。
        try:
            self.settings.disconnect('settings_changed', self.on_settings_changed)
        except Exception:
            pass
        if self._chktex_switch_handler_id is not None:
            try:
                self.view.option_chktex.disconnect(self._chktex_switch_handler_id)
            except (TypeError, RuntimeError):
                pass
            self._chktex_switch_handler_id = None
        if self._style_manager_handler_id is not None:
            try:
                Adw.StyleManager.get_default().disconnect(self._style_manager_handler_id)
            except Exception:
                pass
            self._style_manager_handler_id = None

    def _current_dark(self):
        '''当前 Adw 是否为深色主题，用于过滤方案网格。'''
        try:
            return Adw.StyleManager.get_default().get_dark()
        except AttributeError:
            return False

    def queue_scheme_grid_rebuild(self, *a):
        '''请求重建配色网格：去抖 + 统一推迟到 idle 执行。

        notify::dark / theme_combo 在 GTK 主题样式失效的同一布局周期内发出，
        同步 remove+insert FlowBox children 会残留旧 allocation（tile 瞬间
        变两倍高、滚动才恢复）。推迟到下一主循环迭代，待本帧布局结束后在
        干净周期里重建。短时间多次触发（如深浅模式连续切换）只排一个 idle。
        '''
        if self._scheme_grid_rebuild_pending:
            return
        # 尚未构建时无需排队：首次 map 会按当时主题直接构建。
        if not self._content_built:
            return
        self._scheme_grid_rebuild_pending = True
        GLib.idle_add(self._rebuild_scheme_grid_idle)

    def _rebuild_scheme_grid_idle(self):
        self._scheme_grid_rebuild_pending = False
        if not self._content_built:
            return False
        self.populate_scheme_flowbox()
        self.apply_preview_scheme()
        return False  # GLib.idle_add：单次执行

    def populate_scheme_flowbox(self):
        '''重建编辑器配色方案网格（白名单经典方案 + 用户自定义方案）。

        首项为「Follow system theme」合成 tile（scheme_id=''），其后按
        SCHEME_WHITELIST 固定顺序列出经典方案——不再全量列出
        StyleSchemeManager 中的所有方案：iotas-* 家族等变体预览几乎无差别，
        只会增加选择负担。仍**不**按当前 Adw 深浅主题过滤，以便用户可在深色
        应用下选用浅色编辑器配色（或反之），保留旧版 Setzer「任意组合
        app 主题与编辑器配色」的能力。

        兜底：白名单之外、但 XML 位于用户自定义 themes 目录下的方案仍追加
        列出，保留 service_locator 刻意支持的 ~/.config/.../themes 能力。
        重建前清空旧 children。
        '''
        while True:
            child = self.view.scheme_flowbox.get_first_child()
            if child is None:
                break
            self.view.scheme_flowbox.remove(child)
        self._flowbox_previews = []

        current_scheme = self.settings.get_value('preferences', 'editor_style_scheme')
        dark = self._current_dark()

        # 1) Follow system theme —— 用当前系统默认方案渲染预览 tile。
        system_scheme_id = 'default-dark' if dark else 'default'
        system_scheme = ServiceLocator.get_source_style_scheme_manager().get_scheme(system_scheme_id)
        if system_scheme is not None:
            preview = _create_scaled_scheme_preview(system_scheme)
            self._add_flowbox_child(preview, '')

        # 2) 白名单经典方案（浅色在前深色在后）；本机缺某方案时优雅跳过，
        #    保证在其他发行版上不报错。
        scheme_manager = ServiceLocator.get_source_style_scheme_manager()
        listed_ids = set()
        for scheme_id in SCHEME_WHITELIST:
            scheme = scheme_manager.get_scheme(scheme_id)
            if scheme is None:
                continue
            preview = _create_scaled_scheme_preview(scheme)
            self._add_flowbox_child(preview, scheme_id)
            listed_ids.add(scheme_id)

        # 3) 用户自定义方案兜底：GtkSource 绑定无 StyleScheme.get_path，无法
        #    按来源过滤，改为直接解析用户 themes 目录（service_locator 刻意
        #    支持的 ~/.config/.../themes）下 XML 的 scheme id；白名单外且
        #    manager 可解析的方案追加列出。用户文件若与已知方案同名（搜索
        #    路径更靠前），已由白名单 tile / 跟随系统 tile 覆盖，此处自然跳过。
        user_themes_dir = os.path.join(ServiceLocator.get_config_folder(), 'themes')
        try:
            filenames = os.listdir(user_themes_dir)
        except OSError:
            filenames = []
        for filename in sorted(filenames):
            if not filename.endswith('.xml'):
                continue
            scheme_id = _scheme_id_from_xml(os.path.join(user_themes_dir, filename))
            scheme = None
            if scheme_id:
                scheme = scheme_manager.get_scheme(scheme_id)
            if not scheme_id or scheme is None or scheme_id in listed_ids:
                continue
            preview = _create_scaled_scheme_preview(scheme)
            self._add_flowbox_child(preview, scheme_id)

        self.update_scheme_selection(current_scheme)

    def _add_flowbox_child(self, preview, scheme_id):
        preview.set_selected(False)
        self.view.scheme_flowbox.insert(preview, -1)
        self._flowbox_previews.append((preview, scheme_id))

    def update_scheme_selection(self, current_scheme):
        '''高亮与 current_scheme 匹配的 tile（'' 匹配 Follow system 项）。
        仅对状态实际变化的 tile 调用 set_selected，避免不必要的重绘闪烁。'''
        for preview, scheme_id in self._flowbox_previews:
            selected = (scheme_id == current_scheme)
            if preview.get_selected() != selected:
                preview.set_selected(selected)

    def on_scheme_activated(self, flowbox, child):
        # child 是 Gtk.FlowBoxChild，其单子为 StyleSchemePreview。
        preview = child.get_child()
        scheme_id = ''
        for p, sid in self._flowbox_previews:
            if p is preview:
                scheme_id = sid
                break
        # set_style_scheme_name 会同步触发 settings_changed -> on_settings_changed，
        # 该回调默认会重建整个网格（remove+insert 所有 tile），造成切换闪烁。
        # 激活场景下无需重建，仅更新选中态与预览配色即可，故临时屏蔽重建。
        self._suppress_scheme_rebuild = True
        try:
            # 写回设置（清空缓存 + set_value），驱动已打开文档重应用配色。
            ServiceLocator.set_style_scheme_name(scheme_id)
        finally:
            self._suppress_scheme_rebuild = False
        self.update_scheme_selection(scheme_id)
        self.apply_preview_scheme()

    def setup_preview_buffer(self):
        '''初始化 LaTeX 预览缓冲区：语法高亮 + 文本 + 选中第 3 行（同参考）。'''
        buffer_ = GtkSource.Buffer()
        # 必须复用 ServiceLocator 的共享 manager：它设置了 resources 下的
        # language-specs 搜索路径，且编辑器文档已编译过 latex 语言对象；
        # 新建 manager 会重复加载语言表、并可能让预览与文档高亮不一致。
        lang_manager = ServiceLocator.get_source_language_manager()
        lang = lang_manager.get_language('latex')
        buffer_.set_language(lang)
        buffer_.set_highlight_syntax(True)
        text = LANG_PREVIEWS.get('latex', LATEX_PREVIEW_TEXT)
        buffer_.set_text(text)
        self.view.preview_source_view.set_buffer(buffer_)
        # get_iter_at_line 的 PyGObject 绑定返回 (found, iter) 元组，取 [1]。
        if buffer_.get_line_count() >= 3:
            start = buffer_.get_iter_at_line(2)[1]
            end = buffer_.get_iter_at_line(3)[1]
            buffer_.select_range(start, end)
        self.apply_preview_scheme()

    def apply_preview_scheme(self):
        '''把当前生效的编辑器配色应用到预览缓冲区。'''
        buffer_ = self.view.preview_source_view.get_buffer()
        if buffer_ is None:
            # 预览 buffer 在首次 map 前尚未构建。
            return
        scheme = ServiceLocator.get_style_scheme()
        if scheme is not None:
            buffer_.set_style_scheme(scheme)

    def on_settings_changed(self, settings, parameter):
        if not self._content_built:
            # 首次 map 会按当时的设置构建，无需提前重建。
            return
        # settings_changed 参数为 (section, item, value) 元组。
        # 仅当编辑器配色方案被外部写回时重建网格（如 Appearance 页重置）。
        # 忽略其它设置变更，避免无谓重建。
        # 用户点击网格 tile 时已在 on_scheme_activated 中临时屏蔽重建，
        # 此处仅在外部写回（如 Appearance 页「Reset to Defaults」）时重建。
        if self._suppress_scheme_rebuild:
            return
        section, item, value = parameter
        if section == 'preferences' and item == 'editor_style_scheme':
            self.populate_scheme_flowbox()
            self.apply_preview_scheme()

    def on_reset_clicked(self, button):
        # 与其余三页一致：重置前确认（这是批量不可逆操作，不能点了就抹）。
        dialog = Adw.AlertDialog(
            heading=_('Reset Editor Settings?'),
            body=_('This restores the settings on this page. Keyboard shortcuts, '
                   'build settings, trusted repositories and AI data are not affected.'))
        dialog.add_response('cancel', _('Cancel'))
        dialog.add_response('reset', _('Reset'))
        dialog.set_response_appearance('reset', Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response('cancel')
        dialog.set_close_response('cancel')
        # 父窗口取偏好对话框：主窗口此刻被设置窗口盖住，确认框会出现在背后。
        dialog.choose(self.preferences.view, None, self.on_reset_confirmed)

    def on_reset_confirmed(self, dialog, result):
        if dialog.choose_finish(result) != 'reset':
            return
        defaults = self.settings.defaults['preferences']
        # editor_style_scheme 默认 '' = 跟随系统主题；写回后重建网格并刷新预览。
        self._ensure_content_built()
        ServiceLocator.set_style_scheme_name('')
        self.populate_scheme_flowbox()
        self.apply_preview_scheme()
        self.view.option_spaces_instead_of_tabs.set_active(defaults['spaces_instead_of_tabs'])
        self.view.tab_width_spinbutton.set_property('value', defaults['tab_width'])
        self.view.max_undo_levels_row.set_property('value', defaults['max_undo_levels'])
        self.view.option_show_line_numbers.set_active(defaults['show_line_numbers'])
        self.view.option_show_overview_map.set_active(defaults['show_overview_map'])
        self.view.option_show_right_margin.set_active(defaults['show_right_margin'])
        self.view.right_margin_position_row.set_value(defaults['right_margin_position'])
        self.view.option_show_shortcuts_bar.set_active(defaults['show_shortcuts_bar'])
        self.view.option_show_tab_bar.set_active(defaults['show_tab_bar'])
        self.view.option_line_wrapping.set_active(defaults['enable_line_wrapping'])
        self.view.option_code_folding.set_active(defaults['enable_code_folding'])
        self.view.option_math_hover_preview.set_active(defaults['math_hover_preview'])
        self.view.option_sticky_scroll.set_active(defaults['enable_sticky_scroll'])
        self.view.option_highlight_current_line.set_active(defaults['highlight_current_line'])
        self.view.option_highlight_matching_brackets.set_active(defaults['highlight_matching_brackets'])
        self.view.option_highlight_matching_begin_end.set_active(defaults['highlight_matching_begin_end'])
        self.view.option_highlight_same_word.set_active(defaults['highlight_same_word'])
        self.view.option_show_line_endings.set_active(defaults['show_line_endings'])
        self.view.option_show_whitespace.set_active(defaults['show_whitespace'])
        self._apply_preview_space_drawer()
        # 拼写检查：开关直接写回；语言下拉仅在可用时复位（缺库时整组置灰）。
        self.view.option_spellchecking.set_active(defaults['spellchecking_enabled'])
        if getattr(self, 'spellchecking_languages', None):
            self.view.spellchecking_language_row.set_selected(
                self._spellchecking_language_index(defaults['spellchecking_language']))
        # chktex：缺依赖时回调断开、开关已为 False，单靠 set_active 不一定
        # 会写回设置，因此由辅助方法比较底层值并显式持久化默认值。
        self._reset_chktex_preference(defaults['chktex_enabled'])
        self.view.option_tikz_live_preview.set_active(defaults['tikz_live_preview'])
        self.view.tikz_preview_delay_row.set_value(defaults['tikz_preview_delay'])
        self._sync_tikz_preview_delay_sensitivity()
        self.view.option_auto_save_enabled.set_active(defaults['auto_save_enabled'])
        self.view.auto_save_delay_row.set_property('value', defaults['auto_save_delay'])
        self._sync_auto_save_delay_sensitivity()
        self.view.option_auto_reload_on_external_change.set_active(
            defaults['auto_reload_on_external_change'])
        # Git 集成：先复位总开关，再复位两个子开关，最后同步子开关的
        # 可用状态（总开关的 notify 回调也会同步一次，这里兜底）。
        self.view.option_git_integration.set_active(defaults['git_integration'])
        self.view.option_git_gutter_diff.set_active(defaults['git_gutter_diff'])
        self.view.option_git_sidebar_panel.set_active(defaults['git_sidebar_panel'])
        self._sync_git_sub_sensitivity()
        try:
            strategy_index = self.view.search_scope_values.index(
                defaults['auto_find_in_selection'])
        except ValueError:
            strategy_index = 0
        self.view.option_auto_find_in_selection.set_selected(strategy_index)
        self.view.option_default_encoding.set_selected(
            self.view.encoding_values.index(defaults['default_encoding']))
        self.view.option_default_line_ending.set_selected(
            self.view.line_ending_values.index(defaults['default_line_ending']))
        # 字体（从 Appearance 页移入，随此处一并重置）。
        self.view.option_use_system_font.set_active(defaults['use_system_font'])
        self.view.font_chooser_button.set_font_desc(
            Pango.FontDescription.from_string(defaults['font_string']))
        self.view.font_chooser_row.set_sensitive(not defaults['use_system_font'])
        self.view.line_spacing_spin.set_value(defaults['line_spacing'])
        ls = UIZoomManager.scale_px(defaults['line_spacing'])
        self.view.preview_source_view.set_pixels_above_lines(ls // 2)
        self.view.preview_source_view.set_pixels_below_lines(ls - ls // 2)
        self.view.preview_source_view.set_pixels_inside_wrap(ls)
        # 重置编辑器字号缩放倍率为默认值 1.0
        self.settings.set_value('preferences', 'editor_font_zoom_level', 1.0)
        # 重置自动补全设置
        self.view.option_autocomplete.set_active(defaults['enable_autocomplete'])
        self.view.option_bracket_completion.set_active(defaults['enable_bracket_completion'])
        self.view.option_selection_brackets.set_active(defaults['bracket_selection'])
        self.view.option_tab_jump_brackets.set_active(defaults['tab_jump_brackets'])
        self.view.option_update_matching_blocks.set_active(defaults['update_matching_blocks'])
        self.view.option_environment_autocomplete.set_active(defaults['enable_environment_autocomplete'])
        self.view.option_smart_quotes.set_active(defaults['enable_smart_quotes'])
        self.view.option_auto_subscript.set_active(defaults['enable_auto_subscript'])
        self.view.snippets_group.tab_switch.set_active(
            defaults['enable_snippet_tab_expansion'])
        self.view.snippets_group.set_completion_mode(
            defaults['snippet_completion_mode'])
        # 重置多光标编辑开关（总开关写回后联动子开关可用状态）。
        self.view.option_multicursor.set_enable_expansion(defaults['multicursor_enabled'])
        for setting_name, switch in self.view.multicursor_switches.items():
            switch.set_active(defaults[setting_name])
        self._sync_multicursor_sub_sensitivity()


def _create_scaled_scheme_preview(scheme):
    '''创建随 UI 缩放比例换算的配色方案缩略预览。

    GtkSourceStyleSchemePreview 内部用 C 侧硬编码创建了一个
    Gtk.SourceView：width-request=120、左右 margin=9、上下 margin=6，并给它
    装了一份私有 CSS（font-size:4px、line-height:8px、gutter padding 2px）。
    这些值不经过主题 CSS，也不吃 gtk-xft-dpi——Linux 上靠 GTK 的整数/分数
    表面缩放整体放大，Windows 分数缩放走应用级补偿（surface scale 仍为 1）
    时则停留在 1×，导致卡片被 FlowBox 拉宽后内部预览内容缩在左侧一小块。
    这里把 Python 侧几何量按同一倍率换算，私有 CSS 的 px 由 style_gtk.css
    同名规则经 zoom_css 镜像同步放大。
    '''
    preview = GtkSource.StyleSchemePreview.new(scheme)
    child = preview.get_first_child()
    while child is not None:
        if isinstance(child, GtkSource.View):
            child.set_size_request(UIZoomManager.scale_px(120), -1)
            child.set_left_margin(UIZoomManager.scale_px(9))
            child.set_right_margin(UIZoomManager.scale_px(9))
            child.set_top_margin(UIZoomManager.scale_px(6))
            child.set_bottom_margin(UIZoomManager.scale_px(6))
            break
        child = child.get_next_sibling()
    return preview


class PageEditorView(Adw.PreferencesPage):

    @staticmethod
    def _create_install_button(label, uri):
        '''与构建页同款的普通按钮；点击用系统默认方式打开链接。'''
        button = Gtk.Button(label=label)
        button.set_valign(Gtk.Align.CENTER)
        button.connect('clicked', PageEditorView.on_install_button_clicked, uri)
        return button

    @staticmethod
    def on_install_button_clicked(button, uri):
        Gtk.show_uri(button.get_root(), uri, Gdk.CURRENT_TIME)

    @classmethod
    def _create_install_row(cls, title, uri, link_label):
        '''「未安装」行：标题 + 复用副标题 + 复制提示词图标 + 打开项目页按钮。

        默认隐藏，由控制器按依赖探测结果显隐；返回 (行, 复制提示词按钮)，
        复制按钮由控制器连接 clicked。
        '''
        row = Adw.ActionRow()
        row.set_title(title)
        row.set_subtitle(_('Not found on this machine. Copy the instructions and hand them to an AI agent, or open the project page to install it yourself.'))
        copy_button = Gtk.Button()
        copy_button.set_icon_name('edit-copy-symbolic')
        copy_button.set_valign(Gtk.Align.CENTER)
        copy_button.set_tooltip_text(_('Copy the installation instructions to the clipboard'))
        copy_button.update_property(
            [Gtk.AccessibleProperty.LABEL],
            [_('Copy the installation instructions to the clipboard')])
        row.add_suffix(copy_button)
        row.set_activatable_widget(copy_button)
        row.add_suffix(cls._create_install_button(link_label, uri))
        row.set_visible(False)
        return row, copy_button

    def __init__(self):
        Adw.PreferencesPage.__init__(self)
        scale_adw_clamps(self)
        self.set_title(_('Editor'))
        self.set_icon_name('accessories-text-editor-symbolic')

        # Appearance 分组（复刻 gnome-text-editor）：顶部 Markdown 预览 +
        # 下方 Gtk.FlowBox 的编辑器配色方案平铺网格。置于 Editor 页最前，
        # 与参考项目一致——配色选择属于编辑器外观设置。
        group_appearance = Adw.PreferencesGroup()
        group_appearance.set_title(_('Appearance'))
        self.add(group_appearance)

        # Markdown 预览：只读、等宽、显示行号、card 类（参考项目 preview+card），
        # 并显式设置与参考一致的边距（上下 8、左右 12，底部额外 24 与网格分隔）。
        self.preview_source_view = GtkSource.View()
        self.preview_source_view.set_editable(False)
        self.preview_source_view.set_cursor_visible(False)
        self.preview_source_view.set_monospace(True)
        self.preview_source_view.set_show_line_numbers(True)
        self.preview_source_view.set_top_margin(UIZoomManager.scale_px(8))
        self.preview_source_view.set_bottom_margin(UIZoomManager.scale_px(8))
        self.preview_source_view.set_left_margin(UIZoomManager.scale_px(12))
        self.preview_source_view.set_right_margin(UIZoomManager.scale_px(12))
        self.preview_source_view.set_margin_bottom(UIZoomManager.scale_px(24))
        self.preview_source_view.add_css_class('card')
        self.preview_source_view.add_css_class('scheme-preview')
        self.preview_source_view.add_css_class('preview')
        self.preview_source_view.set_size_request(-1, UIZoomManager.scale_px(140))
        group_appearance.add(self.preview_source_view)

        # 方案平铺网格：每行最多 4 个，不可框选（点击直接应用）。
        self.scheme_flowbox = Gtk.FlowBox()
        self.scheme_flowbox.add_css_class('scheme-flowbox')
        self.scheme_flowbox.set_hexpand(True)
        self.scheme_flowbox.set_column_spacing(UIZoomManager.scale_px(12))
        self.scheme_flowbox.set_row_spacing(UIZoomManager.scale_px(12))
        self.scheme_flowbox.set_max_children_per_line(4)
        self.scheme_flowbox.set_selection_mode(Gtk.SelectionMode.NONE)
        group_appearance.add(self.scheme_flowbox)

        # 字体：从 Appearance 页移入 Editor 页，配合上方预览 SourceView 提供
        # 实时预览（字体随全局 CSS 生效，行距在 on_line_spacing_changed 手动作用）。
        group_font = Adw.PreferencesGroup()
        group_font.set_title(_('Font'))
        self.add(group_font)

        font_string = FontManager.get_system_font() or 'Monospace'
        self.option_use_system_font = Adw.SwitchRow()
        self.option_use_system_font.set_title(_('Use the System Fixed Width Font'))
        self.option_use_system_font.set_subtitle(font_string)
        group_font.add(self.option_use_system_font)

        self.font_chooser_button = Gtk.FontDialogButton(dialog=Gtk.FontDialog())
        self.font_chooser_button.set_valign(Gtk.Align.CENTER)
        self.font_chooser_row = Adw.ActionRow()
        self.font_chooser_row.set_title(_('Set Editor Font'))
        self.font_chooser_row.add_suffix(self.font_chooser_button)
        group_font.add(self.font_chooser_row)

        self.line_spacing_spin = Adw.SpinRow()
        self.line_spacing_spin.set_title(_('Line spacing'))
        self.line_spacing_spin.set_subtitle(_('Extra vertical space between lines in pixels'))
        adjustment_line_spacing = Gtk.Adjustment(value=0, lower=0, upper=12, step_increment=1)
        self.line_spacing_spin.set_adjustment(adjustment_line_spacing)
        group_font.add(self.line_spacing_spin)

        group_tab_stops = Adw.PreferencesGroup()
        group_tab_stops.set_title(_('Tab Stops'))
        self.add(group_tab_stops)

        self.option_spaces_instead_of_tabs = Adw.SwitchRow()
        self.option_spaces_instead_of_tabs.set_title(_('Insert Spaces Instead of Tabs'))
        self.option_spaces_instead_of_tabs.set_subtitle(_('Use spaces when pressing Tab, instead of a tab character'))
        group_tab_stops.add(self.option_spaces_instead_of_tabs)

        self.tab_width_row = Adw.SpinRow()
        self.tab_width_row.set_title(_('Tab width'))
        adjustment = Gtk.Adjustment(value=1, lower=1, upper=8, step_increment=1)
        self.tab_width_row.set_adjustment(adjustment)
        # tab_width 同时决定已有 tab 字符的显示宽度与按 Tab 插入的缩进宽度
        # （document_controller / document_presenter 两处读取），旧 tooltip 的
        # "when spaces-instead-of-tabs enabled" 条件是错的。
        self.tab_width_row.set_subtitle(_('Width of a tab character, in spaces'))
        group_tab_stops.add(self.tab_width_row)
        self.tab_width_spinbutton = self.tab_width_row

        # 撤销栈深度：限制 GtkSource.Buffer 的 max-undo-levels，避免超大文档
        # 撤销栈无界增长占用过多内存。0 = 不限制（沿用旧版行为）。
        group_undo = Adw.PreferencesGroup()
        group_undo.set_title(_('Undo'))
        self.add(group_undo)

        self.max_undo_levels_row = Adw.SpinRow()
        self.max_undo_levels_row.set_title(_('Maximum undo depth'))
        # 首句与标题复述，只留补充信息（0 的含义 + 内存考量，原 tooltip 并入）。
        self.max_undo_levels_row.set_subtitle(_(
            '0 = unlimited. Lower values save memory for very large documents.'))
        adjustment_undo = Gtk.Adjustment(value=200, lower=0, upper=10000, step_increment=10)
        self.max_undo_levels_row.set_adjustment(adjustment_undo)
        group_undo.add(self.max_undo_levels_row)

        # Display 组：行号、右边距导引、高亮与可见字符都是文本区/gutter 的
        # 视觉显示。原先拆成 4 个单项组（Line numbers / Right margin /
        # Highlighting / Visible characters），单项组等于没有分组语义，
        # 反而稀释扫描锚点（HIG：把相关设置编为一组）。
        group_display = Adw.PreferencesGroup()
        group_display.set_title(_('Display'))
        self.add(group_display)

        self.option_show_line_numbers = Adw.SwitchRow()
        self.option_show_line_numbers.set_title(_('Show Line Numbers'))
        group_display.add(self.option_show_line_numbers)

        self.option_show_overview_map = Adw.SwitchRow()
        self.option_show_overview_map.set_title(_('Show Overview Map'))
        self.option_show_overview_map.set_subtitle(_('Show a small version of the file beside the text, to move around in it'))
        group_display.add(self.option_show_overview_map)

        self.option_show_right_margin = Adw.SwitchRow()
        self.option_show_right_margin.set_title(_('Show Right Margin Guide'))
        group_display.add(self.option_show_right_margin)

        self.right_margin_position_row = Adw.SpinRow()
        self.right_margin_position_row.set_title(_('Right margin column'))
        # 80 列惯例原在 tooltip（不可发现），上提为常显副标题。
        self.right_margin_position_row.set_subtitle(
            _('LaTeX documents are typically kept within 80 columns'))
        adjustment_right_margin = Gtk.Adjustment(value=80, lower=40, upper=200, step_increment=1)
        self.right_margin_position_row.set_adjustment(adjustment_right_margin)
        group_display.add(self.right_margin_position_row)

        self.option_highlight_current_line = Adw.SwitchRow()
        self.option_highlight_current_line.set_title(_('Highlight Current Line'))
        self.option_highlight_current_line.set_subtitle(_('Visually emphasize the line containing the cursor'))
        group_display.add(self.option_highlight_current_line)

        self.option_highlight_matching_brackets = Adw.SwitchRow()
        self.option_highlight_matching_brackets.set_title(_('Highlight Matching Brackets'))
        group_display.add(self.option_highlight_matching_brackets)

        self.option_highlight_matching_begin_end = Adw.SwitchRow()
        self.option_highlight_matching_begin_end.set_title(_('Highlight Matching \\begin/\\end'))
        group_display.add(self.option_highlight_matching_begin_end)

        self.option_highlight_same_word = Adw.SwitchRow()
        self.option_highlight_same_word.set_title(_('Highlight Same Word'))
        self.option_highlight_same_word.set_subtitle(_('Double-click a word to highlight it everywhere in the file'))
        group_display.add(self.option_highlight_same_word)

        self.option_show_line_endings = Adw.SwitchRow()
        self.option_show_line_endings.set_title(_('Show Line Endings'))
        self.option_show_line_endings.set_subtitle(_('Show ¶ at the end of each line'))
        group_display.add(self.option_show_line_endings)

        self.option_show_whitespace = Adw.SwitchRow()
        self.option_show_whitespace.set_title(_('Show Whitespace'))
        self.option_show_whitespace.set_subtitle(_('Show · for spaces and → for tabs'))
        group_display.add(self.option_show_whitespace)

        # Text flow 组：换行、折叠与 sticky scroll 同属长文档的阅读/导航行为。
        group_text_flow = Adw.PreferencesGroup()
        group_text_flow.set_title(_('Text Flow'))
        self.add(group_text_flow)

        self.option_line_wrapping = Adw.SwitchRow()
        self.option_line_wrapping.set_title(_('Enable Line Wrapping'))
        self.option_line_wrapping.set_subtitle(_('Wrap long lines instead of scrolling horizontally'))
        group_text_flow.add(self.option_line_wrapping)

        self.option_code_folding = Adw.SwitchRow()
        self.option_code_folding.set_title(_('Enable Code Folding'))
        self.option_code_folding.set_subtitle(_('Allow collapsing blocks of code such as environments'))
        group_text_flow.add(self.option_code_folding)

        self.option_sticky_scroll = Adw.SwitchRow()
        self.option_sticky_scroll.set_title(_('Enable Sticky Scroll for Sections'))
        self.option_sticky_scroll.set_subtitle(_('Show the current section header at the top of the editor while scrolling'))
        group_text_flow.add(self.option_sticky_scroll)

        # Search 组：查找栏的「在选区中搜索」自动策略。与 VS Code 的
        # editor.find.autoFindInSelection 对应；默认 never。
        group_search = Adw.PreferencesGroup()
        group_search.set_title(_('Find and Replace'))
        self.add(group_search)

        self.search_scope_values = ('never', 'always', 'multiline')
        self.option_auto_find_in_selection = Adw.ComboRow()
        self.option_auto_find_in_selection.set_title(_('Search in selection'))
        self.option_auto_find_in_selection.set_subtitle(
            _('Limit find to the selected text'))
        self.option_auto_find_in_selection.set_model(Gtk.StringList.new([
            _('Never'),
            _('Always'),
            _('Multiple lines only'),
        ]))
        group_search.add(self.option_auto_find_in_selection)

        group_math_preview = Adw.PreferencesGroup()
        group_math_preview.set_title(_('Math Preview'))
        self.add(group_math_preview)

        self.option_math_hover_preview = Adw.SwitchRow()
        self.option_math_hover_preview.set_title(_('Math Preview on Hover'))
        self.option_math_hover_preview.set_subtitle(_('Show a rendered preview of the formula under the mouse cursor'))
        self.option_math_hover_preview.set_tooltip_text(_(
            'Hover over a formula without holding any modifier key. Compiled '
            'with the configured LaTeX interpreter using this document\'s '
            'preamble; results are cached.'))
        group_math_preview.add(self.option_math_hover_preview)

        # 图形预览：TikZ 实时预览与它自己的编译延迟。与上面的「数学预览」
        # 分开成组——一个是悬停浮窗、一个是侧栏常驻视图，触发与宿主都不同。
        group_figure_preview = Adw.PreferencesGroup()
        group_figure_preview.set_title(_('Figure Preview'))
        self.add(group_figure_preview)

        self.option_tikz_live_preview = Adw.SwitchRow()
        self.option_tikz_live_preview.set_title(_('Live TikZ Preview'))
        self.option_tikz_live_preview.set_subtitle(_('Render the tikzpicture under the cursor in the preview sidebar'))
        self.option_tikz_live_preview.set_tooltip_text(_(
            'When the cursor is inside a tikzpicture and you stop typing, the '
            'figure is compiled with the root document\'s preamble and shown in '
            'the preview sidebar. The sidebar\'s file icon switches to this '
            'mode; results are cached, so repeated edits are fast.'))
        group_figure_preview.add(self.option_tikz_live_preview)

        self.tikz_preview_delay_row = Adw.SpinRow()
        self.tikz_preview_delay_row.set_title(_('Delay before compiling (seconds)'))
        self.tikz_preview_delay_row.set_subtitle(_('Wait time after the last keystroke'))
        adjustment_tikz_delay = Gtk.Adjustment(value=0.6, lower=0.3, upper=10.0, step_increment=0.1)
        self.tikz_preview_delay_row.set_adjustment(adjustment_tikz_delay)
        self.tikz_preview_delay_row.set_digits(1)
        group_figure_preview.add(self.tikz_preview_delay_row)

        # 拼写检查：pyenchant 后端；缺库或系统无词典时整组置灰。
        # chktex 是 linter 不是拼写检查，独立成 Linting 组（原先混在拼写组里）。
        group_linting = Adw.PreferencesGroup()
        group_linting.set_title(_('Linting'))
        self.add(group_linting)

        self.option_chktex = Adw.SwitchRow()
        self.option_chktex.set_title(_('Real-Time Linting (chktex)'))
        self.option_chktex.set_subtitle(_(
            'Run chktex in the background and underline possible problems'))
        group_linting.add(self.option_chktex)

        # 缺 chktex 时才出现（refresh_external_state 控制）：复制给 AI Agent 的
        # 安装提示词 + 打开项目页，与构建页的安装行同款。
        self.install_chktex_row, self.copy_chktex_prompt_button = self._create_install_row(
            _('Install chktex'), 'https://www.nongnu.org/chktex/',
            _('Get chktex'))
        group_linting.add(self.install_chktex_row)

        group_spellchecking = Adw.PreferencesGroup()
        group_spellchecking.set_title(_('Spell Checking'))
        self.add(group_spellchecking)

        self.option_spellchecking = Adw.SwitchRow()
        self.option_spellchecking.set_title(_('Check Spelling as You Type'))
        # 首句复述标题已删；右键建议的提示原在 tooltip（不可发现），并入副标题。
        self.option_spellchecking.set_subtitle(_(
            'Commands, math and verbatim regions are skipped. '
            'Right-click a marked word for suggestions.'))
        group_spellchecking.add(self.option_spellchecking)

        self.spellchecking_language_row = Adw.ComboRow()
        self.spellchecking_language_row.set_title(_('Language'))
        self.spellchecking_language_row.set_subtitle(_('Dictionary used for spell checking'))
        self.spellchecking_language_row.set_tooltip_text(_(
            'Additional languages can be installed via hunspell/aspell packages'))
        group_spellchecking.add(self.spellchecking_language_row)

        self.spellchecking_words_row = Adw.ActionRow()
        self.spellchecking_words_row.set_title(_('Manage Words'))
        self.spellchecking_words_row.set_subtitle(_(
            'View and edit ignored words and your user dictionary'))
        self.spellchecking_words_row.set_activatable(True)
        arrow = Gtk.Image.new_from_icon_name('go-next-symbolic')
        arrow.set_valign(Gtk.Align.CENTER)
        arrow.add_css_class('dimmed')
        self.spellchecking_words_row.add_suffix(arrow)
        group_spellchecking.add(self.spellchecking_words_row)

        # 缺 pyenchant 或缺词典时才出现（init 控制）：同款安装行。
        self.install_spellchecking_row, self.copy_spellchecking_prompt_button = self._create_install_row(
            _('Install Spell Checking Support'),
            'https://pyenchant.github.io/pyenchant/', _('Get pyenchant'))
        group_spellchecking.add(self.install_spellchecking_row)

        # 界面元素显隐：编辑器上方的快捷键栏与多文档标签栏（原先两个单项组
        # 合并为一组）。
        group_interface = Adw.PreferencesGroup()
        group_interface.set_title(_('Interface Elements'))
        self.add(group_interface)

        self.option_show_shortcuts_bar = Adw.SwitchRow()
        self.option_show_shortcuts_bar.set_title(_('Show Shortcuts Bar'))
        group_interface.add(self.option_show_shortcuts_bar)

        self.option_show_tab_bar = Adw.SwitchRow()
        self.option_show_tab_bar.set_title(_('Show Tab Bar'))
        # 非显然的行为（单文档自动隐藏）原在 tooltip，上提为常显副标题。
        self.option_show_tab_bar.set_subtitle(
            _('Hidden automatically when only one document is open'))
        group_interface.add(self.option_show_tab_bar)

        # 自动保存（崩溃恢复）：把缓冲区内容定时写入临时文件，
        # 应用崩溃后下次启动可恢复未保存的编辑。
        group_auto_save = Adw.PreferencesGroup()
        group_auto_save.set_title(_('Auto Save'))
        self.add(group_auto_save)

        self.option_auto_save_enabled = Adw.SwitchRow()
        self.option_auto_save_enabled.set_title(_('Enable Auto Save (Crash Recovery)'))
        self.option_auto_save_enabled.set_subtitle(_('Periodically save buffer to a temp file for crash recovery'))
        group_auto_save.add(self.option_auto_save_enabled)

        self.auto_save_delay_row = Adw.SpinRow()
        self.auto_save_delay_row.set_title(_('Auto save interval (seconds)'))
        adjustment_auto_save = Gtk.Adjustment(value=60, lower=10, upper=600, step_increment=5)
        self.auto_save_delay_row.set_adjustment(adjustment_auto_save)
        group_auto_save.add(self.auto_save_delay_row)

        # 外部变更：自动静默重载磁盘上被其他程序修改的文件。
        group_external_changes = Adw.PreferencesGroup()
        group_external_changes.set_title(_('External Changes'))
        self.add(group_external_changes)

        self.option_auto_reload_on_external_change = Adw.SwitchRow()
        self.option_auto_reload_on_external_change.set_title(_('Automatically Reload Changed Files'))
        # 旧 tooltip "Unsaved changes in the editor will be lost." 与实际行为
        # 相反：document_controller._can_auto_reload_silently 对有未保存修改的
        # 文档回退对话框，绝不静默覆盖。文案写真实行为。
        self.option_auto_reload_on_external_change.set_subtitle(
            _('Reload files modified by external applications without prompting. '
              'Files with unsaved changes always ask first.'))
        group_external_changes.add(self.option_auto_reload_on_external_change)

        # Git 集成（#216 gutter diff + #443 侧栏面板）：总开关关闭后
        # 不再执行任何 git 子进程，两个子开关可分别关闭 gutter 行级标记
        # 与侧栏面板。
        group_git = Adw.PreferencesGroup()
        group_git.set_title(_('Git Integration'))
        self.add(group_git)

        self.option_git_integration = Adw.SwitchRow()
        self.option_git_integration.set_title(_('Enable Git Integration'))
        self.option_git_integration.set_subtitle(_('Detect repositories and run git commands for open documents'))
        group_git.add(self.option_git_integration)

        self.option_git_gutter_diff = Adw.SwitchRow()
        self.option_git_gutter_diff.set_title(_('Show Change Marks in the Line Number Column'))
        self.option_git_gutter_diff.set_subtitle(_('Added, modified and deleted lines relative to HEAD'))
        group_git.add(self.option_git_gutter_diff)

        self.option_git_sidebar_panel = Adw.SwitchRow()
        self.option_git_sidebar_panel.set_title(_('Show the Git Sidebar Panel'))
        # Adw 行组件的 subtitle 走 Pango markup 渲染，源串需用 &amp; 实体
        # （与 insert_image_viewgtk 的 "Caption &amp; Label" 同一约定），
        # 裸 & 会触发 "Entity did not end with a semicolon" Gtk 警告。
        self.option_git_sidebar_panel.set_subtitle(_('Branch status, recent commits, and pull / commit / push actions'))
        group_git.add(self.option_git_sidebar_panel)

        # 新建文档默认设置：编码与行尾格式
        group_new_doc = Adw.PreferencesGroup()
        group_new_doc.set_title(_('New Document'))
        self.add(group_new_doc)

        self.option_default_encoding = Adw.ComboRow()
        self.option_default_encoding.set_title(_('Default encoding'))
        # "Default" 已暗示用于新建文档，删复述副标题；推荐值上提为常显副标题。
        self.option_default_encoding.set_subtitle(
            _('UTF-8 is the recommended choice for cross-platform collaboration'))
        encoding_list = Gtk.StringList.new([
            _('UTF-8'),
            _('ISO-8859-1'),
            _('Windows-1252'),
            _('UTF-16'),
        ])
        self.option_default_encoding.set_model(encoding_list)
        group_new_doc.add(self.option_default_encoding)

        self.option_default_line_ending = Adw.ComboRow()
        self.option_default_line_ending.set_title(_('Default line ending'))
        line_ending_list = Gtk.StringList.new([
            _('LF (Unix)'),
            _('CRLF (Windows)'),
            _('CR (old macOS)'),
        ])
        self.option_default_line_ending.set_model(line_ending_list)
        group_new_doc.add(self.option_default_line_ending)

        # 自动补全：开关留在 Editor 页；触发键与弹窗导航键在
        # Keyboard shortcuts 页的 Autocomplete 分组里。
        group_autocomplete = Adw.PreferencesGroup()
        group_autocomplete.set_title(_('Autocomplete'))
        self.add(group_autocomplete)

        self.option_autocomplete = Adw.SwitchRow()
        self.option_autocomplete.set_title(_('Suggest Matching LaTeX Commands'))
        self.option_autocomplete.set_subtitle(_('Show a completion popup as you type LaTeX commands'))
        group_autocomplete.add(self.option_autocomplete)

        # LaTeX Snippets：Editor 页只保留 Tab 开关与「管理片段」入口；
        # 完整列表在 PageSnippets 的二级页里，避免长列表撑高设置页。
        self.snippets_group = SnippetsGroupView()
        self.add(self.snippets_group)

        group_smart_typing = Adw.PreferencesGroup()
        group_smart_typing.set_title(_('Smart Typing'))
        self.add(group_smart_typing)

        self.option_smart_quotes = Adw.SwitchRow()
        self.option_smart_quotes.set_title(_('Automatically Add LaTeX Quotation Marks'))
        self.option_smart_quotes.set_subtitle(_("Replace a typed \" with `` or '', depending on what precedes the cursor"))
        group_smart_typing.add(self.option_smart_quotes)

        self.option_auto_subscript = Adw.SwitchRow()
        self.option_auto_subscript.set_title(_('Automatically Brace Subscripts and Superscripts'))
        self.option_auto_subscript.set_subtitle(_('Turn x_12 into x_{12} while typing in math'))
        group_smart_typing.add(self.option_auto_subscript)

        group_brackets = Adw.PreferencesGroup()
        group_brackets.set_title(_('Brackets and Blocks'))
        self.add(group_brackets)

        self.option_bracket_completion = Adw.SwitchRow()
        self.option_bracket_completion.set_title(_('Automatically Add Closing Brackets'))
        self.option_bracket_completion.set_subtitle(_('Insert a matching closing bracket when you type an opening one'))
        group_brackets.add(self.option_bracket_completion)

        self.option_selection_brackets = Adw.SwitchRow()
        # 旧标题 "Add brackets to selected text, instead of replacing it with
        # them"（上游遗留）极难解析：改为动宾短语 + 场景副标题。
        self.option_selection_brackets.set_title(_('Wrap Selection in Brackets'))
        self.option_selection_brackets.set_subtitle(_(
            'When you type an opening bracket with text selected, wrap the selection instead of replacing it'))
        group_brackets.add(self.option_selection_brackets)

        self.option_tab_jump_brackets = Adw.SwitchRow()
        self.option_tab_jump_brackets.set_title(_('Jump Over Closing Brackets With Tab'))
        self.option_tab_jump_brackets.set_subtitle(_('Press Tab to move past a closing bracket'))
        group_brackets.add(self.option_tab_jump_brackets)

        self.option_update_matching_blocks = Adw.SwitchRow()
        self.option_update_matching_blocks.set_title(_('Update Matching Begin / End Blocks'))
        self.option_update_matching_blocks.set_subtitle(_('Keep matching \\begin{} / \\end{} blocks in sync when you edit one'))
        group_brackets.add(self.option_update_matching_blocks)

        self.option_environment_autocomplete = Adw.SwitchRow()
        self.option_environment_autocomplete.set_title(_('Automatically Add Matching \\end{}'))
        self.option_environment_autocomplete.set_subtitle(_('When you type \\begin{, automatically insert the matching \\end{} (use Tab to jump to the content placeholder)'))
        group_brackets.add(self.option_environment_autocomplete)

        # 多光标编辑（标准编辑功能）：ExpanderRow 自带的启用开关作总开关，
        # 各手势/快捷键可单独关闭。
        group_multicursor = Adw.PreferencesGroup()
        group_multicursor.set_title(_('Multi-Cursor'))
        self.add(group_multicursor)

        self.option_multicursor = Adw.ExpanderRow()
        self.option_multicursor.set_title(_('Multi-Cursor Editing'))
        self.option_multicursor.set_subtitle(_(
            'Place multiple cursors and edit them simultaneously'))
        self.option_multicursor.set_show_enable_switch(True)
        self.option_multicursor.set_expanded(True)
        group_multicursor.add(self.option_multicursor)

        # 子开关标题即完整手势描述，复述性副标题一律删（8 行 × 一句改写只会
        # 增加扫描负担）。
        multicursor_rows = [
            ('multicursor_alt_click', _('Alt+Click to add or remove a cursor')),
            ('multicursor_alt_drag', _('Alt+Drag column selection')),
            ('multicursor_select_next', _('Select next occurrence')),
            ('multicursor_select_all', _('Select all occurrences')),
            ('multicursor_add_above', _('Add cursor above')),
            ('multicursor_add_below', _('Add cursor below')),
            ('multicursor_escape_clear', _('Escape clears extra cursors')),
            ('multicursor_multiedit', _('Edit at all cursors')),
        ]
        self.multicursor_switches = dict()
        for setting_name, title in multicursor_rows:
            switch = Adw.SwitchRow()
            switch.set_title(title)
            self.option_multicursor.add_row(switch)
            self.multicursor_switches[setting_name] = switch

        group_reset = Adw.PreferencesGroup()
        self.add(group_reset)

        self.reset_button = Gtk.Button(label=_('Reset Editor Settings'))
        self.reset_button.set_halign(Gtk.Align.END)
        group_reset.add(self.reset_button)
