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

'''构建日志底部面板的纯逻辑（gi-free，可单测）。

包含三态状态机、宿主选择与高度预算。GTK 相关装配全部在
build_log_placement.py / build_log_panel*.py 中，本模块不导入 gi。
'''

VALID_STATES = ('hidden', 'peek', 'expanded')

def threshold_met(counts, mode):
    '''自动弹出门槛是否满足。counts 需含 errors / warnings / badboxes。'''
    if mode == 'never':
        return False
    errors = counts.get('errors', 0)
    warnings = counts.get('warnings', 0)
    badboxes = counts.get('badboxes', 0)
    if mode == 'errors':
        return errors > 0
    if mode == 'errors_warnings':
        return errors + warnings > 0
    if mode == 'all':
        return errors + warnings + badboxes > 0
    return False


def decide_state_after_build(state, auto_shown, is_auto, counts, mode):
    '''一次构建结束后决定面板的新状态；返回 None 表示保持现状。

    state       当前 visible 状态（hidden / peek / expanded）
    auto_shown  当前可见是否由构建自动打开
    is_auto     本次是否自动构建（打字停顿触发，含 PhiTeX 常驻增量）
    counts      {'errors': n, 'warnings': n, 'badboxes': n}
    mode        autoshow_build_log / auto_build_autoshow_log 的四档值
    '''
    # 自动打开的面板，在后续构建不再命中自动弹出阈值时完全消失。收起判据
    # 必须与弹出判据同用 threshold_met，不能只看硬错误数：warnings/badboxes
    # 命中的面板若按 "errors==0" 收，下一次同样命中门槛的构建反而把它关掉，
    # 表现为「每点一次编译弹一次、再点一次关一次」的状态翻转。用户手动打开
    # 的面板不受影响（auto_shown=False）。
    if auto_shown and not threshold_met(counts, mode):
        return 'hidden'

    if is_auto:
        if state == 'hidden' and threshold_met(counts, mode):
            return 'peek'
        return None

    # 手动构建：达到门槛就完整展开。已展开时无需动作；用户已收成
    # peek 时再次手动构建命中门槛会重新展开，符合「手动构建看日志」预期。
    if threshold_met(counts, mode) and state != 'expanded':
        return 'expanded'
    return None


def choose_build_log_host(is_documents_mode, is_presentation, has_buildable_document,
                          sidebar_visible, preview_popped_out,
                          always_editor=False):
    '''选择面板宿主：'preview' / 'editor' / None（挂起隐藏）。

    - 欢迎页、全窗演示、没有 buildable 文档：None。
    - 右栏可见且预览未弹成独立窗口：'preview'（面板随预览列）。
    - 其余（右栏关闭、预览已 detach、片段/Diff 档）：'editor'。
    - always_editor (build_log_position = 'editor'): never 'preview'.

    右栏只有预览一件事，不再有"帮助列"这种宿主：帮助是独立窗口，
    构建日志不属于它。
    '''
    if not is_documents_mode or is_presentation:
        return None
    if not has_buildable_document:
        return None
    if sidebar_visible and not preview_popped_out and not always_editor:
        return 'preview'
    return 'editor'


def compute_sheet_budget(host_height):
    '''展开态日志滚动区的最大内容高度（约宿主高度的 70%）。'''
    if host_height <= 0:
        return 160
    return max(160, min(int(host_height * 0.70), 800))
