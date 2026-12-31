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

'''「减弱动画」偏好（preferences.reduce_animations）的中枢。

覆盖范围：侧栏/预览栏的滑入滑出、所有 Gtk.Stack 与 Gtk.Revealer 的过渡、
侧栏列表的滚动动画、SyncTeX 高亮的逐帧淡出、源码→PDF 跳转的滚动动画、
全屏预览层的淡入淡出。
**不覆盖**窗口与对话框（如偏好设置窗口）自身的打开/关闭动画 —— 那是窗口
管理器和 Adw.Window/Adw.Dialog 的呈现动画，用户明确要求保留。

因此本模块绝不做「全局常关 gtk-enable-animations」：那会连窗口动画一起关掉。
系统层面（GNOME 无障碍「减少动画」对应 gtk-enable-animations=False）与本地
偏好取或：任一为真即减弱；系统值只读，绝不常关。
取而代之：
  - Gtk.Stack：transition-type 置 NONE、duration 置 0；
  - Adw.ViewStack：enable-transitions 置 False、duration 置 0（它只有
    crossfade 开关，没有 transition-type）；
  - Gtk.Revealer：**只**把 duration 置 0，transition-type 保留原来的滑动类型。
    GTK4 的 NONE 语义是「不裁剪子控件」：reveal_child=False 时仍按子控件
    完整高度申请尺寸（实测 GTK 4.22：SLIDE_* 收起为 0px，NONE 收起仍为
    子控件高度），会让收起的替换行留下一块空白。滑动类型 + 零时长才是
    「零动画且收起后不占高」；
  - libadwaita 的 Adw.*SplitView 没有 transition 属性，只能在 set_show_sidebar
    这一次同步调用期间临时关掉 gtk-enable-animations（AdwAnimation 在
    update_state 时读到该设置即直接跳到末值），调用返回立刻恢复，窗口动画
    不受影响 —— 见 :func:`no_transition` / :func:`set_show_sidebar`；
  - 逐帧淡出（tick callback / timeout 循环）：调用方用 :func:`is_reduced`
    判断后直接进末态。

惰性自举（_ensure_installed）与 setzer/app/ui_zoom.py 同例：显式 install() 的
唯一调用点在 setzer.in，而 setzer.in 是 meson configure_file 的模板，未重新
构建时生成物可能是旧副本；故所有公开入口都先尝试从 ServiceLocator 兜底取得
Settings，使本特性不依赖入口脚本的新旧。

gi 导入做成 try/except：本模块需要能被无界面单测直接 import（测试注入假 Gtk）。
'''

import time
import weakref
from contextlib import contextmanager

try:
    import gi
    gi.require_version('Gtk', '4.0')
    from gi.repository import Gtk
except Exception:  # pragma: no cover - 仅在 gi/typelib 缺失时走到
    Gtk = None

try:
    import gi
    gi.require_version('Adw', '1')
    from gi.repository import Adw, GLib
except Exception:  # pragma: no cover - 仅在 gi/typelib 缺失时走到
    Adw = None
    GLib = None

# 经过 set_transition 登记过的控件。弱引用集合：控件销毁后自动摘除，
# 否则每个文档的搜索栏 revealer 都会被本模块永久持有。
_registered = weakref.WeakSet()

_reduced = False
_settings = None
_observing = False
# 系统级「减弱动画」：GtkSettings:gtk-enable-animations 为 False 时视为
# 用户已在无障碍设置里要求减少动效，应用偏好只能再往上加，不能反向覆盖。
_system_reduced = False
_gtk_settings = None
_gtk_settings_handler = None
# no_transition() 自己翻转 gtk-enable-animations 时置位，避免把自己的
# 临时改动当成系统设置变化再触发一次 apply_mode()。
_suppress_system_notify = False
# 侧栏/预览栏滑动动画进行中的近似窗口（秒）。Adw OverlaySplitView 的
# 动画时长约 200ms；留一点余量，让逐帧优化（延迟渲染目标刷新等）在动画
# 期间稳定生效，而不必依赖 libadwaita 私有动画对象。
_sidebar_animation_until = 0.0
_SIDEBAR_ANIMATION_GRACE_S = 0.32

