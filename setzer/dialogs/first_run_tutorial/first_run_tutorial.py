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

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Gtk, Adw, GLib, Gdk

from setzer.app.ui_zoom import UIZoomManager
from setzer.helpers.clamp import scale_dialog_clamps_on_map

from setzer.app.service_locator import ServiceLocator
from setzer.example_project.opener import ExampleProjectOpener
from setzer.helpers import a11y, install_prompts, sandbox, uri_launcher
from setzer.dialogs.first_run_tutorial.tutorial_content import (
    DEFAULT_SHORTCUTS,
    get_configured_shortcut,
    get_tutorial_tips,
)


TEXLIVE_INSTALL_COMMAND = (
    'flatpak install org.freedesktop.Sdk.Extension.texlive//26.08')
PHITEX_URL = 'https://github.com/accl-kaust/PhiTeX'


def maybe_show_first_run_tutorial():
    '''首次启动引导：应用真正首次启动时弹一次。

    由 settings 标志位保证只自动弹一次：first_run_tutorial_shown 置 True
    后不再自动弹。偏好页的引导入口可随时手动重看。
    '''
    settings = ServiceLocator.get_settings()
    if settings.get_value('preferences', 'first_run_tutorial_shown'):
        return
    # 延迟导入，避免与 dialog_locator 形成循环依赖。
    from setzer.dialogs.dialog_locator import DialogLocator
    DialogLocator.get_dialog('first_run_tutorial').run()


