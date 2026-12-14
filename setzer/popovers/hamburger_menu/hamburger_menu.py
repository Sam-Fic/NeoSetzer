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
# along with this program; if not, write to the Free Software
# Foundation, Inc., 51 Franklin Street, Fifth Floor, Boston, MA 02110-1301 USA

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Gtk, GLib, Gio
import os.path

from setzer.keyboard_shortcuts import shortcut_tooltips
from setzer.popovers.theme_selector.theme_selector import ThemeSelector


class HamburgerMenu(object):

    def __init__(self, workspace):
        self.workspace = workspace
        self.main_window = self.workspace.main_window if hasattr(self.workspace, 'main_window') else None

        self.menu_model = Gio.Menu()
        # 收尾段需要随“发现新版本”动态改标签，保留 section 句柄以便重建。
        self._update_version = None

        # recent 列表签名缓存：update_recently_opened_documents 在每次打开/关闭
        # 文档时触发。若列表内容（filename+date+pin state）未变，签名短路避免
        # remove_all + 重建 10 个 Gio.MenuItem。必须在首次填充菜单前初始化。
        self._recent_documents_signature = None

        self.build_static_items()
        self.on_update_recently_opened_documents(
            workspace, workspace.recently_opened_documents)

        self.workspace.connect('update_recently_opened_documents', self.on_update_recently_opened_documents)

    def build_static_items(self):

        # 移植自 GNOME Builder：在菜单最顶部放置主题快速切换器。
        # GTK4 的做法是在菜单模型里占一个带 custom 属性的空项，
        # 之后用 popover.add_child(widget, name) 把真实 widget 渲染进去。
        # 单独用一个 section 包裹，使其与下方菜单项之间自动出现分隔线。
        section_theme = Gio.Menu()
        theme_item = Gio.MenuItem.new(None, None)
        theme_item.set_attribute_value('custom', GLib.Variant('s', 'theme_selector'))
        section_theme.append_item(theme_item)
        self.menu_model.append_section(None, section_theme)

        # 新建文档：原顶栏 Adw.SplitButton（左键新建 LaTeX + 箭头发散菜单）已移除，
        # 各入口统一收进这里。欢迎页模式下顶栏会迁移到 welcome_overlay 且不显示
        # open 按钮，而汉堡菜单始终可见，故新建入口在此也不会丢失。
        # win.new-latex-document 的默认快捷键为 Ctrl+N（可在偏好设置改）。
        # 除主创建入口（LaTeX）外，其余低频变体收进 New Document 子菜单，
        # 避免主菜单纵向堆叠（欢迎页的 More Options 也是同一口径）。
        section_new = Gio.Menu()
        section_new.append(_('Open a Document…'), 'win.open-document-dialog')
        section_new.append(_('Open a Folder…'), 'win.open-folder-dialog')
        # 「打开已打开的文档」（Ctrl+T 文档切换器）原先挂在 Recent Documents
        # 子菜单顶部，跟最近列表的文件条目混在一起。它是打开/切换入口，不是
        # 最近列表的管理项，移到三个「打开」入口之后语义连续；顶栏中间按钮
        # 在欢迎页模式下不显示，这里必须保留菜单可达性。
        section_new.append(_('Open Documents'), 'win.show-open-docs')
        section_new.append(_('New LaTeX Document'), 'win.new-latex-document')
        self.new_document_section = Gio.Menu()
        self.new_document_section.append(_('New Typst Document'), 'win.new-typst-document')
        self.new_document_section.append(_('New BibTeX Document'), 'win.new-bibtex-document')
        # 模板只有一个入口、一套存储：~/Templates 里的 .tex 文件。
        # 向导不是“模板”——它是按文档类/纸张/语言生成新文档的表单，
        # 因此标签里不再出现 Template，避免与新模板入口抢同一个词。
        self.new_document_section.append(_('New Document from Template…'), 'win.new-from-file-template')
        self.new_document_section.append(_('Document Wizard…'), 'win.new-from-document-wizard')
        self.new_document_section.append(_('Create Example Project…'), 'win.create-example-project')
        section_new.append_submenu(_('New Document'), self.new_document_section)
        self.menu_model.append_section(None, section_new)

        # GMenu 的分隔线由 section 自动渲染：每个 append_section 之间出一条标准分隔线，
        # 不要用自定义 role=separator 的 MenuItem（会被 Gtk 渲染成空白行=空白项 bug）。
        section_save = Gio.Menu()
        # Save（win.save）：补回普通 Save 项。原 section 只有 Save As / Save All，
        # 缺普通 Save——窄窗 headerbar compact 模式隐藏 save 按钮后，用户仍可从这里保存
        # （Ctrl+S 兜底，菜单项提升可发现性）。标签按 HIG 用标准动词短语
        # （"Save" / "Save As…"，不写 "Save Document"）。
        save_doc = Gio.MenuItem.new(_('Save'), 'win.save')

        section_save.append_item(save_doc)
        save_as = Gio.MenuItem.new(_('Save As…'), 'win.save-as')

        section_save.append_item(save_as)
        section_save.append(_('Save All Documents'), 'win.save-all')
        # Export PDF As…：把 build 生成的 PDF 另存到其他位置（副本，不改源文件）。
        section_save.append(_('Export PDF As…'), 'win.export-pdf-as')
        # 关闭与保存、导出同属文档生命周期，放在更新/About 等应用项之前。
        # Close Document 在前，Close All 在后；Quit 结束应用，紧随文档关闭项。
        section_save.append(_('Close Document'), 'win.close-active-document')
        section_save.append(_('Close All Documents'), 'win.close-all-documents')
        section_save.append(_('Quit'), 'win.quit')
        self.menu_model.append_section(None, section_save)

        self.recent_documents_section = Gio.Menu()
        self.menu_model.append_submenu(_('Recent Documents'), self.recent_documents_section)

        section_commands = Gio.Menu()
        command_palette = Gio.MenuItem.new(_('Command Palette'), 'win.show-command-palette')

        section_commands.append_item(command_palette)
        # 全屏类视图命令低频，且都带快捷键（F11 / Shift+Ctrl+F），
        # 归入 View 子菜单，主菜单只保留一个入口。
        self.view_section = Gio.Menu()
        self.view_section.append(_('Toggle Fullscreen'), 'win.toggle-fullscreen')
        # 全窗口 PDF 预览：编辑器整列收起，只留 PDF。与系统全屏（F11）
        # 相互独立，可叠加。
        self.view_section.append(_('Fullscreen PDF Preview'), 'win.toggle-preview-presentation')
        section_commands.append_submenu(_('View'), self.view_section)
        self.menu_model.append_section(None, section_commands)

        # 低频的当前文档操作统一收进 Document 子菜单。Save as Template 与
        # Print 仍属于文档输出，但使用频率低于 Save / Export，不占主菜单首屏。
        section_document = Gio.Menu()
        self.document_section = Gio.Menu()
        # 模板是 ~/Templates 里的普通 .tex 文件：保存＝往那里写一个文件。
        self.document_section.append(
            _('Save as Template…'), 'win.save-document-as-template')
        self.document_section.append(_('Print…'), 'win.print')
        self.document_section.append(_('Document Properties'), 'win.show-document-properties')
        self.document_section.append(_('Preamble Assistant'), 'win.show-preamble-assistant')
        section_document.append_submenu(_('Document'), self.document_section)
        self.menu_model.append_section(None, section_document)

        # HIG 收尾段固定顺序：Preferences → Keyboard Shortcuts → Help →
        # Check for Updates → About。关闭与 Quit 已前移到文档操作组，
        # 因此这里同时是整个主菜单的末尾。整段保留句柄：发现新版本时要
        # 重建菜单项，GMenu 会复制 Gio.MenuItem 的属性，插入后再
        # set_label() 不会生效。
        self.tail_section = Gio.Menu()
        self.menu_model.append_section(None, self.tail_section)
        self._populate_tail_section()

    def _populate_tail_section(self):
        prefs = Gio.MenuItem.new(_('Preferences'), 'win.show-preferences-dialog')

        self.tail_section.append_item(prefs)
        shortcuts = Gio.MenuItem.new(_('Keyboard Shortcuts'), 'win.show-shortcuts-dialog')

        self.tail_section.append_item(shortcuts)
        # Help 打开独立的帮助窗口，行为同 win.show-help；F1 提示由
        # GtkPopoverMenu 依 application accel 自动渲染，改键后自动跟随。
        help_item = Gio.MenuItem.new(_('Help'), 'win.show-help')

        self.tail_section.append_item(help_item)
        if self._update_version is None:
            update_label = _('Check for Updates…')
        else:
            update_label = _('Update Available ({version})…').format(
                version=self._update_version)
        update_item = Gio.MenuItem.new(update_label, 'win.check-for-updates')

        self.tail_section.append_item(update_item)
        about = Gio.MenuItem.new(_('About NeoSetzer'), 'win.show-about-dialog')
        # HIG：主菜单 About 项须带应用名。不设 accel 提示：show_about_dialog
        # 现无默认快捷键（About 对话框菜单可达），若仍写死 Ctrl+Shift+H 会与
        # 默认行为不一致、误导用户。
        self.tail_section.append_item(about)

    def set_update_available(self, version=None):
        '''新版本发现/丢弃时重建收尾段，把检查入口切换成标记态。'''
        if version == self._update_version:
            return
        self._update_version = version
        self.tail_section.remove_all()
        self._populate_tail_section()

    def build_recent_documents_submenu(self, entries):
        '''重建 Recent Documents 子菜单。

        子菜单只承载最近文档本身；管理/破坏性动作（清空最近列表）另起一段
        放在末尾（docs/ui-guidelines.md §6.6：危险操作单独成段并置末）。
        「Open Documents」与「Show recent documents」不再出现在这里：前者是
        打开入口（见 build_static_items），后者是显示偏好（见偏好设置）。
        '''
        self.recent_documents_section.remove_all()

        files_section = Gio.Menu()
        if not entries:
            # 空的子菜单在 popover 里就是一块空白板，看起来像渲染失败。
            # 放一条无 action 的占位行，让「这里确实没有」可见。
            files_section.append_item(Gio.MenuItem.new(_('No Recent Documents'), None))
        else:
            for label, filename in entries:
                menu_item = Gio.MenuItem.new(label, 'win.open-recent-document')
                menu_item.set_action_and_target_value(
                    'win.open-recent-document', GLib.Variant('s', filename))
                files_section.append_item(menu_item)
        self.recent_documents_section.append_section(None, files_section)

        actions_section = Gio.Menu()
        clear_item = Gio.MenuItem.new(_('Clear Recent Documents'), 'win.clear-recent-documents')
        clear_item.set_attribute_value(
            'hidden-when', GLib.Variant('s', 'action-disabled'))
        actions_section.append_item(clear_item)
        self.recent_documents_section.append_section(None, actions_section)

    def _recent_menu_entries(self, items):
        '''文件路径 → (菜单标签, 文件名)。

        只写 basename 会让不同目录下的同名文件在菜单里完全一样（例如两个
        main.tex 无法区分）。同名时追加所在目录名，菜单里仍看不出位置的
        再用完整路径兜底。
        '''
        basenames = [os.path.basename(item['filename']) for item in items]
        entries = []
        for item in items:
            filename = item['filename']
            label = os.path.basename(filename)
            if basenames.count(label) > 1:
                parent = os.path.basename(os.path.dirname(filename))
                label = '{} ({})'.format(label, parent) if parent else filename
                if [e[0] for e in entries].count(label) > 0:
                    label = filename
            entries.append((label, filename))
        return entries

    def on_update_recently_opened_documents(self, workspace, recently_opened_documents):
        items = list(recently_opened_documents.values())
        pinned = self.workspace.pinned_recent_documents
        # Pinning has the same priority as on the welcome page; the signature
        # includes pin state because dates alone would skip the reorder.
        top_items = sorted(
            items,
            key=lambda val: (0 if val['filename'] in pinned else 1, -val['date']))[:10]
        signature = tuple(
            (item['filename'], item['date'], item['filename'] in pinned)
            for item in top_items)
        if signature == self._recent_documents_signature:
            return
        self._recent_documents_signature = signature

        self.build_recent_documents_submenu(self._recent_menu_entries(top_items))

    def get_menu_button(self):
        button = Gtk.MenuButton()
        button.set_icon_name('open-menu-symbolic')
        shortcut_tooltips.set_tooltip(button, _('Main Menu'), 'hamburger_menu')
        button.set_menu_model(self.menu_model)
        popover = button.get_popover()
        if popover is not None:
            popover.add_css_class('menu')
            self._install_scroll_indicators(popover)
            # 仿 GNOME Builder：在 popover 顶部注入 ThemeSelector 自定义 widget
            # 使用 add_child() 将 widget 绑定到菜单模型的 custom 属性
            self.theme_selector = ThemeSelector()
            popover.add_child(self.theme_selector, 'theme_selector')
            # 监听设置变化，更新 ThemeSelector 选中状态
            settings = ServiceLocator_get_settings()
            settings.connect('settings_changed', self.theme_selector.update_from_settings)
        return button

    @staticmethod
    def _install_scroll_indicators(widget):
        '''按滚动位置更新主菜单的原生上下边缘提示。

        PopoverMenu 内部已有唯一的 GtkScrolledWindow 和 undershoot 节点。
        GTK 4.22 仍按溢出量绘制这些节点，但不再自行更新滚动区上的位置类；
        Adwaita 的渐变样式却以 ``undershoot-top/bottom`` 类为选择器，因此这里
        根据 adjustment 补齐。另加 main-menu-scroll 类，让项目样式只增强主
        菜单的上下边缘提示；不改变滚动条策略或内容宽度，避免 Popover 重排。
        '''
        if isinstance(widget, Gtk.ScrolledWindow):
            widget.add_css_class('main-menu-scroll')
            adjustment = widget.get_vadjustment()

            def update_scroll_indicators(*_args):
                lower = adjustment.get_lower()
                upper = adjustment.get_upper()
                page_size = adjustment.get_page_size()
                value = adjustment.get_value()
                scrollable = upper - page_size > lower + 1.0
                states = (
                    ('undershoot-top', value > lower + 0.5),
                    ('undershoot-bottom',
                     scrollable and value < upper - page_size - 0.5),
                )
                for class_name, active in states:
                    if active:
                        widget.add_css_class(class_name)
                    else:
                        widget.remove_css_class(class_name)

            adjustment.connect('notify::upper', update_scroll_indicators)
            adjustment.connect('notify::page-size', update_scroll_indicators)
            adjustment.connect('value-changed', update_scroll_indicators)
            widget.connect('map', update_scroll_indicators)
            update_scroll_indicators()
            return
        child = widget.get_first_child()
        while child is not None:
            HamburgerMenu._install_scroll_indicators(child)
            child = child.get_next_sibling()


def ServiceLocator_get_settings():
    from setzer.app.service_locator import ServiceLocator
    return ServiceLocator.get_settings()
