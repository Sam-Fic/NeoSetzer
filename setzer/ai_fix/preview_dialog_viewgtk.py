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

"""AI 修复「发送前预览/确认」单弹窗视图（Adw.Dialog 范式）。

设计要点（见 .trae/documents/ai-fix-agent-integration.md §设计概览）：
  * 这一个弹窗就是「是否启动」的确认：用户点「发送」即确认；点「取消」即放弃。
    不再叠第二个确认弹窗。
  * 内容：可编辑 prompt（Gtk.TextView + monospace）+ 「此项目不再提示」复选框。
  * 已信任目录由 controller 侧判断后直接跳过本弹窗（不调 present）。

控制器通过 `set_on_send_callback` 注入回调；视图不直接持有 service。
"""

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Gtk, Adw

from setzer.app.ui_zoom import UIZoomManager

from setzer.dialogs.helpers.dialog_viewgtk import DialogView
from setzer.helpers.ellipsize import ellipsize_window_title_subtitle
from setzer.helpers import a11y, path as path_helpers
from setzer.helpers.text_input_card import create_text_input_card


class PreviewDialogView(DialogView):
    '''AI 修复发送前预览/确认弹窗视图。'''

    def __init__(self, main_window):
        DialogView.__init__(self, main_window)
        self.set_title(_('Send to AI Agent'))
        # 宽度 M 档 600（docs/ui-guidelines.md §6.5）；高度内容驱动。
        self.set_content_width(UIZoomManager.scale_px(600))
        self.set_content_height(UIZoomManager.scale_px(520))

        # HeaderBar 标题（移除默认关闭按钮，左侧已有 Cancel）
        self.headerbar.set_show_start_title_buttons(False)
        self.headerbar.set_show_end_title_buttons(False)

        self.title_widget = Adw.WindowTitle()
        self.title_widget.set_title(_('Send to AI Agent'))
        self.title_widget.set_subtitle('')
        # 副标题是项目目录：中间省略保留首尾，tooltip 显示同一文本。
        ellipsize_window_title_subtitle(self.title_widget)
        self.headerbar.set_title_widget(self.title_widget)

        # 取消按钮（左侧，非 flat）
        self.cancel_button = Gtk.Button(label=_('Cancel'))
        self.cancel_button.set_can_focus(True)
        self.headerbar.pack_start(self.cancel_button)

        # 发送按钮（右侧，suggested-action 强调色）
        self.send_button = Gtk.Button(label=_('Send'))
        self.send_button.add_css_class('suggested-action')
        self.send_button.set_can_focus(True)
        self.headerbar.pack_end(self.send_button)
        # Return 激活主确认（docs/ui-guidelines.md §6.2）。
        self.set_default_widget(self.send_button)

        # 内容：垂直堆叠 prompt TextView + 信任复选框
        content_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=UIZoomManager.scale_px(12))
        content_box.set_margin_top(UIZoomManager.scale_px(12))
        content_box.set_margin_bottom(UIZoomManager.scale_px(12))
        content_box.set_margin_start(UIZoomManager.scale_px(12))
        content_box.set_margin_end(UIZoomManager.scale_px(12))

        # prompt 编辑区（可滚动，monospace）：统一圆角文本输入卡片外观
        self.prompt_buffer = Gtk.TextBuffer()
        self.prompt_view = Gtk.TextView(buffer=self.prompt_buffer)
        a11y.label_widget(self.prompt_view, _('Prompt'))
        self.prompt_view.set_monospace(True)
        self.prompt_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.prompt_scrolled = create_text_input_card(
            self.prompt_view, min_height=280, hexpand=True, vexpand=True,
            text_margin=16)
        content_box.append(self.prompt_scrolled)

        # 「此项目不再提示」开关：Adw.SwitchRow（外包 Adw.PreferencesGroup
        # 形成 boxed list，裸 SwitchRow 在列表外会渲染成无边框浮动行）。
        # 说明文字放标准 subtitle 槽位（原为 tooltip），随主题排版自动换行。
        dont_ask_group = Adw.PreferencesGroup()
        self.dont_ask_switch = Adw.SwitchRow(
            title=_('Don\'t Ask Again for This Project'),
            subtitle=_('Skip future previews for the selected project location. '
                       'You can change its scope or revoke it in '
                       'Preferences → General → AI Settings → Trusted Projects.'))
        dont_ask_group.add(self.dont_ask_switch)
        content_box.append(dont_ask_group)

        self.topbox.append(content_box)

    def set_header(self, title, subtitle):
        '''更新 HeaderBar 标题与副标题。

        Args:
            title: 形如 'Send to opencode (headed)'
            subtitle: 形如 '~/Documents/project'
        '''
        subtitle = path_helpers.collapse_home(subtitle) if subtitle else subtitle
        self.title_widget.set_title(title)
        self.title_widget.set_subtitle(subtitle)
        self.title_widget.set_tooltip_text(subtitle or None)

    def set_prompt(self, prompt_text):
        '''填入预编辑的 prompt。会替换 buffer 全部内容。'''
        self.prompt_buffer.set_text(prompt_text or '')

    def get_prompt(self):
        '''读取用户编辑后的 prompt 全文。'''
        start, end = self.prompt_buffer.get_start_iter(), self.prompt_buffer.get_end_iter()
        return self.prompt_buffer.get_text(start, end, True)

    def set_trust_location(self, path):
        '''Show exactly which location the “don't ask” option remembers.'''
        if path:
            self.dont_ask_switch.set_subtitle(
                _('Future previews will be skipped for this location:\n%s\n'
                  'You can include its subfolders, change its scope, or revoke '
                  'it in Preferences → General → AI Settings → Trusted Projects.')
                % path)

    def set_dont_ask_visible(self, visible):
        '''是否显示「不再提示」开关。

        在已信任目录跳过弹窗的情况下根本不会 present，所以本方法仅用于：
        在某些场景（如临时禁用信任）下隐藏开关行。
        '''
        self.dont_ask_switch.set_visible(visible)

    def is_dont_ask_checked(self):
        return self.dont_ask_switch.get_active()
