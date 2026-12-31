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
gi.require_version('Gdk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Gtk, Gdk, Adw

from setzer.helpers import install_guide, install_prompts, sandbox


class InterpreterMissingDialog(object):

    def __init__(self, main_window, preferences_dialog):
        self.main_window = main_window
        self.preferences_dialog = preferences_dialog

    def run(self, interpreter_name):
        self.setup(interpreter_name)
        self.view.choose(self.main_window, None, self.dialog_process_response)

    def setup(self, interpreter_name):
        # Flatpak 里没有 apt/dnf/pacman 这条路：TeX 不在包里，正确动作是装
        # texlive SDK 扩展。分支号与 manifest 的 add-extensions 一致（
        # test_app_identity 有断言钉住），写错就是「装了 4 GB 仍报找不到」。
        if sandbox.is_flatpak():
            body = _('''NeoSetzer is configured to use "{interpreter}" which seems to be missing in this Flatpak build.

TeX Live is not bundled with the Flatpak package. Install the TeX Live SDK extension (3–4 GB), then restart NeoSetzer:

flatpak install org.freedesktop.Sdk.Extension.texlive//26.08

Or choose a different interpreter in Preferences.''').format(
                interpreter=interpreter_name)
        # 原生构建按宿主系统给安装方式：Windows 走 winget/MiKTeX，macOS 走
        # Homebrew/MacTeX，Linux 保持原有发行版命令。Flatpak 分支在上面提前返回。
        else:
            body = install_guide.interpreter_missing_body(interpreter_name)
        # 两个分支共用同一组响应：无 add_response 的 AlertDialog 一个按钮都
        # 没有，close response 也未注册，模态弹出后无法跳偏好或可靠关闭。
        self.view = Adw.AlertDialog(
            heading=_('LaTeX Interpreter Is Missing'),
            body=body)
        self.view.add_response('cancel', _('Cancel'))
        # 与首选项「未找到解释器」行同款的按钮：复制给 AI Agent 的安装提示词、
        # 打开官方下载页；Flatpak 里两者都不适用（要装 SDK 扩展），只留原有按钮。
        self._download_uri = None
        if not sandbox.is_flatpak():
            self.view.add_response('copy', _('Copy Install Prompt'))
            self._download_label, self._download_uri = install_guide.latex_download_link()
            self.view.add_response('download', self._download_label)
        self.view.add_response('preferences', _('Go to Preferences'))
        self.view.set_response_appearance('preferences', Adw.ResponseAppearance.SUGGESTED)
        self.view.set_default_response('preferences')
        self.view.set_close_response('cancel')

    def dialog_process_response(self, dialog, result):
        response_id = dialog.choose_finish(result)
        if response_id == 'copy':
            clipboard = Gdk.Display.get_default().get_clipboard()
            clipboard.set_content(Gdk.ContentProvider.new_for_value(install_prompts.latex()))
        elif response_id == 'download' and self._download_uri:
            Gtk.show_uri(self.main_window, self._download_uri, Gdk.CURRENT_TIME)
        elif response_id == 'preferences':
            self.preferences_dialog.run()
