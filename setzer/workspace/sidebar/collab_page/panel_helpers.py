#!/usr/bin/env python3
# coding: utf-8
# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

"""Collaboration 侧栏各子面板共享的小工具（HTTP、项目列表、文件保存与弹窗）。"""

import json
import logging
import os
import tempfile
import threading
import time

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gio, Gdk, GLib, Gtk

from setzer.app.ui_zoom import UIZoomManager
from setzer.app.service_locator import ServiceLocator
from setzer.collab.server import api_request
from setzer.helpers import a11y, toast

logger = logging.getLogger(__name__)


def base_url_of(session):
    if session is None:
        return ''
    share_url = getattr(session, 'share_url', '') or ''
    return (getattr(session, 'base_url', None)
            or share_url.split('?', 1)[0].rstrip('/'))


def shared_project_pairs(session):
    """``[(project_id, directory), ...]`` including primary and extra shared projects."""
    if session is None:
        return []
    pairs = []
    primary_id = str(getattr(session, 'project_id', '') or '') or 'project'
    pairs.append((primary_id, getattr(session, 'root_dir', '') or ''))
    for item in (getattr(session, 'shared_projects', None) or []):
        if isinstance(item, (tuple, list)) and len(item) >= 2 and item[0]:
            pid = str(item[0])
            if all(pid != p[0] for p in pairs):
                pairs.append((pid, str(item[1] or '')))
    return pairs


def project_label(pid, path):
    import os
    base = os.path.basename((path or '').rstrip(os.sep)) if path else pid
    return base if base == pid else '{} ({})'.format(pid, base)


def session_usable(session):
    return (session is not None
            and getattr(session, 'state', None) in ('connecting', 'active')
            and not getattr(session, '_stopping', False)
            and bool(base_url_of(session)))


def history_session_usable(session):
    return session_usable(session) and getattr(session, 'state', None) == 'active'


def api_call(session, method, api_path, pid=None, body=None, query=None, raw=False, timeout=30):
    base = base_url_of(session)
    pid = pid or str(getattr(session, 'project_id', '') or 'project')
    return api_request(
        base, pid, method, api_path,
        user_name=getattr(session, 'user_name', None),
        query=query, body=body, timeout=timeout,
        token=getattr(session, 'control_token', None) if False else None,
        raw=raw)


def format_api_error(error):
    """把 TexwerkError 的原始 ``http_NNN:{...}`` 整理为可读文本。

    TeXWerk 的错误说明在 JSON 的 ``error`` / ``message`` 字段里，直接
    ``str(error)`` 会把 JSON 转义和 ``\\n`` 原样堆进窄侧栏。payload 不可用时
    再从消息里尝试解出 JSON，仍失败则回退原始文本。
    """
    payload = getattr(error, 'payload', None)
    if not isinstance(payload, dict):
        text = str(error or '')
        brace = text.find('{')
        if brace != -1:
            try:
                parsed = json.loads(text[brace:])
            except (ValueError, TypeError):
                parsed = None
            if isinstance(parsed, dict):
                payload = parsed
        else:
            payload = None
    if isinstance(payload, dict):
        for key in ('error', 'message'):
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return str(error or '')


def run_async(owner, fn, on_success, busy_label=None, error_prefix=None, serial_key='_req_serial'):
    """Run ``fn()`` in a daemon thread, deliver ``on_success(result, error)`` on GTK main loop.

    ``serial_key`` 用于隔离不同独立面板（如 History 列表与 Git 远端状态）的请求序号，
    避免两个子页并发刷新时后一个请求把前一个请求的回调静默丢弃。
    """
    serial = getattr(owner, serial_key, 0) + 1
    setattr(owner, serial_key, serial)
    session = getattr(owner, 'session', None)

    def worker():
        result, error = None, None
        try:
            result = fn()
        except Exception as exc:  # noqa: BLE001 - surface error in UI
            error = exc

        def finish():
            if serial != getattr(owner, serial_key, 0):
                return False
            if getattr(owner, 'session', None) is not session and session is not None:
                return False
            if hasattr(owner, 'set_busy'):
                owner.set_busy(False)
            on_success(result, error)
            return False

        GLib.idle_add(finish)

    threading.Thread(target=worker, daemon=True).start()
    if busy_label and hasattr(owner, 'status_label') and owner.status_label is not None:
        owner.status_label.set_label(busy_label)


