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
# along with <http://www.gnu.org/licenses/>

'''窗口级快捷键的 application accelerator 注册（set_accels_for_action）。

此前这些键注册在挂到主窗口的 Gtk.ShortcutController（CAPTURE 相位）上，
有三个长期问题，迁移一并解决：

1. 菜单项右侧的快捷键提示要靠每处手写 accel 字面量（汉堡菜单 13 处、
   上下文菜单 13 处），用户在偏好页改键后提示立即漂移；
2. popover 打开时 Shortcuts 会摘掉整个控制器（引用计数逻辑），导致
   弹出菜单里全局快捷键全部失效（issue 4.5）；
3. 偏好页冲突检测若只遍历主 settings 项，会看不到 F3 这类别名，改绑可覆盖
   它们而不报冲突。现在主绑定与别名都通过统一的绑定迭代器参与检测。

迁移的关键约束（均经实测验证，勿凭直觉改动）：

- application accel 在焦点控件的控制器**之前**处理：把剪贴板类键
  （cut/copy/paste/undo/redo/select_all）迁过来会抢走对话框与输入框的
  Ctrl+C/Ctrl+A（实测 app accel 命中时 Entry 的内建选区操作不触发）。
  这类键必须留在 source_view 上的 document 层控制器里，故不在下方映射表。
- application accel 不会逃进独立顶层窗口：偏好页/快捷键页是 Adw.Dialog
  （独立 toplevel），其中按键不会触发主窗口的 win.* 加速器（实测为 0），
  快捷键捕获不受干扰。
- 同一个键只能映射到一个 action（后注册者覆盖），因此改绑冲突必须由
  偏好页拦下——find_conflicting_action 扫描主绑定与全部别名，并定位到
  需要清空的那一个绑定 ID。
'''

import gi
gi.require_version('Gtk', '4.0')
from gi.repository import Gtk, Gio

from setzer.workspace import document_capabilities
from setzer.helpers.accelerators import (
    ACTION_ALIASES, alias_owner_action, alias_setting_key,
    normalize_accelerator)

from setzer.app.service_locator import ServiceLocator
from setzer.helpers import animation_prefs
from setzer.keyboard_shortcuts.shortcut_controller import ShortcutController
from setzer.popovers.popover_manager import PopoverManager


# settings 键 -> 窗口动作（'win.<name>'）。只收录迁移到 application accel 的
# 键；未收录的键（剪贴板/行操作/书签/多光标等）仍由 document、LaTeX 层
# 控制器处理，其绑定值在 settings 字典里，冲突检测直接读 settings。
#
# 多光标五个键（select_next_occurrence / select_all_occurrences /
# add_cursor_above / add_cursor_below / clear_multi_cursor）一律不收录：
# application accel 在焦点控件的控制器**之前**处理，收进来会让 Ctrl+Shift+L
# 在焦点位于查找栏、侧栏、PDF 预览时也去改活动文档的选区，与同样只挂在
# document 层的 Ctrl+D 行为不一致。document 层注册见
# shortcut_controller_document.py。
SETTINGS_KEY_TO_ACTION = {
    'new_document': 'win.new-latex-document',
    'open_document': 'win.open-document-dialog',
    'save': 'win.save',
    'save_as': 'win.save-as',
    'print': 'win.print',
    'close_document': 'win.close-active-document',
    'reopen_last_closed_document': 'win.reopen-last-closed-document',
    'quit': 'win.quit',
    'show_shortcuts': 'win.show-shortcuts-dialog',
    'show_open_docs': 'win.show-open-docs',
    'switch_document': 'win.switch-document',
    'switch_document_reverse': 'win.switch-document-reverse',
    'show_document_chooser': 'win.show-document-chooser',
    'zoom_in': 'win.zoom-in',
    'zoom_out': 'win.zoom-out',
    'reset_zoom': 'win.reset-zoom',
    'find': 'win.start-search',
    'find_and_replace': 'win.start-search-and-replace',
    'find_next': 'win.find-next',
    'find_previous': 'win.find-previous',
    'help': 'win.show-help',
    'command_help': 'win.command-help',
    'sidebar_left': 'win.toggle-left-sidebar',
    'sidebar_right': 'win.toggle-right-sidebar',
    'document_structure': 'win.show-document-structure',
    'symbols': 'win.show-symbols',
    # Git 面板刷新：默认未绑定（空字符串），用户在偏好设置里自行绑定。
    'git_refresh': 'win.git-refresh',
    'save_and_build': 'win.save-and-build',
    'build': 'win.build',
    'view_pdf': 'win.view-pdf',
    'forward_sync': 'win.forward-sync',
    'build_log': 'win.toggle-build-log',
    'preview': 'win.toggle-preview',
    'preview_presentation': 'win.toggle-preview-presentation',
    'diff_view': 'win.toggle-diff-view',
    'command_palette': 'win.show-command-palette',
    'hamburger_menu': 'win.show-hamburger-menu',
    'context_menu': 'win.show-context-menu',
    'fullscreen': 'win.toggle-fullscreen',
    'show_preferences_dialog': 'win.show-preferences-dialog',
    'show_about_dialog': 'win.show-about-dialog',
    'insert_table_dialog': 'win.insert-table-dialog',
    'insert_matrix_dialog': 'win.insert-matrix-dialog',
    'insert_snippet_dialog': 'win.insert-snippet-dialog',
    'close_all_documents': 'win.close-all-documents',
    'restore_session': 'win.restore-session',
    'pin_tab': 'win.pin-tab',
    'go_to_line': 'win.go-to-line',
    'ai_add_annotation': 'win.ai-add-annotation',
    'ai_send_selection': 'win.ai-send-selection',
}

