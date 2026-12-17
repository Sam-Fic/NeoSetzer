#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2017-present Robert Griesemer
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

'''Windows 顶层窗口的原生 DWM 外观适配（仅 win32 生效，失败静默降级）。

背景：NeoSetzer 的窗口带自定义顶栏（Adw.HeaderBar / Adw.ToolbarView），
GTK4 Win32 后端因此走客户端装饰（CSD）：realize 时调用
gdk_surface_set_decorations(surface, 0)，把窗口样式里的 WS_THICKFRAME、
WS_CAPTION 等装饰位全部剥掉。DWM 只对带框架信息的窗口施加投影与
Windows 11 圆角，窗口于是变成无阴影、直角的纯客户区矩形。

本模块不修改 GWL_STYLE，也不子类化 WndProc（GTK 的窗口尺寸换算
_gdk_win32_adjust_client_rect 依赖真实窗口样式，外部改样式位会让
GTK 的 SetWindowPos 与客户区尺寸错位）。Win11（build 26200）实测：
对剥离装饰位的 CSD 窗口调用 DwmExtendFrameIntoClientArea(1,1,1,1)
并设置 DWMWA_WINDOW_CORNER_PREFERENCE，DWM 就会绘出投影与圆角，
客户区尺寸完全不变。同时同步 DWMWA_USE_IMMERSIVE_DARK_MODE，避免
系统绘制的边框/浮层在深色主题下发白。

在窗口 realize / map、最大化 / 全屏状态变化以及深浅主题切换时重设；
全屏时取消外扩与圆角（无边全屏），其余状态外扩 1px 并启用系统圆角。

设置环境变量 NEOSETZER_NO_NATIVE_FRAME=1 可整体关闭。
'''

import os
import sys

# DWM 属性编号与取值（dwmapi.h）
DWMWA_USE_IMMERSIVE_DARK_MODE = 20
DWMWA_WINDOW_CORNER_PREFERENCE = 33
DWMWCP_DONOTROUND = 1
DWMWCP_ROUND = 2
# 外扩到客户区的不可见框架厚度（像素）：1px 足以让 DWM 生成投影与圆角。
FRAME_MARGIN = 1

DISABLE_ENV = 'NEOSETZER_NO_NATIVE_FRAME'


def is_enabled(platform_name=None, env=None):
    '''当前平台/环境是否启用原生窗口外观适配（纯判断，便于单测）。'''
    if platform_name is None:
        platform_name = sys.platform
    if env is None:
        env = os.environ
    if platform_name != 'win32':
        return False
    flag = '' if env is None else str(env.get(DISABLE_ENV, '')).strip().lower()
    return flag not in ('1', 'true', 'yes', 'on')


def dwm_frame_state(is_fullscreen, is_maximized, is_dark):
    '''按窗口状态给出 DWM 参数：(外扩像素, 圆角偏好, 是否深色)。

    全屏：不外扩、不圆角；最大化：保留外扩（边缘由系统处理）但不圆角；
    普通窗口：1px 外扩 + 系统圆角。
    '''
    dark = bool(is_dark)
    if is_fullscreen:
        return 0, DWMWCP_DONOTROUND, dark
    if is_maximized:
        return FRAME_MARGIN, DWMWCP_DONOTROUND, dark
    return FRAME_MARGIN, DWMWCP_ROUND, dark


def apply_frame_attributes(win32, hwnd, is_fullscreen, is_maximized, is_dark):
    '''把 DWM 属性写到 hwnd；投影/深色位失败返回 False（调用方可重试）。

    圆角偏好是 Win11 22000+ 才支持的属性，Win10 上调用会失败；它是锦上添花，
    不计入成功与否，免得 Win10 上永远判定失败、反复重试。
    '''
    margin, corner, dark = dwm_frame_state(is_fullscreen, is_maximized, is_dark)
    ok = win32.dwm_extend_frame(hwnd, margin)
    win32.dwm_set_window_attribute(
        hwnd, DWMWA_WINDOW_CORNER_PREFERENCE, corner)
    ok = win32.dwm_set_window_attribute(
        hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE, 1 if dark else 0) and ok
    return ok


