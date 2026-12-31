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

import math
import os
import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import GLib, Gio, Gtk, Gdk, Adw

from setzer.ai_fix.availability import is_ai_agent_enabled
from setzer.collab.availability import is_collab_enabled
from setzer.app.service_locator import ServiceLocator
from setzer.dialogs.dialog_locator import DialogLocator
from setzer.app.ui_zoom import UIZoomManager
from setzer.popovers.popover_manager import PopoverManager
from setzer.settings.document_settings import DocumentSettings
from setzer.settings.settings import OVERVIEW_MAP_SIZES
from setzer.document import ime_preedit
from setzer.document.command_peek import command_peek
from setzer.document.bibtex.text_utils import (
    latex_to_unicode,
    protect_cases,
    unicode_to_latex,
)
from setzer.dialogs.document_wizard.file_templates import (
    FileTemplateError,
    copy_file_template,
    get_templates_directory,
    list_file_templates,
    save_file_template,
)
from setzer.example_project.opener import ExampleProjectOpener
from setzer.helpers import a11y, animation_prefs, sandbox, toast, uri_launcher, viewer_protocol
from setzer.helpers import path as path_helpers
from setzer.helpers.flatpak_access import is_loose_flatpak_document
from setzer.helpers.folder_project import find_main_documents
from setzer.workspace import document_capabilities
from setzer.vcs.git_repository import git_available
from setzer.widgets.search_highlight import escape_markup


