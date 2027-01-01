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
from gi.repository import Adw, Gdk, Gio, GLib, Gtk

from setzer.app.ui_zoom import UIZoomManager
from setzer.helpers.clamp import create_scaled_clamp

from setzer.helpers import a11y
from setzer.helpers.ellipsize import ellipsize_row, ellipsize_row_title
from setzer.helpers import path as path_helpers
from setzer.widgets.search_highlight import escape_markup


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

    info_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=UIZoomManager.scale_px(6))
    info_box.set_valign(Gtk.Align.CENTER)

    modified_image = Gtk.Image(icon_name='document-revert-symbolic')
    modified_tooltip = _('Changed on Disk Since Last Opened')
    modified_image.set_tooltip_text(modified_tooltip)
    a11y.label_widget(modified_image, modified_tooltip)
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

    remove_label = _('Remove From Recent List')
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

    # title/subtitle 按 Pango markup 解析（gtk-pitfalls §4.8）：路径里的
    # `&` / `<` / `>` 必须转义，否则整行文本被丢弃。
    row.set_title(escape_markup(os.path.basename(filename)))
    row.set_subtitle(escape_markup(path_helpers.collapse_home(
        os.path.dirname(filename))))
    # 文件名与目录都保留头尾（扩展名、路径末端可见）；tooltip 同样缩写。
    ellipsize_row(row)
    row.set_tooltip_text(path_helpers.collapse_home(filename))
    return row


def create_recovery_row(entry):
    '''崩溃恢复列表行：文件名 + 备份时间。

    与对话框里的列表保持同一形态：文件名过长时单行中间省略，完整名称见
    tooltip。
    '''
    row = Adw.ActionRow()
    row.set_title(entry.displayname)
    row.set_subtitle(entry.time_str)
    ellipsize_row_title(row)
    row.set_tooltip_text(path_helpers.collapse_home(entry.displayname))
    row.set_activatable(False)
    return row


def recent_document_pin_label(pinned):
    '''Return the shared Pin / Unpin label for recent-document surfaces.'''
    return _('Unpin') if pinned else _('Pin')


def update_recent_document_row(row, pinned):
    '''Refresh the pin state shared by all recent-document lists.'''
    pin_button = row._pin_button
    label = recent_document_pin_label(pinned)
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


def create_recent_document_menu(filename, pinned, folder_exists):
    '''Build the recent-document context menu with filename action targets.'''
    def make_item(label, action_name):
        item = Gio.MenuItem.new(label, action_name)
        item.set_action_and_target_value(
            action_name, GLib.Variant('s', filename))
        return item

    menu = Gio.Menu()

    open_section = Gio.Menu()
    open_section.append_item(make_item(_('Open'), 'win.open-recent-document'))
    if folder_exists:
        open_section.append_item(make_item(
            _('Open Containing Folder'), 'win.open-recent-document-folder'))
        open_section.append_item(make_item(
            _('Open Terminal'), 'win.open-recent-document-terminal'))
    menu.append_section(None, open_section)

    path_section = Gio.Menu()
    path_section.append_item(make_item(
        _('Copy Path'), 'win.copy-recent-document-path'))
    menu.append_section(None, path_section)

    pin_section = Gio.Menu()
    pin_section.append_item(make_item(
        recent_document_pin_label(pinned), 'win.pin-recent-document'))
    menu.append_section(None, pin_section)

    remove_section = Gio.Menu()
    remove_section.append_item(make_item(
        _('Remove From Recent List'), 'win.remove-recent-document'))
    menu.append_section(None, remove_section)

    return menu


def attach_recent_row_context_menu(row, on_context_menu):
    gesture = Gtk.GestureClick()
    gesture.set_button(Gdk.BUTTON_SECONDARY)
    gesture.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)

    def on_pressed(gesture, n_press, x, y):
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        if n_press != 1:
            return
        on_context_menu(row, int(x), int(y))
        gesture.reset()

    gesture.connect('pressed', on_pressed)
    row.add_controller(gesture)
    return gesture