# 对话框打开/关闭动画的保守时间窗（毫秒）。Adw.Dialog 的滑入滑出约
# 250–300ms；取 500ms 覆盖整段过渡。期间异步探测结果若回填到可见页
# （改行显隐/副标题会触发页面重排重绘），会让正在滑入的对话框掉帧，
# 故推迟到动画结束后再回填——只改执行时机，最终画面完全一致。
DIALOG_ANIMATION_GRACE_MS = 500
_dialog_animation_until = 0.0

# Gtk.StackTransitionType.NONE 与 Gtk.RevealerTransitionType.NONE 同为 0，
# 且 PyGObject 接受把 int 赋给枚举属性。减弱动画时只有 Stack 用这个值，
# Revealer 必须保留自己的滑动类型（见 _apply_widget）。
_NONE = 0


def install(settings):
    '''启动时接入 Settings（见 setzer.in 的 activate()）。幂等。'''
    global _settings, _observing
    # 先读值再赋值：读失败时不留半初始化的模块状态（_settings 已置但没接上
    # 观察者 → 惰性自举永远不再重试，偏好从此失效）。
    reduced = bool(settings.get_value('preferences', 'reduce_animations'))
    _settings = settings
    _attach_gtk_settings()
    _recompute_reduced(pref=reduced, force_apply=True)
    if not _observing:
        settings.connect('settings_changed', _on_settings_changed)
        _observing = True


def _ensure_installed():
    '''未显式 install 时兜底取 Settings 单例（入口脚本陈旧的场景）。

    取不到就静默返回（_reduced 维持 False = 保持既有动画行为），下次调用重试。
    '''
    global _settings
    if _observing or _settings is not None:
        return
    try:
        from setzer.app.service_locator import ServiceLocator
        settings = ServiceLocator.get_settings()
    except Exception:
        return
    if settings is None:
        return
    try:
        install(settings)
    except Exception:
        _settings = None


def is_reduced():
    '''当前是否应减弱动画。逐帧淡出与滚动动画的调用方直接读它。'''
    _ensure_installed()
    return _reduced


def _on_settings_changed(observable, parameter=None):
    section, item, _value = parameter or (None, None, None)
    if section != 'preferences' or item not in (None, 'reduce_animations'):
        return
    _recompute_reduced()


def _recompute_reduced(pref=None, force_apply=False):
    '''合并「应用偏好」与「系统减弱动画」，变化时重落所有已登记控件。'''
    global _reduced
    if pref is None:
        pref = False
        if _settings is not None:
            try:
                pref = bool(_settings.get_value('preferences', 'reduce_animations'))
            except Exception:
                pref = False
    value = bool(pref) or _system_reduced
    changed = value != _reduced
    _reduced = value
    if changed or force_apply:
        apply_mode()


def _attach_gtk_settings():
    '''接上 GtkSettings 的动画开关，并把系统当前值纳入判断。

    GTK / GNOME 无障碍里的「减少动画」通过 gtk-enable-animations=False
    生效；应用自己的偏好只能在此基础上追加，不能反向覆盖。
    '''
    global _gtk_settings, _gtk_settings_handler
    gtk_settings = _default_gtk_settings()
    if gtk_settings is None or gtk_settings is _gtk_settings:
        return
    _gtk_settings = gtk_settings
    connect = getattr(gtk_settings, 'connect', None)
    if connect is not None:
        try:
            _gtk_settings_handler = connect(
                'notify::gtk-enable-animations', _on_gtk_animations_changed)
        except Exception:
            _gtk_settings_handler = None
    _read_system_reduced()


def _read_system_reduced():
    global _system_reduced
    if _gtk_settings is None:
        _system_reduced = False
        return
    try:
        enabled = _gtk_settings.get_property('gtk-enable-animations')
    except Exception:
        enabled = True
    _system_reduced = not bool(enabled)


def _on_gtk_animations_changed(*_args):
    if _suppress_system_notify:
        return
    _read_system_reduced()
    _recompute_reduced()


def set_transition(widget, transition_type, duration=200):
    '''代替 `set_transition_type()` + `set_transition_duration()`。

    把「本应有」的过渡记在控件上，再按当前减弱状态落地；控件被登记后，
    用户中途切换偏好时 apply_mode() 会一并改回来。切换偏好后新建的控件
    （如新文档的搜索栏）在本函数内即时拿到正确状态，无需重建界面。
    '''
    _ensure_installed()
    widget._setzer_transition = (transition_type, duration)
    _registered.add(widget)
    _apply_widget(widget)


