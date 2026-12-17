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

'''Review-first UI for package recommendations in a document preamble.'''

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gtk

from setzer.app.ui_zoom import UIZoomManager

from setzer.app.latex_db import LaTeXDB
from setzer.dialogs.helpers.dialog_viewgtk import DialogView
from setzer.helpers import clamp as clamp_tiers
from setzer.helpers.clamp import scale_clamp_on_map
from setzer.project.preamble_assistant import PreambleAssistant
from setzer.widgets.search_highlight import escape_markup


class PreambleAssistantDialog(DialogView):
    '''导言区宏包推荐助手。

    标准 DialogView 形态（与 insert_image 等对话框一致）：
      - Adw.Dialog + DialogView 基类自带的 Adw.HeaderBar / Adw.ToolbarView，
        浮动呈现时有真正的标题栏（可拖拽、自动关闭按钮）；
      - Close / Add 按钮放标题栏两侧；
      - 建议以 Gtk.ListBox（boxed-list）+ Adw.ActionRow 行呈现，卡片自带
        背景与阴影，与弹窗背景分层；外层 Adw.Clamp 限宽 400px 居中，
        不铺满弹窗宽度（对齐 libadwaita demo 的 Boxed Lists 页）；
      - 弹窗尺寸恒定（620x410），不随建议条数变化；卡片只占真实行高，
        短内容时下方留白是弹窗背景，多条时列表内部滚动；
      - 无建议时用 Adw.StatusPage 作占位（ui-guidelines「空状态」），
        Add 按钮随之隐藏（无可用动作的灰按钮属语义噪音）。
    '''

    def __init__(self, main_window):
        DialogView.__init__(self, main_window)
        # 基类不保存 main_window，子类自存（bibliography_manager 同款）。
        self.main_window = main_window
        self.document = None
        self.suggestions = ()

        # 高度恒定：不随建议条数跳动；宽度 M 档 600（docs/ui-guidelines.md
        # §6.5），让 NARROW 限宽列表居中留白。卡片本身不膨胀（见下方
        # ScrolledWindow 注释），多余空间是弹窗背景。
        self.set_content_width(UIZoomManager.scale_px(600))
        self.set_content_height(UIZoomManager.scale_px(410))

        # 标题栏标题。
        self.headerbar.set_title_widget(
            Adw.WindowTitle(title=_('Preamble Assistant')))
        # 隐藏自动窗口控制按钮（右上角 ✕）：已有显式 Close 按钮与 Esc，
        # 双关闭入口冗余（DialogView 弹窗通用做法）。标题栏仍是拖拽热区。
        self.headerbar.set_show_start_title_buttons(False)
        self.headerbar.set_show_end_title_buttons(False)

        # 动作按钮入标题栏：Close 左、Add 右（suggested-action 主操作）。
        self.close_button = Gtk.Button.new_with_mnemonic(_('_Close'))
        self.close_button.connect('clicked', lambda *_: self.close())
        self.headerbar.pack_start(self.close_button)

        self.add_button = Gtk.Button.new_with_mnemonic(_('_Add Suggested Packages'))
        self.add_button.add_css_class('suggested-action')
        self.add_button.connect('clicked', self._on_add)
        self.headerbar.pack_end(self.add_button)
        # 默认按钮在 _render_suggestions() 里按建议有无设置：空状态下
        # 不显示 Add 按钮，自然也不应成为默认按钮。

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=UIZoomManager.scale_px(12))
        # 顶部不留额外边距：headerbar 自带上下内边距（约 6px），加上
        # margin_top 会让标题栏与列表之间的间距明显大于弹窗顶部的间距；
        # 置 0 后两处间距一致。
        content.set_margin_top(0)
        content.set_margin_bottom(UIZoomManager.scale_px(12))
        content.set_margin_start(UIZoomManager.scale_px(12))
        content.set_margin_end(UIZoomManager.scale_px(12))

        # 建议以 List 组件呈现：Gtk.ListBox + Adw.ActionRow。boxed-list 自带
        # @card_bg_color 卡片背景 + box-shadow，浮在弹窗背景之上形成层级
        # （libadwaita 的 AdwPreferencesGroup 用的是同一套样式）。
        self.listbox = Gtk.ListBox()
        self.listbox.set_selection_mode(Gtk.SelectionMode.NONE)
        self.listbox.add_css_class('boxed-list')
        # 滚到底时最后一行不贴容器底边（wrap_content 同款处理）。
        self.listbox.set_margin_bottom(UIZoomManager.scale_px(12))

        # 无建议时的空状态（ui-guidelines「空状态」用 Adw.StatusPage）。
        # 不用 ListBox.set_placeholder：placeholder 会作为列表行渲染，
        # 被 boxed-list 的卡片背景框住；标准形态是空状态时直接展示
        # StatusPage 本身，不带卡片。用 Gtk.Stack 在两者间切换。
        status = Adw.StatusPage()
        status.set_icon_name('dialog-information-symbolic')
        status.set_title(
            _('No Missing Package Suggestions Were Found in This Document'))
        self.stack = Gtk.Stack()
        # Stack 默认垂直 homogeneous，高度取两个子级的最大值——StatusPage
        # 很高，会把 boxed-list 卡片撑满整个弹窗。关掉后卡片高度只跟随
        # 当前可见子级（设置页那样：几行就框多高）。
        self.stack.set_vhomogeneous(False)
        self.stack.add_named(self.listbox, 'suggestions')
        self.stack.add_named(status, 'empty')

        # 限宽居中：与 libadwaita demo 的 Boxed Lists 页一致
        # (demo/pages/lists/adw-demo-page-lists.ui)，列表最大 400px，
        # 不会铺满 620px 弹窗；窄于 tightening_threshold 时随弹窗收缩。
        clamp = Adw.Clamp()
        clamp.set_maximum_size(clamp_tiers.NARROW)
        clamp.set_tightening_threshold(clamp_tiers.NARROW_THRESHOLD)
        clamp.set_child(self.stack)
        scale_clamp_on_map(clamp)

        scroll = Gtk.ScrolledWindow()
        # 用 set_policy 真正写入 Gtk.ScrolledWindow 属性；直接给对象赋
        # ``hscrollbar_policy`` / ``vscrollbar_policy`` 只会挂到 Python 对象上，
        # GTK 属性仍为 AUTOMATIC。卡片行与 clamp 都会随宽度收缩换行，
        # 不需要横向滚动。
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        # 卡片高度跟随内容、不撑满弹窗：propagate_natural_height 让卡片只有
        # 真实行高，短内容时下方留白是弹窗背景而非空壳卡片；超过
        # max_content_height 才内部滚动（search_history_popup 同款范式）。
        scroll.set_propagate_natural_height(True)
        scroll.set_max_content_height(UIZoomManager.scale_px(340))
        scroll.set_child(clamp)
        content.append(scroll)

        # 内容替换基类的 topbox（DialogView 通用做法），保留统一外边距。
        self.toolbar_view.set_content(content)

        # 记录已加入的行，便于每次 present() 重建列表时清除。
        self.suggestion_rows = []

    def present(self, document):
        self.document = document
        # 懒加载守卫：会话恢复出来的非活跃文档（项目 root 常见）内容尚未读盘，
        # 此时 get_all_text() 拿到的是空缓冲区，分析结果必然是「没有可建议的
        # 宏包」——假阴性。与 Document.save_to_disk 同款处理：先同步加载再分析。
        if getattr(document, '_content_pending', False):
            document._load_content_if_pending()
        packages_detailed = getattr(document.parser, 'symbols', {}).get(
            'packages_detailed', {})
        self.suggestions = PreambleAssistant.suggest(
            document.get_all_text(), packages_detailed,
            LaTeXDB.get_packages_dict())
        self._render_suggestions()
        # 本方法遮蔽了 Adw.Dialog.present(widget)；显式以基类实现呈现自身，
        # 避免递归（bibliography_manager 同款写法）。
        Adw.Dialog.present(self, self.main_window)

    def _render_suggestions(self):
        # 清掉上一次 present() 留下的行，再按本次建议重建列表。
        for row in self.suggestion_rows:
            self.listbox.remove(row)
        self.suggestion_rows.clear()
        if not self.suggestions:
            # 列表为空时切换到不带卡片背景的 StatusPage 空状态。空状态
            # 已说明「没有可建议的宏包」，此时灰显的 Add 按钮没有可用
            # 动作、只是语义噪音，直接隐藏。
            self.stack.set_visible_child_name('empty')
            self.add_button.set_visible(False)
            self.set_default_widget(None)
            return
        self.stack.set_visible_child_name('suggestions')
        for suggestion in self.suggestions:
            availability = _('available in NeoSetzer’s package database') \
                if suggestion.available_in_database else \
                _('not listed in NeoSetzer’s package database')
            row = Adw.ActionRow()
            # 插入内容是原文 LaTeX（`&`、`<` 都可能出现），行文本按
            # Pango markup 解析，必须转义（gtk-pitfalls §4.8）。
            row.set_title(escape_markup(suggestion.insertion))
            row.set_subtitle(escape_markup('{reason} ({availability})'.format(
                reason=suggestion.reason, availability=availability)))
            # 默认副标题单行省略；此处允许完整换行显示原因与可用性说明。
            row.set_subtitle_lines(0)
            row.set_activatable(False)
            self.listbox.append(row)
            self.suggestion_rows.append(row)
        self.add_button.set_visible(True)
        # Return 激活主确认（docs/ui-guidelines.md §6.2）。
        self.set_default_widget(self.add_button)

    def _on_add(self, *_args):
        if not self.suggestions:
            return
        confirmation = Adw.AlertDialog.new(
            _('Add suggested packages?'),
            _('This inserts {count} package declaration(s) into the document preamble').format(
                count=len(self.suggestions)))
        confirmation.add_response('cancel', _('_Cancel'))
        confirmation.add_response('add', _('_Add Packages'))
        confirmation.set_response_appearance('add',
                                              Adw.ResponseAppearance.SUGGESTED)
        confirmation.set_default_response('cancel')
        # self 即 Adw.Dialog，直接作为确认弹窗的父级。
        confirmation.choose(self, None, self._on_confirm_add)

    def _on_confirm_add(self, dialog, result):
        try:
            response = dialog.choose_finish(result)
        except Exception:
            return
        if response != 'add':
            return
        self.document.add_packages([suggestion.package
                                    for suggestion in self.suggestions])
        # 添加成功不弹 toast：导言区内容变化本身即确认（「非必要不打扰」）。
        self.close()

