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
from gi.repository import Gtk, Gdk, GLib
import copy
import os
import os.path
import pickle

from setzer.helpers.observable import Observable
from setzer.helpers import system_language
from setzer.helpers.accelerators import ACTION_ALIAS_DEFAULTS
from setzer.helpers.persistence import (
    load_json, save_json, migrate_pickle_to_json,
)


# 设置文件的导出格式标识与版本。导入时据此区分「本程序生成的文件」与
# 任意 JSON，并拒绝更高版本写入的未知结构。
SETTINGS_FILE_FORMAT = 'neosetzer-settings'
SETTINGS_FILE_VERSION = 2

OVERVIEW_MAP_SIZES = ('proportional', 'fill', 'fit')

# 枚举型偏好：导入时只接受列出的取值，否则偏好页下拉框的 .index() 会抛错。
# 未列出的字符串键只做类型校验（如路径、字体、快捷键等自由文本）。
_IMPORT_ENUM_VALUES = {
    'overview_map_size': OVERVIEW_MAP_SIZES,
    'autoshow_build_log': ('errors', 'errors_warnings', 'all', 'never'),
    'auto_build_autoshow_log': ('errors', 'errors_warnings', 'all', 'never'),
    'build_log_position': ('automatic', 'editor'),
    'build_option_system_commands': ('disable', 'restricted', 'enable'),
    'latexmk_output_chain': ('pdf', 'pdfps'),
    'build_timer': ('auto', 'always', 'never'),
    'phitex_session_retention': ('preview', 'all', 'none'),
    'phitex_engine': ('auto', 'pdflatex', 'xelatex'),
    'texwerk_share_scope': ('lan', 'tailscale', 'local'),
    'texwerk_web_compile': ('auto', 'ask', 'deny'),
    'preview_zoom': ('fit_to_width', 'fit_to_text_width', 'fit_to_height', 'manual'),
    'default_encoding': ('utf-8', 'iso-8859-1', 'windows-1252', 'utf-16'),
    'default_line_ending': ('\n', '\r\n', '\r'),
    'app_theme_mode': ('system', 'light', 'dark'),
    'on_startup': ('last_session', 'empty'),
    'auto_find_in_selection': ('never', 'always', 'multiline'),
    'snippet_completion_mode': ('automatic', 'manual'),
    'latex_interpreter': ('xelatex', 'pdflatex', 'lualatex', 'tectonic', 'phitex'),
    'language': (system_language.SYSTEM, 'en', 'zh_CN', 'zh_TW', 'de', 'es',
                 'fr', 'it', 'pt_BR'),
}

# 数值型偏好的允许区间，与偏好页 SpinRow 的 adjustment 保持一致。
_IMPORT_NUMBER_RANGES = {
    'tab_width': (1, 8),
    'max_undo_levels': (0, 10000),
    'right_margin_position': (40, 200),
    'line_spacing': (0, 12),
    'tikz_preview_delay': (0.3, 10.0),
    'auto_save_delay': (10, 600),
    'auto_build_delay': (0.5, 30.0),
    'editor_font_zoom_level': (0.1, 10.0),
    'ui_zoom_level': (0.1, 10.0),
    'texwerk_share_port': (0, 65535),
}


def _is_string_list(value):
    return all(isinstance(item, str) for item in value)


def _is_trusted_location_list(value):
    '''旧版路径字符串表示精确信任；新版字典可显式选择是否含子目录。'''
    for item in value:
        if isinstance(item, str):
            if not item.strip():
                return False
            continue
        if not isinstance(item, dict):
            return False
        if set(item) - {'path', 'recursive'}:
            return False
        path = item.get('path')
        if not isinstance(path, str) or not path.strip():
            return False
        if 'recursive' in item and not isinstance(item['recursive'], bool):
            return False
    return True


def _is_tool_list(value):
    '''AI 工具列表：每项必须是带非空 name 的字典，模板字段须为字符串列表。'''
    for tool in value:
        if not isinstance(tool, dict):
            return False
        name = tool.get('name')
        if not isinstance(name, str) or not name.strip():
            return False
        for field in ('executable', 'headed_template', 'message_template'):
            item = tool.get(field)
            if item is None:
                continue
            if field == 'executable':
                if not isinstance(item, str):
                    return False
            elif not isinstance(item, list) or not _is_string_list(item):
                return False
        if 'builtin' in tool and not isinstance(tool['builtin'], bool):
            return False
    return True


def _is_annotation_preset_list(value):
    '''批注预制提示词：name/instruction 必填，内部引用字段可选以兼容旧导出。'''
    for preset in value:
        if not isinstance(preset, dict):
            return False
        if not isinstance(preset.get('name'), str):
            return False
        if not isinstance(preset.get('instruction', ''), str):
            return False
        if 'read_only' in preset and not isinstance(preset['read_only'], bool):
            return False
        for field in ('id', 'builtin_id'):
            if field in preset and not isinstance(preset[field], str):
                return False
        if 'legacy_names' in preset:
            aliases = preset['legacy_names']
            if (not isinstance(aliases, list)
                    or not _is_string_list(aliases)):
                return False
    return True


# 结构敏感的列表型偏好：除「是列表」外还要逐项校验。
_IMPORT_LIST_VALIDATORS = {
    'ai_fix_trusted_dirs': _is_trusted_location_list,
    'ai_fix_annotation_trusted_dirs': _is_trusted_location_list,
    'ai_fix_git_trusted_dirs': _is_trusted_location_list,
    'git_trusted_repos': _is_trusted_location_list,
    'ignored_warning_types': _is_string_list,
    'ai_fix_tools': _is_tool_list,
    'ai_annotation_presets': _is_annotation_preset_list,
}