class _Win32(object):
    '''dwmapi / user32 的极薄 ctypes 封装；只在 win32 上实例化。'''

    def __init__(self):
        import ctypes
        self.ctypes = ctypes
        user32 = ctypes.WinDLL('user32', use_last_error=True)
        dwmapi = ctypes.WinDLL('dwmapi', use_last_error=True)
        self.user32 = user32
        self.dwmapi = dwmapi
        user32.IsWindow.argtypes = [ctypes.c_void_p]
        user32.IsWindow.restype = ctypes.c_int

        class MARGINS(ctypes.Structure):
            _fields_ = [('cxLeftWidth', ctypes.c_int),
                        ('cxRightWidth', ctypes.c_int),
                        ('cyTopHeight', ctypes.c_int),
                        ('cyBottomHeight', ctypes.c_int)]
        self.MARGINS = MARGINS
        dwmapi.DwmExtendFrameIntoClientArea.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(MARGINS)]
        dwmapi.DwmExtendFrameIntoClientArea.restype = ctypes.c_long
        dwmapi.DwmSetWindowAttribute.argtypes = [
            ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint]
        dwmapi.DwmSetWindowAttribute.restype = ctypes.c_long

    def is_window(self, hwnd):
        if not hwnd:
            return False
        try:
            return bool(self.user32.IsWindow(hwnd))
        except Exception:
            return False

    def dwm_extend_frame(self, hwnd, margin):
        try:
            margins = self.MARGINS(margin, margin, margin, margin)
            hr = self.dwmapi.DwmExtendFrameIntoClientArea(
                hwnd, self.ctypes.byref(margins))
            return hr == 0
        except Exception:
            return False

    def dwm_set_window_attribute(self, hwnd, attribute, value):
        try:
            val = self.ctypes.c_int(int(value))
            hr = self.dwmapi.DwmSetWindowAttribute(
                hwnd, int(attribute), self.ctypes.byref(val),
                self.ctypes.sizeof(val))
            return hr == 0
        except Exception:
            return False


_win32_instance = None
_win32_init_failed = False
_states = set()
_hooks_installed = False
_logged = set()
_gdk_getter = None
_gdk_getter_loaded = False
_gdk_lib = None


def _debug_once(key, message):
    if key in _logged:
        return
    _logged.add(key)
    try:
        print('[win_frame] ' + message, file=sys.stderr)
    except Exception:
        pass


def _win32_api():
    global _win32_instance, _win32_init_failed
    if _win32_instance is not None:
        return _win32_instance
    if _win32_init_failed:
        return None
    try:
        _win32_instance = _Win32()
    except Exception as error:
        _win32_init_failed = True
        _debug_once('init', 'Win32 init failed: %s' % error)
        return None
    return _win32_instance


def _load_gdk_hwnd_getter():
    '''在 GTK4 的 Win32 DLL 里找 GdkSurface → HWND 的导出函数。'''
    global _gdk_getter, _gdk_getter_loaded, _gdk_lib
    if _gdk_getter_loaded:
        return _gdk_getter
    _gdk_getter_loaded = True
    try:
        import ctypes
    except Exception:
        return None
    for lib_name in ('libgtk-4-1.dll', 'libgtk-4-0.dll', 'libgtk-4.dll'):
        try:
            lib = ctypes.CDLL(lib_name)
        except OSError:
            continue
        for symbol in ('gdk_win32_surface_get_handle',
                       'gdk_win32_surface_get_impl_hwnd'):
            try:
                fn = getattr(lib, symbol)
            except AttributeError:
                continue
            fn.argtypes = [ctypes.c_void_p]
            fn.restype = ctypes.c_void_p
            _gdk_lib = lib
            _gdk_getter = fn
            return fn
    return None


def _surface_pointer(surface):
    '''取 GdkSurface 的底层指针：优先 __gpointer__，退回 PyGObject 的指针哈希。'''
    getter = getattr(surface, '__gpointer__', None)
    if callable(getter):
        try:
            value = getter()
            if value:
                return int(value)
        except Exception:
            pass
    return int(hash(surface))


def _surface_hwnd(surface):
    '''取 GdkWin32 顶层 surface 的 HWND；取不到返回 None（不抛异常）。'''
    if surface is None:
        return None
    try:
        getter = getattr(surface, 'get_handle', None)
        if callable(getter):
            handle = getter()
            if handle:
                return int(handle)
    except Exception:
        pass
    fn = _load_gdk_hwnd_getter()
    if fn is None:
        _debug_once('gdk_symbol', 'gdk win32 handle symbol not found')
        return None
    try:
        hwnd = fn(_surface_pointer(surface))
    except Exception:
        return None
    if not hwnd:
        return None
    return int(hwnd)


def _style_manager():
    try:
        import gi
        gi.require_version('Adw', '1')
        from gi.repository import Adw
        return Adw.StyleManager.get_default()
    except Exception:
        return None


def _is_dark():
    manager = _style_manager()
    if manager is None:
        return False
    try:
        return bool(manager.get_dark())
    except Exception:
        return False


def _window_is_fullscreen(window):
    try:
        return bool(window.is_fullscreen())
    except Exception:
        try:
            return bool(window.get_property('fullscreened'))
        except Exception:
            return False


def _window_is_maximized(window):
    try:
        return bool(window.is_maximized())
    except Exception:
        try:
            return bool(window.get_property('maximized'))
        except Exception:
            return False