def copy_text(widget, text):
    if not text:
        return
    display = widget.get_display() if widget is not None else None
    if display is None:
        return
    display.get_clipboard().set(text)


def show_toast(widget, message, timeout=None):
    """在所属窗口弹 toast；``timeout`` 为 0 表示停留到用户手动关掉（关键错误用）。"""
    root = widget.get_root() if widget is not None else None
    main_window = root if isinstance(root, Gtk.Window) else None
    if main_window is not None and hasattr(main_window, 'toast_overlay'):
        adw_toast = Adw.Toast.new(str(message))
        if timeout is not None:
            adw_toast.set_timeout(timeout)
        main_window.toast_overlay.add_toast(adw_toast)
    else:
        toast.show(str(message), timeout=4 if timeout is None else timeout)


def make_icon_button(icon_name, tooltip, suggested=False):
    btn = Gtk.Button(icon_name=icon_name)
    _style_square_icon_widget(btn, tooltip)
    if suggested:
        # libadwaita 里 `button.flat { background: transparent }` 与
        # `button.suggested-action { background-color: ... }` 同特异性，flat 规则
        # 排在后面，同用会盖掉强调底色、只留白色前景（白色图标落在透明底上）。
        # 主操作图标按钮去掉 flat，保留强调底色 + 白色图标。
        btn.remove_css_class('flat')
        btn.add_css_class('suggested-action')
    return btn


def _style_square_icon_widget(btn, tooltip):
    """统一 34×34 方形 flat 图标按钮外观（含内部 MenuButton 子按钮，实测分配尺寸）。"""
    btn.add_css_class('flat')
    btn.add_css_class('square-icon-btn')
    btn.set_valign(Gtk.Align.CENTER)
    btn.set_halign(Gtk.Align.CENTER)
    btn.set_hexpand(False)
    btn.set_vexpand(False)
    btn.set_size_request(UIZoomManager.scale_px(34), UIZoomManager.scale_px(34))
    btn.set_tooltip_text(tooltip)
    a11y.label_widget(btn, tooltip)


def make_menu_button(tooltip, icon_name='view-more-symbolic'):
    """标准 34×34 flat 下拉菜单按钮：组件与样式与主窗口汉堡菜单完全一致。

    直接使用 Gtk.MenuButton 自带的原生 Gtk.PopoverMenu（button.get_popover()）
    并加 .menu 样式类，保留 GTK 默认的指向箭头（has_arrow=True），与右键菜单
    （手工 Gtk.PopoverMenu、无箭头、288px 最小宽、光标定位）明确区分。
    """
    btn = Gtk.MenuButton(icon_name=icon_name)
    _style_square_icon_widget(btn, tooltip)
    inner = btn.get_child()
    if isinstance(inner, Gtk.ToggleButton):
        inner.set_valign(Gtk.Align.CENTER)
        inner.set_halign(Gtk.Align.CENTER)
        inner.add_css_class('square-icon-btn')
    popover = btn.get_popover()
    if popover is not None:
        popover.add_css_class('menu')
    return btn


