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

'''独立的更新页面：检查中 / 有新版 / 已是最新 / 失败四种状态。

页面只负责展示与按钮，网络与节流状态由 setzer/app/update_checker.py 管理。
注意 Adw.Dialog 不是 Gtk.Window，文件选择器等 API 不能直接拿它当父窗口。
'''

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gio, Gtk

from setzer.helpers import animation_prefs, toast
from setzer.helpers.update_check import RELEASES_URL, version_key


def display_version(value):
    '''把裸版本号 ``91`` 显示成 ``v91``；非版本文本原样返回。'''
    if version_key(value):
        return 'v' + value.strip().lstrip('vV')
    return value or ''


class UpdatePageDialog(Adw.Dialog):
    '''更新检查的独立页面。'''

    def __init__(self, main_window):
        Adw.Dialog.__init__(self)
        self.main_window = main_window
        self._on_check = None
        self._on_skip = None
        self._version = ''
        self._url = RELEASES_URL

        self.set_title(_('Check for Updates'))
        # M 档 600（docs/ui-guidelines.md §6.5）；420 给 compact StatusPage
        # 的图标 + 标题 + 说明 + 按钮留出稳定高度，避免状态切换时窗口跳动。
        self.set_content_width(600)
        self.set_content_height(420)

        self._build()

    def set_handlers(self, on_check, on_skip):
        self._on_check = on_check
        self._on_skip = on_skip

    def show_checking(self):
        self.stack.set_visible_child_name('checking')

    def show_available(self, version, url, current):
        self._version = version
        self._url = url or RELEASES_URL
        self._set_state(
            'dialog-information-symbolic',
            _('NeoSetzer {version} is available').format(version=version),
            _('You are using {current}. Open the GitHub Releases page to '
              'download the new version.').format(
                  current=display_version(current)))
        self._add_available_buttons()

    def show_up_to_date(self, current):
        self._version = ''
        self._url = RELEASES_URL
        self._set_state(
            'emblem-ok-symbolic',
            _('NeoSetzer is up to date'),
            _('You are using the latest version ({current}).').format(
                current=display_version(current)))
        self._add_check_button(_('Check Again'))

    def show_error(self, url=None):
        if url:
            self._url = url
        self._set_state(
            'dialog-error-symbolic',
            _('Could not check for updates'),
            _('Check your internet connection and try again.'))
        self._add_error_buttons()

    def _build(self):
        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        # 自建 headerbar 的 Adw.Dialog：禁用默认 X，只保留一个手动关闭入口。
        header.set_show_end_title_buttons(False)
        close_button = Gtk.Button(label=_('Close'))
        close_button.connect('clicked', lambda button: self.close())
        header.pack_start(close_button)
        header.set_title_widget(Adw.WindowTitle(title=_('Check for Updates')))
        toolbar.add_top_bar(header)

        # 页面内的失败提示必须弹在弹窗自己这一层，主窗口的 toast 会被
        # 模态 sheet 盖住（见 tests/python/test_dialog_toast_host.py）。
        self.toast_overlay = Adw.ToastOverlay()
        self.toast_overlay.set_hexpand(True)
        self.toast_overlay.set_vexpand(True)
        self.toast_overlay.set_child(toolbar)
        self.set_child(self.toast_overlay)

        self.stack = Gtk.Stack()
        self.stack.set_vexpand(True)
        self.stack.set_hexpand(True)
        animation_prefs.set_transition(
            self.stack, Gtk.StackTransitionType.CROSSFADE, 150)
        toolbar.set_content(self.stack)

        self.stack.add_named(self._build_checking_page(), 'checking')
        self.stack.add_named(self._build_result_page(), 'result')
        self.stack.set_visible_child_name('checking')

    def _build_checking_page(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_halign(Gtk.Align.CENTER)
        box.set_valign(Gtk.Align.CENTER)
        box.set_hexpand(True)
        box.set_vexpand(True)
        box.set_margin_top(12)
        box.set_margin_bottom(12)
        box.set_margin_start(12)
        box.set_margin_end(12)

        spinner = Adw.Spinner()
        spinner.set_size_request(32, 32)
        spinner.set_halign(Gtk.Align.CENTER)
        box.append(spinner)

        title = Gtk.Label(label=_('Checking for updates…'))
        title.add_css_class('title-2')
        box.append(title)

        description = Gtk.Label(
            label=_('Looking for the latest release on GitHub.'))
        description.add_css_class('dimmed')
        description.set_wrap(True)
        description.set_justify(Gtk.Justification.CENTER)
        description.set_max_width_chars(40)
        box.append(description)
        return box

    def _build_result_page(self):
        self.status_page = Adw.StatusPage()
        self.status_page.add_css_class('compact')
        self.status_page.set_vexpand(True)
        self.button_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.button_box.set_halign(Gtk.Align.CENTER)
        self.status_page.set_child(self.button_box)
        return self.status_page

    def _set_state(self, icon_name, title, description):
        self.status_page.set_icon_name(icon_name)
        self.status_page.set_title(title)
        self.status_page.set_description(description)
        self._clear_buttons()
        self.stack.set_visible_child_name('result')

    def _clear_buttons(self):
        child = self.button_box.get_first_child()
        while child is not None:
            self.button_box.remove(child)
            child = self.button_box.get_first_child()

    def _add_check_button(self, label):
        button = Gtk.Button(label=label)
        button.add_css_class('suggested-action')
        button.connect('clicked', self._on_check_clicked)
        self.button_box.append(button)

    def _add_available_buttons(self):
        open_button = Gtk.Button(label=_('Open Releases Page'))
        open_button.add_css_class('suggested-action')
        open_button.set_hexpand(True)
        open_button.connect('clicked', self._on_open_clicked)
        self.button_box.append(open_button)

        secondary = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        secondary.set_homogeneous(True)
        check_button = Gtk.Button(label=_('Check Again'))
        check_button.connect('clicked', self._on_check_clicked)
        skip_button = Gtk.Button(label=_('Skip This Version'))
        skip_button.connect('clicked', self._on_skip_clicked)
        secondary.append(check_button)
        secondary.append(skip_button)
        self.button_box.append(secondary)

    def _add_error_buttons(self):
        retry_button = Gtk.Button(label=_('Try Again'))
        retry_button.add_css_class('suggested-action')
        retry_button.connect('clicked', self._on_check_clicked)
        self.button_box.append(retry_button)

        open_button = Gtk.Button(label=_('Open Releases Page'))
        open_button.set_hexpand(True)
        open_button.connect('clicked', self._on_open_clicked)
        self.button_box.append(open_button)

    def _on_check_clicked(self, button):
        if self._on_check is not None:
            self._on_check()

    def _on_skip_clicked(self, button):
        if self._on_skip is not None:
            self._on_skip(self._version)
        self.close()

    def _on_open_clicked(self, button):
        try:
            opened = Gio.AppInfo.launch_default_for_uri(self._url, None)
        except Exception:
            opened = False
        if not opened:
            toast.show(_('Could not open the releases page.'), timeout=5,
                       overlay=self.toast_overlay)