class Settings(Observable):
    ''' Settings controller for saving application state. '''

    # 设置变更通常会在同一轮 UI 交互中成批发生（例如连续调整多个偏好）。
    # 以一秒去抖合并为一次原子 JSON 替换，既缩短崩溃窗口，又避免每次控件
    # 值变更都产生同步磁盘 I/O。
    PERSISTENCE_DELAY_MS = 1000

    def __init__(self, pathname):
        Observable.__init__(self)

        self.pathname = pathname
        self._persistence_source_id = None
        # JSON 是首选持久化格式；旧 settings.pickle 一次性迁移到 settings.json。
        # 保留 .pickle 文件作为备份，不删除（用户可手动清理）。
        self._json_path = os.path.join(self.pathname, 'settings.json')
        self._pickle_path = os.path.join(self.pathname, 'settings.pickle')

        self.data = dict()
        self.defaults = dict()
        self.set_defaults()

        # 一次性迁移：旧 settings.pickle → settings.json。
        # migrate_value 解包嵌套 pickle bytes（三个 wizard 的 presets 字段
        # 旧实现存的是 pickle.dumps(current_values) 的 bytes）。
        migrate_pickle_to_json(self._json_path, self._pickle_path,
                               migrate_value=self._migrate_presets_bytes)

        if not self.unpickle():
            # 必须是深拷贝：直接别名到 defaults 后，用户每次 set_value 修改
            # 嵌套的列表 / 字典（如 tab_width 之外的 ai_fix_tools）都会同时
            # 改写默认值，重置时从被污染的 defaults 取值，表现为「重置无效」。
            self.data = copy.deepcopy(self.defaults)
            self.pickle()
        else:
            self._migrate_conflicting_shortcut_defaults()
            self._migrate_auto_build_log_preference()
            self._migrate_build_log_state()
            self._migrate_language_default_to_system()
            self._migrate_collab_enabled()
            self._drop_removed_preference_keys()
            self._merge_missing_builtin_tools()
            self._refresh_unchanged_annotation_presets()
            self._normalize_annotation_presets()

    def _migrate_language_default_to_system(self):
        '''旧版默认界面语言 'en' → 'system'（跟随系统）。

        旧实现的默认值写死 'en'，且首次运行会整份 default 落盘，所以所有
        老用户的 preferences.language 都是持久化过的值，其中绝大多数从未
        动过这项设置、存的正是当年的默认 'en'。只改 defaults 不迁移，这批
        用户永远停在英文界面。

        ``language_system_migration_done``（defaults 里默认 True）保证只跑
        一次：迁移后用户显式选回英文，存的是 'en' + 标记 True，重启后不会
        被再次改成「跟随系统」。显式选过其他语言（'de' 等）的值不动，只补
        标记。
        '''
        saved = self.data.get('preferences')
        if not isinstance(saved, dict):
            return
        if saved.get('language_system_migration_done'):
            return
        saved['language_system_migration_done'] = True
        if saved.get('language') == 'en':
            saved['language'] = system_language.SYSTEM
        self.pickle()

    def _migrate_collab_enabled(self):
        '''旧布尔 show_collab_share_button → 总开关 collab_enabled。

        旧开关只控制标题栏分享按钮；现在它是整个实时协作功能的开关。把旧值
        迁成新键，曾经把分享按钮加回标题栏的用户升级后功能仍保持开启。
        旧默认值 False 同时成为新功能的默认值，其他用户升级后入口隐藏。
        `_drop_removed_preference_keys` 会清掉旧键，迁移必须排在它之前。
        '''
        saved = self.data.get('preferences')
        if not isinstance(saved, dict) or 'show_collab_share_button' not in saved:
            return
        old_enabled = bool(saved.pop('show_collab_share_button'))
        if 'collab_enabled' not in saved:
            saved['collab_enabled'] = old_enabled
        self.pickle()

    def _migrate_build_log_state(self):
        '''旧布尔 show_build_log → 三态 build_log_state。

        True（上次完整打开）→ expanded；False/缺失 → hidden。已有合法
        枚举值以它为准；非法值回落 hidden。
        '''
        window_state = self.data.get('window_state')
        if not isinstance(window_state, dict):
            return
        valid = ('hidden', 'peek', 'expanded')
        if window_state.get('build_log_state') in valid:
            return
        window_state['build_log_state'] = (
            'expanded' if window_state.get('show_build_log') else 'hidden')
        self.pickle()

    def _migrate_auto_build_log_preference(self):
        '''`auto_build_autoshow_errors` (bool) → `auto_build_autoshow_log` (str)。

        旧模型只有两态：开 = 自动构建沿用手动构建的阈值，关 = 永不自动弹出。
        新模型给自动构建独立的四档阈值；迁移时「开」展开成当时的手动阈值，
        「关」落成 'never'，生效行为保持不变。

        `_drop_removed_preference_keys` 会清掉 defaults 里不存在的键，所以
        迁移必须排在它之前。
        '''
        saved = self.data.get('preferences')
        if not isinstance(saved, dict):
            return
        if 'auto_build_autoshow_errors' not in saved:
            return
        enabled = bool(saved.pop('auto_build_autoshow_errors'))
        if 'auto_build_autoshow_log' not in saved:
            mode = saved.get('autoshow_build_log') if enabled else 'never'
            if mode not in ('errors', 'errors_warnings', 'all', 'never'):
                mode = self.defaults['preferences']['autoshow_build_log']
            saved['auto_build_autoshow_log'] = mode
        self.pickle()

    @staticmethod
    def _migrate_presets_bytes(data):
        '''settings 数据中 presets 字段从 pickle bytes 迁移为 dict。

        旧实现：document_wizard/include_bibtex_file/include_latex_file 的
        save_presets 调 pickle.dumps(current_values) 后存入 settings.data，
        再随 settings 整体 pickle 到 settings.pickle —— 双重 pickle。
        迁移到 JSON 前必须先解内层 bytes，否则 json.dump 遇 bytes 抛
        TypeError。三个 section 一并处理（未使用 wizard 时 presets 为 None，
        isinstance 检查跳过）。
        '''
        for section in ('app_document_wizard', 'app_bibtex_wizard',
                        'app_include_bibtex_file_dialog'):
            section_dict = data.get(section)
            if not isinstance(section_dict, dict):
                continue
            v = section_dict.get('presets')
            if isinstance(v, (bytes, bytearray)):
                try:
                    data[section]['presets'] = pickle.loads(v)
                except (pickle.UnpicklingError, EOFError, ValueError,
                        AttributeError, TypeError):
                    data[section]['presets'] = None
        return data

    def set_defaults(self):
        self.defaults['window_state'] = dict()
        # 0 表示「还没有保存过窗口尺寸」。首次启动的尺寸不在这里写死：它按
        # 显示器推导（setzer/helpers/window_size.py，调用点在 setzer.in），
        # 否则小屏会溢出、大屏又装不下欢迎页。关闭窗口时这里会被写回实际
        # 像素尺寸，之后每次启动都用用户自己的大小。
        self.defaults['window_state']['width'] = 0
        self.defaults['window_state']['height'] = 0
        self.defaults['window_state']['is_maximized'] = False
        self.defaults['window_state']['show_symbols'] = False
        self.defaults['window_state']['show_document_structure'] = False
        self.defaults['window_state']['show_ai_agent'] = False
        self.defaults['window_state']['show_git'] = False
        self.defaults['window_state']['show_collab'] = False
        # 侧栏当前选中的面板（symbols / document_structure / ai_agent / git / collaboration），隐藏后再次显示时恢复，
        # 避免每次都回退到固定面板。与 show_symbols/show_document_structure 解耦：
        # 后者在隐藏时被清成 False 用于驱动可见性，本键专门记忆"上次选了哪个面板"。
        # 首次启动（尚无本键）默认 Document Structure：它按当前文档给出 Files /
        # 章节 / 标签 / To-Dos 等导航入口，是打开文档后更常用的一页；Symbols 页
        # 是查符号用的工具页，按需切换即可。
        self.defaults['window_state']['sidebar_page'] = 'document_structure'
        self.defaults['window_state']['sidebar_paned_position'] = -1
        self.defaults['window_state']['sidebar_width_fraction'] = 0.20
        self.defaults['window_state']['show_preview'] = True
        # 预览布局：是否弹出独立窗口、独立窗口是否系统全屏、是否全窗口预览演示。
        # 只记状态（v1 不记独立窗口几何）；三者互斥。
        self.defaults['window_state']['preview_popped_out'] = False
        self.defaults['window_state']['preview_fullscreen'] = False
        self.defaults['window_state']['preview_presentation'] = False
        self.defaults['window_state']['show_build_log'] = False
        # 构建日志底部面板三态：hidden / peek / expanded。旧布尔
        # show_build_log 由 _migrate_build_log_state() 迁移。
        self.defaults['window_state']['build_log_state'] = 'hidden'
        # todos 侧栏：是否显示所有文档的 todos。True=全部文档, False=仅当前文档。
        self.defaults['window_state']['todos_show_all_documents'] = False
        self.defaults['window_state']['preview_paned_position'] = -1
        # preview 宽度占比（Adw.OverlaySplitView）。旧版用像素 preview_paned_position，
        # 由 workspace_presenter.setup_paneds 一次性迁移到 fraction；此处保留旧键默认值
        # 仅为向后兼容，迁移后忽略。
        self.defaults['window_state']['preview_width_fraction'] = 0.5
        self.defaults['window_state']['notebook_paned_position'] = -1
        # Pass-10: build_log_paned_position 已废弃（build_log 改为 Adw.Dialog 弹窗，
        # 尺寸由 dialog 自管理）。旧 pickle 文件中若有该 key 不影响，只是不再读它。
        # 构建日志弹窗内各 group 的展开/折叠状态。True=展开, False=折叠。
        self.defaults['window_state']['build_log_groups_expanded'] = {
            'Error': True, 'Warning': True, 'Badbox': True
        }

        self.defaults['app_document_wizard'] = dict()
        self.defaults['app_document_wizard']['presets'] = None
        # 命名模板库（报告 #5）：name → current_values blob。
        self.defaults['app_document_wizard']['templates'] = dict()

        self.defaults['app_bibtex_wizard'] = dict()
        self.defaults['app_bibtex_wizard']['presets'] = None

        self.defaults['app_include_bibtex_file_dialog'] = dict()
        self.defaults['app_include_bibtex_file_dialog']['presets'] = None

        # 注：app_recent_symbols 已移除——最近符号改为按文档区分（见
        # setzer/document/document.py 的 document.recent_symbols 与
        # setzer/settings/document_settings.py 的 per-document 持久化）。
        self.defaults['app_favorite_symbols'] = {'symbols': []}
        # 命令面板的最近使用项只保存命令标识符，不记录搜索词或文档内容。
        self.defaults['app_command_palette'] = {'recent_commands': []}

        # 文件对话框「记忆上次文件夹」：最近一次通过文件选择器选中文件所在
        # 的目录，下次打开各文件对话框时作初始目录。读写见
        # setzer/helpers/file_dialog_folder.py（动态 section，不进 preferences，
        # 不参与偏好导入校验与 _drop_removed_preference_keys 清理）。
        self.defaults['app_file_dialogs'] = {'last_folder': None}

        self.defaults['preferences'] = dict()
        self.defaults['preferences']['cleanup_build_files'] = True
        # 两条构建路径各自决定何时自动露出构建日志面板：
        #   autoshow_build_log        手动构建（F5/F6）
        #   auto_build_autoshow_log   自动构建（打字停顿触发）
        # 取值 errors / errors_warnings / all / never。
        # Both open only on errors by default. Warnings still show on the
        # build log button.
        self.defaults['preferences']['autoshow_build_log'] = 'errors'
        self.defaults['preferences']['auto_build_autoshow_log'] = 'errors'
        # automatic: on the preview side while the PDF is open there.
        self.defaults['preferences']['build_log_position'] = 'automatic'
        self.defaults['preferences']['latex_interpreter'] = 'xelatex'
        # Typst：空字符串表示从 PATH 探测 `typst`；可填绝对路径。
        # typst_arguments 追加到 `typst compile` 前（shell 风格分词）；
        # typst_font_paths 是 os.pathsep 分隔的字体目录。
        self.defaults['preferences']['typst_executable'] = ''
        self.defaults['preferences']['typst_arguments'] = ''
        self.defaults['preferences']['typst_font_paths'] = ''
        # Tinymist 语言服务器：空字符串 = PATH 探测；enable_typst_lsp 控制
        # 是否启动（关闭后 Typst 仍可构建/预览，只是没有补全/悬停/同步）。
        self.defaults['preferences']['tinymist_executable'] = ''
        self.defaults['preferences']['enable_typst_lsp'] = True
        # TeXWerk 实时协作：由用户自行从 GitHub 克隆并构建，NeoSetzer 不下载、
        # 不安装。texwerk_directory 指向已构建的 checkout 根目录；node_path
        # 为空时从 PATH（或 Flatpak 宿主 PATH）找 Node >= 22.18。
        # texwerk_user_name 为空时用系统账户名。texwerk_share_scope：
        #   'lan'       = 监听本机局域网 IPv4（找不到时退回 127.0.0.1）；
        #   'tailscale' = 监听 Tailscale IPv4（无 Tailscale 时退回局域网，再退 127.0.0.1）；
        #   'local'     = 只监听 127.0.0.1（仅本机浏览器或端口转发可访问）。
        # 任何模式都只绑定具体 IPv4，不绑 0.0.0.0。
        self.defaults['preferences']['texwerk_directory'] = ''
        self.defaults['preferences']['texwerk_node_path'] = ''
        self.defaults['preferences']['texwerk_user_name'] = ''
        self.defaults['preferences']['texwerk_share_scope'] = 'lan'
        # texwerk_share_port：0 = 自动（从 5810 起顺序探测空闲端口）；1024–65535 =
        # 严格固定端口，被占用时报 port_in_use 拒绝启动而不静默换端口（保住收藏链接）。
        self.defaults['preferences']['texwerk_share_port'] = 0
        # texwerk_web_compile：fork 外部编译模式下网页端「编译」按钮的行为。
        #   'auto' = 网页端请求编译，NeoSetzer 收到后自动用本机编译器编译；
        #   'ask'  = 网页端请求编译，由本机用户在共享弹窗里确认后编译；
        #   'deny' = 禁止网页端触发编译，完全只由本机 NeoSetzer 编译。
        self.defaults['preferences']['texwerk_web_compile'] = 'auto'
        # TeXWerk 实时协作总开关（默认关闭，属需要用户自装外部服务的高级功能）：
        # 关闭时标题栏分享按钮、侧栏 Collaboration 面板、汉堡菜单 Share Project、
        # 命令面板条目等全部入口隐藏，并停止正在运行的协作会话。
        self.defaults['preferences']['collab_enabled'] = False
        # 启动时自动开始共享（默认关闭）：应用启动并恢复会话后，若当前文档
        # 属于已保存项目，自动按 Start Sharing 的流程拉起协作会话（相当于
        # 帮用户点一次 Start Sharing）。只在启动恢复后尝试一次；用户手动
        # 停止共享或后续切换文档不会重新拉起。总开关 collab_enabled 关闭时无效。
        self.defaults['preferences']['collab_auto_start'] = False
        # PhiTeX 专用：用常驻 `phitex watch` 构建（每文档一个进程），而不是
        # 每次起一个新 `phitex build`。增量依赖图活在进程内存里，关掉它就等于
        # 每轮都冷启动——实测 62 页文档改一行 6–14 ms 变成 1.25 s。
        # 见 phitex_session.PhitexSession 与 builder_build_latex.run_via_phitex_session。
        self.defaults['preferences']['phitex_live_build'] = True
        # PhiTeX 专用：底层引擎。auto = 不传 --engine，由 PhiTeX 按文档
        # （fontspec 等）、% !TEX program 注释或 phitex.toml 自行决定；
        # 显式值 pdflatex / xelatex 会以 --engine 传给 phitex build/watch
        # 覆盖上述判定。
        self.defaults['preferences']['phitex_engine'] = 'auto'
        # PhiTeX 专用：构建成功后台用原生引擎在影子目录重生成精确 synctex
        # （phitex 自己的 synctex 行号粗，见 synctex_line_repair 与 mapper
        # 兜底链）。呈现仍由 phitex 增量负责，影子产物校验布局一致后原子
        # 替换缓存 gz；生成期间按源码指纹门控，引擎缺失/校验失败自动降级
        # 回 phitex synctex。见 shadow_synctex.ShadowSynctexRunner。
        self.defaults['preferences']['phitex_shadow_synctex'] = True
        # 应用退出后如何处理仍在运行的 phitex watch。watch 复用是唯一的
        # 秒开路径（活进程 35 ms，持久化 graph 冷载入 5.5 s 起）；但大文档
        # 的 watch 可占数百 MB，所以默认只留当前预览文档的那一个，其余在
        # 退出时停掉。'all' 全部保留，'none' 全部停掉（下次启动走 graph）。
        # 见 workspace.apply_phitex_session_retention。
        self.defaults['preferences']['phitex_session_retention'] = 'preview'
        # 构建按钮上的计时器（0:01、0:02…）。三态而非开关：
        #   always / never 由用户定；auto = 慢引擎显示、PhiTeX 常驻 session
        #   隐藏。计时器的价值是"还要等多久"，而 PhiTeX 增量一轮约 18 ms
        #   且按 150 ms 节奏连续触发，一秒一跳的数字只会抖成噪音。
        # 不做成"默认关 + PhiTeX 强制关"，那样用户在 PhiTeX 下想看得不到
        # 选项；也不做成两态，因为 data 是稀疏的、区分不出"没设过"与"设成
        # 默认值"（self.data 在缺设置文件时直接别名到 defaults）。
        self.defaults['preferences']['build_timer'] = 'auto'
        # 启动行为：'last_session' 恢复上次会话；'empty' 启动空白工作区（见 ③）。
        self.defaults['preferences']['on_startup'] = 'last_session'
        # 欢迎页「最近文档」区块的显隐。开关就在欢迎页标题行右侧，切换即生效。
        # 只影响欢迎页展示：历史记录本身照常采集与持久化，隐藏 ≠ 清空。
        self.defaults['preferences']['show_recent_documents'] = True
        self.defaults['preferences']['use_latexmk'] = True
        # 个人 TeX 树（上游 issue #182）：构建子进程的 TEXMFHOME。空字符串 =
        # 不覆盖——环境里已有 TEXMFHOME 则沿用；没有（典型：从桌面菜单/Flatpak
        # 启动，shell 的 export 不生效）则注入 TeX Live 默认 ~/texmf。
        # 见 builder_build.build_env。
        self.defaults['preferences']['texmf_home'] = ''
        # latexmk 输出链（上游 issue #223）：'pdf' 直出 PDF；
        # 'pdfps' 走 latex → dvips → ps2pdf，让 PSTricks/psfrag 等
        # 只在 PostScript 阶段生效的宏包工作。仅 use_latexmk 开启时有意义。
        self.defaults['preferences']['latexmk_output_chain'] = 'pdf'
        self.defaults['preferences']['auto_build'] = False
        self.defaults['preferences']['auto_build_delay'] = 2
        self.defaults['preferences']['enable_synctex'] = True
        self.defaults['preferences']['color_scheme'] = 'default'
        # 编辑器（GtkSourceView）配色方案 ID。空字符串 = 跟随应用深浅色主题
        # （由 ServiceLocator.get_style_scheme 根据 Adw.StyleManager.get_dark
        # 选择 default / default-dark）。非空时使用 GtkSource.StyleSchemeManager
        # 中对应的方案 ID（如 'default-dark'、'oblivion' 等），不再随系统主题
        # 切换变化。用户可在 Appearance 偏好中选择。
        self.defaults['preferences']['editor_style_scheme'] = ''
        self.defaults['preferences']['app_theme_mode'] = 'system'
        # 「减弱动画」：关掉侧栏/预览栏滑入滑出、各处淡入淡出、侧栏列表滚动、
        # SyncTeX 高亮淡出等应用内动画（窗口与对话框自身的打开/关闭动画不受
        # 影响）。默认关闭 = 保持既有观感。见 setzer/helpers/animation_prefs.py。
        self.defaults['preferences']['reduce_animations'] = False
        # 界面语言。默认「跟随系统」：宿主系统是什么语言就用什么语言
        # （'system' 的解析见 setzer/helpers/system_language.py）——写死 'en'
        # 会让任何非英语系统的用户第一次启动就得到英文界面，还得自己去偏好
        # 里翻。显式选择仍存具体 locale 代码（'zh_CN'、'de'…），优先于系统。
        self.defaults['preferences']['language'] = system_language.SYSTEM
        # 「写死英文 → 跟随系统」的一次性迁移标记。默认 True = 已迁移（新装
        # 用户直接吃新默认值，不需要迁移）；旧配置没有本键，加载时由
        # _migrate_language_default_to_system 补上并把 'en' 改成 'system'。
        # 只跑一次，之后显式选回英文的用户不会被反复掰回「跟随系统」。
        self.defaults['preferences']['language_system_migration_done'] = True
        self.defaults['preferences']['recolor_pdf'] = False
        # Show one PDF page at a time instead of one continuous scroll.
        self.defaults['preferences']['pdf_single_page'] = False
        # PDF 预览单击元素（图片 / 公式 / 浮动体）显示块选框。默认开启保持
        # 既有行为；关闭后单击不再触发块吸附高亮（拖动选字仍照常）。块吸附
        # 仍同时受 AI 总开关约束（唯一消费方是 AI 批注）。
        self.defaults['preferences']['pdf_block_selection'] = True
        # PDF 预览放大镜（按住左键放大）开关。新用户默认关闭：普通左键拖动
        # 优先用于文字选择，与 Evince / 浏览器等常见 PDF 阅读习惯一致；
        # 需要放大镜的用户可在预览工具栏显式开启。已有持久化选择不重置。
        self.defaults['preferences']['use_magnifier'] = False
        # 公式 hover 预览：无修饰键悬停在数学区域上约 0.45s 后弹出该公式的
        # 渲染图（复用文档 preamble 单独编译，按内容哈希缓存）。默认开启
        # 与 use_magnifier 同例；修饰键/拖选/补全窗口期间不触发，可在
        # Editor 偏好中关闭。
        self.defaults['preferences']['math_hover_preview'] = True
        # TikZ 片段实时预览：光标停在 tikzpicture 内、停止输入后把这一段
        # 连同 root preamble 单独编译并渲染到右侧预览栏。默认**关闭**：
        # 重 preamble 项目的单次编译可达数秒，应由用户主动开启（Editor
        # 偏好页）。tikz_preview_delay 是停止输入到发起编译的等待秒数。
        self.defaults['preferences']['tikz_live_preview'] = False
        self.defaults['preferences']['tikz_preview_delay'] = 0.6
        self.defaults['preferences']['spaces_instead_of_tabs'] = True
        self.defaults['preferences']['tab_width'] = 4
        # 撤销栈深度上限（GtkSource.Buffer 的 max-undo-levels）。0 = 不限。
        # 默认 200 与 GtkSourceView 内置上限一致，避免超大文档撤销栈无限增长；
        # 用户可在此调小以节省内存，或设为 0 关闭限制。
        self.defaults['preferences']['max_undo_levels'] = 200
        self.defaults['preferences']['show_line_numbers'] = True
        self.defaults['preferences']['show_right_margin'] = True
        self.defaults['preferences']['right_margin_position'] = 80
        self.defaults['preferences']['show_shortcuts_bar'] = True
        # 多文档标签条（Adw.TabBar）的显隐偏好。True 时按 adw autohide
        # 决定（1 个文档隐藏、≥2 显示）；False 时强制隐藏，1+ 个文档都看不到
        # 标签条。与 show_shortcuts_bar 平级，可由用户独立关闭。
        self.defaults['preferences']['show_tab_bar'] = True
        # 行距（像素）：每行之间的额外垂直间距。均分到 pixels_above_lines /
        # pixels_below_lines 使文本在行 slot 中竖直居中；pixels_inside_wrap
        # 设为完整值使自动换行续行间距与段落间一致。get_line_yrange().height
        # 自动包含这些间距，gutter 行号间距随之同步。
        self.defaults['preferences']['line_spacing'] = 0
        self.defaults['preferences']['enable_code_folding'] = True
        self.defaults['preferences']['enable_sticky_scroll'] = True
        self.defaults['preferences']['show_overview_map'] = False
        # Points. The width of the map follows from it.
        self.defaults['preferences']['overview_map_font_size'] = 1.0
        # Vertical size mode, as in VS Code's editor.minimap.size.
        self.defaults['preferences']['overview_map_size'] = 'proportional'
        # 编辑器软换行只是显示层行为（document_presenter 调 set_wrap_mode），
        # 不会改写文件内容，也不影响 verbatim 等环境的实际文本。默认关闭以保持
        # 「显示行 = 源文件行」一一对应：构建日志/警告行号、SyncTeX 跳转与
        # 80 列右边距纪律都依赖它；代价是超长单行需要横向滚动。偏好 → 编辑器
        # 中有独立开关，偏好整段回显的用户可随时打开。
        self.defaults['preferences']['enable_line_wrapping'] = False
        self.defaults['preferences']['highlight_current_line'] = True
        self.defaults['preferences']['highlight_matching_brackets'] = True
        self.defaults['preferences']['highlight_matching_begin_end'] = True
        self.defaults['preferences']['highlight_same_word'] = True
        # 拼写检查（pyenchant 后端，缺库时偏好页置灰、功能整体停用）。
        # 仅检查 LaTeX 文档；数学/命令/verbatim 等语法区域自动跳过。
        # spellchecking_language 是 enchant/hunspell 词典 tag，系统无该
        # 词典时运行时回退 en_US → 首个可用语言。
        self.defaults['preferences']['spellchecking_enabled'] = False
        self.defaults['preferences']['spellchecking_language'] = 'en_US'
        # chktex 实时检查：后台子进程 lint（当前全文经 stdin 喂入，无需
        # 保存），编辑器内波浪线 + gutter 悬停提示。系统未安装 chktex 时
        # 偏好页置灰、功能停用。
        self.defaults['preferences']['chktex_enabled'] = False
        # 行尾/空白可见性：调试缩进问题时有用。
        # show_line_endings: 在行尾显示 ¶ 符号。
        self.defaults['preferences']['show_line_endings'] = False
        # show_whitespace: 显示空白字符（空格 · Tab →）。
        self.defaults['preferences']['show_whitespace'] = False
        self.defaults['preferences']['build_option_system_commands'] = 'disable'
        self.defaults['preferences']['enable_autocomplete'] = True
        self.defaults['preferences']['enable_bracket_completion'] = True
        self.defaults['preferences']['bracket_selection'] = True
        self.defaults['preferences']['tab_jump_brackets'] = True
        # 手动触发补全的快捷键（GTK 加速器字符串）。默认 Ctrl+Space；
        # 在 CJK 输入法环境下可能与输入法开关冲突，可在「偏好 → 自动补全」中改绑。
        self.defaults['preferences']['autocomplete_manual_trigger'] = '<Control>space'
        # 补全弹窗内的导航键（GTK 加速器字符串），全部可在「偏好 → 自动补全」中改绑
        # （报告 #6 的遗留项：把上/下一条、上一页/下一页、接受、取消登记为可配置项，
        # 让补全弹窗的键盘交互可被用户发现与重映射）。
        self.defaults['preferences']['autocomplete_previous'] = 'Up'
        self.defaults['preferences']['autocomplete_next'] = 'Down'
        self.defaults['preferences']['autocomplete_previous_page'] = 'Page_Up'
        self.defaults['preferences']['autocomplete_next_page'] = 'Page_Down'
        self.defaults['preferences']['autocomplete_accept'] = 'Return'
        self.defaults['preferences']['autocomplete_cancel'] = 'Escape'
        # 片段 Tab 展开：触发词恰好位于光标前时，Tab 直接展开片段。快捷键
        # 展开不受此开关影响；关闭后 Tab 恢复占位符 / 括号 / 缩进语义。
        self.defaults['preferences']['enable_snippet_tab_expansion'] = True
        # 片段补全候选：automatic=自动补全也列出，manual=仅手动唤出的补全列出。
        # Tab / 专属快捷键 / 插入选择器不受此设置影响。
        self.defaults['preferences']['snippet_completion_mode'] = 'manual'
        self.defaults['preferences']['update_matching_blocks'] = True
        # 环境自动补：输入 \begin{ 时自动插入配对的 \end{}（含内容占位符）。默认关闭，避免干扰可选参数环境。
        self.defaults['preferences']['enable_environment_autocomplete'] = False
        # 智能引号：打 " 时按上下文换成 `` / ''。默认开启——verbatim、\url、
        # 命令名与数学区按语法 class 跳过，误伤面比环境自动补更小。
        self.defaults['preferences']['enable_smart_quotes'] = True
        # 自动下标/上标：数学区内 x_12 自动补成 x_{12}。默认关闭——它会改写
        # 已输入的字符，与环境自动补同属「需要时再开」的一类。
        self.defaults['preferences']['enable_auto_subscript'] = False
        # 自动保存（崩溃恢复模式）：定时把缓冲区内容写入
        # ~/.config/neosetzer/autosave/<hash>.tex，应用崩溃后下次启动弹恢复对话框。
        # 默认开启，间隔 60 秒（与 VS Code 默认 files.autoSave=off 不同；Setzer
        # 选默认开是因为 LaTeX 写作场景中崩溃恢复价值高于磁盘写入开销）。
        self.defaults['preferences']['auto_save_enabled'] = True
        self.defaults['preferences']['auto_save_delay'] = 60
        # 当检测到外部程序修改磁盘文件时，是否自动静默重载。
        # 仅对本地 buffer 无未保存修改的文档生效；有未保存修改时回退到对话框。
        self.defaults['preferences']['auto_reload_on_external_change'] = True
        # 查找栏「在选区中搜索」的自动启用策略（与 VS Code 的
        # editor.find.autoFindInSelection 同名同义）：
        # never = 不自动限定；always = 有选区就限定；
        # multiline = 仅多行选区自动限定。默认 never，避免用户只是框选
        # 一段文字（复制/缩进）后按 Ctrl+F 时，Replace All 的语义被悄悄
        # 从全文改成选区。
        self.defaults['preferences']['auto_find_in_selection'] = 'never'
        # 查找栏匹配选项（区分大小写 / 正则 / 整词 / 替换保留大小写）：应用级
        # 全局开关，和查找历史一样跨文档、跨重启共享。默认全 False 等于控件初始
        # 状态；生效与同步链路见 document/search/search.py。
        self.defaults['preferences']['search_match_case'] = False
        self.defaults['preferences']['search_regex'] = False
        self.defaults['preferences']['search_whole_word'] = False
        self.defaults['preferences']['search_preserve_case'] = False
        # 默认编码：新建文档的初始编码，也是无法自动检测编码时的回退。
        self.defaults['preferences']['default_encoding'] = 'utf-8'
        # 默认行尾格式：新建文档的初始换行符。可选 '\n'（LF）、'\r\n'（CRLF）、'\r'（CR）。
        self.defaults['preferences']['default_line_ending'] = '\n'
        # PDF 预览默认缩放模式：'fit_to_width'（适应宽度）、
        # 'fit_to_text_width'（适应文字宽度）、
        # 'fit_to_height'（适应高度）、'manual'（手动缩放，100% 起步）。
        self.defaults['preferences']['preview_zoom'] = 'fit_to_width'
        # 首次运行引导（welcome dialog）：应用真正首次启动时弹一次，
        # 列出 Setzer 的核心功能要点。first_run_tutorial_shown 置 True 后不再
        # 自动弹；偏好页的引导入口（Flatpak setup / Getting started）可随时手动重看。
        self.defaults['preferences']['first_run_tutorial_shown'] = False

        # —— 多光标编辑（标准编辑功能，各项可单独开关）——
        # 总开关（默认开）：关闭后无法创建额外光标，已有多光标的手势与
        # 快捷键全部停用。子开关可分别关闭 Alt+Click / Alt+Drag 列选、
        # 选中下一个/所有相同词、上/下方添加光标、Escape 清除、多点编辑。
        self.defaults['preferences']['multicursor_enabled'] = True
        self.defaults['preferences']['multicursor_alt_click'] = True
        self.defaults['preferences']['multicursor_alt_drag'] = True
        self.defaults['preferences']['multicursor_select_next'] = True
        self.defaults['preferences']['multicursor_select_all'] = True
        self.defaults['preferences']['multicursor_add_above'] = True
        self.defaults['preferences']['multicursor_add_below'] = True
        self.defaults['preferences']['multicursor_escape_clear'] = True
        self.defaults['preferences']['multicursor_multiedit'] = True

        # —— Git 集成（gutter diff #216 + 侧栏面板 #443）——
        # 总开关（默认开）：关闭后 gutter 标记与侧栏 Git 面板全部停用，
        # 不再执行任何 git 子进程。两个子开关可分别关闭 gutter 行级标记
        # 与侧栏面板（大文件 diff 可能拖慢打字，需要逃生口）。
        self.defaults['preferences']['git_integration'] = True
        self.defaults['preferences']['git_gutter_diff'] = True
        self.defaults['preferences']['git_sidebar_panel'] = True
        # 已信任仓库根路径列表：首次 pull/commit/push 前弹确认对话框，
        # 用户确认后记住。未信任仓库仅提供只读信息（git hooks 可执行
        # 任意命令，打开外来项目时这是真实风险）。
        self.defaults['preferences']['git_trusted_repos'] = []

        # —— AI 修复集成（build log → 外部 Agent CLI）——
        # 设计见 .trae/documents/ai-fix-agent-integration.md。
        # 默认关闭：需要用户在宿主先装好 Agent CLI，首次启动时入口全部
        # 隐藏，由偏好页显式开启后才出现。信任目录列表里的 cwd 直接跳过
        # 预览弹窗，发送即确认；依赖上方 auto_reload_on_external_change
        # 在 Agent 修复后自动重载文件。
        self.defaults['preferences']['ai_fix_enabled'] = False
        # 当前激活的工具 name（指向 ai_fix_tools 列表中的 name 字段）。
        self.defaults['preferences']['ai_fix_active_tool'] = 'opencode'
        # 终端命令：留空走自动检测链；用户可填 'xterm' / 'gnome-terminal' 等。
        self.defaults['preferences']['ai_fix_terminal_cmd'] = ''
        # 已信任项目位置：旧字符串为精确匹配，字典项可声明 recursive。
        # 编译修复优先记录具体项目根；Preferences 页可改范围或撤销信任。
        self.defaults['preferences']['ai_fix_trusted_dirs'] = []
        # 批注发送与 Git AI 提交是不同操作，不能共享编译修复的“不再询问”
        # 授权。旧键 ai_fix_trusted_dirs 继续只服务编译修复；新键从空开始，
        # 避免升级后把既有授权静默扩大到其他高影响操作。
        self.defaults['preferences']['ai_fix_annotation_trusted_dirs'] = []
        self.defaults['preferences']['ai_fix_git_trusted_dirs'] = []
        # Agent 工具列表（内置 5 个 + 用户自定义）。每个元素结构见
        # setzer/ai_fix/presets.py。default_tools() 返回深拷贝避免污染常量。
        from setzer.ai_fix.presets import default_tools
        self.defaults['preferences']['ai_fix_tools'] = default_tools()
        # 内嵌 Agent 终端（侧栏 AI 页，VTE）：关闭或 VTE 缺失时回退外部终端。
        self.defaults['preferences']['ai_fix_embedded_terminal'] = True
        # 文档变更审阅视图（Diff，PhiTeX session compare）不设总开关：功能
        # 常驻，入口显隐由文档自身条件门控（LaTeX + 可产出 PDF + PhiTeX
        # ≥1.0.3，见 PreviewPanelPresenter._diff_document_supported）。
        # 选区批注的预制提示词（内置 4 个 + 用户可扩）：popover 与 AI 页下拉共用。
        from setzer.ai_fix.presets import default_annotation_presets
        self.defaults['preferences']['ai_annotation_presets'] = default_annotation_presets()
        # PDF 批注自动附图范围：off / area（框选与图片块）/ all（所有 PDF 选区）。
        self.defaults['preferences']['ai_annotation_pdf_image_mode'] = 'area'
        # 「忽略此类 warning」：存放被用户右键忽略的 warning/badbox 类型 key
        #（跨构建稳定，与具体行号/文件名无关）。见
        # setzer/workspace/build_log/build_log_presenter.classify_warning_type。
        self.defaults['preferences']['ignored_warning_types'] = []

        self.defaults['preferences']['use_system_font'] = True
        # 系统字体只能在有显示时由 Gtk.TextView 度量：无显示环境（CI、纯配置
        # 读写）里实例化 widget 会在 GTK 内部直接 SIGSEGV，而 Gtk.is_initialized()
        # 在 GTK ≥4.14 无显示时也返回 True，挡不住它。用 Gdk.Display 判断，
        # 无显示回退到与 FontManager.default_font_string 一致的 'monospace 11'。
        font_string = 'monospace 11'
        if Gdk.Display.get_default() is not None:
            textview = Gtk.TextView()
            textview.set_monospace(True)
            font_string = textview.get_pango_context().get_font_description().to_string()
        self.defaults['preferences']['font_string'] = font_string
        # 编辑器字号缩放倍率（1.0 = 默认）：与 font_string 分离，使 system font 模式
        # 下的缩放偏好也能跨重启持久化。
        self.defaults['preferences']['editor_font_zoom_level'] = 1.0
        # 应用级 UI 缩放倍率（Ctrl+加/减/0，经 gtk-xft-dpi 缩放整个应用文字）：
        # 1.0 = 不接管、跟随系统。与 editor_font_zoom_level（仅编辑器字号，
        # Ctrl+滚轮）独立，二者可叠加。见 setzer/app/ui_zoom.py。
        self.defaults['preferences']['ui_zoom_level'] = 1.0

        # 搜索/替换历史记录：全局共享（跨文档），最多 15 条，去重，最新在前。
        self.defaults['search_history'] = {'find': [], 'replace': []}

        # 第一方自更新检查状态。独立成 section 而不是 preferences：这些是
        # 运行时记录而非用户偏好，且 _drop_removed_preference_keys 会按
        # defaults 过滤 preferences，不能把动态状态混进去。
        self.defaults['updates'] = {
            'last_success': 0,
            'last_attempt': 0,
            'latest_version': '',
            'latest_url': '',
            'skipped_version': '',
            'notified_version': '',
        }

        self.defaults['keyboard_shortcuts'] = dict()
        self.defaults['keyboard_shortcuts']['new_document'] = '<Control>n'
        self.defaults['keyboard_shortcuts']['open_document'] = '<Control>o'
        self.defaults['keyboard_shortcuts']['save'] = '<Control>s'
        self.defaults['keyboard_shortcuts']['save_as'] = '<Control><Shift>s'
        self.defaults['keyboard_shortcuts']['print'] = '<Control>p'
        self.defaults['keyboard_shortcuts']['close_document'] = '<Control>w'
        self.defaults['keyboard_shortcuts']['quit'] = '<Control>q'
        self.defaults['keyboard_shortcuts']['show_shortcuts'] = '<Control>question'
        self.defaults['keyboard_shortcuts']['show_open_docs'] = '<Control>t'
        self.defaults['keyboard_shortcuts']['switch_document'] = '<Control>Tab'
        self.defaults['keyboard_shortcuts']['switch_document_reverse'] = '<Control><Shift>Tab'
        self.defaults['keyboard_shortcuts']['show_document_chooser'] = '<Control><Shift>o'
        self.defaults['keyboard_shortcuts']['zoom_in'] = '<Control>plus'
        self.defaults['keyboard_shortcuts']['zoom_out'] = '<Control>minus'
        self.defaults['keyboard_shortcuts']['reset_zoom'] = '<Control>0'
        self.defaults['keyboard_shortcuts']['find'] = '<Control>f'
        self.defaults['keyboard_shortcuts']['find_and_replace'] = '<Control>h'
        self.defaults['keyboard_shortcuts']['find_next'] = '<Control>g'
        self.defaults['keyboard_shortcuts']['find_previous'] = '<Control><Shift>g'
        self.defaults['keyboard_shortcuts']['help'] = 'F1'
        # 光标处命令速查：Shift 扩展同一主题（帮助），F1 开手册窗口、
        # Shift+F1 就地查当前命令——与「Shift 反转/扩展同一动作」的惯例一致。
        self.defaults['keyboard_shortcuts']['command_help'] = '<Shift>F1'
        self.defaults['keyboard_shortcuts']['document_structure'] = '<Control><Shift>b'
        # GNOME 约定：F8 次级菜单、F9 左侧栏、F10 主菜单；Shift+F9 作为
        # 反向/扩展键切右侧栏（HIG：Shift 反转或扩展同一快捷键）。
        self.defaults['keyboard_shortcuts']['sidebar_left'] = 'F9'
        self.defaults['keyboard_shortcuts']['sidebar_right'] = '<Shift>F9'
        # symbols 不能用 <Control><Shift>s：与 save_as 相同，而 application
        # accel 同键只能映射一个动作（后注册覆盖），symbols 永远不会触发。
        # 原 F8 让给次级菜单后，symbols 迁到空出来的 F12。
        self.defaults['keyboard_shortcuts']['symbols'] = 'F12'
        self.defaults['keyboard_shortcuts']['save_and_build'] = 'F5'
        self.defaults['keyboard_shortcuts']['build'] = 'F6'
        self.defaults['keyboard_shortcuts']['view_pdf'] = 'F7'
        self.defaults['keyboard_shortcuts']['forward_sync'] = '<Shift>F7'
        # build_log 不能用 <Control><Shift>l：与 left（插入 \left）相同，
        # 而同键只能映射一个动作（后注册覆盖），\left 永远不触发。F4 空闲。
        self.defaults['keyboard_shortcuts']['build_log'] = 'F4'
        self.defaults['keyboard_shortcuts']['preview'] = '<Control><Shift>p'
        # 全窗口 PDF 预览（编辑器收起）。Ctrl+Shift+F 与现有默认键不冲突。
        self.defaults['keyboard_shortcuts']['preview_presentation'] = '<Control><Shift>f'
        # 预览里「跳转到页面」：此前只在预览视图里硬编码 Ctrl+G，而 Ctrl+G 同时是
        # find_next 的 application accel（app accel 先于控件控制器命中），所以那个
        # 键在默认键位下按不出来。现提升为可配置键，默认不占键位（与 diff_view 同
        # 策略）：不绑键时该功能没有入口，用户在本页绑定后即可用；继续把 Ctrl+G 当
        # 默认等于绑一个永远抢不到的键，比留空更误导。
        self.defaults['keyboard_shortcuts']['pdf_goto_page'] = ''
        # Diff 视图（文档变更审阅）。**不能**用 Ctrl+Shift+D：那是下标
        # （subscript）的 LaTeX 快捷键，见下方 select_all_occurrences 与
        # SUBSCRIPT 相关注释。原 F9 让给左侧栏后不再占默认键；菜单与命令
        # 面板仍可达，需要键盘入口的用户可在偏好设置中自行绑定。
        self.defaults['keyboard_shortcuts']['diff_view'] = ''
        # Git 面板刷新：分支行已有刷新按钮，默认不占键位；需要键盘入口的
        # 用户可在偏好设置里自行绑定（与 diff_view / pdf_goto_page 同策略）。
        self.defaults['keyboard_shortcuts']['git_refresh'] = ''
        # 命令面板不使用 Ctrl+Shift+P（预览）或 Ctrl+Shift+K（删除行）；
        # Ctrl+. 在现有默认快捷键中空闲，且仍可在 Preferences 中改绑。
        self.defaults['keyboard_shortcuts']['command_palette'] = '<Control>period'
        # 主菜单 / 次级菜单：F10 主菜单、F8 次级菜单（快捷栏 More 弹出菜单）。
        # F12 原为次级菜单，现让给 symbols 面板。
        self.defaults['keyboard_shortcuts']['hamburger_menu'] = 'F10'
        self.defaults['keyboard_shortcuts']['fullscreen'] = 'F11'
        self.defaults['keyboard_shortcuts']['context_menu'] = 'F8'
        self.defaults['keyboard_shortcuts']['show_preferences_dialog'] = '<Control>comma'
        # show_about_dialog 不设默认快捷键：About 对话框在各平台均无专属快捷键，
        # 标准入口是「帮助 ▸ 关于」；且 Ctrl+Shift+H 恰是 Ctrl+H（查找替换）的 Shift
        # 变体，易被误触、易误解。动作仍可通过菜单触发，也仍可在偏好设置里手动绑定。
        self.defaults['keyboard_shortcuts']['show_about_dialog'] = ''
        # 表格生成器提供菜单和命令面板入口；不强占默认组合键，用户仍可在偏好设置中绑定。
        self.defaults['keyboard_shortcuts']['insert_table_dialog'] = ''
        self.defaults['keyboard_shortcuts']['insert_matrix_dialog'] = ''
        self.defaults['keyboard_shortcuts']['insert_snippet_dialog'] = ''
        self.defaults['keyboard_shortcuts']['close_all_documents'] = '<Control><Shift>w'
        self.defaults['keyboard_shortcuts']['restore_session'] = '<Control><Shift>j'
        # reopen_last_closed_document：默认 Ctrl+Shift+T（浏览器式"重开标签页"惯例）。
        # 此前为硬编码、用户无法改绑；现提升为可配置项，纳入偏好设置的快捷键编辑器。
        self.defaults['keyboard_shortcuts']['reopen_last_closed_document'] = '<Control><Shift>t'
        # pin_tab：默认 Ctrl+Alt+P，固定/取消固定当前文档标签页（与标签条右键
        # 菜单共用同一 win.pin-tab 动作）。Ctrl+Shift+P 已被 preview 占用；
        # Ctrl+Alt+Up/Down 被 GNOME 工作区切换抢占（见 add_cursor_above 注），
        # Ctrl+Alt+P 无冲突。
        self.defaults['keyboard_shortcuts']['pin_tab'] = '<Control><Alt>p'
        self.defaults['keyboard_shortcuts']['cut'] = '<Control>x'
        self.defaults['keyboard_shortcuts']['copy'] = '<Control>c'
        self.defaults['keyboard_shortcuts']['paste'] = '<Control>v'
        self.defaults['keyboard_shortcuts']['undo'] = '<Control>z'
        self.defaults['keyboard_shortcuts']['redo'] = '<Control><Shift>z'
        self.defaults['keyboard_shortcuts']['select_all'] = '<Control>a'
        self.defaults['keyboard_shortcuts']['delete_line'] = '<Control><Shift>k'
        self.defaults['keyboard_shortcuts']['toggle_comment'] = '<Control>slash'
        self.defaults['keyboard_shortcuts']['duplicate_line'] = '<Alt><Shift>d'
        self.defaults['keyboard_shortcuts']['move_line_up'] = '<Alt>Up'
        self.defaults['keyboard_shortcuts']['move_line_down'] = '<Alt>Down'
        self.defaults['keyboard_shortcuts']['new_line'] = '<Control>Return'
        self.defaults['keyboard_shortcuts']['bold'] = '<Control>b'
        self.defaults['keyboard_shortcuts']['italic'] = '<Control>i'
        self.defaults['keyboard_shortcuts']['underline'] = '<Control>u'
        # typewriter 不能用 <Control><Shift>t：该键被 reopen_last_closed_document
        # 占用（浏览器式"重开标签页"惯例，同为可配置键、见 keyboard_shortcuts）。
        # 改用 <Control><Shift>y（Ctrl+Y 单键是 redo，加 Shift 后空闲）。
        self.defaults['keyboard_shortcuts']['typewriter'] = '<Control><Shift>y'
        self.defaults['keyboard_shortcuts']['emphasized'] = '<Control><Shift>e'
        self.defaults['keyboard_shortcuts']['quotation_marks'] = '<Control>quotedbl'
        self.defaults['keyboard_shortcuts']['list_item'] = '<Control><Shift>i'
        self.defaults['keyboard_shortcuts']['environment'] = '<Control>e'
        self.defaults['keyboard_shortcuts']['inline_math'] = '<Control>m'
        self.defaults['keyboard_shortcuts']['display_math'] = '<Control><Shift>m'
        self.defaults['keyboard_shortcuts']['equation'] = '<Control><Shift>n'
        self.defaults['keyboard_shortcuts']['subscript'] = '<Control><Shift>d'
        self.defaults['keyboard_shortcuts']['superscript'] = '<Control><Shift>u'
        self.defaults['keyboard_shortcuts']['fraction'] = '<Alt><Shift>f'
        # <Control><Shift>l/r 已让给标准化的多光标「选中所有相同词」，
        # \left/\right 插入改用 <Alt><Shift>l/r（保持左右配对）。
        self.defaults['keyboard_shortcuts']['left'] = '<Alt><Shift>l'
        self.defaults['keyboard_shortcuts']['right'] = '<Alt><Shift>r'
        # 功能键 keysym 必须大写：GTK4 的 accelerator 解析大小写敏感，'f2' 不是
        # 合法 keysym（gtk_accelerator_parse 返回 False、ShortcutTrigger.parse_string
        # 返回 NULL），会导致快捷键永不触发、快捷键窗口该行渲染成空白，
        # 而 format_shortcut 的手工兜底又会把它显示成 Ctrl+F2 掩盖问题。
        self.defaults['keyboard_shortcuts']['toggle_bookmark'] = '<Control>F2'
        self.defaults['keyboard_shortcuts']['next_bookmark'] = 'F2'
        self.defaults['keyboard_shortcuts']['previous_bookmark'] = '<Control><Shift>F2'
        # 跳转到行：此前登记在 shortcut_accels.FIXED_ACCELS 里（固定 Ctrl+L，
        # 不可改绑），现提升为可配置键。默认值不变，老配置缺键时由
        # _migrate_conflicting_shortcut_defaults 的补全分支填上同一串。
        self.defaults['keyboard_shortcuts']['go_to_line'] = '<Control>l'
        # Multi-cursor shortcuts (VS Code-style)
        self.defaults['keyboard_shortcuts']['select_next_occurrence'] = '<Control>d'
        # 注意不能用 <Control><Shift>d：那是下标（subscript）快捷键；
        # 与功能文档/偏好设置描述保持一致使用 <Control><Shift>l。
        self.defaults['keyboard_shortcuts']['select_all_occurrences'] = '<Control><Shift>l'
        # <Control><Alt>Up/Down 被 GNOME 工作区切换（switch-to-workspace-up/down）
        # 全局抢占，应用收不到；<Control><Shift>Up/Down 恰是 GtkTextView 内建的
        # 「按段落扩展选区」（gtktextview.c 的 add_move_binding 会连带注册 Shift
        # 扩展版），文档层 CAPTURE 抢键会让纯键盘用户永久失去段落选择。三修饰的
        # <Control><Shift><Alt>Up/Down 又被 GNOME「移动窗口到工作区」占用；箭头键
        # 里只剩 <Alt><Shift>Up/Down 可用——它只与 GtkSourceView 的 viewport 滚动
        # 重叠，且与 <Alt>Up/Down（移动行）、<Alt><Shift>d（复制行）同族。
        self.defaults['keyboard_shortcuts']['add_cursor_above'] = '<Alt><Shift>Up'
        self.defaults['keyboard_shortcuts']['add_cursor_below'] = '<Alt><Shift>Down'
        self.defaults['keyboard_shortcuts']['clear_multi_cursor'] = 'Escape'
        # AI 批注：Ctrl+Alt+A 添加批注、Ctrl+Alt+Return 直发选区。两个组合在
        # 现有默认快捷键中均空闲（Ctrl+Alt+P 已被 pin_tab 占用，风格一致）。
        self.defaults['keyboard_shortcuts']['ai_add_annotation'] = '<Control><Alt>a'
        self.defaults['keyboard_shortcuts']['ai_send_selection'] = '<Control><Alt>Return'

    def _migrate_conflicting_shortcut_defaults(self):
        '''把已持久化配置中仍等于"旧冲突默认值"的快捷键迁到新默认值。

        首次运行时 defaults 会被整体写入 settings.json，因此仅改 defaults
        无法修复老用户的配置——它们仍保存着冲突的旧默认值：
        - symbols    = <Control><Shift>s（被 save_as 抢占，从未生效）或 F8
          （F8 现让给次级菜单，统一迁到 F12）
        - typewriter = <Control><Shift>t（被硬编码的 reopen 标签页抢占）
        - build_log  = <Control><Shift>l（在 CAPTURE 阶段抢占 left 的 \\left）
        - select_all_occurrences = <Control><Shift>d（与 subscript 冲突）
        - add_cursor_above/below = <Control><Alt>Up/Down（被 GNOME 抢占）与
          <Control><Shift>Up/Down（抢了 GtkTextView 内建的按段落扩展选区），
          两代旧默认统一迁到 <Alt><Shift>Up/Down
        - left/right = <Control><Shift>l/r（让给多光标「选中所有相同词」）
        - toggle_bookmark/next_bookmark/previous_bookmark = 小写 f2 变体
          （GTK4 功能键 keysym 大小写敏感，'f2' 无法解析，快捷键从未生效）
        - context_menu = F12（F12 现让给 symbols，迁到 F8）
        - diff_view = F9（F9 现让给左侧栏；diff 不再占默认键）
        只有当保存值仍等于旧默认值时才改写（说明用户从未主动改过该键，
        或改了也因冲突从未生效）；用户自定义的其他值一律保留。
        '''
        shortcuts = self.data.get('keyboard_shortcuts')
        if not isinstance(shortcuts, dict):
            return
        migrations = {
            'symbols': ('<Control><Shift>s', 'F12'),
            'typewriter': ('<Control><Shift>t', '<Control><Shift>y'),
            'build_log': ('<Control><Shift>l', 'F4'),
            # 旧默认 <Control>k 从未随版本迁移到新默认 <Control>slash，
            # 老用户按下文档宣称的 Ctrl+/ 时没有应用快捷键匹配，事件落到
            # GtkTextView 的内置 <Control>slash（全选），表现为「没注释，反而
            # 全选」。只在值仍等于旧默认时迁移，用户自定义的键位保留。
            'toggle_comment': ('<Control>k', '<Control>slash'),
            # 旧值 <Control><Shift>d 与下标（subscript）快捷键冲突，
            # 「选中所有相同词」从未按预期生效，迁到文档宣称的 <Control><Shift>l。
            'select_all_occurrences': ('<Control><Shift>d', '<Control><Shift>l'),
            # 两代旧默认一并迁到 <Alt><Shift>Up/Down：gen1 <Control><Alt>Up/Down
            # 被 GNOME 工作区切换全局抢占，在 GNOME 下从未生效（非 GNOME 合成器下
            # 能收到，但当时只靠 document_controller 里一条不进任何键位地图的隐藏
            # 硬编码分支生效，该分支已删除——留着它等于死键，照迁避免功能断档）。
            'add_cursor_above': ('<Control><Alt>Up', '<Alt><Shift>Up'),
            'add_cursor_below': ('<Control><Alt>Down', '<Alt><Shift>Down'),
            # <Control><Shift>l/r 让给多光标「选中所有相同词」，
            # \left/\right 插入迁到 <Alt><Shift>l/r（保持左右配对）。
            'left': ('<Control><Shift>l', '<Alt><Shift>l'),
            'right': ('<Control><Shift>r', '<Alt><Shift>r'),
            # 功能键 keysym 必须大写（GTK4 accelerator 解析大小写敏感）：
            # 小写 f2 变体从未被解析成功，书签快捷键一直无效。
            'toggle_bookmark': ('<Control>f2', '<Control>F2'),
            'next_bookmark': ('f2', 'F2'),
            'previous_bookmark': ('<Control><Shift>f2', '<Control><Shift>F2'),
            # F8/F9/F12 重排：F8 次级菜单、F9 左侧栏、F12 symbols。
            # 只在保存值仍等于旧默认时迁移，用户自定义的键位保留。
            'context_menu': ('F12', 'F8'),
            'diff_view': ('F9', ''),
            # F7 改为 TeXstudio/Evince 式“查看 PDF”；原正向同步让位给
            # Shift+F7。只迁移仍在使用旧默认 F7 的配置。
            'forward_sync': ('F7', '<Shift>F7'),
        }
        changed = False
        # F7 重排只对“尚无 view_pdf 键”的旧配置执行一次。升级后该键会被
        # 持久化，之后即使用户主动清空或改绑，也不能在每次启动重复迁移。
        migrating_f7 = 'view_pdf' not in shortcuts
        # F7 让给 view_pdf 前，先确认没有其他用户自定义动作占用它。
        f7_occupied_by_other = migrating_f7 and any(
            action not in ('forward_sync', 'view_pdf') and value == 'F7'
            for action, value in shortcuts.items())
        shift_f7_occupied = migrating_f7 and any(
            action != 'forward_sync' and value == '<Shift>F7'
            for action, value in shortcuts.items())
        for action, (old_default, new_default) in migrations.items():
            if shortcuts.get(action) != old_default:
                continue
            if action == 'forward_sync' and not migrating_f7:
                continue
            if action == 'forward_sync' and (
                    f7_occupied_by_other or shift_f7_occupied):
                # F7/Shift+F7 已被其他自定义动作占用：保持原绑定不动，
                # 下方将新增 view_pdf 留空，由用户自行选择快捷键。
                continue
            shortcuts[action] = new_default
            changed = True
        if f7_occupied_by_other or shift_f7_occupied:
            # 新增 view_pdf 的默认补全在后面；先显式留空。尤其当 Shift+F7
            # 被占用、forward_sync 保留 F7 时，不能再把 F7 赋给 view_pdf。
            shortcuts['view_pdf'] = ''
            changed = True
        # symbols 有两代旧默认：远古的 <Control><Shift>s 已在上表直接迁到
        # F12；上一版的 F8 需要单独补一步（现 F8 让给次级菜单）。
        if shortcuts.get('symbols') == 'F8':
            shortcuts['symbols'] = 'F12'
            changed = True
        # add_cursor_above/below 也有两代旧默认：gen1 <Control><Alt>Up/Down 已在
        # 上表直接迁到终值；上一版默认 <Control><Shift>Up/Down 单独补一步——这把
        # 键要还给 GtkTextView 内建的按段落扩展选区。
        if shortcuts.get('add_cursor_above') == '<Control><Shift>Up':
            shortcuts['add_cursor_above'] = '<Alt><Shift>Up'
            changed = True
        if shortcuts.get('add_cursor_below') == '<Control><Shift>Down':
            shortcuts['add_cursor_below'] = '<Alt><Shift>Down'
            changed = True
        # 补齐新增的可配置快捷键（如 reopen_last_closed_document）：老用户的已保存
        # 配置中没有这些键，用默认值补上，使其出现在偏好设置编辑器并参与冲突检测、
        # 导入/导出。仅补全缺失键，绝不动用户已自定义的值。
        for action, default in self.defaults['keyboard_shortcuts'].items():
            if action not in shortcuts:
                shortcuts[action] = default
                changed = True
        if changed:
            self.pickle()

    def _drop_removed_preference_keys(self):
        '''清理已持久化配置中被移除的 preferences 键。

        defaults 中不存在的 preferences 键视为已废弃（如多光标重构后删除
        的 experimental_* 系列），从用户配置中清除，避免 settings.json
        无限累积历史残留。只处理 preferences 节——该节键名完全由 defaults
        定义；其他节（search_history、wizard presets 等）含动态键，不能
        按 defaults 过滤。'''
        saved = self.data.get('preferences')
        if not isinstance(saved, dict):
            return
        stale = [key for key in saved if key not in self.defaults['preferences']]
        if not stale:
            return
        for key in stale:
            del saved[key]
        self.pickle()

    def _merge_missing_builtin_tools(self):
        '''把新版新增的内置 Agent 工具/字段补进已持久化的 ai_fix_tools。

        ai_fix_tools 一旦持久化，unpickle 会原样读回——旧版本 settings.json
        的工具列表不含后来加入 BUILTIN_TOOLS 的预设（如 pi），也不含后来
        新增的字段（如 message_template），且内置预设不可经 UI 删除，用户
        永远等不到它出现，只能「重置 AI 设置」。加载时补齐：同名工具以已
        保存版本为准（内置模板可编辑，不覆盖用户的修改），只补缺失的
        message_template 键；自定义工具与顺序不动。键未持久化过则不处理
        （get_value 直接回退含全量内置的 defaults）。与
        _drop_removed_preference_keys 同范式：有变更才 pickle。
        '''
        saved = self.data.get('preferences')
        if not isinstance(saved, dict) or 'ai_fix_tools' not in saved:
            return
        from setzer.ai_fix.presets import merge_missing_builtins
        merged = merge_missing_builtins(saved['ai_fix_tools'])
        if merged is not saved['ai_fix_tools']:
            saved['ai_fix_tools'] = merged
            self.pickle()

    def _refresh_unchanged_annotation_presets(self):
        '''只升级仍为旧内置正文的批注预设，不覆盖用户修改。'''
        saved = self.data.get('preferences')
        if not isinstance(saved, dict) or 'ai_annotation_presets' not in saved:
            return
        from setzer.ai_fix.presets import refresh_unchanged_annotation_presets
        refreshed, changed = refresh_unchanged_annotation_presets(
            saved['ai_annotation_presets'])
        if changed:
            saved['ai_annotation_presets'] = refreshed
            self.pickle()

    def _normalize_annotation_presets(self):
        '''给旧版预设补稳定引用，保持原列表顺序和用户指令。'''
        saved = self.data.get('preferences')
        if not isinstance(saved, dict) or 'ai_annotation_presets' not in saved:
            return
        from setzer.ai_fix.presets import normalize_annotation_presets
        original = saved['ai_annotation_presets']
        normalized = normalize_annotation_presets(original)
        if normalized is not original:
            saved['ai_annotation_presets'] = normalized
            self.pickle()

    def add_to_search_history(self, field, text, max_items=15):
        """Add text to search history ('find' or 'replace'). Dupes moved to top."""
        if not text or not text.strip():
            return
        history = self.get_value('search_history', None)
        if not isinstance(history, dict):
            history = {}
        raw_items = history.get(field, [])
        items = ([entry for entry in raw_items if isinstance(entry, str)]
                 if isinstance(raw_items, (list, tuple)) else [])
        if text in items:
            items.remove(text)
        items.insert(0, text)
        self.set_value('search_history', field, items[:max_items])

    def get_search_history(self, field):
        """Return search history list for 'find' or 'replace'."""
        history = self.get_value('search_history', None)
        if not isinstance(history, dict):
            history = {}
        items = history.get(field, [])
        if not isinstance(items, (list, tuple)):
            return []
        return [entry for entry in items if isinstance(entry, str)]

    def clear_search_history(self, field):
        """Clear search history for 'find' or 'replace'."""
        self.set_value('search_history', field, [])

    def get_value(self, section, item):
        # 读操作不应有写副作用。原实现读缺失键时调 set_value 把默认值写回
        # self.data 并广播 settings_changed，导致首次启动/升级新增设置项时每个
        # 观察者首次 get_value 该键都触发一次假通知（FontManager 重算字体、
        # CodeFolding 重应用折叠、Gutter 重绘等数十处无谓响应）。此处直接返回
        # 默认值，不写回 data、不广播。默认值仅在用户显式 set_value 时进入 data
        # 并被 pickle 持久化；未持久化的键每次 get_value 都回退到 defaults。
        default_section = self.defaults.get(section, {})
        if item is None:
            value = self.data.get(section, default_section)
            # 许多调用方把整个 section 当 dict 用（window_state/preferences）。
            # 损坏成 list/null 时回退默认结构，而不是把 TypeError 扩散到 UI。
            if isinstance(default_section, dict) and not isinstance(value, dict):
                return default_section
            return value
        try:
            section_data = self.data[section]
            if not isinstance(section_data, dict):
                raise KeyError(item)
            return section_data[item]
        except (KeyError, TypeError):
            return default_section[item]

    def set_value(self, section, item, value):
        section_dict = self.data.get(section)
        if not isinstance(section_dict, dict):
            section_dict = dict()
            self.data[section] = section_dict
        if (section == 'preferences' and item == 'ai_annotation_presets'):
            from setzer.ai_fix.presets import normalize_annotation_presets
            value = normalize_annotation_presets(value)
        if item is None:
            self.data[section] = value
        else:
            section_dict[item] = value
        self.schedule_persistence()
        self.add_change_code('settings_changed', (section, item, value))

    def schedule_persistence(self):
        '''在短暂空闲后保存设置；连续变更只保留最后一次定时器。'''
        self._cancel_scheduled_persistence()
        self._persistence_source_id = GLib.timeout_add(
            self.PERSISTENCE_DELAY_MS, self._flush_scheduled_persistence)

    def _cancel_scheduled_persistence(self):
        source_id = getattr(self, '_persistence_source_id', None)
        self._persistence_source_id = None
        if source_id is not None:
            try:
                GLib.Source.remove(source_id)
            except (ValueError, RuntimeError):
                # GLib 在回调已触发或应用退出过程中可能已释放 source；此时
                # 无需将一次正常的最终保存升级为错误。
                pass

    def _flush_scheduled_persistence(self):
        self._persistence_source_id = None
        self.pickle()
        return False

    def flush_persistence(self):
        '''取消挂起的去抖定时器并立即落盘，供正常退出路径调用。'''
        self._cancel_scheduled_persistence()
        return self.pickle()

    def unpickle(self):
        ''' Load settings from home folder.

        优先读 settings.json；旧 settings.pickle 已在 __init__ 中通过
        migrate_pickle_to_json 一次性迁移到 JSON。保留方法名以兼容
        setzer.in 入口中 `self.settings.pickle()` 的调用。
        '''
        # create folder if it does not exist；只读父目录或同名普通文件不应
        # 让整个应用在读取设置前崩溃。后续 pickle 会再次尝试并报告失败。
        if not os.path.isdir(self.pathname):
            try:
                os.makedirs(self.pathname, exist_ok=True)
            except OSError:
                return False

        data = load_json(self._json_path)
        if data is None:
            return False
        # 防御性：JSON 顶层必须是 dict（与 self.data 结构一致）
        if not isinstance(data, dict):
            return False
        self.data = data
        return True

    def pickle(self):
        ''' Save settings in home folder.

        写入 settings.json（原子替换）。保留方法名以兼容 setzer.in 入口
        中 `self.settings.pickle()` 的调用。显式写入也会取消已排队的写入，
        避免在导入、重启或关闭后重复落盘。
        '''
        self._cancel_scheduled_persistence()
        try:
            save_json(self._json_path, self.data)
        except (OSError, TypeError, ValueError):
            return False
        return True

    def reset_preferences(self):
        '''Reset all preferences to default values.'''
        # 深拷贝：preferences 里有 ai_fix_tools / ai_annotation_presets 等
        # 嵌套列表与字典。浅拷贝会让重置后的 data 与 defaults 共享这些对象，
        # 用户随后添加自定义工具就会把默认值一起改掉。
        self.data['preferences'] = copy.deepcopy(self.defaults['preferences'])
        self.schedule_persistence()
        self.add_change_code('settings_changed', ('preferences', None, None))

    def is_valid_imported_value(self, section, key, value):
        '''判断导入文件里的一项设置能否安全写回。

        只按键名收下任意 JSON 值，会让坏数据直接进入设置：枚举值不在候选
        表里时偏好页的下拉框 ``.index()`` 会抛错（整页打不开），列表 / 字典
        结构不对时 AI 页按字典读取会崩溃。这里按 defaults 的类型逐项校验，
        并对枚举、数值区间与已知的列表结构做额外检查。非法项由调用方跳过
        并计数，不让一个坏值拖垮整次导入。
        '''
        section_defaults = self.defaults.get(section)
        if section == 'keyboard_shortcuts' and key in ACTION_ALIAS_DEFAULTS:
            return isinstance(value, str)
        if not isinstance(section_defaults, dict) or key not in section_defaults:
            return False

        # 快捷键：空字符串表示未绑定，其余必须是 GTK accelerator 字符串。
        if section == 'keyboard_shortcuts':
            return isinstance(value, str)
        if section != 'preferences':
            return False

        default = section_defaults[key]
        if isinstance(default, bool):
            if not isinstance(value, bool):
                return False
        elif isinstance(default, (int, float)):
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                return False
            if not self._number_in_import_range(key, value):
                return False
        elif isinstance(default, str):
            if not isinstance(value, str):
                return False
            allowed = _IMPORT_ENUM_VALUES.get(key)
            if allowed is not None and value not in allowed:
                return False
        elif isinstance(default, list):
            if not isinstance(value, list):
                return False
            validator = _IMPORT_LIST_VALIDATORS.get(key)
            if validator is not None and not validator(value):
                return False
        elif isinstance(default, dict):
            if not isinstance(value, dict):
                return False
        else:
            return False
        return True

    @staticmethod
    def _number_in_import_range(key, value):
        '''数值型偏好的区间校验；未登记区间的数值项只做类型校验。'''
        bounds = _IMPORT_NUMBER_RANGES.get(key)
        if bounds is None:
            return True
        lower, upper = bounds
        return lower <= value <= upper