def build_action_menu(menu_button, group_name, sections):
    """构建或原地更新汉堡菜单式原生 Gio.Menu（Gio.MenuItem 纯文字项 + section 分隔线）。

    与 HamburgerMenu.build_static_items() 同款组件写法：菜单项不设前缀 icon 属性，
    分组之间由 section 自动产生标准分隔线；popover 由 Gtk.MenuButton 原生托管。
    ``sections`` 为 ``[(label, action_name, icon_name_or_None), ...]`` 的列表
    （第三项图标名保留在参数签名中兼容旧调用，但不再写入 Gio.MenuItem）。
    菜单按钮的 action group 挂在按钮自身（``group_name`` 前缀），避免 GMenu 解析
    ``win.*`` 动作时出现命名空间冲突。启用态直接由对应的 ``Gio.SimpleAction.set_enabled``
    原地刷新（见 gtk-pitfalls §1.5：不在菜单展开途中 set_menu_model）。
    返回 ``(action_group, {action_name: Gio.SimpleAction})``。
    """
    agroup = getattr(menu_button, '_menu_action_group', None)
    if agroup is None:
        agroup = Gio.SimpleActionGroup()
        menu_button._menu_action_group = agroup
        menu_button.insert_action_group(group_name, agroup)
    model = getattr(menu_button, '_menu_model', None)
    if model is None:
        model = Gio.Menu()
        menu_button._menu_model = model
        menu_button.set_menu_model(model)
        popover = menu_button.get_popover()
        if popover is not None:
            popover.add_css_class('menu')
    model.remove_all()
    actions = {}
    items = {}
    for section_entries in sections:
        section = Gio.Menu()
        count = 0
        for label, action_name, icon_name in section_entries:
            action = agroup.lookup_action(action_name)
            if action is None:
                action = Gio.SimpleAction.new(action_name, None)
                agroup.insert(action)
            actions[action_name] = action
            item = Gio.MenuItem.new(label, '{}.{}'.format(group_name, action_name))
            section.append_item(item)
            items[action_name] = item
            count += 1
        if count > 0:
            model.append_section(None, section)
    menu_button._menu_items = items
    return agroup, actions


def set_menu_item_label(menu_button, action_name, label):
    items = getattr(menu_button, '_menu_items', None) or {}
    item = items.get(action_name)
    if item is not None:
        item.set_label(label)


def set_menu_action_handler(actions, action_name, callback):
    action = actions.get(action_name)
    if action is None:
        # 该动作当前未出现在菜单段中（随上下文隐藏），下次刷新菜单时再绑定。
        return
    for hid in getattr(action, '_menu_handler_ids', []):
        action.disconnect(hid)
    action._menu_handler_ids = [action.connect('activate', lambda *_a: callback())]


def make_square_icon_toggle(icon_name, tooltip):
    """方形（34×34）flat ToggleButton，配 tooltip 与无障碍 LABEL。"""
    btn = Gtk.ToggleButton(icon_name=icon_name)
    _style_square_icon_widget(btn, tooltip)
    return btn


def ellipsize_middle(label):
    from setzer.helpers.ellipsize import ellipsize_middle as _ell
    _ell(label)


def clear_box(box):
    child = box.get_first_child()
    while child is not None:
        nxt = child.get_next_sibling()
        box.remove(child)
        child = nxt


def make_list_scroller(css_extra=()):
    """``(scroller, listbox)``：boxed-list 在视口内留 10px edge 边距避免阴影被裁。"""
    scroller = Gtk.ScrolledWindow()
    scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
    scroller.set_vexpand(True)
    listbox = Gtk.ListBox()
    listbox.add_css_class('boxed-list')
    listbox.add_css_class('compact-rows')
    for extra in css_extra:
        listbox.add_css_class(extra)
    listbox.set_selection_mode(Gtk.SelectionMode.NONE)
    listbox.set_valign(Gtk.Align.START)
    listbox.set_margin_start(UIZoomManager.scale_px(10))  # --setzer-spacing-edge
    listbox.set_margin_end(UIZoomManager.scale_px(10))
    # 列表顶 margin 归零（§5.5）：与上一行工具栏/过滤行之间的 6px 间距统一由
    # 上一行的底部留白承担，不再叠加列表自己的 6px 顶 margin（叠加会成 12px）。
    listbox.set_margin_top(0)
    listbox.set_margin_bottom(UIZoomManager.scale_px(12))  # --setzer-spacing-md
    scroller.set_child(listbox)
    return scroller, listbox


