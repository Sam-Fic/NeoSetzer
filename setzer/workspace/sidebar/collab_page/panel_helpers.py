#!/usr/bin/env python3
# coding: utf-8
# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

"""Collaboration 侧栏各子面板共享的小工具（HTTP、项目列表、文件保存与弹窗）。"""

import inspect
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
from setzer.collab.discuss_merge import accepts_keyword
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
    raw_pid = str(getattr(session, 'project_id', '') or '')
    root_dir = getattr(session, 'root_dir', '') or ''
    if raw_pid or root_dir:
        primary_id = raw_pid or 'project'
        pairs.append((primary_id, root_dir))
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


def project_id_for_filename(session, filename):
    """Return the shared project id containing ``filename``, or ``None``."""
    if session is None or not filename:
        return None
    getter = getattr(session, 'get_project_id_for_filename', None)
    if callable(getter):
        try:
            pid = getter(filename)
        except Exception:
            pid = None
        if pid:
            return str(pid)
    real = os.path.realpath(filename)
    for pid, path in shared_project_pairs(session):
        if not path:
            continue
        root = os.path.realpath(os.path.expanduser(path))
        if real == root or real.startswith(root.rstrip(os.sep) + os.sep):
            return pid
    return None


def extract_mentions(text, candidates):
    """与服务端 ``findMentions`` 同规则提取 ``@name``（最长优先、词尾非标识符字符）。

    返回值不含广播词 ``all`` / ``everyone``（服务端只从正文识别广播提及，
    不通过显式 ``mentions`` 合并广播）。避免 ``@agentic`` 误带 ``agent``。
    """
    lower = str(text or '').lower()
    found = []
    taken = set()
    names = set()
    for item in candidates or []:
        name = str(item or '').strip().lower()
        if name and name not in ('all', 'everyone'):
            names.add(name)
    for name in sorted(names, key=lambda n: -len(n)):
        token = '@' + name
        start = lower.find(token)
        while start >= 0:
            end = start + len(token)
            if start not in taken and (end >= len(lower) or not (lower[end].isalnum() or lower[end] == '_')):
                if name not in found:
                    found.append(name)
                taken.add(start)
                break
            start = lower.find(token, start + 1)
    return found


def call_with_supported_kwargs(func, /, *args, **kwargs):
    """调用 ``func`` 时只传入其签名支持的 kwargs（兼容测试中无新参数的 mock）。"""
    if not kwargs:
        return func(*args)
    try:
        sig = inspect.signature(func)
    except (TypeError, ValueError):
        return func(*args, **kwargs)
    params = sig.parameters.values()
    if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params):
        return func(*args, **kwargs)
    allowed = {p.name for p in params
               if p.kind in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)}
    filtered = {k: v for k, v in kwargs.items() if k in allowed}
    return func(*args, **filtered)


def thread_project_id(session, thread):
    """返回评论线程所属共享项目 id（兼容无 ``projectId`` 字段的旧快照与 mock）。"""
    if not isinstance(thread, dict):
        return getattr(session, 'project_id', None)
    pid = thread.get('_project_id') or thread.get('projectId')
    if pid:
        return str(pid)
    tmap = getattr(session, '_thread_pid_map', None)
    tid = thread.get('id')
    if isinstance(tmap, dict) and tid and tmap.get(tid):
        return str(tmap[tid])
    for msg in thread.get('messages') or []:
        if isinstance(msg, dict) and msg.get('projectId'):
            return str(msg['projectId'])
    return getattr(session, 'project_id', None)


def message_project_id(session, message):
    """返回聊天消息所属共享项目 id（主项目消息可能不带 ``projectId``，查 ``_msg_pid_map``）。"""
    if not isinstance(message, dict):
        return getattr(session, 'project_id', None)
    pid = message.get('_project_id') or message.get('projectId')
    if pid:
        return str(pid)
    mmap = getattr(session, '_msg_pid_map', None)
    mid = message.get('id')
    if isinstance(mmap, dict) and mid and mmap.get(mid):
        return str(mmap[mid])
    return getattr(session, 'project_id', None)