# ACTION_ALIASES and alias_setting_key are imported above for compatibility
# with existing registry/tests.  The single source of truth lives in
# helpers.accelerators so settings can validate hidden IDs without GTK.
ACTION_ALIAS_BINDINGS = {
    alias_setting_key(detailed_action, accelerator): (settings_key, accelerator)
    for settings_key, detailed_action in SETTINGS_KEY_TO_ACTION.items()
    for accelerator in ACTION_ALIASES.get(detailed_action, ())
}
ACTION_ALIAS_OWNERS = {
    binding_id: alias_owner_action(binding_id, SETTINGS_KEY_TO_ACTION)
    for binding_id in ACTION_ALIAS_BINDINGS
}


def iter_shortcut_bindings(shortcuts):
    '''Yield ``(binding_id, owner_action, accelerator)`` for every binding.

    A present-but-empty alias entry means the user removed it through conflict
    reassignment.  Only an absent key falls back to its historical default.
    '''
    yielded = set()
    for binding_id, accelerator in shortcuts.items():
        owner = ACTION_ALIAS_OWNERS.get(binding_id, binding_id)
        yielded.add(binding_id)
        yield binding_id, owner, accelerator
    for binding_id, (owner, accelerator) in ACTION_ALIAS_BINDINGS.items():
        if binding_id not in yielded:
            yield binding_id, owner, accelerator


def action_uses_accelerator(settings_key, accelerator, shortcuts):
    '''Whether an action's primary binding or one of its aliases uses a key.'''
    target = normalize_accelerator(accelerator)
    owner = ACTION_ALIAS_OWNERS.get(settings_key, settings_key)
    return any(
        action_owner == owner and normalize_accelerator(value) == target
        for _binding_id, action_owner, value in iter_shortcut_bindings(shortcuts)
    )


def action_accelerators(settings_key, shortcuts):
    '''Return unique active primary and alias accelerators for one action.'''
    accels = []
    seen = set()
    for _binding_id, owner, accelerator in iter_shortcut_bindings(shortcuts):
        if owner != settings_key or not accelerator:
            continue
        normalized = normalize_accelerator(accelerator)
        if normalized in seen:
            continue
        seen.add(normalized)
        accels.append(accelerator)
    return accels


def is_fixed_shortcut_enabled(shortcuts, accelerator):
    '''Whether a read-only fixed/alias row still has its default binding.'''
    target = normalize_accelerator(accelerator)
    for binding_id, (_owner, alias) in ACTION_ALIAS_BINDINGS.items():
        if normalize_accelerator(alias) != target:
            continue
        current = shortcuts.get(binding_id, alias)
        return normalize_accelerator(current) == target
    return True