class ContextMenuHelper:
    """与兄弟页（AI 批注列表 / 文档结构页）一致的原生右键菜单生命周期封装。

    - 动作以裸名 ``<prefix>-ctx-<name>`` 注册到主窗口（惰性幂等），由
      Gtk.ApplicationWindow 导出成 ``win.<prefix>-ctx-<name>``；菜单模型侧
      （``Gio.MenuItem``）必须写带前缀的 ``win.`` 名字才能解析到窗口动作组，
      不带前缀会被 GTK 置为 insensitive（灰显，见 docs/dev/gtk-pitfalls.md §1.3）；
    - 每次右键在目标 widget 上新建 ``Gtk.PopoverMenu``（CAPTURE 阶段 CLAIMED）；
    - ``closed`` 后用 ``GLib.idle_add`` 延迟 ``unparent`` 与清空上下文，保证动作先执行。
    """

    def __init__(self, prefix, actions_spec):
        # actions_spec: [(name, label), ...]（按声明顺序生成；可在 Gio.Menu 中重排）
        self.prefix = prefix
        self.actions_spec = actions_spec
        self._target = None
        self._extra = None
        self._popover = None
        self._callbacks = {}
        self._model = Gio.Menu()

    def set_menu_sections(self, sections):
        self._sections = sections
        self._model = Gio.Menu()
        for entries in sections:
            section = Gio.Menu()
            for name, label in entries:
                section.append_item(Gio.MenuItem.new(label, self._menu_action_id(name)))
            if entries:
                self._model.append_section(None, section)

    def _action_id(self, name):
        """裸动作名：注册到窗口时用（Gtk.ApplicationWindow 自己导出成 win.<name>）。"""
        return '{}-ctx-{}'.format(self.prefix, name)

    def _menu_action_id(self, name):
        """菜单模型里的动作名：必须带 win. 前缀，否则解析不到窗口动作组（置灰）。"""
        return 'win.{}'.format(self._action_id(name))

    def attach(self, widget, callback_map_provider, sections_provider=None):
        """在 widget 上挂右键手势；callback_map_provider(widget) 返回 {action_name: fn} 或 None。"""
        gesture = Gtk.GestureClick()
        gesture.set_button(Gdk.BUTTON_SECONDARY)
        gesture.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        gesture.connect('pressed', self._on_right_press, widget, callback_map_provider, sections_provider)
        widget.add_controller(gesture)

    def _register_actions(self, window):
        if getattr(window, '_ctx_registered_prefixes', None) is None:
            window._ctx_registered_prefixes = set()
        if self.prefix in window._ctx_registered_prefixes:
            return
        names = {name for name, _label in self.actions_spec}
        for section in getattr(self, '_sections', []):
            for name, _label in section:
                names.add(name)
        names.update(self._callbacks.keys())
        for name in names:
            full_name = self._action_id(name)
            if window.lookup_action(self._action_id(name)) is None:
                action = Gio.SimpleAction.new(full_name, None)
                action.connect('activate', self._on_action_activate, name)
                window.add_action(action)
        window._ctx_registered_prefixes.add(self.prefix)

    def _on_right_press(self, gesture, n_press, x, y, widget, provider, sections_provider=None):
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        if n_press != 1:
            return
        callbacks = provider(widget)
        if not callbacks:
            return
        sections = sections_provider(widget) if sections_provider is not None else None
        self.popup_at(widget, x, y, callbacks, sections)

    def popup_at(self, widget, x, y, callbacks, sections=None):
        """在 ``widget`` 里的 (x, y) 处弹出右键菜单（坐标使用 widget 自身坐标系）。

        供需要按点击位置解析目标的调用方直接使用：先自行决定菜单目标与是否
        拦截，再走同一套动作注册 / popover 生命周期。``sections`` 为 None 时
        沿用上次或 ``actions_spec`` 的菜单段。
        """
        if not callbacks:
            return
        if sections is not None:
            self.set_menu_sections(sections)
        self._target = widget
        self._callbacks = callbacks
        if not getattr(self, '_sections', None):
            self.set_menu_sections([[(n, lbl) for n, lbl in self.actions_spec]])
        root = widget.get_root()
        main_window = root if isinstance(root, Gtk.Window) else ServiceLocator.get_main_window()
        if main_window is None:
            return
        self._register_actions(main_window)
        popover = Gtk.PopoverMenu()
        self._popover = popover
        popover.set_has_arrow(False)
        popover.set_size_request(UIZoomManager.scale_px(288), -1)
        popover.set_menu_model(self._model)
        popover.set_parent(widget)
        popover.set_halign(Gtk.Align.START)
        rect = Gdk.Rectangle()
        rect.x, rect.y, rect.width, rect.height = int(x), int(y), 1, 1
        popover.set_pointing_to(rect)
        popover.connect('map', lambda p: p.grab_focus())
        popover.connect('closed', self._on_closed)
        popover.popup()

    def _on_action_activate(self, _action, _param, name):
        cb = self._callbacks.get(name)
        if callable(cb):
            cb()

    def _on_closed(self, popover):
        GLib.idle_add(self._cleanup, popover)

    def _cleanup(self, popover):
        if popover.get_parent() is not None:
            popover.unparent()
        if self._popover is popover:
            self._popover = None
            self._target = None
            self._callbacks = {}
        return False