def apply_mode():
    '''把当前减弱状态重新落到所有已登记控件上。'''
    for widget in list(_registered):
        _apply_widget(widget)


def _is_revealer(widget):
    '''区分 Gtk.Revealer 与 Gtk.Stack（二者的减弱动画策略不同）。

    优先用真实 GI 类型判断；无界面单测里的替身按 Revealer 专有的
    ``get_reveal_child`` 兜底识别。gi 缺失或 ap.Gtk 被测试替换时也不能抛异常。
    '''
    try:
        if Gtk is not None and isinstance(widget, Gtk.Revealer):
            return True
    except Exception:
        pass
    return hasattr(widget, 'get_reveal_child')


def _apply_widget(widget):
    desired = getattr(widget, '_setzer_transition', None)
    if desired is None:
        return
    transition_type, duration = desired
    try:
        set_enable_transitions = getattr(widget, 'set_enable_transitions', None)
        if callable(set_enable_transitions):
            # Adw.ViewStack 只有 crossfade 开关与时长，没有 transition-type。
            set_enable_transitions(not _reduced)
            widget.set_transition_duration(0 if _reduced else duration)
            return
        if _reduced:
            # Revealer 的 NONE 过渡在 GTK4 下即使收起也按子控件全高申请尺寸，
            # 会在纯搜索模式的替换行（以及其它收起的 revealer）下方留一条空白。
            # 保留滑动类型、把时长置 0：瞬时到位、无动画，同时收起高度为 0。
            # Stack 没有这个布局问题，仍用 NONE。
            reduced_type = transition_type if _is_revealer(widget) else _NONE
            widget.set_transition_type(reduced_type)
            widget.set_transition_duration(0)
        else:
            widget.set_transition_type(transition_type)
            widget.set_transition_duration(duration)
    except Exception:
        # 控件已销毁等异常不影响其余控件与偏好本身。
        pass


def _default_gtk_settings():
    if Gtk is None:
        return None
    try:
        return Gtk.Settings.get_default()
    except Exception:
        return None


@contextmanager
def _force_no_transition():
    '''强制在 with 体内关掉工具包级动画（不依赖减弱动画偏好）。

    仅用于必须瞬时到位的显隐（例如 OverlaySplitView 折叠时的隐藏——
    Adw 默认隐藏是即时的，pin-sidebar 之后由应用补上）。和 no_transition
    一样只覆盖同步调用，退出即恢复。
    '''
    global _suppress_system_notify
    gtk_settings = _default_gtk_settings()
    if gtk_settings is None:
        yield
        return
    try:
        previous = gtk_settings.get_property('gtk-enable-animations')
    except Exception:
        previous = True
    if not previous:
        yield
        return
    _suppress_system_notify = True
    try:
        gtk_settings.set_property('gtk-enable-animations', False)
        yield
    finally:
        try:
            gtk_settings.set_property('gtk-enable-animations', previous)
        except Exception:
            pass
        _suppress_system_notify = False


@contextmanager
def no_transition():
    '''在 with 体内临时关闭工具包级动画（仅减弱动画偏好开启时生效）。

    给没有 transition 属性的 libadwaita 控件用（Adw.*SplitView 的滑入滑出）。
    必须是「临时」：gtk-enable-animations 是全局的，常关会把窗口与对话框的
    打开/关闭动画一起关掉，而那不在减弱范围内。AdwAnimation 在
    adw_animation_update_state 里读该设置并直接跳到末值，所以只需覆盖到
    set_show_sidebar 这一次同步调用；with 退出即恢复，此刻尚无其它动画因
    这次翻转而启动。

    翻转期间置 _suppress_system_notify：这次变化是我们自己造成的，不能再
    当系统设置变化触发 _recompute_reduced()。
    '''
    if not is_reduced():
        yield
        return
    with _force_no_transition():
        yield


def is_sidebar_animating():
    '''侧栏滑动动画是否（大约）仍在进行。

    只用于跳过/合并动画期间的非必要逐帧开销，不参与状态正确性判定。
    '''
    return time.monotonic() < _sidebar_animation_until


def animations_enabled():
    '''工具包级动画是否开启（系统「减少动画」开启时为 False）。

    应用自己的 reduce_animations 偏好按约定不关对话框动画，故判断对话框
    是否真的有过渡时用这里，而不是 is_reduced()。
    '''
    _ensure_installed()
    return not _system_reduced


