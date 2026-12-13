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

'''首次启动时的主窗口尺寸。

窗口尺寸在关闭时写回 settings（window_state.width/height），因此这里只决定
「装好第一次打开」那一次的大小，之后的每次启动都用用户自己的尺寸。

为什么不再写死一对数字（旧值 1020×550）：
  - 550px 高装不下欢迎页（图标 + 标题 + 操作行 + 最近文档空状态实测约 660px），
    首次启动就能看到空状态图标的下一半被窗口底边切掉；
  - 编辑器 + PDF 预览左右分栏在 550px 高下两份都挤；
  - 但也不能只把常量调大：在 1366×768 这类屏幕上窗口会超出屏幕。

所以取「标称 1280×800，屏幕装不下时按屏幕减 48px 余量收缩，再保底 720×480」。
纯函数、不碰 GTK，便于在无显示环境测试。
'''

# 大屏上的目标尺寸：够放下欢迎页，也够编辑器 + 预览各占一半。
NOMINAL_WIDTH = 1280
NOMINAL_HEIGHT = 800

# 小屏收缩后的下限：再小就没有可用的编辑区了。
MIN_WIDTH = 720
MIN_HEIGHT = 480

# 窗口相对屏幕边缘预留的总余量（逻辑像素）。48 是实测值：1366×768 上留
# 720px 高，刚好装下欢迎页（内容约 660px + 46px 标题栏）；再大就会把欢迎页
# 最后一行挤出视口，只靠滚动条才看得到。
SCREEN_MARGIN = 48

# 旧版本写死的默认尺寸。settings 里恰好是这一对，说明用户从没调过窗口，
# 升级后要按显示器重新推导，否则「改了默认值」对老用户毫无作用。
LEGACY_DEFAULT_SIZE = (1020, 550)


def is_saved_window_size(width, height):
    '''settings 里的尺寸算不算「用户自己设过」。

    返回 False 的三种情况都按首次启动处理：非正数（0 = 新版未保存的默认）、
    类型损坏（settings.json 可被手工编辑成任意值）、以及恰好等于旧默认值
    1020×550（那是旧版的默认，不是用户的选择）。
    '''
    if not (_is_positive_number(width) and _is_positive_number(height)):
        return False
    return (int(width), int(height)) != LEGACY_DEFAULT_SIZE


def first_run_window_size(screen_width=None, screen_height=None):
    '''返回首次启动的 ``(width, height)``。

    ``screen_width`` / ``screen_height`` 是显示器尺寸（逻辑像素，
    来自 ``Gdk.Monitor.get_geometry()``）。取不到显示器时按标称尺寸返回，
    与旧行为一致，不会因为查询失败而开出 0×0 的窗口。
    '''
    width = NOMINAL_WIDTH
    height = NOMINAL_HEIGHT

    if _is_positive_number(screen_width):
        width = max(MIN_WIDTH, min(NOMINAL_WIDTH, int(screen_width) - SCREEN_MARGIN))
        # 屏幕比下限还窄时（极少见）宁可贴合屏幕，也不让窗口溢出到屏幕外。
        width = min(width, int(screen_width))

    if _is_positive_number(screen_height):
        height = max(MIN_HEIGHT, min(NOMINAL_HEIGHT, int(screen_height) - SCREEN_MARGIN))
        height = min(height, int(screen_height))

    return (width, height)


def _is_positive_number(value):
    '''排除 None、字符串与 bool：settings 可能被手工编辑成任意类型。'''
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0