def make_scrolled_box(spacing=6, margin_top=0):
    """``(scroller, box)``：用于卡片列表，10px 水平 edge 留白在视口内。"""
    scroller = Gtk.ScrolledWindow()
    scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
    scroller.set_vexpand(True)
    outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=UIZoomManager.scale_px(spacing))
    outer.set_valign(Gtk.Align.START)
    outer.set_margin_start(UIZoomManager.scale_px(10))  # --setzer-spacing-edge
    outer.set_margin_end(UIZoomManager.scale_px(10))
    outer.set_margin_top(UIZoomManager.scale_px(margin_top))
    outer.set_margin_bottom(UIZoomManager.scale_px(12))  # --setzer-spacing-md
    scroller.set_child(outer)
    return scroller, outer


def present_text_dialog(parent, title, text, editable=False, on_save=None, save_label=None):
    """通用文本查看/编辑小对话框（用于编辑评论、远端 URL 或查看文本）。"""
    from setzer.helpers.text_input_card import create_text_input_card
    from setzer.dialogs.helpers.dialog_viewgtk import DialogView

    dialog = DialogView(parent)
    dialog.set_content_width(UIZoomManager.scale_px(480))
    dialog.set_content_height(UIZoomManager.scale_px(360))
    dialog.headerbar.set_title_widget(Adw.WindowTitle(title=title))
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=UIZoomManager.scale_px(12))
    box.set_margin_top(UIZoomManager.scale_px(12))
    box.set_margin_bottom(UIZoomManager.scale_px(12))
    box.set_margin_start(UIZoomManager.scale_px(12))
    box.set_margin_end(UIZoomManager.scale_px(12))
    view = Gtk.TextView()
    view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
    view.set_editable(editable)
    view.get_buffer().set_text(text or '')
    box.append(create_text_input_card(view, min_height=120, max_height=260, text_margin=10))
    if editable and callable(on_save):
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=UIZoomManager.scale_px(6))
        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        row.append(spacer)
        cancel = Gtk.Button(label=_('Cancel'))
        cancel.connect('clicked', lambda *_a: dialog.close())
        row.append(cancel)
        save = Gtk.Button(label=save_label or _('Save'))
        save.add_css_class('suggested-action')

        def do_save(*_a):
            buf = view.get_buffer()
            value = buf.get_text(buf.get_start_iter(), buf.get_end_iter(), True)
            if on_save(value):
                dialog.close()

        save.connect('clicked', do_save)
        row.append(save)
        box.append(row)
    else:
        close = Gtk.Button(label=_('Close'))
        close.set_halign(Gtk.Align.END)
        close.connect('clicked', lambda *_a: dialog.close())
        box.append(close)
    dialog.topbox.append(box)
    dialog.present(parent)
    return dialog