class FirstRunTutorialDialog(object):
    '''首次运行引导（Adw.Dialog）：分页介绍工作流与 Flatpak 环境。

    非 Flatpak 构建只有「欢迎」与「试一下」两页；Flatpak 构建额外包含
    TeX Live / PhiTeX、工程目录、宿主工具与已知差异三页。分页避免把
    全部内容堆进一个长滚动列表，也让缺失解释器这类关键步骤排在最前。
    '''

    def __init__(self, main_window):
        self.main_window = main_window
        self.settings = ServiceLocator.get_settings()
        self.example_project_opener = ExampleProjectOpener(
            ServiceLocator.get_workspace(), main_window)
        self._last_page_index = None
        self.setup()

    def setup(self):
        self.view = Adw.Dialog()
        self.view.set_title(
            _('Flatpak Setup and Troubleshooting') if sandbox.is_flatpak()
            else _('Getting Started'))
        # Adw.Dialog 按 content 自然撑开，天生不可拖拽（宽高即设计尺寸）；
        # 宽度 M 档 600（docs/ui-guidelines.md §6.5），与内容 clamp 上限重合；
        # 高度内容驱动，避免初次弹出过窄。
        self.view.set_content_width(UIZoomManager.scale_px(600))
        self.view.set_content_height(UIZoomManager.scale_px(560))

        headerbar = Adw.HeaderBar()
        headerbar.set_show_start_title_buttons(False)
        headerbar.set_show_end_title_buttons(False)
        self.start_button = Gtk.Button(label=_('Start Writing'))
        self.start_button.add_css_class('suggested-action')
        self.start_button.connect('clicked', lambda b: self.view.close())
        headerbar.pack_end(self.start_button)

        self.carousel = Adw.Carousel()
        self.carousel.set_vexpand(True)
        # 翻页靠底部 Back / Next 与触摸滑动；滚轮留给页面内容，避免阅读时
        # 误翻页。每页各自是一个纵向滚动容器，大字号 / 界面缩放下不会截断。
        self.carousel.set_allow_scroll_wheel(False)

        self.add_page(self.build_welcome_page())
        if sandbox.is_flatpak():
            self.add_page(self.build_texlive_page())
            self.add_page(self.build_folders_page())
            self.add_page(self.build_host_tools_page())
        self.add_page(self.build_finish_page())

        toolbar = Adw.ToolbarView()
        toolbar.add_top_bar(headerbar)
        toolbar.set_content(self.carousel)
        toolbar.add_bottom_bar(self.build_navigation_bar())
        self.view.set_child(toolbar)
        scale_dialog_clamps_on_map(self.view)

        self.carousel.connect('notify::position',
                              self.on_carousel_position_changed)
        self.sync_navigation()

    def add_page(self, page):
        self.carousel.append(page)

    def new_page(self):
        '''Carousel 的一页：纵向滚动 + 限宽 + 18px 分区间距。'''
        scrolled = Gtk.ScrolledWindow()
        scrolled.set_vexpand(True)
        # Carousel 只把 hexpand 的子页分配到整宽；否则会按自然宽度排列，
        # 露出相邻页（adw_carousel_size_allocate 的 child_size 取 width）。
        scrolled.set_hexpand(True)
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        clamp = Adw.Clamp()
        clamp.set_hexpand(True)
        clamp.set_margin_top(UIZoomManager.scale_px(24))
        clamp.set_margin_bottom(UIZoomManager.scale_px(24))
        clamp.set_margin_start(UIZoomManager.scale_px(24))
        clamp.set_margin_end(UIZoomManager.scale_px(24))
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=UIZoomManager.scale_px(18))
        box.set_hexpand(True)
        clamp.set_child(box)
        scrolled.set_child(clamp)
        return scrolled, box

    def add_page_title(self, box, title, description=None):
        # 标题与说明是一组（sm 档 6px），与外层分区（lg 档 18px）区分开。
        header = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=UIZoomManager.scale_px(6))
        header.set_hexpand(True)
        title_label = Gtk.Label(label=title)
        title_label.set_xalign(0.0)
        title_label.set_wrap(True)
        title_label.add_css_class('title-3')
        header.append(title_label)
        if description:
            description_label = Gtk.Label(label=description)
            description_label.set_xalign(0.0)
            description_label.set_wrap(True)
            header.append(description_label)
        box.append(header)

    def add_rows(self, box, rows):
        listbox = Gtk.ListBox()
        listbox.set_selection_mode(Gtk.SelectionMode.NONE)
        listbox.set_hexpand(True)
        listbox.add_css_class('boxed-list')
        for row in rows:
            listbox.append(row)
        box.append(listbox)

    def make_row(self, icon_name, title, subtitle, actions=()):
        row = Adw.ActionRow()
        # AdwPreferencesRow 默认按 Pango markup 解析 title/subtitle，
        # 快捷键标签（如 <Control>period）与含 & 的译文会破坏解析，需转义。
        row.set_title(GLib.markup_escape_text(title))
        row.set_subtitle(GLib.markup_escape_text(subtitle))
        image = Gtk.Image.new_from_icon_name(icon_name)
        # 32px 由 style_gtk.css 的 .tutorial-row-icon 提供，随 UI 缩放镜像放大。
        image.add_css_class('tutorial-row-icon')
        row.add_prefix(image)
        for action in actions:
            row.add_suffix(action)
        if len(actions) == 1:
            row.set_activatable_widget(actions[0])
        return row

    @staticmethod
    def get_guide_group_title():
        '''偏好页里容纳「重新打开引导」按钮的分组标题（与当前构建一致）。'''
        return (_('Flatpak Setup and Troubleshooting') if sandbox.is_flatpak()
                else _('Getting Started'))

    def get_reopen_path(self):
        return _('Main Menu ▸ Preferences ▸ General ▸ {group}').format(
            group=self.get_guide_group_title())

    def build_welcome_page(self):
        page, box = self.new_page()
        self.add_page_title(
            box,
            _('Welcome to NeoSetzer'),
            _('Create or open a document, then build and preview it. You can '
              'reopen this guide from {path}').format(
                  path=self.get_reopen_path()))
        tips = get_tutorial_tips(
            self.get_shortcut_label('save_and_build'),
            self.get_shortcut_label('view_pdf'),
            self.get_shortcut_label('document_structure'),
            self.get_shortcut_label('command_palette'),
        )
        self.add_rows(
            box, [self.make_row(*tip) for tip in tips])
        return page

    def build_texlive_page(self):
        page, box = self.new_page()
        self.add_page_title(
            box,
            _('TeX Engines'),
            _('NeoSetzer builds PDFs with a TeX engine. The Flatpak package '
              'does not include one.'))
        rows = [
            self.make_row(
                'system-run-symbolic',
                _('TeX Live'),
                _('NeoSetzer uses the Flatpak TeX Live extension or a TeX '
                  'installation on your host. If you have neither, install '
                  'the extension once (3–4 GB), then restart NeoSetzer: '
                  '{command}').format(command=TEXLIVE_INSTALL_COMMAND),
                [self.create_copy_button(
                    TEXLIVE_INSTALL_COMMAND,
                    _('Copy the install command'))],
            ),
            self.make_row(
                'system-run-symbolic',
                _('PhiTeX (Optional)'),
                _('A fast incremental compiler with live preview. Install it '
                  'natively on your host so phitex is on PATH (other Flatpak '
                  'apps are not visible), then set Main Menu ▸ Preferences '
                  '▸ Build System ▸ Interpreter to PhiTeX'),
                [self.create_copy_button(
                    install_prompts.phitex(),
                    _('Copy the installation instructions to the clipboard')),
                 self.create_link_button(_('Get PhiTeX'), PHITEX_URL)],
            ),
            self.make_row(
                'dialog-information-symbolic',
                _('TeX Packages'),
                _('The TeX Live extension is read-only, so tlmgr cannot '
                  'install into it. Put extra packages in ~/texmf.')),
        ]
        self.add_rows(box, rows)
        return page

    def build_folders_page(self):
        page, box = self.new_page()
        self.add_page_title(
            box,
            _('Project Folders'),
            _('The Flatpak sandbox can read only some folders by default'))
        override = self.get_flatpak_override_command()
        rows = [
            self.make_row(
                'folder-symbolic',
                _('Default Folders'),
                _('Documents, Downloads and Desktop are available directly. '
                  '~/texmf is read-only for personal TeX packages.')),
            self.make_row(
                'folder-symbolic',
                _('Projects Elsewhere'),
                _('Use Main Menu ▸ Open a Folder… so the whole folder tree '
                  'is shared with the sandbox. Opening a single .tex file '
                  'shares only that file. The grant survives restarts')),
            self.make_row(
                'system-run-symbolic',
                _('Fixed Paths Outside Those Folders'),
                _('Only if a tool must read a fixed path without the file '
                  'chooser: run {command} in a terminal (replace the path), '
                  'then restart NeoSetzer. Flatseal can also do this.').format(
                      command=override),
                [self.create_copy_button(override)]),
        ]
        self.add_rows(box, rows)
        return page

    def build_host_tools_page(self):
        page, box = self.new_page()
        self.add_page_title(
            box,
            _('Host Tools and Known Differences'),
            _('These features need something outside the sandbox, or work differently in the Flatpak build'))
        rows = [
            self.make_row(
                'system-run-symbolic',
                _('Host Tools'),
                _('Typst, Tinymist, Git and AI agent tools run from your host. '
                  'Install native host versions and NeoSetzer finds them '
                  'automatically. Other Flatpak apps are not visible to the '
                  'sandbox.')),
            self.make_row(
                'document-print-symbolic',
                _('Printing'),
                _('Printing to a physical printer is unavailable. Use '
                  'Main Menu ▸ Export PDF As… and print the PDF from another '
                  'app')),
            self.make_row(
                'help-browser-symbolic',
                _('Typst Preview and Help'),
                _('They open in your system browser because WebKit is not '
                  'bundled. Typst preview still refreshes and supports '
                  'click-to-source.')),
        ]
        self.add_rows(box, rows)
        return page

    def build_finish_page(self):
        page, box = self.new_page()
        self.add_page_title(
            box,
            _('Try It'),
            _('Create the example project to see the whole workflow, or start writing your own document'))
        note = Gtk.Label(
            label=_('You can reopen this guide from {path}').format(
                path=self.get_reopen_path()))
        note.set_xalign(0.0)
        note.set_wrap(True)
        box.append(note)
        # 普通内容区按钮按 HIG 只保留文字，不额外叠加装饰图标。
        example_button = Gtk.Button(label=_('Create Example Project…'))
        example_button.add_css_class('pill')
        example_button.set_halign(Gtk.Align.CENTER)
        example_button.connect('clicked', self.on_open_example_clicked)
        box.append(example_button)
        return page

    def build_navigation_bar(self):
        self.back_button = Gtk.Button(label=_('Back'))
        self.back_button.set_valign(Gtk.Align.CENTER)
        self.back_button.connect(
            'clicked', lambda button: self.go_to_page(self.current_page() - 1))
        self.next_button = Gtk.Button(label=_('Next'))
        self.next_button.set_valign(Gtk.Align.CENTER)
        self.next_button.connect(
            'clicked', lambda button: self.go_to_page(self.current_page() + 1))

        self.dots = Adw.CarouselIndicatorDots()
        self.dots.set_carousel(self.carousel)
        self.dots.set_halign(Gtk.Align.CENTER)
        self.dots.set_valign(Gtk.Align.CENTER)

        bar = Gtk.CenterBox()
        bar.set_margin_top(UIZoomManager.scale_px(12))
        bar.set_margin_bottom(UIZoomManager.scale_px(12))
        bar.set_margin_start(UIZoomManager.scale_px(24))
        bar.set_margin_end(UIZoomManager.scale_px(24))
        bar.set_start_widget(self.back_button)
        bar.set_center_widget(self.dots)
        bar.set_end_widget(self.next_button)
        return bar

    def on_carousel_position_changed(self, carousel, pspec):
        self.sync_navigation()

    def current_page(self):
        return int(round(self.carousel.get_position()))

    def sync_navigation(self):
        page_count = self.carousel.get_n_pages()
        if page_count == 0:
            return
        index = min(max(self.current_page(), 0), page_count - 1)
        if index == self._last_page_index:
            return
        self._last_page_index = index
        last_page = index == page_count - 1
        self.back_button.set_sensitive(index > 0)
        self.next_button.set_visible(not last_page)
        # 中间页的主确认是 Next；最后一页才是 Start Writing。suggested-action
        # 始终只有一个，Return 也随默认控件走（§6.2）。
        if last_page:
            self.start_button.add_css_class('suggested-action')
            self.next_button.remove_css_class('suggested-action')
            self.view.set_default_widget(self.start_button)
        else:
            self.start_button.remove_css_class('suggested-action')
            self.next_button.add_css_class('suggested-action')
            self.view.set_default_widget(self.next_button)

    def go_to_page(self, index):
        page_count = self.carousel.get_n_pages()
        if page_count == 0:
            return
        index = min(max(index, 0), page_count - 1)
        page = self.carousel.get_nth_page(index)
        if page is not None:
            self.carousel.scroll_to(page, True)

    @staticmethod
    def get_flatpak_override_command():
        return ('flatpak override --user --filesystem=/path/to/folder ' +
                sandbox.app_id())

    def create_copy_button(self, text, tooltip=None):
        button = Gtk.Button()
        button.set_icon_name('edit-copy-symbolic')
        button.set_valign(Gtk.Align.CENTER)
        label = tooltip or _('Copy the Command')
        button.set_tooltip_text(label)
        a11y.label_widget(button, label)
        button.connect('clicked', self.on_copy_command_clicked, text)
        return button

    def create_link_button(self, label, uri):
        button = Gtk.Button(label=label)
        button.set_valign(Gtk.Align.CENTER)
        button.connect('clicked', self.on_open_link_clicked, uri)
        return button

    def on_copy_command_clicked(self, button, text):
        clipboard = Gdk.Display.get_default().get_clipboard()
        clipboard.set_content(Gdk.ContentProvider.new_for_value(text))
        button.set_icon_name('object-select-symbolic')
        GLib.timeout_add_seconds(2, self._reset_copy_button, button)

    @staticmethod
    def _reset_copy_button(button):
        button.set_icon_name('edit-copy-symbolic')
        return False

    def on_open_link_clicked(self, button, uri):
        uri_launcher.open_uri(uri, self.main_window)

    def get_shortcut_label(self, action_name):
        '''Return a localized accelerator label with a defensive fallback.

        Gtk.accelerator_get_label 需要 (keyval, mods) 两个参数；旧实现只传了
        accelerator 字符串，PyGObject 直接抛 TypeError，被下面的兜底吞掉后
        把 '<Control>period' 这类源码写法原样漏给了用户。
        '''
        shortcut = get_configured_shortcut(self.settings, action_name)
        label = self._accel_label(shortcut)
        if label:
            return label
        return self._accel_label(DEFAULT_SHORTCUTS[action_name]) or DEFAULT_SHORTCUTS[action_name]

    @staticmethod
    def _accel_label(accelerator):
        '''把 '<Control>period' 渲染成 'Ctrl+.'；解析失败返回空串。'''
        if not isinstance(accelerator, str) or not accelerator:
            return ''
        try:
            success, keyval, mods = Gtk.accelerator_parse(accelerator)
        except (TypeError, ValueError):
            return ''
        if not success or not keyval:
            return ''
        return Gtk.accelerator_get_label(keyval, mods)

    def on_open_example_clicked(self, button):
        self.example_project_opener.choose_and_open(self.view.close)

    def rewind(self, start_page=0):
        if self.carousel.get_n_pages() > 0:
            start_page = min(max(start_page, 0),
                             self.carousel.get_n_pages() - 1)
            self.carousel.scroll_to(
                self.carousel.get_nth_page(start_page), False)
        self._last_page_index = None
        self.sync_navigation()

    def run(self):
        # 标记已展示，确保只自动弹一次（无论以何种方式关闭）。
        self.settings.set_value('preferences', 'first_run_tutorial_shown', True)
        self.settings.pickle()
        self.rewind(0)
        self.view.present(self.main_window)

    def show_again(self):
        # 偏好里的引导入口：Flatpak 下直接从 TeX 引擎页开始，老用户重开
        # 就是为了安装/排障；非 Flatpak 仍从欢迎页开始。
        self.rewind(1 if sandbox.is_flatpak() else 0)
        self.view.present(self.main_window)