class Actions(object):

    def __init__(self, workspace):
        self.workspace = workspace
        self.main_window = ServiceLocator.get_main_window()
        self.settings = ServiceLocator.get_settings()

        self.actions = dict()
        # 光标处命令速查的 popover 宿主（懒创建：从不速查的会话零开销）。
        self._command_peek = None
        # 最近关闭的已保存文档 filename 栈，供 Ctrl+Shift+T 重开（仅保留最多 5 个）。
        self._closed_document_stack = []
        # idle 去抖 id：update_actions 被多路信号频繁触发（modified_changed、
        # can_sync_changed、notify::can-undo/can-redo、notify::has-selection、
        # adjustment changed 等），单次按键可能连续触发若干次。去抖后合并为
        # 一次实际刷新，避免重复 set_enabled 调用。
        self._update_actions_idle_id = None
        # 侧栏动画期间编辑器重排会高频改 vadjustment 上界，触发的全量动作
        # 刷新推迟到动画结束后合并执行一次（动画帧不做上百个 set_enabled）。
        self._update_actions_after_animation_id = None
        self.add_action('new-latex-document', self.new_latex_document)
        self.add_action('new-typst-document', self.new_typst_document)
        self.add_action('new-bibtex-document', self.new_bibtex_document)
        self.add_action('new-from-file-template', self.new_from_file_template)
        self.add_action('save-document-as-template', self.save_document_as_template)
        self.add_action('new-from-document-wizard', self.new_from_document_wizard)
        self.add_action('create-example-project', self.create_example_project)
        self.add_action('open-document-dialog', self.open_document_dialog)
        self.add_action('open-folder-dialog', self.open_folder_dialog)
        self.add_action('open-folder-for-access', self.open_folder_for_access)
        self.add_action('show-open-docs', self.show_open_documents)
        # Recent-file management is shared by the welcome page, the document
        # switcher and the main menu. Filenames travel as string targets; the
        # workspace remains the single owner of pin/remove/clear state.
        self.add_action('open-recent-document', self.open_recent_document, GLib.VariantType('s'))
        self.add_action('pin-recent-document', self.pin_recent_document, GLib.VariantType('s'))
        self.add_action('remove-recent-document', self.remove_recent_document, GLib.VariantType('s'))
        self.add_action('copy-recent-document-path', self.copy_recent_document_path, GLib.VariantType('s'))
        self.add_action('open-recent-document-folder', self.open_recent_document_folder, GLib.VariantType('s'))
        self.add_action('open-recent-document-terminal', self.open_recent_document_terminal, GLib.VariantType('s'))
        self.add_action('clear-recent-documents', self.clear_recent_documents)
        # 崩溃恢复入口（主菜单兜底）：启动残留挂出的非模态入口，无待处理
        # 条目时灰显。
        self.add_action('recover-unsaved-documents', self.recover_unsaved_documents)
        recent_toggle_action = Gio.SimpleAction.new_stateful(
            'toggle-recent-documents', None,
            GLib.Variant.new_boolean(bool(self.settings.get_value(
                'preferences', 'show_recent_documents'))))
        recent_toggle_action.connect('activate', self.toggle_recent_documents)
        self.main_window.add_action(recent_toggle_action)
        self.actions['toggle-recent-documents'] = recent_toggle_action
        self.actions['clear-recent-documents'].set_enabled(
            bool(self.workspace.recently_opened_documents))
        self.settings.connect('settings_changed', self.on_recent_setting_changed)

        overview_toggle_action = Gio.SimpleAction.new_stateful(
            'toggle-overview-map', None,
            GLib.Variant.new_boolean(bool(self.settings.get_value(
                'preferences', 'show_overview_map'))))
        overview_toggle_action.connect('activate', self.toggle_overview_map)
        self.main_window.add_action(overview_toggle_action)
        self.actions['toggle-overview-map'] = overview_toggle_action

        overview_size_action = Gio.SimpleAction.new_stateful(
            'set-overview-map-size', GLib.VariantType('s'),
            GLib.Variant('s', self._overview_map_size_value()))
        overview_size_action.connect('activate', self.set_overview_map_size)
        self.main_window.add_action(overview_size_action)
        self.actions['set-overview-map-size'] = overview_size_action
        self.settings.connect(
            'settings_changed', self.on_overview_map_setting_changed)
        self.add_action('build', self.build)
        self.add_action('save-and-build', self.save_and_build)
        self.add_action('show-build-log', self.show_build_log)
        self.add_action('close-build-log', self.close_build_log)
        self.add_action('save', self.save)
        self.add_action('save-as', self.save_as)
        self.add_action('save-all', self.save_all)
        self.add_action('save-session', self.save_session)
        # 打开工作区（.stzs）。内部名沿用 restore-session：快捷键设置键
        # restore_session（Ctrl+Shift+J）与用户已保存的配置都绑在这个名字上，
        # 改名要连设置一起迁移；用户可见文案已是「Open Workspace」。
        self.add_action('restore-session', self.open_workspace)
        self.add_action('export-pdf-as', self.export_pdf_as)
        self.add_action('export-project-package', self.export_project_package)
        self.add_action('print', self.print_document)
        self.add_action('close-all-documents', self.close_all)
        self.add_action('close-active-document', self.close_active_document)
        self.add_action('reopen-last-closed-document', self.reopen_last_closed_document)
        # 标签条右键菜单：固定/取消固定与关闭目标标签。无菜单打开（快捷键
        # 路径）时目标回退为当前活跃文档，见各回调。pin-tab 用布尔 stateful
        # action：菜单渲染为单一「Pin Tab」勾选项（checkmark 即 pinned 状态），
        # enable/state 在 update_actions 按活跃文档同步，setup-menu 时按目标
        # 文档覆盖。
        pin_action = Gio.SimpleAction.new_stateful(
            'pin-tab', None, GLib.Variant.new_boolean(False))
        pin_action.connect('activate', self.pin_tab)
        self.main_window.add_action(pin_action)
        self.actions['pin-tab'] = pin_action
        self.add_action('close-tab', self.close_tab)
        self.add_action('close-others', self.close_others)
        # 标签条右键菜单的文件路径动作：目标解析与 pin-tab/close-tab 一致
        # （菜单目标优先，回退活跃文档）。未命名文档（无 filename）时禁用，
        # 由菜单项的 hidden-when='action-disabled' 自动隐藏整段。
        self.add_action('tab-copy-path', self.tab_copy_path)
        self.add_action('tab-copy-relative-path', self.tab_copy_relative_path)
        self.add_action('tab-open-folder', self.tab_open_containing_folder)
        self.add_action('tab-open-terminal', self.tab_open_terminal)
        self.add_action('go-to-line', self.go_to_line)
        self.add_action('toggle-bookmark', self.toggle_bookmark)
        self.add_action('next-bookmark', self.next_bookmark)
        self.add_action('previous-bookmark', self.previous_bookmark)
        self.add_action('clear-bookmarks', self.clear_bookmarks)
        self.add_action('duplicate-line', self.duplicate_line)
        self.add_action('delete-line', self.delete_line)
        self.add_action('move-line-up', self.move_line_up)
        self.add_action('move-line-down', self.move_line_down)
        self.add_action('indent', self.indent)
        self.add_action('outdent', self.outdent)

        self.add_action('show-document-wizard', self.start_wizard, None)
        self.add_action('insert-before-after', self.insert_before_after, GLib.VariantType('as'))
        self.add_action('insert-symbol', self.insert_symbol, GLib.VariantType('as'))
        # Text transformations (right-click submenu, parameter is the
        # transform name: "protect" / "unicode-to-latex" / "latex-to-unicode").
        self.add_action('transform-text', self.transform_text, GLib.VariantType('s'))
        self.add_action('insert-after-packages', self.insert_after_packages, GLib.VariantType('as'))
        self.add_action('insert-before-document-end', self.insert_before_document_end, GLib.VariantType('as'))
        self.add_action('add-packages', self.add_packages, GLib.VariantType('as'))
        self.add_action('include-bibtex-file', self.start_include_bibtex_file_dialog, None)
        self.add_action('manage-bibliography', self.start_bibliography_manager, None)
        self.add_action('include-latex-file', self.start_include_latex_file_dialog, None)
        self.add_action('add-remove-packages-dialog', self.start_add_remove_packages_dialog, None)
        self.add_action('show-preamble-assistant', self.show_preamble_assistant, None)
        self.add_action('insert-image-dialog', self.start_insert_image_dialog, None)
        self.add_action('insert-snippet-dialog', self.start_insert_snippet_dialog, None)
        self.add_action('insert-table-dialog', self.start_insert_table_dialog, None)
        self.add_action('insert-matrix-dialog', self.start_insert_matrix_dialog, None)
        self.add_action('toggle-comment', self.toggle_comment)
        self.add_action('fold-all', self.fold_all)
        self.add_action('unfold-all', self.unfold_all)
        # 拼写检查右键菜单动作：替换建议（参数 [offset_str, word, suggestion]）、
        # 会话内忽略、加入用户词典。仅对有 spellchecking 的文档生效。
        self.add_action('spell-replace', self.spell_replace, GLib.VariantType('as'))
        self.add_action('spell-ignore', self.spell_ignore, GLib.VariantType('s'))
        self.add_action('spell-add', self.spell_add, GLib.VariantType('s'))
        # AI 批注：添加批注（popover 写要求 + 预制提示词，落模型）与直发
        # 选区（不落批注，经统一发送控制器进 Agent 会话）。快捷键路径同效。
        self.add_action('ai-add-annotation', self.ai_add_annotation)
        self.add_action('ai-send-selection', self.ai_send_selection)
        self.add_action('ai-annotate-pdf', self.ai_annotate_pdf)
        self.add_action('ai-send-pdf', self.ai_send_pdf)
        self._ai_annotation_popover = None
        self._ai_direct_send_popover = None
        # 每次 PDF 映射/等待使用独立请求序号。区域 generation 只能识别几何
        # 变化，无法识别同一框上的重复触发；请求序号还可作废旧 settle 链。
        self._pdf_annotation_request_seq = 0
        # AI 批注弹窗的帧级稳定门槛：settle（弹出前）与重锚（弹出后）都以
        # 「锚点矩形连续 N 帧不变」为准——滚动对齐、视图分配与异步高亮行高
        # 都是渐进生效的，任何一项未停都会改变矩形。60Hz 下 8 帧 ≈ 133ms。
        self._ai_settle_stable_frames = 8
        self._ai_reanchor_stable_frames = 20
        self.add_action('view-pdf', self.view_pdf)
        self.add_action('forward-sync', self.forward_sync)
        # 侧栏面板开关：命令面板里「Git」「AI Agent」两条入口。启用条件在
        # _update_actions_now 按文档与偏好同步（与侧栏切换器档位的显示一致）。
        self.add_action('toggle-ai-panel', self.toggle_ai_panel)
        self.add_action('toggle-git-panel', self.toggle_git_panel)
        self.add_action('toggle-collab-panel', self.toggle_collab_panel)
        # Git 面板刷新：分支行刷新按钮、命令面板与可配置快捷键共用
        # （git_refresh 默认不占键位，用户在偏好设置里自行绑定）。
        self.add_action('git-refresh', self.refresh_git_panel)

        # Label context menu actions (right-click on \ref{...})
        self.add_action('jump-to-definition', self.jump_to_definition, GLib.VariantType('s'))
        self.add_action('copy-ref', self.copy_ref_label, GLib.VariantType('s'))
        self.add_action('copy-pageref', self.copy_pageref_label, GLib.VariantType('s'))
        self.add_action('copy-autoref', self.copy_autoref_label, GLib.VariantType('s'))
        self.add_action('find-all-refs', self.find_all_refs, GLib.VariantType('s'))
        # PhiTeX 直查 label 的排版位置/裁图（watch 的 where/png 子命令）
        self.add_action('show-label-in-pdf', self.show_label_in_pdf,
                        GLib.VariantType('s'))
        self.add_action('copy-label-png', self.copy_label_png,
                        GLib.VariantType('s'))

        self.add_action('start-search', self.start_search)
        self.add_action('start-search-and-replace', self.start_search_and_replace)
        self.add_action('project-search-and-replace', self.project_search_and_replace)
        self.add_action('find-next', self.find_next)
        self.add_action('find-previous', self.find_previous)
        self.add_action('stop-search', self.stop_search)

        # Multi-cursor actions
        self.add_action('select-next-occurrence', self.select_next_occurrence)
        self.add_action('select-all-occurrences', self.select_all_occurrences)
        self.add_action('add-cursor-above', self.add_cursor_above)
        self.add_action('add-cursor-below', self.add_cursor_below)
        self.add_action('clear-multi-cursor', self.clear_multi_cursor)

        self.add_action('cut', self.cut)
        self.add_action('copy', self.copy)
        self.add_action('paste', self.paste)
        self.add_action('delete-selection', self.delete_selection)
        self.add_action('select-all', self.select_all)
        self.add_action('undo', self.undo)
        self.add_action('redo', self.redo)

        self.add_action('zoom-in', self.zoom_in)
        self.add_action('zoom-out', self.zoom_out)
        self.add_action('reset-zoom', self.reset_zoom)

        # 有状态 action：state 为当前 fit 模式（none / width / text-width /
        # height）。菜单里三个 fit 项以 target 设各模式，GTK 自动在激活项前绘制
        # 对钩，与数值缩放的 preview-set-zoom-level 并列、互斥。
        preview_fit_mode_action = Gio.SimpleAction.new_stateful(
            'preview-fit-mode', GLib.VariantType('s'), GLib.Variant('s', 'none'))
        preview_fit_mode_action.connect('activate', self.preview_set_fit_mode)
        self.main_window.add_action(preview_fit_mode_action)
        self.actions['preview-fit-mode'] = preview_fit_mode_action
        # 有状态 action：state 为当前缩放级别（double）。菜单项以 target 设置各级
        # 别，GTK 自动在 target 与 state 匹配的项前绘制对钩（radio/check 指示符），
        # 与 set-build-interpreter 的实现一致——这是标准做法。
        preview_set_zoom_level_action = Gio.SimpleAction.new_stateful(
            'preview-set-zoom-level', GLib.VariantType('d'), GLib.Variant('d', 1.0))
        preview_set_zoom_level_action.connect('activate', self.preview_set_zoom_level)
        self.main_window.add_action(preview_set_zoom_level_action)
        self.actions['preview-set-zoom-level'] = preview_set_zoom_level_action

        # Preview context menu actions
        self.add_action('preview-rotate-cw', self.preview_rotate_cw)
        self.add_action('preview-rotate-ccw', self.preview_rotate_ccw)
        self.add_action('preview-open-link', self.preview_open_link)
        self.add_action('preview-copy-link', self.preview_copy_link)
        self.add_action('preview-copy-image', self.preview_copy_image, GLib.VariantType('i'))
        self.add_action('preview-save-image', self.preview_save_image, GLib.VariantType('i'))
        self.add_action('preview-search-pdf', self.preview_search_pdf)
        self.add_action('preview-show-source', self.preview_show_source)
        self.add_action('preview-zoom-in', self.preview_zoom_in)
        self.add_action('preview-zoom-out', self.preview_zoom_out)
        self.add_action('preview-print', self.preview_print_pdf)
        self.add_action('preview-open-external-viewer', self.preview_open_external_viewer)
        self.add_action('preview-diff-review-change', self.preview_diff_review_change)
        self.add_action('preview-diff-accept-change', self.preview_diff_accept_change)
        self.add_action('preview-diff-revert-change', self.preview_diff_revert_change)
        self.add_action('preview-diff-previous-change', self.preview_diff_previous_change)
        self.add_action('preview-diff-next-change', self.preview_diff_next_change)
        self.add_action('preview-diff-show-current', self.preview_diff_show_current)

        # Stateful recolor action: boolean state drives the checkmark in menu.
        recolor_action = Gio.SimpleAction.new_stateful(
            'preview-recolor', None, GLib.Variant.new_boolean(False))
        recolor_action.connect('activate', self.preview_toggle_recolor)
        self.main_window.add_action(recolor_action)
        self.actions['preview-recolor'] = recolor_action

        single_page_action = Gio.SimpleAction.new_stateful(
            'preview-single-page', None, GLib.Variant.new_boolean(False))
        single_page_action.connect('activate', self.preview_toggle_single_page)
        self.main_window.add_action(single_page_action)
        self.actions['preview-single-page'] = single_page_action

        # 预览栏两档（整篇 PDF / TikZ 片段图）。state 由 PreviewPanelPresenter
        # 依实际模式同步，命令面板据此显示条目；刻意不绑默认快捷键。
        snippet_mode_action = Gio.SimpleAction.new_stateful(
            'toggle-preview-snippet-mode', None, GLib.Variant.new_boolean(False))
        snippet_mode_action.connect('activate', self.toggle_preview_snippet_mode)
        self.main_window.add_action(snippet_mode_action)
        self.actions['toggle-preview-snippet-mode'] = snippet_mode_action

        # Diff 视图：toggle 语义（在 diff 档与 pdf 档之间切换），与预览栏
        # 两档同一范式。另有独立的 refresh / clear-baseline 动作，菜单、
        # 命令面板、快捷键三处共用同一入口。
        diff_view_action = Gio.SimpleAction.new_stateful(
            'toggle-diff-view', None, GLib.Variant.new_boolean(False))
        diff_view_action.connect('activate', self.toggle_diff_view)
        self.main_window.add_action(diff_view_action)
        self.actions['toggle-diff-view'] = diff_view_action
        self.add_action('diff-refresh', self.refresh_diff_view)
        self.add_action('diff-clear-baseline', self.clear_diff_baseline)
        self.add_action('diff-set-baseline', self.set_diff_baseline)
        # 全屏 PDF 预览。主窗口走 Workspace.preview_presentation（编辑器整列
        # 收起）；独立预览窗口走其自身的系统全屏，路由在 Workspace 中分流。
        # 按钮/菜单/命令面板/快捷键共用这一动作。
        self.add_action(
            'toggle-preview-presentation', self.toggle_preview_presentation)

        self.add_action('show-preferences-dialog', self.show_preferences_dialog)
        self.add_action('show-document-properties', self.show_document_properties)
        # 换行符统一入口：混合换行符的文件此前会在保存时被按"见过一次 CRLF"
        # 整篇改写而毫无提示。这两个动作把选择权交回用户（命令面板可见，
        # 不进快捷键表——不是高频操作）。
        self.add_action('convert-line-ending-lf', self.convert_line_ending_lf)
        self.add_action('convert-line-ending-crlf', self.convert_line_ending_crlf)
        self.add_action('show-shortcuts-dialog', self.show_shortcuts_dialog)
        self.add_action('show-command-palette', self.show_command_palette)
        self.add_action('show-about-dialog', self.show_about_dialog)
        self.add_action('check-for-updates', self.check_for_updates)
        self.add_action('show-context-menu', self.show_context_menu)
        # 打开帮助窗口（汉堡菜单 Help 项与 F1 共用）：帮助是独立参考资料
        # 窗口，与右栏预览无任何关系，所以这里不再有任何"侧栏"语义。
        self.add_action('show-help', self.show_help)
        self.add_action('show-collab-discuss', self.show_collab_discuss)
        self.add_action('share-project', self.share_project)
        self.add_action('show-typst-help', self.show_typst_help)
        self.add_action('set-root-document', self.set_root_document)
        self.add_action('unset-root-document', self.unset_root_document)
        # 光标处速查（Shift+F1）：不打开窗口，在编辑器原地弹一个 popover。
        self.add_action('command-help', self.show_command_help)
        # toggle-fullscreen 使用 PropertyAction 绑定 MainWindow.fullscreened 属性，
        # 无需手工 set_state / 回调——GTK 自动翻转布尔属性并同步 UI。
        fullscreen_action = Gio.PropertyAction.new('toggle-fullscreen', self.main_window, 'fullscreened')
        self.main_window.add_action(fullscreen_action)
        self.actions['toggle-fullscreen'] = fullscreen_action

        # 每文档 LaTeX 解释器覆盖（优先于全局 preferences['latex_interpreter']）。
        # 用 stateful action（字符串状态）使菜单项自动以勾选态反映当前选中值。
        build_interpreter_action = Gio.SimpleAction.new_stateful(
            'set-build-interpreter', GLib.VariantType.new('s'), GLib.Variant('s', 'default'))
        build_interpreter_action.connect('activate', self.on_set_build_interpreter)
        self.main_window.add_action(build_interpreter_action)
        self.actions['set-build-interpreter'] = build_interpreter_action

        self.actions['quit'] = Gio.SimpleAction.new('quit', None)
        self.main_window.add_action(self.actions['quit'])

        self.workspace.connect('new_document', self.on_new_document)
        # BuildSystem 可能晚于 new_document 才挂接（会话恢复的非活跃轻量
        # 文档在激活时才建工具链）：就绪时补连 can_sync_changed。
        self.workspace.connect('latex_toolchain_ready', self.on_latex_toolchain_ready)
        self.workspace.connect('document_removed', self.on_document_removed)
        # 关闭栈的入栈发生在 presenter 的 document_removed 回调里（本回调
        # 之前），需再监听一次才能让 reopen 动作的 enabled 状态跟上。
        self.workspace.connect('update_closed_documents', self.on_closed_documents_changed)
        self.workspace.connect('update_recently_opened_documents', self.on_recent_documents_changed)
        self.workspace.connect('new_inactive_document', self.on_new_inactive_document)
        self.workspace.connect('new_active_document', self.on_new_active_document)
        # 根文档的挂载/解绑会改变 can_build 与导言区助手的可用性（两者都经
        # root_document 解析目标文档）。原先无人监听该信号：解绑根文档后
        # build / preamble 菜单项会保持过期的启用态，点了毫无反应。
        self.workspace.connect('root_state_change', self.on_root_state_change)

        self.update_actions()

    def add_action(self, name, callback, parameter=None):
        self.actions[name] = Gio.SimpleAction.new(name, parameter)
        self.main_window.add_action(self.actions[name])
        self.actions[name].connect('activate', callback)

    def on_new_document(self, workspace, document):
        if document.is_latex_document():
            # 工具链可能尚未挂接：无 build_system 则跳过，等
            # latex_toolchain_ready 补连。两个入口互斥（创建即挂接时
            # ready 不再发出），不会双连。
            if getattr(document, 'build_system', None) is not None:
                document.build_system.connect('can_sync_changed', self.on_can_sync_changed)
        self.update_actions()

    def on_latex_toolchain_ready(self, workspace, document):
        '''延迟挂接的工具链就绪：补连 can_sync_changed，使 forward sync
        动作的可用性随编译状态实时更新。'''
        if document.is_latex_document():
            build_system = getattr(document, 'build_system', None)
            if build_system is not None:
                build_system.connect('can_sync_changed', self.on_can_sync_changed)

    def on_document_removed(self, workspace, document):
        if document.is_latex_document():
            # 从未激活过的轻量文档没有工具链，无需断连。
            build_system = getattr(document, 'build_system', None)
            if build_system is not None:
                build_system.disconnect('can_sync_changed', self.on_can_sync_changed)
        self.update_actions()

    def on_closed_documents_changed(self, workspace, closed_stack):
        self.update_actions()

    def on_new_inactive_document(self, workspace, document):
        document.disconnect('modified_changed', self.on_modified_changed)
        document.source_buffer.disconnect_by_func(self.on_undo_changed)
        document.source_buffer.disconnect_by_func(self.on_redo_changed)
        document.source_buffer.disconnect_by_func(self.on_has_selection_changed)
        document.view.scrolled_window.get_vadjustment().disconnect_by_func(self.on_adjustment_changed)

    def on_new_active_document(self, workspace, document):
        self.update_actions()
        document.connect('modified_changed', self.on_modified_changed)
        document.source_buffer.connect('notify::can-undo', self.on_undo_changed)
        document.source_buffer.connect('notify::can-redo', self.on_redo_changed)
        document.source_buffer.connect('notify::has-selection', self.on_has_selection_changed)
        document.view.scrolled_window.get_vadjustment().connect('changed', self.on_adjustment_changed)

    def on_modified_changed(self, document):
        self.update_actions()

    def on_root_state_change(self, workspace, state=None):
        self.update_actions()

    def on_can_sync_changed(self, document, can_sync):
        self.update_actions()

    def on_undo_changed(self, buffer, can_undo):
        self.update_actions()

    def on_redo_changed(self, buffer, can_redo):
        self.update_actions()

    def on_has_selection_changed(self, buffer, has_selection):
        self.update_actions()

    def on_adjustment_changed(self, adjustment):
        if animation_prefs.is_sidebar_animating():
            self._schedule_actions_after_animation()
            return
        self.update_actions()

    def _schedule_actions_after_animation(self):
        if self._update_actions_after_animation_id is not None:
            return
        self._update_actions_after_animation_id = GLib.timeout_add(
            80, self._run_actions_after_animation)

    def _run_actions_after_animation(self):
        self._update_actions_after_animation_id = None
        if animation_prefs.is_sidebar_animating():
            self._schedule_actions_after_animation()
            return False
        self._update_actions_now()
        return False

    def update_actions(self):
        # 去抖入口：仅调度一次 idle，实际刷新在 _update_actions_now 中进行。
        # 多路信号在一个事件循环周期内连续触发时，只跑一次实际刷新。
        if self._update_actions_idle_id is None:
            self._update_actions_idle_id = GLib.idle_add(self._update_actions_idle)

    def _update_actions_idle(self):
        self._update_actions_idle_id = None
        self._update_actions_now()
        return False

    def _sync_ai_actions(self, enabled):
        '''源码侧 AI 动作（菜单与快捷键共用）随总开关启用/禁用。'''
        self.actions['ai-add-annotation'].set_enabled(enabled)
        self.actions['ai-send-selection'].set_enabled(enabled)

    def _update_actions_now(self):
        document = self.workspace.get_active_document()
        document_active = document != None
        document_active_is_latex = document_active and document.is_latex_document()
        document_active_is_bibtex = document_active and document.is_bibtex_document()
        enable_save = document_active and (document.source_buffer.get_modified() or document.get_filename() == None)
        has_selection = document_active and document.source_buffer.get_has_selection()
        if document_active and document.is_typst_document():
            sync_document = self.workspace.get_root_or_active_typst_document()
        elif self.workspace.root_document != None: sync_document = self.workspace.root_document
        else: sync_document = self.workspace.get_preview_target_document()
        # 目标可能是未挂工具链的轻量文档（会话恢复后从未激活）。
        sync_build_system = getattr(sync_document, 'build_system', None) if sync_document is not None else None
        preview_target = self.workspace.get_preview_target_document()
        sync_preview = (getattr(preview_target, 'preview', None)
                        if preview_target is not None else None)
        diff_forward_available = bool(
            sync_preview is not None
            and getattr(sync_preview, 'can_forward_sync_diff', lambda: False)())
        forward_sync_available = (diff_forward_available or
                                  (sync_build_system != None
                                   and sync_build_system.can_forward_sync()))
        can_build = (self.workspace.get_root_or_active_buildable_document() != None)
        can_reset_zoom = UIZoomManager.is_zoomed()
        can_zoom_in = UIZoomManager.can_zoom_in()
        can_zoom_out = UIZoomManager.can_zoom_out()

        self.actions['close-active-document'].set_enabled(document_active)
        self.actions['close-all-documents'].set_enabled(document_active)
        self.actions['clear-recent-documents'].set_enabled(
            bool(self.workspace.recently_opened_documents))
        # 崩溃恢复入口：仅在有待处理的崩溃副本时可用（否则灰显而非隐藏，
        # 避免菜单项随状态跳动）。
        recovery = getattr(self.workspace, 'recovery', None)
        self.actions['recover-unsaved-documents'].set_enabled(
            recovery is not None and recovery.has_pending)
        # 标签条右键菜单动作：无文档打开时禁用（菜单项灰显）。快捷键路径
        # 的目标回退同为活跃文档，语义一致。pin-tab 的 state 只反映菜单
        # 勾选态；行为仍由 pin_tab() 按实时 pinned 状态 toggle，state 过期
        # 不会影响实际动作。
        self.actions['close-tab'].set_enabled(document_active)
        self.actions['close-others'].set_enabled(document_active)
        self.actions['pin-tab'].set_enabled(document_active)
        self.actions['pin-tab'].set_state(GLib.Variant.new_boolean(
            document_active and self.workspace.is_document_pinned(document)))
        has_file_path = document_active and bool(document.get_filename())
        for name in ('tab-copy-path', 'tab-copy-relative-path',
                     'tab-open-folder', 'tab-open-terminal'):
            self.actions[name].set_enabled(has_file_path)
        self.actions['reopen-last-closed-document'].set_enabled(len(self._closed_document_stack) > 0)
        self.actions['save-session'].set_enabled(document_active)
        self.actions['save'].set_enabled(enable_save)
        self.actions['save-as'].set_enabled(document_active)
        # Export PDF As…：仅当已 build 出 PDF（preview.pdf_filename 已就绪）时启用。
        pdf_document = self.workspace.get_preview_target_document()
        pdf_document_preview = getattr(pdf_document, 'preview', None) if pdf_document is not None else None
        has_pdf = pdf_document_preview is not None and pdf_document_preview.pdf_filename is not None
        self.actions['print'].set_enabled(has_pdf)
        self.actions['export-pdf-as'].set_enabled(has_pdf)
        self.actions['share-project'].set_enabled(
            document_active and bool(document.get_filename())
            and is_collab_enabled(self.settings))
        self.actions['save-all'].set_enabled(len(self.workspace.get_unsaved_documents()) > 0)
        # 文档分析对话框（文档属性 / 导言区助手）只对打开的文档有意义。
        # 欢迎页（无任何文档）模式下必须灰显：两者回调原本只是静默 return，
        # 菜单可点却毫无反应，属于误导。
        self.actions['show-document-properties'].set_enabled(document_active)
        self.actions['convert-line-ending-lf'].set_enabled(document_active)
        self.actions['convert-line-ending-crlf'].set_enabled(document_active)
        # 导言区助手依赖已保存的 LaTeX 文档（未保存的 untitled 文档没有磁盘
        # 路径，preamble 分析无从谈起）。目标文档解析同 headerbar 的 UI
        # 敏感态，条件与回调前置检查一致。
        latex_target = self.workspace.get_root_or_active_latex_document()
        self.actions['show-preamble-assistant'].set_enabled(
            latex_target is not None and latex_target.get_filename() is not None)
        # 帮助不需要任何文档前提：LaTeX 手册是全局参考资料，欢迎页、
        # 纯 BibTeX / Typst 会话里都该能用。动作常驻启用。
        self.actions['show-help'].set_enabled(True)
        self.actions['show-collab-discuss'].set_enabled(
            is_collab_enabled(self.settings))
        self.actions['show-typst-help'].set_enabled(True)
        has_root_candidates = any(
            document_capabilities.is_root_candidate(doc)
            for doc in self.workspace.open_documents)
        self.actions['set-root-document'].set_enabled(has_root_candidates)
        self.actions['unset-root-document'].set_enabled(
            self.workspace.get_explicit_root_document() is not None)
        # 光标处速查需要一份 LaTeX 源码视图才有「光标处的命令」可言。
        # （Typst 也有自己的手册，但索引是 LaTeX2e 的，查了只会给错页。）
        self.actions['command-help'].set_enabled(document_active_is_latex)
        self.actions['add-remove-packages-dialog'].set_enabled(document_active_is_latex)
        self.actions['insert-snippet-dialog'].set_enabled(document_active_is_latex)
        self.actions['insert-table-dialog'].set_enabled(document_active_is_latex)
        self.actions['insert-matrix-dialog'].set_enabled(document_active_is_latex)
        collab = getattr(self.workspace, '_collab_session', None)
        if collab is not None and document is not None and collab.handles_document(document):
            self.actions['redo'].set_enabled(document_active and collab.can_redo(document))
            self.actions['undo'].set_enabled(document_active and collab.can_undo(document))
        else:
            self.actions['redo'].set_enabled(document_active and document.source_buffer.get_can_redo())
            self.actions['undo'].set_enabled(document_active and document.source_buffer.get_can_undo())
        # 无选区时复制/剪切作用于光标整行，因此只要有活动文档即可用，不再按
        # 选区门控（否则右键菜单项在无选区时误灰）。delete-selection 仍看选区。
        self.actions['cut'].set_enabled(document_active)
        self.actions['copy'].set_enabled(document_active)
        # delete-selection 仍只看主选区：它的回调是 buffer.delete_selection，
        # 语义就是「主选区」，不随多光标扩。
        self.actions['delete-selection'].set_enabled(has_selection)
        self.actions['paste'].set_enabled(document_active)
        self.actions['select-all'].set_enabled(document_active)
        self.actions['start-search'].set_enabled(document_active)
        self.actions['start-search-and-replace'].set_enabled(document_active)
        self.actions['find-next'].set_enabled(document_active)
        self.actions['find-previous'].set_enabled(document_active)
        self.actions['insert-before-after'].set_enabled(document_active_is_latex)
        self.actions['insert-symbol'].set_enabled(document_active_is_latex)
        self.actions['insert-before-document-end'].set_enabled(document_active_is_latex)
        self.actions['insert-after-packages'].set_enabled(document_active_is_latex)
        self.actions['add-packages'].set_enabled(document_active_is_latex)
        self.actions['show-document-wizard'].set_enabled(document_active_is_latex)
        self.actions['save-document-as-template'].set_enabled(document_active_is_latex)
        self.actions['include-bibtex-file'].set_enabled(document_active_is_latex)
        self.actions['manage-bibliography'].set_enabled(document_active_is_latex or document_active_is_bibtex)
        self.actions['include-latex-file'].set_enabled(document_active_is_latex)
        self.actions['add-remove-packages-dialog'].set_enabled(document_active_is_latex)
        # 菜单对任意文档都显示「切换注释」（LaTeX/BibTeX 用 %，Typst 用 //），
        # 因此门控必须与显示一致，不能只放行 LaTeX/Typst。
        self.actions['toggle-comment'].set_enabled(document_active)
        # 通用编辑功能（跳行、复制行、上下移行）对任何活动文档启用——
        # 原实现限定为 LaTeX 文档，BibTeX 与 cls/sty 文档用户无法使用这些
        # 基本编辑功能。LaTeX 专属动作（insert-*、add-packages、wizard 等）
        # 仍保持 document_active_is_latex 限制。
        self.actions['go-to-line'].set_enabled(document_active)
        self.actions['toggle-bookmark'].set_enabled(document_active)
        self.actions['next-bookmark'].set_enabled(document_active)
        self.actions['previous-bookmark'].set_enabled(document_active)
        self.actions['clear-bookmarks'].set_enabled(document_active)
        self.actions['duplicate-line'].set_enabled(document_active)
        self.actions['move-line-up'].set_enabled(document_active)
        self.actions['move-line-down'].set_enabled(document_active)
        self.actions['indent'].set_enabled(document_active)
        self.actions['outdent'].set_enabled(document_active)
        self.actions['fold-all'].set_enabled(document_active)
        self.actions['unfold-all'].set_enabled(document_active)
        self.actions['view-pdf'].set_enabled(document_active)
        self.actions['forward-sync'].set_enabled(forward_sync_available)
        self.actions['build'].set_enabled(can_build)
        self.actions['save-and-build'].set_enabled(can_build)
        self.actions['show-build-log'].set_enabled(document_active_is_latex)
        self.actions['close-build-log'].set_enabled(document_active_is_latex)
        self.actions['reset-zoom'].set_enabled(can_reset_zoom)
        self.actions['zoom-in'].set_enabled(can_zoom_in)
        self.actions['zoom-out'].set_enabled(can_zoom_out)

        # 视图开关的启用条件与标题栏按钮 / 侧栏档位的判据保持一致：命令面板
        # 里列出点了没反应的条目等同于死命令。侧栏页与预览/日志开关由
        # ShortcutAccels 直接注册在主窗口上（不在 self.actions 字典），故用
        # lookup_action 取；尚未注册时（Actions 早于 ShortcutAccels 初始化）
        # 跳过，由 ShortcutAccels 创建完成后的首次刷新补齐。
        buildable_target = self.workspace.get_root_or_active_buildable_document()
        git_panel_enabled = (can_build
                             and self.settings.get_value('preferences', 'git_sidebar_panel')
                             and git_available())
        view_toggle_states = {
            'toggle-preview': document_capabilities.can_show_preview(buildable_target),
            'toggle-left-sidebar': document_capabilities.can_toggle_left_sidebar(document),
            'show-document-structure': document_capabilities.can_show_document_structure(document),
            'show-symbols': document_capabilities.can_show_symbols(document),
            'toggle-build-log': can_build,
            'toggle-ai-panel': can_build and is_ai_agent_enabled(self.settings),
            'toggle-git-panel': git_panel_enabled,
            'toggle-collab-panel': is_collab_enabled(self.settings),
            'git-refresh': git_panel_enabled,
        }
        for view_action_name, view_action_enabled in view_toggle_states.items():
            view_action = self.main_window.lookup_action(view_action_name)
            if view_action is not None:
                view_action.set_enabled(view_action_enabled)

        # Preview context menu: sync recolor state and enable/disable.
        # 敏感度跟「预览目标文档」（预览栏实际展示的 PDF）：跨文件跳转后
        # 活跃文档是 include 子文件（无 PDF），预览栏仍展示 root 的 PDF，
        # 取活跃文档会把右键菜单整片灰置。
        preview = self._get_preview()
        has_pdf = preview is not None and preview.pdf_filename is not None
        # 片段模式下预览栏展示的是 tikzpicture 贴图而非 PDF：PDF 专属动作一律
        # 禁用，命令面板里自然显示为不可用。
        pdf_actions_enabled = has_pdf and self._preview_shows_pdf()
        self.actions['preview-rotate-cw'].set_enabled(pdf_actions_enabled)
        self.actions['preview-rotate-ccw'].set_enabled(pdf_actions_enabled)
        self.actions['preview-search-pdf'].set_enabled(pdf_actions_enabled)
        self.actions['preview-show-source'].set_enabled(pdf_actions_enabled)
        self.actions['preview-copy-image'].set_enabled(pdf_actions_enabled)
        self.actions['preview-save-image'].set_enabled(pdf_actions_enabled)
        self.actions['preview-open-link'].set_enabled(pdf_actions_enabled)
        self.actions['preview-copy-link'].set_enabled(pdf_actions_enabled)
        # AI 入口随总开关一起失效：关闭时连命令面板里的对应动作也不可用。
        ai_pdf_actions_enabled = pdf_actions_enabled and is_ai_agent_enabled(self.settings)
        self.actions['ai-annotate-pdf'].set_enabled(ai_pdf_actions_enabled)
        self.actions['ai-send-pdf'].set_enabled(ai_pdf_actions_enabled)
        self._sync_ai_actions(is_ai_agent_enabled(self.settings))
        if preview is not None:
            self.actions['preview-recolor'].set_state(
                GLib.Variant.new_boolean(preview.recolor_pdf))
            self.actions['preview-single-page'].set_state(
                GLib.Variant.new_boolean(getattr(preview, 'single_page', False)))
        self.actions['preview-recolor'].set_enabled(pdf_actions_enabled)
        self.actions['preview-single-page'].set_enabled(pdf_actions_enabled)
        self.actions['preview-zoom-in'].set_enabled(pdf_actions_enabled)
        self.actions['preview-zoom-out'].set_enabled(pdf_actions_enabled)
        self.actions['preview-print'].set_enabled(pdf_actions_enabled)
        self.actions['preview-open-external-viewer'].set_enabled(pdf_actions_enabled)
        self.actions['preview-fit-mode'].set_enabled(self._preview_shows_pdf())
        self.actions['preview-set-zoom-level'].set_enabled(self._preview_shows_pdf())
        # 主窗口演示或独立 PDF 窗口全屏时，即使构建暂时失败也要保持可退出
        # （Esc/按钮另有路径）。
        presenting = getattr(self.workspace, 'is_preview_presentation', lambda: False)()
        preview_fullscreen = getattr(self.workspace, 'is_preview_fullscreen', lambda: False)()
        self.actions['toggle-preview-presentation'].set_enabled(
            pdf_actions_enabled or presenting or preview_fullscreen)

        # 每文档 LaTeX 解释器覆盖：活动文档为 LaTeX 时启用并反映当前选择。
        if document_active_is_latex:
            current = document.build_system.latex_interpreter or 'default'
            self.actions['set-build-interpreter'].set_state(GLib.Variant('s', current))
            self.actions['set-build-interpreter'].set_enabled(True)
        else:
            self.actions['set-build-interpreter'].set_enabled(False)

    def on_set_build_interpreter(self, action, parameter):
        value = parameter.get_string()
        document = self.workspace.get_active_document()
        if document is None or not document.is_latex_document():
            return
        document.build_system.set_latex_interpreter(None if value == 'default' else value)
        # 持久化到该文档状态文件，崩溃/重启后保留。
        DocumentSettings.save_document_state(document)
        action.set_state(parameter)

    def new_latex_document(self, action=None, parameter=None):
        main_window = ServiceLocator.get_main_window()
        main_window.show_loading_spinner()
        # 延迟约一帧（16ms ≈ 60Hz）再创建文档：spinner 能画出第一帧即可，
        # 不再固定多等 200ms。
        GLib.timeout_add(16, self._do_new_latex_document)

    def _do_new_latex_document(self):
        document = self.workspace.create_latex_document()
        self.workspace.add_document(document)
        self.workspace.set_active_document(document)
        return False

    # Typst 新建文档的默认内容。保持极简，用户可自行改名/删除；不参与
    # 翻译（这是模板文本，不是 UI 文案）。
    TYPST_STARTER = '''#set page(paper: "a4", margin: 2.5cm)
#set text(size: 11pt)
#set par(justify: true)

#align(center)[
  #text(size: 18pt, weight: "bold")[Untitled]
]

= Introduction

Start writing here.
'''

    def new_typst_document(self, action=None, parameter=None):
        main_window = ServiceLocator.get_main_window()
        main_window.show_loading_spinner()
        GLib.timeout_add(16, self._do_new_typst_document)

    def _do_new_typst_document(self):
        document = self.workspace.create_typst_document()
        document.set_buffer_content(self.TYPST_STARTER)
        document.source_buffer.set_modified(False)
        self.workspace.add_document(document)
        self.workspace.set_active_document(document)
        return False

    def new_from_file_template(self, action=None, parameter=None):
        '''Create and open a new document from one top-level user .tex template.'''
        templates_directory = get_templates_directory()
        templates = list_file_templates(templates_directory)
        if not templates:
            self._show_empty_template_library_dialog(templates_directory)
            return

        selector = Gtk.DropDown.new_from_strings(
            [template.name for template in templates])
        selector.set_hexpand(True)
        dialog = Adw.AlertDialog(
            heading=_('Create Document From Template'),
            body=_('Pick a template from your Templates folder, then choose where to save the new copy'))
        dialog.set_extra_child(selector)
        dialog.add_response('cancel', _('Cancel'))
        dialog.add_response('choose', _('Choose Location'))
        dialog.set_default_response('choose')
        dialog.set_response_appearance('choose', Adw.ResponseAppearance.SUGGESTED)
        dialog.set_close_response('cancel')

        def on_response(response_dialog, response):
            if response != 'choose':
                return
            selected = selector.get_selected()
            if selected < 0 or selected >= len(templates):
                return
            self._choose_file_template_destination(templates[selected].path)

        dialog.connect('response', on_response)
        dialog.present(self.main_window)

    def _show_empty_template_library_dialog(self, templates_directory):
        '''Explain where templates live instead of dead-ending on a toast.'''
        try:
            os.makedirs(templates_directory, exist_ok=True)
        except OSError:
            # 建不出目录（权限/只读挂载）也不该炸：后面的「打开模板目录」
            # 入口照样能用，用户自己放 .tex 进去即可。
            pass
        dialog = Adw.AlertDialog(
            heading=_('No Templates Yet'),
            body=_(
                'Templates are ordinary LaTeX files in “{}”. Add a .tex file '
                'there — or save one from this app — and it will show up here.'
            ).format(templates_directory))
        dialog.add_response('close', _('Close'))
        dialog.add_response('open', _('Open Templates Folder'))
        dialog.set_default_response('open')
        dialog.set_response_appearance('open', Adw.ResponseAppearance.SUGGESTED)
        dialog.set_close_response('close')

        def on_response(alert, response):
            if response == 'open':
                uri_launcher.open_uri(
                    GLib.filename_to_uri(templates_directory), self.main_window)

        dialog.connect('response', on_response)
        dialog.present(self.main_window)

    def _choose_file_template_destination(self, source_path):
        dialog = Gtk.FileDialog()
        dialog.set_modal(True)
        dialog.set_title(_('Create Document From Template'))
        dialog.set_initial_name(os.path.basename(source_path))
        active_document = self.workspace.get_active_document()
        initial_directory = active_document.get_dirname() if active_document is not None else ''
        if not initial_directory:
            initial_directory = os.path.expanduser('~')
        dialog.set_initial_folder(Gio.File.new_for_path(initial_directory))
        dialog.save(self.main_window, None,
                    lambda save_dialog, result: self._on_file_template_destination_chosen(
                        save_dialog, result, source_path))

    def _on_file_template_destination_chosen(self, dialog, result, source_path):
        try:
            destination_file = dialog.save_finish(result)
        except GLib.Error:
            return
        if destination_file is None:
            return
        destination_path = destination_file.get_path()
        if destination_path is None:
            self._show_file_template_toast(
                _('The selected destination is not a local file'))
            return
        try:
            copy_file_template(source_path, destination_path)
        except FileTemplateError as error:
            self._show_file_template_toast(str(error))
            return
        self.workspace.open_document_by_filename(destination_path)

    def _show_file_template_toast(self, message):
        if self.main_window is None or not hasattr(self.main_window, 'toast_overlay'):
            return
        # 错误串含目标路径，toast 标题按 markup 解析，需转义。
        toast = Adw.Toast.new(escape_markup(message))
        toast.set_timeout(5)
        self.main_window.toast_overlay.add_toast(toast)

    def save_document_as_template(self, action=None, parameter=None):
        '''Write the active LaTeX document's source into the Templates folder.'''
        document = self.workspace.get_active_document()
        if document is None or not document.is_latex_document():
            return
        source = document.get_all_text()
        templates_directory = get_templates_directory()
        dialog = Adw.AlertDialog(
            heading=_('Save as Template'),
            body=_('The active document is saved as a .tex file in your Templates folder'))
        entry = Gtk.Entry()
        entry.set_hexpand(True)
        entry.set_text(document.get_displayname())
        entry.select_region(0, -1)
        dialog.set_extra_child(entry)
        dialog.add_response('cancel', _('Cancel'))
        dialog.add_response('save', _('Save'))
        dialog.set_default_response('save')
        dialog.set_response_appearance('save', Adw.ResponseAppearance.SUGGESTED)
        dialog.set_close_response('cancel')

        def on_response(alert, response):
            if response != 'save':
                return
            try:
                path = save_file_template(
                    templates_directory, entry.get_text(), source)
            except FileTemplateError as error:
                self._show_file_template_toast(str(error))
                return
            self._show_file_template_toast(
                _('Template saved to {}').format(path))

        dialog.connect('response', on_response)
        dialog.present(self.main_window)

    def new_bibtex_document(self, action=None, parameter=None):
        main_window = ServiceLocator.get_main_window()
        main_window.show_loading_spinner()
        # 延迟约一帧，让 spinner 先画出来（同 new_latex_document）。
        GLib.timeout_add(16, self._do_new_bibtex_document)

    def _do_new_bibtex_document(self):
        document = self.workspace.create_bibtex_document()
        self.workspace.add_document(document)
        self.workspace.set_active_document(document)
        return False

    def open_document_dialog(self, action=None, parameter=None):
        DialogLocator.get_dialog('open_document').run()

    def open_folder_dialog(self, action=None, parameter=None):
        '''打开文件夹里的主文档。

        Flatpak 的文件选择器只把用户选中的文件（或目录）导出给沙盒；选单个
        .tex 时同级的 \\input、图片和 .bib 都不可见。让用户选目录，portal
        才会把整棵树一并授权，XDG 目录之外的工程也能正常编译。
        '''
        initial_directory = ''
        active_document = self.workspace.get_active_document()
        if active_document is not None and active_document.get_filename() is not None:
            directory = active_document.get_dirname()
            if not sandbox.is_document_portal_path(directory):
                initial_directory = directory
        if not initial_directory:
            initial_directory = GLib.get_user_special_dir(
                GLib.UserDirectory.DIRECTORY_DOCUMENTS) or ''
        self._present_folder_chooser(
            initial_directory, self._on_open_folder_selected)

    def open_folder_for_access(self, action=None, parameter=None):
        '''从单文件授权提示进入：先保存旧标签，再选目录并替换为新路径的文档。'''
        document = self.workspace.get_active_document()
        if document is None or document.get_filename() is None:
            return
        if not is_loose_flatpak_document(
                document.get_filename(),
                getattr(self.workspace, 'project_directories', ())):
            return

        def continue_after_save(arguments=None):
            if document.source_buffer.get_modified():
                return
            self._present_folder_chooser(
                '', lambda dialog, result: self._on_open_folder_selected(
                    dialog, result, replace_document=document))

        if document.source_buffer.get_modified():
            DialogLocator.get_dialog('save_document').save_named(
                document, callback=continue_after_save)
        else:
            continue_after_save()

    def _present_folder_chooser(self, initial_directory, callback):
        dialog = Gtk.FileDialog()
        dialog.set_modal(True)
        dialog.set_title(_('Open a Folder'))
        if initial_directory:
            dialog.set_initial_folder(Gio.File.new_for_path(initial_directory))
        dialog.select_folder(self.main_window, None, callback)

    def _on_open_folder_selected(self, dialog, result, replace_document=None):
        try:
            folder = dialog.select_folder_finish(result)
        except GLib.Error:
            # 用户取消或 portal 拒绝，都不需要额外反馈。
            return
        if folder is None:
            return
        directory = folder.get_path()
        if not directory:
            toast.show(_('This folder is not a local directory'))
            return
        candidates = find_main_documents(directory)
        if not candidates:
            toast.show(_('No LaTeX or Typst document was found in this folder'))
            return
        if len(candidates) == 1:
            self._open_folder_candidate(
                candidates[0], directory, replace_document)
            return
        self._choose_folder_main_document(
            candidates, directory, replace_document)

    def _open_folder_candidate(self, path, directory, replace_document=None):
        self.workspace.register_project_directory(directory)
        if replace_document is None:
            self.workspace.open_document_by_filename_with_spinner(path)
            return
        new_document = self.workspace.open_document_by_filename(path)
        if new_document is None:
            return
        self.workspace.set_active_document(new_document)
        old_name = os.path.basename(replace_document.get_filename() or '')
        new_name = os.path.basename(new_document.get_filename() or '')
        if (new_document is not replace_document
                and old_name and old_name == new_name
                and not replace_document.source_buffer.get_modified()
                and replace_document in self.workspace.open_documents):
            self.workspace.remove_document(replace_document)

    def _choose_folder_main_document(self, candidates, directory=None,
                                     replace_document=None):
        selector = Gtk.DropDown.new_from_strings(
            [os.path.basename(path) for path in candidates])
        selector.set_hexpand(True)
        a11y.label_widget(selector, _('Main document'))
        dialog = Adw.AlertDialog(
            heading=_('Choose the Main Document'),
            body=_('This folder contains more than one main document. '
                   'Choose the document to build and preview.'))
        dialog.set_extra_child(selector)
        dialog.add_response('cancel', _('Cancel'))
        dialog.add_response('open', _('Open'))
        dialog.set_default_response('open')
        dialog.set_response_appearance('open', Adw.ResponseAppearance.SUGGESTED)
        dialog.set_close_response('cancel')

        def on_response(response_dialog, response):
            if response != 'open':
                return
            selected = selector.get_selected()
            if 0 <= selected < len(candidates):
                self._open_folder_candidate(
                    candidates[selected], directory, replace_document)

        dialog.connect('response', on_response)
        dialog.present(self.main_window)

    def show_open_documents(self, action=None, parameter=None):
        PopoverManager.get_popover('document_switcher').open()

    def open_recent_document(self, action=None, parameter=None):
        '''Open a recent file chosen from any menu or list.'''
        if parameter is None:
            return
        filename = parameter.get_string()
        if not filename:
            return
        self.workspace.open_document_by_filename_with_spinner(filename)

    def pin_recent_document(self, action=None, parameter=None):
        if parameter is None:
            return
        filename = parameter.get_string()
        if filename in self.workspace.recently_opened_documents:
            self.workspace.toggle_pinned_recent_document(filename)

    def remove_recent_document(self, action=None, parameter=None):
        if parameter is None:
            return
        filename = parameter.get_string()
        self.workspace.remove_recently_opened_document(filename, notify=True)

    def copy_recent_document_path(self, action=None, parameter=None):
        if parameter is None:
            return
        filename = parameter.get_string()
        if not filename:
            return
        display = Gdk.Display.get_default()
        if display is not None:
            display.get_clipboard().set(filename)

    def open_recent_document_folder(self, action=None, parameter=None):
        if parameter is None:
            return
        self._open_folder_for_filename(parameter.get_string())

    def _open_folder_for_filename(self, filename):
        '''在系统文件管理器中打开 filename 所在目录（最近文档与标签右键共用）。'''
        folder = os.path.dirname(filename) if filename else ''
        if not folder or not os.path.isdir(folder):
            return
        try:
            folder_uri = GLib.filename_to_uri(folder)
        except Exception:
            return
        if not folder_uri.endswith('/'):
            folder_uri += '/'
        uri_launcher.open_uri(folder_uri, parent=self.main_window)

    def open_recent_document_terminal(self, action=None, parameter=None):
        if parameter is None:
            return
        self._open_terminal_for_filename(parameter.get_string())

    def _open_terminal_for_filename(self, filename):
        '''在 filename 所在目录打开普通终端（最近文档与标签右键共用）。'''
        folder = os.path.dirname(filename) if filename else ''
        if not folder or not os.path.isdir(folder):
            return

        from setzer.ai_fix import agent_runner

        try:
            terminal_cmd = self.settings.get_value(
                'preferences', 'ai_fix_terminal_cmd') or None
        except Exception:
            terminal_cmd = None
        success, message = agent_runner.launch_plain_terminal(
            folder, terminal_cmd=terminal_cmd)
        if not success and message:
            toast.show(message, key='open-terminal-failed')

    def on_recent_documents_changed(self, workspace=None, documents=None):
        if documents is None:
            documents = self.workspace.recently_opened_documents
        self.actions['clear-recent-documents'].set_enabled(bool(documents))

    def on_recent_setting_changed(self, settings, parameter):
        if not isinstance(parameter, tuple) or len(parameter) != 3:
            return
        section, item, value = parameter
        if section != 'preferences':
            return
        # AI / 协作总开关与 Git 侧栏面板偏好变化：立即刷新相关动作的 enabled 状态。
        if item in ('ai_fix_enabled', 'collab_enabled', 'git_sidebar_panel', None):
            self.update_actions()
        # reset_preferences() broadcasts item=None after replacing the whole
        # section; read the current value instead of trusting that payload.
        if item not in (None, 'show_recent_documents'):
            return
        visible = bool(self.settings.get_value(
            'preferences', 'show_recent_documents'))
        self.actions['toggle-recent-documents'].set_state(
            GLib.Variant.new_boolean(visible))

    def toggle_recent_documents(self, action=None, parameter=None):
        current = bool(self.settings.get_value(
            'preferences', 'show_recent_documents'))
        self.settings.set_value('preferences', 'show_recent_documents', not current)

    def _overview_map_size_value(self):
        value = self.settings.get_value('preferences', 'overview_map_size')
        return value if value in OVERVIEW_MAP_SIZES else 'proportional'

    def _sync_overview_map_actions(self):
        toggle = self.actions.get('toggle-overview-map')
        if toggle is not None:
            visible = bool(self.settings.get_value(
                'preferences', 'show_overview_map'))
            toggle.set_state(GLib.Variant.new_boolean(visible))
        size_action = self.actions.get('set-overview-map-size')
        if size_action is not None:
            size_action.set_state(
                GLib.Variant('s', self._overview_map_size_value()))

    def on_overview_map_setting_changed(self, settings, parameter):
        if not isinstance(parameter, tuple) or len(parameter) != 3:
            return
        section, item, _value = parameter
        if section == 'preferences' and item in (
                None, 'show_overview_map', 'overview_map_size'):
            self._sync_overview_map_actions()

    def toggle_overview_map(self, action=None, parameter=None):
        current = bool(self.settings.get_value(
            'preferences', 'show_overview_map'))
        self.settings.set_value('preferences', 'show_overview_map', not current)
        if action is not None:
            action.set_state(GLib.Variant.new_boolean(not current))

    def set_overview_map_size(self, action=None, parameter=None):
        if parameter is None:
            return
        value = parameter.get_string()
        if value not in OVERVIEW_MAP_SIZES:
            return
        self.settings.set_value('preferences', 'overview_map_size', value)
        if action is not None:
            action.set_state(GLib.Variant('s', value))

    def recover_unsaved_documents(self, action=None, parameter=None):
        '''打开崩溃恢复的决策对话框。

        启动时不再自动弹窗（见 docs/ui-guidelines.md §7）；这里是用户主动
        点击入口后的结果。
        '''
        recovery = getattr(self.workspace, 'recovery', None)
        if recovery is None or not recovery.has_pending:
            return
        DialogLocator.get_dialog('autosave_recovery').present(recovery.service)

    def clear_recent_documents(self, action=None, parameter=None):
        if not self.workspace.recently_opened_documents:
            return
        dialog = Adw.AlertDialog(
            heading=_('Clear Recent List?'),
            body=_('This does not delete the files themselves'))
        dialog.add_response('cancel', _('Cancel'))
        dialog.add_response('clear', _('Clear'))
        dialog.set_response_appearance('clear', Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response('cancel')
        dialog.set_close_response('cancel')
        dialog.choose(self._recent_dialog_parent(), None,
                      self.on_clear_recent_confirmed)

    def _recent_dialog_parent(self):
        # Present over the document switcher when that dialog initiated the
        # clear operation; otherwise the main window is the transient parent.
        switcher = PopoverManager.get_popover('document_switcher')
        if switcher is not None and getattr(switcher, '_is_visible', False):
            return switcher.view.dialog
        return self.main_window

    def on_clear_recent_confirmed(self, dialog, result):
        if dialog.choose_finish(result) == 'clear':
            self.workspace.clear_recently_opened_documents()

    def create_example_project(self, action=None, parameter=None):
        if not hasattr(self, 'example_project_opener'):
            self.example_project_opener = ExampleProjectOpener(
                self.workspace, self.main_window)
        self.example_project_opener.choose_and_open()

    def save_and_build(self, action=None, parameter=None):
        active_document = self.workspace.get_active_document()
        if active_document is None:
            return
        collab = getattr(self.workspace, '_collab_session', None)
        if collab is not None and collab.handles_document(active_document):
            collab.save(active_document)
            return
        if active_document.is_typst_document():
            document = self.workspace.get_root_or_active_typst_document()
        else:
            document = self.workspace.get_magic_root_or_active_latex_document()
        if document is None:
            return
        self._save_build_documents_then_build(document, active_document)

    def _document_save_references(self, document, root_document):
        """本文档 include/bibliography 里可能对应已打开文档的引用列表。

        parser 的符号更新有防抖（200ms），按键后立刻构建（手动 F5 或
        PhiTeX live 150ms 自动构建）时 symbols 可能还落后一拍。旧实现
        在这里直接调 parser.initial_parse(text) 全量重建，代价是整篇
        blocks/labels/math 重解析 + emit finished_parsing（连带侧栏、
        sticky scroll 等下游刷新）——PhiTeX live 下每次打字停顿都会在
        主线程吃一次几十毫秒的卡顿。

        LaTeX 文档改走轻量依赖扫描（只跑 include/bibliography 正则，不碰
        parser 状态、不发信号）；没有其它已打开文档可匹配时直接跳过扫描。
        其它解析器（Typst）保持原路径刷新 symbols。
        """
        open_documents = getattr(self.workspace, 'open_documents', ()) or ()
        has_other_open = any(
            other is not root_document and other is not document
            for other in open_documents)
        if not has_other_open:
            return []
        parser = getattr(document, 'parser', None)
        is_latex = getattr(document, 'is_latex_document', None)
        if callable(is_latex) and is_latex():
            try:
                from setzer.document.parser.parser_latex import ParserLaTeX
                text = document.get_all_text()
                if text is not None:
                    dependencies = ParserLaTeX.extract_include_dependencies(text)
                    references = list(dependencies['included_latex_files'])
                    references.extend(dependencies['bibliographies'])
                    return references
            except Exception:
                # 依赖收集只是额外保护；解析异常不能阻断主构建路径。
                return []
            return []
        initial_parse = getattr(parser, 'initial_parse', None)
        if callable(initial_parse):
            try:
                text = document.get_all_text()
                if text is not None:
                    initial_parse(text)
            except Exception:
                pass
        symbols = getattr(getattr(document, 'parser', None), 'symbols', {})
        references = list(symbols.get('included_latex_files', []) or [])
        references.extend(symbols.get('bibliographies', set()) or ())
        return references

    def _build_documents_to_save(self, root_document, active_document):
        '''返回已打开且可能参与本次编译的脏文档。

        从 root 与活动文档沿 include/input/subfile（Typst 为 import/include）
        以及 bibliography 符号遍历。parser 有防抖，故始终把活动文档作为
        额外起点，避免刚输入的 include 尚未进入 symbols 时漏掉当前文件。
        '''
        from setzer.helpers import path as path_helpers

        result = []
        seen = {id(root_document), id(active_document)}
        processed = set()
        pending = [root_document, active_document]
        # 子文件里按主文档目录写的相对路径（\input{sections/method}）按 LaTeX
        # 的解析顺序应回退到根文档目录，否则脏文件不会被 F5 一起保存。
        root_dirname = root_document.get_dirname() if root_document is not None else None

        def _enqueue(document):
            if document is None or id(document) in seen:
                return
            seen.add(id(document))
            pending.append(document)

        while pending:
            document = pending.pop(0)
            if document is None or id(document) in processed:
                continue
            processed.add(id(document))
            if document not in self.workspace.open_documents:
                continue
            if document.source_buffer.get_modified():
                result.append(document)
            dirname = document.get_dirname()
            filename = document.get_filename()
            if dirname is None or filename is None:
                continue
            references = self._document_save_references(document, root_document)
            for reference_entry in references:
                # include 符号通常是 (filename, offset)，但初始/其他 parser
                # 可能只存文件名字符串；两种形式都要接受。
                if isinstance(reference_entry, str):
                    reference = reference_entry
                else:
                    reference = reference_entry[0]
                if not isinstance(reference, str) or not reference.strip():
                    continue
                reference = reference.strip()
                candidates = [reference]
                # include/import/bibliography 常省略扩展名；只匹配已经打开
                # 的文档，不会主动打开或扫描磁盘上的其他文件。
                if not os.path.splitext(reference)[1]:
                    candidates.extend(
                        reference + extension
                        for extension in ('.tex', '.typ', '.bib'))
                for candidate in candidates:
                    referenced_filename = path_helpers.get_abspath_with_fallback(
                        candidate, dirname, root_dirname)
                    referenced_document = self.workspace.get_document_by_filename(
                        referenced_filename)
                    if referenced_document is not None:
                        _enqueue(referenced_document)
                        break
        return result

    def _save_build_documents_then_build(self, document, active_document,
                                         save_first=True):
        def _start_build(success):
            if not success:
                return
            # 保存过程中可能又解析出新的 include；只追加一次检查，且不重复
            # 弹已保存文档的对话框。
            if save_first:
                remaining = [
                    d for d in self._build_documents_to_save(
                        document, active_document)
                    if d.source_buffer.get_modified()
                ]
                if remaining:
                    self._save_documents_sequentially(
                        remaining, lambda ok: _launch(ok))
                    return
            _launch(True)

        def _launch(success):
            if not success:
                return
            # 手动构建已覆盖 pending auto-build 倒计时的目的，取消尚未 fire
            # 的倒计时，避免「用户手动编译后倒计时到又自动编一次」。
            self.workspace.auto_build.cancel_pending_for_target(document)
            # 手动构建：确保 is_auto_build = False，使 build_log 按
            # autoshow_build_log 阈值弹出日志（与自动构建的
            # auto_build_autoshow_log 互不覆盖）。
            document.build_system.is_auto_build = False
            document.build_system.build_and_forward_sync(active_document)

        if save_first:
            documents = self._build_documents_to_save(document, active_document)
            # 新建但尚未编辑的 root 也必须先命名，否则构建系统没有输出目录。
            if document.get_filename() is None and document not in documents:
                documents.insert(0, document)
            self._save_documents_sequentially(documents, _start_build)
        elif document.get_filename() is None:
            # F6 的“不保存”只针对已命名脏文件；root 未命名时构建系统没有
            # 输出目录，仍必须先让用户选择保存位置，成功后继续构建。
            context = {'_track_save_result': True}
            DialogLocator.get_dialog('save_document').run(
                document, lambda result: _launch(
                    bool(result and result.get('save_success'))), context)
        else:
            _launch(True)

    def build(self, action=None, parameter=None):
        active_document = self.workspace.get_active_document()
        if active_document is None:
            return
        collab = getattr(self.workspace, '_collab_session', None)
        if collab is not None and collab.handles_document(active_document):
            collab.compile()
            return
        if active_document.is_typst_document():
            document = self.workspace.get_root_or_active_typst_document()
        else:
            document = self.workspace.get_magic_root_or_active_latex_document()
        if document is None:
            return
        # F6 有意保留“不保存已命名脏文件”的高级语义，但界面不能让它看起来
        # 像普通构建：磁盘上的旧内容会被编译，PDF/错误列表也不包含刚写的
        # 修改。先给出明确提示，并直接提供 Save and Build 出口。
        dirty_documents = [
            item for item in self._build_documents_to_save(
                document, active_document)
            if (item.get_filename() is not None
                and item.source_buffer.get_modified())]
        if dirty_documents:
            toast.show(
                _('Building the last saved version. '
                  'Unsaved changes are not included.'),
                timeout=5,
                key='build_without_saving:{}'.format(id(document)),
                button_label=_('Save and Build'),
                on_button_clicked=self.save_and_build)
        # F6 保留“不保存已命名脏文件”的高级语义；仅处理未命名 root 的
        # 必要保存，成功后继续构建。
        self._save_build_documents_then_build(
            document, active_document, save_first=False)

    def view_pdf(self, action=None, parameter=''):
        '''F7：查看当前工程 PDF，而不是执行光标位置的正向同步。'''
        active_document = self.workspace.get_active_document()
        if active_document is None:
            return
        if self.workspace.preview_popped_out and self.workspace.pdf_preview_window is not None:
            self.workspace.pdf_preview_window.present()
        else:
            self.workspace.set_show_preview(True)
            presenter = getattr(self.workspace.preview_panel, 'preview_panel_presenter', None)
            if presenter is not None and presenter.get_mode() != 'pdf':
                presenter.set_mode('pdf')

        preview = self._get_preview()
        pdf_filename = getattr(preview, 'pdf_filename', None) if preview is not None else None
        is_typst = active_document.is_typst_document()
        if not is_typst and (not pdf_filename or not os.path.isfile(pdf_filename)):
            toast.show(_('No PDF yet. Build the document first (F5).'),
                       timeout=4, key='view_pdf_missing')

    def forward_sync(self, action=None, parameter=''):
        active_document = self.workspace.get_active_document()
        if active_document == None: return

        clicked_line = None
        if isinstance(parameter, str) and parameter.startswith('sync-line:'):
            try:
                clicked_line = int(parameter.split(':', 1)[1])
            except (TypeError, ValueError):
                clicked_line = None

        # 同步目标跟随预览目标：多子文件工程里 synctex/PDF 挂在 magic root
        # 上，子文件自身 can_sync=False，取活跃文档会静默失败。
        sync_document = self.workspace.get_preview_target_document()
        if sync_document is None: return
        sync_preview = getattr(sync_document, 'preview', None)
        if (sync_preview is not None
                and getattr(sync_preview, 'can_forward_sync_diff', lambda: False)()):
            sync_preview.forward_sync_diff(
                active_document, cursor_line=clicked_line)
            return
        sync_build_system = getattr(sync_document, 'build_system', None)
        if sync_build_system is None or not sync_build_system.can_forward_sync(): return

        sync_build_system.forward_sync(active_document)

    def toggle_ai_panel(self, action=None, parameter=''):
        '''命令面板的「AI Agent」：已在 AI 页则收起侧栏，否则切到该页。'''
        if self.workspace.show_ai_agent:
            self.workspace.set_show_sidebar(False)
        else:
            self.workspace.set_show_ai_agent(True)

    def toggle_git_panel(self, action=None, parameter=''):
        '''命令面板的「Git」：已在 Git 页则收起侧栏，否则切到该页。'''
        if self.workspace.show_git:
            self.workspace.set_show_sidebar(False)
        else:
            self.workspace.set_show_git(True)

    def toggle_collab_panel(self, action=None, parameter=''):
        '''命令面板的「Collaboration」：已在协作页则收起侧栏，否则切到该页。'''
        if getattr(self.workspace, 'show_collab', False):
            self.workspace.set_show_sidebar(False)
        else:
            self.workspace.set_show_collab(True)

    def refresh_git_panel(self, action=None, parameter=None):
        '''刷新 Git 面板状态（分支行刷新按钮、命令面板、快捷键共用）。'''
        self.workspace.sidebar.git_section.refresh_now()

    def show_build_log(self, action=None, parameter=''):
        self.workspace.set_show_build_log(True)

    def close_build_log(self, action=None, parameter=''):
        self.workspace.set_show_build_log(False)

    def show_command_palette(self, action=None, parameter=None):
        DialogLocator.get_dialog('command_palette').present()

    def save(self, action=None, parameter=None):
        if self.workspace.get_active_document() == None: return

        active_document = self.workspace.get_active_document()
        collab = getattr(self.workspace, '_collab_session', None)
        if collab is not None and collab.handles_document(active_document):
            collab.save(active_document)
            return
        if active_document.filename == None:
            self.save_as()
        else:
            DialogLocator.get_dialog('save_document').save_named(active_document)

    def save_as(self, action=None, parameter=None):
        if self.workspace.get_active_document() == None: return

        document = self.workspace.get_active_document()
        DialogLocator.get_dialog('save_document').run(document)

    def export_pdf_as(self, action=None, parameter=None):
        '''把 build 生成的 PDF 另存到其他位置（副本，不改源文件）。'''
        if self.workspace.get_active_document() == None: return

        # 导出的是 build 产物（root 文档的 PDF），而非当前活动文档本体。
        document = self.workspace.get_preview_target_document()
        doc_preview = getattr(document, 'preview', None) if document is not None else None
        if doc_preview is None or doc_preview.pdf_filename is None:
            return

        DialogLocator.get_dialog('export_pdf').run(document)

    def export_project_package(self, action=None, parameter=None):
        if self.workspace.get_active_document() is None:
            return
        document = self.workspace.get_magic_root_or_active_latex_document()
        if document is None or document.get_filename() is None:
            return
        DialogLocator.get_dialog('export_project_package').run(document)

    def show_preamble_assistant(self, action=None, parameter=None):
        if self.workspace.get_active_document() is None:
            return
        document = self.workspace.get_magic_root_or_active_latex_document()
        if document is None or document.get_filename() is None:
            return
        DialogLocator.get_dialog('preamble_assistant').present(document)

    def project_search_and_replace(self, action=None, parameter=None):
        if self.workspace.get_active_document() is None:
            return
        document = self.workspace.get_magic_root_or_active_latex_document()
        if document is None or document.get_filename() is None:
            return
        DialogLocator.get_dialog('project_search_replace').present(document)

    def print_document(self, action=None, parameter=None):
        preview = self._get_preview()
        if preview is not None:
            preview.print_pdf()

    def save_all(self, action=None, parameter=None):
        if self.workspace.get_active_document() == None: return
        active_document = self.workspace.get_active_document()
        self._save_documents_sequentially(
            self.workspace.get_unsaved_documents(),
            on_finished=lambda success: self._restore_after_save_all(
                active_document))

    def open_workspace(self, action=None, parameter=None):
        '''打开保存过的工作区（.stzs）。

        工作区文件就是普通文件类型：入口只有文件选择器、双击与命令面板，
        应用内不维护自己的最近列表（GTK 文件选择器的「最近」由
        workspace 登记到 Gtk.RecentManager，见 workspace._remember_workspace_file）。
        '''
        DialogLocator.get_dialog('open_session').run(self.open_workspace_file)

    def open_workspace_file(self, filename, on_finished=None):
        '''按路径打开 .stzs 工作区（文件选择器、文件管理器、命令行共用）。

        先做只读预检，确认文件可解析且引用的文档都还在，再询问是否替换
        当前工作区。这样坏文件、缺失文件或用户在缺失提示里取消时，当前
        标签和未保存修改都不会被动过。on_finished(loaded) 在流程结束时
        恰好调用一次，外部入口据此继续打开其余文件。
        '''
        if filename is None:
            self._finish_workspace_open(on_finished, False)
            return

        data, missing = self.workspace.inspect_session_file(filename)
        if data is None:
            self._finish_workspace_open(on_finished, False)
            return
        if missing:
            self._ask_about_missing_workspace_documents(
                filename, data, missing, on_finished)
            return
        self._confirm_workspace_replacement(filename, data, on_finished)

    def _finish_workspace_open(self, on_finished, loaded):
        '''工作区打开流程的统一出口：保证回调只触发一次。'''
        if on_finished is not None:
            on_finished(loaded)

    def _ask_about_missing_workspace_documents(self, filename, data, missing,
                                               on_finished):
        '''先处理缺失文件，再决定是否关闭当前文档。

        顺序很重要：若先走“未保存文档”确认，用户可能在丢弃/保存之后才
        在缺失提示里取消，当前现场已经回不去了。
        '''
        DialogLocator.get_dialog('workspace_missing_documents').run({
            'workspace_filename': filename,
            'workspace_data': data,
            'missing': missing,
            'available_count': len(data['open_documents']) - len(missing),
            'on_finished': on_finished,
        }, self._on_missing_workspace_documents_response)

    def _on_missing_workspace_documents_response(self, parameters):
        response = parameters['response']
        on_finished = parameters.get('on_finished')
        if response == 'cancel':
            self._finish_workspace_open(on_finished, False)
            return
        self._confirm_workspace_replacement(
            parameters['workspace_filename'],
            parameters['workspace_data'],
            on_finished,
            skip_missing=(response == 'continue'),
            relocated_files=parameters.get('relocations') or {})

    def _confirm_workspace_replacement(self, filename, data, on_finished=None,
                                       skip_missing=False,
                                       relocated_files=None):
        '''确认替换当前工作区：有未保存文档时先走 close_confirmation。'''
        unsaved_documents = self.workspace.get_unsaved_documents()
        if len(unsaved_documents) > 0:
            self.workspace.set_active_document(unsaved_documents[0])
            dialog = DialogLocator.get_dialog('close_confirmation')
            # 传 'documents' 字段：≥2 个未保存文档时弹批量对话框（多文档路径用批量）。
            dialog.run({
                'unsaved_document': unsaved_documents[0],
                'documents': unsaved_documents,
                'workspace_filename': filename,
                'workspace_data': data,
                'skip_missing': skip_missing,
                'relocated_files': relocated_files or {},
                'on_finished': on_finished,
            }, self._on_workspace_close_confirmation)
            return
        self._load_workspace(
            filename, data, on_finished, skip_missing, relocated_files)

    def _load_workspace(self, filename, data, on_finished=None,
                        skip_missing=False, relocated_files=None):
        '''显示 spinner 并延迟约一帧（16ms）执行重活，让 spinner 先画出来。'''
        main_window = self.main_window
        if main_window is not None and hasattr(main_window, 'show_loading_spinner'):
            main_window.show_loading_spinner()
            GLib.timeout_add(
                16, self._do_load_workspace, filename, data, on_finished,
                skip_missing, relocated_files)
        else:
            self._do_load_workspace(
                filename, data, on_finished, skip_missing, relocated_files)

    def _do_load_workspace(self, filename, data, on_finished=None,
                           skip_missing=False, relocated_files=None):
        '''timeout 回调：spinner 渲染后加载工作区并清掉旧文档。

        加载使用预检时已解析的数据，避免用户做出选择后又读到另一个版本。
        先加载、成功才关旧文档：坏文件不该让旧文档一起消失。加载失败时
        工作区层会回滚本次新建的文档，这里再兜底清理并隐藏 spinner。
        '''
        old_documents = set(self.workspace.get_all_documents())
        loaded = self.workspace.load_documents_from_session_file(
            filename, data=data, skip_missing=skip_missing,
            relocated_files=relocated_files)
        if loaded:
            for document in old_documents:
                self.workspace.remove_document(document, confirmed=True)
        else:
            for document in set(self.workspace.get_all_documents()) - old_documents:
                self.workspace.remove_document(document, confirmed=True)
            # 加载失败：未触发 set_active_document，显式 hide 兜底。
            main_window = self.main_window
            if main_window is not None and hasattr(main_window, 'hide_loading_spinner'):
                main_window.hide_loading_spinner()
        self._finish_workspace_open(on_finished, loaded)
        return False

    def _on_workspace_close_confirmation(self, parameters):
        document = parameters['unsaved_document']
        unsaved_documents = parameters['documents']
        filename = parameters['workspace_filename']
        data = parameters['workspace_data']
        skip_missing = parameters.get('skip_missing', False)
        relocated_files = parameters.get('relocated_files') or {}
        on_finished = parameters.get('on_finished')
        response = parameters['response']

        if response == 1:  # cancel：保留文档，也放弃这次工作区切换
            self._finish_workspace_open(on_finished, False)
        elif response in (0, 4):
            # discard / discard_all：不要先删文档。等新工作区真正加载成功，
            # _do_load_workspace 会统一关闭全部旧标签；加载失败时这些未保存
            # 文档仍然原样留在屏幕上，不会因为一次失败的切换而丢失。
            self._load_workspace(filename, data, on_finished,
                                 skip_missing, relocated_files)
        elif response == 2:  # save (单)
            self._save_before_open_workspace(
                [document], filename, data, skip_missing, relocated_files,
                on_finished)
        elif response == 3:  # save_all (批量)
            self._save_before_open_workspace(
                unsaved_documents, filename, data, skip_missing,
                relocated_files, on_finished)

    def _save_before_open_workspace(self, documents, filename, data,
                                    skip_missing=False, relocated_files=None,
                                    on_finished=None):
        def _on_saved(success):
            if success:
                self._load_workspace(filename, data, on_finished,
                                     skip_missing, relocated_files)
            else:
                self._finish_workspace_open(on_finished, False)
        self._save_documents_sequentially(documents, _on_saved)

    def _restore_after_save_all(self, active_document):
        if active_document in self.workspace.open_documents:
            self.workspace.set_active_document(active_document)

    def _save_documents_sequentially(self, documents, on_finished,
                                     stop_on_failure=True):
        '''逐个保存文档；每个异步 Save As 完成后才处理下一个。

        on_finished(success) 在队列耗尽或首次失败/取消时调用。stop_on_failure
        为 False 时，调用方仅想尝试普通“保存全部”并继续其余已命名文档；
        涉及关闭/退出/构建的调用必须使用 True，避免把失败当成成功。
        '''
        queue = list(documents)

        def _finish(success):
            on_finished(success)

        def _save_next():
            while queue:
                document = queue.pop(0)
                if document not in self.workspace.open_documents:
                    continue
                # 未命名文档即使缓冲区尚未 modified（例如新建空 root），
                # 也必须命名后才能编译；已命名且未修改的跳过。
                filename_getter = getattr(document, 'get_filename', None)
                filename = filename_getter() if callable(filename_getter) else None
                if (not document.source_buffer.get_modified()
                        and filename is not None):
                    continue
                if filename is None:
                    self.workspace.set_active_document(document)
                    context = {'_track_save_result': True}
                    DialogLocator.get_dialog('save_document').run(
                        document, _after_one, context)
                    return
                # 外部修改与编码不可表示都需要先问用户，统一走
                # SaveDocumentDialog：冲突时弹比较/重载/覆盖/取消，不能只让
                # save_to_disk 在队列里静默失败——否则 F5 / 保存全部 / 关闭
                # 全部只看到 toast，无法当场处理。无冲突时仍直接落盘，保持
                # 批量保存的同步快路径。
                needs_dialog = False
                check_disk_change = getattr(
                    document, 'has_external_disk_change', None)
                if callable(check_disk_change) and check_disk_change():
                    needs_dialog = True
                can_encode = getattr(document, 'can_encode_with_current_encoding', None)
                if callable(can_encode) and not can_encode():
                    needs_dialog = True
                if needs_dialog:
                    context = {'_track_save_result': True}
                    DialogLocator.get_dialog('save_document').save_named(
                        document, _after_one, context)
                    return
                if not document.save_to_disk():
                    if stop_on_failure:
                        _finish(False)
                        return
                    continue
            _finish(True)

        def _after_one(context):
            if not context.get('save_success') and stop_on_failure:
                _finish(False)
                return
            _save_next()

        _save_next()

    def save_session(self, action=None, parameter=None):
        if self.workspace.get_active_document() == None: return

        DialogLocator.get_dialog('save_session').run()

    def close_all(self, action=None, parameter=None):
        if self.workspace.get_active_document() == None: return

        unsaved_documents = self.workspace.get_unsaved_documents()
        if len(unsaved_documents) > 0:
            self.workspace.set_active_document(unsaved_documents[0])
            dialog = DialogLocator.get_dialog('close_confirmation')
            # 传 'documents' 字段：≥2 个未保存文档时弹批量对话框（用户选择
            # "多文档路径用批量"）。单文档时仍走原单文档对话框。
            dialog.run({'unsaved_document': unsaved_documents[0], 'documents': unsaved_documents}, self.close_all_callback)
        else:
            documents = self.workspace.get_all_documents()
            for document in documents:
                self.workspace.remove_document(document)

    def close_all_callback(self, parameters):
        document = parameters['unsaved_document']
        unsaved_documents = parameters['documents']
        response = parameters['response']

        if response == 0:  # discard (单)：移除当前，继续 close_all
            self.workspace.remove_document(document, confirmed=True)
            self.close_all()
        elif response == 4:  # discard_all (批量)：移除所有未保存，继续 close_all
            for d in list(unsaved_documents):
                self.workspace.remove_document(d, confirmed=True)
            self.close_all()
        elif response == 2:  # save (单)
            def _after_save(success):
                if success:
                    self.close_all()
                # 失败/取消：停留在当前工作区，用户可重新发起关闭。
            self._save_documents_sequentially([document], _after_save)
        elif response == 3:  # save_all (批量)
            self._save_documents_sequentially(
                unsaved_documents,
                lambda success: self.close_all() if success else None)

    def close_all_save_all_cb(self, parameters):
        '''兼容旧回调入口；批量保存现由 _save_documents_sequentially 驱动。'''
        if parameters.get('save_success'):
            self.close_all()

    def push_closed_document(self, filename):
        '''Push a filename onto the closed-document stack for Ctrl+Shift+T reopen.

        Only documents with a filename that still exists on disk are tracked—
        unsaved (unnamed) documents cannot be safely reopened. The stack is
        capped at 5 entries; the oldest is evicted when full. If the filename
        is already in the stack it is moved to the top (most-recently-closed).
        '''
        if filename is None or not os.path.isfile(filename):
            return
        if filename in self._closed_document_stack:
            self._closed_document_stack.remove(filename)
        self._closed_document_stack.append(filename)
        if len(self._closed_document_stack) > 5:
            self._closed_document_stack.pop(0)
        self.workspace.add_change_code('update_closed_documents', self._closed_document_stack)

    def close_active_document(self, action=None, parameter=None):
        '''关当前活跃文档。保留为旧 API（菜单、Ctrl+W 绑的就是它）。
        标签条关闭按钮走 close_selected_tab（允许关非活跃）。'''
        if self.workspace.get_active_document() == None: return
        self.close_document(self.workspace.get_active_document())

    def close_document(self, document):
        '''请求关闭指定文档，统一走 Adw.TabView 的 close-page 协议。

        必须先让 presenter 做未保存确认，成功后才能 remove_document。
        不能先从 workspace 删除：那会立即销毁编辑器、删除自动保存恢复副本，
        之后即使用户在确认框选择 Cancel 也无法恢复原标签。
        '''
        if document is None or document not in self.workspace.open_documents:
            return
        presenter = getattr(self.workspace, 'presenter', None)
        request_close = getattr(presenter, 'request_document_close', None)
        if callable(request_close):
            request_close(document)
        else:
            # 无标签视图的测试/启动早期路径；调用方已自行确认时才使用。
            self.workspace.remove_document(document)

    def _pin_or_close_target_document(self):
        '''标签条右键动作的目标文档：菜单打开时为右键命中的标签，否则为
        当前活跃文档（快捷键路径）。'''
        tab_menu = getattr(self.workspace, 'tab_context_menu', None)
        document = tab_menu.get_target_document() if tab_menu is not None else None
        if document is None:
            document = self.workspace.get_active_document()
        return document

    def pin_tab(self, action=None, parameter=None):
        '''固定/取消固定标签页（Ctrl+Alt+P、命令面板与标签条右键菜单共用）。
        action 的布尔 state 只用于菜单勾选显示；行为按实时 pinned 状态
        toggle，不读 state，避免菜单关闭后 state 过期导致误操作。'''
        self.workspace.toggle_pin_document(self._pin_or_close_target_document())

    def close_tab(self, action=None, parameter=None):
        '''关闭标签条右键菜单的目标标签（无菜单时关闭活跃文档）。
        未保存确认等协议统一走 close_document → remove_document 链路。
        Pinned 目标由 presenter 拒绝关闭并显示原因与解除固定动作；
        这里不能提前静默返回，否则快捷键和命令面板会像失灵一样。'''
        document = self._pin_or_close_target_document()
        self.close_document(document)

    def close_others(self, action=None, parameter=None):
        '''关闭除目标标签外的其他标签（标签条右键菜单与文档切换器共用）。

        目标解析沿用标签条右键的“菜单目标优先、否则活跃文档”。
        固定标签在构建队列时排除，不参与批量关闭，并在结束时说明结果。
        '''
        document = self._pin_or_close_target_document()
        self._close_others_except(document)

    def tab_copy_path(self, action=None, parameter=None):
        '''复制标签右键目标文档的绝对路径（无菜单时取活跃文档）。'''
        document = self._pin_or_close_target_document()
        filename = document.get_filename() if document is not None else None
        if not filename:
            return
        display = Gdk.Display.get_default()
        if display is not None:
            display.get_clipboard().set(os.path.abspath(filename))

    def tab_copy_relative_path(self, action=None, parameter=None):
        '''复制标签右键目标文档的相对路径。

        基准目录与文档切换器右键「Copy Relative Path」一致：优先取目标
        文档所属 Root 文档所在目录，缺失时回退文档自身目录，保证复制结果
        可直接粘进 \\input{...}；跨盘或无基准目录由 path helper 回退绝对路径。
        '''
        document = self._pin_or_close_target_document()
        filename = document.get_filename() if document is not None else None
        if not filename:
            return
        root_getter = getattr(self.workspace, 'get_root_for_document', None)
        root_doc = root_getter(document) if callable(root_getter) else None
        if root_doc is None:
            root_doc = self.workspace.root_document
        base_dir = None
        if root_doc is not None and root_doc.get_filename() is not None:
            base_dir = root_doc.get_dirname()
        elif document.get_dirname():
            base_dir = document.get_dirname()
        relpath = path_helpers.get_relative_path(filename, base_dir)
        display = Gdk.Display.get_default()
        if display is not None and relpath:
            display.get_clipboard().set(relpath)

    def tab_open_containing_folder(self, action=None, parameter=None):
        '''在文件管理器中打开标签右键目标文档所在目录。'''
        document = self._pin_or_close_target_document()
        filename = document.get_filename() if document is not None else None
        self._open_folder_for_filename(filename)

    def tab_open_terminal(self, action=None, parameter=None):
        '''在标签右键目标文档所在目录打开终端。'''
        document = self._pin_or_close_target_document()
        filename = document.get_filename() if document is not None else None
        self._open_terminal_for_filename(filename)

    def _close_others_except(self, keep_document):
        '''串行关闭 keep_document 以外的普通标签。

        固定标签不是“关闭失败”，而是不参与本次批量：先将它们排除在队列外，
        否则串行队列遇到第一个固定标签会收到 closed=False，按“取消/保存失败
        即停止”的安全语义停下，后面的普通标签就不会再关。用户取消确认或
        保存失败时仍然立即停止，不再继续队列。
        '''
        documents = list(self.workspace.open_documents)
        if keep_document is None:
            keep_document = self.workspace.get_active_document()
        is_pinned = getattr(self.workspace, 'is_document_pinned', None)
        if callable(is_pinned):
            pinned_documents = [d for d in documents
                                if d is not keep_document and is_pinned(d)]
        else:
            pinned_documents = []
        to_close = [d for d in documents
                    if d is not keep_document
                    and not any(d is pinned for pinned in pinned_documents)]
        pinned_count = len(pinned_documents)
        if not to_close:
            if pinned_count:
                self._notify_close_others_summary(0, pinned_count)
            return
        queue = list(to_close)
        closed_count = 0

        def _close_next():
            nonlocal closed_count
            while queue and queue[0] not in self.workspace.open_documents:
                queue.pop(0)
            if not queue:
                self._notify_close_others_summary(closed_count, pinned_count)
                return
            document = queue.pop(0)
            presenter = getattr(self.workspace, 'presenter', None)
            request_close = getattr(presenter, 'request_document_close', None)
            if not callable(request_close):
                self.close_document(document)
                if document not in self.workspace.open_documents:
                    closed_count += 1
                _close_next()
                return

            def _one_finished(closed):
                nonlocal closed_count
                if closed:
                    closed_count += 1
                    _close_next()

            request_close(document, _one_finished)

        _close_next()

    def _notify_close_others_summary(self, closed_count, pinned_count):
        '''批量关闭其他结束后说明结果；固定标签保留数量单独说清。'''
        if pinned_count:
            message = ngettext(
                'Closed {closed}, {pinned} pinned tab kept',
                'Closed {closed}, {pinned} pinned tabs kept',
                pinned_count).format(closed=closed_count, pinned=pinned_count)
        elif closed_count:
            message = ngettext(
                'Closed {closed} tab', 'Closed {closed} tabs', closed_count
            ).format(closed=closed_count)
        else:
            return
        toast.show(message, key='close-others-summary')

    def reopen_last_closed_document(self, action=None, parameter=None):
        if len(self._closed_document_stack) == 0: return

        filename = self._closed_document_stack.pop()
        # 文件可能已被删除，丢弃无效项并继续尝试栈中更早的。
        while filename != None and not os.path.isfile(filename):
            if len(self._closed_document_stack) == 0:
                filename = None
                break
            filename = self._closed_document_stack.pop()
        if filename == None:
            self.update_actions()
            self.workspace.add_change_code('update_closed_documents', self._closed_document_stack)
            return

        self.workspace.open_document_by_filename_with_spinner(filename)
        self.workspace.add_change_code('update_closed_documents', self._closed_document_stack)

    def go_to_line(self, action=None, parameter=None):
        document = self.workspace.get_active_document()
        if document == None: return

        line_count = document.source_buffer.get_line_count()
        current_line = document.source_buffer.get_iter_at_offset(
            document.source_buffer.get_property('cursor-position')).get_line() + 1
        dialog = DialogLocator.get_dialog('go_to_line')
        dialog.run(line_count, self.go_to_line_callback, current_line)

    def go_to_line_callback(self, line):
        document = self.workspace.get_active_document()
        if document == None: return

        buffer = document.source_buffer
        line_count = buffer.get_line_count()
        if line < 1 or line > line_count: return

        document.reveal_line(line - 1, mode='center', grab_focus=True)

    def toggle_bookmark(self, action=None, parameter=None):
        """Toggle a bookmark on the current line."""
        document = self.workspace.get_active_document()
        if document == None: return

        buffer = document.source_buffer
        cursor_iter = buffer.get_iter_at_mark(buffer.get_insert())
        current_line = cursor_iter.get_line()
        document.bookmarks.toggle_bookmark(current_line)

    def next_bookmark(self, action=None, parameter=None):
        """Navigate to the next bookmark."""
        document = self.workspace.get_active_document()
        if document == None: return

        buffer = document.source_buffer
        cursor_iter = buffer.get_iter_at_mark(buffer.get_insert())
        current_line = cursor_iter.get_line()
        next_line = document.bookmarks.get_next_bookmark_line(current_line)
        if next_line is not None:
            document.reveal_line(next_line, mode='center')

    def previous_bookmark(self, action=None, parameter=None):
        """Navigate to the previous bookmark."""
        document = self.workspace.get_active_document()
        if document == None: return

        buffer = document.source_buffer
        cursor_iter = buffer.get_iter_at_mark(buffer.get_insert())
        current_line = cursor_iter.get_line()
        prev_line = document.bookmarks.get_previous_bookmark_line(current_line)
        if prev_line is not None:
            document.reveal_line(prev_line, mode='center')

    def clear_bookmarks(self, action=None, parameter=None):
        """Clear all bookmarks in the active document."""
        document = self.workspace.get_active_document()
        if document == None: return

        document.bookmarks.clear_bookmarks()

    def duplicate_line(self, action=None, parameter=None):
        document = self.workspace.get_active_document()
        if document == None: return

        buffer = document.source_buffer
        has_selection = buffer.get_has_selection()
        if has_selection:
            start, end = buffer.get_selection_bounds()
            first_line = start.get_line()
            # 选区跨到 end 所在行；若 end 在行首(偏移0)则不计入该行。
            last_line = end.get_line() if end.get_line_offset() > 0 else max(end.get_line() - 1, first_line)
        else:
            first_line = last_line = buffer.get_iter_at_mark(buffer.get_insert()).get_line()

        with document.user_action_group():
            # 整块复制选区：副本必须紧跟原块，而不是逐行插到各自后面
            # （否则 A、B 会得到 A、A、B、B，打乱段落 / 列表结构）。
            block_start = buffer.get_iter_at_line(first_line)[1]
            if last_line + 1 < buffer.get_line_count():
                block_end = buffer.get_iter_at_line(last_line + 1)[1]
            else:
                block_end = buffer.get_end_iter()
            block = buffer.get_slice(block_start, block_end, False)
            if not block.endswith('\n'):
                # 选区到缓冲区末尾且末行无换行：补一个分隔换行再整体插入。
                block = '\n' + block
            buffer.insert(block_end, block)

            if has_selection:
                # 插入发生在选区末端，GTK 会把选区扩成「原块+副本」；
                # 显式选中副本，避免连续复制时 2→4→8 行地指数扩张。
                copy_line_count = last_line - first_line + 1
                copy_first_line = last_line + 1
                copy_last_line = last_line + copy_line_count
                copy_start = buffer.get_iter_at_line(copy_first_line)[1]
                if copy_last_line + 1 < buffer.get_line_count():
                    copy_end = buffer.get_iter_at_line(copy_last_line + 1)[1]
                else:
                    copy_end = buffer.get_end_iter()
                buffer.select_range(copy_start, copy_end)
        document.scroll_cursor_onscreen()

    def delete_line(self, action=None, parameter=None):
        document = self.workspace.get_active_document()
        if document == None: return

        buffer = document.source_buffer
        has_selection = buffer.get_has_selection()
        if has_selection:
            start, end = buffer.get_selection_bounds()
            first_line = start.get_line()
            last_line = end.get_line() if end.get_line_offset() > 0 else max(end.get_line() - 1, first_line)
        else:
            first_line = last_line = buffer.get_iter_at_mark(buffer.get_insert()).get_line()

        with document.user_action_group():
            # 自底向上删除，避免行号偏移。
            for line_number in range(last_line, first_line - 1, -1):
                found, line_start = buffer.get_iter_at_line(line_number)
                line_end = line_start.copy()
                line_end.forward_to_line_end()
                if line_end.get_offset() < buffer.get_char_count():
                    # 行后有换行符：连同换行一起删除。
                    line_end.forward_char()
                elif line_start.get_offset() > 0:
                    # 缓冲区末行（无换行）：连带前一个换行一起删除，避免留下空行。
                    line_start.backward_char()
                buffer.delete(line_start, line_end)

    def move_line_up(self, action=None, parameter=None):
        self._move_line(-1)

    def move_line_down(self, action=None, parameter=None):
        self._move_line(1)

    def _move_line(self, direction):
        document = self.workspace.get_active_document()
        if document == None: return

        buffer = document.source_buffer
        line_count = buffer.get_line_count()
        has_selection = buffer.get_has_selection()
        if has_selection:
            start, end = buffer.get_selection_bounds()
            first_line = start.get_line()
            last_line = end.get_line() if end.get_line_offset() > 0 else max(end.get_line() - 1, first_line)
        else:
            insert = buffer.get_iter_at_mark(buffer.get_insert())
            first_line = last_line = insert.get_line()
            cursor_line_offset = insert.get_line_offset()

        if direction < 0 and first_line == 0: return
        if direction > 0 and last_line == line_count - 1: return

        with document.user_action_group():
            if direction < 0:
                # 与上一行交换：取出上一行整行，删除后插到选区所在块之后。
                # 删除上一行后选区块整体上移一行，块尾落在 last_line - 1 行。
                upper_start = buffer.get_iter_at_line(first_line - 1)[1]
                upper_end = buffer.get_iter_at_line(first_line)[1]
                block = buffer.get_slice(upper_start, upper_end, False)
                buffer.delete(upper_start, upper_end)
                insert_at = buffer.get_iter_at_line(last_line - 1)[1]
                insert_at.forward_to_line_end()
                if insert_at.get_offset() < buffer.get_char_count():
                    insert_at.forward_char()
                    buffer.insert(insert_at, block)
                else:
                    # 选区块是缓冲区末尾且末行无换行：补换行并去掉块尾换行。
                    buffer.insert(insert_at, '\n' + block[:-1])
            else:
                # 与下一行交换：取 last_line+1 行块，移到 first_line 之前。
                lower_start = buffer.get_iter_at_line(last_line + 1)[1]
                if last_line + 2 <= line_count - 1:
                    lower_end = buffer.get_iter_at_line(last_line + 2)[1]
                else:
                    lower_end = buffer.get_end_iter()
                block = buffer.get_slice(lower_start, lower_end, False)
                block_lacks_newline = not block.endswith('\n')
                if block_lacks_newline:
                    block += '\n'
                buffer.delete(lower_start, lower_end)
                upper_start = buffer.get_iter_at_line(first_line)[1]
                buffer.insert(upper_start, block)
                if block_lacks_newline:
                    # 原末行无换行：搬移后选区块末尾多出一个换行，去掉以保持原形态。
                    end = buffer.get_end_iter()
                    start = end.copy()
                    start.backward_char()
                    buffer.delete(start, end)

            # 编辑会按旧标记调整选区，且不保证仍覆盖搬移后的行块；
            # 显式选回新位置，否则连续上移/下移会按错误的行范围卷入相邻行。
            new_first_line = first_line + direction
            if has_selection:
                new_last_line = last_line + direction
                new_start = buffer.get_iter_at_line(new_first_line)[1]
                if new_last_line + 1 < buffer.get_line_count():
                    new_end = buffer.get_iter_at_line(new_last_line + 1)[1]
                else:
                    new_end = buffer.get_end_iter()
                # insert 放在块尾，滚动与后续输入位置与普通拖选一致。
                buffer.select_range(new_end, new_start)
            else:
                line_start = buffer.get_iter_at_line(new_first_line)[1]
                line_end = line_start.copy()
                line_end.forward_to_line_end()
                offset = min(cursor_line_offset, line_end.get_line_offset())
                buffer.place_cursor(
                    buffer.get_iter_at_line_offset(new_first_line, offset)[1])
        document.scroll_cursor_onscreen()

    def indent(self, action=None, parameter=None):
        self._indent_selection(outdent=False)

    def outdent(self, action=None, parameter=None):
        self._indent_selection(outdent=True)

    def _indent_selection(self, outdent=False):
        '''缩进 / 取消缩进当前行或选区（右键菜单项入口）。

        无选区时先选中光标所在整行，再交给 DocumentController.indent_selection
        处理——与 Tab / Shift+Tab 的「有选区才缩进」行为互补：菜单项始终可作用于
        当前行，不必先手动框选。'''
        document = self.workspace.get_active_document()
        if document == None: return

        buffer = document.source_buffer
        if not buffer.get_has_selection():
            insert = buffer.get_iter_at_mark(buffer.get_insert())
            line_number = insert.get_line()
            line_start = buffer.get_iter_at_line(line_number)[1]
            if line_number == buffer.get_line_count() - 1:
                # 末行无换行符：选中到行末；否则选中到下一行行首以免吞掉换行。
                line_end = buffer.get_end_iter()
            else:
                line_end = buffer.get_iter_at_line(line_number + 1)[1]
            buffer.select_range(line_start, line_end)

        document.controller.indent_selection(outdent=outdent)
        document.scroll_cursor_onscreen()


    def start_wizard(self, action=None, parameter=None):
        if self.workspace.get_active_document() == None: return

        document = self.workspace.get_active_document()
        DialogLocator.get_dialog('document_wizard').run(document)

    def new_from_document_wizard(self, action=None, parameter=None):
        '''Create a separate document, then configure it in the wizard.

        This is the tab-mode counterpart of the welcome page's template
        button. The editor's wizard button keeps using start_wizard() and
        inserts a template into the current LaTeX document.
        '''
        document = self.workspace.create_latex_document()
        self.workspace.add_document(document)
        wizard = DialogLocator.get_dialog('document_wizard')
        wizard.run(document)
        # setup() replaces wizard.view on every run, so connect only after
        # run() has created and presented the current view. The one-shot
        # handler also prevents callbacks from accumulating across launches.
        handler_id = wizard.view.connect(
            'closed', lambda dialog: self._on_new_wizard_closed(
                document, wizard, handler_id))

    def _on_new_wizard_closed(self, document, wizard, handler_id):
        wizard.view.disconnect(handler_id)
        # A completed wizard has already modified the document. Cancelling a
        # brand-new temporary buffer must not leave an empty tab behind or
        # ask to save it. Programmatic removal bypasses the close confirmation
        # because the document was never activated and has no user content.
        if wizard.completed:
            self.workspace.set_active_document(document)
        elif document in self.workspace.open_documents:
            self.workspace.remove_document(document, confirmed=True)

    def insert_before_after(self, action=None, parameter=None):
        if self.workspace.get_active_document() == None: return
        if parameter == None: return

        document = self.workspace.get_active_document()
        before, after = parameter[0], parameter[1]
        bounds = document.source_buffer.get_selection_bounds()
        if len(bounds) > 1:
            text = before + document.source_buffer.get_text(bounds[0], bounds[1], False) + after
        else:
            text = before + '•' + after
        # 选区替换、缩进、占位符 Tab 序列统一交给 insert_template_text：
        # 无选区时 '•' 成为第一个 tabstop，末尾隐式 $0 让 Tab 能跳出闭合符。
        document.insert_template_text(text)

    def insert_symbol(self, action=None, parameter=None):
        if self.workspace.get_active_document() == None: return
        if parameter == None: return

        document = self.workspace.get_active_document()
        document.insert_template_text(parameter[0])

    def transform_text(self, action=None, parameter=None):
        '''Apply a text transformation to the active document selection.

        The transformation name is supplied as the GAction ``s`` parameter
        and must be one of ``protect``, ``unicode-to-latex`` or
        ``latex-to-unicode``.  When nothing is selected the transformation
        operates on the whole buffer; when a selection exists only the
        selected range is rewritten.  The whole change is wrapped in a
        single user action so one Ctrl+Z undoes it.
        '''
        if self.workspace.get_active_document() is None:
            return
        if parameter is None:
            return
        name = parameter.get_string() if hasattr(parameter, 'get_string') else str(parameter)
        transforms = {
            'protect': protect_cases,
            'unicode-to-latex': unicode_to_latex,
            'latex-to-unicode': latex_to_unicode,
        }
        transform = transforms.get(name)
        if transform is None:
            return
        document = self.workspace.get_active_document()
        buffer = document.source_buffer
        with document.user_action_group():
            bounds = buffer.get_selection_bounds()
            if len(bounds) > 1:
                start, end = bounds
                selected = buffer.get_text(start, end, False)
                rewritten = transform(selected)
                if rewritten != selected:
                    buffer.delete(start, end)
                    buffer.insert(buffer.get_iter_at_mark(buffer.get_insert()), rewritten)
            else:
                start, end = buffer.get_bounds()
                full = buffer.get_text(start, end, False)
                rewritten = transform(full)
                if rewritten != full:
                    replace_start, replace_end = buffer.get_bounds()
                    buffer.delete(replace_start, replace_end)
                    buffer.insert_at_cursor(rewritten)

    def insert_after_packages(self, action=None, parameter=None):
        if self.workspace.get_active_document() == None: return

        document = self.workspace.get_active_document()
        document.insert_text_after_packages_if_possible(parameter[0])
        document.scroll_cursor_onscreen()

    def insert_before_document_end(self, action, parameter):
        if self.workspace.get_active_document() == None: return

        document = self.workspace.get_active_document()
        document.insert_before_document_end(parameter[0])
        document.scroll_cursor_onscreen()

    def add_packages(self, action, parameter):
        if self.workspace.get_active_document() == None: return
        if parameter == None: return

        document = self.workspace.get_active_document()
        if document.is_latex_document():
            document.add_packages(parameter)
            document.scroll_cursor_onscreen()

    def start_include_bibtex_file_dialog(self, action=None, parameter=None):
        if self.workspace.get_active_document() == None: return
        document = self.workspace.get_active_document()
        DialogLocator.get_dialog('include_bibtex_file').run(document)

    def start_bibliography_manager(self, action=None, parameter=None):
        document = self.workspace.get_active_document()
        if document is None or not (document.is_latex_document() or document.is_bibtex_document()):
            return
        DialogLocator.get_dialog('bibliography_manager').run(document)


    def start_include_latex_file_dialog(self, action=None, parameter=None):
        if self.workspace.get_active_document() == None: return

        document = self.workspace.get_active_document()
        DialogLocator.get_dialog('include_latex_file').run(document)

    def start_add_remove_packages_dialog(self, action=None, parameter=None):
        if self.workspace.get_active_document() == None: return

        document = self.workspace.get_active_document()
        DialogLocator.get_dialog('add_remove_packages').run(document)

    def spell_replace(self, action=None, parameter=None):
        '''右键菜单「拼写建议」：替换 buffer offset 处的错误词。

        参数为 [offset_str, word, suggestion]——offset 与 word 来自弹出菜单
        时检测的词位置；replace_word 内部校验该处文本仍是原词才替换。
        '''
        if parameter is None:
            return
        values = parameter.unpack()
        if not isinstance(values, (list, tuple)) or len(values) != 3:
            return
        document = self.workspace.get_active_document()
        spell = getattr(document, 'spellchecking', None) if document is not None else None
        if spell is None:
            return
        try:
            offset = int(values[0])
        except (TypeError, ValueError):
            return
        spell.replace_word(offset, values[1], values[2])

    def spell_ignore(self, action=None, parameter=None):
        '''右键菜单「忽略」：本会话内不再标记该词（跨文档、不落盘）。'''
        if parameter is None:
            return
        word = parameter.get_string()
        if word:
            from setzer.document.spellchecking.spellchecking import SpellChecker
            SpellChecker.ignore_word(word)

    def spell_add(self, action=None, parameter=None):
        '''右键菜单「加入词典」：写入用户词表并重查所有文档。'''
        if parameter is None:
            return
        word = parameter.get_string()
        if not word:
            return
        document = self.workspace.get_active_document()
        spell = getattr(document, 'spellchecking', None) if document is not None else None
        if spell is not None:
            spell.add_to_dictionary(word)

    def ai_add_annotation(self, action=None, parameter=None):
        '''右键/快捷键「添加 AI 批注」：弹 popover 写要求，保存即落模型并高亮。

        选区在弹出时捕获（offset 对）：popover 抢焦点后用户可能改变选区，
        保存时先恢复原选区再登记，保证批注锚定的就是触发时的选区。

        AI Agent 关闭时静默不动作：菜单项已隐藏，仅快捷键可能触发到此处。
        '''
        pending_target = getattr(self, '_pending_pdf_annotation_target', None)
        pending_preview = getattr(self, '_pending_pdf_annotation_preview', None)
        pending_anchor = getattr(self, '_pending_pdf_annotation_anchor', None)
        pending_focus = getattr(self, '_pending_pdf_annotation_focus', None)
        pending_image = getattr(self, '_pending_pdf_annotation_image', None)
        pending_area_generation = getattr(
            self, '_pending_pdf_annotation_area_generation', None)
        self._pending_pdf_annotation_target = None
        self._pending_pdf_annotation_preview = None
        self._pending_pdf_annotation_anchor = None
        self._pending_pdf_annotation_focus = None
        self._pending_pdf_annotation_image = None
        self._pending_pdf_annotation_area_generation = None
        if not is_ai_agent_enabled(self.settings):
            return
        document = self.workspace.get_active_document()
        if document is None:
            return
        if pending_target is not document:
            pending_preview = None
            pending_anchor = None
            pending_focus = None
            pending_image = None
            pending_area_generation = None
        bounds = document.source_buffer.get_selection_bounds()
        if not bounds:
            self._show_file_template_toast(_('Select some text first'))
            return
        start, end = bounds
        start_offset, end_offset = start.get_offset(), end.get_offset()

        def clear_pdf_area():
            '''仅区域批注在弹窗结束时清框；普通文字/块批注不动区域。'''
            if pending_area_generation is None or pending_preview is None:
                return
            clear = getattr(pending_preview, 'clear_completed_area', None)
            if callable(clear):
                clear(pending_area_generation)

        def allow_next_area_press(picked):
            '''连续框选时，PDF 画布上的第一次按下可关闭弹窗并直接开新框。'''
            if pending_area_generation is None or pending_preview is None:
                return False
            if not getattr(pending_preview, 'area_select_mode', False):
                return False
            if getattr(pending_preview, 'area_generation', None) != pending_area_generation:
                return False
            drawing_area = getattr(
                getattr(pending_preview, 'view', None), 'drawing_area', None)
            return drawing_area is not None and picked is drawing_area

        def on_save(comment, preset, images=None):
            if getattr(document, '_is_shutdown', False):
                clear_pdf_area()
                return
            buffer = document.source_buffer
            buffer.select_range(buffer.get_iter_at_offset(start_offset),
                                buffer.get_iter_at_offset(end_offset))
            model = getattr(document, 'ai_annotations', None)
            if model is not None:
                pdf_anchor = (self._valid_pdf_annotation_anchor(
                    pending_preview, pending_anchor)
                    if pending_preview is not None and pending_anchor is not None
                    else None)
                model.add_from_selection(comment, preset, pdf_anchor=pdf_anchor,
                                          focus=pending_focus, images=images)
                # 批注即时出现在 AI 侧栏列表，无需 toast（非必要不打扰）
            clear_pdf_area()

        self._present_annotation_popover(
            document, start_offset, end_offset, on_save,
            on_dismiss=clear_pdf_area,
            allow_external_press=allow_next_area_press,
            pdf_preview=pending_preview, pdf_anchor=pending_anchor,
            initial_images=[pending_image] if pending_image is not None else None)

    def _present_annotation_popover(self, document, start_offset, end_offset, on_save,
                                    on_dismiss=None, allow_external_press=None,
                                    pdf_preview=None, pdf_anchor=None,
                                    direct_send=False, initial_preset=None,
                                    prefer_pdf=False, initial_images=None):
        '''批注 popover 锚定逻辑：选区末尾 buffer 坐标 → widget 坐标。

        源码右键/快捷键与 PDF 反向映射入口（后者先同步选中源码再走
        ai_add_annotation）共用；on_save(comment, preset) 由调用方提供。

        演示模式下源码列被整层遮住且 mode_stack 被设为 insensitive：
        popover 若仍挂在 source_view 上会整块变灰（灵敏度沿父链继承），
        位置也落在被遮住的源码列。此时改挂到 PDF 画布，并用待保存的
        PDF 锚点（页面 + 点坐标）换算画布矩形，让弹窗出现在选区旁。
        '''
        if direct_send:
            if self._ai_direct_send_popover is None:
                from setzer.document.ai_annotations.annotation_popover import DirectSendPopover
                self._ai_direct_send_popover = DirectSendPopover()
            popover = self._ai_direct_send_popover
            presets = self.workspace.get_annotation_sender()._direct_send_presets()
            popover.set_presets(presets, include_custom=False)
            from setzer.ai_fix.presets import (
                DEFAULT_DIRECT_SEND_PRESET,
                canonical_annotation_preset_reference,
            )
            default_reference = canonical_annotation_preset_reference(
                presets, DEFAULT_DIRECT_SEND_PRESET)
            if default_reference is None and presets:
                first = presets[0]
                default_reference = first.get('id') or first.get('name')
            initial_preset = initial_preset or default_reference
        else:
            if self._ai_annotation_popover is None:
                from setzer.document.ai_annotations.annotation_popover import AnnotationPopover
                self._ai_annotation_popover = AnnotationPopover()
            popover = self._ai_annotation_popover
            presets = self.settings.get_value('preferences', 'ai_annotation_presets') or []
            popover.set_presets(presets)

        anchor_preview = pdf_preview
        anchor_pdf = pdf_anchor
        if prefer_pdf and not self.workspace.is_preview_presentation():
            # 普通布局下也优先锚定 PDF 实际选区；无效锚点交回源码选区。
            canvas_rect = self._pdf_anchor_canvas_rect(pdf_preview, pdf_anchor)
            if canvas_rect is not None:
                preview_view = getattr(pdf_preview, 'view', None)
                drawing_area = getattr(preview_view, 'drawing_area', None)
                if drawing_area is not None:
                    popover.present_for(
                        drawing_area, canvas_rect, preset=initial_preset,
                        on_save_cb=on_save, on_dismiss_cb=on_dismiss,
                        allow_external_press_cb=allow_external_press,
                        images=initial_images)
                    self._ai_popover_seq = getattr(self, '_ai_popover_seq', 0) + 1
                    self._ai_reanchor_annotation_popover(
                        document, popover, end_offset, seq=self._ai_popover_seq,
                        pdf_preview=pdf_preview, pdf_anchor=pdf_anchor)
                    return
            # PDF 锚点不可用时不能把旧 anchor 传给源码坐标系。
            anchor_preview = None
            anchor_pdf = None

        parent, rect, canvas_anchored = self._annotation_anchor_target(
            document, end_offset, anchor_preview, anchor_pdf)
        if parent is None:
            return
        popover.present_for(parent, rect, preset=initial_preset,
                            on_save_cb=on_save,
                            on_dismiss_cb=on_dismiss,
                            allow_external_press_cb=allow_external_press,
                            images=initial_images)
        if rect is None or (canvas_anchored and pdf_anchor is None):
            # 没有可跟随的 pointing 矩形（如演示中无 PDF 锚点的源码
            # 快捷键触发）：不挂重锚链。
            return
        # 弹出后仍可能有残余布局位移（滚动对齐渐进生效、视图最终分配、
        # 异步高亮改变行高），pointing 矩形固定在 widget 坐标不会跟随。
        # 逐帧重算锚点，直到矩形连续多帧不变（见 _ai_reanchor_annotation_
        # popover）；代际序号保证连续批注重用同一 popover 时，旧重锚链
        # 不得用旧 end_offset 覆盖新弹窗的 pointing。
        #
        # 重锚必须沿用弹出时选定的坐标系：只有演示模式（挂在 PDF 画布）
        # 才算画布矩形；正常模式虽也带 PDF 锚点，但 popover 挂在
        # source_view 上，喂画布坐标会被 GTK 当成源码坐标而甩到窗口边缘。
        self._ai_popover_seq = getattr(self, '_ai_popover_seq', 0) + 1
        self._ai_reanchor_annotation_popover(
            document, popover, end_offset, seq=self._ai_popover_seq,
            pdf_preview=pdf_preview if canvas_anchored else None,
            pdf_anchor=pdf_anchor if canvas_anchored else None)

    def _annotation_anchor_target(self, document, end_offset,
                                  pdf_preview=None, pdf_anchor=None):
        '''返回 popover 的 (锚定父件, 指向矩形, 是否画布坐标)。

        无可用锚点时 (None, None, False)。第三项告知重锚链沿用哪种
        坐标系：True = PDF 画布矩形（演示模式），False = 源码 widget 矩形。

        正常模式锚 source_view（源码选区末尾）。演示模式改锚 PDF 画布：
        parent 必须位于被设为 insensitive 的 mode_stack 之外，否则
        popover 继承不可用状态而变灰。
        '''
        workspace = getattr(self, 'workspace', None)
        checker = getattr(workspace, 'is_preview_presentation', None)
        presenting = callable(checker) and checker() is True
        if presenting:
            preview = (pdf_preview if pdf_preview is not None
                       else self._get_preview())
            view = getattr(preview, 'view', None)
            drawing_area = getattr(view, 'drawing_area', None)
            if drawing_area is not None:
                rect = self._pdf_anchor_canvas_rect(preview, pdf_anchor)
                if rect is not None:
                    return drawing_area, rect, True
                # 无 PDF 锚点（如源码快捷键触发）：锚在可见视口中心。
                # 不能挂 drawing_area——它是整张画布，中心可能落在当前
                # 视口外。
                viewport = getattr(getattr(view, 'content', None), 'view', None)
                return (viewport or drawing_area), self._center_rect(viewport), True
        rect = self._annotation_anchor_rect(document, end_offset)
        if rect is None:
            return None, None, False
        return document.view.source_view, rect, False

    @staticmethod
    def _center_rect(widget):
        '''可见区域中心的 1×1 锚定矩形；未分配尺寸时返回 None。'''
        if widget is None:
            return None
        width = widget.get_width()
        height = widget.get_height()
        if width <= 0 or height <= 0:
            return None
        rect = Gdk.Rectangle()
        rect.x = width // 2
        rect.y = height // 2
        rect.width = 1
        rect.height = 1
        return rect

    @staticmethod
    def _pdf_anchor_canvas_rect(preview, anchor):
        '''PDF 锚点（页面 0-based + 未旋转点坐标）→ 预览画布指向矩形。

        复用 Preview.original_to_canvas（已处理旋转/缩放/页间距），
        旋转 90° 的整数倍时两个角点映射后仍轴对齐，取 min/max 即可。
        '''
        if preview is None or not isinstance(anchor, dict):
            return None
        page = anchor.get('page')
        rect = anchor.get('rect')
        if (not isinstance(page, int) or page < 0
                or not isinstance(rect, (tuple, list)) or len(rect) != 4
                or not all(isinstance(value, (int, float))
                           and math.isfinite(value) for value in rect)):
            return None
        convert = getattr(preview, 'original_to_canvas', None)
        if not callable(convert):
            return None
        first = convert(page, rect[0], rect[1])
        second = convert(page, rect[2], rect[3])
        if first is None or second is None:
            return None
        x1, y1 = first
        x2, y2 = second
        result = Gdk.Rectangle()
        result.x = int(min(x1, x2))
        result.y = int(min(y1, y2))
        result.width = max(int(abs(x2 - x1)), 1)
        result.height = max(int(abs(y2 - y1)), 1)
        return result

    def _annotation_anchor_rect(self, document, end_offset):
        '''选区末尾 buffer 坐标 → widget 坐标的 popover 锚定矩形。'''
        source_view = document.view.source_view
        end = document.source_buffer.get_iter_at_offset(end_offset)
        location = source_view.get_iter_location(end)
        # 新旧 PyGObject 命名差异：GTK4 原生 buffer_to_widget_coords，
        # 部分版本仍暴露 GTK3 风格 buffer_to_window_coords（仓库既有惯例）。
        if hasattr(source_view, 'buffer_to_widget_coords'):
            wx, wy = source_view.buffer_to_widget_coords(location.x, location.y + location.height)
        else:
            wx, wy = source_view.buffer_to_window_coords(
                Gtk.TextWindowType.WIDGET, location.x, location.y + location.height)
        rect = Gdk.Rectangle()
        rect.x = wx
        rect.y = wy
        rect.width = max(location.width, 1)
        rect.height = max(location.height, 1)
        return rect

    def _ai_reanchor_annotation_popover(self, document, popover, end_offset,
                                        last_rect_key=None, stable=0,
                                        deadline=None, seq=0,
                                        pdf_preview=None, pdf_anchor=None):
        '''弹出后逐帧重算锚点，直到矩形连续多帧不变才停（清零制）。

        修正弹出后残余布局位移导致的弹窗位置错乱。固定帧数的重锚不够：
        scroll_to_mark 的对齐在布局验证期间渐进生效，实测弹出后滚动仍
        漂移 ~100ms（54px）；异步高亮改行高会拖得更长——矩形一变即把
        稳定计数清零，连续 _ai_reanchor_stable_frames 帧不变（≈330ms
        @60Hz）才停，3 秒兜底上限。popover 已关闭/活动文档已切换/已被
        新一次弹出取代（代际序号不符）即停。首帧不查 visible：popup()
        的 map 是异步的，立即查会误停。

        pdf_preview 非 None 时 popover 锚在 PDF 画布（演示模式），
        矩形按画布坐标重算；滚动不改变画布坐标，但缩放/旋转会。'''
        import time
        now = time.monotonic()
        if deadline is None:
            deadline = now + 3.0
        if getattr(self, '_ai_popover_seq', 0) != seq:
            return
        if self.workspace.get_active_document() is not document:
            return
        if stable > 0 and not popover.get_visible():
            return
        if pdf_preview is not None:
            rect = self._pdf_anchor_canvas_rect(pdf_preview, pdf_anchor)
            tick_widget = getattr(getattr(pdf_preview, 'view', None),
                                  'drawing_area', None)
        else:
            rect = self._annotation_anchor_rect(document, end_offset)
            tick_widget = None
        if rect is not None:
            rect_key = (rect.x, rect.y, rect.width, rect.height)
            if rect_key != last_rect_key:
                popover.set_pointing_to(rect)
                last_rect_key = rect_key
                stable = 0
            else:
                stable += 1
        if stable >= self._ai_reanchor_stable_frames or now >= deadline:
            return

        # 用 widget 的 add_tick_callback 而非 frame_clock.connect(
        # 'after-paint')：① after-paint 的处理器签名只有 clock
        # （Gdk.FrameClock 信号不传 user data），多一个 data 形参会抛
        # TypeError；② 信号处理器返回 False 只表示「未处理」，不会被
        # 断开，每帧都会重入且永久泄漏。tick 回调返回 False 即自动
        # 注销，正好是一次性链式重排所需的语义。回调签名固定为
        # (widget, frame_clock)，见 scrolling_widget._decel_tick。
        if tick_widget is None:
            tick_widget = document.view.source_view

        def on_tick(widget, frame_clock):
            self._ai_reanchor_annotation_popover(document, popover,
                                                 end_offset, last_rect_key,
                                                 stable, deadline, seq,
                                                 pdf_preview, pdf_anchor)
            return False

        tick_widget.add_tick_callback(on_tick)

    def ai_annotate_pdf(self, action=None, parameter=None):
        '''预览右键「添加 AI 批注」：PDF 选区反查整行/整块 → 同步选中源码
        区间 → 完全复用源码侧 ai_add_annotation 入口。'''
        self._ai_from_pdf(send=False)

    def ai_send_pdf(self, action=None, parameter=None):
        '''预览右键「直发」：PDF 选区反查映射后经统一发送控制器发送。'''
        self._ai_from_pdf(send=True)

    def _ai_from_pdf(self, send):
        # 每次新的 PDF 请求先清掉上一轮 pending 状态；无 payload、陈旧
        # SyncTeX 等提前返回也不能让下一条普通批注继承旧 PDF 片段/锚点。
        self._pdf_annotation_request_seq = getattr(
            self, '_pdf_annotation_request_seq', 0) + 1
        request_seq = self._pdf_annotation_request_seq
        self._pending_pdf_annotation_target = None
        self._pending_pdf_annotation_preview = None
        self._pending_pdf_annotation_anchor = None
        self._pending_pdf_annotation_focus = None
        self._pending_pdf_annotation_image = None
        self._pending_pdf_annotation_area_generation = None
        if not is_ai_agent_enabled(self.settings):
            return
        preview = self._get_preview()
        document = self.workspace.get_active_document()
        if preview is None or document is None:
            return
        payload = preview.get_selection_payload()
        if payload is None:
            self._show_file_template_toast(_('Select some text first'))
            return
        # 无文字/图片命中的区域可能包住公式或矢量图，交给映射器做严格的
        # 中心块验证；不能在这里按空列表提前判成空白区域。
        anchor_factory = getattr(self, '_pdf_annotation_anchor', None)
        pdf_anchor = (anchor_factory(preview, payload)
                      if callable(anchor_factory) else None)
        pending_image = None
        auto_image = getattr(self, '_auto_pdf_annotation_image', None)
        if callable(auto_image):
            try:
                pending_image = auto_image(preview, payload)
            except Exception:
                pending_image = None
        # 影子 synctex 正在后台重生成（指纹不匹配）：以实际提供 PDF 的
        # root 文档为准；活动子 tex 可能没有 build_system。
        build_document = getattr(preview, 'document', None) or document
        build_system = getattr(build_document, 'build_system', None)
        if build_system is not None and not build_system.synctex_is_fresh():
            self._show_file_template_toast(
                _('Sync data is being updated in the background. Try again in a moment.'))
            return
        from setzer.ai_fix import pdf_annotation_mapper

        request_pdf_version = getattr(preview, 'pdf_version', None)
        request_area_generation = getattr(preview, 'area_generation', None)
        request_is_area = payload.get('kind') == 'area'

        def on_done(mapping):
            # 同一区域也可能被连续触发多次；只接受最新请求，避免旧结果
            # 晚到后覆盖新请求的选区、pending 或 popover。
            if self._pdf_annotation_request_seq != request_seq:
                return
            # 持续框选模式下，用户可能在后台查询期间画出新框。旧结果必须
            # 丢弃，不能覆盖新区域的源码选区或弹出旧批注。
            if (request_is_area and request_area_generation is not None
                    and getattr(preview, 'area_generation', None)
                    != request_area_generation):
                return
            # 后台 SyncTeX 查询期间 PDF 可能已重建；旧区域的页码/几何与
            # 锚点都不再可信，丢弃这次结果，而不是选中错误源码。
            current_pdf_version = getattr(preview, 'pdf_version', None)
            if (request_pdf_version is not None
                    and current_pdf_version != request_pdf_version):
                return
            # 只清理仍有效请求的 pending 状态；迟到的旧回调不能清掉新请求
            # 已设置的 focus。
            self._pending_pdf_annotation_focus = None
            if mapping is None:
                if (request_is_area and not payload.get('line_rects')
                        and not payload.get('image_rects')):
                    message = _('Select text or an image inside the page area')
                else:
                    message = _('Could not map the PDF selection to source. '
                                'Build the document first.')
                self._show_file_template_toast(message)
                return
            target = self._document_for_mapping(document, mapping)
            if target is None:
                self._show_file_template_toast(
                    _('Could not map the PDF selection to source. Build the document first.'))
                return
            if send:
                buffer = target.source_buffer
                found_start, start = buffer.get_iter_at_line(mapping['start_line'] - 1)
                found_end, end = buffer.get_iter_at_line(mapping['end_line'] - 1)
                if not found_start or not found_end:
                    self._show_file_template_toast(
                        _('Could not map the PDF selection to source. Build the document first.'))
                    return
                end.forward_to_line_end()
                start_offset = start.get_offset()
                end_offset = end.get_offset()

                def on_send(comment, preset, images=None):
                    if getattr(target, '_is_shutdown', False):
                        return
                    self.workspace.get_annotation_sender().send_mapped(
                        target, mapping, preset=preset, comment=comment,
                        images=images)

                self._present_annotation_popover(
                    target, start_offset, end_offset, on_send,
                    pdf_preview=preview, pdf_anchor=pdf_anchor,
                    direct_send=True, prefer_pdf=True,
                    initial_images=[pending_image] if pending_image is not None else None)
                return
            buffer = target.source_buffer
            found_start, start = buffer.get_iter_at_line(mapping['start_line'] - 1)
            found_end, end = buffer.get_iter_at_line(mapping['end_line'] - 1)
            if not found_start or not found_end:
                self._show_file_template_toast(
                    _('Could not map the PDF selection to source. Build the document first.'))
                return
            end.forward_to_line_end()
            # 等价于源码侧操作：先把映射区间同步选中到源码（include 子文件
            # 已由 _document_for_mapping 打开并激活），滚动到选区末尾（popover
            # 锚点）保证可见，然后完全走源码侧已有的 ai_add_annotation：
            # popover 锚定、选区捕获、落模型（add_from_selection）全部复用，
            # 不再为 PDF 单独维护一套弹窗/落模型路径。
            if self.workspace.get_active_document() is not target:
                self.workspace.set_active_document(target)
            # select_range 的第一个参数是光标（insert mark）落点。这里
            # 故意传 (end, start)：光标放在选区末尾 = popover 锚点，
            # scroll_cursor_to_center 居中的才是锚点本身。传 (start, end)
            # 会居中选区起点，长选区时锚点落到视口外，settle 等不到。
            # 映射区间若落在折叠区内不可见，先展开（select_range 之前，
            # 否则自动滚动用的是塌缩几何）；滚动与 settle 链本身保持原样，
            # 其"锚点矩形变化即清零稳定计数"的判据天然容忍展开引起的重排。
            target.unfold_for_reveal(start.get_line(), end.get_line())
            buffer.select_range(end, start)
            target.scroll_cursor_to_center()
            # 等滚动/布局稳定再弹 popover：立即弹出时 buffer→widget 坐标
            # 换算可能基于未完成的视图分配或随后被滚动改变，锚点错位。
            focus = None
            if mapping.get('focus_text'):
                focus = {'text': mapping.get('focus_text') or '',
                         'kind': mapping.get('focus_kind') or 'pdf-text'}
            self._ai_annotate_when_view_settled(
                target, pdf_anchor=pdf_anchor, preview=preview, focus=focus,
                area_generation=(request_area_generation
                                 if request_is_area else None),
                request_seq=request_seq, pending_image=pending_image)

        pdf_annotation_mapper.map_selection(preview, document, payload, on_done)

    def _pdf_image_mode(self):
        '''PDF 批注自动附区域截图的偏好：off / area / all。'''
        settings = getattr(self, 'settings', None)
        getter = getattr(settings, 'get_value', None)
        if not callable(getter):
            return 'area'
        try:
            mode = getter('preferences', 'ai_annotation_pdf_image_mode')
        except Exception:
            mode = None
        if mode not in ('off', 'area', 'all'):
            return 'area'
        return mode

    @staticmethod
    def _pdf_payload_region(payload):
        '''从 PDF 选区 payload 提取首个页面的 (page, rect)。'''
        if not isinstance(payload, dict):
            return None
        if payload.get('kind') in ('block', 'image', 'area'):
            page = payload.get('page')
            rect = payload.get('rect')
        else:
            rects = payload.get('rects') or {}
            if not rects:
                return None
            page = min(rects)
            selected = [rects[key] for key in rects if key == page]
            try:
                rect = (min(item.x1 for item in selected),
                        min(item.y1 for item in selected),
                        max(item.x2 for item in selected),
                        max(item.y2 for item in selected))
            except AttributeError:
                return None
        if not isinstance(page, int) or page < 0:
            return None
        if not isinstance(rect, (tuple, list)) or len(rect) != 4:
            return None
        if not all(isinstance(value, (int, float)) and math.isfinite(value)
                   for value in rect):
            return None
        if rect[2] <= rect[0] or rect[3] <= rect[1]:
            return None
        return page, tuple(rect)

    def _auto_pdf_annotation_image(self, preview, payload):
        '''按设置把 PDF 选区渲染为待附加的缩略图（内存纹理，保存时落盘）。'''
        mode = self._pdf_image_mode()
        if mode == 'off' or not isinstance(payload, dict):
            return None
        if mode == 'area' and payload.get('kind') not in ('area', 'image'):
            return None
        region = self._pdf_payload_region(payload)
        if region is None:
            return None
        renderer = getattr(preview, 'render_region_texture', None)
        if not callable(renderer):
            return None
        page, rect = region
        try:
            texture = renderer(page, rect)
        except Exception:
            texture = None
        if texture is None:
            return None
        return {
            'texture': texture,
            'kind': 'pdf-region',
            'name': 'page-{}-region.png'.format(page + 1),
        }

    @staticmethod
    def _pdf_annotation_anchor(preview, payload):
        '''从当前 PDF 选区提取首个页面的原生 top-down 锚点。'''
        filename = getattr(preview, 'pdf_filename', None)
        if filename is None:
            return None
        if payload.get('kind') in ('block', 'image', 'area'):
            page = payload.get('page')
            rect = payload.get('rect')
        else:
            rects = payload.get('rects') or {}
            if not rects:
                return None
            page = min(rects)
            selected = [rects[key] for key in rects if key == page]
            rect = (min(rect.x1 for rect in selected),
                    min(rect.y1 for rect in selected),
                    max(rect.x2 for rect in selected),
                    max(rect.y2 for rect in selected))
        if (not isinstance(page, int) or page < 0
                or not isinstance(rect, (tuple, list)) or len(rect) != 4):
            return None
        return {
            'filename': os.path.normcase(os.path.realpath(filename)),
            'pdf_version': getattr(preview, 'formal_pdf_version',
                                   getattr(preview, 'pdf_version', 0)),
            'page': page,
            'rect': tuple(rect),
        }

    @staticmethod
    def _valid_pdf_annotation_anchor(preview, anchor):
        '''保存批注前再次校验，弹窗填写期间 PDF 可能已重建。'''
        if preview is None or not isinstance(anchor, dict):
            return None
        filename = getattr(preview, 'pdf_filename', None)
        anchor_filename = anchor.get('filename')
        if (filename is None or not isinstance(anchor_filename, str)
                or getattr(preview, 'showing_diff_pdf', False)
                or os.path.normcase(os.path.realpath(anchor_filename)) != os.path.normcase(
                    os.path.realpath(filename))
                or anchor.get('pdf_version') != getattr(
                    preview, 'formal_pdf_version', getattr(preview, 'pdf_version', 0))):
            return None
        page = anchor.get('page')
        rect = anchor.get('rect')
        if (not isinstance(page, int) or page < 0
                or page >= len(getattr(preview, 'page_sizes', []))
                or not isinstance(rect, (tuple, list)) or len(rect) != 4
                or not all(isinstance(value, (int, float)) and math.isfinite(value)
                           for value in rect)):
            return None
        if rect[2] <= rect[0] or rect[3] <= rect[1]:
            return None
        return dict(anchor)

    def _ai_annotate_when_view_settled(self, target, deadline=None,
                                       last_rect_key=None, stable=0,
                                       pdf_anchor=None, preview=None, focus=None,
                                       area_generation=None, request_seq=None,
                                       pending_image=None):
        '''等跳转滚动真正完成后再走源码侧 ai_add_annotation。

        PDF 映射跳转刚 select_range + scroll_cursor_to_center：scroll_to_mark
        的对齐是在布局验证期间渐进生效的——实测弹出前两次采样相等后，
        滚动仍继续漂移 ~100ms（54px）。且低优先级 idle 在同一帧内可能
        连跑多次，「连续两次采样相等」会把「漂移尚未开始」误判为稳定。
        故改用帧节拍（add_tick_callback）轮询，判稳标准改为：popover
        锚点矩形（buffer→widget 坐标，涵盖滚动、分配与异步高亮行高的
        全部位移）连续 _ai_settle_stable_frames 帧不变，且选区末尾（锚点）
        已落入可见区（容差一行高：文档首尾 GTK 夹紧无法居中时仍视为
        到位）。超过 2 秒兜底先补一次居中滚动再弹，避免视图异常时永不
        弹出。基准矩形随链传参：连续两次批注的等待链并行时不互相污染。
        等待期间用户切换/关闭了目标文档：映射请求已过期，静默放弃。
        ai_add_annotation 取的是活动文档，不拦会把批注落到别的文档。'''
        import time
        now = time.monotonic()
        if deadline is None:
            deadline = now + 2.0
        workspace = getattr(self, 'workspace', None)
        if getattr(target, '_is_shutdown', False):
            return False
        if (request_seq is not None
                and getattr(self, '_pdf_annotation_request_seq', None) != request_seq):
            # 已有更新的 PDF 请求；旧 settle 链不得清掉新请求的 pending。
            return False
        if (area_generation is not None and preview is not None
                and getattr(preview, 'area_generation', None) != area_generation):
            # 等待滚动期间用户已画新框或 Esc 清掉旧框：本次批注请求过期。
            # 必须先于活动文档切换清理，避免清掉新请求的共享 pending。
            return False
        if workspace is not None and workspace.get_active_document() is not target:
            self._pending_pdf_annotation_target = None
            self._pending_pdf_annotation_preview = None
            self._pending_pdf_annotation_anchor = None
            self._pending_pdf_annotation_focus = None
            self._pending_pdf_annotation_image = None
            self._pending_pdf_annotation_area_generation = None
            return False
        view = getattr(target, 'view', None)
        source_view = getattr(view, 'source_view', None)
        buffer = getattr(target, 'source_buffer', None)
        # 无视图/buffer 可监测的桩文档视为稳定，不阻塞弹窗。
        settled = source_view is None or buffer is None
        rect = None
        bounds = buffer.get_selection_bounds() if buffer is not None else ()
        if not settled and not bounds:
            # 选区已丢失：放行到 ai_add_annotation，由其走「先选中文本」提示。
            settled = True
        if not settled:
            rect = self._annotation_anchor_rect(target, bounds[1].get_offset())
            rect_key = (None if rect is None
                        else (rect.x, rect.y, rect.width, rect.height))
            stable = 0 if rect_key != last_rect_key else stable + 1
            last_rect_key = rect_key
            settled = rect is not None and stable >= self._ai_settle_stable_frames
            # 滚动到位门槛：锚点必须已在可见区内（防「滚动尚未开始」
            # 的假稳定）。无视图 API 的桩文档跳过该检查。
            if settled and hasattr(source_view, 'get_visible_rect'):
                visible = source_view.get_visible_rect()
                loc = source_view.get_iter_location(bounds[1])
                tol = max(loc.height, 1)
                in_view = (visible.y - tol <= loc.y + loc.height
                           <= visible.y + visible.height + tol)
                if visible.height > 0 and not in_view:
                    settled = False
        if settled or now >= deadline:
            if not settled:
                # 兜底弹出前补一次居中滚动（视图异常/超时时尽力到位，
                # 弹出后的逐帧重锚会再修正残余位移）。
                scroll = getattr(target, 'scroll_cursor_to_center', None)
                if scroll is not None:
                    scroll()
            if (request_seq is not None
                    and getattr(self, '_pdf_annotation_request_seq', None) != request_seq):
                return False
            self._pending_pdf_annotation_target = target
            self._pending_pdf_annotation_preview = preview
            self._pending_pdf_annotation_anchor = pdf_anchor
            self._pending_pdf_annotation_focus = focus
            self._pending_pdf_annotation_image = pending_image
            self._pending_pdf_annotation_area_generation = area_generation
            self.ai_add_annotation()
            return False
        source_view.add_tick_callback(lambda w, clk: self.
                                      _ai_annotate_when_view_settled(
                                          target, deadline, last_rect_key,
                                          stable, pdf_anchor, preview, focus,
                                          area_generation, request_seq,
                                          pending_image) or False)
        return False

    def _document_for_mapping(self, document, mapping):
        '''映射目标文件：同文件直接用；被 include 的子文件打开/激活。'''
        filename = mapping.get('filename')
        current = document.get_filename()
        if filename and current and (
                os.path.normcase(os.path.normpath(filename))
                == os.path.normcase(os.path.normpath(current))):
            return document
        if filename and os.path.isfile(filename):
            return self.workspace.open_document_by_filename(filename)
        return None

    def ai_send_selection(self, action=None, parameter=None):
        '''右键/快捷键「直发选区」：先选任务，再经统一发送控制器发送。'''
        if not is_ai_agent_enabled(self.settings):
            return
        document = self.workspace.get_active_document()
        if document is None:
            return
        bounds = document.source_buffer.get_selection_bounds()
        if not bounds:
            self._show_file_template_toast(_('Select some text first'))
            return
        start, end = bounds
        start_offset = start.get_offset()
        end_offset = end.get_offset()

        def on_send(comment, preset, images=None):
            if getattr(document, '_is_shutdown', False):
                return
            buffer = document.source_buffer
            buffer.select_range(buffer.get_iter_at_offset(start_offset),
                                buffer.get_iter_at_offset(end_offset))
            self.workspace.get_annotation_sender().send_selection(
                document, preset=preset, comment=comment, images=images)

        self._present_annotation_popover(
            document, start_offset, end_offset, on_send,
            direct_send=True)

    def toggle_comment(self, action=None, parameter=None):
        if self.workspace.get_active_document() == None: return

        document = self.workspace.get_active_document()
        marker = '//' if document.is_typst_document() else '%'
        with document.user_action_group():
            bounds = document.source_buffer.get_selection_bounds()

            if len(bounds) > 1:
                end = (bounds[1].get_line() + 1) if (bounds[1].get_line_index() > 0) else bounds[1].get_line()
                line_numbers = list(range(bounds[0].get_line(), end))
            else:
                line_numbers = [document.source_buffer.get_iter_at_mark(document.source_buffer.get_insert()).get_line()]

            do_comment = False
            for line_number in line_numbers:
                line = document.get_line(line_number)
                if not line.lstrip().startswith(marker):
                    do_comment = True

            if do_comment:
                for line_number in line_numbers:
                    found, line_iter = document.source_buffer.get_iter_at_line(line_number)
                    document.source_buffer.insert(line_iter, marker)
            else:
                for line_number in line_numbers:
                    line = document.get_line(line_number)
                    offset = len(line) - len(line.lstrip())
                    found, start = document.source_buffer.get_iter_at_line(line_number)
                    start.forward_chars(offset)
                    end = start.copy()
                    end.forward_chars(len(marker))
                    document.source_buffer.delete(start, end)

    def start_search(self, action=None, parameter=None):
        # 帮助窗口里的 Ctrl+F 由该窗口自己的快捷键控制器处理（application
        # accel 不会进入独立顶层窗口）。这里只处理编辑器查找。
        if self.workspace.get_active_document() == None: return

        self.workspace.get_active_document().search.set_mode_search(
            reseed_if_open=True)

    def start_search_and_replace(self, action=None, parameter=None):
        if self.workspace.get_active_document() == None: return

        self.workspace.get_active_document().search.set_mode_replace(
            reseed_if_open=True)

    def find_next(self, action=None, parameter=None):
        if self.workspace.get_active_document() == None: return

        search = self.workspace.get_active_document().search
        if not search.view.get_search_mode():
            search.set_mode_search()
        search.on_search_next_match()

    def find_previous(self, action=None, parameter=None):
        if self.workspace.get_active_document() == None: return

        search = self.workspace.get_active_document().search
        if not search.view.get_search_mode():
            search.set_mode_search()
        search.on_search_previous_match()

    def stop_search(self, action=None, parameter=None):
        if self.workspace.get_active_document() == None: return

        self.workspace.get_active_document().search.hide_search_bar()

    def _get_active_multicursor(self):
        """获取当前活动文档的 MultiCursor 实例，或 None。"""
        document = self.workspace.get_active_document()
        if document is None:
            return None
        mc = getattr(document, 'multicursor', None)
        return mc

    def _mc_enabled(self, feature):
        '''多光标设置门控：总开关关闭或对应子开关关闭时不执行。'''
        if not self.settings.get_value('preferences', 'multicursor_enabled'):
            return False
        return self.settings.get_value('preferences', feature)

    def select_next_occurrence(self, action=None, parameter=None):
        """在当前活动文档中选中下一个相同词/匹配（Ctrl+D）。"""
        if not self._mc_enabled('multicursor_select_next'):
            return False
        mc = self._get_active_multicursor()
        if mc is None:
            return False
        mc.select_next_occurrence()
        return True

    def select_all_occurrences(self, action=None, parameter=None):
        """选中所有相同词/匹配（Ctrl+Shift+L）。"""
        if not self._mc_enabled('multicursor_select_all'):
            return False
        mc = self._get_active_multicursor()
        if mc is None:
            return False
        mc.select_all_occurrences()
        return True

    def add_cursor_above(self, action=None, parameter=None):
        """在当前光标所在位置上方行添加光标（默认 Alt+Shift+Up）。"""
        if not self._mc_enabled('multicursor_add_above'):
            return False
        mc = self._get_active_multicursor()
        if mc is None:
            return False
        mc.add_cursor_above()
        return True

    def add_cursor_below(self, action=None, parameter=None):
        """在当前光标所在位置下方行添加光标（默认 Alt+Shift+Down）。"""
        if not self._mc_enabled('multicursor_add_below'):
            return False
        mc = self._get_active_multicursor()
        if mc is None:
            return False
        mc.add_cursor_below()
        return True

    def clear_multi_cursor(self, action=None, parameter=None):
        """清除所有附加光标（Escape）。

        无附加光标时返回 False：裸 Escape 还有其他用途（如关闭弹窗、
        取消补全），不能无条件吞掉。

        必须过 _mc_enabled：ShortcutControllerDocument 挂在 source_view 的
        CAPTURE 相位且晚于 document_controller 的 key_controller 挂载，同相位
        按挂载逆序执行，本动作因此先于 on_keypress 看到 Escape——不门控就会
        架空「Escape clears extra cursors」子开关。

        同理，输入法组字中的 Escape 是「取消组字」：本动作跑在 on_keypress 的
        IME 闸门之前，必须自己让路，否则清掉光标的同时拼音还挂在屏幕上。
        """
        if not self._mc_enabled('multicursor_escape_clear'):
            return False
        if ime_preedit.is_composing(self.workspace.get_active_document()):
            return False
        mc = self._get_active_multicursor()
        if mc is None:
            return False
        if not (mc.has_multiple_cursors() or mc.is_column_mode()):
            return False
        mc.clear_all()
        return True

    def _multicursor_multiedit(self):
        """编辑类剪贴板操作（剪切 / 粘贴）额外要求「多点编辑」子开关开启。"""
        if not self._mc_enabled('multicursor_multiedit'):
            return None
        return self._active_multicursor()

    def _active_multicursor(self):
        """总开关开启且活动文档确有附加光标时返回 MultiCursor，否则 None。

        返回 None 即「按单光标原语义走」，调用方无需再判空。
        """
        if not self.settings.get_value('preferences', 'multicursor_enabled'):
            return None
        mc = self._get_active_multicursor()
        if mc is None or not (mc.has_multiple_cursors() or mc.is_column_mode()):
            return None
        return mc

    def _current_line_text(self, buffer):
        r'''返回光标所在整行文本；行后有换行则连同换行一起返回。

        对齐 VS Code / Sublime / JetBrains 的无选区复制语义：粘贴落在下一行。
        GtkSource.Buffer 不保存文件末尾换行，缓冲区末行本就无换行则只取行文本、
        不凭空补换行。行边界处理与 duplicate_line 一致。
        '''
        line = buffer.get_iter_at_mark(buffer.get_insert()).get_line()
        found, start = buffer.get_iter_at_line(line)
        if not found:
            return None
        end = start.copy()
        end.forward_to_line_end()
        if end.get_offset() < buffer.get_char_count():
            end.forward_char()
        return buffer.get_slice(start, end, False)

    def cut(self, action=None, parameter=None):
        document = self.workspace.get_active_document()
        if document is None:
            return

        mc = self._multicursor_multiedit()
        if mc is not None:
            text = mc.cut_selections()
            if text is None:
                return
            document.source_view.get_clipboard().set(text)
            # 一次剪切 = 一个撤销单元，与原生粘贴的 _on_buffer_paste_done 同构
            document._close_undo_group()
            return

        had_selection = document.get_selected_text() is not None
        self.copy()
        if had_selection:
            document.delete_selection()
        else:
            # 无选区：delete_line 在无选区时正好删除光标所在整行。
            self.delete_line()

    def copy(self, action=None, parameter=None):
        document = self.workspace.get_active_document()
        if document is None:
            return

        mc = self._multicursor_multiedit()
        if mc is not None:
            texts = mc.get_selection_texts()
            if texts:
                document.source_view.get_clipboard().set('\n'.join(texts))
            return

        text = document.get_selected_text()
        if text is None:
            # 无选区：复制光标所在整行（含行尾换行），对齐主流编辑器。
            text = self._current_line_text(document.source_buffer)
        if text is None:
            return
        clipboard = document.source_view.get_clipboard()
        clipboard.set(text)

    def paste(self, action=None, parameter=None):
        if self.workspace.get_active_document() == None: return

        document = self.workspace.get_active_document()
        clipboard = document.source_view.get_clipboard()
        # 文本优先：剪贴板含 text/* 时直接走 GtkTextView 原生粘贴——同步、无异步
        # 探测、不会被图片劫持，也不受图片所有者无响应影响。无文本时（如截图等纯
        # 图片）才探测纹理，命中则弹插入图片对话框。
        if self._clipboard_has_text(clipboard):
            mc = self._multicursor_multiedit()
            if mc is not None:
                # emit('paste-clipboard') 只认主 caret：多光标必须自己取回文本，
                # 再交给 handle_insert 逐光标插入（整批已是一个撤销组）。
                clipboard.read_text_async(
                    None, self._on_multicursor_paste_text, document)
                return
            document.source_view.emit('paste-clipboard')
            return
        clipboard.read_value_async(Gdk.Texture, GLib.PRIORITY_DEFAULT, None, self._paste_clipboard_read, document)

    def _on_multicursor_paste_text(self, clipboard, result, document):
        """把剪贴板文本整段插到每个光标，而不是只落主光标。"""
        try:
            text = clipboard.read_text_finish(result)
        except Exception:
            text = None
        if text is None or getattr(document, '_is_shutdown', False):
            return
        mc = getattr(document, 'multicursor', None)
        if mc is None or not (mc.has_multiple_cursors() or mc.is_column_mode()):
            # 异步读取期间附加光标被清掉（Esc / 导航键）：交回原生粘贴，
            # 至少主光标拿到文本，不要让这次 Ctrl+V 静默消失。
            document.source_view.emit('paste-clipboard')
            return
        mc.handle_insert(text)
        document._close_undo_group()

    def _clipboard_has_text(self, clipboard):
        r'''同步判定剪贴板是否含可粘贴文本表示。

        仅看格式、不读数据（Wayland 下 data-offer 的 mime 即时可得）。含图但无
        文本时返回 False，交由纹理探测决定是否弹图片对话框。任何异常一律返回
        False 回退到纹理探测路径（其失败仍会 emit paste-clipboard，不会静默丢文本）。
        '''
        try:
            formats = clipboard.get_formats()
            if formats is None:
                return False
            mime_types = formats.get_mime_types()
        except Exception:
            return False
        for mime_type in mime_types:
            if mime_type.startswith('text/') or mime_type in ('UTF8_STRING', 'STRING', 'TEXT'):
                return True
        return False

    def _paste_clipboard_read(self, clipboard, result, document):
        try:
            texture = clipboard.read_value_finish(result)
        except Exception:
            texture = None
        if texture is not None:
            # 直接粘贴图片：弹出对话框，图片来源已就绪（剪贴板）
            DialogLocator.get_dialog('insert_image').open(document, texture=texture)
        else:
            document.source_view.emit('paste-clipboard')

    def start_insert_image_dialog(self, action=None, parameter=None):
        if self.workspace.get_active_document() == None: return
        document = self.workspace.get_active_document()
        DialogLocator.get_dialog('insert_image').open(document, texture=None)

    def start_insert_table_dialog(self, action=None, parameter=None):
        document = self.workspace.get_active_document()
        if document is None or not document.is_latex_document(): return
        DialogLocator.get_dialog('insert_table').open(document)

    def start_insert_snippet_dialog(self, action=None, parameter=None):
        document = self.workspace.get_active_document()
        if document is None or not document.is_latex_document(): return
        DialogLocator.get_dialog('insert_snippet').open(document)

    def start_insert_matrix_dialog(self, action=None, parameter=None):
        document = self.workspace.get_active_document()
        if document is None or not document.is_latex_document(): return
        DialogLocator.get_dialog('insert_matrix').open(document)

    def delete_selection(self, action=None, parameter=None):
        if self.workspace.get_active_document() == None: return

        self.workspace.get_active_document().delete_selection()

    def select_all(self, action=None, parameter=None):
        if self.workspace.get_active_document() == None: return

        self.workspace.get_active_document().select_all()

    def undo(self, action=None, parameter=None):
        if self.workspace.get_active_document() == None: return

        collab = getattr(self.workspace, '_collab_session', None)
        if collab is not None and collab.handles_document(self.workspace.get_active_document()):
            collab.undo(self.workspace.get_active_document())
            return
        self.workspace.get_active_document().source_buffer.undo()

    def redo(self, action=None, parameter=None):
        if self.workspace.get_active_document() == None: return

        collab = getattr(self.workspace, '_collab_session', None)
        if collab is not None and collab.handles_document(self.workspace.get_active_document()):
            collab.redo(self.workspace.get_active_document())
            return
        self.workspace.get_active_document().source_buffer.redo()

    def zoom_in(self, action=None, parameter=''):
        # 应用级 UI 缩放（gtk-xft-dpi，Ctrl+加/减/0 与右键菜单缩放按钮共用）。
        # 编辑器字号缩放改由 Ctrl+滚轮独占（FontManager），二者正交可叠加；
        # dpi 写入与持久化（ui_zoom_level）统一在 UIZoomManager 内完成。
        UIZoomManager.zoom_in()
        self._update_zoom_indicators()
        self.update_actions()

    def zoom_out(self, action=None, parameter=''):
        UIZoomManager.zoom_out()
        self._update_zoom_indicators()
        self.update_actions()

    def reset_zoom(self, action=None, parameter=''):
        # 回到 100%：UIZoomManager 会把原始 dpi 值原样写回，不再接管系统。
        UIZoomManager.reset()
        self._update_zoom_indicators()
        self.update_actions()

    def _update_zoom_indicators(self):
        '''缩放是全局设置，所有文档共享同一倍率。刷新右键菜单的缩放按钮标签，
        以及每个已打开文档状态栏中的缩放百分比标签。'''
        zoom_label = UIZoomManager.get_zoom_percent()
        try:
            self.workspace.context_menu.popover_more.view.reset_zoom_button.set_label(zoom_label)
            self.workspace.context_menu.reset_zoom_button_pointer.set_label(zoom_label)
            self.workspace.context_menu.reset_zoom_button_keyboard.set_label(zoom_label)
        except AttributeError:
            pass
        for document in self.workspace.open_documents:
            statusbar = getattr(document, 'statusbar', None)
            if statusbar is not None:
                statusbar.update_zoom_field()

    def preview_set_zoom_level(self, action=None, parameter=None):
        if parameter is None: return
        level = parameter.unpack()
        document = self.workspace.get_preview_target_document()
        doc_preview = getattr(document, 'preview', None) if document is not None else None
        if doc_preview is not None:
            # popover 选具体百分比是手动缩放，脱离任何 fit 模式。
            doc_preview.zoom_manager.zoom_mode = 'manual'
            doc_preview.zoom_manager.set_zoom_level_auto_offset(level)
            # 同步 state，使菜单里对应级别前自动显示对钩。
            if action is not None:
                action.set_state(parameter)

    def preview_set_fit_mode(self, action=None, parameter=None):
        if parameter is None: return
        mode = parameter.unpack()
        document = self.workspace.get_preview_target_document()
        doc_preview = getattr(document, 'preview', None) if document is not None else None
        if doc_preview is None: return
        zoom_manager = doc_preview.zoom_manager
        # 仅切换缩放模式；state 由 presenter 的 _sync_zoom_action_state 依据
        # zoom_manager.zoom_mode 统一同步，保证与数值缩放的 state 互斥。
        if mode == 'width':
            zoom_manager.set_zoom_fit_to_width_auto_offset()
        elif mode == 'text-width':
            zoom_manager.set_zoom_fit_to_text_width()
        elif mode == 'height':
            zoom_manager.set_zoom_fit_to_height()

    # --- Preview context menu actions -----------------------------------------

    def _preview_shows_pdf(self):
        '''预览栏当前是否展示整篇 PDF（片段模式下 PDF 专属 action 全部禁用）。

        diff 档也算：它展示的仍是整篇文档（latexdiff 标记版），缩放、复制、
        打印、右键批注这些动作对它同样有意义。
        '''
        panel = getattr(self.main_window, 'preview_panel', None)
        presenter = getattr(panel, 'presenter', None)
        return presenter is None or presenter.get_mode() in ('pdf', 'diff')

    def toggle_preview_snippet_mode(self, action=None, parameter=None):
        '''预览栏在整篇 PDF / TikZ 片段图之间切换（模式状态归 presenter）。'''
        panel = getattr(self.main_window, 'preview_panel', None)
        presenter = getattr(panel, 'presenter', None)
        if presenter is None:
            return
        # 命令面板可在侧栏关闭时触发；只改内部模式不会让面板出现，用户会
        # 觉得命令没有响应。与 Diff 命令一致，先展开预览。若侧栏原本不可见，
        # 这次命令应明确进入 snippet，而不是把上次保留的 snippet 模式切回 PDF。
        workspace = getattr(self, 'workspace', None)
        preview_was_visible = False
        if workspace is not None:
            # workspace.show_preview 是用户偏好；从未编译文档自动收起、
            # 窄窗抽屉关闭时它仍可能为 True。以 split 的实际状态为准，
            # 否则隐藏时执行命令可能把保留的 snippet 模式切回 PDF。
            preview_split = getattr(self.main_window, 'preview_split', None)
            get_show_sidebar = getattr(preview_split, 'get_show_sidebar', None)
            if callable(get_show_sidebar):
                preview_was_visible = bool(get_show_sidebar())
            else:
                preview_was_visible = bool(
                    getattr(workspace, 'show_preview', False))
            workspace.set_show_preview(True)
        if preview_was_visible:
            presenter.toggle_mode()
        else:
            presenter.set_mode('snippet')

    # --- Diff 视图 -----------------------------------------------------------

    def _diff_presenter(self):
        panel = getattr(self.main_window, 'preview_panel', None)
        return getattr(panel, 'presenter', None)

    def toggle_diff_view(self, action=None, parameter=None):
        '''在 Diff 档与整篇 PDF 档之间切换。

        这是"关掉之后怎么再打开"的正式答案之一（另两个：工具栏常驻档位、
        命令面板）。没有基线时切过去显示空状态并给出取基线入口，不会静默
        落回 pdf。
        '''
        presenter = self._diff_presenter()
        if presenter is None:
            return
        workspace = self.workspace
        if workspace is not None:
            workspace.set_show_preview(True)
        presenter.set_mode('pdf' if presenter.get_mode() == 'diff' else 'diff')

    def toggle_preview_presentation(self, action=None, parameter=None):
        '''切换主窗口 PDF 演示，或独立 PDF 窗口自身的系统全屏。'''
        self.workspace.toggle_preview_presentation()

    def refresh_diff_view(self, action=None, parameter=None):
        presenter = self._diff_presenter()
        if presenter is not None:
            presenter.on_diff_refresh()

    def set_diff_baseline(self, action=None, parameter=None):
        presenter = self._diff_presenter()
        if presenter is not None:
            presenter.on_diff_set_baseline()

    def clear_diff_baseline(self, action=None, parameter=None):
        '''显式丢弃基线并清掉结果。

        这是唯一"丢弃这段比对历史"的入口（工具栏上不放，避免与切档位
        混淆）：之后必须重新取基线，否则 Diff 停在空状态。
        '''
        presenter = self._diff_presenter()
        if presenter is None:
            return
        preview = presenter._target_preview()
        diff_review = presenter._target_diff_review()
        if preview is not None:
            preview.end_diff_review()
        if diff_review is not None:
            diff_review.clear_baseline()
        # 临时预览依附于基线：基线一丢，presenter 的 accepted 档位也必须
        # 立刻复位，否则空状态页会挂着"Temporary view"且后续刷新因
        # DiffReview 已停用临时预览而静默不生成。
        reset = getattr(presenter, '_reset_accepted_preview_state', None)
        if callable(reset):
            reset()
        presenter._sync_diff_navigator()
        presenter._sync_diff_status()
        # 清完基线，档位里应立刻看到空状态说明（而不是停在已失效的结果）。
        if presenter.get_mode() == 'diff':
            presenter._show_diff_empty(preview)

    def _get_preview(self):
        '''Return the preview target document's preview, or None.'''
        document = self.workspace.get_preview_target_document()
        if document is None:
            return None
        return getattr(document, 'preview', None)

    def preview_rotate_cw(self, action=None, parameter=None):
        preview = self._get_preview()
        if preview is not None:
            preview.rotate(90)

    def preview_rotate_ccw(self, action=None, parameter=None):
        preview = self._get_preview()
        if preview is not None:
            preview.rotate(-90)

    def preview_toggle_recolor(self, action, parameter=None):
        preview = self._get_preview()
        if preview is None:
            return
        preview.toggle_recolor()
        action.set_state(GLib.Variant.new_boolean(preview.recolor_pdf))

    def preview_toggle_single_page(self, action, parameter=None):
        # The previews follow the setting (Preview.on_settings_changed).
        single_page = not self.settings.get_value('preferences', 'pdf_single_page')
        self.settings.set_value('preferences', 'pdf_single_page', single_page)
        action.set_state(GLib.Variant.new_boolean(single_page))

    def preview_open_link(self, action, parameter=None):
        preview = self._get_preview()
        if preview is None:
            return
        link = preview.context_menu.current_link
        if link is not None:
            preview.open_link(link)

    def preview_copy_link(self, action, parameter=None):
        preview = self._get_preview()
        if preview is None:
            return
        link = preview.context_menu.current_link
        if link is not None:
            text = link[1] if link[1] is not None else ''
            # GTK4 移除了 Gdk.Clipboard.set_text()，改用 set_content + ContentProvider。
            Gdk.Display.get_default().get_clipboard().set_content(Gdk.ContentProvider.new_for_value(text))

    def preview_copy_image(self, action, parameter=None):
        preview = self._get_preview()
        if preview is None or parameter is None:
            return
        preview.copy_page_image(parameter.get_int32())

    def preview_save_image(self, action, parameter=None):
        preview = self._get_preview()
        if preview is None or parameter is None:
            return
        preview.save_page_image(parameter.get_int32())

    def preview_search_pdf(self, action=None, parameter=None):
        preview = self._get_preview()
        if preview is None:
            return
        preview.context_menu.open_search(None)

    def preview_show_source(self, action=None, parameter=None):
        document = self.workspace.get_active_document()
        if document is not None and hasattr(document, 'view') and hasattr(document.view, 'source_view'):
            document.view.source_view.grab_focus()

    def _preview_diff_change(self):
        preview = self._get_preview()
        if preview is None or not getattr(preview, 'showing_diff_pdf', False):
            return preview, None
        change = getattr(getattr(preview, 'context_menu', None),
                         'current_diff_change', None)
        return preview, change

    def preview_diff_review_change(self, action=None, parameter=None):
        preview, change = self._preview_diff_change()
        controller = getattr(preview, 'controller', None)
        if controller is not None and change is not None:
            controller.review_diff_change(change)

    def preview_diff_accept_change(self, action=None, parameter=None):
        preview, change = self._preview_diff_change()
        controller = getattr(preview, 'controller', None)
        if controller is not None and change is not None:
            controller.accept_diff_change(change)

    def preview_diff_revert_change(self, action=None, parameter=None):
        preview, change = self._preview_diff_change()
        controller = getattr(preview, 'controller', None)
        if controller is not None and change is not None:
            controller.revert_diff_change(change)

    def preview_diff_previous_change(self, action=None, parameter=None):
        preview, change = self._preview_diff_change()
        if preview is None or not getattr(preview, 'showing_diff_pdf', False):
            return
        if change is not None and change.get('n') is not None:
            preview.sync_diff_change_from_click(change.get('n'))
        preview.step_diff_change(-1)

    def preview_diff_next_change(self, action=None, parameter=None):
        preview, change = self._preview_diff_change()
        if preview is None or not getattr(preview, 'showing_diff_pdf', False):
            return
        if change is not None and change.get('n') is not None:
            preview.sync_diff_change_from_click(change.get('n'))
        preview.step_diff_change(1)

    def preview_diff_show_current(self, action=None, parameter=None):
        presenter = self._diff_presenter()
        if presenter is not None and presenter.get_mode() == 'diff':
            presenter.set_mode('pdf')

    def preview_zoom_in(self, action=None, parameter=None):
        preview = self._get_preview()
        if preview is not None:
            preview.zoom_manager.zoom_in()

    def preview_zoom_out(self, action=None, parameter=None):
        preview = self._get_preview()
        if preview is not None:
            preview.zoom_manager.zoom_out()

    def preview_print_pdf(self, action=None, parameter=None):
        preview = self._get_preview()
        if preview is not None:
            preview.print_pdf()

    def preview_open_external_viewer(self, action=None, parameter=None):
        '''在系统默认 PDF 查看器里打开当前预览的 PDF。'''
        preview = self._get_preview()
        if preview is None or preview.poppler_document is None:
            return
        pdf_filename = preview.pdf_filename
        if pdf_filename is not None and os.path.isfile(pdf_filename):
            # 走 uri_launcher：沙盒里 Gio.AppInfo 看不到宿主的 PDF 处理器。
            uri_launcher.open_uri(GLib.filename_to_uri(pdf_filename),
                                  self.main_window)

    def show_preferences_dialog(self, action=None, parameter=''):
        DialogLocator.get_dialog('preferences').run()

    def show_document_properties(self, action=None, parameter=''):
        if self.workspace.get_active_document() == None: return
        document = self.workspace.get_active_document()
        DialogLocator.get_dialog('document_properties').run(document)

    def convert_line_ending_lf(self, action=None, parameter=''):
        self._convert_active_line_ending('\n')

    def convert_line_ending_crlf(self, action=None, parameter=''):
        self._convert_active_line_ending('\r\n')

    def _convert_active_line_ending(self, ending):
        '''命令面板入口：把当前文档的行尾就地统一成 ending。

        判定与展示都在 Document 侧（set_line_ending / _line_ending_counts），
        文档属性对话框走同一个方法，两条入口不会各写一套脏标记逻辑。
        '''
        document = self.workspace.get_active_document()
        if document is None:
            return
        document.set_line_ending(ending)

    def show_shortcuts_dialog(self, action=None, parameter=''):
        DialogLocator.get_dialog('keyboard_shortcuts').run()

    def show_about_dialog(self, action=None, parameter=''):
        DialogLocator.get_dialog('about').run()

    def check_for_updates(self, action=None, parameter=None):
        checker = ServiceLocator.get_update_checker()
        if checker is not None:
            checker.check(manual=True)

    TYPST_HELP_PAGE = 'typst_neosetzer.html'

    def show_help(self, action=None, parameter=None):
        '''按当前文档类型打开对应帮助；同一主题内保留当前阅读页。'''
        active = self.workspace.get_active_document()
        is_typst = active is not None and active.is_typst_document()
        if not self.workspace.is_help_window_open():
            self.workspace.open_help_window(
                self.TYPST_HELP_PAGE if is_typst else None)
            return
        current_uri = getattr(self.workspace.help_panel, 'current_uri', '')
        on_typst_guide = current_uri.endswith('/' + self.TYPST_HELP_PAGE)
        if is_typst and not on_typst_guide:
            self.workspace.open_help_window(self.TYPST_HELP_PAGE)
        elif active is not None and active.is_latex_document() and on_typst_guide:
            self.workspace.open_help_window('latex2e_0.html')
        else:
            self.workspace.open_help_window()

    def show_typst_help(self, action=None, parameter=None):
        self.workspace.open_help_window(self.TYPST_HELP_PAGE)

    def show_collab_discuss(self, action=None, parameter=None):
        self.workspace.open_collab_discuss_window('comments')

    def share_project(self, action=None, parameter=None):
        active = self.workspace.get_active_document()
        if active is None or not active.get_filename():
            return
        self.workspace.open_collab_share_dialog()

    def set_root_document(self, action=None, parameter=None):
        PopoverManager.get_popover('document_switcher').open_root_selection()

    def unset_root_document(self, action=None, parameter=None):
        self.workspace.unset_explicit_root_document()

    def show_command_help(self, action=None, parameter=None):
        '''Shift+F1：在光标处速查当前 LaTeX 命令。

        与 show_help 的区别是「不离开编辑器」：不打开窗口、不打乱预览，
        只弹一个 popover；再按一次收起（这是瞬态速查，不是资料窗口，
        开关语义成立）。无命令命中时给一条 toast，而不是弹一个空框。
        '''
        if self._command_peek is None:
            self._command_peek = command_peek.CommandPeek(self.workspace)
        self._command_peek.toggle()

    def show_context_menu(self, action=None, parameter=''):
        '''F8 次级菜单：在打开/关闭之间切换。

        F8 现在是 application accel，焦点可能在侧栏、预览等任意位置，
        PopoverMenu 自己的按键控制器不保证收到第二次按键，所以在动作层
        做 toggle。欢迎页没有活动文档时不弹空菜单。'''
        if self.workspace.get_active_document() is None:
            return
        self.workspace.context_menu.toggle_more_popover()


    # --- Label context menu actions ------------------------------------------

    def jump_to_definition(self, action=None, parameter=None):
        r'''Jump to the \label{...} definition for the given label name.'''
        if parameter is None:
            return
        label = parameter.get_string()
        document = self.workspace.get_active_document()
        if document is None or not document.is_latex_document():
            return
        # Search for \label{label} in the document
        import re
        pattern = r'\\label\{' + re.escape(label) + r'\}'
        text = document.get_all_text()
        match = re.search(pattern, text)
        if match:
            offset = match.start()
            line = document.source_buffer.get_iter_at_offset(offset).get_line()
            document.reveal_line(line, mode='context', grab_focus=True)
        else:
            # Check included documents
            workspace = self.workspace
            for doc in workspace.open_documents:
                if doc is document:
                    continue
                if not doc.is_latex_document():
                    continue
                text = doc.get_all_text()
                match = re.search(pattern, text)
                if match:
                    workspace.set_active_document(doc)
                    offset = match.start()
                    line = doc.source_buffer.get_iter_at_offset(offset).get_line()
                    doc.reveal_line(line, mode='context', grab_focus=True)
                    return

            # 目标 \label 位于尚未打开的 include 文件：用 LaTeXDB 的磁盘索引
            # 找到所属文件并打开，而不是静默无反应。
            from setzer.app.latex_db import LaTeXDB
            for filename, file_dict in list(LaTeXDB.files.items()):
                if label not in (file_dict.get('labels') or ()):
                    continue
                doc = workspace.open_document_by_filename(filename)
                if doc is None or not doc.is_latex_document():
                    return
                text = doc.get_all_text()
                match = re.search(pattern, text)
                if match:
                    offset = match.start()
                    line = doc.source_buffer.get_iter_at_offset(offset).get_line()
                    doc.reveal_line(line, mode='context', grab_focus=True)
                return

    def copy_ref_label(self, action=None, parameter=None):
        r'''Copy \ref{label} to clipboard.'''
        if parameter is None:
            return
        label = parameter.get_string()
        clipboard = Gdk.Display.get_default().get_clipboard()
        clipboard.set('\\ref{' + label + '}')

    def copy_pageref_label(self, action=None, parameter=None):
        r'''Copy \pageref{label} to clipboard.'''
        if parameter is None:
            return
        label = parameter.get_string()
        clipboard = Gdk.Display.get_default().get_clipboard()
        clipboard.set('\\pageref{' + label + '}')

    def copy_autoref_label(self, action=None, parameter=None):
        '''Copy \autoref{label} to clipboard.'''
        if parameter is None:
            return
        label = parameter.get_string()
        clipboard = Gdk.Display.get_default().get_clipboard()
        clipboard.set('\\autoref{' + label + '}')

    def find_all_refs(self, action=None, parameter=None):
        r'''列出某个 label 在整个工程里的全部引用。

        旧实现把搜索词设成字面量 \ref{label}，既漏掉 \eqref/\cref/多键引用等
        写法，又只在当前文档内搜索。改为复用项目搜索对话框的正则搜索：
        结果带「文件:行:列」，覆盖根文档可达的全部文本文件。
        '''
        if parameter is None:
            return
        label = parameter.get_string()
        document = self.workspace.get_active_document()
        if document is None:
            return
        if document.get_filename() is not None:
            import re as re_module
            pattern = (
                r'\\(?:ref|eqref|pageref|autoref|Autoref|cref|Cref|vref|Vref|'
                r'nameref|cpageref|Cpageref)\*?(?:\[[^\]\n]*\])?\{[^{}\n]*'
                + re_module.escape(label) + r'[^{}\n]*\}')
            DialogLocator.get_dialog('project_search_replace').present(
                document, initial_query=pattern, regex=True)
            return
        # 未保存文档没有工程目录：退回单文档搜索栏。
        search = document.search
        # 不要用编辑器选区填充搜索词：紧接着就要把查询写成 \ref{label}。
        search.set_mode_search(seed_from_selection=False, apply_auto_scope=False)
        # set_text 已经触发 entry 的 changed 信号（on_search_entry_changed），
        # 不要再手动调一次，否则大文档会白跑两遍搜索。
        search.view.entry.set_text('\\ref{' + label + '}')

    def _phitex_session_for_document(self, document):
        '''活跃文档的 PhiTeX 常驻 session；非 live 构建返回 None。'''
        build_system = getattr(document, 'build_system', None)
        if build_system is None or not build_system.is_phitex_live_build():
            return None
        return getattr(build_system, '_get_phitex_session', lambda: None)()

    def show_label_in_pdf(self, action=None, parameter=None):
        r'''把 \label{...} 指向的内容在预览里定位并闪一下（`session where`）。

        label 的排版位置只有编译器知道（synctex 对 label 这个无输出命令
        给的是周围段落盒），watch 的 where 直查自己的构建数据，精确到
        标签真正标注的对象（图/表/公式/章节）。后台线程跑子进程，idle 回
        主线程让预览滚动 + 闪烁；预览不在则静默（这是定位辅助，不弹错）。
        '''
        if parameter is None:
            return
        label = parameter.get_string()
        document = self.workspace.get_active_document()
        if document is None:
            return
        session = self._phitex_session_for_document(document)
        if session is None:
            return
        preview = getattr(document, 'preview', None)

        def _run():
            payload = session.where_label(label)
            if payload is None:
                GLib.idle_add(toast.show, _('Could not find “{}” in the PDF')
                              .format(label), 3)
                return
            rectangle = viewer_protocol.where_to_rectangle(payload)
            if rectangle is None:
                return
            GLib.idle_add(_flash, rectangle)

        def _flash(rectangle):
            if preview is None:
                return False
            # set_synctex_rectangles 就是正向同步的落点语义：滚到矩形并高亮
            # 闪一下——这是用户显式发起的"带我去看看"，跳页是预期行为。
            preview.set_synctex_rectangles([rectangle])
            return False

        import threading
        threading.Thread(target=_run, daemon=True).start()

    def copy_label_png(self, action=None, parameter=None):
        r'''把 \label{...} 指向的内容（图/表/公式）裁成 PNG 放进剪贴板。

        走 `session png --label`（字形边界自动收边，比按盒硬裁好看），落
        临时文件后由主线程读成贴图进剪贴板——图可以直接粘进幻灯片/聊天。
        失败只 toast，不打断。
        '''
        if parameter is None:
            return
        label = parameter.get_string()
        document = self.workspace.get_active_document()
        if document is None:
            return
        session = self._phitex_session_for_document(document)
        if session is None:
            return

        def _run():
            from setzer.helpers import phitex_compare
            path = os.path.join(phitex_compare.exchange_temp_dir(),
                                'neosetzer-label-{}.png'.format(
                                    abs(hash(label)) % (10 ** 8)))
            returncode, _stdout = session.png_label(label, path)
            GLib.idle_add(_set_clipboard, path, label)

        def _set_clipboard(path, label):
            if not os.path.isfile(path):
                toast.show(_('Could not render “{}” as an image').format(label), 3)
                return False
            try:
                texture = Gdk.Texture.new_from_filename(path)
                clipboard = Gdk.Display.get_default().get_clipboard()
                clipboard.set_content(Gdk.ContentProvider.new_for_value(texture))
                toast.show(_('“{}” copied as an image').format(label), 2)
            except Exception:
                toast.show(_('Could not copy “{}” as an image').format(label), 3)
            return False

        import threading
        threading.Thread(target=_run, daemon=True).start()
    def fold_all(self, action=None, parameter=None):
        document = self.workspace.get_active_document()
        if document is None:
            return
        buffer = document.source_buffer
        buffer.begin_user_action()
        document.code_folding.fold_all()
        buffer.end_user_action()

    def unfold_all(self, action=None, parameter=None):
        document = self.workspace.get_active_document()
        if document is None:
            return
        buffer = document.source_buffer
        buffer.begin_user_action()
        document.code_folding.unfold_all()
        buffer.end_user_action()