def read_blob_text(session, blob_hash, pid=None, cache=None):
    """Fetch and decode a history blob (UTF-8 text; binary check via NUL byte)."""
    if not blob_hash:
        return ''
    key = (pid or '', blob_hash)
    if cache is not None and key in cache:
        return cache[key]
    raw = api_call(session, 'GET', '/api/history/blob', pid=pid,
                   query={'hash': blob_hash}, raw=True, timeout=30)
    if isinstance(raw, str):
        text = raw
    elif isinstance(raw, (bytes, bytearray)):
        if b'\x00' in bytes(raw[:8192]):
            raise ValueError('binary file')
        text = bytes(raw).decode('utf-8', errors='replace')
    elif raw is None:
        text = ''
    else:
        text = str(raw)
    if cache is not None:
        cache[key] = text
    return text


# portal 出问题时 Gtk.FileDialog 既可能不回调、也可能把 portal 的错误当成
# 「用户取消」（gtkfilechoosernativeportal.c 把 Response 2 映射成 DELETE_EVENT，
# gtkfiledialog.c 再把它变成 DISMISSED），进程里没有可靠的失败信号，所以超时或
# DISMISSED 之后再现场查一次 portal 的健康状态，只有真的坏了才兜底。
_PORTAL_RESPONSE_TIMEOUT_MS = 3000
_PORTAL_PROBE_TIMEOUT_MS = 1000
_NATIVE_DIALOG_POLL_MS = 200
_FILE_CHOOSER_MIN_PORTAL_VERSION = 3


def _is_user_cancel(exc):
    """GTK 把 Cancel / Delete 都映射成 DISMISSED，仅此无法区分真取消和 portal 故障。"""
    return isinstance(exc, GLib.Error) and exc.code == Gtk.DialogError.DISMISSED


def _portal_filechooser_available():
    """现场查一次 session bus 上的 FileChooser 接口是否真能用。

    GDK 自己也用同一个 version 属性决定走不走 portal（gdk_display_should_use_portal
    + check_portal_interface），所以 portal 没导出这个接口时这里必然失败。
    """
    try:
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        if bus is None:
            return False
        reply = bus.call_sync(
            'org.freedesktop.portal.Desktop',
            '/org/freedesktop/portal/desktop',
            'org.freedesktop.DBus.Properties',
            'Get',
            GLib.Variant('(ss)', ('org.freedesktop.portal.FileChooser', 'version')),
            GLib.VariantType('(v)'),
            Gio.DBusCallFlags.NONE,
            _PORTAL_PROBE_TIMEOUT_MS,
            None)
        version = reply.unpack()[0]
        return int(version) >= _FILE_CHOOSER_MIN_PORTAL_VERSION
    except Exception as exc:  # noqa: BLE001 - 探活失败即视为 portal 不可用
        logger.debug('portal FileChooser probe failed: %s', exc)
        return False


def show_save_error(parent, error):
    """保存失败是可能丢内容的错误，用不自动消失的 toast。"""
    show_toast(parent, _('Save failed: {error}').format(error=error), timeout=0)


def _write_file_to_path(parent, path, data_bytes, on_done=None):
    try:
        with open(path, 'wb') as handle:
            handle.write(data_bytes)
    except OSError as exc:
        show_save_error(parent, exc)
        return False
    show_toast(parent, _('Saved to {path}').format(path=path))
    if on_done is not None:
        on_done(path)
    return True


def _write_gfile(parent, gfile, data_bytes, on_done=None):
    """非本地 GFile（远程后端）走 Gio 写入，path 为 None 时不至于静默丢掉。"""
    try:
        ok, _etag = gfile.replace_contents(
            data_bytes, None, False, Gio.FileCreateFlags.REPLACE_DESTINATION, None)
    except GLib.Error as exc:
        show_save_error(parent, exc.message)
        return False
    if not ok:
        show_save_error(parent, gfile.get_uri())
        return False
    show_toast(parent, _('Saved to {path}').format(path=gfile.get_uri()))
    if on_done is not None:
        on_done(gfile.get_uri())
    return True


