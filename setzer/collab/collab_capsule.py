#!/usr/bin/env python3
# coding: utf-8
# Copyright (C) 2026-present Sam-Fic
#
# SPDX-License-Identifier: GPL-3.0-or-later

'''共享期间挂在源码编辑区右上角的协作者悬浮胶囊。

- 胶囊头像直接用 Adw.Avatar（颜色/渐变/首字母与共享对话框成员列表一致）；
  远端光标层在 cursors.py 里按同一名字取 Adw 渐变上端浅亮色标，保持同色系。
- 聚合口径与 TeXWerk WebUI 一致：按稳定 device id 一人一个（无 device 时回退
  awareness clientId），不再按 name|color 合并——同名协作者配色也相同，按
  name|color 会把两个人折叠成一个；同一浏览器多标签共享 device 仍只算一人。
  点击时实时重查最新 session.peers 选最近活动的会话，对齐 WebUI followPeer/revealPosition：
  切文件聚焦、视口垂直居中、整行闪烁，不移动本地光标。
'''

import os

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gtk

from setzer.app.ui_zoom import UIZoomManager
from setzer.helpers import a11y, toast

AGENT_ICON_NAME = 'preferences-system-symbolic'
MAX_VISIBLE_AVATARS = 5
# 头像圆直径与 34×34 可点击按钮尺寸一致（头像铺满按钮，不再比按钮小一圈）。
AVATAR_SIZE = 34


def person_key(name, color):
    return '%s|%s' % (name or 'Anonymous', color or '#3584e4')


def _peer_person_key(peer):
    device = peer.get('device')
    if isinstance(device, str) and device.strip():
        return 'dev:' + device.strip()
    client_id = peer.get('clientId')
    if client_id is not None:
        return 'client:' + str(client_id)
    # 兼容无 clientId 的合成数据；真实 sidecar peer 必带 clientId/device。
    return person_key(peer.get('name'), peer.get('color'))


def peer_is_agent(peer):
    return bool(peer.get('agent')) or str(peer.get('name') or '').endswith(' · agent')


def _peer_last_updated(peer):
    value = peer.get('lastUpdated')
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    return 0.0


def choose_active_session(peers_of_person):
    '''同一人多标签时取有打开文件且 lastUpdated 最大的会话（对齐 WebUI）。'''
    candidates = [p for p in peers_of_person
                  if isinstance(p, dict) and isinstance(p.get('file'), str) and p.get('file')]
    if not candidates:
        return None
    candidates.sort(key=lambda p: -_peer_last_updated(p))
    return candidates[0]


def _person_groups(session):
    # session.peers 由 sidecar 按 clientId !== doc.clientID 严格排除了本端 awareness。
    # 分组键用 device（无则 clientId），不按 name|color：同名同色不同设备的人是
    # 不同协作者，各出一个头像；同一人的多标签共享 device，聚合成一个头像。
    groups = {}
    peers = getattr(session, 'peers', None) or [] if session is not None else []
    for peer in peers:
        if isinstance(peer, dict):
            groups.setdefault(_peer_person_key(peer), []).append(peer)
    return groups


def build_capsule_people(session, max_avatars=MAX_VISIBLE_AVATARS):
    '''聚合胶囊要展示的其他协作者（session.peers 已不含本端 clientId），附头像与溢出信息。'''
    people = []
    for key, items in _person_groups(session).items():
        active = choose_active_session(items)
        rep = active or items[0]
        name = rep.get('name') or 'Anonymous'
        files = []
        for p in items:
            f = p.get('file')
            if isinstance(f, str) and f and f not in files:
                files.append(f)
        tooltip = name if not files else name + ' — ' + ', '.join(files)
        people.append({
            'key': key,
            'name': name,
            'agent': peer_is_agent(rep),
            'active_client_id': active.get('clientId') if active else None,
            'files': files,
            'tooltip': tooltip,
        })
    people.sort(key=lambda p: (p['name'].casefold(), p['name']))
    limit = max(0, int(max_avatars))
    visible = people[:limit]
    overflow_names = [p['name'] for p in people[limit:]]
    return {
        'people': people,
        'visible': visible,
        'overflow_count': len(overflow_names),
        'overflow_names': overflow_names,
    }


