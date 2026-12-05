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

import gi
gi.require_version('Adw', '1')
from gi.repository import Adw, Gio, GLib, Gtk

from setzer.helpers import a11y


def create_recent_document_row(filename, show_metadata=True):
    '''Build a recent-file row with the same actions in every surface.

    The welcome page and the document switcher both use this factory, so
    pinning and removing entries cannot drift between the two UIs. Row
    activation stays with the host list; suffix buttons consume their own
    clicks and are bound to the shared window actions.
    '''
    row = Adw.ActionRow()
    row.filename = filename
    row.set_activatable(True)

    if filename.endswith('.bib'):
        icon_name = 'document-bibtex-symbolic'
    elif filename.endswith('.typ'):
        icon_name = 'document-other-symbolic'
    else:
        icon_name = 'document-latex-symbolic'
    # Do not set a fixed pixel size: Adw.ActionRow owns the standard icon size
    # and keeps it aligned with system font/HIDPI scaling.
    row.add_prefix(Gtk.Image.new_from_icon_name(icon_name))

    info_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
    info_box.set_valign(Gtk.Align.CENTER)

    modified_image = Gtk.Image(icon_name='document-revert-symbolic')
    modified_image.set_tooltip_text(_('Changed on disk since last opened'))
    modified_image.set_visible(False)
    modified_image.add_css_class('dimmed')
    if show_metadata:
        info_box.append(modified_image)
    row._modified_image = modified_image

    info_label = Gtk.Label()
    info_label.add_css_class('dimmed')
    info_label.add_css_class('caption')
    if show_metadata:
        info_box.append(info_label)
    row._info_label = info_label

    pin_button = Gtk.Button(icon_name='view-pin-symbolic')
    pin_button.set_has_frame(False)
    pin_button.set_valign(Gtk.Align.CENTER)
    pin_button.add_css_class('flat')
    pin_button.set_action_name('win.pin-recent-document')
    pin_button.set_action_target_value(GLib.Variant.new_string(filename))
    info_box.append(pin_button)
    row._pin_button = pin_button

    remove_label = _('Remove from recent list')
    remove_button = Gtk.Button(icon_name='window-close-symbolic')
    remove_button.set_has_frame(False)
    remove_button.set_valign(Gtk.Align.CENTER)
    remove_button.add_css_class('flat')
    remove_button.set_tooltip_text(remove_label)
    a11y.label_widget(remove_button, remove_label)
    remove_button.set_action_name('win.remove-recent-document')
    remove_button.set_action_target_value(GLib.Variant.new_string(filename))
    info_box.append(remove_button)
    row._remove_button = remove_button

    row.add_suffix(info_box)

    row.set_title(os.path.basename(filename))
    row.set_subtitle(os.path.dirname(filename))
    row.set_tooltip_text(filename)
    return row


def update_recent_document_row(row, pinned):
    '''Refresh the pin state shared by all recent-document lists.'''
    pin_button = row._pin_button
    label = _('Unpin') if pinned else _('Pin')
    pin_button.set_tooltip_text(label)
    a11y.label_widget(pin_button, label)
    if pinned:
        pin_button.remove_css_class('dimmed')
        if not pin_button.has_css_class('accent'):
            pin_button.add_css_class('accent')
    else:
        pin_button.remove_css_class('accent')
        if not pin_button.has_css_class('dimmed'):
            pin_button.add_css_class('dimmed')


def update_recent_section_toggle(button, visible):
    '''Sync a recent-section collapse button with the shared preference.'''
    # pan-up / pan-down are the same indicator used by Adw.ExpanderRow and
    # Gtk.Expander; view-reveal/view-conceal are password visibility icons.
    button.set_icon_name('pan-up-symbolic' if visible else 'pan-down-symbolic')
    label = _('Collapse or expand group')
    button.set_tooltip_text(label)
    a11y.label_widget(button, label)