# 说明：AI 总开关（preferences/ai_fix_enabled）**不参与** accel 注册。
#
# 早期实现是「关闭时把 win.ai-add-annotation / win.ai-send-selection 的 accel 显式
# 设空，重新开启时按 settings 恢复」，目的是让关闭 AI 后那两个组合键不再被应用
# 吃掉。实测这条路径的代价高得离谱：对已注册的动作再 set_accels_for_action 一次，
# 哪怕只是把同一条 accel 重写成另一种修饰键顺序，GTK 也要在主线程重建窗口的整
# 套快捷键分派——本机（16000+ 控件、示例文档、偏好设置对话框打开）实测 2.0 秒，
# 表现就是「拨一下 AI 开关，界面僵住两秒」。而且这笔开销与改几条无关，只要一次
# 真实变更就付一次，去重也降不下来（只改 2 条和改 48 条一样是 2 秒）。
#
# 权衡后改为：两条 AI accel 始终注册，关闭 AI 时靠动作本身的 enabled 状态挡住
# 行为。副作用仅是关闭期间这两个组合键仍被应用消费（与 app 内其它「动作被禁用但
# accel 仍在」的键一致，例如未打开文档时的 Ctrl+S）。这样开关切换不再触碰 accel
# 表，GTK 侧零重建。

# 不属于任何 settings 键的固定加速器。当前为空：win.go-to-line 的 Ctrl+L 已提升
# 为可配置键（见 SETTINGS_KEY_TO_ACTION）。保留本表与读取它的兜底分支
# （shortcut_tooltips.get_detailed_action_label、reserved_shortcuts），未来出现
# 「有 application accel 但不进偏好页」的键时不必再补一遍链路。
FIXED_ACCELS = {}

# 只读展示的键位：默认别名、文档层硬编码的 Ctrl+Y，以及 GtkSourceView /
# Git 提交框 / 章节导航这类按焦点语境生效的内建键。别名没有独立编辑行，但
# 在冲突 Reassign 后会被移除并从本表的展示中过滤；其余内建键不可改绑。
# 偏好页与快捷键窗口共用本表，让用户看到当前仍有效的固定键与别名。
# 只收真正需要告知的条目：Ctrl+C 复制、PgUp/PgDn/Space/Home/End 翻页、Esc 关闭
# 这类系统通用惯例不列，它们只会把页面稀释成键盘说明书。
# 标题与副标题存英文原文，展示处用字面量 _() 映射翻译（xgettext 只提取字面量）。
FIXED_SHORTCUTS = (
    ('F3', 'Find next match', 'Extra alias until reassigned'),
    ('<Shift>F3', 'Find previous match', 'Extra alias until reassigned'),
    ('<Control>equal', 'Zoom in', 'Extra alias, the unshifted key on US layouts'),
    ('<Control>KP_Add', 'Zoom in', 'Extra alias, keypad plus'),
    ('<Control>KP_Subtract', 'Zoom out', 'Extra alias, keypad minus'),
    ('<Control>y', 'Redo', 'Extra alias, always bound'),
    ('<Control>Return', 'Commit', 'Commit message'),
    ('<Control>KP_Enter', 'Commit', 'Commit message'),
    ('Insert', 'Toggle insert / overwrite', 'Built into the source view'),
    ('<Alt>Up', 'Previous section', 'Only while the editor is not focused'),
    ('<Alt>Down', 'Next section', 'Only while the editor is not focused'),
)