def show_recent_document_context_menu(row, menu_model, x, y):
    popover = Gtk.PopoverMenu()
    popover.set_has_arrow(False)
    popover.set_size_request(UIZoomManager.scale_px(288), -1)
    popover.set_halign(Gtk.Align.START)
    popover.set_menu_model(menu_model)
    rect = Gdk.Rectangle()
    rect.x = int(x)
    rect.y = int(y)
    rect.width = 1
    rect.height = 1
    popover.set_pointing_to(rect)
    popover.set_parent(row)
    popover.connect('map', lambda p: p.grab_focus())
    popover.connect('closed', lambda p: GLib.idle_add(
        _unparent_recent_context_menu, p))
    popover.popup()
    return popover


def _unparent_recent_context_menu(popover):
    if popover.get_parent() is not None:
        popover.unparent()
    return False


def update_recent_section_toggle(button, visible):
    '''Sync a recent-section collapse button with the shared preference.'''
    # pan-up / pan-down are the same indicator used by Adw.ExpanderRow and
    # Gtk.Expander; view-reveal/view-conceal are password visibility icons.
    button.set_icon_name('pan-up-symbolic' if visible else 'pan-down-symbolic')
    # Expanded = list is showing, so the arrow gets a normal button frame;
    # collapsed = flat, so the header stays quiet.
    if visible:
        button.remove_css_class('flat')
    else:
        button.add_css_class('flat')
    label = _('Collapse or Expand Recent Documents')
    button.set_tooltip_text(label)
    a11y.label_widget(button, label)
    # EXPANDED 属于 Gtk.AccessibleState（不是 Property），且是 tristate：
    # 必须传 int（1/0），传 bool 会触发 GTK 断言失败并刷警告。
    expanded_state = getattr(Gtk.AccessibleState, 'EXPANDED', None)
    a11y.update_state(button, expanded_state, 1 if visible else 0)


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


def _create_pill_button(label, accessible_label=None):
    '''Create a text-only Adwaita pill button for the welcome actions.'''
    # HIG: outside header bars, ordinary buttons contain either an icon or a
    # label, not both. The visible label already identifies these actions.
    button = Gtk.Button(label=label)
    button.set_hexpand(True)
    # 可见文案保持短小以免被胶囊宽度挤成省略号；完整含义交给
    # tooltip 与无障碍名称。
    if accessible_label is None:
        button.set_tooltip_text(label)
    else:
        button.set_tooltip_text(accessible_label)
        a11y.label_widget(button, accessible_label)
    button.add_css_class('pill')
    return button


def update_welcome_centering(scrolled):
    '''Center the column against the full window, headerbar included.

    Both spacers expand, so whenever the content fits the viewport the extra
    height splits evenly and the page stays visually centered regardless of
    how many recent documents are listed. When the content overflows, the top
    spacer collapses to zero and scrolling starts from the top of the page.
    '''
    # Mirror the scrolled window's top inset (headerbar height) at the bottom,
    # so the two expandable spacers leave equal gaps above and below.
    scrolled.center_bottom_spacer.set_size_request(
        -1, scrolled.get_margin_top())


