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

import builtins


def _(s):
    '''翻译函数。运行时委托 builtins._（由 setzer.in 注入 trans.gettext），
    未注入时回退到原字符串——便于开发/测试。'''
    fn = getattr(builtins, '_', None)
    return s if fn is None else fn(s)


import os
import time

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Gtk, Adw, Pango, Gdk, Gio, GLib

from setzer.app.ui_zoom import UIZoomManager

from setzer.helpers import a11y
from setzer.helpers.ellipsize import ellipsize_row, ellipsize_row_subtitle
from setzer.keyboard_shortcuts import shortcut_tooltips
from setzer.keyboard_shortcuts.shortcut_accels import FIXED_SHORTCUTS
from setzer.vcs.git_repository import display_git_text
from setzer.widgets.search_highlight import escape_markup


# 提交快捷键只在 message TextView 内生效，不来自可自定义的全局快捷键表。
# 与偏好页 / 快捷键窗口共用 FIXED_SHORTCUTS，避免 tooltip 与实际键位漂移。
COMMIT_ACCELS = tuple(
    accelerator for accelerator, title, _subtitle in FIXED_SHORTCUTS
    if title == 'Commit')

# Git 页内部档位：(档位名, 图标, 无障碍名/tooltip)。页面注册进 repo_view_stack
# （Adw.ViewStack），切换器在 GitPageView 工具栏并绑定该栈自动同步。
# 图标为应用自带（用户提供）：boolean = 改动勾选、commit = 提交历史。
GIT_VIEW_OPTIONS = (
    ('changes', 'boolean-symbolic', 'Changes'),
    ('commits', 'commit-symbolic', 'Commits'),
)


def format_commit_date(timestamp):
    '''把 git 的 unix 时间戳格式化为本地时间；缺失时返回空串。'''
    if not timestamp:
        return ''
    return time.strftime('%Y-%m-%d %H:%M', time.localtime(timestamp))


# 文件状态 XY → 展示文案（原 commit_dialog 弹窗移入；弹窗废弃后由文件行
# subtitle 使用）。
STATUS_LABELS = {
    '??': _('Untracked'),
    'A ': _('Added'),
    'M ': _('Staged changes'),
    ' M': _('Modified'),
    'AM': _('Added + modified'),
    'D ': _('Deleted (staged)'),
    ' D': _('Deleted'),
    'MM': _('Modified (staged + unstaged)'),
}