class ShortcutAccels(object):

    def __init__(self):
        self.main_window = ServiceLocator.get_main_window()
        self.workspace = ServiceLocator.get_workspace()
        self.settings = ServiceLocator.get_settings()
        self.app = self.main_window.app

        self._create_shortcut_actions()
        self.load_shortcuts()
        # 改键/重置/导入最终都落到 settings.set_value('keyboard_shortcuts', …)，
        # 这里统一监听并整体重注册，页面侧无需（也不应）各自驱动更新。
        self.settings.connect('settings_changed', self.on_settings_changed)

    def _create_shortcut_actions(self):
        '''注册仅服务于快捷键、菜单没有入口的窗口动作。

        其余键复用 Actions 已注册的动作（win.save、win.find-next 等），
        与菜单项、命令面板共用同一实现。'''
        callbacks = {
            # show-open-docs is registered by Actions so the command palette
            # can execute it too. Keep the legacy alias for old shortcuts.
            'show-document-chooser': self.show_document_chooser,
            'switch-document': self.switch_document,
            'switch-document-reverse': self.switch_document_reverse,
            'toggle-build-log': self.toggle_build_log,
            'toggle-preview': self.toggle_preview,
            'show-document-structure': self.show_document_structure,
            'show-symbols': self.show_symbols,
            'toggle-left-sidebar': self.toggle_left_sidebar,
            'toggle-right-sidebar': self.toggle_right_sidebar,
            'show-hamburger-menu': self.show_hamburger_menu,
        }
        for name, callback in callbacks.items():
            if self.main_window.lookup_action(name) is not None:
                continue
            action = Gio.SimpleAction.new(name, None)
            action.connect('activate', callback)
            self.main_window.add_action(action)
        # 这些动作不进 Actions 的动作字典，Actions 的启用状态同步只能按名字
        # 在窗口上查（见 Actions._update_actions_now）。Actions 初始化早于本
        # 类，首轮同步时它们还不存在，这里补一次，避免欢迎页等场景残留默认
        # 的「可用」状态。
        self.workspace.actions.update_actions()

    def load_shortcuts(self):
        '''把 settings 里的全部窗口级键（含别名）注册为 application accel。

        空键（如 show_about_dialog 默认未绑定）会清空该动作的 accel 数组，
        表示「未分配」。

        写入前与上一次已注册的值比对，只提交真正变化的动作：GTK 每收到一次
        accel 变更，就要在主线程里重建窗口的快捷键分派（实测一次约 2 秒，见
        文件里关于「AI 总开关不参与 accel 注册」的说明）。而 load_shortcuts 是一次全量
        重注册，任何一次设置变更都会把几十项原样重发一遍。
        '''
        shortcuts = self.settings.get_value('keyboard_shortcuts', None)
        if shortcuts is None:
            shortcuts = self.settings.defaults['keyboard_shortcuts']

        applied = getattr(self, '_applied_accels', None)
        if applied is None:
            applied = self._applied_accels = {}

        def register(detailed_action, accels):
            if applied.get(detailed_action) == accels:
                return
            applied[detailed_action] = accels
            self.app.set_accels_for_action(detailed_action, accels)

        for settings_key, detailed_action in SETTINGS_KEY_TO_ACTION.items():
            accels = action_accelerators(settings_key, shortcuts)
            register(detailed_action, accels)

        for detailed_action, accels in FIXED_ACCELS.items():
            if detailed_action in SETTINGS_KEY_TO_ACTION.values():
                continue
            register(detailed_action, list(accels))

    def on_settings_changed(self, settings, parameter):
        section, item, _value = parameter
        if section == 'keyboard_shortcuts':
            self.load_shortcuts()
        elif section == 'preferences' and item is None:
            # None = 整表重置（导入设置 / Reset all preferences）。
            # ai_fix_enabled 不在此列：AI 总开关不影响 accel 注册，见文件里
            # 「AI 总开关不参与 accel 注册」的说明——以前这里会触发全量重注册，正是
            # 「拨一下 AI 开关卡两秒」的来源。
            self.load_shortcuts()

    # ---- 仅快捷键使用的动作回调（迁自 ShortcutControllerApp） ----

    def show_document_chooser(self, action, parameter):
        # Recent documents are useful on the welcome page too. The old
        # headerbar-centered button is insensitive there, but the switcher
        # itself does not require an open document.
        PopoverManager.get_popover('document_switcher').open()

    def switch_document(self, action, parameter):
        self.workspace.switch_document_mru(1)

    def switch_document_reverse(self, action, parameter):
        self.workspace.switch_document_mru(-1)

    def toggle_build_log(self, action, parameter):
        self.workspace.set_show_build_log(not self.workspace.get_show_build_log())

    def toggle_preview(self, action, parameter):
        toggle = self.main_window.headerbar.preview_toggle
        toggle.set_active(not toggle.get_active())

    def show_document_structure(self, action, parameter):
        if not document_capabilities.can_show_document_structure(
                self.workspace.get_active_document()):
            return
        split = self.main_window.sidebar_split
        if split.get_collapsed():
            # 窄窗抽屉的按钮不保留按下态（恒为未按下），不能像宽窗那样用
            # toggle 状态推断开关；按抽屉真实可见性 + 当前页操作。
            if (split.get_show_sidebar()
                    and self.workspace.show_document_structure):
                self.workspace.set_show_sidebar(False)
            else:
                self.workspace.set_show_symbols_or_document_structure(False, True)
                animation_prefs.set_show_sidebar(split, True)
            return
        toggle = self.main_window.headerbar.sidebar_toggle
        if not toggle.get_active():
            toggle.set_active(True)
            self.workspace.set_show_symbols_or_document_structure(False, True)
        elif self.workspace.show_document_structure:
            toggle.set_active(False)
        else:
            self.workspace.set_show_symbols_or_document_structure(False, True)

    def show_symbols(self, action, parameter):
        if not document_capabilities.can_show_symbols(
                self.workspace.get_active_document()):
            return
        split = self.main_window.sidebar_split
        if split.get_collapsed():
            if split.get_show_sidebar() and self.workspace.show_symbols:
                self.workspace.set_show_sidebar(False)
            else:
                self.workspace.set_show_symbols_or_document_structure(True, False)
                animation_prefs.set_show_sidebar(split, True)
            return
        toggle = self.main_window.headerbar.sidebar_toggle
        if not toggle.get_active():
            toggle.set_active(True)
            self.workspace.set_show_symbols_or_document_structure(True, False)
        elif self.workspace.show_symbols:
            toggle.set_active(False)
        else:
            self.workspace.set_show_symbols_or_document_structure(True, False)

    def toggle_left_sidebar(self, action, parameter):
        '''F9：左侧栏整体开关（与 headerbar 左侧按钮同一路径）。'''
        if not document_capabilities.can_toggle_left_sidebar(
                self.workspace.get_active_document()):
            return
        toggle = self.main_window.headerbar.sidebar_toggle
        toggle.set_active(not toggle.get_active())

    def toggle_right_sidebar(self, action, parameter):
        '''Shift+F9：右侧栏（PDF 预览）整体开关。

        必须翻转 headerbar 的 toggle，走 workspace_controller 的统一开关
        路径；不要直接改 show_preview。
        '''
        if not document_capabilities.can_show_preview(
                self.workspace.get_root_or_active_buildable_document()):
            return
        toggle = self.main_window.headerbar.preview_toggle
        toggle.set_active(not toggle.get_active())

    def show_hamburger_menu(self, action, parameter):
        self.main_window.headerbar.menu_button.popup()


