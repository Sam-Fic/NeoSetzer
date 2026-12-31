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
from gi.repository import GLib

from setzer.helpers import animation_prefs
import setzer.dialogs.preferences.preferences_viewgtk as view
import setzer.dialogs.preferences.pages.page_build_system as page_build_system
import setzer.dialogs.preferences.pages.page_editor as page_editor
import setzer.dialogs.preferences.pages.page_appearance as page_appearance
import setzer.dialogs.preferences.pages.page_shortcuts as page_shortcuts
import setzer.dialogs.preferences.pages.page_snippets as page_snippets
from setzer.app.service_locator import ServiceLocator


class PreferencesDialog(object):

    def __init__(self, main_window):
        self.main_window = main_window
        self.settings = ServiceLocator.get_settings()
        # 持有视图，按需 present（与 BuildLog 面板常驻复用同一思路）。原每次 run() 都
        # 重建 view + 5 个 page 的完整 Adw 控件树（样式匹配/a11y 注册开销大）
        # 并重连所有信号、重新 spawn 解释器检测线程。Adw.PreferencesDialog
        # (AdwDialog) 支持关闭后重复 present，故首次构造后复用，setup() 仅在
        # 首次打开与“设置被整体改写”后执行。
        #
        # 缓存视图的代价是控件值不会自动跟随设置：
        # - 导入设置 / “Reset all preferences”会绕过各页控件直接替换 preferences，
        #   这类整表变更由 invalidate() 标记，下次在关闭状态下打开时整页重建；
        # - 主题选择器、预览工具栏、AI 批注的“信任目录”等入口可在对话框关闭期间
        #   改写单个偏好，打开时由对应页 refresh_external_state() 回填。
        # 宽度滑杆已通过 settings_changed 实时同步，无需在此处理。
        self.view = None
        self._is_open = False
        self._needs_rebuild = False
        self._editor_prewarm_timeout_id = None

    def run(self, page_name=None):
        '''打开设置对话框；page_name 可选，用于从别处直接跳到某一页。'''
        if self.view is None:
            self.setup()
        elif self._needs_rebuild:
            # 已打开时无法换掉正在展示的对话框：保留标记，关闭后下次再建。
            if not self._is_open:
                self._teardown_view()
                self.setup()
                self._needs_rebuild = False
        else:
            self.page_appearance.refresh_external_state()
            self.page_editor.refresh_external_state()
            # Typst 工具可能在两次打开之间被安装/删除，重新探测。
            self.page_build_system.refresh_typst_from_settings()
        opening = not self._is_open
        # 关闭时若停留在某个二级页，重新打开应回到主页面。pop 不带动画，
        # 因为对话框此刻尚未 present。已打开时再次 run 不打断当前二级页。
        if opening:
            while self.view.pop_subpage():
                pass
            # 记录对话框滑入动画时间窗：期间异步探测结果（TeXWerk、解释器、
            # Typst）先不回填，避免在动画中改可见页布局导致掉帧。
            if animation_prefs.animations_enabled():
                animation_prefs.note_dialog_animation()
        self.view.present(self.main_window)
        self._is_open = True
        if opening:
            # 打开动画结束后在低优先级空闲期预构建 Editor 页内容，避免用户
            # 首次切到该页时在页面切换过渡中同步构建造成卡顿。
            self._schedule_editor_prewarm()
        if page_name is not None:
            self.reveal_page(page_name)

    # 外部入口（如 TikZ 预览空状态的「去开启」）要落到的页。键是稳定的
    # 语义名，不依赖 Adw 的页索引：页面顺序是界面布局，不是接口。
    _PAGE_ATTRS = {
        'appearance': 'page_appearance',
        'editor': 'page_editor',
        'build_system': 'page_build_system',
        'shortcuts': 'page_shortcuts',
    }

    def reveal_page(self, page_name):
        '''把设置对话框滚到指定页；名字不认识就停在主页，不抛异常。'''
        attr = self._PAGE_ATTRS.get(page_name)
        page = getattr(self, attr, None) if attr is not None else None
        if page is None:
            return
        page_view = page.view
        # set_visible_page 只认已添加的子页；Editor 等页在 setup 里全部加入。
        self.view.set_visible_page(page_view)

    def invalidate(self):
        '''设置被整体改写（导入/全部重置）后标记缓存视图失效。

        这些操作会直接替换整个 preferences 字典，逐控件回填既冗长又容易漏；
        标记后下次在关闭状态下打开时重建，保证所有页展示的都是最新值。
        '''
        self._needs_rebuild = True

    def _teardown_view(self):
        '''断开页面挂在长生命周期对象（settings/StyleManager）上的信号。

        仅丢弃控件引用不够：信号连接会强引用 bound method，页面不释放。
        '''
        self._cancel_editor_prewarm()
        self.page_appearance.teardown()
        self.page_editor.teardown()
        self.page_shortcuts.teardown()
        self.page_appearance = None
        self.page_editor = None
        self.page_build_system = None
        self.page_shortcuts = None
        self.page_snippets = None
        self.view = None

    def _on_closed(self, dialog):
        self._is_open = False
        self._cancel_editor_prewarm()

    def _schedule_editor_prewarm(self):
        self._cancel_editor_prewarm()
        self._editor_prewarm_timeout_id = GLib.timeout_add(
            animation_prefs.DIALOG_ANIMATION_GRACE_MS + 20,
            self._on_editor_prewarm_timeout)

    def _on_editor_prewarm_timeout(self):
        self._editor_prewarm_timeout_id = None
        if self._is_open:
            GLib.idle_add(
                self._prewarm_editor_content, priority=GLib.PRIORITY_LOW)
        return False

    def _prewarm_editor_content(self):
        if not self._is_open or animation_prefs.is_dialog_animating():
            return False
        editor = getattr(self, 'page_editor', None)
        if editor is not None:
            try:
                editor.prewarm_content()
            except Exception:
                pass
        return False

    def _cancel_editor_prewarm(self):
        timeout_id = self._editor_prewarm_timeout_id
        self._editor_prewarm_timeout_id = None
        if timeout_id is not None:
            try:
                GLib.source_remove(timeout_id)
            except Exception:
                pass

    def setup(self):
        self.view = view.Preferences()
        self.view.connect('closed', self._on_closed)

        self.page_appearance = page_appearance.PageGeneral(self, self.settings, self.main_window)
        self.page_editor = page_editor.PageEditor(self, self.settings, main_window=self.main_window)
        self.page_build_system = page_build_system.PageBuildSystem(self, self.settings)
        self.page_shortcuts = page_shortcuts.PageShortcuts(self, self.settings)
        # 片段管理不占独立 tab：Editor 页只保留紧凑入口，完整库由
        # PageSnippets 推入二级页，避免长列表把设置页撑高。
        self.page_snippets = page_snippets.PageSnippets(
            self, self.settings, view=self.page_editor.view.snippets_group)

        self.view.add(self.page_appearance.view)
        self.view.add(self.page_editor.view)
        self.view.add(self.page_build_system.view)
        self.view.add(self.page_shortcuts.view)

        self.page_appearance.init()
        self.page_editor.init()
        self.page_build_system.init()
        self.page_shortcuts.init()
        self.page_snippets.init()

        # 应用主题（Appearance 页）切换后，Editor 页的方案网格需按新深浅过滤
        # 候选并刷新预览配色。Editor 页已自连 Adw.StyleManager.notify::dark，
        # 此处补连 theme_combo 的显式切换（含「Light/Dark」非 System 选择）。
        # 走 queue_scheme_grid_rebuild 去抖：同步重建会残留旧 allocation，
        # 导致 tile 瞬间两倍高（见 PageEditor.queue_scheme_grid_rebuild 注释）。
        self.page_appearance.view.theme_combo.connect(
            'notify::selected', self.page_editor.queue_scheme_grid_rebuild)

    def spin_button_changed(self, button, pspec, preference_name):
        self.settings.set_value('preferences', preference_name, int(button.get_property('value')))

