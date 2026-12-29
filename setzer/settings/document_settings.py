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

import os.path

from setzer.app.service_locator import ServiceLocator
from setzer.helpers.persistence import (
    load_json, save_json, migrate_pickle_to_json,
)
from setzer.helpers.document_state_paths import (
    state_paths, legacy_state_paths,
)


class DocumentSettings():

    # 支持 per-document 覆盖的偏好设置键列表。
    # None/缺失 = 使用全局默认；有值 = 使用覆盖值。
    _OVERRIDABLE_KEYS = (
        'latex_interpreter',
        'spaces_instead_of_tabs',
        'tab_width',
        'auto_build',
        'auto_build_delay',
        'use_latexmk',
        'cleanup_build_files',
        'enable_synctex',
        'tikz_live_preview',
        'tikz_preview_delay',
    )

    def get_document_override(document, preference_key):
        """返回 per-document 覆盖值。None 表示使用全局默认。"""
        if document.filename is None:
            return None
        overrides = getattr(document, '_per_document_overrides', {})
        return overrides.get(preference_key)

    def set_document_override(document, preference_key, value):
        """设置 per-document 覆盖。value=None 表示清除（回到全局默认）。"""
        if document.filename is None:
            return
        if not hasattr(document, '_per_document_overrides'):
            document._per_document_overrides = {}
        if value is None:
            document._per_document_overrides.pop(preference_key, None)
        else:
            document._per_document_overrides[preference_key] = value
        DocumentSettings.save_document_state(document)
        document.add_change_code('document_settings_changed',
                                 (preference_key, value))

    def get_effective_value(document, settings, preference_key):
        """返回有效值：per-document 覆盖 > 全局默认。"""
        override = DocumentSettings.get_document_override(document, preference_key)
        if override is not None:
            return override
        return settings.get_value('preferences', preference_key)

    def load_document_state(document):
        if document.filename == None: return

        config_folder = ServiceLocator.get_config_folder()
        json_path, _ = state_paths(document.filename, config_folder)

        # 非 LaTeX 文档只加载书签状态
        if not document.is_latex_document():
            document_data = load_json(json_path)
            if not isinstance(document_data, dict):
                return
            DocumentSettings.update_general_state(document, document_data)
            return

        # 以下为 LaTeX 文档的完整状态加载
        # 一次性迁移：新名文件不存在时，查找旧 base64 名文件并迁移过来。
        # - 旧 .json 已存在（上一版本已迁移到 JSON 但仍用 base64 名）→ 重命名
        # - 旧 .pickle 已存在（更早版本）→ pickle→json 迁移并写到新名
        # - 都不存在 → 全新用户，无状态可加载
        # 迁移失败（如权限问题）静默回退到无状态加载，不阻塞文档打开。
        if not os.path.exists(json_path):
            legacy_json, legacy_pickle = legacy_state_paths(document.filename, config_folder)
            if os.path.exists(legacy_json):
                try:
                    os.rename(legacy_json, json_path)
                except OSError:
                    pass
            elif os.path.exists(legacy_pickle):
                migrate_pickle_to_json(json_path, legacy_pickle)
        else:
            # 新名 .json 已存在，但可能同时存在未被清理的旧 .pickle。
            # migrate_pickle_to_json 在 .json 已存在时是 no-op，安全调用。
            _, legacy_pickle = legacy_state_paths(document.filename, config_folder)
            migrate_pickle_to_json(json_path, legacy_pickle)

        document_data = load_json(json_path)
        if not isinstance(document_data, dict):
            return
        DocumentSettings.update_document(document, document_data)

    def update_general_state(document, document_data):
        """Restore general (non-LaTeX-specific) document state."""
        # restore bookmarks (general editor feature for all document types)
        bookmark_lines = document_data.get('bookmarks', [])
        if isinstance(bookmark_lines, list) and bookmark_lines:
            document.bookmarks.load_bookmarks_from_data(bookmark_lines)
        DocumentSettings._restore_ai_annotations(document, document_data)
        # restore recent symbols
        recent_symbols = document_data.get('recent_symbols', [])
        document.recent_symbols = (list(recent_symbols)
                                   if isinstance(recent_symbols, (list, tuple))
                                   else [])
        # Typst 的 Web 预览没有 Poppler/滚动偏移，页码由页面自己维护：
        # 在这里把上次页码交给预览对象（工具链未挂接时先寄存到 document）。
        if document.is_typst_document():
            DocumentSettings._restore_typst_preview_page(document, document_data)

    @staticmethod
    def _restore_ai_annotations(document, document_data):
        annotations = getattr(document, 'ai_annotations', None)
        loader = getattr(annotations, 'load_from_data', None)
        if callable(loader):
            annotations_data = document_data.get('ai_annotations', [])
            loader(annotations_data if isinstance(annotations_data, list) else [])

    @staticmethod
    def _restore_typst_preview_page(document, document_data):
        page = document_data.get('preview_page')
        try:
            page = int(page)
        except (TypeError, ValueError, OverflowError):
            return
        if page < 0:
            return
        preview = getattr(document, 'preview', None)
        set_page = getattr(preview, 'set_initial_page', None)
        if callable(set_page):
            set_page(page)
        else:
            # 会话恢复的非活跃文档是轻量构造：预览在激活时才建，
            # 先寄存，等 _attach_typst_toolchain 再交给预览对象。
            document._pending_typst_page = page

    @staticmethod
    def _typst_preview_page(document):
        '''当前 Typst 预览页码（1-based）；拿不到返回 None。'''
        preview = getattr(document, 'preview', None)
        get_page = getattr(preview, 'get_current_page', None)
        if callable(get_page):
            page = get_page()
            if page is not None:
                return page
        # 轻量/未激活文档：预览不存在，保留待应用的页码（原样写回）。
        try:
            page = int(getattr(document, '_pending_typst_page', None))
        except (TypeError, ValueError):
            return None
        return page if page >= 0 else None

    def _has_latex_toolchain(document):
        '''LaTeX 工具链（BuildSystem / Preview）是否已挂接。

        会话恢复的非活跃文档走轻量构造，两者在激活（set_active_document →
        _attach_latex_toolchain）前不存在。'''
        return (getattr(document, 'build_system', None) is not None
                and getattr(document, 'preview', None) is not None)

    @staticmethod
    def _is_save_date_stale(document, document_data):
        '''save_date 守卫：文件自状态保存后被改动则返回 True（跳过位置相关
        状态：折叠区域、预览滚动位置等）。save_date 为 None 时不判过期。'''
        save_date = document_data.get('save_date')
        if (not isinstance(save_date, (int, float))
                or isinstance(save_date, bool)):
            return False
        try:
            return save_date <= os.stat(document.filename).st_mtime - 0.001
        except (OSError, TypeError):
            return False

    @staticmethod
    def _restore_diff_baseline(document, document_data):
        '''恢复上一轮 Diff 基线（比什么、从哪儿开始比的）。

        保存的是引用而不是结果：结果（diff PDF + 矩形）是临时产物，重启后
        路径多半已失效；而引用还在，就能在第一次构建后重新 compare 出完全
        一样的东西。

        三条失效判定，任一命中就丢弃（宁可回到空状态让用户重取，也不要拿
        对不上号的引用比出满屏假改动）：
          * 状态里没有这个键（旧版本存档 / 从未取过基线）；
          * 文件通道的快照文件已不存在（`.phitex clean`、用户删了目录）；
          * 文档已另存为/移动（快照指向的是另一个文件）。

        git 通道的 sha 无法在启动时廉价校验（要起子进程），交给第一次
        compare 的退出码处理——请求级失败本来就被静默忽略。
        '''
        saved = document_data.get('diff_baseline')
        # 接受集合独立于基线：即使基线失效（快照被删、文档另存），"我看过
        # 哪些块"也该尽量保留——它们的指纹是针对内容的，换了基线后同样的
        # 内容仍对应同样的指纹。
        accepted = document_data.get('diff_accepted_blocks')
        undecided = document_data.get('diff_undecided_blocks')
        if not isinstance(saved, dict):
            DocumentSettings._restore_accepted_only(
                document, accepted, undecided)
            return
        ref = saved.get('ref')
        if not isinstance(ref, str) or not ref:
            DocumentSettings._restore_accepted_only(
                document, accepted, undecided)
            return

        import os
        filename = document.get_filename()
        saved_filename = saved.get('filename')
        if filename and saved_filename:
            if os.path.abspath(filename) != os.path.abspath(saved_filename):
                DocumentSettings._restore_accepted_only(document, accepted)
                return
        if os.path.isabs(ref) and not os.path.isfile(ref):
            # 文件通道的快照没了：引用指向一个不存在的文件。
            DocumentSettings._restore_accepted_only(document, accepted)
            return

        # 工具链可能还没挂接（会话恢复的非活跃文档）：先寄存，等
        # latex_toolchain_ready 时再由 _apply_pending_diff_baseline 装上。
        pending = {
            'ref': ref,
            'source': saved.get('source'),
            'filename': saved_filename,
            'text': saved.get('text'),
            'file_untracked': bool(saved.get('file_untracked')),
            'accepted': document_data.get('diff_accepted_blocks'),
            'undecided': undecided,
        }
        if DocumentSettings._has_latex_toolchain(document):
            DocumentSettings._apply_diff_baseline(document, pending)
        else:
            document._pending_diff_baseline = pending

    @staticmethod
    def _restore_accepted_only(document, accepted, undecided=None):
        """只恢复接受/待定集（基线缺失或失效时）。

        没有工具链就寄存到文档上，等 latex_toolchain_ready 再装。
        """
        build_system = getattr(document, 'build_system', None)
        diff_review = getattr(build_system, 'diff_review', None)
        if isinstance(accepted, (list, tuple, set, frozenset)):
            restore = getattr(diff_review, 'restore_accepted_blocks', None)
            if callable(restore):
                restore(accepted)
            else:
                document._pending_diff_accepted = accepted
        if isinstance(undecided, (list, tuple, set, frozenset)):
            restore = getattr(diff_review, 'restore_undecided_blocks', None)
            if callable(restore):
                restore(undecided)
            else:
                document._pending_diff_undecided = undecided

    @staticmethod
    def _apply_diff_baseline(document, pending):
        '''把寄存的基线真正装到 DiffReview 上（工具链就绪后也可能走这里）。'''
        build_system = getattr(document, 'build_system', None)
        diff_review = getattr(build_system, 'diff_review', None)
        if diff_review is None:
            return
        text = pending.get('text')
        if not isinstance(text, str):
            text = None
        diff_review.arm_baseline(pending.get('ref'), text,
                                 source=pending.get('source') or 'manual')
        diff_review.baseline_filename = pending.get('filename')
        # arm_baseline 对非 git 通道会清掉该标记；只有保存值明确为真时才
        # 恢复“文件不在基线提交里”的解释。
        if pending.get('file_untracked'):
            diff_review.baseline_file_untracked = True
        restore = getattr(diff_review, 'restore_accepted_blocks', None)
        if callable(restore):
            restore(pending.get('accepted'))
        restore_undecided = getattr(
            diff_review, 'restore_undecided_blocks', None)
        if callable(restore_undecided):
            restore_undecided(pending.get('undecided'))

    @staticmethod
    def apply_pending_diff_baseline(document):
        '''工具链刚挂接时补装寄存的基线（幂等）。'''
        pending = getattr(document, '_pending_diff_baseline', None)
        if pending is not None:
            document._pending_diff_baseline = None
            DocumentSettings._apply_diff_baseline(document, pending)
        # 基线失效时只寄存了接受集合：工具链一到就补装，否则这份“我看过
        # 哪些块”会永远丢失。
        accepted = getattr(document, '_pending_diff_accepted', None)
        undecided = getattr(document, '_pending_diff_undecided', None)
        if accepted is None and undecided is None:
            return
        build_system = getattr(document, 'build_system', None)
        diff_review = getattr(build_system, 'diff_review', None)
        if diff_review is None:
            return
        if accepted is not None:
            document._pending_diff_accepted = None
            restore = getattr(diff_review, 'restore_accepted_blocks', None)
            if callable(restore):
                restore(accepted)
        if undecided is not None:
            document._pending_diff_undecided = None
            restore = getattr(diff_review, 'restore_undecided_blocks', None)
            if callable(restore):
                restore(undecided)

    @staticmethod
    def restore_interpreter_override(document, document_data):
        '''恢复每文档的引擎选择。

        它与编译日志的新鲜度无关：引擎选择不依赖 .tex 自上次构建后改没改过。
        原先这行写在 _restore_build_log_state 的 mtime 门控里，于是"构建后
        编辑过"或"从未构建过"的文档一重启就退回默认引擎；更糟的是随后
        save_document_state 会把 None 写回存档，用户的选择就此永久消失。
        '''
        if not document.is_latex_document():
            return
        if not DocumentSettings._has_latex_toolchain(document):
            return
        interpreter = document_data.get('latex_interpreter')
        if isinstance(interpreter, str):
            document.build_system.latex_interpreter = interpreter

    def _restore_build_log_state(document, document_data):
        '''恢复持久化的编译日志 / SyncTeX 状态到 document.build_system。

        仅当「编译时刻的 .tex mtime」与当前一致时才恢复——诊断高亮行号
        依赖行号不漂移；文件已改动则跳过，等下次编译重建。
        '''
        build_log_mtime = document_data.get('build_log_mtime')
        if not isinstance(build_log_mtime, (int, float)) or isinstance(build_log_mtime, bool):
            build_log_mtime = None
        try:
            tex_mtime = os.stat(document.filename).st_mtime
        except OSError:
            tex_mtime = None
        if (build_log_mtime is not None and tex_mtime is not None
                and abs(build_log_mtime - tex_mtime) <= 0.001):
            if document.is_latex_document():
                build_log_data = DocumentSettings._sanitize_build_log_data(
                    document_data.get('build_log_data'))
                document.build_system.build_log_data = build_log_data
                document.build_system.document_has_been_built = bool(
                    document_data.get('has_been_built', False))
                document.build_system.build_time = document_data.get('build_time')
                document.build_system.has_synctex_file = bool(
                    document_data.get('has_synctex_file', False))
                document.build_system.build_log_mtime = build_log_mtime
                document.build_system.update_can_sync()

    @staticmethod
    def _sanitize_build_log_data(value):
        empty = {
            'items': [], 'error_count': 0,
            'warning_count': 0, 'badbox_count': 0}
        if not isinstance(value, dict) or not isinstance(value.get('items'), list):
            return empty
        valid_types = {'Error', 'Warning', 'Badbox'}
        items = []
        for item in value['items']:
            if (not isinstance(item, (list, tuple)) or len(item) != 5
                    or item[0] not in valid_types
                    or not isinstance(item[1], str)
                    or not isinstance(item[2], (str, type(None)))
                    or not isinstance(item[3], (int, type(None)))
                    or isinstance(item[3], bool)
                    or not isinstance(item[4], str)):
                continue
            items.append(tuple(item))
        return {
            'items': items,
            'error_count': sum(item[0] == 'Error' for item in items),
            'warning_count': sum(item[0] == 'Warning' for item in items),
            'badbox_count': sum(item[0] == 'Badbox' for item in items),
        }

    @staticmethod
    def _latex_preview_page(preview):
        '''当前 LaTeX 预览页码（1-based）；布局/文档未就绪返回 None。'''
        try:
            if preview.layout is None or preview.poppler_document is None:
                return None
            page = preview.layout.get_page_by_offset(
                preview.view.content.scrolling_offset_y)
            total = preview.poppler_document.get_n_pages()
            if page is None:
                return None
            return max(1, min(int(page), max(total, 1)))
        except Exception:
            return None

    def _restore_preview_state(document, document_data):
        '''恢复持久化的 PDF 预览状态（文件、缩放模式、滚动位置）。'''
        pdf_filename = document_data.get('pdf_filename')
        if not isinstance(pdf_filename, str):
            pdf_filename = None
        pdf_date = document_data.get('pdf_date')
        if not isinstance(pdf_date, (int, float)) or isinstance(pdf_date, bool):
            pdf_date = None
        xoffset = document_data.get('xoffset', 0.0)
        yoffset = document_data.get('yoffset', 0.0)
        zoom_level = document_data.get('zoom_level')
        if not isinstance(zoom_level, (int, float)) or isinstance(zoom_level, bool):
            zoom_level = None
        if not isinstance(xoffset, (int, float)):
            xoffset = 0.0
        if not isinstance(yoffset, (int, float)):
            yoffset = 0.0
        try:
            preview_page = int(document_data.get('preview_page'))
        except (TypeError, ValueError, OverflowError):
            preview_page = None
        if preview_page is not None and preview_page < 1:
            preview_page = None

        if not document.is_latex_document():
            return
        preview = document.preview
        manager = preview.zoom_manager

        if pdf_filename == None:
            # 还没有 PDF（首次构建尚未完成）：先记下页码，等布局建好再跳。
            if preview_page is not None:
                manager._restore_page_pending = preview_page
            return
        # 原: os.path.isfile(pdf_filename) + os.path.getmtime(pdf_filename) 两次
        # stat。改用单次 os.stat：FileNotFoundError 即文件不存在；st_mtime 兼用。
        try:
            pdf_st = os.stat(pdf_filename)
        except (OSError, ValueError):
            if preview_page is not None:
                manager._restore_page_pending = preview_page
            return

        # pdf_filename 不依赖 PDF 内容，始终恢复。缩放恢复改为按“模式”进行：
        # 新版本保存了 zoom_mode（fit_to_width / fit_to_text_width / fit_to_height /
        # manual），fit 模式的具体级别依赖布局与视口，留待首帧布局建立后由
        # update_dynamic_zoom_levels 按模式推导并（fit_to_text_width 时）居中；
        # 旧版本无 zoom_mode，则沿用旧行为直接恢复保存的精确级别（记为 manual）。
        # 横向居中（fit_to_text_width）因此可在重启后复现，且重编译/缩放窗口后
        # 也始终正确。
        # 只填路径不读盘 = 预览区空白（"No preview available"），这正是
        # 切到会话恢复的标签页时看到的现象。两种必须补读的情形：
        # 1) 还没有内存文档（Preview 构造时旁边没有 <tex 主名>.pdf，见
        #    Preview._initialize_pdf_from_filename）；
        # 2) 已经自举/加载的是另一份产物（自定义输出目录时 PDF 不在
        #    .tex 旁边，状态里记的才是构建产物路径）。
        reload_pdf = (preview.poppler_document is None
                      or preview.pdf_filename != pdf_filename)
        preview.set_pdf_filename(pdf_filename)
        if reload_pdf:
            preview.load_pdf()

        zoom_mode = document_data.get('zoom_mode')
        valid_modes = ('fit_to_width', 'fit_to_text_width', 'fit_to_height', 'manual')
        if zoom_mode in valid_modes:
            manager.zoom_mode = zoom_mode
            if zoom_mode == 'manual' and zoom_level is not None:
                manager.set_zoom_level(zoom_level)
        else:
            manager.zoom_mode = 'manual'
            if zoom_level is not None:
                manager.set_zoom_level(zoom_level)

        # 仅当磁盘上的 PDF 与状态保存时是同一个文件（mtime 在 1 秒容差内匹配）
        # 才恢复精确滚动位置。PDF 重建后页数/尺寸可能变化，旧 (xoffset, yoffset)
        # 会指到错位的地方。滚动位置暂存到 _restore_pending，待首帧布局就绪后
        # 在 on_layout_changed 中应用（fit_to_text_width 仅恢复垂直位置，水平由居中
        # 决定），避免恢复一个依赖旧视口宽度的绝对水平偏移。
        #
        # PDF 已被重建（mtime 不匹配）时退一步按页码恢复：页码比绝对偏移更能
        # 承受页数/纸张变化，也覆盖“启动时自动构建先改了 PDF”的场景。
        #
        # Offsets of the single page view depend on the window height, and are
        # wrong if the view was switched since: restore the page there as well.
        single_page = bool(getattr(preview, 'single_page', False)
                           or document_data.get('preview_single_page'))
        if (pdf_date is not None and abs(pdf_st.st_mtime - pdf_date) <= 1
                and not (single_page and preview_page is not None)):
            manager._restore_page_pending = None
            manager._restore_pending = (xoffset, yoffset, manager.zoom_mode)
            # 若布局此刻已就绪（如内存中已有该文档），先用 update_dynamic_zoom_levels
            # 按恢复的 zoom_mode 重新推导级别并（fit_to_text_width 时）居中，再
            # on_layout_changed 应用暂存的滚动位置；否则交给首帧 layout_changed。
            if preview.layout is not None:
                manager.update_dynamic_zoom_levels()
                manager.on_layout_changed()
        elif preview_page is not None:
            manager._restore_pending = None
            manager._restore_page_pending = preview_page
            if preview.layout is not None:
                manager.update_dynamic_zoom_levels()
                # update_dynamic 可能已经触发 layout_changed 消费掉页码，随后
                # 又被 fit 模式的自动偏移滚动覆盖：补回一次，保证最终停在该页。
                if manager._restore_page_pending is None:
                    manager._restore_page_pending = preview_page
                manager.on_layout_changed()

    @staticmethod
    def _restore_folded_regions(document, document_data):
        folded_regions = document_data.get('folded_regions', [])
        if isinstance(folded_regions, list):
            document.code_folding.set_initial_folded_regions(folded_regions)

    def apply_pending_latex_state(document, document_data):
        '''应用延迟的 LaTeX 状态（build log / 折叠 / PDF 预览）。

        由 workspace._attach_latex_toolchain 在 BuildSystem / Preview 就绪后
        调用，处理 load_document_state 时因工具链未挂接而暂存到
        document._pending_document_data 的整份状态数据。逻辑与
        update_document 的尾部完全一致（build log → save_date 守卫 → 折叠
        区域 → 预览），抽出共用以防行为漂移。
        '''
        DocumentSettings.restore_interpreter_override(document, document_data)
        DocumentSettings._restore_build_log_state(document, document_data)
        if DocumentSettings._is_save_date_stale(document, document_data):
            return
        DocumentSettings._restore_folded_regions(document, document_data)
        DocumentSettings._restore_preview_state(document, document_data)

    def update_document(document, document_data):
        # 加载 per-document 偏好覆盖（统一容器）。
        # 缺失时默认空 dict，不影响已有行为。
        overrides = document_data.get('per_document_overrides', {})
        document._per_document_overrides = (
            dict(overrides) if isinstance(overrides, dict) else {})
        DocumentSettings.restore_interpreter_override(document, document_data)

        # Diff 基线：恢复"上一轮比到哪儿"。失效的一律丢弃，宁可回到空状态
        # 让用户重取，也不要拿一个对不上号的引用比出满屏假改动。
        DocumentSettings._restore_diff_baseline(document, document_data)

        # 最近符号按文档区分：优先取状态文件中的 recent_symbols，缺失则保持默认空列表。
        # 放在最前，确保即便后续因 save_date 或 PDF 缺失等提前 return，最近符号仍被恢复。
        recent_symbols = document_data.get('recent_symbols', [])
        document.recent_symbols = (list(recent_symbols)
                                   if isinstance(recent_symbols, (list, tuple))
                                   else [])

        # restore bookmarks (general editor feature for all document types)
        bookmark_lines = document_data.get('bookmarks', [])
        if isinstance(bookmark_lines, list) and bookmark_lines:
            document.bookmarks.load_bookmarks_from_data(bookmark_lines)
        DocumentSettings._restore_ai_annotations(document, document_data)

        # 恢复文档结构折叠状态：list → set。放在 save_date 检查之前，
        # 确保即便后续因文件修改等提前 return，折叠状态也已恢复。
        collapsed_sections = document_data.get('structure_collapsed', [])
        try:
            document.collapsed_sections = (
                set(collapsed_sections)
                if isinstance(collapsed_sections, (list, tuple, set, frozenset))
                else set())
        except TypeError:
            document.collapsed_sections = set()

        # LaTeX 文档且工具链未挂接（会话恢复的非活跃轻量文档）：build log /
        # 预览状态的恢复目标（document.build_system / document.preview）尚不
        # 存在。把整份 document_data 暂存到 _pending_document_data，等
        # _attach_latex_toolchain 挂上工具链后经 apply_pending_latex_state 补用。
        # 不依赖工具链的部分（书签/覆盖项/结构折叠集合，见上）已在前面恢复；
        # 折叠区域受 save_date 守卫约束，此处按同一守卫先行恢复，保证文档即使
        # 从未被激活，其折叠状态也已可用于读写与再次持久化。
        if document.is_latex_document() and not DocumentSettings._has_latex_toolchain(document):
            document._pending_document_data = document_data
            if not DocumentSettings._is_save_date_stale(document, document_data):
                DocumentSettings._restore_folded_regions(document, document_data)
            return

        # —— 编译日志诊断：独立于 save_date 守卫，按「编译时刻的 .tex mtime」
        # 判断新鲜度 —— 只要 .tex 自该次构建后未被改动，就恢复错误/警告行号
        # 并重绘高亮；文件若已改动则行号可能错位，跳过以免误导。
        DocumentSettings._restore_build_log_state(document, document_data)

        # save_date 守卫：文件自状态保存后被改动则跳过位置相关状态（折叠/预览）。
        if DocumentSettings._is_save_date_stale(document, document_data):
            return

        DocumentSettings._restore_folded_regions(document, document_data)

        DocumentSettings._restore_preview_state(document, document_data)

    def save_document_state(document):
        if document.filename == None: return
        if (getattr(document, '_content_pending', False) is True
                or getattr(document, '_content_unavailable', False) is True):
            # 正文尚未载入或首次读取失败时，没有真实内容与解析结果。不要用
            # 空折叠区域、空诊断或 save_date=None 覆盖该文件上次的状态；
            # 内容就绪后这些标志清除，后续关闭/构建会正常保存。
            return

        document_data = dict()
        # 保存书签 (所有文档类型)
        document_data['bookmarks'] = document.bookmarks.get_data_for_persistence()
        document_data['recent_symbols'] = list(getattr(document, 'recent_symbols', []))
        annotations = getattr(document, 'ai_annotations', None)
        get_annotations_data = getattr(annotations, 'get_data_for_persistence', None)
        if callable(get_annotations_data):
            try:
                annotation_data = get_annotations_data()
            except Exception:
                annotation_data = []
            if annotation_data:
                document_data['ai_annotations'] = annotation_data

        # 非 LaTeX 文档只保存书签、最近符号与 Typst 预览页码
        if not document.is_latex_document():
            page = DocumentSettings._typst_preview_page(document)
            if page is not None:
                document_data['preview_page'] = page
            config_folder = ServiceLocator.get_config_folder()
            json_path, _ = state_paths(document.filename, config_folder)
            try:
                save_json(json_path, document_data)
            except (OSError, TypeError, ValueError):
                pass
            return

        # LaTeX 文档保存完整状态。
        document_data['save_date'] = document.save_date
        # 折叠区域状态：含内容锚点（起始/结束行文本 + 跨度）与绝对行号，
        # 按内容锚点恢复以抵抗文档他处增删行导致的行号偏移错位。
        document_data['folded_regions'] = document.code_folding.get_folded_regions()
        # build_system / preview 可能尚未挂接（会话恢复的非活跃轻量文档）。
        # 此时优先回写 _pending_document_data 中暂存的旧状态——那是该文档
        # 上次持久化的真实状态，原样写回不丢信息；没有 pending 数据才写
        # 默认空状态。若直接用空状态覆盖，用户重启后未激活过的文档会丢失
        # 编译日志与 PDF 预览位置。
        build_system = getattr(document, 'build_system', None)
        pending_data = getattr(document, '_pending_document_data', None)
        if build_system is not None:
            document_data['build_log_data'] = build_system.build_log_data
            document_data['has_been_built'] = build_system.document_has_been_built
            document_data['build_time'] = build_system.build_time
            document_data['latex_interpreter'] = build_system.latex_interpreter
            document_data['has_synctex_file'] = build_system.has_synctex_file
            document_data['build_log_mtime'] = build_system.build_log_mtime
        elif pending_data is not None and 'build_log_data' in pending_data:
            for key in ('build_log_data', 'has_been_built', 'build_time',
                        'latex_interpreter', 'has_synctex_file', 'build_log_mtime'):
                if key in pending_data:
                    document_data[key] = pending_data[key]
        else:
            # 与 BuildSystem.__init__ 的初始值保持一致。
            document_data['build_log_data'] = {'items': list(), 'error_count': 0, 'warning_count': 0, 'badbox_count': 0}
            document_data['has_been_built'] = False
            document_data['build_time'] = None
            document_data['latex_interpreter'] = None
            document_data['has_synctex_file'] = False
            document_data['build_log_mtime'] = None

        # 保存 per-document 偏好覆盖。空 dict 不写入以减小文件体积。
        overrides = getattr(document, '_per_document_overrides', {})
        if overrides:
            document_data['per_document_overrides'] = dict(overrides)

        # Diff 基线：让"关了应用再打开，还能接着看这轮改动"成立。
        # 只存引用与来源，不存正文（git 通道是 sha，文件通道是
        # .neosetzer/ai-baseline/ 下的副本路径）——正文体积大且会随
        # 每轮取基线重写，存进状态文件只会让它膨胀。
        build_system = getattr(document, 'build_system', None)
        diff_review = getattr(build_system, 'diff_review', None)
        if diff_review is not None:
            if diff_review.has_baseline:
                document_data['diff_baseline'] = {
                    'ref': diff_review.baseline_ref,
                    'source': diff_review.baseline_source,
                    'filename': diff_review.baseline_filename,
                    # 基线时刻的正文必须存：它同时是"正文变没变"的判定基准，
                    # 重启后不可能再还原出当时那份 buffer。相比整篇 PDF 小得多。
                    'text': diff_review.baseline_text,
                    # 文件不在基线提交里时整篇按新增显示，说明文案需要这个标记。
                    'file_untracked': bool(
                        getattr(diff_review, 'baseline_file_untracked', False)),
                }
            # 已接受的块指纹：接受是显示层决定，但必须跨会话保持——否则
            # 重启后"我看过的那些块"又全冒出来。基线被 Clear 后也保留。
            accepted = diff_review.accepted_blocks()
            if accepted:
                document_data['diff_accepted_blocks'] = sorted(accepted)
            undecided = diff_review.undecided_blocks()
            if undecided:
                document_data['diff_undecided_blocks'] = sorted(undecided)

        doc_preview = getattr(document, 'preview', None)
        if doc_preview is not None:
            document_data['pdf_filename'] = doc_preview.pdf_filename
            document_data['pdf_date'] = doc_preview.get_pdf_date()
            document_data['xoffset'] = doc_preview.view.content.scrolling_offset_x
            document_data['yoffset'] = doc_preview.view.content.scrolling_offset_y
            document_data['zoom_level'] = doc_preview.zoom_manager.zoom_level
            document_data['zoom_mode'] = doc_preview.zoom_manager.zoom_mode
            document_data['preview_single_page'] = doc_preview.single_page
            page = DocumentSettings._latex_preview_page(doc_preview)
            if page is not None:
                document_data['preview_page'] = page
        elif pending_data is not None and 'pdf_filename' in pending_data:
            for key in ('pdf_filename', 'pdf_date', 'xoffset', 'yoffset',
                        'zoom_level', 'zoom_mode', 'preview_page',
                        'preview_single_page'):
                if key in pending_data:
                    document_data[key] = pending_data[key]
        else:
            # 与 Preview 初始状态一致：无 PDF、无滚动偏移。
            document_data['pdf_filename'] = None
            document_data['pdf_date'] = None
            document_data['xoffset'] = 0.0
            document_data['yoffset'] = 0.0
            document_data['zoom_level'] = None
            document_data['zoom_mode'] = ServiceLocator.get_settings().get_value('preferences', 'preview_zoom')
        # 文档结构折叠状态：set → list 便于 JSON 序列化。
        document_data['structure_collapsed'] = list(document.collapsed_sections)

        # 文件名走 state_paths（hash+basename 可读方案）。save_document_state
        # 入口已守卫 document.filename != None，此处不会收到 None。
        config_folder = ServiceLocator.get_config_folder()
        json_path, _ = state_paths(document.filename, config_folder)
        try:
            save_json(json_path, document_data)
        except (OSError, TypeError, ValueError):
            pass