def threads_for_project(session, pid=None):
    """按项目取评论线程；``pid=None`` 或 ``'all'`` 时返回合并列表。"""
    if session is None:
        return []
    if pid is None or pid == 'all':
        return list(getattr(session, 'comment_threads', None) or [])
    getter = getattr(session, 'get_threads_for_project', None)
    if callable(getter) and isinstance(pid, str):
        try:
            return list(getter(pid) or [])
        except Exception:
            pass
    primary = getattr(session, 'project_id', None)
    out = []
    for t in (getattr(session, 'comment_threads', None) or []):
        explicit = t.get('_project_id') or t.get('projectId')
        mapped = thread_project_id(session, t)
        if explicit:
            if str(explicit) == str(pid):
                out.append(t)
        elif mapped and str(mapped) != str(pid):
            continue
        elif str(pid) in (str(primary), 'project') or not primary:
            out.append(t)
    return out


def chat_for_project(session, pid=None):
    """按项目取聊天消息；``pid=None`` 或 ``'all'`` 时返回合并列表。"""
    if session is None:
        return []
    if pid is None or pid == 'all':
        return list(getattr(session, 'chat_messages', None) or [])
    getter = getattr(session, 'get_chat_for_project', None)
    if callable(getter) and isinstance(pid, str):
        try:
            return list(getter(pid) or [])
        except Exception:
            pass
    primary = getattr(session, 'project_id', None)
    out = []
    for m in (getattr(session, 'chat_messages', None) or []):
        explicit = m.get('_project_id') or m.get('projectId')
        mapped = message_project_id(session, m)
        if explicit:
            if str(explicit) == str(pid):
                out.append(m)
        elif mapped and str(mapped) != str(pid):
            continue
        elif str(pid) in (str(primary), 'project') or not primary:
            out.append(m)
    return out


def mark_chat_read_for(session, pid=None):
    getter = getattr(session, 'mark_chat_read', None)
    if callable(getter):
        target = None if pid in (None, 'all') else pid
        # mark_chat_read 支持 pid / project_id 参数
        import inspect
        try:
            params = inspect.signature(getter).parameters
            has_varkw = any(pp.kind == inspect.Parameter.VAR_KEYWORD for pp in params.values())
        except Exception:
            params, has_varkw = {}, True
        if target is not None:
            if 'pid' in params or has_varkw:
                getter(pid=target)
            elif 'project_id' in params:
                getter(project_id=target)
            else:
                getter()
        else:
            getter()


def send_chat_for(session, text, ref=None, mentions=None, pid=None, reply_to=None):
    sender = getattr(session, 'send_chat_message', None)
    if not callable(sender):
        return False
    return call_with_supported_kwargs(
        sender, text, ref=ref, mentions=mentions,
        pid=None if pid in (None, 'all') else pid,
        reply_to=reply_to)


