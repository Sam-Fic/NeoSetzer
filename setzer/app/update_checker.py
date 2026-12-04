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

'''自更新检查的 GTK 侧薄壳：线程、节流状态、独立更新页面与提示。

网络与版本逻辑全在 gi-free 的 helpers/update_check.py；这里只负责在主
线程更新界面。应用退出时在途请求是 daemon 线程，结果回调有异常兜底。
'''

import threading
import time

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import GLib

from setzer.app.service_locator import ServiceLocator
from setzer.helpers import toast
from setzer.helpers.update_check import (
    RELEASES_URL,
    fetch_latest_release,
    is_newer,
    should_check,
)


class UpdateChecker(object):

    def __init__(self, main_window, settings):
        self.main_window = main_window
        self.settings = settings
        self._in_flight = False
        self._request_from_page = False
        self._started = False
        # 只保存"确实比当前版本新"的发布信息，用于菜单标记与 toast 快捷入口。
        self._latest = None
        self._notified_version = self._get_state('notified_version')
        self._page = None
        self._page_open = False

    def _get_state(self, key):
        value = self.settings.get_value('updates', key)
        return value if isinstance(value, str) else ''

    def _current_version(self):
        return ServiceLocator.get_setzer_version() or ''

    def _is_skipped(self, version):
        skipped = self._get_state('skipped_version')
        return bool(skipped) and not is_newer(version, skipped)

    def start(self):
        '''启动时先点亮缓存标记，再按节流决定是否发请求。'''
        if self._started:
            return
        self._started = True

        cached = self._get_state('latest_version')
        if cached and is_newer(cached, self._current_version()):
            self._latest = {
                'version': cached,
                'url': self._get_state('latest_url') or RELEASES_URL,
            }
            # 被跳过的版本不留标记，但保留缓存，手动检查仍可立即查看。
            if not self._is_skipped(cached):
                self._set_menu_marker(cached)
                self._notify(self._latest)

        if should_check(int(time.time()),
                        self.settings.get_value('updates', 'last_success'),
                        self.settings.get_value('updates', 'last_attempt')):
            self.check(manual=False)

    def check(self, manual=False):
        '''菜单/命令面板入口：manual 立即打开页面并显示“检查中”。'''
        if manual:
            self._open_page(show_cached=False)
        elif not self._in_flight:
            self._start_request(manual=False)

    def _open_page(self, show_cached=False):
        page = self._get_page()
        if page is None:
            return
        if self._page_open:
            page.present(self.main_window)
            return

        self._page_open = True
        if show_cached and self._latest is not None:
            page.show_available(self._latest['version'], self._latest['url'],
                                self._current_version())
            self._mark_notified(self._latest['version'])
        else:
            page.show_checking()
            if not self._in_flight:
                self._start_request(manual=True)
        try:
            page.present(self.main_window)
        except Exception:
            self._page_open = False

    def _get_page(self):
        if self._page is None:
            try:
                from setzer.dialogs.dialog_locator import DialogLocator
                page = DialogLocator.get_dialog('update_page')
                page.set_handlers(self._on_page_check, self._on_page_skip)
                page.connect('closed', self._on_page_closed)
                self._page = page
            except Exception:
                self._page = None
        return self._page

    def _on_page_check(self):
        page = self._page
        if page is None:
            return
        page.show_checking()
        if not self._in_flight:
            self._start_request(manual=True)

    def _on_page_skip(self, version):
        self.settings.set_value('updates', 'skipped_version', version)
        if self._latest is not None and self._latest['version'] == version:
            self._latest = None
            self._set_menu_marker(None)

    def _on_page_closed(self, dialog=None):
        self._page_open = False

    def _start_request(self, manual):
        self._in_flight = True
        self._request_from_page = manual
        threading.Thread(target=self._fetch_worker, daemon=True,
                         name='update-check').start()

    def _fetch_worker(self):
        try:
            release = fetch_latest_release(
                user_agent='NeoSetzer/' + (self._current_version() or 'unknown'))
        except Exception:
            release = None
        GLib.idle_add(self._on_result, release)

    def _on_result(self, release):
        self._in_flight = False
        manual = self._request_from_page
        self._request_from_page = False

        now = int(time.time())
        self.settings.set_value('updates', 'last_attempt', now)

        try:
            if release is None:
                if self._page_open and self._page is not None:
                    url = self._latest['url'] if self._latest is not None else None
                    self._page.show_error(url)
                return False

            self.settings.set_value('updates', 'last_success', now)
            self.settings.set_value('updates', 'latest_version', release['version'])
            self.settings.set_value('updates', 'latest_url', release['url'])

            if not is_newer(release['version'], self._current_version()):
                self._latest = None
                self._set_menu_marker(None)
                if self._page_open and self._page is not None:
                    self._page.show_up_to_date(self._current_version())
                return False

            self._latest = {'version': release['version'], 'url': release['url']}
            skipped = self._is_skipped(release['version'])
            if self._page_open and self._page is not None:
                self._page.show_available(release['version'], release['url'],
                                          self._current_version())
                self._mark_notified(release['version'])
                self._set_menu_marker(None if skipped else release['version'])
                return False

            if skipped:
                self._set_menu_marker(None)
                return False

            self._set_menu_marker(release['version'])
            if manual:
                # 用户已经关掉页面，说明这次检查是他主动取消的：只留标记。
                return False
            self._notify(release)
        except Exception:
            # 窗口销毁/应用退出期间主线程回调仍可能被调度；不能让清理路径崩。
            pass
        return False

    def _mark_notified(self, version):
        if self._notified_version == version:
            return
        self._notified_version = version
        self.settings.set_value('updates', 'notified_version', version)

    def _notify(self, release):
        if self._notified_version == release['version']:
            return
        # 模态 sheet 打开时 toast 会被压在下面，只保留菜单标记。
        try:
            visible_dialog = getattr(self.main_window, 'get_visible_dialog', None)
            if callable(visible_dialog) and visible_dialog() is not None:
                return
        except Exception:
            pass

        message = _('NeoSetzer {version} is available.').format(
            version=release['version'])
        shown = toast.show(
            message, timeout=8,
            button_label=_('View Update'),
            on_button_clicked=lambda: self._open_page(show_cached=True))
        if shown:
            self._mark_notified(release['version'])

    def _set_menu_marker(self, version):
        try:
            hamburger = getattr(getattr(self.main_window, 'headerbar', None),
                                'hamburger', None)
            if hamburger is not None:
                hamburger.set_update_available(version)
        except Exception:
            pass