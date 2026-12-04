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

import os

from gi.repository import Adw, Gtk, GLib

from setzer.app.service_locator import ServiceLocator
from setzer.example_project.opener import ExampleProjectOpener
from setzer.helpers import a11y


class WelcomeScreen(object):
    '''Welcome screen presenter.

    Drives the view returned by WelcomeScreenView(): it keeps the
    recent-documents list in sync with the workspace and wires the
    quick-action buttons (New LaTeX / New BibTeX / Template Wizard) to
    the workspace actions.

    activate()/deactivate() are retained as no-ops for call-site
    compatibility.
    '''

    def __init__(self, workspace):
        self.workspace = workspace
        main_window = ServiceLocator.get_main_window()
        self.view = main_window.welcome_screen
        self.example_project_opener = ExampleProjectOpener(workspace, main_window)
        self.is_active = False
        self.settings = ServiceLocator.get_settings()
        # 程序化同步开关状态（_sync_recent_toggle）也会触发 toggled：
        # 跳过回写，避免把「界面同步」当成用户操作。
        self._syncing_toggle = False

        # quick-action buttons
        self.view.new_latex_button.connect('clicked', self.on_new_latex_clicked)
        self.view.new_typst_button.connect('clicked', self.on_new_typst_clicked)
        self.view.new_bibtex_button.connect('clicked', self.on_new_bibtex_clicked)
        self.view.wizard_button.connect('clicked', self.on_wizard_clicked)
        self.view.example_button.connect('clicked', self.on_example_clicked)

        # 最近文档区块的显隐开关（状态持久化在 preferences 里）
        self.view.recent_toggle_button.connect('toggled', self.on_recent_toggle_toggled)
        self.settings.connect('settings_changed', self.on_settings_changed)

        # open a recent document when its row is activated
        self.view.recent_listbox.connect('row-activated', self.on_recent_row_activated)

        # clear-all button for the recent documents list
        self.view.recent_clear_button.connect('clicked', self.on_clear_recent_clicked)

        # keep the recent list in sync with the workspace
        self.workspace.connect('update_recently_opened_documents', self.on_recently_opened_changed)

        # Row 复用缓存：refresh_recent_documents 每次打开/关闭文档都会被调用，
        # 原实现销毁全部 Adw.ActionRow + 2 个 Gtk.Image（prefix + suffix）再重建。
        # 50 条最近文档 = 150 个 widget 销毁 + 150 个创建，每次 5-15ms。
        # 改为按 filename 缓存 row：已存在的 row 直接 reparent 到 listbox（按
        # date 排序位置），新增的 filename 才创建 row，已移除的 filename 才销毁。
        self._row_cache = dict()

        self._sync_recent_toggle()
        self.refresh_recent_documents()
        self.activate()

    def activate(self):
        self.is_active = True

    def deactivate(self):
        self.is_active = False

    # --- quick actions ---

    def on_new_latex_clicked(self, button):
        self.workspace.actions.new_latex_document()

    def on_new_typst_clicked(self, button):
        self.workspace.actions.new_typst_document()

    def on_new_bibtex_clicked(self, button):
        self.workspace.actions.new_bibtex_document()

    def on_wizard_clicked(self, button):
        # Create the document but DON'T activate it yet — the wizard dialog
        # appears over the welcome screen. After the wizard closes, activate
        # the document (if user created a template) or remove it (if cancelled).
        # This avoids the jarring flash of editor → wizard dialog.
        document = self.workspace.create_latex_document()
        self.workspace.add_document(document)
        from setzer.dialogs.dialog_locator import DialogLocator
        wizard = DialogLocator.get_dialog('document_wizard')
        wizard.run(document)
        wizard.view.connect('closed', lambda d: self._on_wizard_closed(document, wizard))

    def _on_wizard_closed(self, document, wizard):
        if wizard.completed:
            self.workspace.set_active_document(document)
        else:
            self.workspace.remove_document(document)

    def on_example_clicked(self, button):
        self.example_project_opener.choose_and_open()

    # --- recent documents ---

    def _recent_section_visible(self):
        return bool(self.settings.get_value('preferences', 'show_recent_documents'))

    def _sync_recent_toggle(self):
        '''把开关控件同步到偏好值，并刷新图标/文案（不回写偏好）。'''
        visible = self._recent_section_visible()
        self._syncing_toggle = True
        try:
            self.view.recent_toggle_button.set_active(visible)
        finally:
            self._syncing_toggle = False
        self._update_recent_toggle_look(visible)

    def _update_recent_toggle_look(self, visible):
        '''图标表达「当前状态」：展开 = 上箭头（点了收起），收起 = 下箭头。

        文案复用构建日志里分组折叠按钮的同一条 msgid——语义相同（折叠/展开
        一组内容），tooltip 与无障碍名称同一份字符串，不新增待翻译条目。
        '''
        button = self.view.recent_toggle_button
        # pan-up / pan-down 是 Adw.ExpanderRow / Gtk.Expander 同一套展开指示符；
        # view-reveal / view-conceal 是密码可见性那只眼睛，不要混用。
        button.set_icon_name('pan-up-symbolic' if visible else 'pan-down-symbolic')
        label = _('Collapse or expand group')
        button.set_tooltip_text(label)
        a11y.label_widget(button, label)

    def on_recent_toggle_toggled(self, button):
        if self._syncing_toggle:
            return
        # 回写偏好即可：settings_changed 会回到 _sync_recent_toggle 与
        # refresh_recent_documents，界面在一次信号里收敛，不需要本地再改一遍。
        self.settings.set_value('preferences', 'show_recent_documents', button.get_active())

    def on_settings_changed(self, settings, parameter):
        # settings_changed 的 payload 是 (section, item, value)；这里只关心是否
        # 是本区块的开关，值直接读 get_value，不复用 payload。
        if not isinstance(parameter, tuple) or len(parameter) != 3:
            return
        if parameter[:2] != ('preferences', 'show_recent_documents'):
            return
        self._sync_recent_toggle()
        self.refresh_recent_documents()

    def on_recently_opened_changed(self, workspace, recently_opened_documents):
        self.refresh_recent_documents()

    def on_recent_row_activated(self, listbox, row):
        filename = getattr(row, 'filename', None)
        if filename is not None:
            import os.path
            if not os.path.isfile(filename):
                self.workspace.remove_recently_opened_document(filename, notify=True)
                return
            self.workspace.open_document_by_filename_with_spinner(filename)

    def refresh_recent_documents(self):
        listbox = self.view.recent_listbox

        documents = self.workspace.recently_opened_documents.values()
        # 置顶项排在最前，其余按最近使用时间降序。
        pinned = self.workspace.pinned_recent_documents
        documents = sorted(documents, key=lambda val: (0 if val['filename'] in pinned else 1, -val['date']))

        # 用户把区块收起来了：列表、空状态、Clear All 全部隐藏，标题行与开关
        # 留在原位（否则没有入口再展开）。row cache 保留，展开时直接复用。
        visible = self._recent_section_visible()
        has_documents = len(documents) > 0

        self.view.empty_state.set_visible(visible and not has_documents)
        self.view.recent_listbox.set_visible(visible and has_documents)
        self.view.recent_clear_button.set_visible(visible and has_documents)

        # 收缩的 row 缓存只保留仍在最近列表里的条目（文件被删 / 用户清除历史 /
        # 单条移除）。放在早退之前，收起状态下缓存也不会无界增长。
        row_cache = self._row_cache
        valid_filenames = {doc['filename'] for doc in documents}
        for filename in set(row_cache) - valid_filenames:
            del row_cache[filename]

        if not (visible and has_documents):
            # 清空 listbox 但保留 row cache（下次有文档 / 重新展开时复用）。
            while (child := listbox.get_first_child()) is not None:
                listbox.remove(child)
            return

        # 先从 listbox 移除所有 row（不销毁——缓存的 row 仍被 _row_cache 引用）。
        # 然后按排序重新 append。这样：
        # - 已存在的 filename：直接 reparent，不创建新 widget（省 widget/条）
        # - 新 filename：创建 row 并加入 cache
        # - 已移除的 filename：已在上面的 prune 里出清，row 失去引用被 GC
        # 每条 row 都经 _update_recent_row 刷新动态信息（大小/时间/修改/置顶）。
        while (child := listbox.get_first_child()) is not None:
            listbox.remove(child)

        for doc in documents:
            filename = doc['filename']
            row = row_cache.get(filename)
            if row is None:
                row = self._create_recent_row(filename)
                row_cache[filename] = row
            self._update_recent_row(row)
            listbox.append(row)

    def on_pin_recent_clicked(self, button, filename):
        self.workspace.toggle_pinned_recent_document(filename)

    def _create_recent_row(self, filename):
        '''创建单个最近文档 row 的骨架（Widget 仅在此创建一次，后续 refresh 复用）。
        动态信息（文件大小 / 时间戳 / 修改状态 / 置顶状态）由 _update_recent_row
        填充，以便复用 row 时也能反映最新状态（文件被外部改动、置顶切换等）。'''
        row = Adw.ActionRow()
        row.filename = filename
        row.set_activatable(True)

        if filename.endswith('.bib'):
            icon_name = 'document-bibtex-symbolic'
        else:
            icon_name = 'document-latex-symbolic'
        # 不设 set_pixel_size：让图标继承 Adw.ActionRow 的标准图标尺寸，
        # 随系统字体/HIDPI 缩放自适应。写死 16px 在 200% 缩放下会显得过小。
        icon = Gtk.Image.new_from_icon_name(icon_name)
        row.add_prefix(icon)

        # 右侧信息区：修改指示 + 文件大小 · 时间戳 + 置顶按钮 + 移除按钮
        info_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        info_box.set_valign(Gtk.Align.CENTER)

        modified_image = Gtk.Image(icon_name='document-revert-symbolic')
        modified_image.set_tooltip_text(_('Changed on disk since last opened'))
        modified_image.set_visible(False)
        modified_image.add_css_class('dimmed')
        info_box.append(modified_image)
        row._modified_image = modified_image

        info_label = Gtk.Label()
        info_label.add_css_class('dimmed')
        info_label.add_css_class('caption')
        info_box.append(info_label)
        row._info_label = info_label

        pin_button = Gtk.Button(icon_name='view-pin-symbolic')
        pin_button.set_has_frame(False)
        pin_button.set_valign(Gtk.Align.CENTER)
        pin_button.add_css_class('flat')
        pin_button.connect('clicked', self.on_pin_recent_clicked, filename)
        info_box.append(pin_button)
        row._pin_button = pin_button

        # 单条移除按钮：点击时仅从最近列表移除（不删除文件）。
        # Gtk.Button 在 ListBox row 内会消费点击事件，不会触发 row-activated。
        remove_button = Gtk.Button(icon_name='window-close-symbolic')
        remove_button.set_has_frame(False)
        remove_button.set_valign(Gtk.Align.CENTER)
        remove_button.add_css_class('flat')
        remove_button.set_tooltip_text(_('Remove from recent list'))
        remove_button.update_property(
            [Gtk.AccessibleProperty.LABEL], [_('Remove from recent list')])
        remove_button.connect('clicked', self.on_remove_recent_clicked, filename)
        info_box.append(remove_button)

        row.add_suffix(info_box)

        # 8.3：重名文件时 tooltip 显示完整路径，便于区分。
        row.set_tooltip_text(filename)
        return row

    def _update_recent_row(self, row):
        '''填充/刷新 row 的动态信息（创建后或 refresh 复用时都会调用）。'''
        filename = row.filename
        doc = self.workspace.recently_opened_documents.get(filename)
        if doc is None:
            return

        if not row.get_title():
            row.set_title(os.path.basename(filename))
            row.set_subtitle(os.path.dirname(filename))

        parts = []
        try:
            parts.append(self._format_size(os.path.getsize(filename)))
        except OSError:
            pass
        parts.append(self._format_timestamp(doc['date']))
        row._info_label.set_text(' · '.join(parts))

        modified = False
        try:
            modified = os.path.getmtime(filename) > doc['date']
        except OSError:
            pass
        row._modified_image.set_visible(modified)

        pinned = self.workspace.is_pinned_recent_document(filename)
        row._pin_button.set_tooltip_text(_('Unpin') if pinned else _('Pin'))
        row._pin_button.update_property(
            [Gtk.AccessibleProperty.LABEL], [_('Unpin') if pinned else _('Pin')])
        if pinned:
            row._pin_button.remove_css_class('dimmed')
            if not row._pin_button.has_css_class('accent'):
                row._pin_button.add_css_class('accent')
        else:
            row._pin_button.remove_css_class('accent')
            if not row._pin_button.has_css_class('dimmed'):
                row._pin_button.add_css_class('dimmed')

    @staticmethod
    def _format_size(n):
        size = float(n)
        for unit in ('B', 'KB', 'MB', 'GB', 'TB'):
            if size < 1024 or unit == 'TB':
                if unit == 'B':
                    return '{:.0f} {}'.format(size, unit)
                return '{:.1f} {}'.format(size, unit)
            size /= 1024

    @staticmethod
    def _format_timestamp(t):
        dt = GLib.DateTime.new_from_unix_local(t)
        if dt is None:
            return ''
        return dt.format('%x %H:%M')

    def on_remove_recent_clicked(self, button, filename):
        self.workspace.remove_recently_opened_document(filename, notify=True)

    def on_clear_recent_clicked(self, button):
        if len(self.workspace.recently_opened_documents) == 0:
            return
        dialog = Adw.AlertDialog(
            heading=_('Clear Recent List?'),
            body=_('This does not delete the files themselves.'))
        dialog.add_response('cancel', _('Cancel'))
        dialog.add_response('clear', _('Clear'))
        dialog.set_response_appearance('clear', Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response('cancel')
        dialog.set_close_response('cancel')
        main_window = ServiceLocator.get_main_window()
        dialog.choose(main_window, None, self.on_clear_recent_confirmed)

    def on_clear_recent_confirmed(self, dialog, result):
        response_id = dialog.choose_finish(result)
        if response_id == 'clear':
            self.workspace.clear_recently_opened_documents()