def note_dialog_animation(duration_ms=None):
    '''记录从此刻起的一段对话框动画时间窗（保守估计）。'''
    global _dialog_animation_until
    if duration_ms is None:
        duration_ms = DIALOG_ANIMATION_GRACE_MS
    try:
        duration = max(0.0, float(duration_ms)) / 1000.0
    except (TypeError, ValueError):
        duration = DIALOG_ANIMATION_GRACE_MS / 1000.0
    until = time.monotonic() + duration
    if until > _dialog_animation_until:
        _dialog_animation_until = until


def is_dialog_animating():
    '''对话框打开/关闭动画是否（大约）仍在进行。'''
    return time.monotonic() < _dialog_animation_until


def dialog_animation_remaining_ms():
    '''对话框动画时间窗剩余毫秒数（已结束为 0）。'''
    remaining = _dialog_animation_until - time.monotonic()
    if remaining <= 0:
        return 0
    return int(remaining * 1000.0 + 0.999)


def run_after_dialog_animation(callback, *args):
    '''对话框动画期间调用则推迟到动画结束后再执行；返回 True 表示已推迟。

    用于异步探测结果回填：回填会改可见页控件的显隐/副标题，若落在对话框
    滑入动画中会触发页面重排重绘造成掉帧。只推迟执行时机，结果不变。
    '''
    if GLib is None or not is_dialog_animating():
        return False
    delay = max(20, dialog_animation_remaining_ms() + 20)
    GLib.timeout_add(delay, _run_deferred_dialog_callback, callback, args)
    return True


def _run_deferred_dialog_callback(callback, args):
    callback(*args)
    return False


def set_show_sidebar(split_view, show):
    '''Adw.OverlaySplitView.set_show_sidebar 的减弱动画感知版本。

    调用期间在 split 上打 ``_setzer_syncing_visibility`` 标记：显隐观察者
    据此区分程序化写入与用户点外部/Esc（后者不经过这里）。
    '''
    global _sidebar_animation_until
    previous = getattr(split_view, '_setzer_syncing_visibility', False)
    split_view._setzer_syncing_visibility = True
    try:
        with no_transition():
            split_view.set_show_sidebar(show)
        if not is_reduced():
            _sidebar_animation_until = (
                time.monotonic() + _SIDEBAR_ANIMATION_GRACE_S)
    finally:
        split_view._setzer_syncing_visibility = previous


def set_show_sidebar_immediately(split_view, show):
    '''立即落显隐，不播放滑动动画。

    OverlaySplitView 在 collapsed 变化时默认会瞬时 hide/show；两个 split
    设了 pin-sidebar 后由应用接管，折叠时必须用这里补上瞬时隐藏，否则
    会先以覆盖态露一帧再滑出。同样带 ``_setzer_syncing_visibility`` 标记。
    '''
    previous = getattr(split_view, '_setzer_syncing_visibility', False)
    split_view._setzer_syncing_visibility = True
    try:
        with _force_no_transition():
            split_view.set_show_sidebar(show)
    finally:
        split_view._setzer_syncing_visibility = previous


# ---- opacity 淡变（全屏预览层） ----

def fade_widget(widget, target, duration=200, on_done=None, easing=None):
    '''把 widget 的 opacity 渐变到 target（0..1）。

    ``easing`` 省略时沿用 Adw 的 EASE_OUT_QUAD。减弱动画时同步落末值并
    调用 on_done。widget 尚未 mapped 时等到 ``map`` 后再启动：AdwAnimation
    在未映射控件上 ``play()`` 会同步跳到末值并立即发 ``done``，首帧就看
    不到淡入。同一控件上的新淡变会先取消未完成的那一次。daemon 看门狗
    （duration + 150ms）保证控件始终未映射或动画丢失时也能落到末值并
    回调，避免调用方卡在半透明/未收尾状态。
    '''
    _ensure_installed()
    cancel_fade(widget)
    if Adw is None or is_reduced():
        widget.set_opacity(target)
        if on_done is not None:
            on_done()
        return
    widget._setzer_fade_target = target
    widget._setzer_fade_done = on_done
    widget._setzer_fade_duration = duration
    widget._setzer_fade_easing = (Adw.Easing.EASE_OUT_QUAD
                                  if easing is None else easing)
    if GLib is not None:
        widget._setzer_fade_watchdog_id = GLib.timeout_add(
            duration + 150, _on_fade_watchdog, widget)
    if widget.get_mapped():
        _begin_fade(widget)
    else:
        widget._setzer_fade_map_handler = widget.connect(
            'map', _on_fade_map)