class ProjectFilterMixin(object):
    """共享项目下拉过滤 mixin：默认跟随当前活动文档所属共享项目，也可选某个项目或 All projects。"""

    def _pf_state(self):
        if not hasattr(self, '_selected_pid'):
            ws = getattr(self, 'workspace', None)
            is_chat = type(self).__name__ == 'CollabChatView'
            self._selected_pid = None if (is_chat or callable(getattr(ws, 'connect', None))) else 'all' 
            self._project_ids = []
            self._project_syncing = False
            self._pf_last_active_pid = None
            self._pf_last_eff_pid = None
            self._project_labels = None
            self._project_row = None
            self.project_dropdown = None
        return self._selected_pid

    def _pf_session(self):
        return (getattr(self, 'session', None)
                or getattr(self, '_session', None))

    def _active_document_project_id(self):
        self._pf_state()
        session = self._pf_session()
        pairs = shared_project_pairs(session)
        ids = {p for p, _path in pairs}
        workspace = getattr(self, 'workspace', None)
        getter = getattr(workspace, 'get_active_document', None)
        document = None
        if callable(getter):
            try:
                document = getter()
            except Exception:
                document = None
        if document is None:
            document = getattr(workspace, 'active_document', None)
        filename = None
        if document is not None and hasattr(document, 'get_filename'):
            try:
                filename = document.get_filename()
            except Exception:
                filename = None
        pid = project_id_for_filename(session, filename)
        return pid if pid in ids else None

    def effective_project_id(self):
        self._pf_state()
        session = self._pf_session()
        ids = [p for p, _path in shared_project_pairs(session)]
        sel = self._selected_pid
        if sel == 'all' and len(ids) > 1:
            return 'all'
        if sel in ids:
            return sel
        active_pid = self._active_document_project_id()
        if active_pid:
            return active_pid
        primary = getattr(session, 'project_id', None)
        if primary and str(primary) in ids:
            return str(primary)
        return ids[0] if ids else None

    def viewed_project_id(self):
        return self.effective_project_id()

    def selected_project_id(self):
        return self._pf_state()

    def select_project_filter(self, pid_or_all):
        """编程式切换项目过滤（例如评论跳转或 Chat 跨项目引用点击）。"""
        self._pf_state()
        if pid_or_all in (None, 'all'):
            self._selected_pid = pid_or_all
        else:
            self._selected_pid = str(pid_or_all)
        self._sync_project_dropdown()
        hook = getattr(self, '_on_project_filter_changed', None)
        if callable(hook):
            hook(self.effective_project_id())
        return self.effective_project_id()

    def get_project_filter(self):
        """返回当前项目过滤值（``'all'`` 或具体 pid；Chat 跟随模式下返回跟随到的 pid）。"""
        self._pf_state()
        if self._selected_pid == 'all':
            return 'all'
        if self._selected_pid:
            return self._selected_pid
        return self.effective_project_id()

    def get_selected_project_id(self):
        return self.effective_project_id()

    def set_project_filter(self, project_id):
        """设置共享项目过滤；``None`` 恢复跟随活动文档。"""
        self._pf_state()
        if project_id in (None, ''):
            self._selected_pid = None
        else:
            self._selected_pid = str(project_id)
        self._sync_project_dropdown()
        hook = getattr(self, '_on_project_filter_changed', None)
        if callable(hook):
            hook(self.effective_project_id())
        else:
            refresh = getattr(self, 'refresh', None)
            if callable(refresh):
                refresh()

    def _project_root_for(self, pid):
        session = self._pf_session()
        for p, path in shared_project_pairs(session):
            if p == pid:
                return path
        getter = getattr(session, 'get_root_for_project', None)
        if callable(getter):
            try:
                return getter(pid)
            except Exception:
                pass
        return getattr(session, 'root_dir', None)

    def _build_project_filter_row(self, show_label=False):
        self._pf_state()
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL,
                      spacing=UIZoomManager.scale_px(6))
        row.set_margin_start(UIZoomManager.scale_px(10))
        row.set_margin_end(UIZoomManager.scale_px(10))
        row.add_css_class('collab-project-filter-row')
        if show_label:
            label = Gtk.Label(label=_('Project'))
            row.append(label)
        dropdown = Gtk.DropDown()
        dropdown.set_hexpand(True)
        dropdown.set_valign(Gtk.Align.CENTER)
        dropdown.set_tooltip_text(_('Filter by shared project'))
        a11y.label_widget(dropdown, _('Filter by shared project'))
        dropdown.connect('notify::selected', self._on_project_filter_selected)
        row.append(dropdown)
        self._project_row = row
        self.project_dropdown = dropdown
        row.set_visible(False)
        return row

    def _sync_project_dropdown(self):
        self._pf_state()
        session = self._pf_session()
        pairs = shared_project_pairs(session)
        ids = [p for p, _path in pairs]
        self._project_ids = ids

        active_pid = self._active_document_project_id()
        prev_active = self._pf_last_active_pid
        self._pf_last_active_pid = active_pid
        is_chat = type(self).__name__ == 'CollabChatView'
        ws_obj = getattr(self, 'workspace', None)
        can_follow = is_chat or callable(getattr(ws_obj, 'connect', None))
        if (can_follow and active_pid is not None and active_pid != prev_active
                and self._selected_pid not in (None, active_pid)):
            # 活动文档切到另一个共享项目时重新跟随文档。
            self._selected_pid = None

        eff = self.effective_project_id()
        if self.project_dropdown is not None:
            labels = [_('All projects')] + [project_label(pid, path) for pid, path in pairs]
            self._project_syncing = True
            try:
                if labels != self._project_labels:
                    self._project_labels = labels
                    self.project_dropdown.set_model(Gtk.StringList.new(labels))
                if eff == 'all' and len(ids) > 1:
                    selected = 0
                elif eff in ids:
                    selected = ids.index(eff) + 1
                else:
                    selected = 1 if ids else 0
                self.project_dropdown.set_selected(selected)
                visible = len(ids) > 1
                self.project_dropdown.set_visible(visible)
            finally:
                self._project_syncing = False
        if self._project_row is not None:
            self._project_row.set_visible(len(ids) > 1)

        after_eff = self.effective_project_id()
        changed = (after_eff != getattr(self, '_pf_last_eff_pid', None))
        self._pf_last_eff_pid = after_eff
        return after_eff, changed

    def _on_project_filter_selected(self, *_args):
        self._pf_state()
        if self._project_syncing or self.project_dropdown is None:
            return
        idx = self.project_dropdown.get_selected()
        ids = self._project_ids
        if idx <= 0:
            self._selected_pid = 'all' if len(ids) > 1 else None
        elif idx - 1 < len(ids):
            self._selected_pid = ids[idx - 1]
        eff = self.effective_project_id()
        self._pf_last_eff_pid = eff
        hook = getattr(self, '_on_project_filter_changed', None)
        if callable(hook):
            hook(eff)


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