def _show_gtk_save_dialog(parent, filename, data_bytes, on_done=None):
    """GTK 进程内保存对话框（不经 portal）。构造/显示失败时抛给调用方兜底。"""
    dialog = Gtk.FileChooserDialog(
        title=_('Save File'), transient_for=parent, modal=True,
        action=Gtk.FileChooserAction.SAVE)
    dialog.set_current_name(filename)
    dialog.add_button(_('_Cancel'), Gtk.ResponseType.CANCEL)
    dialog.add_button(_('Save'), Gtk.ResponseType.ACCEPT)

    def on_response(chooser, response):
        try:
            if response != Gtk.ResponseType.ACCEPT:
                return
            gfile = chooser.get_file()
            path = gfile.get_path() if gfile is not None else None
            if path:
                _write_file_to_path(parent, path, data_bytes, on_done)
            elif gfile is not None:
                _write_gfile(parent, gfile, data_bytes, on_done)
            else:
                _save_to_downloads(parent, filename, data_bytes, on_done)
        finally:
            chooser.destroy()

    dialog.connect('response', on_response)
    dialog.present()


def _download_directory():
    try:
        path = GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_DOWNLOAD) or ''
    except Exception:  # noqa: BLE001 - 没有 XDG 用户目录配置时回落
        path = ''
    if not path:
        path = os.path.join(GLib.get_home_dir() or tempfile.gettempdir(), 'Downloads')
    return path


def _unique_path(directory, filename):
    base, ext = os.path.splitext(filename)
    path = os.path.join(directory, filename)
    n = 2
    while os.path.exists(path) and n <= 99:
        path = os.path.join(directory, '{0}-{1}{2}'.format(base, n, ext))
        n += 1
    if os.path.exists(path):
        path = os.path.join(directory, '{0}-{1}{2}'.format(int(time.time()), base, ext))
    return path


def _save_to_downloads(parent, filename, data_bytes, on_done=None):
    """最后一层兜底：不弹对话框，直接写到下载目录，并用 toast 告知路径。"""
    name = filename or 'download.zip'
    candidates = [_download_directory(), GLib.get_home_dir() or '',
                  tempfile.gettempdir()]
    for directory in candidates:
        if not directory:
            continue
        try:
            os.makedirs(directory, exist_ok=True)
            path = _unique_path(directory, name)
            with open(path, 'wb') as handle:
                handle.write(data_bytes)
        except OSError as exc:
            logger.info('Could not save into %s: %s', directory, exc)
            continue
        show_toast(parent, _('Saved to {path}').format(path=path))
        if on_done is not None:
            on_done(path)
        return True
    show_save_error(parent, _('no writable directory'))
    return False


def _native_dialog_open():
    """进程里是否已经有 GTK 自带的文件对话框在显示。

    GDK 判定不走 portal 时，Gtk.FileDialog 会自己在进程内建一个
    Gtk.FileChooserDialog（gtk_file_chooser_native_new 的非 portal 分支），
    这个对话框在顶层窗口里看得到；走 portal 时对话框在 portal 进程里，看不到。
    """
    model = Gtk.Window.get_toplevels()
    for index in range(model.get_n_items()):
        if isinstance(model.get_item(index), Gtk.FileChooserDialog):
            return True
    return False


def _save_without_portal(parent, filename, data_bytes, on_done=None):
    """portal 路不通时的逐级兜底：GTK 自带对话框 → 直接写下载目录。"""
    try:
        _show_gtk_save_dialog(parent, filename, data_bytes, on_done)
        return
    except Exception as exc:  # noqa: BLE001 - 构造失败就继续往下一层
        logger.info('GTK save dialog unusable (%s), saving to Downloads', exc)
    _save_to_downloads(parent, filename, data_bytes, on_done)