class GitSectionView(Gtk.Box):
    '''Git 侧栏面板视图（#443）。VSCode Source Control 式排版：
    Changes / Commits 两档内容（档位切换在 GitPageView 工具栏，驱动
    repo_view_stack），Changes 档 = 分支行 + 面板内提交区 + 改动文件列表，
    Commits 档 = 线性历史。untracked / init 等整页状态见 content_stack。

    状态字母徽标着色规则（.git-status-badge，style_gtk.css）：M/D 红、A/U 绿。'''

    def __init__(self):
        Gtk.Box.__init__(self)
        self.set_orientation(Gtk.Orientation.VERTICAL)
        # 吃掉父容器分给的页内剩余高度，空状态才能垂直居中（见 vexpand 链路
        # 注释与 git_page_viewgtk 的模块 docstring）。内容子页仍从顶部排。
        self.set_vexpand(True)

        self.content_stack = Gtk.Stack()
        self.content_stack.set_vexpand(True)
        self.append(self.content_stack)

        self.repo_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=UIZoomManager.scale_px(6))
        self.content_stack.add_named(self.repo_box, 'repository')
        self._build_repo_box()

        self.init_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=UIZoomManager.scale_px(6))
        self.content_stack.add_named(self.init_box, 'init')
        self._build_init_box()
        # 同 no_document_status：先撑满（vexpand）再居中（valign）。
        self.init_status.set_vexpand(True)
        self.init_status.set_valign(Gtk.Align.CENTER)

        # 整页状态：无已保存文档 / Git 整体不可用（独立面板页后不再靠
        # 隐藏分区表达「不适用」，改为页内空状态说明原因）。
        # vexpand + valign CENTER：GtkBox 只把额外空间分给 expand 的子控件
        # （非 expand 的子控件只占自然高度、贴在顶部），所以两个都要设——
        # 撑满后靠 valign 在剩余空间里居中。
        self.no_document_status = self._make_status_page(
            'document-open-symbolic',
            _('No Document'),
            _('Open a saved document to see its Git status'))
        self.no_document_status.set_vexpand(True)
        self.no_document_status.set_valign(Gtk.Align.CENTER)
        self.content_stack.add_named(self.no_document_status, 'no-document')

        self.unavailable_status = self._make_status_page(
            'action-unavailable-symbolic', _('Git Unavailable'))
        self.unavailable_status.set_vexpand(True)
        self.unavailable_status.set_valign(Gtk.Align.CENTER)
        self.content_stack.add_named(self.unavailable_status, 'unavailable')

        self.show_repository()

    # —— 构造 ——————————————————————————————————————————————

    def _build_repo_box(self):
        # Changes / Commits 两档内容（切换器在 GitPageView 工具栏，绑定此栈）。
        self.repo_view_stack = Adw.ViewStack()
        self.repo_view_stack.set_vexpand(True)
        self.repo_box.append(self.repo_view_stack)

        self._build_changes_view()
        self._build_commits_view()
        views = {'changes': self.changes_box, 'commits': self.commits_box}
        for name, icon_name, label in GIT_VIEW_OPTIONS:
            self.repo_view_stack.add_titled_with_icon(
                views[name], name, _(label), icon_name)

    def _build_changes_view(self):
        self.changes_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=UIZoomManager.scale_px(6))
        # 直接子级统一补左右 edge 边距（滚动列表除外，见 CSS .git-section-box）。
        self.changes_box.add_css_class('git-section-box')

        # 分支行：分支名 + ahead/behind 徽标 + Pull/Push 图标按钮。
        # Pull/Push 是低频动作，降为 .flat 图标按钮，不与 Commit 争视觉权重。
        self.branch_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=UIZoomManager.scale_px(6))
        self.changes_box.append(self.branch_box)

        self.label_branch = Gtk.Label()
        self.label_branch.set_xalign(0)
        # 分支名可能很长（feature/xxx-yyy），保留头尾。
        self.label_branch.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        self.branch_box.append(self.label_branch)

        self.label_ahead_behind = Gtk.Label()
        self.label_ahead_behind.set_xalign(0)
        # 2px：与左侧分支名之间的发丝间隙（caption 对 caption，6px 档视觉
        # 过宽，§2.2 光学例外）。
        self.label_ahead_behind.set_margin_start(UIZoomManager.scale_px(2))
        self.label_ahead_behind.add_css_class('dimmed')
        self.label_ahead_behind.add_css_class('caption')
        self.branch_box.append(self.label_ahead_behind)

        # 中间弹性空隙把右侧图标按钮推到行尾。
        self.branch_spacer = Gtk.Box()
        self.branch_spacer.set_hexpand(True)
        self.branch_box.append(self.branch_spacer)

        # 手动刷新：重拉分支/历史/改动状态。放在 pull/push 左侧，与同组
        # 仓库动作相邻；只读操作，不经过信任门。
        self.button_refresh = Gtk.Button()
        self.button_refresh.add_css_class('flat')
        self.button_refresh.set_icon_name('view-refresh-symbolic')
        refresh_tooltip = _('Refresh Git Status')
        self.button_refresh.set_tooltip_text(refresh_tooltip)
        a11y.label_widget(self.button_refresh, refresh_tooltip)
        self.branch_box.append(self.button_refresh)

        self.button_pull = Gtk.Button()
        self.button_pull.add_css_class('flat')
        # 图标：应用自带 base-down/up-arrow-symbolic（用户提供），构建时随
        # gresource 打包；文件尚未入库时按钮显示空白图标，不报错。
        self.button_pull.set_icon_name('base-down-arrow-symbolic')
        self.button_pull.set_tooltip_text(_('Update this branch from the remote (fast-forward only)'))
        self.button_pull.update_property(
            [Gtk.AccessibleProperty.LABEL],
            [_('Update this branch from the remote (fast-forward only)')])
        self.branch_box.append(self.button_pull)

        self.button_push = Gtk.Button()
        self.button_push.add_css_class('flat')
        self.button_push.set_icon_name('base-up-arrow-symbolic')
        self.button_push.set_tooltip_text(_('Push Commits to the Remote'))
        self.button_push.update_property(
            [Gtk.AccessibleProperty.LABEL], [_('Push Commits to the Remote')])
        self.branch_box.append(self.button_push)

        # Commit message 输入区。保留 TextView 支持多行正文与 Ctrl+Enter 提交，
        # 外观对齐原生 Gtk.Entry（ui-guidelines §4.1 的刻意偏离）：.git-commit-message
        # 挂在外层 ScrolledWindow 上绘制底色/圆角/聚焦环，TextView 自身背景透明，
        # 避免直角 TextView 背景盖住 9px 圆角。placeholder 用 overlay 内的 dim Label。
        self.message_overlay = Gtk.Overlay()
        self.message_scroller = Gtk.ScrolledWindow()
        self.message_scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.message_scroller.set_overflow(Gtk.Overflow.HIDDEN)
        self.message_scroller.set_size_request(-1, UIZoomManager.scale_px(72))
        self.message_scroller.add_css_class('git-commit-message')
        self.message_text = Gtk.TextView()
        a11y.label_widget(self.message_text, _('Commit message'))
        self.message_text.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        # 左右 9px 对齐 libadwaita entry 的水平 padding（9px）；顶距 8px 与
        # 原生 Entry 文字首行基线位置接近（Entry 34px 高、文本行高约 18px）。
        self.message_text.set_left_margin(UIZoomManager.scale_px(9))
        self.message_text.set_right_margin(UIZoomManager.scale_px(9))
        self.message_text.set_top_margin(UIZoomManager.scale_px(8))
        self.message_text.set_bottom_margin(UIZoomManager.scale_px(8))
        self.message_text.set_accepts_tab(False)
        self.message_scroller.set_child(self.message_text)
        self.message_overlay.set_child(self.message_scroller)

        self.message_placeholder = Gtk.Label(label=_('Commit message'))
        self.message_placeholder.set_xalign(0)
        self.message_placeholder.set_valign(Gtk.Align.START)
        self.message_placeholder.set_margin_top(UIZoomManager.scale_px(8))
        # 9px 与 TextView 左内边距一致：占位文字与输入文字左缘对齐。
        self.message_placeholder.set_margin_start(UIZoomManager.scale_px(9))
        self.message_placeholder.add_css_class('dimmed')
        self.message_placeholder.set_can_target(False)
        self.message_overlay.add_overlay(self.message_placeholder)

        # 生成中的状态提示（spinner + 文案）放在输入框占位文字的位置：
        # 取代下方单独一行进度条，输入框为空时显示，不遮挡已有草稿。
        self.message_progress = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=UIZoomManager.scale_px(6))
        self.message_progress.set_valign(Gtk.Align.START)
        self.message_progress.set_margin_top(UIZoomManager.scale_px(8))
        self.message_progress.set_margin_start(UIZoomManager.scale_px(9))
        self.message_progress.set_margin_end(UIZoomManager.scale_px(9))
        self.message_progress.set_can_target(False)
        self.message_progress.set_visible(False)
        self.message_spinner = Adw.Spinner()
        self.message_spinner.set_valign(Gtk.Align.CENTER)
        self.message_progress.append(self.message_spinner)
        self.message_progress_label = Gtk.Label(
            label=_('Generating commit message…'))
        self.message_progress_label.set_xalign(0)
        self.message_progress_label.set_hexpand(True)
        self.message_progress_label.set_ellipsize(Pango.EllipsizeMode.END)
        self.message_progress_label.set_tooltip_text(
            _('Generating commit message…'))
        self.message_progress_label.add_css_class('dimmed')
        self.message_progress_label.add_css_class('caption')
        self.message_progress.append(self.message_progress_label)
        self.message_overlay.add_overlay(self.message_progress)

        self.changes_box.append(self.message_overlay)

        # Commit 主按钮 + AI 提交按钮同一行：主按钮占满剩余宽度，
        # AI 按钮固定在行尾（默认样式，不用 flat——它是和主按钮并列的
        # 独立动作，不该看起来像行内次要入口）。
        # 图标+文字写法沿用 AI 页 Send All（Box + Image + Label）；对钩用
        # 项目自带 object-select-symbolic（与「Working tree clean」同图标）。
        self.commit_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=UIZoomManager.scale_px(6))
        self.changes_box.append(self.commit_row)

        self.button_commit = Gtk.Button()
        commit_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=UIZoomManager.scale_px(6))
        commit_box.set_halign(Gtk.Align.CENTER)
        commit_box.append(Gtk.Image(icon_name='object-select-symbolic'))
        commit_box.append(Gtk.Label(label=_('Commit')))
        self.button_commit.set_child(commit_box)
        self.button_commit.set_hexpand(True)
        self.button_commit.add_css_class('suggested-action')
        self.button_commit.set_tooltip_text(
            _('Commit the Checked Files ({shortcut})').format(
                shortcut=shortcut_tooltips.format_shortcut(COMMIT_ACCELS[0])))
        self.commit_row.append(self.button_commit)

        # AI 拆分按钮：主键生成提交信息并填入输入框；箭头菜单保留原
        # 「AI Agent 提交」动作。可见性由控制器按 preferences.ai_fix_enabled
        # 控制（AI 入口关闭时整个消失，而不是置灰）。
        self.button_ai_commit = Adw.SplitButton()
        self.button_ai_commit.set_icon_name('ai-slop-symbolic')
        self.button_ai_commit.set_valign(Gtk.Align.FILL)
        self.button_ai_commit.set_tooltip_text(
            _('Generate Commit Message With AI'))
        self.button_ai_commit.set_dropdown_tooltip(_('More AI Actions'))
        ai_menu = Gio.Menu()
        ai_menu.append_item(Gio.MenuItem.new(
            _('Commit the Checked Files With AI'), 'win.git-ai-commit'))
        self.button_ai_commit.set_menu_model(ai_menu)
        self.button_ai_commit.update_property(
            [Gtk.AccessibleProperty.LABEL],
            [_('Generate Commit Message With AI')])
        # 生成期间只把左侧主按钮切换成取消（停止图标 + 红色破坏性样式）：
        # SplitButton 没有设置主按钮样式的公开接口，其第一个内部子控件是
        # 主按钮；右半边下拉箭头保持原样，不覆盖、不隐藏、不变色，但生成
        # 期间置为禁用态（箭头置灰且不可弹出菜单）。
        self._ai_commit_main_button = self.button_ai_commit.get_first_child()
        self._ai_commit_dropdown = self.button_ai_commit.get_last_child()
        self.commit_row.append(self.button_ai_commit)

        self._message_empty = True
        self._generating = False

        # 错误/结果提示（pull 失败、push 无凭据等），默认隐藏。
        # 失败提示不能与辅助说明同款（dimmed + caption）：commit / push /
        # 凭据失败必须一眼可辨，所以走错误图标 + 错误色 + ALERT 无障碍角色
        # （ui-guidelines §5.3「操作失败」）。正文最多 4 行后省略，避免长 git
        # 输出把下方改动列表顶出面板；完整输出挂在 tooltip，并保留复制入口。
        self.error_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.error_box.set_accessible_role(Gtk.AccessibleRole.ALERT)
        self.error_box.set_visible(False)

        self.error_icon = Gtk.Image.new_from_icon_name('dialog-error-symbolic')
        self.error_icon.set_valign(Gtk.Align.START)
        # 2px：图标盒顶与多行 wrap 文字首行顶的视觉对齐（图标盒比字体 em 高，
        # §2.2 光学例外）。
        self.error_icon.set_margin_top(2)
        self.error_icon.add_css_class('error')
        self.error_box.append(self.error_icon)

        self.label_error = Gtk.Label()
        self.label_error.set_wrap(True)
        self.label_error.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        self.label_error.set_xalign(0)
        self.label_error.set_hexpand(True)
        # 与上方错误图标同一语义色，不再叠 dimmed / caption。
        self.label_error.add_css_class('error')
        self.label_error.set_lines(4)
        self.label_error.set_ellipsize(Pango.EllipsizeMode.END)
        self.error_box.append(self.label_error)

        # 复制入口：把完整 git 输出带走（粘进终端排查、或贴到 issue）。
        self.button_error_copy = Gtk.Button()
        self.button_error_copy.add_css_class('flat')
        self.button_error_copy.set_icon_name('edit-copy-symbolic')
        self.button_error_copy.set_valign(Gtk.Align.START)
        self.button_error_copy.set_tooltip_text(_('Copy Error'))
        a11y.label_widget(self.button_error_copy, _('Copy Error'))
        self.error_box.append(self.button_error_copy)

        self.changes_box.append(self.error_box)

        # 改动文件列表：行 = 勾选框 + 状态字母徽标 + 文件名/目录 + Discard。
        # 列表是面板里唯一会无限变长的区域，必须套 ScrolledWindow：此前直接
        # 塞进 Gtk.Box，文件一多整段内容就超出面板被裁掉且滚不动。
        # vexpand 让滚动区吃掉剩余高度（缩短窗口时列表先被压缩滚动，而不是
        # 把 Commit 按钮顶出面板）；未溢出时 ListBox 仍按内容高度画卡片、
        # 下方留白由 viewport 提供，观感与改动前一致。
        self.files_list = Gtk.ListBox()
        self.files_list.set_selection_mode(Gtk.SelectionMode.NONE)
        self.files_list.add_css_class('boxed-list')
        # 左右 edge 边距由 CSS 加在 ListBox 上（margin 必须在 viewport 内，
        # 卡片才比视口窄、boxed-list 的投影才不会被视口裁掉）。
        self.files_list.add_css_class('git-card-list')
        # viewport 会把 child 拉伸到视口高度，而 boxed-list 的背景画在
        # ListBox 上：不限制的话文件很少时卡片也会一路延伸到面板底部。
        # 顶部对齐让它只占内容高度，缺少的部分由透明的 viewport 留白。
        self.files_list.set_valign(Gtk.Align.START)
        self.files_list.set_visible(False)

        self.files_scroller = Gtk.ScrolledWindow()
        self.files_scroller.set_policy(
            Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.files_scroller.set_vexpand(True)
        self.files_scroller.set_child(self.files_list)
        self.files_scroller.set_visible(False)
        self.changes_box.append(self.files_scroller)

        # 工作区干净：不用单行灰字，改为与 Document Structure 空状态同款的
        # Adw.StatusPage（.compact + .sidebar-empty-state：64px 图标 /
        # 0.95em 标题）。vexpand 吃掉改动列表原本占的高度，内容在剩余空间
        # 里垂直居中；高度不够时内部 ScrolledWindow 已开
        # propagate-natural-height，不会自己滚起来。
        self.clean_status = self._make_status_page(
            'object-select-symbolic', _('Working Tree Clean'))
        self.clean_status.set_vexpand(True)
        self.clean_status.set_visible(False)
        self.changes_box.append(self.clean_status)

    def _build_commits_view(self):
        # 线性历史（`git log` 顺序，新 → 旧）。组件沿用原布局。
        self.commits_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=UIZoomManager.scale_px(6))
        self.commits_box.add_css_class('git-section-box')

        self.history_list = Gtk.ListBox()
        self.history_list.set_selection_mode(Gtk.SelectionMode.NONE)
        self.history_list.add_css_class('boxed-list')
        self.history_list.add_css_class('compact-rows')
        self.history_list.add_css_class('git-card-list')
        # 同 files_list：别让卡片被 viewport 拉满（见 _build_changes_view）。
        self.history_list.set_valign(Gtk.Align.START)

        # 历史同样可能很长（git log 无上限），滚动容器写法与改动文件列表一致。
        self.history_scroller = Gtk.ScrolledWindow()
        self.history_scroller.set_policy(
            Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.history_scroller.set_vexpand(True)
        self.history_scroller.set_child(self.history_list)
        self.commits_box.append(self.history_scroller)

        # 仓库还没有任何提交：空状态占位。规格与 Document Structure 页的空
        # 状态完全一致（.compact + .sidebar-empty-state：64px 图标 / 220px
        # 最小高度）。vexpand + valign CENTER 让它在滚动区原本占的整块空间里
        # 垂直居中，而不是贴在顶端。
        self.history_empty = self._make_status_page(
            'document-open-recent-symbolic',
            _('No Commits Yet'),
            _('Commit your changes to start building history'))
        self.history_empty.set_vexpand(True)
        self.history_empty.set_valign(Gtk.Align.CENTER)
        self.history_empty.set_visible(False)
        self.commits_box.append(self.history_empty)

    def _build_init_box(self):
        self.init_status = self._make_status_page(
            'xsi-git-symbolic',
            _('Not a Git Repository'),
            _('Track changes and history for this folder with Git'))
        self.init_status.set_vexpand(True)
        self.button_init = Gtk.Button(label=_('Initialize Repository'))
        self.button_init.add_css_class('suggested-action')
        self.button_init.set_halign(Gtk.Align.CENTER)
        self.init_status.set_child(self.button_init)
        self.init_box.append(self.init_status)

    @staticmethod
    def _make_status_page(icon_name, title, description=None):
        '''与侧栏其它空状态同款（.compact + .sidebar-empty-state）。
        Adw.StatusPage 内部包了一层 ScrolledWindow，默认不传播自然高度，
        分配高度偏小时会自己先滚动；打开 propagate-natural-height 让它按
        内容高度申请尺寸。'''
        status = Adw.StatusPage()
        status.set_icon_name(icon_name)
        status.set_title(title)
        if description is not None:
            status.set_description(description)
        status.add_css_class('compact')
        status.add_css_class('sidebar-empty-state')
        child = status.get_first_child()
        while child is not None:
            if isinstance(child, Gtk.ScrolledWindow):
                child.set_propagate_natural_height(True)
                break
            child = child.get_next_sibling()
        return status

    # —— 模式切换 ——————————————————————————————————————————

    def show_repository(self):
        self.content_stack.set_visible_child_name('repository')

    def show_init(self):
        self.content_stack.set_visible_child_name('init')

    def show_no_document(self):
        self.content_stack.set_visible_child_name('no-document')

    def show_unavailable(self, description):
        '''Git 整体不可用（偏好关 / git 未安装）：显示原因说明。'''
        self.unavailable_status.set_description(description)
        self.content_stack.set_visible_child_name('unavailable')

    def set_repo_view(self, name):
        '''Changes / Commits 档位切换（切换器绑定 repo_view_stack 自动同步；
        保留此薄包装供现有调用与测试使用）。'''
        if name in ('changes', 'commits'):
            self.repo_view_stack.set_visible_child_name(name)

    # —— Changes 档填充 ——————————————————————————————

    def set_message_placeholder_visible(self, visible):
        self._message_empty = bool(visible)
        self._sync_message_overlay_visibility()

    def _sync_message_overlay_visibility(self):
        '''占位文字与生成提示共用输入框内的同一位置：生成中且输入框为空
        时显示 spinner + 文案，其余情形只在空输入框显示占位文字。'''
        self.message_progress.set_visible(
            self._generating and self._message_empty)
        self.message_placeholder.set_visible(
            self._message_empty and not self._generating)

    def set_generating(self, generating):
        '''生成中：AI 按钮左侧主按钮切换为取消（停止图标），生成提示
        放进输入框；右半边下拉箭头保持不动。隐藏时 spinner 随父容器
        一起停止播放。'''
        self._generating = bool(generating)
        if self._ai_commit_dropdown is not None:
            self._ai_commit_dropdown.set_sensitive(not self._generating)
        if self._generating:
            self._ai_commit_main_button.add_css_class('destructive-action')
            self.button_ai_commit.set_icon_name('process-stop-symbolic')
            self.button_ai_commit.set_tooltip_text(_('Cancel'))
            self.button_ai_commit.update_property(
                [Gtk.AccessibleProperty.LABEL], [_('Cancel')])
        else:
            self._ai_commit_main_button.remove_css_class('destructive-action')
            self.button_ai_commit.set_icon_name('ai-slop-symbolic')
            self.button_ai_commit.set_tooltip_text(
                _('Generate Commit Message With AI'))
            self.button_ai_commit.update_property(
                [Gtk.AccessibleProperty.LABEL],
                [_('Generate Commit Message With AI')])
        self._sync_message_overlay_visibility()

    def show_error(self, text):
        '''显示/清除失败提示。完整错误文本同时挂到 tooltip：正文超过 4 行
        会被省略，但用户仍能读到原始 git 输出。'''
        if text:
            self.label_error.set_text(text)
            self.label_error.set_tooltip_text(text)
            self.error_box.set_visible(True)
        else:
            self.label_error.set_text('')
            self.label_error.set_tooltip_text(None)
            self.error_box.set_visible(False)

    def get_error_text(self):
        '''当前错误全文（复制按钮用）；无错误时返回空串。'''
        return self.label_error.get_text() if self.error_box.get_visible() else ''

    def clear_file_rows(self):
        self.files_list.remove_all()
        self.files_list.set_visible(False)
        self.files_scroller.set_visible(False)
        self.clean_status.set_visible(False)

    def append_file_row(self, row):
        self.files_list.append(row)
        self.files_list.set_visible(True)
        self.files_scroller.set_visible(True)
        self.clean_status.set_visible(False)

    def set_clean(self):
        self.files_list.set_visible(False)
        self.files_scroller.set_visible(False)
        self.clean_status.set_visible(True)

    def build_file_row(self, entry):
        '''构造一个改动文件行：prefix 勾选框 + 状态字母徽标，
        title=文件名、subtitle=相对目录 + 状态文案，suffix「查看文件」+「Discard」
        按钮（diff 为行本体点击，无需按钮）。信号由控制器接（勾选 → 提交范围；
        activate → diff；open → 编辑器打开；discard → 确认流程）。
        返回 (row, check_button, open_button, discard_button)。'''
        status = entry['status']
        status_label = STATUS_LABELS.get(status, status)
        display_path = display_git_text(entry['path'])
        dirname = os.path.dirname(display_path)

        row = Adw.ActionRow()
        # title/subtitle 按 Pango markup 解析（gtk-pitfalls §4.8）：文件名与
        # 目录里的 `&` / `<` / `>` 必须转义，否则整行文本被丢弃。
        row.set_title(escape_markup(os.path.basename(display_path)))
        subtitle = ' · '.join(part for part in (dirname, status_label) if part)
        row.set_subtitle(escape_markup(subtitle or status_label))
        # 文件名与相对目录都保留头尾，完整路径交给 tooltip。
        ellipsize_row(row)
        row.set_tooltip_text(display_path)
        # 点击行本体 → 查看文本 diff。AdwPreferencesRow.activatable 默认是
        # False（与直觉相反），不显式置 True 的话整行点击没有任何反应。
        row.set_activatable(True)

        check = Gtk.CheckButton()
        check.set_valign(Gtk.Align.CENTER)
        filename = os.path.basename(display_path)

        def update_check_label(*_args):
            text = (_('Unstage {filename}') if check.get_active()
                    else _('Stage {filename}')).format(filename=filename)
            check.set_tooltip_text(text)
            a11y.label_widget(check, text)

        check.connect('toggled', update_check_label)
        update_check_label()
        row.add_prefix(check)

        badge = Gtk.Label(label=status.strip() or '?')
        badge.set_valign(Gtk.Align.CENTER)
        badge.add_css_class('git-status-badge')
        # 等宽走标准样式类（§3.1），不写 CSS font-family。
        badge.add_css_class('monospace')
        badge.add_css_class('caption-heading')
        # 着色：新增/未跟踪绿，删除红，改动橙红。首字母判定足够（MM 等组合
        # 以未暂存侧为准）。
        if status.strip().startswith(('A', 'U', '?')):
            badge.add_css_class('success')
        elif status.strip().startswith('D'):
            badge.add_css_class('error')
        else:
            badge.add_css_class('warning')
        row.add_prefix(badge)

        open_button = Gtk.Button()
        open_button.add_css_class('flat')
        open_button.add_css_class('square-icon-btn')
        open_button.set_icon_name('file-code-symbolic')
        open_button.set_tooltip_text(_('View File'))
        open_button.update_property(
            [Gtk.AccessibleProperty.LABEL], [_('View File')])
        open_button.set_valign(Gtk.Align.CENTER)
        row.add_suffix(open_button)

        discard = Gtk.Button()
        discard.add_css_class('flat')
        discard.add_css_class('square-icon-btn')
        discard.set_icon_name('edit-delete-symbolic')
        discard.set_tooltip_text(_('Discard Changes in This File'))
        discard.update_property(
            [Gtk.AccessibleProperty.LABEL], [_('Discard Changes in This File')])
        discard.set_valign(Gtk.Align.CENTER)
        row.add_suffix(discard)

        # 右键菜单：Gtk.ListBox 没有 Adw.Sidebar 那种 menu-model/setup-menu
        # 机制，按行挂 GestureClick（secondary）+ 每次右键新建 PopoverMenu。
        # CAPTURE 阶段并 CLAIMED，避免右键同时激活行（会弹 diff）。
        # 菜单项动作注册在 main_window 的 git-file-ctx-* 上；被右键的 entry
        # 记在 row.git_entry，由控制器按它取路径。
        row.git_entry = entry
        gesture = Gtk.GestureClick()
        gesture.set_button(Gdk.BUTTON_SECONDARY)
        gesture.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        gesture.connect('pressed', self._on_file_row_right_click, row)
        row.add_controller(gesture)

        return row, check, open_button, discard

    # —— 文件行右键菜单 ————————————————————————————————

    def _on_file_row_right_click(self, gesture, n_press, x, y, row):
        '''右键按下的捕获阶段就 CLAIMED：行本身 activatable，不拦截会
        连带触发 diff。n_press != 1（双击第二下）不弹。'''
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        if n_press != 1:
            return
        entry = getattr(row, 'git_entry', None)
        if entry is None:
            return
        # 菜单构建/动作注册由控制器负责（它持有 repo、workspace 与信任流程）。
        show = getattr(self, 'file_row_context_menu_handler', None)
        if show is not None:
            show(row, entry, x, y)

    def build_file_row_menu_model(self, entry):
        '''改动文件行的右键菜单模型。

        「Staged」用布尔 stateful action 渲染成单一勾选项（ui-guidelines 4.4：
        菜单开关交给 stateful action 自动画对勾，不用「Stage / Unstage」两条
        互为反义的普通项，也不手写符号）。其余为一次性动作。
        勾选态与各自启用条件由控制器在弹出前设置（见 git_section.py）。
        '''
        menu = Gio.Menu()

        def make_item(label, action_name):
            item = Gio.MenuItem.new(label, action_name)
            item.set_attribute_value('hidden-when', GLib.Variant('s', 'action-disabled'))
            return item

        edit_section = Gio.Menu()
        edit_section.append_item(make_item(_('Open in Editor'), 'win.git-file-ctx-open'))
        edit_section.append_item(make_item(_('View Changes'), 'win.git-file-ctx-diff'))
        menu.append_section(None, edit_section)

        index_section = Gio.Menu()
        index_section.append_item(make_item(_('Staged'), 'win.git-file-ctx-staged'))
        menu.append_section(None, index_section)

        path_section = Gio.Menu()
        path_section.append_item(make_item(_('Copy Path'), 'win.git-file-ctx-copy-path'))
        path_section.append_item(make_item(_('Copy Relative Path'),
                                           'win.git-file-ctx-copy-relative-path'))
        path_section.append_item(make_item(_('Show in File Manager'),
                                           'win.git-file-ctx-show-folder'))
        menu.append_section(None, path_section)

        danger_section = Gio.Menu()
        danger_section.append_item(make_item(_('Discard Changes…'),
                                             'win.git-file-ctx-discard'))
        menu.append_section(None, danger_section)

        return menu

    def show_file_row_menu(self, row, entry, x, y, setup, on_closed=None):
        '''在行上定位并弹出菜单；setup(popover) 由控制器用来同步勾选/
        启用态（每次右键都重算，状态可能在菜单外被改动）。

        on_closed(popover) 在动作激活后调用（控制器据此清掉目标文件引用）。'''
        menu_model = self.build_file_row_menu_model(entry)
        popover = Gtk.PopoverMenu()
        popover.set_has_arrow(False)
        popover.set_size_request(UIZoomManager.scale_px(288), -1)
        popover.set_halign(Gtk.Align.START)
        popover.set_menu_model(menu_model)
        popover.set_parent(row)
        rect = Gdk.Rectangle()
        rect.x = int(x)
        rect.y = int(y)
        rect.width = 1
        rect.height = 1
        popover.set_pointing_to(rect)
        popover.connect('map', lambda p: p.grab_focus())

        def closed(p):
            # GtkPopoverMenu 先 closed 再 activate；立即解挂会断开 win.* 动作组。
            GLib.idle_add(cleanup, p)

        def cleanup(p):
            if p.get_parent() is not None:
                p.unparent()
            if on_closed is not None:
                on_closed(p)
            return False

        popover.connect('closed', closed)
        setup(popover)
        popover.popup()
        return popover

    # —— Commits 档填充 ——————————————————————————————

    def populate_history(self, commits):
        '''按仓库历史重建列表行。commits 为空（新仓库）时换成空状态占位。'''
        commits = commits or []
        self.history_list.remove_all()
        has_commits = len(commits) > 0
        self.history_list.set_visible(has_commits)
        self.history_scroller.set_visible(has_commits)
        self.history_empty.set_visible(not has_commits)
        if not has_commits:
            return
        for commit in commits:
            row = Adw.ActionRow()
            # 提交标题/作者是任意文本（`&` 极常见），进 markup 前必须转义。
            row.set_title(escape_markup(
                display_git_text(commit['subject'])
                or _('(no commit message)')))
            row.set_subtitle(escape_markup(
                self._format_history_subtitle(commit)))
            # 副标题是「hash · 作者 · 日期」：头尾都有识别信息，中间省略。
            ellipsize_row_subtitle(row)
            # 行宽有限，标题/副标题都会被省略；hover 给出完整信息。
            row.set_tooltip_text('%s\n%s\n%s\n%s' % (
                display_git_text(commit['subject']),
                commit['hash'],
                display_git_text(commit['author']),
                format_commit_date(commit['timestamp'])))
            self.history_list.append(row)

    def _format_history_subtitle(self, commit):
        parts = [commit['hash']]
        if commit['author']:
            parts.append(display_git_text(commit['author']))
        date_str = format_commit_date(commit['timestamp'])
        if date_str:
            parts.append(date_str)
        return ' · '.join(parts)