def confirm_recall_chat(widget, message_text, on_confirm):
    """撤回聊天消息前的确认框（与评论删除同档打断）。

    撤回是「对所有参与方立即生效」且不可撤销的动作，属于 UI 规范第 7 章
    「不可逆 / 有后果」那一档：必须先确认再执行。默认响应是 Cancel，
    避免误触即刻生效。
    """
    preview = ' '.join((message_text or '').split())
    if len(preview) > 120:
        preview = preview[:120] + '…'
    body = _('This message will be removed from the chat for everyone. This cannot be undone.')
    if preview:
        body = '{0} — “{1}”'.format(body, preview)
    alert = Adw.AlertDialog(heading=_('Recall Message'), body=body)
    alert.add_response('cancel', _('Cancel'))
    alert.add_response('recall', _('Recall'))
    alert.set_response_appearance('recall', Adw.ResponseAppearance.DESTRUCTIVE)
    alert.set_default_response('cancel')
    alert.set_close_response('cancel')
    alert.connect('response', lambda _d, response: on_confirm() if response == 'recall' else None)
    root = widget.get_root() if widget is not None else None
    alert.present(root if isinstance(root, Gtk.Window) else None)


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


# ------------------------------------------------------------------ 多共享项目共用工具


def call_with_project_id(func, *args, project_id=None, **kwargs):
    """调用 session 写方法并传 ``project_id``（兼容尚未支持该参数的旧桩/包装）。"""
    if not project_id or not accepts_keyword(func, 'project_id'):
        return func(*args, **kwargs)
    return func(*args, project_id=project_id, **kwargs)


def item_project_id(session, item, default_pid=None):
    """取评论线程/消息/预设所属的 project_id（无标记时回退主项目）。"""
    pid = (item or {}).get('_project_id')
    if pid:
        return pid
    if default_pid is not None:
        return default_pid
    return getattr(session, 'project_id', None) if session is not None else None


def item_widget_key(session, item_id, pid=None):
    """跨项目列表项键 ``(pid, item_id)``（pid 缺省取 session 主项目）。"""
    if pid is None and session is not None:
        pid = getattr(session, 'project_id', None)
    return (pid, item_id)


