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

from gi.repository import GLib

import sys
import threading
import time, re, difflib, unicodedata, os, traceback

from setzer.app.service_locator import ServiceLocator
from setzer.dialogs.dialog_locator import DialogLocator
from setzer.app.latex_db import LaTeXDB
from setzer.settings.document_settings import DocumentSettings
import setzer.document.build_system.builder.builder_build_latex as builder_build_latex
import setzer.document.build_system.builder.builder_build_bibtex as builder_build_bibtex
import setzer.document.build_system.builder.builder_build_biber as builder_build_biber
import setzer.document.build_system.builder.builder_build_makeindex as builder_build_makeindex
import setzer.document.build_system.builder.builder_build_glossaries as builder_build_glossaries
import setzer.document.build_system.builder.builder_forward_sync as builder_forward_sync
import setzer.document.build_system.builder.builder_backward_sync as builder_backward_sync
import setzer.document.build_system.phitex_session.phitex_session as phitex_session
from setzer.document.build_system.phitex_session import viewer_socket
from setzer.helpers import viewer_protocol
import setzer.document.build_system.shadow_synctex.shadow_synctex as shadow_synctex
import setzer.document.build_system.query.query as query
from setzer.document.change_highlight.change_highlight import ChangeHighlight
from setzer.document.diff_view.diff_review import DiffReview
from setzer.document.magic_comments import parse_magic_comments
from setzer.helpers import toast
from setzer.helpers.observable import Observable
from setzer.helpers.sync_debug import sync_debug as _sync_debug
from setzer.helpers.synctex_folder import synctex_folder
from setzer.helpers.synctex_line_repair import repair_line
from setzer.ai_fix import source_blocks
from setzer.project.build_configuration import ProjectBuildConfiguration


