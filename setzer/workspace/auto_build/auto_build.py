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

import inspect

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import GObject, GLib, Adw

from setzer.app.service_locator import ServiceLocator
from setzer.settings.document_settings import DocumentSettings
from setzer.widgets.search_highlight import escape_markup


class AutoBuild(object):
    ''' Watches LaTeX documents for changes and triggers a save +
        build after a configurable delay once the user stops typing.

        A single instance lives at the workspace level and keeps a
        debounced timer per document. When the timer fires while idle,
        the changed document and build target are saved (if dirty) and
        the root or active LaTeX document is rebuilt. If a build is
        already running, the attempt is retried shortly afterwards so
        the latest edits are not lost; PhiTeX live additionally saves
        immediately while busy so its `wait` cannot answer with an
        older build. '''

    RETRY_INTERVAL_MS = 1000
    # 忙重试计数的退避分界：超过之后 PhiTeX 从 300ms 拉长到 RETRY_INTERVAL_MS。
    # 两种模式都不设"放弃"——在途构建结束后必须补编最新内容，否则用户停手时
    # 磁盘上的最后一次编辑就永远进不了 PDF。
    MAX_RETRIES = 10
    # 传统引擎的延迟下限：一次构建动辄一两秒，间隔再短只会让构建排队堆积。
    MIN_DELAY_MS = 500
    # PhiTeX 常驻 session 的延迟（毫秒）。实测从"写完文件"到"增量编译完 +
    # PDF 落盘"只要 15–19ms，整个下游约 70–90ms，所以不必沿用 500ms 地板；
    # 但也不取 0——每个按键都写盘会让 Poppler 重载和光栅化持续满载。见
    # _auto_build_values。
    PHITEX_DELAY_MS = 150
    # PhiTeX 下的构建忙重试间隔：见 on_timer 的说明。
    PHITEX_RETRY_INTERVAL_MS = 300
    # 结果与 session 最新构建不同步时的自愈重查（见 schedule_result_recheck）。
    # 上限防止自旋：watch 的"编辑停顿"防抖实测 ~1.5s，三次足够覆盖。
    MAX_RECHECKS = 3
    RECHECK_DELAY_MS = 700

    def __init__(self, workspace):
        self.workspace = workspace
        self.settings = ServiceLocator.get_settings()
        # maps document -> GLib timeout source id
        self.timers = dict()
        # maps document -> consecutive retry count (reset on new edit or successful build)
        self._retry_counts = dict()
        # maps document -> 已排的自愈重查次数（结果与 session 不同步时，见
        # schedule_result_recheck；新编辑或结果恢复同步后清零）。
        self._recheck_counts = dict()
        # 已对“未保存文档无法自动构建”提示过的文档集合，避免每次按键重复弹 toast。
        self._untitled_warned = set()

        self.workspace.connect('new_document', self.on_new_document)
        self.workspace.connect('document_removed', self.on_document_removed)
        self.settings.connect('settings_changed', self.on_settings_changed)

        # attach to documents that were opened before this controller existed
        for document in list(self.workspace.open_documents):
            self.on_new_document(self.workspace, document)

    def _auto_build_values(self, document):
        '''返回 (是否自动编译, 延迟毫秒)。

        延迟连同各自的下限在这里算完，调用处不再 max(..., 500)：上一版常数
        (0.5s) 和调用处的 500ms 地板正好相等、叠在一起，把常数改小会被静默
        夹回 500ms——降延迟改了没反应，还不报错。

        PhiTeX live 模式下这两项不是偏好而是机制：watch 只对磁盘上的变化反应，
        而"把缓冲区写到磁盘"正是本模块负责的——让用户关掉自动编译就等于关掉
        实时预览，所以这里覆盖他的设置（偏好页对应行同步置灰，避免出现"能点
        但不生效"）。

        判定走 build_system.is_phitex_live_build（带 1s 缓存），不在每次按键
        重复读全文与项目配置。
        '''
        # Inactive tabs of a restored session get their build_system when they
        # are first activated. Until then only the user's settings apply.
        build_system = getattr(document, 'build_system', None)
        if build_system is not None and build_system.is_phitex_live_build():
            return True, self.PHITEX_DELAY_MS
        enabled = DocumentSettings.get_effective_value(document, self.settings, 'auto_build')
        delay = DocumentSettings.get_effective_value(document, self.settings, 'auto_build_delay')
        return enabled, max(int(delay * 1000), self.MIN_DELAY_MS)

    def on_settings_changed(self, settings, parameter):
        section, item, value = parameter
        if item == 'auto_build' and not value:
            for document in list(self.timers.keys()):
                self.cancel_timer(document)

    def on_new_document(self, workspace, document):
        if document.is_buildable_document():
            document.connect('changed', self.on_document_changed)
            document.connect('filename_change', self.on_document_saved)

    def on_document_removed(self, workspace, document):
        if document.is_buildable_document():
            self.cancel_timer(document)
            self._retry_counts.pop(document, None)
            self._recheck_counts.pop(document, None)
            self._untitled_warned.discard(document)
            try:
                document.disconnect('changed', self.on_document_changed)
                document.disconnect('filename_change', self.on_document_saved)
            except Exception:
                pass

    def on_document_changed(self, document):
        # 程序化读盘（会话恢复 / 懒加载 / 文件打开）触发的 buffer 'changed' 不算
        # 用户编辑——磁盘上的 PDF 通常已是最新，启动即重编毫无意义且拖慢启动。
        # 先于引擎判定返回，免得白读一遍全文。详见 Document._loading_from_disk。
        if getattr(document, '_loading_from_disk', False) or getattr(document, '_collab_managed', False):
            # 协作受管文档的磁盘与编译由 TeXWerk 会话负责，本地 auto_build 不插手。
            return
        auto_build, delay_ms = self._auto_build_values(document)
        if not auto_build:
            return
        if document.get_filename() == None:
            self._warn_untitled(document)
            return
        self._retry_counts.pop(document, None)
        self._recheck_counts.pop(document, None)
        self.schedule_build(document, delay_ms)

    def schedule_build_for_reload(self, document):
        '''外部文件变更被重新读盘（自动静默重载或“文件已变更”对话框重载）
        后，主动触发一次 auto-build 倒计时，等价于用户真实编辑。

        普通编辑经由 buffer 'changed' 信号进入 on_document_changed；但重载
        读盘时 set_text 会让 _loading_from_disk 置为 True，使 on_document_changed
        提前返回，故重载完成后须由调用方显式唤醒本计时器。这里复用与真实编辑
        一致的设置/延迟判定，若 auto_build 关闭或文档未命名则静默不触发。

        顺手补基线：磁盘被"别人"写了（agent 在终端里改、脚本、外部编辑器），
        而这份文档还没有 Diff 基线时，此刻就是唯一的"变更起点"——不取，
        之后就再也说不清从哪儿开始变的。判定与取基线都收在同一条路径上，
        避免每个重载入口各自记得调一次。
        '''
        workspace = getattr(self, 'workspace', None)
        arm = getattr(workspace, 'arm_diff_baseline_for_external_write', None)
        if callable(arm):
            try:
                arm(document)
            except Exception:
                # 基线只是审阅的增强：任何失败都不该挡住构建调度。
                pass
        # Every open file can be reloaded, but only LaTeX and Typst documents
        # can be built. Editing a .bib does not start a build either
        # (see on_new_document), so a reload must not.
        if not document.is_buildable_document():
            return
        auto_build, delay_ms = self._auto_build_values(document)
        if not auto_build:
            return
        if document.get_filename() == None:
            return
        self._retry_counts.pop(document, None)
        self._recheck_counts.pop(document, None)
        self.schedule_build(document, delay_ms)

    def on_document_saved(self, document, filename=None):
        # 文档已保存后解除一次性提示屏蔽；若再次变为未命名（如“另存为”到
        # 内存），下次编辑会重新提示。
        self._untitled_warned.discard(document)

    def _warn_untitled(self, document):
        if document in self._untitled_warned:
            return
        self._untitled_warned.add(document)
        self._show_toast(_('Auto-build is not available for unsaved documents. Save the document to enable it.'), timeout=3)

    def _show_toast(self, text, timeout=3):
        main_window = ServiceLocator.get_main_window()
        if hasattr(main_window, 'toast_overlay'):
            # toast 标题按 Pango markup 解析，见 gtk-pitfalls §4.8。
            toast = Adw.Toast.new(escape_markup(text))
            toast.set_timeout(timeout)
            main_window.toast_overlay.add_toast(toast)

    def schedule_build(self, document, delay_ms):
        self.cancel_timer(document)
        source_id = GObject.timeout_add(delay_ms, self.on_timer, document)
        self.timers[document] = source_id

    def cancel_timer(self, document):
        source_id = self.timers.pop(document, None)
        if source_id != None:
            GLib.Source.remove(source_id)

    def cancel_pending_for_target(self, target):
        '''手动构建已把最新编辑构建出来后，取消所有尚未 fire 的
        auto-build 倒计时。

        on_timer 触发时统一构建 get_magic_root_or_active_latex_document()
        ——即与本次手动构建相同的 target——故任何 pending 倒计时再
        fire 都只是对同一 target 做一次冗余构建。手动构建已满足这些
        倒计时的目的，全部取消即可，避免「用户刚手动编译、倒计时到
        了又自动编一次」的极端情况。'''
        for document in list(self.timers.keys()):
            self.cancel_timer(document)

    def on_timer(self, document):
        # this is a one-shot timeout, drop the stored id right away
        self.timers.pop(document, None)

        if not self._auto_build_values(document)[0]:
            return False
        if document not in self.workspace.open_documents:
            return False

        if getattr(document, 'is_typst_document', lambda: False)():
            resolver = self.workspace.get_root_or_active_typst_document
        else:
            resolver = self.workspace.get_magic_root_or_active_latex_document
        try:
            accepts_source = len(inspect.signature(resolver).parameters) >= 1
        except (TypeError, ValueError):
            accepts_source = False
        target = resolver(document) if accepts_source else resolver()
        if target == None:
            return False
        # A restored tab that was reloaded in the background but never opened
        # has no build_system and no preview to refresh.
        if getattr(target, 'build_system', None) is None:
            return False

        # 先排掉"僵尸构建态"：build_state 说正在构建、却没有任何 active_query
        # 拥有这次构建，说明 worker 早就没了。不先收回 idle，下面就会把它当
        # "文档忙"而推迟，PhiTeX 下表现为报错后实时编译彻底停摆。
        recover = getattr(target.build_system, 'recover_if_stalled', None)
        if recover is not None:
            recover()

        build_busy = target.build_system.get_build_state() in (
            'building_in_progress', 'building_to_stop')
        phitex_live = (bool(target.build_system.is_phitex_live_build())
                       if build_busy else False)

        # 正向同步必须取触发编辑的光标位置。倒计时期间切到另一工程时，
        # 不能把当前标签的光标发给本工程 Root 的 SyncTeX。
        active_document = document

        # 空闲时一律先落盘再开编：所有外部构建器（pdflatex/xelatex/lualatex、
        # latexmk、tectonic、typst）的命令行都只接收文件名，编译内容来自磁盘。
        # 保存集合复用手动 F5 的依赖遍历：除触发文档与 target（Magic Root /
        # 活动 root）外，还包括已打开且脏的 input/include、subfile 与 bib；
        # 只存当前文件会让多文件工程编到旧的依赖内容。
        #
        # 忙时只有 PhiTeX live 立即写盘。它的 watch 自己排队读盘，session
        # wait 又以磁盘 hash 判定"读过当前内容"；不写盘，wait 会立刻把上一轮
        # PDF 当结果返回。传统引擎/Typst 会在构建过程中继续读取多文件或输入
        # 多遍，中途换掉源文件会让某一 pass 读到比它正在编译的版本更新的
        # 内容；保存本身已是原子替换（编译器不会读到半份文件），延后仍是为了
        # 让本轮构建读到的版本自洽。保持原行为，等空闲后的重试再保存、补编。
        saved = True
        if not build_busy or phitex_live:
            try:
                documents_to_save = list(
                    self.workspace.actions._build_documents_to_save(
                        target, document))
            except Exception:
                # 依赖遍历只是"尽量多保存相关文件"，不能让它拖垮自动构建；
                # 退回至少保存触发文档与 target。
                documents_to_save = []
            # 定时器属于触发它的文档；若用户在倒计时期间切走，也要保证这份
            # 编辑落盘。只以 target/document 为种子，不把当前活动的无关文档
            # 卷进这次保存。
            for required_document in (document, target):
                if not any(required_document is item
                           for item in documents_to_save):
                    documents_to_save.append(required_document)
            for dirty_document in documents_to_save:
                if dirty_document.source_buffer.get_modified():
                    if not dirty_document.save_to_disk():
                        # 保存失败（toast 已由 save_to_disk 弹出）。PhiTeX
                        # 忙时仍排重试，磁盘恢复后还能补上；闲时跳过本轮。
                        saved = False
                        break

        # if a build is currently running, retry shortly so the latest
        # edits get built once it finishes instead of being dropped.
        if build_busy:
            count = self._retry_counts.get(document, 0) + 1
            # 排队本身不提示：按钮区正在构建的状态已经说明编辑没丢，等它结束
            # 就会编。这里也绝不放弃——在途构建结束后必须补编最新内容，否则
            # 用户停手时最后一次编辑就永远进不了 PDF。超过退避分界后只拉长
            # 轮询间隔，不会丢弃这次编辑。
            self._retry_counts[document] = count
            # 重试间隔跟着构建节奏走：1s 是为"一次构建一两秒"设计的，PhiTeX
            # 增量只要 ~90ms，撞车基本只发生在冷启动那一次；拿 1s 去等一次
            # 90ms 的腾空，等于把预览白白拖慢一个数量级。取 300ms（约 2 倍
            # 节奏），10 次仍覆盖 ~3s，够一次冷启动。PhiTeX 下超过这个范围
            # （例如一次全量重编）就退避到 1s 继续排队。
            if phitex_live and count <= self.MAX_RETRIES:
                retry_ms = self.PHITEX_RETRY_INTERVAL_MS
            else:
                retry_ms = self.RETRY_INTERVAL_MS
            self.schedule_build(document, retry_ms)
            return False

        # 走到这里说明构建已空闲：之前的忙重试计数（若有）作废，下次编辑从头计。
        self._retry_counts.pop(document, None)

        if not saved:
            # 闲分支：写盘失败就不开编，等下一次编辑重新触发。
            return False

        # PhiTeX 的 `session compare` 在 watch 主循环上同步构建 diff 文档：
        # 在途 compare 期间发起新构建，`session wait` 只能排在 compare 后面
        # （大文档首跑可达数十秒），界面会一直计时、正式 PDF 也不更新。
        # 磁盘已经按上面落盘，watch 会在 compare 结束后自动看到最新编辑；
        # 这里只把 NeoSetzer 的构建轮次延后到 compare 腾空，避免虚假的
        # "正在构建"计时。
        diff_review = getattr(target.build_system, 'diff_review', None)
        compare_running = (diff_review is not None
                           and callable(getattr(diff_review, 'is_query_running', None))
                           and diff_review.is_query_running())
        if compare_running and target.build_system.is_phitex_live_build():
            count = self._retry_counts.get(document, 0) + 1
            self._retry_counts[document] = count
            if count <= self.MAX_RETRIES:
                retry_ms = self.PHITEX_RETRY_INTERVAL_MS
            else:
                retry_ms = self.RETRY_INTERVAL_MS
            self.schedule_build(document, retry_ms)
            return False

        # 标记本次构建为自动构建触发。build_log.update_items 据此选用
        # auto_build_autoshow_log 阈值（默认 errors_warnings，只露摘要条），
        # 与手动构建的 autoshow_build_log 互不覆盖。
        target.build_system.is_auto_build = True
        target.build_system.build_and_forward_sync(active_document)
        return False

    def schedule_result_recheck(self, document):
        '''构建结果与 PhiTeX session 的最新构建不同步时，不等用户再编辑就补一次。

        自动编译只由 buffer 'changed' 触发，而"改对了却没重新编译、只有手动 F5
        才报成功"的另一半原因就在这里：一次不同步的结果（`wait` 按内容 hash 命中
        旧构建、`session problems` 报的是另一次构建）会一直停在那儿。watch 有
        "编辑停顿"防抖，稍等再问一次就对齐了，所以这里排一次短延迟的普通构建
        轮次，而不是要求用户再敲一个字。

        由 BuildSystem._note_phitex_result_freshness 调用；上限防止自旋。
        '''
        if document not in self.workspace.open_documents:
            return
        if not self._auto_build_values(document)[0]:
            return
        if document.get_filename() == None:
            return
        count = self._recheck_counts.get(document, 0) + 1
        if count > self.MAX_RECHECKS:
            return
        self._recheck_counts[document] = count
        self.schedule_build(document, self.RECHECK_DELAY_MS)

    def clear_result_recheck(self, document):
        '''结果已与 session 同步：清掉重查预算，下次不同步时重新从 1 计。'''
        self._recheck_counts.pop(document, None)