def cancel_fade(widget):
    '''取消未完成淡变：pause 动画、断开 map handler、移除看门狗。

    不调用完成回调，也不改动 opacity；调用方决定接下来落什么值。
    从未淡变过的控件调用无副作用。
    '''
    animation = getattr(widget, '_setzer_fade_animation', None)
    widget._setzer_fade_animation = None
    if animation is not None:
        try:
            animation.pause()
        except Exception:
            pass
    _disconnect_fade_map(widget)
    watchdog = getattr(widget, '_setzer_fade_watchdog_id', None)
    widget._setzer_fade_watchdog_id = None
    if watchdog is not None and GLib is not None:
        try:
            GLib.source_remove(watchdog)
        except Exception:
            pass
    widget._setzer_fade_target = None
    widget._setzer_fade_done = None
    widget._setzer_fade_duration = None
    widget._setzer_fade_easing = None


def _on_fade_map(widget):
    _disconnect_fade_map(widget)
    _begin_fade(widget)


def _disconnect_fade_map(widget):
    handler = getattr(widget, '_setzer_fade_map_handler', None)
    widget._setzer_fade_map_handler = None
    if handler is not None:
        try:
            widget.disconnect(handler)
        except Exception:
            pass


def _begin_fade(widget):
    target = getattr(widget, '_setzer_fade_target', None)
    if target is None:
        return
    start = widget.get_opacity()
    if abs(target - start) < 0.001:
        _finish_fade(widget)
        return
    duration = getattr(widget, '_setzer_fade_duration', 200)
    easing = getattr(widget, '_setzer_fade_easing', None)
    if easing is None:
        easing = Adw.Easing.EASE_OUT_QUAD
    animation = Adw.TimedAnimation.new(
        widget, start, target, duration,
        Adw.CallbackAnimationTarget.new(widget.set_opacity))
    animation.set_easing(easing)
    animation.connect('done', _on_fade_done, widget)
    # 未映射/全局关动画时 play() 可能同步发 done：先存引用，
    # done 的身份校验才能通过。
    widget._setzer_fade_animation = animation
    animation.play()


def _on_fade_done(animation, widget):
    if getattr(widget, '_setzer_fade_animation', None) is not animation:
        return
    _finish_fade(widget)


def _on_fade_watchdog(widget):
    if getattr(widget, '_setzer_fade_watchdog_id', None) is None:
        return False
    widget._setzer_fade_watchdog_id = None
    _finish_fade(widget)
    return False


def _finish_fade(widget):
    animation = getattr(widget, '_setzer_fade_animation', None)
    widget._setzer_fade_animation = None
    if animation is not None:
        try:
            animation.pause()
        except Exception:
            pass
    _disconnect_fade_map(widget)
    watchdog = getattr(widget, '_setzer_fade_watchdog_id', None)
    widget._setzer_fade_watchdog_id = None
    if watchdog is not None and GLib is not None:
        try:
            GLib.source_remove(watchdog)
        except Exception:
            pass
    target = getattr(widget, '_setzer_fade_target', None)
    done = getattr(widget, '_setzer_fade_done', None)
    widget._setzer_fade_target = None
    widget._setzer_fade_done = None
    widget._setzer_fade_duration = None
    widget._setzer_fade_easing = None
    if target is not None:
        widget.set_opacity(target)
    if done is not None:
        done()


def reset():
    '''仅供单测：清空模块状态与登记表。'''
    global _settings, _reduced, _observing, _system_reduced
    global _gtk_settings, _gtk_settings_handler, _suppress_system_notify
    global _dialog_animation_until
    _dialog_animation_until = 0.0
    if _gtk_settings is not None and _gtk_settings_handler is not None:
        disconnect = getattr(_gtk_settings, 'disconnect', None)
        if disconnect is not None:
            try:
                disconnect(_gtk_settings_handler)
            except Exception:
                pass
    _settings = None
    _reduced = False
    _system_reduced = False
    _gtk_settings = None
    _gtk_settings_handler = None
    _suppress_system_notify = False
    _observing = False
    _registered.clear()