class BuildSystem(Observable):

    # 自动构建（PhiTeX live 每 150ms 一轮）下，文档状态文件不再每轮都
    # 同步 JSON + fsync 落盘：尾随防抖到构建真正安静后再写一次（diff 基线
    # 正文也在这份 JSON 里，大文档每轮序列化会明显拖慢打字）。
    DOCUMENT_STATE_SAVE_DELAY_MS = 1000
    # 构建后堆归还延迟（秒）：等预览渲染队列消化完再 malloc_trim。
    HEAP_TRIM_DELAY_S = 3

    def __init__(self, document):
        Observable.__init__(self)
        self.document = document
        self.settings = ServiceLocator.get_settings()
        # 每文档 LaTeX 解释器覆盖：None 表示跟随全局 preferences['latex_interpreter']。
        # 由 DocumentSettings 从文档状态文件加载/保存（见 document_settings.py）。
        self.latex_interpreter = None
        self.active_query = None
        # 增量编译的改动高亮（仅 PhiTeX live 路径实际会用到，见 parse_result）。
        self.change_highlight = ChangeHighlight(document)
        # 文档变更审阅视图（Diff，PhiTeX session compare，仅 PhiTeX live 路径）。
        self.diff_review = DiffReview(document, self)
        # viewer WS 元数据通道（仅 PhiTeX live 路径）：页内容 hash 表与
        # origins 反查走这根管子。生命周期在本类（主线程对象）：每轮 live
        # 构建 ensure_endpoint 对齐 watch 的 viewer URL，非 live/关文档一律
        # 断开。协议纯逻辑在 helpers/viewer_protocol.py。
        self.viewer_client = viewer_socket.create_viewer_client(
            self._on_viewer_page_hashes)
        # is_phitex_live_build 的 1s 缓存，见该方法与 invalidate_phitex_live_cache。
        self._phitex_live_cache = None
        # 相关偏好（latex_interpreter / phitex_live_build）一改就作废缓存，
        # 否则最长要等一秒才反映新引擎（auto_build 与构建命令拼装都读它）。
        self.settings.connect('settings_changed', self.invalidate_phitex_live_cache)
        # 影子 synctex 开关：关→停运行器并恢复 phitex gz；开→唤醒重跑。
        self.settings.connect('settings_changed', self._on_shadow_synctex_setting_changed)
        # synctex_is_fresh 的短 TTL 缓存：mapper 逐行修复会高频问它，
        # 每次都重算指纹（哈希上百个文件）会把后台线程拖慢。
        self._synctex_fresh_cache = None

        # possible states: idle, ready_for_building
        # building_in_progress, building_to_stop
        self.build_state = 'idle'

        # possible values: build, forward_sync, build_and_forward_sync
        self.build_mode = 'build_and_forward_sync'

        # 标记本次构建是否由自动构建（AutoBuild）触发。auto_build.on_timer
        # 在调用 build_and_forward_sync 前置 True；actions.build / save_and_build
        # 等手动入口置 False。build_log.update_items 据此选择 auto_build_autoshow_log
        # 或 autoshow_build_log 阈值——两条构建路径各自决定是否弹日志。
        self.is_auto_build = False
        # 自动构建下引擎故障的 toast 只提示一次（弹窗被抑制时它是唯一反馈）；
        # 引擎恢复并产出日志后重置。
        self._auto_build_error_notified = False
        # 延后的文档状态写盘 / 堆归还定时器（尾随防抖，见 _consume_build_result）。
        self._document_state_save_source_id = None
        self._heap_trim_source_id = None
        # PhiTeX live：上一次构建结果对应的 session 构建号，以及它是否与 session
        # 最新状态不同步（见 _note_phitex_result_freshness）。
        self.last_phitex_build_number = None
        self.phitex_result_stale = False

        self.document_has_been_built = False
        self.build_time = None
        self.last_build_start_time = None

        self.has_synctex_file = False
        # 上一次真正跑构建用的引擎。PhiTeX 的 .synctex.gz 行号不可靠
        # （见 synctex_line_repair），反查时要据此决定是否按 PDF 文本纠正。
        self.last_build_interpreter = None
        self.backward_sync_data = None
        self.forward_sync_arguments = None
        self.can_sync = False
        self.update_can_sync()

        self.build_log_data = {'items': list(), 'error_count': 0, 'warning_count': 0, 'badbox_count': 0}

        # 构建时刻 .tex 文件的 mtime，用于会话恢复时判断诊断行号是否仍有效：
        # 若文件自该次构建后未改动，则恢复高亮；否则行号可能错位，留待下次编译重建。
        self.build_log_mtime = None

        self.builders = dict()
        self.builders['build_latex'] = builder_build_latex.BuilderBuildLaTeX()
        self.builders['build_bibtex'] = builder_build_bibtex.BuilderBuildBibTeX()
        self.builders['build_biber'] = builder_build_biber.BuilderBuildBiber()
        self.builders['build_makeindex'] = builder_build_makeindex.BuilderBuildMakeindex()
        self.builders['build_glossaries'] = builder_build_glossaries.BuilderBuildGlossaries()
        self.builders['forward_sync'] = builder_forward_sync.BuilderForwardSync()
        self.builders['backward_sync'] = builder_backward_sync.BuilderBackwardSync()

    def _project_build_data(self):
        '''Return validated project settings for this document, if any.

        Loading a malformed project file must never stop a build; the
        configuration service returns an all-``None`` dictionary in that case.
        The returned dict also carries ``active_profile`` and ``tasks`` so the
        build pipeline and UI can reflect the active named profile.
        '''
        if self.document.filename is None:
            return None, {}
        configuration = ProjectBuildConfiguration.discover(self.document.filename)
        if configuration is None:
            return None, {}
        return configuration, configuration.load()

    def get_active_profile_name(self):
        '''Name of the active build profile for the current document, or None.'''
        configuration, project_data = self._project_build_data()
        if configuration is None:
            return None
        return project_data.get('active_profile')

    @staticmethod
    def _tasks_to_jobs(tasks, follow_with_forward_sync=False):
        '''Map an ordered task list to internal builder job names.

        Only whitelisted task types are accepted (see
        ProjectBuildConfiguration.ALLOWED_TASK_TYPES); anything else is skipped.
        This is the single point that turns a profile's declared steps into the
        trusted builder pipeline — no arbitrary command is ever introduced.
        '''
        job_for_task = {
            'latex': 'build_latex',
            'bibtex': 'build_bibtex',
            'biber': 'build_biber',
            'makeindex': 'build_makeindex',
            'glossaries': 'build_glossaries',
        }
        jobs = []
        for task in tasks:
            job = job_for_task.get(task)
            if job is not None:
                jobs.append(job)
        if not jobs:
            jobs.append('build_latex')
        if follow_with_forward_sync:
            jobs.append('forward_sync')
        return jobs

    def _effective_build_value(self, preference_key, project_data,
                               project_key=None):
        '''Resolve document override > project configuration > global setting.'''
        return self._effective_build_value_with_source(
            preference_key, project_data, project_key)[0]

    def _effective_build_value_with_source(self, preference_key, project_data,
                                           project_key=None,
                                           include_document_override=True):
        '''同上，并返回取值来源（document / project / global）。

        include_document_override=False 跳过每文档覆盖（document / project /
        global 链只剩后两档）：文档菜单要标出「清除本文档覆盖后会落到
        哪」，不能把文档自己那层算进去。
        '''
        if include_document_override:
            override = DocumentSettings.get_document_override(
                self.document, preference_key)
            if override is not None:
                return override, 'document'
        project_value = project_data.get(project_key or preference_key)
        if project_value is not None:
            return project_value, 'project'
        return self.settings.get_value('preferences', preference_key), 'global'

    def _set_query_build_data(self, query_obj, text, interpreter, use_latexmk,
                              output_chain, additional_arguments, do_cleanup,
                              enable_synctex, project_configuration,
                              project_data, phitex_engine='auto'):
        query_obj.build_data['text'] = text
        query_obj.build_data['latex_interpreter'] = interpreter
        query_obj.build_data['phitex_engine'] = phitex_engine
        query_obj.build_data['use_latexmk'] = use_latexmk
        query_obj.build_data['output_chain'] = output_chain
        query_obj.build_data['additional_arguments'] = additional_arguments
        query_obj.build_data['do_cleanup'] = do_cleanup
        query_obj.build_data['enable_synctex'] = enable_synctex
        query_obj.build_data['output_directory'] = (
            project_configuration.effective_path(project_data['output_directory'])
            if project_configuration is not None
            and project_data.get('output_directory') else None)
        # 输出目录的信任边界：建构建/清理阶段据此复核 realpath，防止构建期间
        # 有人把项目内的输出目录换成指向项目外的符号链接。
        query_obj.build_data['project_root'] = (
            project_configuration.folder if project_configuration is not None
            else None)
        query_obj.build_data['bibliography_backend'] = (
            project_data.get('bibliography_backend') or 'auto')

    def shutdown(self):
        '''文档关闭时由 workspace.remove_document 调用。
        取消延后的写盘/堆归还定时器并置 active_query=None，使任何在途的
        worker 完成回调（_on_query_done）走 `is not query` 守卫被丢弃。

        同时结束本文档的 PhiTeX 常驻 watch——它不随 builder 对象一起消失，
        不显式 stop 就会在关掉文档后继续占着内存里的增量图。stop 是一条
        ~6ms 的子进程调用，放到后台线程，避免批量关文档（退出应用）时
        主线程被串起来卡一下。在途 worker 若撞上 session 已死，会自行退回
        一次性 `phitex build`（见 run_via_phitex_session 的 False 分支）。'''
        # 取消延后的文档状态写盘与堆归还：回调可能碰已销毁的文档/预览。
        for timer_attribute in ('_document_state_save_source_id',
                                '_heap_trim_source_id'):
            source_id = getattr(self, timer_attribute, None)
            if source_id is not None:
                try:
                    GLib.source_remove(source_id)
                except Exception:
                    pass
                setattr(self, timer_attribute, None)
        # 关文档时也要真的停掉在途构建（含 PhiTeX 在途 wait / 传统引擎进程），
        # 不只是丢弃结果：否则子进程会在文档销毁后继续写文件。
        self.stop_building(notify=False)
        # 在途的改动高亮查询结束时用 idle_add 回主线程动 preview，而 preview 正
        # 随文档销毁——先立牌子让它自己放弃（见 ChangeHighlight.shutdown）。
        self.change_highlight.shutdown()
        # DiffReview 同理（在途 compare 的回调也走 idle_add），并顺手停掉
        # JOB-diff 旁路构建——它常驻 watch 内存，watch 本身可能还要留。
        self.diff_review.shutdown()
        # viewer WS 通道随文档销毁永久关闭（在途 origins 回调一并作废）。
        try:
            self.viewer_client.shutdown()
        except Exception:
            pass
        try:
            self.settings.disconnect('settings_changed', self.invalidate_phitex_live_cache)
            self.settings.disconnect('settings_changed', self._on_shadow_synctex_setting_changed)
        except Exception:
            pass
        builder = self.builders.get('build_latex')
        if builder is not None and (builder.phitex_session is not None
                                    or builder.shadow_runner is not None):
            threading.Thread(target=builder.stop_phitex_session, daemon=True).start()

    def change_build_state(self, state):
        self.build_state = state

        if self.build_mode in ['build', 'build_and_forward_sync']:
            if state == 'building_in_progress':
                self.last_build_start_time = time.time()
            elif state == 'building_to_stop':
                pass
            elif state == 'idle':
                pass
        self.add_change_code('build_state_change', self.build_state)

    def get_build_state(self):
        return self.build_state

    def _builders_have_process(self):
        '''是否有 builder 仍在持有子进程（含正在终止收尾的）。'''
        return any(getattr(builder, 'process', None) is not None
                   for builder in self.builders.values())

    def recover_if_stalled(self):
        '''僵尸构建态自愈：返回 True 表示刚把一个卡死的"构建中"收回 idle。

        判据用不变式而不是超时猜测：build_state 声称正在构建，但
        active_query 为 None——没有任何 query 拥有这次构建，说明 worker
        已经消失却没走到 _on_query_done（结果解析抛异常、builder 未捕获
        异常、进程被杀的极端时序）。此时若不收回，AutoBuild 的每一轮都会
        撞进 busy 分支：PhiTeX 下 3 秒后丢弃这次编译并 toast，之后每轮
        重复，表现为"报错后实时编译停摆，只能手动 F5"。

        building_to_stop 也在这里兜底：它本应由 _on_query_done 在 worker
        退出时收尾，但 worker 若异常/被杀而没调度到，状态会永久卡住，按钮
        变灰且 AutoBuild 永远排队。仅在既无 active_query、又无在途进程时
        才收回 idle——有进程说明 stop_running 的终止还在收尾，抢状态会让
        新构建与旧进程并发写同一批中间文件。

        只读属性判定，O(1)。调用方（auto_build.on_timer / add_query）都在
        主线程，`active_query` 的读写也只在主线程，没有重入窗口。
        '''
        if self.build_state not in ('building_in_progress', 'building_to_stop'):
            return False
        if self.active_query is not None:
            return False
        # 手动中止后 builder 的子进程可能还在终止途中：留给 stop_running 收尾，
        # 此时抢状态会让新构建与旧进程并发写同一批中间文件。
        for builder in self.builders.values():
            if getattr(builder, 'process', None) is not None:
                return False
        if self.build_state == 'building_to_stop':
            print('NeoSetzer: build state stuck in building_to_stop ({}); '
                  'resetting to idle.'.format(
                      getattr(self.document, 'filename', None)), file=sys.stderr)
            self.show_build_state('')
            self.change_build_state('idle')
            return True
        print('NeoSetzer: build state was building_in_progress with no active '
              'query ({}); resetting to idle.'.format(
                  getattr(self.document, 'filename', None)), file=sys.stderr)
        self.show_build_state('')
        self.change_build_state('idle')
        return True

    def show_build_state(self, message):
        self.add_change_code('build_state', message)

    def set_build_mode(self, mode):
        self.build_mode = mode

    def get_build_mode(self):
        return self.build_mode

    def set_has_synctex_file(self, has_synctex_file):
        self.has_synctex_file = has_synctex_file
        self.update_can_sync()

    def update_can_sync(self, *params):
        # 新鲜度重算前作废缓存：影子安装/降级恢复后的这一次必须读最新 sidecar。
        self._synctex_fresh_cache = None
        self.can_sync = False
        if self.has_synctex_file and self.document.preview.poppler_document != None \
                and self.synctex_is_fresh():
            self.can_sync = True
        else:
            self.can_sync = False
        self.add_change_code('can_sync_changed', self.can_sync)

    def _forward_sync_via_origins(self):
        '''live、watch 会话在且预览已加载 PDF：前向同步走 `session where --at`，
        不依赖 synctex。

        `session.where_at` 与内置 viewer 的 follow 同源，行号准确；synctex
        gz 只作为 origins 未命中时的降级数据。
        '''
        preview = getattr(self.document, 'preview', None)
        return bool(self.is_phitex_live_build()
                    and self._get_phitex_session() is not None
                    and preview is not None
                    and preview.poppler_document is not None)

    def can_forward_sync(self):
        '''源 → PDF 是否可同步：synctex 就绪，或 PhiTeX live 的 origins 可用。

        反向同步的 origins 快路径在预览点击处自行判断，不走这个门控；这里
        只决定 Shift+F7 / Ctrl+点击前向动作是否可用、以及 build 时是否放行
        forward_sync 查询。
        '''
        return bool(self.can_sync or self._forward_sync_via_origins())

    def _shadow_sidecar(self):
        '''本文档 synctex 缓存目录的来源标记（无则 None）。'''
        if self.document.filename is None:
            return None
        folder = synctex_folder(ServiceLocator.get_config_folder(),
                                self.document.filename)
        return shadow_synctex.read_sidecar(folder)

    def synctex_is_fresh(self):
        '''活动 synctex 是否与当前源码匹配（跳转/选区映射的门控）。

        sidecar 标 shadow 时按指纹比对：影子 gz 生成后源码又改了（一次性
        phitex 模式下两次手动构建之间）就禁用，直到下一轮构建+影子完成。
        source='phitex'/无 sidecar 完全沿用现状（True）：phitex live 每次
        构建都即时复制 gz，行号粗但有修复链兜底，不该被门控拦死。
        结果缓存 0.5 s：mapper 逐行修复高频调用，指纹哈希不该逐行重算。
        '''
        now = time.time()
        cache = self._synctex_fresh_cache
        if cache is not None and now - cache[0] < 0.5:
            return cache[1]
        value = self._compute_synctex_fresh()
        self._synctex_fresh_cache = (now, value)
        return value

    def _compute_synctex_fresh(self):
        sidecar = self._shadow_sidecar()
        if not sidecar or sidecar.get('source') != 'shadow':
            return True
        stored = sidecar.get('fingerprint')
        if not stored or self.document.filename is None:
            return False
        return stored == shadow_synctex.source_fingerprint(self.document.filename)

    def _on_shadow_synctex_setting_changed(self, settings, change):
        '''偏好 phitex_shadow_synctex 翻转（含整页重置）时的生命周期。

        关：停运行器、恢复备份的 phitex gz（修复链随之重新生效）；
        开：上次构建是 phitex 且有 synctex 时立即唤醒重跑，不等下一轮构建。
        '''
        if not isinstance(change, tuple) or len(change) != 3:
            return
        section, item, _value = change
        if section != 'preferences' or item not in ('phitex_shadow_synctex', None):
            return
        builder = self.builders.get('build_latex')
        if builder is None:
            return
        if not shadow_synctex.setting_enabled():
            if builder.shadow_runner is not None:
                builder.shadow_runner.stop()
                builder.shadow_runner = None
            if self.document.filename is not None:
                folder = synctex_folder(ServiceLocator.get_config_folder(),
                                        self.document.filename)
                shadow_synctex.restore_phitex(folder, self.document.filename)
            self.update_can_sync()
            return
        if (self.last_build_interpreter == 'phitex' and self.has_synctex_file
                and self.document.filename is not None
                and not self.is_phitex_live_build()):
            runner = builder.shadow_runner
            if runner is None or runner.stopped:
                folder = synctex_folder(ServiceLocator.get_config_folder(),
                                        self.document.filename)
                runner = shadow_synctex.ShadowSynctexRunner(
                    self.document.filename,
                    builder.last_output_directory,
                    folder,
                    on_installed=builder._on_shadow_synctex_installed,
                    engine=self._shadow_override_engine())
                builder.shadow_runner = runner
            runner.notify_dirty()

    def forward_sync(self, active_document):
        if not self.can_forward_sync(): return
        # 非 live：前向的精确数据来自影子 synctex；源码已改而影子还没重跑时
        # 宁可提示，也不能拿陈旧 gz 跳到错位置（与反查直查同一门控）。
        if not self._forward_sync_via_origins() and not self.synctex_is_fresh():
            toast.show(_('Sync data is being updated in the background. Try again in a moment.'), timeout=2)
            return

        self.set_forward_sync_arguments(active_document)
        self.set_build_mode('forward_sync')
        self.start_building()

    def backward_sync(self, page, x, y, word, context, pdf_line_offset=None, pdf_line_text=None):
        if not self.can_sync:
            # 反向同步最静默的一道拦截：can_sync 由 has_synctex_file 与
            # poppler_document 共同决定，任意为空点了就没反应。
            _sync_debug('backward_sync 被拦：can_sync=False '
                        'has_synctex_file=%s poppler=%s build_state=%s' % (
                            self.has_synctex_file,
                            self.document.preview.poppler_document is not None,
                            self.build_state))
            return

        self.backward_sync_data = {'page': page, 'x': x, 'y': y, 'word': word, 'context': context, 'pdf_line_offset': pdf_line_offset, 'pdf_line_text': pdf_line_text}
        self.set_build_mode('backward_sync')
        self.start_building()

    def build_and_forward_sync(self, active_document):
        self.set_forward_sync_arguments(active_document)
        self.set_build_mode('build_and_forward_sync')
        self.start_building()

    def set_forward_sync_arguments(self, active_document):
        sb = active_document.source_buffer
        insert = sb.get_iter_at_mark(sb.get_insert())
        self.forward_sync_arguments = dict()
        self.forward_sync_arguments['filename'] = active_document.get_filename()
        line = insert.get_line() + 1
        line_offset = insert.get_line_offset() + 1

        def cursor_line_text(iter_):
            start = iter_.copy()
            start.set_line_offset(0)
            end = iter_.copy()
            if not end.ends_line():
                end.forward_to_line_end()
            return sb.get_text(start, end, False)

        # 光标停在块边界行（\begin{equation} 等）上时，synctex 记录常是
        # 周围段落盒，正向跳转落在错误位置：重定向到块内最近内容行。
        # 普通行直接跳过全文读取/切分——这段每轮自动构建都会跑，旧实现
        # 无条件下 get_all_text().split('\n')，大文档每 150ms 就多一次
        # 全文拷贝与分行。
        line_text = cursor_line_text(insert)
        if source_blocks.line_needs_content_redirect(line_text):
            lines = sb.get_text(sb.get_start_iter(), sb.get_end_iter(), False).split('\n')
            redirected = source_blocks.nearest_content_line(lines, line)
            if redirected != line:
                line = redirected
                line_offset = 1
                insert = sb.get_iter_at_line(line - 1)[1]
                line_text = cursor_line_text(insert)
        self.forward_sync_arguments['line'] = line
        self.forward_sync_arguments['line_offset'] = line_offset
        # phitex 的 synctex 行号不可靠（见 synctex_line_repair），预览层要用
        # 光标所在行的文字反查 PDF 行；align 等多行环境 synctex 会返回多行
        # 的盒，也靠它筛出光标所在行。这里先抓下来，构建结束后 source_buffer
        # 可能已经变了。
        self.forward_sync_arguments['text'] = line_text

    def set_build_log_items(self, log_items):
        # 单次遍历 log_items 完成计数与 (filename, items) 分组，并附加阶段（stage）信息。
        # item 元组格式：item[0]=type, item[1]=stage, item[2]=filename,
        #            item[3]=line_number, item[4]=description
        build_log_items = list()
        error_count = 0
        warning_count = 0
        badbox_count = 0
        main_filename = self.document.filename

        main_items = None
        other_filenames = list()
        for filename, items in log_items.items():
            error_count += len(items['error'])
            warning_count += len(items['warning'])
            badbox_count += len(items['badbox'])
            if filename == main_filename:
                main_items = items
            else:
                other_filenames.append((filename, items))

        type_order = (('Error', 'error'), ('Warning', 'warning'), ('Badbox', 'badbox'))
        for type_name, key in type_order:
            if main_items is not None:
                for item in main_items[key]:
                    build_log_items.append((type_name, 'LaTeX', main_filename, item[1], item[2]))
            for filename, items in other_filenames:
                stage = filename if filename in ('BibTeX', 'Biber') else 'LaTeX'
                for item in items[key]:
                    build_log_items.append((type_name, stage, filename, item[1], item[2]))

        self.build_log_data = {'items': build_log_items, 'error_count': error_count, 'warning_count': warning_count, 'badbox_count': badbox_count}

        # 记录本次构建对应的 .tex 文件 mtime，供会话恢复时校验诊断行号新鲜度。
        try:
            self.build_log_mtime = os.path.getmtime(self.document.filename)
        except (OSError, TypeError):
            self.build_log_mtime = None

        # 把解析到的错误/警告行号分发到各打开文档，驱动编辑器 gutter 色条
        # 与 source buffer 整行高亮，无需切到 build log 即可知道哪行出错。
        # set_build_log_items 经 GLib.idle_add 在主线程执行，此处操作 GUI 安全。
        workspace = ServiceLocator.get_workspace()
        if workspace is not None:
            for document in workspace.open_latex_documents:
                document.update_build_diagnostics()

    def invalidate_build_log(self):
        self.add_change_code('build_log_update')

    def get_error_count(self):
        return self.build_log_data['error_count']

    def get_warning_count(self):
        return self.build_log_data['warning_count']

    def get_badbox_count(self):
        return self.build_log_data['badbox_count']

    def _on_query_done(self, query):
        # 由 worker 线程经 GLib.idle_add 调度到主线程，替代原 50ms 轮询 results_loop。
        # 仅当 query 仍是当前 active_query 时处理结果，否则丢弃——覆盖：
        #   - stop_building 已置 active_query=None（用户中止构建）
        #   - add_query 已替换为新 query（中止旧构建并立刻起新构建）
        #   - shutdown 已置 active_query=None（文档关闭）
        # 三种情形下旧 query 的结果都不应再处理，与原 results_loop 的
        # `if self.active_query != None` 守卫语义一致。
        if self.active_query is not query:
            # 用户手动中止构建后，worker 线程结束时将 building_to_stop → idle。
            # add_query 场景不触发（state 已被设为 building_in_progress）。
            if self.build_state == 'building_to_stop':
                self.change_build_state('idle')
            return False

        build_result = query.get_build_result()
        forward_sync_result = query.get_forward_sync_result()
        backward_sync_result = query.get_backward_sync_result()
        # 只有构建 query 带 build_data；同步 query 不带，别把记录冲成 None。
        interpreter = query.build_data.get('latex_interpreter')
        if interpreter:
            self.last_build_interpreter = interpreter
        has_result = (forward_sync_result != None or backward_sync_result != None
                      or build_result != None)
        # PhiTeX live 的新鲜度标记由 builder 写在 query 上（见
        # run_via_phitex_session）；其它引擎的 query 没有这两个属性。
        phitex_stale = bool(getattr(query, 'phitex_result_stale', False))
        phitex_build_number = getattr(query, 'phitex_build_number', None)
        try:
            if has_result:
                self.parse_result({'build': build_result, 'forward_sync': forward_sync_result, 'backward_sync': backward_sync_result, 'forward_sync_origins': getattr(query, 'forward_sync_origins', False)})
        finally:
            self.active_query = None
            # 没有任何结果的构建（worker 抛异常、builder 提前退出）以前会让
            # 状态永远停在 building_in_progress：active_query 已清空，却没人
            # 再把它收回 idle，之后每一轮自动编译都被判成"文档正忙"。
            # PhiTeX 每 150ms 一轮，这个僵尸态等于实时预览停摆到手动 F5。
            if not has_result and self.build_state == 'building_in_progress':
                print('NeoSetzer: build finished without any result ({}); '
                      'resetting build state to idle.'.format(
                          getattr(self.document, 'filename', None)),
                      file=sys.stderr)
                self.show_build_state('')
                self.change_build_state('idle')
            if has_result:
                self._note_phitex_result_freshness(phitex_stale,
                                                   phitex_build_number)
        return False   # 一次性 idle，不重复

    def _note_phitex_result_freshness(self, stale, build_number):
        '''PhiTeX live 的结果与 session 最新状态是否同步；不同步就补一次重查。

        自动编译只由用户编辑触发：一次不同步的结果（`wait` 按内容 hash 命中旧
        构建、而 `session problems` 报的是另一次构建）会一直停在那儿，直到用户
        手动 F5。这里把它交给 AutoBuild 排一次重查，不等用户再敲一个字。
        '''
        if build_number is None and not stale:
            return
        self.last_phitex_build_number = build_number
        self.phitex_result_stale = bool(stale)
        workspace = ServiceLocator.get_workspace()
        auto_build = getattr(workspace, 'auto_build', None)
        if auto_build is None:
            return
        try:
            if stale:
                schedule = getattr(auto_build, 'schedule_result_recheck', None)
                if callable(schedule):
                    schedule(self.document)
            else:
                clear = getattr(auto_build, 'clear_result_recheck', None)
                if callable(clear):
                    clear(self.document)
        except Exception:
            # 重查只是"别让用户手动 F5"的兜底，任何失败都不该影响构建结果本身。
            pass

    def _show_build_error_dialog(self, dialog_name, error_arg):
        '''构建失败对话框（引擎缺失 / 引擎不可用）的唯一起点。

        返回是否真的弹了。自动构建下绝不弹：PhiTeX 常驻模式每 150ms 一轮；
        其他引擎也可能在每次打字停顿重试，模态框会反复抢焦点。BottomSheet
        摘要条已给出问题计数，细节可在面板里查看，调用方再补一次 toast。
        手动构建仍按原样弹对话框——弹窗与 toast 只留一个。
        '''
        if self.is_auto_build:
            if self.is_phitex_live_build():
                print('NeoSetzer: build error %r (%r) not shown as a dialog: '
                      'PhiTeX live auto build.' % (dialog_name, error_arg),
                      file=sys.stderr)
            return False
        DialogLocator.get_dialog(dialog_name).run(error_arg)
        return True

    def _notify_auto_build_error(self, dialog_name, error_arg=None):
        '''弹窗被抑制时的唯一反馈：同一条引擎故障只提示一次，避免每轮
        自动构建都复读。Toast 动作给出下一步；只有用户点击后才打开
        安装指引/构建日志，不恢复自动构建期间的模态弹窗。'''
        if self._auto_build_error_notified:
            return
        self._auto_build_error_notified = True
        if dialog_name == 'interpreter_missing':
            message = _('LaTeX Interpreter is missing')
            button_label = _('Installation Help')

            def on_button_clicked():
                DialogLocator.get_dialog('interpreter_missing').run(error_arg)
        else:
            message = _('Building the document failed')
            button_label = _('Show Build Log')

            def on_button_clicked():
                ServiceLocator.get_workspace().set_show_build_log(True)
        toast.show(message, timeout=5, key='auto_build_error',
                   button_label=button_label,
                   on_button_clicked=on_button_clicked)

    def parse_result(self, result_blob):
        '''消费一次构建结果的唯一入口：无论内部哪一步抛异常，构建状态都必须
        回到 idle。

        PhiTeX 常驻模式下自动编译每 150ms 一轮，一次构建报错只是用户输入的
        中间态。若结果解析（或它同步触发的 UI 渲染）抛异常而跳过了末尾的
        idle 收尾，build_state 会永久停在 building_in_progress，之后每一轮
        自动编译都被判成"文档正忙"——表现就是"报错后再也不自动编译，只能
        手动 F5"。故用 try/except/finally 兜住：异常只记录，状态照旧收尾。
        '''
        try:
            self._consume_build_result(result_blob)
        except Exception:
            print('NeoSetzer: failed to consume build result ({}):'.format(
                getattr(self.document, 'filename', None)), file=sys.stderr)
            traceback.print_exc()
        finally:
            # 早退分支（interpreter_missing / interpreter_not_working）已经置过
            # idle，这里判一次，避免同一轮构建发两条 build_state_change。
            if self.build_state != 'idle':
                self.change_build_state('idle')

    def _consume_build_result(self, result_blob):
        # 消费一次构建（含 forward/backward sync）的结果：填充构建日志、
        # 切换预览 PDF、置 document_has_been_built=True 并保存文档状态，
        # 使日志在文档切换与会话间持久化。refactor 中该方法被误删，
        # 导致 _on_query_done 每次构建抛 AttributeError、日志永不填充。
        if result_blob['build'] != None or result_blob['forward_sync'] != None:
            if result_blob['build'] != None:
                try:
                    pdf_filename = result_blob['build']['pdf_filename']
                except KeyError:
                    pdf_filename = None
                # 仅当构建确实产出 PDF 才切换预览，避免失败构建把预览
                # 闪成空白；未产出 PDF 且仍在显示旧 PDF 时标记为 stale。
                if pdf_filename != None:
                    self.document.preview.set_pdf_filename(pdf_filename)
                    self.document.add_change_code('pdf_updated')
                    # 改动高亮只在 PhiTeX 常驻 session 下启用：只有增量编译才有
                    # "这一小块的排版变了"这个概念，传统引擎每次构建都是整份重编，
                    # 闪哪里都等价于没闪。tex_filename 取自构建结果而非当前文档——
                    # 带 % !TEX root 的子文件编译的是根文档。
                    # 每次产出 PDF 都要把结果交给 DiffReview：实时路径会
                    # 重跑比较；非实时后端（latexdiff）内部会按 manual 门控
                    # 早退，但必须由它来撤掉 preview 的“Updating…”标记，并
                    # 消费挂起的手动比较请求（Refresh / 首次取基线后的补算）。
                    # 顺序有讲究：DiffReview 的账本要在 highlight 消费脏行
                    # **之前**取走（take 之后 highlight 就拿不到了）。
                    self.diff_review.diff_after_build(pdf_filename)
                    if self.is_phitex_live_build():
                        self._ensure_viewer_socket()
                        # diff 视图下跳过正式 PDF 的改动高亮（详见 _preview_showing_diff）。
                        if self._preview_showing_diff():
                            take_ranges = getattr(
                                self.document, 'take_dirty_line_ranges', None)
                            if callable(take_ranges):
                                take_ranges()
                        else:
                            self.change_highlight.highlight_after_build(
                                pdf_filename, result_blob['build'].get('tex_filename'),
                                session=self._get_phitex_session())
                else:
                    if self.document.preview.poppler_document != None:
                        self.document.preview.set_pdf_is_stale(True)

            if result_blob['forward_sync'] != None:
                # phitex 的 synctex 行号粗；多行环境返回多盒。都靠源码行
                # 文本筛出光标行（见 set_synctex_rectangles）。
                source_text = None
                if self.forward_sync_arguments:
                    source_text = self.forward_sync_arguments.get('text')
                self.document.preview.set_synctex_rectangles(
                    result_blob['forward_sync'], source_text,
                    phitex=self._phitex_synctex_lines_unreliable(),
                    origins=result_blob.get('forward_sync_origins', False),
                    scroll=(self.build_mode == 'forward_sync'))
                # build_and_forward_sync 不该把视野拽回光标；只有显式正向同步（Shift+F7）滚到目标。
                self.show_build_state('')

            if result_blob['build'] != None:
                build_blob = result_blob['build']

                if build_blob['error'] == 'interpreter_missing':
                    self.show_build_state('')
                    self.change_build_state('idle')
                    if not self._show_build_error_dialog(
                            'interpreter_missing', build_blob['error_arg']):
                        self._notify_auto_build_error(
                            'interpreter_missing', build_blob['error_arg'])
                    return

                if build_blob['error'] == 'interpreter_not_working':
                    self.show_build_state('')
                    self.change_build_state('idle')
                    if not self._show_build_error_dialog(
                            'building_failed', build_blob['error_arg']):
                        self._notify_auto_build_error('building_failed')
                    return

                build_blob['log_messages']['BibTeX'] = build_blob['bibtex_log_messages']
                biber_messages = build_blob.get('biber_log_messages')
                if biber_messages is not None:
                    build_blob['log_messages']['Biber'] = biber_messages
                self.set_build_log_items(build_blob['log_messages'])
                self.build_time = time.time() - self.last_build_start_time

                # 引擎能跑起来并产出日志，说明先前的引擎故障已恢复。
                self._auto_build_error_notified = False
                error_count = self.get_error_count()
                if error_count > 0:
                    self.show_build_state('error')
                else:
                    self.show_build_state('success')

                self.set_has_synctex_file(build_blob['has_synctex_file'])
                self.document_has_been_built = True

        elif result_blob['backward_sync'] != None:
            # 反查（PDF 点击 -> 源文件）。目标解析（同文件 / 打开 include
            # 子文件）统一在 workspace.jump_to_synctex_position，与预览
            # Ctrl+点击直查路径共用。
            workspace = ServiceLocator.get_workspace()
            workspace.jump_to_synctex_position(self.document, result_blob['backward_sync'])

        self.change_build_state('idle')

        if result_blob['build'] != None:
            self.invalidate_build_log()
            # 文档状态持久化：手动构建仍立即写；自动构建（PhiTeX live 每
            # 150ms 一轮）改尾随防抖——JSON 里还带着 diff 基线的整篇正文，
            # 每轮都 json.dumps + 文件/目录 fsync 会直接在打字节奏里造成卡顿。
            if getattr(self, 'is_auto_build', False):
                self._schedule_document_state_save()
            else:
                from setzer.settings.document_settings import DocumentSettings
                try: DocumentSettings.save_document_state(self.document)
                except Exception: pass
            # 构建期间 latexmk/poppler/cairo 短时间大量分配再释放，glibc 把
            # 空闲块留在堆 arena 不归还 OS，RSS 停在峰值。尾随 3 秒（等预览
            # 渲染队列把新 PDF 的页面纹理画完、且打字节奏过去）后合并成
            # 一次 malloc_trim：旧实现每轮构建都排一个 3s 定时器，持续输入
            # 时每秒会叠出多次全堆遍历，同样造成节奏性的小卡顿。
            self._schedule_heap_trim()

        # 构建完成后刷新 LaTeXDB 的 label/bibitem 数据库（事件驱动）。
        LaTeXDB.schedule_parse_included_files()

    def _schedule_document_state_save(self):
        '''尾随防抖保存文档状态；连续自动构建只保留最后一个定时器。'''
        source_id = getattr(self, '_document_state_save_source_id', None)
        if source_id is not None:
            try:
                GLib.source_remove(source_id)
            except Exception:
                pass
        self._document_state_save_source_id = GLib.timeout_add(
            self.DOCUMENT_STATE_SAVE_DELAY_MS, self._flush_document_state_save)

    def _flush_document_state_save(self):
        self._document_state_save_source_id = None
        from setzer.settings.document_settings import DocumentSettings
        try:
            DocumentSettings.save_document_state(self.document)
        except Exception:
            pass
        return False

    def _schedule_heap_trim(self):
        '''尾随合并堆归还定时器：持续构建期间不反复 malloc_trim。'''
        source_id = getattr(self, '_heap_trim_source_id', None)
        if source_id is not None:
            try:
                GLib.source_remove(source_id)
            except Exception:
                pass
        self._heap_trim_source_id = GLib.timeout_add_seconds(
            self.HEAP_TRIM_DELAY_S, self._trim_heap_after_build)

    def _trim_heap_after_build(self):
        self._heap_trim_source_id = None
        from setzer.helpers.malloc_trim import trim_malloc_heap
        trim_malloc_heap()
        return False   # 一次性回调

    def add_query(self, query):
        if self.active_query != None:
            # 旧构建被中止：传统引擎下一次构建一两秒，被新构建取代值得说一声；
            # 但 PhiTeX 常驻 session 下实时构建每 150ms 一轮，反向同步播报、
            # 手动 F5 撞上一次在途构建都是常态——此时提示只剩噪音。
            if not self.is_phitex_live_build():
                toast.show(_('Previous build cancelled'), timeout=2)
        self.stop_building(notify=False)
        self.active_query = query
        threading.Thread(target=self.execute_query, args=(query,), daemon=True).start()

        self.change_build_state('building_in_progress')

    def _emit_build_stage(self, job, index):
        '''把构建阶段事件从 worker 线程经主线程循环派发（线程安全，与
        _on_query_done 同范式）。回调返回 False 以便 GLib 只调度一次。'''
        self.add_change_code('build_stage', (job, index))
        return False

    def execute_query(self, query):
        stage_index = 0
        try:
            while len(query.jobs) > 0:
                # 每次 pop 前校验自己仍是当前活动构建：stop_building /
                # add_query（旧构建被新构建取代）/ shutdown 都只清空 jobs 并
                # 换掉 active_query，但旧 worker 可能正卡在某个 job 的 run() 里；
                # 它返回时 parse_build_log 会往本 query.jobs 插入 additional_jobs
                #（bibtex 等），若不校验，旧线程会继续执行这些任务，与新构建
                # 并发读写同一批中间文件（.aux/.bbl），且共享 builder 实例的
                # self.process。active_query 已指向别处或 None → 立即退出。
                if query is not self.active_query:
                    break
                # 停止信号要直接 break：builder 结束后可能又把 job 插回
                # query.jobs（parse_build_log / bibtex 的 build_latex），若这里
                # 只是跳过 pop，循环会在非空队列上空转到 100% CPU。
                if query.force_building_to_stop:
                    break
                job = query.jobs.pop(0)
                stage_index += 1
                # 开始执行 job 前把阶段事件派发回主线程。job 名与序号作为参数
                # 绑定在 idle_add 调用时（非闭包延迟取值），避免循环变量被后续
                # 迭代覆盖。默认 use_latexmk 关闭下，job 队列是真实的多遍串行
                # 构建（LaTeX / BibTeX / Biber ...），阶段信息对用户有意义。
                GLib.idle_add(self._emit_build_stage, job, stage_index)
                self.builders[job].run(query)
        except Exception:
            # builder 抛出的未捕获异常以前会让这个线程直接死掉，而下面那行
            # 调度永远执行不到：主线程收不到 _on_query_done，build_state 就
            # 永久停在 building_in_progress。PhiTeX 每 150ms 一轮自动编译，
            # 一次报错就可能走进这里，症状是"实时编译停摆到手动 F5"。异常
            # 只记录，调度照旧——由 _on_query_done 的"无结果"分支收回 idle。
            print('NeoSetzer: build worker raised ({}):'.format(
                getattr(query, 'tex_filename', None)), file=sys.stderr)
            traceback.print_exc()
        finally:
            # worker 线程结束：把结果处理调度到主线程，替代原「设 done 标志 +
            # 主线程 50ms 轮询 is_done()」的 poll-for-completion 模式。
            # GLib.idle_add 线程安全，回调在主线程执行（代码库已有 10+ 处同范式）。
            GLib.idle_add(self._on_query_done, query)

    def get_configured_interpreter(self, project_data=None):
        '''不含 `% !TEX program` 的引擎选择链：每文档覆盖 > 项目 > 全局。

        单独暴露是因为"注释有没有顶掉用户的选择"这个问题要有两边才能回答
        （见 get_effective_interpreter）。文档属性对话框自己再实现一遍这条链
        迟早和这里漂移，所以让它来问。
        '''
        if project_data is None:
            project_data = self._project_build_data()[1]
        return (self.latex_interpreter
                or self._effective_build_value(
                    'latex_interpreter', project_data, 'interpreter'))

    def describe_interpreter(self, text=None):
        '''返回 (引擎, 来源)。来源：comment / document / project / global。

        界面需要说明"为什么是它"（文档菜单、文档属性页），而引擎名本身
        无法回答这个问题。解析链仍只在这里实现一次，与
        get_effective_interpreter 共用；注释被 PhiTeX 顶掉时来源保持原样，
        因为那条注释根本没有生效。
        '''
        project_configuration, project_data = self._project_build_data()
        if self.latex_interpreter:
            configured, source = self.latex_interpreter, 'document'
        else:
            configured, source = self._effective_build_value_with_source(
                'latex_interpreter', project_data, 'interpreter')
        if configured == 'phitex':
            return 'phitex', source
        if text is None:
            text = self.document.get_all_text()
        magic = parse_magic_comments(text)
        if magic.program:
            return magic.program, 'comment'
        return configured, source

    def get_effective_interpreter(self, text=None):
        '''本文档最终用哪个引擎编译。

        解析链 `% !TEX program` 注释 > 每文档覆盖 > 项目配置 > 全局偏好，
        但注释不能把 PhiTeX 换成 texlive 引擎（见 describe_interpreter）。
        抽成单一入口是因为 auto_build 与偏好页也要问同一个问题：它们各自
        实现一遍这条链，改一处就会漂移成"引擎明明是 PhiTeX 但 UI 显示别的"。

        text 可由调用方传入（start_building 已经读过全文），避免重复取文本。
        '''
        return self.describe_interpreter(text)[0]

    def get_effective_phitex_engine(self, project_data=None):
        '''PhiTeX 底层引擎：项目配置 > 全局偏好，归一化为 auto/pdflatex/xelatex。

        auto 表示不传 --engine，交给 PhiTeX 自己按文档决定；显式值才覆盖。
        '''
        if project_data is None:
            project_data = self._project_build_data()[1]
        value = self._effective_build_value('phitex_engine', project_data)
        if value in ('pdflatex', 'xelatex'):
            return value
        return 'auto'

    def _shadow_override_engine(self):
        '''影子 synctex 的显式引擎覆盖；auto 返回 None（跟随原判定链）。'''
        engine = self.get_effective_phitex_engine()
        return None if engine == 'auto' else engine

    def describe_interpreter_fallback(self):
        '''清除每文档覆盖后会落到的 (引擎, 来源)：项目配置 > 全局偏好。

        文档菜单的「取消本文档覆盖」项用它标出真实落点。只写「全局默认」
        在项目 profile 覆盖了 Interpreter 时是错的：清掉文档级覆盖后实际
        用到的是项目值，不是全局偏好。
        '''
        _, project_data = self._project_build_data()
        return self._effective_build_value_with_source(
            'latex_interpreter', project_data, 'interpreter',
            include_document_override=False)

    def diff_toolchain(self):
        '''latexdiff 对比后端要用的编译配置（非 PhiTeX/非 tectonic 才有）。

        复用正常构建的引擎解析链与 shell-escape/additional_arguments 规则，
        但对比编译永远在独立影子目录里跑，绝不写用户输出目录。
        '''
        filename = self.document.get_filename() if self.document else None
        if not filename:
            return None
        try:
            text = self.document.get_all_text()
        except Exception:
            text = None
        project_configuration, project_data = self._project_build_data()
        interpreter = self.get_effective_interpreter(text)
        if interpreter in ('phitex', 'tectonic'):
            return None
        extra = []
        try:
            global_mode = self.settings.get_value(
                'preferences', 'build_option_system_commands')
            project_mode = project_data.get('shell_mode')
            order = {'disable': 0, 'restricted': 1, 'enable': 2}
            mode = global_mode
            if (project_mode in order
                    and order[project_mode] < order.get(global_mode, 0)):
                mode = project_mode
            prefix = '--' if interpreter == 'lualatex' else '-'
            if mode == 'disable':
                extra.append(prefix + 'no-shell-escape')
            elif mode == 'restricted':
                extra.append(prefix + 'shell-restricted')
            elif mode == 'enable':
                extra.append(prefix + 'shell-escape')
        except Exception:
            pass
        project_arguments = project_data.get('additional_arguments', ())
        if project_arguments:
            extra.extend(project_arguments)
        builder = self.builders.get('build_latex')
        output_directory = getattr(builder, 'last_output_directory', None)
        if not output_directory:
            try:
                if (project_configuration is not None
                        and project_data.get('output_directory')):
                    output_directory = project_configuration.effective_path(
                        project_data['output_directory'])
            except Exception:
                output_directory = None
        return {
            'tex_filename': filename,
            'interpreter': interpreter,
            'engine': interpreter,
            'extra_arguments': tuple(extra),
            'output_directory': output_directory,
        }

    def is_phitex_live_build(self, text=None):
        '''是否走 PhiTeX 的常驻 session（增量编译 + 实时预览的那个模式）。

        引擎是 phitex 且 session 没被用户关掉、phitex 二进制还在 PATH 里。
        三个条件少了任何一个，构建都会退回每轮冷启动的 `phitex build`。

        auto_build 每次按键都要问它，而答案要读整份缓冲区加项目配置文件，
        所以缓存一秒。缓存最多让"刚把注释改成 % !TEX program = phitex 的
        第一个按键"晚一秒开始自动编译，下一键即命中新值。
        '''
        now = time.time()
        if text is None and self._phitex_live_cache is not None \
                and now - self._phitex_live_cache[0] < 1.0:
            return self._phitex_live_cache[1]
        value = (self.settings.get_value('preferences', 'phitex_live_build')
                 and self.get_effective_interpreter(text) == 'phitex'
                 and phitex_session.PhitexSession.available())
        value = bool(value)
        if text is None:
            self._phitex_live_cache = (now, value)
        return value

    def invalidate_phitex_live_cache(self, *args):
        '''引擎、项目配置或相关偏好变动后调用：下一次询问重新计算。'''
        self._phitex_live_cache = None

    # ---- viewer WS 元数据通道（页 hash / origins） --------------------------

    def _get_phitex_session(self):
        '''常驻 watch 会话（worker 线程会重建对象，这里每次现取不缓存）。'''
        builder = self.builders.get('build_latex')
        session = getattr(builder, 'phitex_session', None) if builder else None
        if session is None or session.pid is None:
            return None
        return session

    def _ensure_viewer_socket(self):
        '''把 WS 客户端对齐当前 watch 的 viewer URL；不满足条件就断开。

        只在 live 构建时连（非 PhiTeX 用户根本不该有这条 socket）；URL 要
        等 start 或 status 解析出来才有（首轮构建结束即有）。幂等。'''
        session = self._get_phitex_session() if self.is_phitex_live_build() else None
        viewer_url = getattr(session, 'viewer_url', None) if session else None
        if viewer_url:
            self.viewer_client.ensure_endpoint(viewer_url)
        else:
            self.viewer_client.disconnect()
            # 通道没了，页 hash 表一并作废（防跨引擎误续命）。
            preview = getattr(self.document, 'preview', None)
            if preview is not None:
                preview.clear_page_hash_context()

    def _preview_showing_diff(self):
        '''预览是否正停在 diff 视图/空状态（不是正式 PDF）。

        diff 视图显示的是 compare 的旁路 PDF，改动高亮坐标属于正式 PDF，
        画上去既错位，又要在每轮自动构建后跑子进程查询并整页重绘；命中时
        调用方消费脏行区间，避免离开 diff 视图时闪出一批旧改动。
        '''
        preview = getattr(self.document, 'preview', None)
        return bool(
            preview is not None
            and (getattr(preview, 'showing_diff_pdf', False) is True
                 or getattr(preview, 'diff_empty_shown', False) is True))

    def _on_viewer_page_hashes(self, hashes):
        '''WS 的页 hash 表送达（主线程；ViewerSocketClient 的回调就活在这）。'''
        preview = getattr(self.document, 'preview', None)
        if preview is None:
            return
        preview.notify_page_hashes(hashes)

    def _request_origins_sync(self, page):
        '''请求某页 origins 并同步等待（主线程，最长 ~1s）。

        返回 (glyphs, files)；连接不在 / 泵重入 / 超时返回 None。同步等待用
        嵌套 GLib.MainContext 泵：本机 WS 帧的到达就是主上下文事件，泵它能
        等到回复而不阻塞其他源（与 Python 重入主循环的经典顾虑不同——这里
        只跑 ≤1s、无用户输入要处理，反查的交互语义本来就是"等一下跳过去"）。
        泵重入保护：嵌套泵里再进来直接按拿不到返回。watch 侧未做好的页回
        pending，client 自带 4→100ms 轮询。
        '''
        client = self.viewer_client
        if not client.connected or getattr(self, '_origin_query_pumping', False):
            return None
        result = []

        def _done(glyphs, files):
            result.append((glyphs, files))

        self._origin_query_pumping = True
        try:
            client.request_origins(page, _done)
            deadline = time.time() + 1.0
            context = GLib.MainContext.default()
            while not result and time.time() < deadline:
                if context.pending():
                    context.iteration(False)
                else:
                    # 没有待发的事件：睡 2ms 再看，避免空转烧 CPU（回复大概
                    # 率已在 socket 缓冲里，下一拍 pending 就真了）。
                    time.sleep(0.002)
        finally:
            self._origin_query_pumping = False
        if not result:
            # 超时：结果晚到也不该把 UI 再拽走（调用方已退回 synctex 路径）。
            client.cancel_origins(page)
            return None
        return result[0]

    def _origin_text(self, name):
        '''origins 文件表里的相对名 → 源码文本。

        主文档取 buffer（与 synctex 交付链的 active_lines 快照同源）；子文件
        读盘（save-to-build 流里盘与构建版本一致）。
        '''
        document_filename = self.document.get_filename() or ''
        if name == os.path.basename(document_filename):
            return self.document.get_all_text()
        path = os.path.join(os.path.dirname(document_filename), name)
        try:
            with open(path, encoding='utf-8', errors='replace') as handle:
                return handle.read()
        except OSError:
            return None

    def _origin_position(self, glyph, files):
        '''单个 origins 字形 → 源码位置 {filename, line(1-based), name} 或 None。'''
        project_root = os.path.dirname(self.document.get_filename() or '')
        return viewer_protocol.origin_to_position(
            glyph, files, project_root, self._origin_text)

    def query_origin_position(self, page, x, y):
        '''origins 精确反查（主线程同步，最长 ~1s）：PDF 点 → 源码位置。

        page 0-based；x/y 是**页左上原点、y 向下**的 PDF pt（origins 坐标
        系，与 init_backward_sync 从 layout 拿到的 y_offset 同向，零换算）。
        返回 {'filename', 'line'(1-based), 'name'} 或 None（连接不在 / 页
        拿不到 / 无命中字形 / 取不到文件文本）。line 是 1-based，调用方按
        synctex 交付链的约定 -1 后传入。
        '''
        fetched = self._request_origins_sync(page)
        if fetched is None:
            return None
        glyphs, files = fetched
        if not glyphs:
            return None
        glyph = viewer_protocol.nearest_glyph(glyphs, x, y)
        if glyph is None or glyph.get('synth'):
            # synth 是 PhiTeX 的合成/兜底字形：它常把整段正文（如本文件
            # longtable 的 multicolumn 单元格）标成 synth，start 落在前一行
            # 末尾的 `\\` 上，照此跳转会稳定偏到上一行。synth 命中不当作
            # 精确 origins 落点，交给 synctex + 文本修复链纠正。
            return None
        position = self._origin_position(glyph, files)
        if position is None:
            return None
        # 字符级列号：set_synctex_position 用 pdf_line_offset + pdf_line_text
        # 做 PDF 行 → 源码行的对齐；这里两者同源（都是源码行），恒等映射
        # 让光标落在字形对应的精确字符上——origins 的 word-accuracy。
        text = self._origin_text(position['name'])
        if text is not None:
            try:
                prefix = text.encode('utf-8')[:int(glyph['start'])].decode(
                    'utf-8', errors='ignore')
            except UnicodeEncodeError:
                prefix = None
            if prefix is not None:
                line_text = prefix.split('\n')[-1]
                position['column'] = len(line_text)
                position['line_text'] = line_text
        return position

    def query_origin_positions_in_rect(self, page, rect, tolerance=3.0):
        '''矩形内 origins 字形 → 源码位置列表（主线程同步，最长 ~1s）。

        rect 为 origins 坐标（页左上原点、y 向下）的 (x1, y1, x2, y2)。

        origins 是逐字形映射：图片本身常无 synctex 记录（PhiTeX 影子 gz 不给
        图片行盒，view 几何与 edit 采样都落空），但页上的图可能自带 origins
        字形。故按矩形取字形而不是取最近字形（nearest_glyph 无距离上限，图
        内部点击会被吸到 caption/标题）。

        按源码字节偏移升序返回 [{'filename', 'name', 'line'(1-based), 'x',
        'y'}]；连接不在/超时返回 None，页拿不到/矩形内无有来源字形返回 []。
        '''
        fetched = self._request_origins_sync(page)
        if fetched is None:
            return None
        glyphs, files = fetched
        if not glyphs:
            return []
        x1, y1, x2, y2 = rect
        positions = []
        # synth 字形的 start 只是兜底偏移（见 query_origin_position），不当作
        # 精确来源参与矩形内映射。
        candidates = (glyph for glyph in glyphs
                      if glyph.get('file') is not None
                      and not glyph.get('synth'))
        for glyph in sorted(candidates, key=lambda g: g.get('start', 0)):
            if not (x1 - tolerance <= glyph['x'] <= x2 + tolerance
                    and y1 - tolerance <= glyph['y'] <= y2 + tolerance):
                continue
            position = self._origin_position(glyph, files)
            if position is None:
                continue
            positions.append(dict(position, x=glyph['x'], y=glyph['y']))
        return positions

    def start_building(self):
        if self.build_mode == 'forward_sync' and not self.can_forward_sync(): return
        if self.build_mode == 'backward_sync' and self.backward_sync_data == None: return
        if self.document.filename == None: return

        self.build_time = None
        mode = self.get_build_mode()
        query_obj = query.Query(self.document.get_filename()[:])

        if mode in ['forward_sync', 'build_and_forward_sync']:
            synctex_arguments = self.forward_sync_arguments

        if mode in ['build', 'build_and_forward_sync']:
            text = self.document.get_all_text()
            # 文档内 `% !TEX program = ...` 仅影响本次构建，不写回设置。
            # parse_magic_comments 只返回 NeoSetzer 已支持的引擎名，故绝不会
            # 将注释文本当作命令执行。解析链（含 PhiTeX 不被注释替换的特例）
            # 收在 get_effective_interpreter 里，auto_build 与偏好页共用。
            project_configuration, project_data = self._project_build_data()
            interpreter = self.get_effective_interpreter(text)
            phitex_engine = self.get_effective_phitex_engine(project_data)
            use_latexmk = self._effective_build_value(
                'use_latexmk', project_data)
            output_chain = self.settings.get_value('preferences', 'latexmk_output_chain')
            # 项目配置只能收紧全局安全策略，不能放宽：全局 disable 时项目
            # 无法打开 shell escape，全局 restricted 时项目最多保持
            # restricted。恶意 build.json 因此不能绕过用户的安全选择。
            shell_mode_order = {'disable': 0, 'restricted': 1, 'enable': 2}
            global_shell_mode = self.settings.get_value(
                'preferences', 'build_option_system_commands')
            project_shell_mode = project_data.get('shell_mode')
            build_option_system_commands = global_shell_mode
            if (project_shell_mode in shell_mode_order
                    and shell_mode_order[project_shell_mode]
                    < shell_mode_order.get(global_shell_mode, 0)):
                build_option_system_commands = project_shell_mode
            additional_arguments = []

            if interpreter == 'tectonic':
                pass
            elif interpreter == 'phitex':
                # texlive 的 -no-shell-escape / -shell-restricted 不是 phitex
                # 的选项（会被判为 usage error 直接退出码 2）。它默认就不跑
                # 外部 TeX/BibTeX/\write18 命令，只有显式放开时才对应
                # --shell-escape，故 disable/restricted 两档都映射为空。
                if build_option_system_commands == 'enable':
                    additional_arguments.append('--shell-escape')
            else:
                shell_flag_prefix = '--' if interpreter == 'lualatex' else '-'
                if build_option_system_commands == 'disable':
                    additional_arguments.append(
                        shell_flag_prefix + 'no-shell-escape')
                elif build_option_system_commands == 'restricted':
                    additional_arguments.append(
                        shell_flag_prefix + 'shell-restricted')
                elif build_option_system_commands == 'enable':
                    additional_arguments.append(
                        shell_flag_prefix + 'shell-escape')

            project_arguments = project_data.get('additional_arguments', ())
            if project_arguments:
                # 校验过的项目参数以独立 argv token 传入，不再拼接 shell 字符串。
                additional_arguments.extend(project_arguments)
            additional_arguments = tuple(additional_arguments)
            do_cleanup = self._effective_build_value(
                'cleanup_build_files', project_data)
            enable_synctex = self._effective_build_value(
                'enable_synctex', project_data)

        if mode == 'build':
            query_obj.jobs = self._tasks_to_jobs(
                project_data.get('tasks', []))
            self._set_query_build_data(
                query_obj, text, interpreter, use_latexmk, output_chain,
                additional_arguments, do_cleanup, enable_synctex,
                project_configuration, project_data, phitex_engine)
        elif mode == 'forward_sync':
            query_obj.jobs = ['forward_sync']
            # origins 命中时不需要 gz；只有未命中才会落到 builder_forward_sync
            # 的 synctex 回退，故这里按 synctex 的真实可用性（含新鲜度）放行，
            # 不把陈旧影子 gz 当兜底数据。
            query_obj.can_sync = bool(self.can_sync and self.synctex_is_fresh())
            # 显式正向同步（Shift+F7）：没有构建 job 来补 session，这里现取当前 watch。
            query_obj.phitex_session = (self._get_phitex_session()
                                        if self.is_phitex_live_build()
                                        else None)
            query_obj.forward_sync_data['filename'] = synctex_arguments['filename']
            query_obj.forward_sync_data['line'] = synctex_arguments['line']
            query_obj.forward_sync_data['line_offset'] = synctex_arguments['line_offset']
        elif mode == 'backward_sync' and self.backward_sync_data != None:
            query_obj.jobs = ['backward_sync']
            query_obj.can_sync = True
            query_obj.backward_sync_data['page'] = self.backward_sync_data['page']
            query_obj.backward_sync_data['x'] = self.backward_sync_data['x']
            query_obj.backward_sync_data['y'] = self.backward_sync_data['y']
            query_obj.backward_sync_data['word'] = self.backward_sync_data['word']
            query_obj.backward_sync_data['context'] = self.backward_sync_data['context']
            query_obj.backward_sync_data['pdf_line_offset'] = self.backward_sync_data.get('pdf_line_offset')
            query_obj.backward_sync_data['pdf_line_text'] = self.backward_sync_data.get('pdf_line_text')
        else:
            query_obj.jobs = self._tasks_to_jobs(
                project_data.get('tasks', []), follow_with_forward_sync=True)
            self._set_query_build_data(
                query_obj, text, interpreter, use_latexmk, output_chain,
                additional_arguments, do_cleanup, enable_synctex,
                project_configuration, project_data, phitex_engine)
            query_obj.can_sync = False
            query_obj.forward_sync_data['filename'] = synctex_arguments['filename']
            query_obj.forward_sync_data['line'] = synctex_arguments['line']
            query_obj.forward_sync_data['line_offset'] = synctex_arguments['line_offset']

        self.add_query(query_obj)

    def stop_building(self, notify=True):
        '''中止当前构建（停止按钮 / 新构建取代旧构建）。

        force_building_to_stop 是 worker 侧的退出信号：builder.run 在每个
        阻塞点（spawn 后、进程结束、日志解析后、synctex 复制后）检查它，
        停止后不再消费旧结果、不再唤醒影子重编。builder.stop_running 自己
        把进程树终止放到后台线程，主线程不会被 wait() 卡住。
        '''
        query = self.active_query
        if query is not None:
            query.force_building_to_stop = True
            query.jobs = []
            self.active_query = None
        for builder in self.builders.values():
            builder.stop_running()
        if notify:
            self.show_build_state('')
            # 使用 building_to_stop 过渡状态：按钮变为不可点击，直到 worker
            # 线程真正退出后 _on_query_done 将状态切回 idle。避免用户在
            # 进程尚未退出时再次点击构建按钮导致冲突。
            self.change_build_state('building_to_stop')
            # worker 异常/被杀时不会调度 _on_query_done，没人收尾就永久停在
            # building_to_stop（按钮变灰、AutoBuild 永远排队）。兜底轮询：
            # 无 query、无在途进程即收回 idle；3 秒后仍未收尾则强制收回。
            self._stop_fallback_attempts = 0
            GLib.timeout_add(500, self._finish_stop_fallback)

    def _finish_stop_fallback(self):
        if self.build_state != 'building_to_stop':
            return False
        if self.active_query is None and not self._builders_have_process():
            self.show_build_state('')
            self.change_build_state('idle')
            return False
        self._stop_fallback_attempts = getattr(
            self, '_stop_fallback_attempts', 0) + 1
        if self._stop_fallback_attempts >= 6:
            # 3 秒仍没收尾：worker 卡在不可中断的调用里。强制回 idle，旧
            # worker 的结果会因 active_query 不符被 _on_query_done 丢弃。
            self.show_build_state('')
            self.change_build_state('idle')
            return False
        return True

    def set_latex_interpreter(self, value):
        '''设置每文档 LaTeX 解释器覆盖并广播变更，使标题栏"保存并构建"
        按钮的 tooltip 能实时反映当前引擎名（见 build_widget.BuildWidget）。'''
        self.latex_interpreter = value
        # 从 PhiTeX 切走就结束它的常驻 watch：否则那个进程会一直挂着，
        # 而下次切回来时又会拉起一个新的（session 对象已被覆盖）。
        effective = (value or self.settings.get_value('preferences', 'latex_interpreter'))
        if effective != 'phitex' and self.builders['build_latex'].phitex_session is not None:
            threading.Thread(target=self.builders['build_latex'].stop_phitex_session,
                             daemon=True).start()
        if effective != 'phitex':
            # 离开 PhiTeX：viewer WS 通道与页 hash 表一并作废（表只对
            # watch 的构建有意义，跨引擎续命会拿错页内容）。
            try:
                self.viewer_client.disconnect()
            except Exception:
                pass
            preview = getattr(self.document, 'preview', None)
            if preview is not None:
                preview.clear_page_hash_context()
        self.add_change_code('latex_interpreter_changed')

    def _phitex_synctex_lines_unreliable(self):
        '''本次 synctex 是否由 PhiTeX 生成。

        phitex 1.0.2 的 --synctex 行号取自最后一次引擎运行的输入行，标题、
        列表项会成片落到后面某个章节命令上。其它引擎逐节点记录行号，不需要
        也不该二次纠正。没跑过构建（会话恢复后直接点击）时退回当前设置里的
        引擎判断。影子 synctex 生效（sidecar 标 shadow 且新鲜）时数据已是
        原生引擎的精确记录，修复链同样停用；降级时返回 True 原样生效。
        '''
        sidecar = self._shadow_sidecar()
        if sidecar and sidecar.get('source') == 'shadow' and self.synctex_is_fresh():
            return False
        interpreter = self.last_build_interpreter
        if interpreter is None:
            interpreter = self.get_effective_interpreter()
        return interpreter == 'phitex'

    @staticmethod
    def _document_lines(document):
        buffer = document.source_buffer
        return buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), False).split('\n')

    def correct_synctex_line(self, line, pdf_line_text, source_lines=None):
        '''PhiTeX 行号不可靠时按 PDF 文本纠正（0-based 行号约定同
        set_synctex_position）；其它引擎原样返回。供反查直查/映射复用。
        source_lines 为主线程快照（后台线程调用时避免跨线程读 buffer）。'''
        if self._phitex_synctex_lines_unreliable():
            lines = source_lines if source_lines is not None else self._document_lines(self.document)
            repaired = repair_line(line, pdf_line_text, lines)
            if repaired != line:
                _sync_debug('phitex synctex 行号 %d 不可靠，按 PDF 文本纠正为 %d' % (line, repaired))
                return repaired
        return line

    def set_synctex_position(self, document, position):
        # origins 快路径落点：行号来自逐字形映射（精确），不许 synctex 的
        # 行号修复启发式再动它——pdf_line_text 在这里是源码行文本，不是
        # PDF 行文本，喂给 repair_line 只会把精确行改错。
        if position.get('exact'):
            line = position['line']
        else:
            line = self.correct_synctex_line(position['line'], position.get('pdf_line_text'))
        # 公式/表格内点击 synctex 常返回块边界行（\end{equation} 等）：
        # 重定向到块内最近内容行。字符级精修依赖点击处 PDF 行文本，
        # 换行后不再适用，丢弃 offset 精修字段退化为词匹配/行首。
        sb = document.source_buffer
        lines = sb.get_text(sb.get_start_iter(), sb.get_end_iter(), False).split('\n')
        redirected = source_blocks.nearest_content_line(lines, line + 1)
        if redirected != line + 1:
            line = redirected - 1
            position = dict(position)
            position.pop('pdf_line_offset', None)
            position.pop('pdf_line_text', None)
        position_found, start = document.source_buffer.get_iter_at_line(line)
        end = start.copy()
        if not start.ends_line():
            end.forward_to_line_end()
        text = document.source_buffer.get_text(start, end, False)

        # Primary: map the clicked PDF character offset to the source line.
        # SequenceMatcher aligns the PDF line text with the source line text
        # (which may differ due to LaTeX commands, ligatures, etc.), giving
        # character-level cursor alignment instead of just line/paragraph.
        pdf_line_offset = position.get('pdf_line_offset')
        pdf_line_text = position.get('pdf_line_text')
        if pdf_line_offset is not None and pdf_line_text:
            src_offset = self._map_pdf_offset_to_source(pdf_line_text, text, pdf_line_offset)
            if src_offset is not None:
                cursor = start.copy()
                cursor.forward_chars(min(src_offset, len(text)))
                # Highlight the word at the cursor for visual feedback.
                hl_start = cursor.copy()
                hl_end = cursor.copy()
                if not hl_start.starts_line():
                    hl_start.backward_word_start()
                if not hl_end.ends_line():
                    hl_end.forward_word_end()
                if hl_start.equal(cursor) and hl_end.equal(cursor) and not hl_end.ends_line():
                    hl_end.forward_char()
                document.source_buffer.place_cursor(cursor)
                document.highlight_section(hl_start, hl_end)
                return

        # Fallback 1: match the clicked word within the source line.
        matches = self.get_synctex_word_bounds(text, position['word'], position['context'])
        if matches != None:
            for word_bounds in matches:
                end = start.copy()
                new_start = start.copy()
                new_start.forward_chars(word_bounds[0])
                end.forward_chars(word_bounds[1])
                document.source_buffer.place_cursor(new_start)
                document.highlight_section(new_start, end)
        else:
            ws_number = len(text) - len(text.lstrip())
            start.forward_chars(ws_number)
            document.source_buffer.place_cursor(start)
            document.highlight_section(start, end)
            # 无法精修到字符/词、只能高亮整行（常见于一段一行的源码）时，
            # 把高亮区间末尾交回给调用方，让它按整段范围居中滚动，而不是
            # 只把行首光标放在正中、整段向视口下方溢出。
            return end.get_offset()

    def _map_pdf_offset_to_source(self, pdf_text, source_text, pdf_offset):
        '''Map a 0-based character offset in pdf_text to the corresponding
        offset in source_text via fuzzy alignment.

        SequenceMatcher finds matching blocks between the two texts; the PDF
        offset is translated through the block that contains it. When the
        offset falls in a non-matching gap (e.g. inside a LaTeX command that
        has no PDF counterpart), the end of the last preceding match is used.
        Returns the source offset, or None when no mapping is possible.
        '''
        if pdf_offset is None or pdf_offset < 0 or not pdf_text or not source_text:
            return None
        pdf_offset = min(pdf_offset, len(pdf_text))

        # Normalize source to NFC: pdf_text is already NFC (normalized in
        # preview._get_pdf_line_offset), but the Gtk source buffer may store
        # characters in either form. Aligning on a common form lets accented
        # characters match even when Poppler decomposes them.
        source_text = unicodedata.normalize('NFC', source_text)

        matcher = difflib.SequenceMatcher(None, pdf_text, source_text, autojunk=False)
        for block in matcher.get_matching_blocks():
            if block.size == 0:
                continue
            if block.a <= pdf_offset < block.a + block.size:
                return block.b + (pdf_offset - block.a)

        # Offset is in a gap between matching blocks: snap to the end of the
        # last block before it (or 0 if before all blocks).
        src_offset = 0
        for block in matcher.get_matching_blocks():
            if block.size == 0:
                continue
            if block.a + block.size <= pdf_offset:
                src_offset = block.b + block.size
            else:
                break
        return src_offset

    def get_synctex_word_bounds(self, text, word, context):
        if not word: return None
        word = word.split(' ')
        if len(word) > 2:
            word = word[:2]
        word = ' '.join(word)
        regex_pattern = re.escape(word)

        # 原 for c in regex_pattern 逐字符扫描 + replace 替换非 ASCII 字符。
        # re.sub 一次扫描完成所有非 ASCII 字符的替换，语义等价（每个非 ASCII
        # 字符都替换为 (?:\w)），且避免 N 次 str.replace 的字符串分配。
        regex_pattern = re.sub(r'[^\x00-\x7f]', lambda m: r'(?:\w)', regex_pattern)

        # 占位符替换：synctex 的 word 可能含 \x1b/\x1c/\x1d/\- 等文本标记，
        # 替换为对应正则片段。保持原行为不变。
        regex_pattern = regex_pattern.replace('\\x1b', r'(?:\w{2,3})').replace('\\x1c', r'(?:\w{2})').replace('\\x1d', r'(?:\w{2,3})').replace('\\-', r'(?:-{0,1})')
        # 单词来自点击位置，组合数随文档内容无限增长；不能放进 ServiceLocator
        # 的永久正则表。这里只在本次反向同步期间使用，由 re 模块的有限缓存
        # 处理真正重复的模式。
        regex = re.compile(r'(\W{0,1})' + regex_pattern + r'(\W{0,1})')

        # 循环不变量提到循环外：offset1/offset2 仅依赖 context 与 word，
        # 与 match 无关。原实现每个 match 都重新计算 context.find(word)。
        offset1 = context.find(word)
        offset2 = len(context) - offset1 - len(word)
        lo_pad = max(offset1, 0)
        hi_pad = max(offset2, 0)
        text_len = len(text)

        matches = list()
        top_score = 0.1
        # 复用 SequenceMatcher：set_seq2(context) 一次，循环内仅 set_seq1(match_text)。
        # SequenceMatcher 的 ratio() 在 set_seqs 后会缓存 chaining/autojunk 等中间
        # 状态，原实现每个 match 都新建 SequenceMatcher 重新计算。
        matcher = difflib.SequenceMatcher(None)
        matcher.set_seq2(context)
        for match in regex.finditer(text):
            if not (match.group(1) or match.group(2)):
                # 原实现先算 score 再判断 group，但 score 仅在 group 非空时使用。
                # 提前 continue 跳过 group 皆空的 match，省去 SequenceMatcher.ratio()。
                continue
            match_text = text[max(match.start() - lo_pad, 0):min(match.end() + hi_pad, text_len)]
            matcher.set_seq1(match_text)
            score = matcher.ratio()
            if score > top_score + 0.1:
                top_score = score
                matches = [[match.start() + len(match.group(1)), match.end() - len(match.group(2))]]
                # 提前终止：score >= 0.99 视为完美匹配，不再扫描后续 match。
                # 文档含 N 个相同词的匹配时，原实现 N × SequenceMatcher.ratio()
                # （每个最坏 O(n*m)），此处典型情况 1 次即退出。
                if score >= 0.99:
                    break
            elif score > top_score - 0.1:
                matches.append([match.start() + len(match.group(1)), match.end() - len(match.group(2))])
        if len(matches) > 0:
            return matches
        else:
            return None
