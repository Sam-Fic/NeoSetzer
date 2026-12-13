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

import urllib.parse

import gi
gi.require_version('Adw', '1')
gi.require_version('Gtk', '4.0')
gi.require_version('Gdk', '4.0')
from gi.repository import Adw, Gdk

from setzer.helpers import uri_launcher

from setzer.app.service_locator import ServiceLocator
from setzer.widgets.search_highlight import escape_markup


class BuildingFailedDialog(object):

    def __init__(self, main_window, preferences_dialog, workspace):
        self.main_window = main_window
        self.preferences_dialog = preferences_dialog
        self.workspace = workspace
        self.error_message = None

    def run(self, error_message):
        self.error_message = error_message
        self.setup(error_message)
        self.view.choose(self.main_window, None, self.dialog_process_response)

    def setup(self, error_message):
        self.view = Adw.AlertDialog(
            heading=_('Building the Document Failed'),
            body=_('''The build process ended unexpectedly returning "{error_message}".

You can open the build log for more details, copy the error message, or search the web for a solution.''').format(error_message=error_message))
        # 响应顺序：Copy / Search / Preferences / Cancel / Show Build Log。
        # "Show Build Log" 设为默认（Enter）且高亮（SUGGESTED），直接打开已有的
        # build_log 弹窗——比"Go to Preferences"更实用。Copy / Search / Preferences
        # 关闭对话框后执行；Show Build Log 关闭本对话框后打开 build_log 弹窗。
        self.view.add_response('copy', _('Copy Error'))
        self.view.add_response('search', _('Search Online'))
        self.view.add_response('preferences', _('Go to Preferences'))
        self.view.add_response('cancel', _('Cancel'))
        self.view.add_response('build_log', _('Show Build Log'))
        self.view.set_response_appearance('build_log', Adw.ResponseAppearance.SUGGESTED)
        self.view.set_default_response('build_log')
        self.view.set_close_response('cancel')

    def dialog_process_response(self, dialog, result):
        response_id = dialog.choose_finish(result)
        if response_id == 'copy':
            clipboard = Gdk.Display.get_default().get_clipboard()
            clipboard.set(self.error_message or '')
            self._show_toast(_('Error message copied to clipboard'))
        elif response_id == 'search':
            # 用 Google 搜索错误消息（URL 编码避免特殊字符破坏 URL）。
            # 走 uri_launcher：沙盒里 Gio.AppInfo 看不到宿主的浏览器。
            query = urllib.parse.quote(self.error_message or '')
            url = 'https://www.google.com/search?q=' + query
            uri_launcher.open_uri(url, self.main_window)
        elif response_id == 'preferences':
            self.preferences_dialog.run()
        elif response_id == 'build_log':
            self.workspace.set_show_build_log(True)

    def _show_toast(self, text):
        main_window = ServiceLocator.get_main_window()
        if hasattr(main_window, 'toast_overlay'):
            # 编译输出常含 `<` `&`，toast 标题按 markup 解析，需转义。
            toast = Adw.Toast.new(escape_markup(text))
            toast.set_timeout(3)
            main_window.toast_overlay.add_toast(toast)