def key_project_id(key, default_pid=None):
    if isinstance(key, tuple) and len(key) == 2:
        return key[0]
    return default_pid


def key_item_id(key):
    if isinstance(key, tuple) and len(key) == 2:
        return key[1]
    return key


def unpack_selection_anchor(session, anchor):
    """把 6 或 7 元组的选区锚点统一解为 ``(rel, a, b, line_1, quote, doc, pid)``。"""
    if not anchor or len(anchor) < 6:
        return None
    rel, a, b, line_1, quote, doc = anchor[:6]
    pid = anchor[6] if len(anchor) >= 7 else None
    if not pid and doc is not None and hasattr(doc, 'get_filename'):
        try:
            pid = project_id_for_filename(session, doc.get_filename())
        except Exception:
            pid = None
    if not pid and session is not None:
        pid = getattr(session, 'project_id', None)
    return (rel, a, b, line_1, quote, doc, pid)


def project_root_for_id(session, project_id=None):
    """解析指定共享项目的根目录（``project_id`` 为空时回主项目根目录）。"""
    if session is None:
        return None
    if not project_id or project_id == getattr(session, 'project_id', None):
        return getattr(session, 'root_dir', None)
    getter = getattr(session, 'get_project_root', None)
    if callable(getter):
        try:
            root = getter(project_id)
            if root:
                return root
        except Exception:
            pass
    for pid, path in shared_project_pairs(session):
        if pid == project_id and path:
            return path
    return None


def project_label_for_id(session, pid):
    for candidate, path in shared_project_pairs(session):
        if candidate == pid:
            return project_label(candidate, path)
    return project_label(str(pid or ''), '')


def active_document_project_id(session, workspace):
    """活动文档所属共享项目 id（取不到回主项目 id）。"""
    filename = None
    if workspace is None and session is not None:
        workspace = getattr(session, 'workspace', None)
    try:
        active = workspace.get_active_document() if workspace is not None else None
        if active is not None and hasattr(active, 'get_filename'):
            filename = active.get_filename()
    except Exception:
        filename = None
    pid = project_id_for_filename(session, filename) if filename else None
    if pid:
        return pid
    return getattr(session, 'project_id', None) if session is not None else None


class SidebarProjectDropdown:
    """Comments / Chat 子面板共用的项目下拉状态机（``Gtk.DropDown`` 薄封装）。

    - ``allow_all=True``（Comments）：选项为 ``'all'``（All projects）+ 各共享项目；
    - ``allow_all=False``（Chat）：只列具体共享项目，支持未手动选择时跟随 ``follow_pid``。
    """

    def __init__(self, allow_all=False, on_user_changed=None, tooltip=None):
        self.allow_all = bool(allow_all)
        self._on_user_changed = on_user_changed
        self.dropdown = Gtk.DropDown()
        if tooltip:
            self.dropdown.set_tooltip_text(tooltip)
            a11y.label_widget(self.dropdown, tooltip)
        self._ids = []
        self._labels = []
        self._filter = 'all' if self.allow_all else None
        self._manual = False
        self._syncing = False
        self.dropdown.connect('notify::selected', self._on_selected)

    @property
    def widget(self):
        return self.dropdown

    def get_filter(self):
        return self._filter

    def set_filter(self, project_id, manual=True, session=None):
        if self.allow_all:
            val = 'all' if project_id in (None, '', 'all') else project_id
        elif project_id in (None, ''):
            # None 对 Chat 表示恢复跟随活动文档。
            self._manual = False
            if session is not None:
                follow = active_document_project_id(session, None)
                self.sync(session, follow_pid=follow)
                if self._filter not in self._ids:
                    self._filter = follow or (self._ids[0] if self._ids else None)
                    self._apply_selection()
            return
        else:
            val = project_id
        self._manual = bool(manual)
        self._filter = val
        self._apply_selection()

    def _on_selected(self, *_a):
        if self._syncing:
            return
        index = self.dropdown.get_selected()
        if not (0 <= index < len(self._ids)):
            return
        val = self._ids[index]
        changed = val != self._filter
        self._manual = True
        self._filter = val
        if changed and callable(self._on_user_changed):
            self._on_user_changed(val)

    def _apply_selection(self):
        try:
            index = self._ids.index(self._filter)
        except ValueError:
            index = 0
        self._syncing = True
        try:
            self.dropdown.set_selected(index)
        finally:
            self._syncing = False

    def sync(self, session, follow_pid=None):
        """按 session 共享项目刷新下拉项与可见性；返回项目过滤值是否被自动调整。"""
        pairs = shared_project_pairs(session)
        self.dropdown.set_visible(len(pairs) > 1)
        ids = (['all'] if self.allow_all else []) + [pid for pid, _path in pairs]
        labels = ([_('All projects')] if self.allow_all else []) + [
            project_label(pid, path) for pid, path in pairs]
        before = self._filter
        if not ids:
            self._filter = 'all' if self.allow_all else None
        else:
            if not self.allow_all and not self._manual and follow_pid in ids:
                self._filter = follow_pid
            elif self._filter not in ids:
                if self.allow_all:
                    self._filter = 'all'
                elif follow_pid in ids:
                    self._filter = follow_pid
                else:
                    self._filter = ids[0]
            elif self._filter is None:
                self._filter = follow_pid if follow_pid in ids else ids[0]
        if self._labels != labels or self._ids != ids:
            self._syncing = True
            try:
                self.dropdown.set_model(Gtk.StringList.new(labels))
            finally:
                self._syncing = False
            self._ids = ids
            self._labels = labels
        self._apply_selection()
        return self._filter != before