class SectionNavigationController(ShortcutController):
    '''章节导航：Alt+Up / Alt+Down 跳到上/下一段。

    这两个键不迁 application accel：在源码视图里 Alt+Up/Down 语义是移动行
    （可配置，由 document 层控制器处理），本控制器必须在编辑态返回 False
    把事件放行给它——application accel 无法「放行」，抢先命中会架空用户
    的移动行改绑。'''

    def __init__(self):
        ShortcutController.__init__(self)

        self.workspace = ServiceLocator.get_workspace()

        self.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)

        self.create_and_add_shortcut('<Alt>Up', self.shortcut_prev_section)
        self.create_and_add_shortcut('<Alt>Down', self.shortcut_next_section)

    def shortcut_prev_section(self):
        if self._is_editing():
            return False
        self._navigate_section(-1)
        return True

    def shortcut_next_section(self):
        if self._is_editing():
            return False
        self._navigate_section(1)
        return True

    def _is_editing(self):
        document = self.workspace.get_active_document()
        if document is None:
            return False
        return document.source_view.has_focus()

    def _navigate_section(self, direction):
        sidebar = getattr(self.workspace, 'sidebar', None)
        if sidebar is None:
            return
        if getattr(self.workspace, 'show_symbols', False):
            page = sidebar.symbols_page
        else:
            page = sidebar.document_structure_page
        if direction < 0:
            page.scroll_prev_section()
        else:
            page.scroll_next_section()