def _disable_status_page_internal_scrolling(status):
    '''Let the welcome page's outer scroller own all vertical scrolling.

    Adw.StatusPage's template contains an internal Gtk.ScrolledWindow. Keep
    that stock container for its layout and accessibility behavior, but stop
    it from scrolling independently and let it request the full content height.
    '''
    child = status.get_first_child()
    while child is not None:
        if isinstance(child, Gtk.ScrolledWindow):
            child.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.NEVER)
            child.set_propagate_natural_height(True)
            return
        child = child.get_next_sibling()


def _create_pill_button(icon_name, label):
    '''Create a standard Adwaita pill button with shrinkable content.'''
    content = Adw.ButtonContent()
    content.set_icon_name(icon_name)
    content.set_label(label)
    content.set_can_shrink(True)

    button = Gtk.Button()
    button.set_child(content)
    button.set_hexpand(True)
    button.set_tooltip_text(label)
    button.add_css_class('pill')
    return button


def WelcomeScreenView():
    '''Welcome screen shown when no document is open.

    Built as a scrollable column so it works on small windows:
      - an Adw.StatusPage (icon + title)
      - a width-limited (Adw.Clamp) region with:
          * Open / New LaTeX pill buttons and an overflow menu
          * a recent-documents list (Adw.ActionRow per file)

    Adw.StatusPage is final and cannot be subclassed, so the function
    returns a Gtk.ScrolledWindow. The dynamic widgets the presenter needs
    to drive (recent list, toggle, empty-state label) are attached as
    Python attributes on the returned widget for easy access.

    All _() calls happen inside this function body, never at import time,
    because gettext is installed only after application activation.
    '''
    scrolled = Gtk.ScrolledWindow()
    scrolled.set_vexpand(True)
    scrolled.set_hexpand(True)
    # The page itself is the only scrolling surface. Never allow a horizontal
    # scrollbar; wrapped labels and the narrow-window action layout must fit.
    scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
    # 不启用 propagate_natural_height：让 ScrolledWindow 自身按视口高度工作，
    # 内容超出时产生内部滚动条。若启用自然高度传播，窗口变矮时整页会被
    # 压扁、顶部 StatusPage 被裁切且无法滚回。

    column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
    # 四向页面级外边距由 .welcome-content CSS class 统一提供
    # （引用 --setzer-spacing-xl 变量），替代原 4 次 set_margin_*(24) 硬编码。
    # spacing=18 对应 --setzer-spacing-lg（Gtk.Box.spacing 无法用 CSS 设置）。
    column.add_css_class('welcome-content')
    # 注意：此处不再设 valign=CENTER。窗口高度足够时内容自然贴顶排布；
    # 窗口变矮时 ScrolledWindow 内部滚动，整页可从顶部完整滚回，
    # 避免居中把顶部 StatusPage 挤出视口导致裁切且滚动失效。
    scrolled.set_child(column)

    # --- top: status page (icon + title) ---
    status = Adw.StatusPage()
    status.set_icon_name('org.cvfosammmm.NeoSetzer-symbolic')
    status.set_title(_('Write beautiful documents with ease'))
    status.set_vexpand(False)
    _disable_status_page_internal_scrolling(status)
    # 只保留高度兜底，保证窗口很矮时 StatusPage 优先保住自身（图标+标题），
    # 整页交给外层 ScrolledWindow 滚动，而非被压扁。不要请求 360px 最小宽度：
    # 它会与页面外边距一起在窄窗中撑出横向滚动；标题可换行。
    status.set_size_request(-1, 320)
    column.append(status)

    # --- width-limited content ---
    # 520：让操作行与最近文档列表保持舒适的阅读宽度，是欢迎页的内容宽度
    # 锚点（docs/ui-guidelines.md §5.2），不走 NARROW/默认档。
    # threshold 保持官方默认 400，不手设。
    clamp = Adw.Clamp()
    clamp.set_maximum_size(520)
    column.append(clamp)

    content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)

    # Primary actions stay in one row: two pill buttons share the available
    # width, while the circular overflow menu keeps its natural width.
    actions_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
    actions_box.set_hexpand(True)

    primary_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
    primary_box.set_homogeneous(True)
    primary_box.set_hexpand(True)
    actions_box.append(primary_box)

    open_label = _('Open a document')
    open_button = _create_pill_button('document-open-symbolic', open_label)
    open_button.set_action_name('win.open-document-dialog')
    primary_box.append(open_button)

    new_latex_label = _('New LaTeX document')
    new_latex_button = _create_pill_button('document-new-symbolic', new_latex_label)
    new_latex_button.set_action_name('win.new-latex-document')
    primary_box.append(new_latex_button)

    more_label = _('More options')
    more_button = Gtk.MenuButton()
    more_button.set_icon_name('view-more-symbolic')
    more_button.set_tooltip_text(more_label)
    a11y.label_widget(more_button, more_label)
    more_button.add_css_class('circular')
    more_button.set_valign(Gtk.Align.CENTER)
    # An explicit icon already identifies this as an overflow menu; GTK only
    # adds the separate dropdown arrow when always-show-arrow is enabled.
    more_button.set_always_show_arrow(False)

    more_menu = Gio.Menu()
    more_menu.append(_('New Typst Document'), 'win.new-typst-document')
    more_menu.append(_('New BibTeX File'), 'win.new-bibtex-document')
    more_menu.append(_('Use a Template…'), 'win.new-from-document-wizard')
    more_menu.append(_('Create Example Project…'), 'win.create-example-project')
    more_button.set_menu_model(more_menu)
    actions_box.append(more_button)
    content.append(actions_box)

    # recent documents heading + clear-all button
    recent_header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
    recent_header.set_spacing(12)

    recent_heading = Gtk.Label(label=_('Recent documents'))
    recent_heading.set_halign(Gtk.Align.START)
    recent_heading.add_css_class('title-4')
    recent_heading.set_hexpand(True)
    recent_header.append(recent_heading)

    recent_clear_button = Gtk.Button(label=_('Clear All'))
    recent_clear_button.set_valign(Gtk.Align.CENTER)
    recent_clear_button.add_css_class('destructive-action')
    recent_clear_button.set_action_name('win.clear-recent-documents')
    recent_header.append(recent_clear_button)

    # 区块显隐开关：常驻标题行右侧。标题行不随列表一起隐藏，否则用户关掉
    # 之后就再也点不回来（另一个入口只在偏好里，欢迎页上找不到）。
    # 图标/文案/无障碍名称由 presenter 按当前态填（见 _update_recent_toggle_look）。
    recent_toggle_button = Gtk.Button()
    recent_toggle_button.set_valign(Gtk.Align.CENTER)
    recent_toggle_button.add_css_class('flat')
    # 初始图标只是占位：presenter 一构造就会按偏好覆盖成对应箭头，避免标题行
    # 在首次布局时闪一下空白按钮。
    recent_toggle_button.set_icon_name('pan-up-symbolic')
    recent_toggle_button.set_action_name('win.toggle-recent-documents')
    recent_header.append(recent_toggle_button)

    content.append(recent_header)

    recent_listbox = Gtk.ListBox()
    recent_listbox.add_css_class('boxed-list')
    recent_listbox.set_selection_mode(Gtk.SelectionMode.NONE)
    content.append(recent_listbox)

    # shown only when there are no recent documents
    empty_state = Adw.StatusPage()
    empty_state.set_icon_name('document-open-recent-symbolic')
    empty_state.set_title(_('No recent documents'))
    empty_state.set_description(_('Documents you open will appear here for quick access.'))
    empty_state.set_vexpand(False)
    _disable_status_page_internal_scrolling(empty_state)
    empty_state.set_size_request(-1, 300)
    empty_state.set_visible(False)
    content.append(empty_state)

    clamp.set_child(content)

    # expose dynamic widgets to the presenter
    scrolled.recent_listbox = recent_listbox
    scrolled.recent_clear_button = recent_clear_button
    scrolled.recent_toggle_button = recent_toggle_button
    scrolled.empty_state = empty_state
    scrolled.open_button = open_button
    scrolled.new_latex_button = new_latex_button
    scrolled.more_button = more_button

    return scrolled