def call_with_pid_kw(func, *args, pid=None, **kwargs):
    """按被调函数签名传项目 id：支持 ``pid`` 的优先传 ``pid``，否则传 ``project_id``。

    兼容真实 session（同时声明 ``pid`` 与 ``project_id``）与测试中只声明其一的 Fake/mock。
    """
    import inspect
    try:
        sig = inspect.signature(func)
    except (TypeError, ValueError):
        return func(*args, pid=pid, **kwargs)
    params = sig.parameters
    has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    if pid is not None and pid != 'all':
        if 'pid' in params or has_var_kw:
            kwargs['pid'] = pid
        elif 'project_id' in params:
            kwargs['project_id'] = pid
    return func(*args, **kwargs)


def effective_item_pid(session, item, default_pid=None):
    if isinstance(item, dict):
        pid = item.get('_project_id') or item.get('projectId')
        if pid:
            return pid
    if default_pid is not None:
        return default_pid
    return getattr(session, 'project_id', None) if session is not None else None


class ProjectItemDict(dict):
    """以 ``(pid, item_id)`` 元组为真实键存储，同时支持用纯 ``item_id`` 查询。

    ``keys()`` / 迭代 / ``set(view._cards)`` 返回元组键（跨项目同 id 不冲突）；
    ``k in view._cards``、``view._cards[k]``、``view._cards.get(k)`` 传纯 id 时也能命中。
    """

    def __contains__(self, key):
        if super().__contains__(key):
            return True
        if isinstance(key, tuple):
            return False
        for k in self.keys():
            if isinstance(k, tuple) and len(k) == 2 and k[1] == key:
                return True
        return False

    def _key_for_lookup(self, key):
        if super().__contains__(key):
            return key
        target_id = key[1] if isinstance(key, tuple) and len(key) == 2 else key
        for k in self.keys():
            if isinstance(k, tuple) and len(k) == 2 and k[1] == target_id:
                if not isinstance(key, tuple) or k[0] == key[0] or key[0] is None:
                    return k
        return key

    def __getitem__(self, key):
        return super().__getitem__(self._key_for_lookup(key))

    def get(self, key, default=None):
        return super().get(self._key_for_lookup(key), default)

    def pop(self, key, *args):
        return super().pop(self._key_for_lookup(key), *args)