def WelcomeScreenView():
    '''Welcome screen shown when no document is open.

    Built as a scrollable column so it works on small windows:
      - an Adw.StatusPage (icon + title)
      - a width-limited (Adw.Clamp) region with:
          * Open / New LaTeX pill buttons and an overflow menu
          * a recent-documents list (Adw.ActionRow per file)
          * a compact icon + caption hint while that list is empty

    Adw.StatusPage is final and cannot be subclassed, so the function
    returns a Gtk.ScrolledWindow. The dynamic widgets the presenter needs
    to drive (recent list, empty hint, clear button, toggle) are attached as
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

    # 视口内：上下 spacer 都 expand，底部 spacer 同时以标题栏高度作为基线。
    # 内容放得下时两者均分剩余高度，页面相对整个窗口（含标题栏）上下等距；
    # 内容超出视口时顶部 spacer 收到 0，底部停在基线，滚动仍从顶部开始——
    # 不能直接把 column 的 valign 设成 CENTER 挂在 ScrolledWindow 上，那样
    # 内容超高时顶部会被挤出视口且无法滚回。
    outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
    outer.set_vexpand(True)
    scrolled.set_child(outer)

    center_top_spacer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
    center_top_spacer.set_vexpand(True)
    outer.append(center_top_spacer)

    column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=UIZoomManager.scale_px(18))
    # 撑满视口宽度，Clamp 才能在页面里居中；高度保持自然，交给上下 spacer。
    column.set_hexpand(True)
    # 四向页面级外边距由 .welcome-content CSS class 统一提供
    # （引用 --setzer-spacing-xl 变量），替代原 4 次 set_margin_*(24) 硬编码。
    # spacing=18 对应 --setzer-spacing-lg（Gtk.Box.spacing 无法用 CSS 设置）。
    column.add_css_class('welcome-content')
    outer.append(column)

    center_bottom_spacer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
    center_bottom_spacer.set_vexpand(True)
    outer.append(center_bottom_spacer)

    # --- top: status page (icon + title) ---
    status = Adw.StatusPage()
    status.set_icon_name('io.github.sam_fic.NeoSetzer-symbolic')
    status.set_title(_('Write Beautiful Documents With Ease'))
    status.set_vexpand(False)
    _disable_status_page_internal_scrolling(status)
    # 不设固定高度：图标 + 标题的自然高度就是下限，窗口变矮时整页交给外层
    # ScrolledWindow 滚动。原来的 320px 固定高度会在标题下方留出一段空白，
    # 把 hero 和操作行推得太远（底距处理见 style_gtk.css 的 .welcome-content）。
    # 也不要请求 360px 最小宽度：它会与页面外边距一起在窄窗中撑出横向滚动；
    # 标题可换行。
    column.append(status)

    # --- width-limited content ---
    # 520：让操作行与最近文档列表保持舒适的阅读宽度，是欢迎页的内容宽度
    # 锚点（docs/ui-guidelines.md §5.2），不走 NARROW/默认档。
    # threshold 保持官方默认 400，不手设。
    clamp = create_scaled_clamp(520)
    column.append(clamp)

    content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=UIZoomManager.scale_px(12))

    # Primary actions stay in one row: two pill buttons share the available
    # width, while the circular overflow menu keeps its natural width.
    actions_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=UIZoomManager.scale_px(12))
    actions_box.set_hexpand(True)

    primary_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=UIZoomManager.scale_px(12))
    primary_box.set_homogeneous(True)
    primary_box.set_hexpand(True)
    actions_box.append(primary_box)

    open_button = _create_pill_button(_('Open'), _('Open a Document'))
    open_button.set_action_name('win.open-document-dialog')
    primary_box.append(open_button)

    new_latex_button = _create_pill_button(_('New LaTeX'), _('New LaTeX Document'))
    new_latex_button.set_action_name('win.new-latex-document')
    primary_box.append(new_latex_button)

    more_label = _('More Options')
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
    more_menu.append(_('Open a Folder…'), 'win.open-folder-dialog')
    more_menu.append(_('New Typst Document'), 'win.new-typst-document')
    more_menu.append(_('New BibTeX File'), 'win.new-bibtex-document')
    more_menu.append(_('New Document From Template…'), 'win.new-from-file-template')
    more_menu.append(_('Document Wizard…'), 'win.new-from-document-wizard')
    more_menu.append(_('Create Example Project…'), 'win.create-example-project')
    more_button.set_menu_model(more_menu)
    actions_box.append(more_button)
    content.append(actions_box)

    # --- crash recovery block ---
    # 待处理的崩溃副本：整块只在有残留时出现（启动崩溃恢复挂出的入口）。
    # 列表给出文件名与时间，「Review…」打开决策对话框——入口本身不做决定。
    recovery_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=UIZoomManager.scale_px(12))
    recovery_box.set_visible(False)

    recovery_header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
    recovery_header.set_spacing(UIZoomManager.scale_px(12))

    recovery_heading = Gtk.Label(label=_('Crash Recovery'))
    recovery_heading.set_halign(Gtk.Align.START)
    recovery_heading.add_css_class('title-4')
    recovery_heading.set_hexpand(True)
    recovery_header.append(recovery_heading)

    review_button = Gtk.Button(label=_('Review…'))
    review_button.set_valign(Gtk.Align.CENTER)
    review_button.set_action_name('win.recover-unsaved-documents')
    recovery_header.append(review_button)

    recovery_listbox = Gtk.ListBox()
    recovery_listbox.add_css_class('boxed-list')
    recovery_listbox.set_selection_mode(Gtk.SelectionMode.NONE)

    recovery_box.append(recovery_header)
    recovery_box.append(recovery_listbox)
    content.append(recovery_box)

    # recent documents heading + clear-all button
    recent_header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
    recent_header.set_spacing(UIZoomManager.scale_px(12))

    recent_heading = Gtk.Label(label=_('Recent Documents'))
    recent_heading.set_halign(Gtk.Align.START)
    recent_heading.add_css_class('title-4')
    recent_heading.set_hexpand(True)
    recent_header.append(recent_heading)

    recent_clear_button = Gtk.Button(label=_('Clear All'))
    recent_clear_button.set_valign(Gtk.Align.CENTER)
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

    # 没有最近文档时的提示：小尺寸时钟图标 + 一句说明。不用 Adw.StatusPage：
    # 它自带大号占位图形，在这个区块里会盖过标题、挤远操作区，也会与「最近
    # 文档」标题重复（docs/ui-guidelines.md §3.3 空状态占位图形取 64）。
    empty_state = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=UIZoomManager.scale_px(6))
    empty_state.set_halign(Gtk.Align.CENTER)
    empty_state.set_margin_top(UIZoomManager.scale_px(18))
    empty_state.set_margin_bottom(UIZoomManager.scale_px(18))
    empty_state.set_visible(False)

    empty_icon = Gtk.Image.new_from_icon_name('document-open-recent-symbolic')
    # 64px 由 style_gtk.css 的 .welcome-empty-icon 提供，随 UI 缩放镜像放大；
    # 不要在 Python 里 set_pixel_size 写死（会绕过缩放）。
    empty_icon.add_css_class('welcome-empty-icon')
    empty_icon.add_css_class('dimmed')
    empty_state.append(empty_icon)

    empty_label = Gtk.Label(
        label=_('Documents you open will appear here for quick access'))
    empty_label.add_css_class('dimmed')
    empty_label.set_wrap(True)
    empty_label.set_justify(Gtk.Justification.CENTER)
    empty_state.append(empty_label)

    content.append(empty_state)

    clamp.set_child(content)

    # expose dynamic widgets to the presenter
    scrolled.recovery_box = recovery_box
    scrolled.recovery_listbox = recovery_listbox
    scrolled.review_button = review_button
    scrolled.recent_listbox = recent_listbox
    scrolled.recent_clear_button = recent_clear_button
    scrolled.recent_toggle_button = recent_toggle_button
    scrolled.center_top_spacer = center_top_spacer
    scrolled.center_bottom_spacer = center_bottom_spacer
    scrolled.empty_state = empty_state
    scrolled.open_button = open_button
    scrolled.new_latex_button = new_latex_button
    scrolled.more_button = more_button

    # 标题栏高度（= scrolled 的 margin-top）会随字体/DPI/全屏变化，居中时
    # 需要同步更新底部的镜像基线。
    def _resync_centering(widget, pspec):
        update_welcome_centering(widget)

    scrolled.connect('notify::margin-top', _resync_centering)

    return scrolled