class _WindowFrame(object):
    '''一个顶层窗口的 DWM 属性状态；窗口销毁时自动从全局集合移除。'''

    def __init__(self, window):
        self.window = window
        self._signals = []
        self._surface = None
        self._hwnd = None
        self._applied_key = None
        self._give_up_key = None
        self._failures = 0
        self._destroyed = False
        self._connect('realize', self._on_signal)
        self._connect('map', self._on_signal)
        for prop in ('maximized', 'fullscreened', 'visible'):
            self._connect('notify::' + prop, self._on_signal)
        self._connect('destroy', self._on_destroy)
        if self._window_surface() is not None:
            self.apply()

    def _window_surface(self):
        if self._destroyed or self.window is None:
            return None
        try:
            return self.window.get_surface()
        except Exception:
            return None

    def _connect(self, signal_name, handler):
        try:
            handler_id = self.window.connect(signal_name, handler)
        except Exception:
            return
        self._signals.append((signal_name, handler_id))

    def _on_signal(self, *args):
        if self._destroyed:
            return
        self.apply()

    def _on_destroy(self, *args):
        if self._destroyed:
            return
        self._destroyed = True
        _states.discard(self)
        for _name, handler_id in self._signals:
            try:
                self.window.disconnect(handler_id)
            except Exception:
                pass
        self._signals = []
        self.window = None
        self._surface = None
        self._hwnd = None

    def apply(self, api=None):
        if self._destroyed or self.window is None:
            return False
        if api is None:
            api = _win32_api()
        if api is None:
            return False
        surface = self._window_surface()
        if surface is None:
            return False
        if (surface is not self._surface or self._hwnd is None
                or not api.is_window(self._hwnd)):
            hwnd = _surface_hwnd(surface)
            if not hwnd or not api.is_window(hwnd):
                _debug_once('hwnd', 'could not resolve top-level HWND')
                return False
            self._surface = surface
            self._hwnd = hwnd
            self._applied_key = None
            self._give_up_key = None
            self._failures = 0
        try:
            fullscreen = _window_is_fullscreen(self.window)
            maximized = _window_is_maximized(self.window)
            dark = _is_dark()
        except Exception:
            return False
        key = (self._hwnd, fullscreen, maximized, dark)
        if key == self._applied_key:
            return True
        if key == self._give_up_key:
            return False
        ok = apply_frame_attributes(
            api, self._hwnd, fullscreen, maximized, dark)
        if ok:
            self._applied_key = key
            self._give_up_key = None
            self._failures = 0
        else:
            # 旧系统不支持个别属性时最多尝试 3 次，之后按当前状态不再重试，
            # 避免 500ms 扫描空转；窗口状态或主题变化会产生新 key 再试。
            self._failures += 1
            if self._failures >= 3:
                self._give_up_key = key
            _debug_once('dwm', 'DwmSetWindowAttribute / ExtendFrame failed')
        return ok


def _attach_state(window):
    if window is None:
        return None
    try:
        existing = getattr(window, '_win_frame_state', None)
    except Exception:
        existing = None
    if existing is not None:
        return existing
    try:
        state = _WindowFrame(window)
    except Exception as error:
        _debug_once('attach', 'attach failed: %s' % error)
        return None
    try:
        window._win_frame_state = state
    except Exception:
        pass
    _states.add(state)
    return state


def _on_theme_changed(*args):
    for state in list(_states):
        try:
            state.apply()
        except Exception:
            pass


def _sweep_toplevels():
    '''兜底扫描：覆盖 Adw 以窗口形式弹出的对话框等非显式接入的顶层窗口。'''
    try:
        import gi
        gi.require_version('Adw', '1')
        from gi.repository import Adw, Gtk
    except Exception:
        return True
    try:
        window_types = tuple(t for t in (getattr(Adw, 'Window', None),
                                         getattr(Adw, 'ApplicationWindow', None))
                             if t is not None)
        windows = Gtk.Window.list_toplevels()
    except Exception:
        return True
    for window in windows:
        try:
            if window_types and not isinstance(window, window_types):
                continue
            _attach_state(window)
        except Exception:
            pass
    for state in list(_states):
        try:
            state.apply()
        except Exception:
            pass
    return True


def _ensure_global_hooks():
    global _hooks_installed
    if _hooks_installed:
        return
    _hooks_installed = True
    manager = _style_manager()
    if manager is not None:
        try:
            manager.connect('notify::dark', _on_theme_changed)
        except Exception:
            pass
    try:
        from gi.repository import GLib
        GLib.timeout_add(500, _sweep_toplevels)
    except Exception:
        pass


def attach(window):
    '''给一个 Gtk/Adw 顶层窗口挂上原生窗口外观适配（幂等、非 win32 空操作）。'''
    if window is None or not is_enabled():
        return
    state = _attach_state(window)
    if state is None:
        return
    _ensure_global_hooks()