def find_active_peer_for_person(session, target_key):
    '''点击瞬间从 session.peers 实时重查该人的 active 会话（不用按钮构建时的旧位置）。'''
    if session is None or not target_key:
        return None
    peers = getattr(session, 'peers', None) or []
    matched = [p for p in peers if isinstance(p, dict) and _peer_person_key(p) == target_key]
    return choose_active_session(matched)


def resolve_peer_abs_path(root_dir, rel_file):
    '''把协作者文件相对路径解析为 root_dir 内的绝对路径；越界/绝对路径返回 None。'''
    if not root_dir or not isinstance(rel_file, str) or not rel_file:
        return None
    if rel_file.startswith('/') or (len(rel_file) >= 2 and rel_file[1] == ':'):
        return None
    root_real = os.path.realpath(root_dir)
    abs_path = os.path.realpath(os.path.join(root_real, rel_file))
    try:
        inside = os.path.commonpath([abs_path, root_real]) == root_real
    except ValueError:
        inside = False
    if not inside or abs_path == root_real:
        return None
    return abs_path


def is_path_in_root(filename, root_dir):
    if not filename or not root_dir:
        return False
    real_f = os.path.realpath(filename)
    real_r = os.path.realpath(root_dir)
    try:
        return os.path.commonpath([real_f, real_r]) == real_r
    except ValueError:
        return False


def compute_capsule_margin_top(sticky_scroll, base_px, gap_px):
    '''胶囊上外边距：自动避让 Sticky Scroll 当前高度，无吸顶标题时贴基础边距。'''
    if sticky_scroll is None or not getattr(sticky_scroll, 'visible', False):
        return int(base_px)
    height = getattr(sticky_scroll, '_requested_height', 0)
    if not isinstance(height, int) or height <= 0:
        da = getattr(sticky_scroll, 'drawing_area', None)
        height = da.get_height() if da is not None else 0
    return int(height) + int(gap_px) if height and height > 0 else int(base_px)


def jump_to_peer(workspace, session, target_key):
    '''对齐 TeXWerk WebUI followPeer：打开对方文件、聚焦、居中滚动、行闪烁，不动本地光标。'''
    if workspace is None or session is None or getattr(session, 'state', None) != 'active':
        return False
    peer = find_active_peer_for_person(session, target_key)
    if not peer or not peer.get('file'):
        return False
    rel = peer['file']
    root_dir = getattr(session, 'root_dir', None)
    peer_pid = peer.get('_project_id')
    if peer_pid and peer_pid != getattr(session, 'project_id', None):
        for pid, path in (getattr(session, 'shared_projects', None) or []):
            if pid == peer_pid and path:
                root_dir = path
                break
    abs_path = resolve_peer_abs_path(root_dir, rel)
    if abs_path is None or not os.path.isfile(abs_path):
        toast.show(_('File not found: {path}').format(path=rel), timeout=4)
        return False
    doc = workspace.open_document_by_filename(abs_path)
    buf = getattr(doc, 'source_buffer', None) if doc is not None else None
    view = getattr(doc, 'source_view', None) if doc is not None else None
    if buf is None or view is None:
        return False
    view.grab_focus()

    head = peer.get('head')
    if head is None:
        return True
    try:
        off = max(0, min(int(head), buf.get_char_count()))
    except (TypeError, ValueError):
        return True
    it = buf.get_iter_at_offset(off)
    line = it.get_line()
    unfold = getattr(doc, 'unfold_for_reveal', None)
    if callable(unfold):
        unfold(line, line)

    doc_view = getattr(doc, 'view', None)
    sw = getattr(doc_view, 'scrolled_window', None)
    if sw is not None and hasattr(sw, 'set_kinetic_scrolling'):
        sw.set_kinetic_scrolling(False)
    try:
        # 落点居中统一走 scroll_to_mark 对齐路径（xalign/y-align 0.5），
        # 而不是 scroll_to_iter(0,0)——后者把落点顶到视口左上角。
        if hasattr(doc, 'scroll_range_to_center_by_mark'):
            doc.scroll_range_to_center_by_mark(it, it)
        else:
            view.scroll_to_iter(it, 0.0, True, 0.5, 0.5)
    finally:
        if sw is not None and hasattr(sw, 'set_kinetic_scrolling'):
            sw.set_kinetic_scrolling(True)

    found, start_it = buf.get_iter_at_line(line)
    if not found:
        return True
    start_it = start_it.copy()
    end_it = buf.get_end_iter()
    if line + 1 < buf.get_line_count():
        next_found, next_it = buf.get_iter_at_line(line + 1)
        if next_found:
            end_it = next_it.copy()
    if end_it.get_offset() <= start_it.get_offset() and start_it.get_offset() > 0:
        start_it.backward_char()
    if end_it.get_offset() > start_it.get_offset():
        highlight = getattr(doc, 'highlight_section', None)
        if callable(highlight):
            highlight(start_it, end_it)
    return True