def save_bytes_to_file(parent, filename, data_bytes, on_done=None):
    """把字节交给用户挑位置保存（zip / pdf 下载用）。

    优先用 Gtk.FileDialog（走 XDG portal）；portal 后端缺失时它会抛异常、
    在回调里给 error、把错误伪装成取消，或者干脆不回调，所以这些都兜底——
    先退到 GTK 自带的保存对话框，再不行直接写下载目录并提示路径，
    任何一步失败都弹不自动消失的错误 toast，绝不静默失败。
    """
    state = {'settled': False, 'timeout_id': 0, 'poll_id': 0,
             'native_in_use': False}

    def stop_timers():
        for key in ('timeout_id', 'poll_id'):
            if state[key]:
                GLib.source_remove(state[key])
                state[key] = 0

    def settle():
        """这一轮只处理一次：迟到的 portal 回调/超时信号一律忽略。"""
        if state['settled']:
            return False
        state['settled'] = True
        stop_timers()
        return True

    def run_fallback(reason):
        logger.info('File chooser unavailable (%s), falling back', reason)
        _save_without_portal(parent, filename, data_bytes, on_done)

    def fall_back(reason):
        if settle():
            run_fallback(reason)

    def dialog_healthy():
        """有对话框在手就不算失败：要么进程内有，要么 portal 真的可用。"""
        return state['native_in_use'] or _portal_filechooser_available()

    def on_poll():
        """Gtk.FileDialog 可能在之后才建出进程内对话框，持续看一看。"""
        if state['settled']:
            state['poll_id'] = 0
            return GLib.SOURCE_REMOVE
        if _native_dialog_open():
            state['native_in_use'] = True
        return GLib.SOURCE_CONTINUE

    def on_timeout():
        state['timeout_id'] = 0
        if dialog_healthy():
            # 对话框还在等人选目录，不能再开一个出来。
            return GLib.SOURCE_REMOVE
        fall_back('the file chooser did not respond')
        return GLib.SOURCE_REMOVE

    def on_save(dialog, result):
        if not settle():
            return
        try:
            gfile = dialog.save_finish(result)
        except Exception as exc:  # noqa: BLE001
            if _is_user_cancel(exc):
                # GTK 把「用户取消」和「portal 报错」都变成 DISMISSED，
                # 只有确认对话框真的存在过才能当取消处理。
                if dialog_healthy():
                    return
                run_fallback('portal file chooser reported an error')
                return
            run_fallback(str(exc) or 'file chooser failed')
            return
        if gfile is None:
            run_fallback('no file was selected')
            return
        path = gfile.get_path()
        if path:
            _write_file_to_path(parent, path, data_bytes, on_done)
        else:
            _write_gfile(parent, gfile, data_bytes, on_done)

    try:
        dialog = Gtk.FileDialog()
        dialog.set_initial_name(filename)
        dialog.save(parent, None, on_save)
    except Exception as exc:  # noqa: BLE001 - 调用处也可能直接抛
        fall_back(str(exc) or 'file chooser could not be opened')
        return
    if not state['settled']:
        state['timeout_id'] = GLib.timeout_add(_PORTAL_RESPONSE_TIMEOUT_MS, on_timeout)
        state['poll_id'] = GLib.timeout_add(_NATIVE_DIALOG_POLL_MS, on_poll)


def download_endpoint_bytes(session, path, method='GET', body=None):
    base = base_url_of(session)
    from urllib.parse import urlencode
    pid = str(getattr(session, 'project_id', '') or 'project')
    params = {'project': pid, 'name': getattr(session, 'user_name', None) or ''}
    query = '?' + urlencode(params)
    url = base.rstrip('/') + path + query
    import urllib.request
    headers = {'Content-Type': 'application/json'} if body is not None else {}
    data = json.dumps(body).encode('utf-8') if body is not None else None
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=60) as resp:
        return resp.read()
