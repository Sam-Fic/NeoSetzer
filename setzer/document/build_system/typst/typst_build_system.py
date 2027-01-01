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
# along with this program. If not, see <http://www.gnu.org/licenses/>.

'''Typst 文档的构建系统。

只负责「跑一次 typst compile → 解析结果 → 切预览 PDF / 填日志」。没有
多遍编译、参考文献、SyncTeX 或 PhiTeX 分支；源码↔PDF 同步暂未提供。
外部信号契约与 LaTeX BuildSystem 保持一致，使 Preview / BuildWidget /
状态栏无需分叉。
'''

import os
import sys
import threading
import time
import traceback

from gi.repository import GLib

from setzer.app.service_locator import ServiceLocator
from setzer.document.build_system.query.query import Query
from setzer.document.build_system.typst import builder_build_typst
from setzer.helpers import toast
from setzer.helpers.observable import Observable


class _DisconnectedViewerClient(object):

    connected = False

    def shutdown(self):
        pass


class TypstBuildSystem(Observable):

    def __init__(self, document):
        Observable.__init__(self)
        self.document = document
        self.settings = ServiceLocator.get_settings()

        self.build_state = 'idle'
        self.build_mode = 'build'
        self.build_time = None
        self.last_build_start_time = None
        self.document_has_been_built = False
        self.is_auto_build = False
        # Typst 起不来时 toast 是唯一反馈；每次自动构建都发会复读，只提示
        # 一次。引擎能跑起来后重置。
        self._interpreter_error_notified = False

        self.build_log_data = {'items': list(), 'error_count': 0,
                               'warning_count': 0, 'badbox_count': 0}
        self.build_log_mtime = None

        self.active_query = None
        self.builder = builder_build_typst.BuilderBuildTypst()
        self.builders = dict()
        self.can_sync = False
        self.has_synctex_file = False
        self.forward_sync_arguments = None
        # Preview 的 PhiTeX 分支会读它；Typst 永远未连接。
        self.viewer_client = _DisconnectedViewerClient()

    # ---- 生命周期 --------------------------------------------------------

    def shutdown(self):
        self.active_query = None
        self.stop_building(notify=False)

    def recover_if_stalled(self):
        if self.build_state != 'building_in_progress':
            return False
        if self.active_query is not None and not self.active_query.is_done():
            return False
        if self.builder.process is not None:
            return False
        self.show_build_state('')
        self.change_build_state('idle')
        return True

    # ---- 状态 ------------------------------------------------------------

    def change_build_state(self, state):
        self.build_state = state
        if state == 'building_in_progress':
            self.last_build_start_time = time.time()
        self.add_change_code('build_state_change', self.build_state)

    def get_build_state(self):
        return self.build_state

    def show_build_state(self, message):
        self.add_change_code('build_state', message)

    def set_build_mode(self, mode):
        self.build_mode = mode

    def get_build_mode(self):
        return self.build_mode

    # ---- 构建 ------------------------------------------------------------

    def build_and_forward_sync(self, active_document=None):
        self.build()

    def build(self):
        if self.document.filename is None:
            return
        query = Query(self.document.get_filename()[:])
        query.jobs = ['build_typst']
        self.add_query(query)

    def add_query(self, query):
        self.stop_building(notify=False)
        self.active_query = query
        self.change_build_state('building_in_progress')
        threading.Thread(target=self._execute_query, args=(query,), daemon=True).start()

    def _execute_query(self, query):
        try:
            self.builder.run(query)
        except Exception:
            print('NeoSetzer: typst build crashed for {}:'.format(
                getattr(self.document, 'filename', None)), file=sys.stderr)
            traceback.print_exc()
            with query.build_result_lock:
                query.build_result = {'error': 'interpreter_not_working',
                                      'error_arg': 'typst'}
        finally:
            query.mark_done()
            GLib.idle_add(self._on_query_done, query)

    def stop_building(self, notify=True):
        if self.active_query is not None:
            self.active_query.jobs = []
            self.active_query = None
        self.builder.stop_running()
        if notify:
            self.show_build_state('')
            self.change_build_state('building_to_stop')
            # 进程已被 kill，下一次事件循环即可回到 idle；没有 worker 会再
            # 调度 _on_query_done，所以这里直接安排收尾。
            GLib.idle_add(self._finish_stop)

    def _finish_stop(self):
        if self.build_state == 'building_to_stop':
            self.change_build_state('idle')
        return False

    def _on_query_done(self, query):
        if self.active_query is not query:
            if self.build_state == 'building_to_stop':
                self.change_build_state('idle')
            return False
        try:
            self.parse_result(query.get_build_result())
        finally:
            self.active_query = None
            self.change_build_state('idle')
        return False

    def parse_result(self, result_blob):
        if result_blob is None:
            return
        if result_blob.get('error') == 'interpreter_missing':
            self.show_build_state('')
            self.change_build_state('idle')
            self._notify_interpreter_error(
                _('Typst was not found. Install typst or set its path in Preferences.'))
            return
        if result_blob.get('error') == 'interpreter_not_working':
            self.show_build_state('error')
            self.change_build_state('idle')
            self._notify_interpreter_error(_('Typst could not be started'))
            return

        pdf_filename = result_blob.get('pdf_filename')
        if pdf_filename is not None:
            preview = getattr(self.document, 'preview', None)
            if preview is not None:
                preview.set_pdf_filename(pdf_filename)
            self.document.add_change_code('pdf_updated')
        else:
            preview = getattr(self.document, 'preview', None)
            if preview is not None and preview.poppler_document is not None:
                preview.set_pdf_is_stale(True)

        self.set_build_log_items(result_blob.get('log_messages') or {})
        self.build_time = (time.time() - self.last_build_start_time
                           if self.last_build_start_time else None)
        self.document_has_been_built = True
        self.set_has_synctex_file(False)
        # 预览用 Tinymist 自带的 Web 页面：它一加载完成就能双向跳转，
        # can_sync 由 TypstWebPreview 驱动（见 update_can_sync）。

        self._interpreter_error_notified = False
        error_count = self.get_error_count()
        self.show_build_state('error' if error_count > 0 else 'success')
        self.invalidate_build_log()

        try:
            ServiceLocator.get_workspace().set_build_log()
        except (AttributeError, TypeError):
            pass

    def _notify_interpreter_error(self, message):
        '''引擎故障只提示一次：这条路径没有弹窗或日志可看，toast 是唯一
        反馈，但每轮自动构建都发就成了复读。'''
        if self._interpreter_error_notified:
            return
        self._interpreter_error_notified = True
        toast.show(message, timeout=5, key='typst_interpreter_error')

    # ---- 日志 / 诊断 ------------------------------------------------------

    def set_build_log_items(self, log_items):
        build_log_items = list()
        error_count = 0
        warning_count = 0
        badbox_count = 0
        main_filename = self.document.filename

        for filename, items in log_items.items():
            error_count += len(items.get('error', ()))
            warning_count += len(items.get('warning', ()))
            badbox_count += len(items.get('badbox', ()))
            for type_name, key in (('Error', 'error'), ('Warning', 'warning'),
                                   ('Badbox', 'badbox')):
                for item in items.get(key, ()):
                    build_log_items.append(
                        (type_name, 'Typst', filename, item[1], item[2]))

        self.build_log_data = {
            'items': build_log_items,
            'error_count': error_count,
            'warning_count': warning_count,
            'badbox_count': badbox_count,
        }
        try:
            self.build_log_mtime = os.path.getmtime(main_filename)
        except (OSError, TypeError):
            self.build_log_mtime = None

        workspace = ServiceLocator.get_workspace()
        if workspace is not None:
            for document in getattr(workspace, 'open_documents', ()):
                if getattr(document, 'is_typst_document', None) and document.is_typst_document():
                    try:
                        document.update_build_diagnostics()
                    except Exception:
                        pass

    def invalidate_build_log(self):
        self.add_change_code('build_log_update')

    def get_error_count(self):
        return self.build_log_data['error_count']

    def get_warning_count(self):
        return self.build_log_data['warning_count']

    def get_badbox_count(self):
        return self.build_log_data['badbox_count']

    # ---- 同步能力 --------------------------------------------------------

    def set_has_synctex_file(self, has_synctex_file):
        # Typst 没有 SyncTeX 文件；保留方法以兼容 Preview 的调用。
        self.has_synctex_file = False
        self.update_can_sync()

    def update_can_sync(self, *params):
        '''由 TypstWebPreview 的 pdf_changed 驱动：页面加载完成后即可同步。'''
        preview = getattr(self.document, 'preview', None)
        available = bool(getattr(preview, 'can_sync', False))
        if self.can_sync != available:
            self.can_sync = available
            self.add_change_code('can_sync_changed', self.can_sync)

    def synctex_is_fresh(self):
        # Preview 的 LaTeX 分支用这个门控；Typst 没有 SyncTeX，返回 True
        # 不会阻断任何 Typst 路径。
        return True

    def can_forward_sync(self):
        # 与 LaTeX BuildSystem 同签名：Typst 的前向同步能力由 WebPreview
        # 决定，没有 synctex/origins 两条通道之分。
        return bool(self.can_sync)

    def is_phitex_live_build(self, text=None):
        return False

    def _phitex_synctex_lines_unreliable(self):
        return False

    def query_origin_position(self, page, x, y):
        return None

    # ---- BuildWidget / 菜单兼容接口 --------------------------------------

    def get_effective_interpreter(self, text=None):
        return 'typst'

    def get_configured_interpreter(self, project_data=None):
        return 'typst'

    def describe_interpreter(self, text=None):
        # 与 BuildSystem.describe_interpreter 同签名：文档属性等共用界面按
        # (引擎, 来源) 解包。Typst 没有可选解释器链，来源留空。
        return 'typst', None

    def describe_interpreter_fallback(self):
        # ShortcutsBar 对所有文档无条件查询该接口；Typst 没有每文档覆盖。
        return None

    def get_active_profile_name(self):
        return None

    def set_latex_interpreter(self, value):
        pass

    def set_forward_sync_arguments(self, active_document):
        self.forward_sync_arguments = active_document

    def forward_sync(self, active_document):
        # 编辑器 → 预览的滚动依赖 Tinymist 的源码位置反查；嵌入式 WebView
        # 下该反查返回空（见 TypstWebPreview.can_sync 的说明），因此不提供。
        pass

    def set_synctex_position(self, document, position):
        pass