class CollabPresenceCapsule(Gtk.Box):
    '''右上角协作者胶囊：头像按钮列表 + 可选分隔线 + Open Comments & Chat 图标按钮。'''

    def __init__(self, on_person_clicked=None):
        # 所有按钮统一 6px 间距（sm 档，同预览缩放/查找胶囊），不插分隔线：
        # 有分隔线时 6px 间距会分布在分隔线两侧变成 6+1+6=13px，而头像之间只有 0/6px，
        # 导致 chat 与头像间距翻倍。去掉分隔线后头像之间、头像与 chat 之间完全等距。
        # 无头像时 avatars_box 隐藏（GTK Box 不给隐藏子件分配 spacing），仅聊天按钮仍为标准正圆。
        super().__init__(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self._on_person_clicked = on_person_clicked
        self._people_sig = None
        self._last_session = None

        self.add_css_class('collab-presence-capsule')
        self.set_halign(Gtk.Align.END)
        self.set_valign(Gtk.Align.START)
        self.set_hexpand(False)
        self.set_vexpand(False)
        self.set_overflow(Gtk.Overflow.VISIBLE)
        self.set_visible(False)

        self.avatars_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.avatars_box.set_valign(Gtk.Align.CENTER)
        self.avatars_box.set_visible(False)

        # Open Comments & Chat 按钮与角标原样搬自共享对话框 HeaderBar：
        # 纯图标原生按钮保持默认方形，角标叠在右上角且不参与测量。
        self.discuss_button = Gtk.Button(icon_name='chat-message-new-symbolic')
        self.discuss_button.add_css_class('collab-capsule-chat-button')
        self.discuss_button.set_valign(Gtk.Align.CENTER)
        self.discuss_button.set_tooltip_text(_('Open Comments & Chat'))
        a11y.label_widget(self.discuss_button, _('Open Comments & Chat'))

        self.discuss_wrap = Gtk.Overlay()
        self.discuss_wrap.set_valign(Gtk.Align.CENTER)
        self.discuss_wrap.set_overflow(Gtk.Overflow.VISIBLE)
        self.discuss_wrap.set_child(self.discuss_button)

        self.discuss_badge = Gtk.Label()
        self.discuss_badge.add_css_class('collab-notify-badge')
        # 小号加粗用 libadwaita 标准样式类（§3.1），尺寸由 CSS min-width/min-height 承担。
        self.discuss_badge.add_css_class('caption-heading')
        self.discuss_badge.set_halign(Gtk.Align.END)
        self.discuss_badge.set_valign(Gtk.Align.START)
        self.discuss_badge.set_can_target(False)
        self.discuss_badge.set_visible(False)
        self.discuss_wrap.add_overlay(self.discuss_badge)
        self.discuss_wrap.set_measure_overlay(self.discuss_badge, False)

        self.append(self.avatars_box)
        self.append(self.discuss_wrap)
        self.apply_metrics()

    def apply_metrics(self):
        scale = UIZoomManager.scale_px
        # 6px：--setzer-spacing-sm，工具栏按钮间距档（同预览缩放/查找胶囊）。
        # 头像组内部与外部根盒取同一个值，保证「头像之间」与「头像与 chat 之间」严格等距。
        self.set_spacing(scale(6))
        self.avatars_box.set_spacing(scale(6))
        # 18px：--setzer-spacing-lg，与预览缩放/页码胶囊 ZOOM_CONTROLS_RIGHT_MARGIN
        # 一致，同时避让编辑器右侧滚动条。
        self.set_margin_end(scale(18))
        # UI 缩放改变时强制按新头像像素尺寸重建一次。
        self._people_sig = None
        if self._last_session is not None:
            self.refresh_people(self._last_session)

    def _build_avatar_widget(self, person):
        size = UIZoomManager.scale_px(AVATAR_SIZE)
        name = person['name'] if isinstance(person['name'], str) and person['name'] else 'Anonymous'
        if person['agent']:
            avatar = Adw.Avatar.new(size, name, False)
            avatar.set_icon_name(AGENT_ICON_NAME)
        else:
            avatar = Adw.Avatar.new(size, name, True)
        avatar.set_can_target(False)
        avatar.set_halign(Gtk.Align.CENTER)
        avatar.set_valign(Gtk.Align.CENTER)

        # 头像与按钮同为 34px 后不透明头像会盖住按钮底色，hover/active 灰化反馈
        # 改由叠在头像上方的圆形半透明遮罩承担；遮罩不接收点击（can_target=False），
        # 不影响按钮尺寸测量（set_measure_overlay False）。
        wrap = Gtk.Overlay()
        wrap.set_child(avatar)
        veil = Gtk.Box()
        veil.add_css_class('collab-avatar-hover-veil')
        veil.set_can_target(False)
        veil.set_halign(Gtk.Align.FILL)
        veil.set_valign(Gtk.Align.FILL)
        wrap.add_overlay(veil)
        wrap.set_measure_overlay(veil, False)
        return wrap

    def refresh_people(self, session):
        self._last_session = session
        data = build_capsule_people(session)
        avatar_size = UIZoomManager.scale_px(AVATAR_SIZE)
        sig = (
            tuple((p['key'], p['agent'], p['tooltip']) for p in data['visible']),
            data['overflow_count'],
            tuple(data['overflow_names']),
            avatar_size,
        )
        # 无头像时连同 avatars_box 一起隐藏，确保「仅聊天按钮」时胶囊只包裹
        # 单颗 34px 圆钮，呈标准正圆（不受空子容器或额外间距影响）。
        has_group = bool(data['visible']) or data['overflow_count'] > 0
        self.avatars_box.set_visible(has_group)
        if sig == self._people_sig:
            return
        self._people_sig = sig

        child = self.avatars_box.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            self.avatars_box.remove(child)
            child = nxt

        for person in data['visible']:
            btn = Gtk.Button()
            btn.add_css_class('collab-avatar-button')
            btn.set_valign(Gtk.Align.CENTER)
            btn.set_halign(Gtk.Align.CENTER)
            btn.set_focus_on_click(False)
            btn.set_child(self._build_avatar_widget(person))
            btn.set_tooltip_text(person['tooltip'])
            a11y.label_widget(btn, person['tooltip'])
            key = person['key']
            btn.connect('clicked', self._on_avatar_button_clicked, key)
            self.avatars_box.append(btn)

        if data['overflow_count'] > 0:
            label = Gtk.Label(label='+%d' % data['overflow_count'])
            label.add_css_class('caption')
            label.add_css_class('numeric')
            label.add_css_class('dimmed')  # 次要计数文字统一用 .dimmed（§3.2）
            label.add_css_class('collab-overflow-label')
            label.set_valign(Gtk.Align.CENTER)
            names_text = ', '.join(data['overflow_names'])
            label.set_tooltip_text(names_text)
            label.set_can_target(True)
            self.avatars_box.append(label)

    def update_sticky_margin(self, sticky_scroll):
        # 基础顶距 12px（--setzer-spacing-md，与预览 ZOOM_CONTROLS_MARGIN 一致）；
        # 吸顶标题条可见时再下移 6px 间距（--setzer-spacing-sm）。
        value = compute_capsule_margin_top(
            sticky_scroll, UIZoomManager.scale_px(12), UIZoomManager.scale_px(6))
        if value != self.get_margin_top():
            self.set_margin_top(value)

    def _on_avatar_button_clicked(self, button, key):
        if callable(self._on_person_clicked):
            self._on_person_clicked(key)
