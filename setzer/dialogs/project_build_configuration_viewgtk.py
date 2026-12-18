#!/usr/bin/env python3
# coding: utf-8

'''GTK/Adw view for the project build configuration dialog.

Standard libadwaita building blocks throughout: ``Adw.Dialog`` (via the
shared ``DialogView`` base: HeaderBar + ToolbarView), an
``Adw.PreferencesPage`` with boxed-list ``Adw.PreferencesGroup`` groups,
``Adw.EntryRow`` / ``Adw.SwitchRow`` form rows and ``Adw.ComboRow``
selectors. Built imperatively so the controller can rebuild widgets
(profile combo, task list) at runtime. No free-form command entry exists —
only the fixed set of build settings and whitelisted task types are exposed.

The two ``Adw.ComboRow`` subclasses below exist solely to adapt the legacy
``Gtk.ComboBoxText`` convenience API (append_text/set_active/get_active_id,
'changed' signal) onto standard combo rows, keeping the presenter/controller
code unchanged while rendering native Adwaita UI.
'''

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gio, Gtk, GObject
from setzer.helpers.clamp import create_scaled_preferences_page

from setzer.app.ui_zoom import UIZoomManager

from setzer.dialogs.helpers.dialog_viewgtk import DialogView
from setzer.widgets.search_highlight import escape_markup


class TextComboRow(Adw.ComboRow):
    '''``Adw.ComboRow`` with a ``Gtk.ComboBoxText``-compatible convenience API.

    Backed by a ``Gtk.StringList``; exposes remove_all/append_text/
    set_active/get_active/get_active_text and re-emits selection changes as
    the legacy 'changed' signal.
    '''

    __gsignals__ = {
        'changed': (GObject.SignalFlags.RUN_FIRST, None, ()),
    }

    def __init__(self):
        super().__init__()
        self.model = Gtk.StringList()
        self.set_model(self.model)
        self.connect('notify::selected', self.on_selection_changed)

    def on_selection_changed(self, *args):
        self.emit('changed')

    def remove_all(self):
        self.model.splice(0, self.model.get_n_items(), [])

    def append_text(self, text):
        self.model.append(text)

    def set_active(self, index):
        if index is None or index < 0:
            self.set_selected(Gtk.INVALID_LIST_POSITION)
        else:
            self.set_selected(index)

    def get_active(self):
        selected = self.get_selected()
        return -1 if selected == Gtk.INVALID_LIST_POSITION else selected

    def get_active_text(self):
        index = self.get_active()
        if index < 0:
            return None
        return self.model.get_string(index)


class IdComboRow(Adw.ComboRow):
    '''``Adw.ComboRow`` over a fixed (value, label) option list.

    Exposes the legacy ``Gtk.ComboBoxText`` ID API (set_active_id /
    get_active_id) so callers keep working with semantic values instead of
    indices.
    '''

    def __init__(self, options):
        super().__init__()
        self.options = list(options)
        self.model = Gtk.StringList.new([label for _, label in self.options])
        self.set_model(self.model)

    def set_active_id(self, value):
        for index, (option_value, _) in enumerate(self.options):
            if option_value == value:
                self.set_selected(index)
                return

    def get_active_id(self):
        selected = self.get_selected()
        if selected == Gtk.INVALID_LIST_POSITION or selected >= len(self.options):
            return None
        return self.options[selected][0]


class TextDropDown(Gtk.DropDown):
    '''``Gtk.DropDown`` with a ``Gtk.ComboBoxText``-compatible convenience API.

    The native GTK4 dropdown button (selected string + chevron) for use
    outside preference boxed-lists, where an untitled ``Adw.ComboRow``
    renders as a bare floating row. Backed by a ``Gtk.StringList``;
    exposes remove_all/append_text/set_active/get_active_text.

    Note: ``Gtk.DropDown`` auto-selects the first item once the model is
    non-empty (its internal ``GtkSingleSelection`` has autoselect enabled),
    so unlike ``Gtk.ComboBoxText`` there is always a valid selection after
    populate — the controller's trailing ``set_active(0)`` stays harmless.
    '''

    def __init__(self):
        super().__init__()
        self.model = Gtk.StringList()
        self.set_model(self.model)

    def remove_all(self):
        self.model.splice(0, self.model.get_n_items(), [])

    def append_text(self, text):
        self.model.append(text)

    def set_active(self, index):
        if index is None or index < 0:
            self.set_selected(Gtk.INVALID_LIST_POSITION)
        else:
            self.set_selected(index)

    def get_active(self):
        selected = self.get_selected()
        return -1 if selected == Gtk.INVALID_LIST_POSITION else selected

    def get_active_text(self):
        index = self.get_active()
        if index < 0:
            return None
        return self.model.get_string(index)


class ProjectBuildConfigurationView(DialogView):

    def __init__(self, main_window):
        DialogView.__init__(self, main_window)
        # 宽度 M 档 600（docs/ui-guidelines.md §6.5）：PreferencesPage 内容
        # 恰为 600，窗口与内容无隐性错位；高度内容驱动。
        self.set_content_width(UIZoomManager.scale_px(600))
        self.set_content_height(UIZoomManager.scale_px(560))

        self.headerbar.set_title_widget(Adw.WindowTitle(
            title=_('Project Build Configuration')))
        # 隐藏 Adw.Dialog 自动塞进 HeaderBar 两端的「窗口控制」按钮（关闭 X 等），
        # 由我们自己的 Cancel/Save 提供等价的取消/确认操作，避免重复。
        # 与 document_properties_viewgtk 同款。
        self.headerbar.set_show_start_title_buttons(False)
        self.headerbar.set_show_end_title_buttons(False)

        # ---- HeaderBar 动作：Cancel（左） / Save（右，建议操作） ----
        self.cancel_button = Gtk.Button(label=_('Cancel'))
        self.headerbar.pack_start(self.cancel_button)

        self.save_button = Gtk.Button(label=_('Save'))
        self.save_button.add_css_class('suggested-action')
        self.headerbar.pack_end(self.save_button)
        # Return 激活主确认（docs/ui-guidelines.md §6.2）。
        self.set_default_widget(self.save_button)

        # Toast 承载非模态反馈（如「同名 profile 已存在」），替代原先的
        # AlertDialog；ToastOverlay 包在 ToolbarView 外，提示落在弹窗自身。
        self.toast_overlay = Adw.ToastOverlay()
        # DialogView 基类已把 toolbar_view 挂为本弹窗 child；直接塞进 overlay
        # 会触发 "gtk_widget_get_parent (child) == NULL" 断言、包裹静默失败
        # （内容区变空白）。先解除挂载再包。
        self.set_child(None)
        self.toast_overlay.set_child(self.toolbar_view)
        self.set_child(self.toast_overlay)

        # ---- 内容：单一 PreferencesPage（自带滚动与限宽） ----
        prefs = create_scaled_preferences_page()
        prefs.set_vexpand(True)

        # ---- Profile 管理 ----
        profiles_group = Adw.PreferencesGroup()
        profiles_group.set_title(_('Build Profiles'))

        self.profile_combo = TextComboRow()
        self.profile_combo.set_title(_('Profile'))
        profiles_group.add(self.profile_combo)

        # Profile 管理按钮行：新增 / 复制 / 重命名 / 删除 / 设为激活。
        profile_buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=UIZoomManager.scale_px(6))
        profile_buttons.set_halign(Gtk.Align.END)
        profile_buttons.set_margin_top(UIZoomManager.scale_px(6))
        self.add_button = Gtk.Button(label=_('Add Profile'))
        self.duplicate_button = Gtk.Button(label=_('Duplicate Profile'))
        self.rename_button = Gtk.Button(label=_('Rename'))
        self.delete_button = Gtk.Button(label=_('Delete'))
        self.active_button = Gtk.Button(label=_('Set Active'))
        # 行内管理按钮不用强强调：Save 是全弹窗唯一的 suggested-action；
        # Delete 的 destructive 外观只保留在最终确认响应上。
        for b in (self.add_button, self.duplicate_button, self.rename_button,
                  self.delete_button, self.active_button):
            profile_buttons.append(b)
        profiles_group.add(profile_buttons)

        # ---- 构建设置 ----
        settings_group = Adw.PreferencesGroup()
        settings_group.set_title(_('Build Settings'))
        # 可继承项留空即跟随全局；组说明让这条规则在改动之前就可见。
        settings_group.set_description(_(
            'Settings follow your global preferences unless overridden here.'))

        self.root_document_entry = Adw.EntryRow(title=_('Root Document'))
        self.file_chooser_button = Gtk.Button(label=_('Browse…'))
        self.file_chooser_button.set_valign(Gtk.Align.CENTER)
        self.root_document_entry.add_suffix(self.file_chooser_button)
        settings_group.add(self.root_document_entry)
        # 路径非法时的持续错误行：贴在对应输入行下方，不弹窗、不关对话框。
        self.root_document_error_row = self._make_error_row()
        settings_group.add(self.root_document_error_row)

        self.output_directory_entry = Adw.EntryRow(title=_('Output Directory'))
        self.folder_chooser_button = Gtk.Button(label=_('Browse…'))
        self.folder_chooser_button.set_valign(Gtk.Align.CENTER)
        self.output_directory_entry.add_suffix(self.folder_chooser_button)
        settings_group.add(self.output_directory_entry)
        self.output_directory_error_row = self._make_error_row()
        settings_group.add(self.output_directory_error_row)

        # 用户一改动字段就清掉旧错误提示，避免过期文案挂在界面上。
        self.root_document_entry.connect(
            'changed',
            lambda entry: self.root_document_error_row.set_visible(False))
        self.output_directory_entry.connect(
            'changed',
            lambda entry: self.output_directory_error_row.set_visible(False))

        self.interpreter_combo = IdComboRow((
            (None, _('Follow global default')),
            ('pdflatex', 'PDFLaTeX'),
            ('xelatex', 'XeLaTeX'),
            ('lualatex', 'LuaLaTeX'),
            ('tectonic', 'Tectonic'),
            ('phitex', 'PhiTeX'),
        ))
        self.interpreter_combo.set_title(_('Interpreter'))
        settings_group.add(self.interpreter_combo)

        self.phitex_engine_combo = IdComboRow((
            (None, _('Follow global default')),
            ('auto', _('Automatic (from document)')),
            ('pdflatex', 'PDFLaTeX'),
            ('xelatex', 'XeLaTeX'),
        ))
        self.phitex_engine_combo.set_title(_('PhiTeX Engine'))
        settings_group.add(self.phitex_engine_combo)

        self.bib_backend_combo = IdComboRow((
            (None, _('Automatic')),
            ('bibtex', 'BibTeX'),
            ('biber', 'Biber'),
        ))
        self.bib_backend_combo.set_title(_('Bibliography Backend'))
        settings_group.add(self.bib_backend_combo)

        self.additional_arguments_entry = Adw.EntryRow(title=_('Additional Arguments'))
        self.additional_arguments_entry.set_tooltip_text('-draftmode --shell-escape …')
        settings_group.add(self.additional_arguments_entry)

        self.latexmk_switch = Adw.SwitchRow(title=_('Runs LaTeX Repeatedly (latexmk)'))
        self.latexmk_reset_button = self._make_reset_button()
        self.latexmk_switch.add_suffix(self.latexmk_reset_button)
        settings_group.add(self.latexmk_switch)

        self.cleanup_switch = Adw.SwitchRow(title=_('Clean up Build Files'))
        self.cleanup_reset_button = self._make_reset_button()
        self.cleanup_switch.add_suffix(self.cleanup_reset_button)
        settings_group.add(self.cleanup_switch)

        # Shell escape 有三档（关闭/受限/完全开放），开关表达不了「受限」，
        # 因此用下拉并显式提供跟随全局。
        self.shell_mode_combo = IdComboRow((
            (None, _('Follow global default')),
            ('disable', _('Disable')),
            ('restricted', _('Restricted')),
            ('enable', _('Enable')),
        ))
        self.shell_mode_combo.set_title(_('Shell Escape'))
        settings_group.add(self.shell_mode_combo)

        # ---- 任务序列 ----
        tasks_group = Adw.PreferencesGroup()
        tasks_group.set_title(_('Build Tasks (in Order)'))

        tasks_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=UIZoomManager.scale_px(6))
        self.tasks_list_box = Gtk.ListBox()
        self.tasks_list_box.set_selection_mode(Gtk.SelectionMode.NONE)
        self.tasks_list_box.add_css_class('boxed-list')
        tasks_box.append(self.tasks_list_box)

        add_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=UIZoomManager.scale_px(6))
        # 原生 GTK4 下拉按钮（Gtk.DropDown）：裸 Adw.ComboRow 在列表外
        # 只会渲染成无标题的浮动行，观感不是下拉控件。
        self.task_add_combo = TextDropDown()
        self.task_add_combo.set_hexpand(True)
        self.task_add_button = Gtk.Button(label=_('Add Task'))
        # 行内添加按钮不用 suggested：主确认 Save 是全弹窗唯一的
        # suggested-action（docs/ui-guidelines.md §6.2）。
        add_box.append(self.task_add_combo)
        add_box.append(self.task_add_button)
        tasks_box.append(add_box)
        tasks_group.add(tasks_box)

        prefs.add(profiles_group)
        prefs.add(settings_group)
        prefs.add(tasks_group)
        self.topbox.append(prefs)

    # ---- 逐项恢复继承 ----

    def _make_reset_button(self):
        '''开关行的「恢复全局默认」后缀按钮，仅在项目覆盖时显示。'''
        button = Gtk.Button(icon_name='edit-undo-symbolic')
        button.set_valign(Gtk.Align.CENTER)
        button.set_has_frame(False)
        button.add_css_class('flat')
        button.set_visible(False)
        button.set_tooltip_text(_('Use the global default'))
        button.update_property(
            [Gtk.AccessibleProperty.LABEL], [_('Use the global default')])
        return button

    # ---- 文件/文件夹选择（复用标准文件选择器，杜绝任意脚本） ----

    def run_file_chooser(self, callback, title, select_folder):
        dialog = Gtk.FileDialog(title=title)
        # parent 形参须为 Gtk.Window：self 是 Adw.Dialog，运行期会抛
        # "Expected Gtk.Window, but got ..."（见 DialogView 基类注释）。
        if not select_folder:
            # 根文档选择限定 .tex，与其他文件选择入口一致。
            tex_filter = Gtk.FileFilter()
            tex_filter.add_pattern('*.tex')
            tex_filter.set_name(_('LaTeX Files'))
            filters = Gio.ListStore.new(Gtk.FileFilter)
            filters.append(tex_filter)
            dialog.set_filters(filters)
            dialog.set_default_filter(tex_filter)
        if select_folder:
            dialog.select_folder(self.main_window, None,
                lambda d, res: self._on_chooser_done(d, res, callback, True))
        else:
            dialog.open(self.main_window, None,
                lambda d, res: self._on_chooser_done(d, res, callback, False))

    def _on_chooser_done(self, dialog, result, callback, is_folder):
        try:
            if is_folder:
                file = dialog.select_folder_finish(result)
            else:
                file = dialog.open_finish(result)
        except Exception:
            return
        if file is not None:
            callback(file.get_path())

    def show_rename_dialog(self, current_name, callback):
        dialog = Adw.AlertDialog(heading=_('Rename Profile'))
        entry = Gtk.Entry(text=current_name)
        entry.set_activates_default(True)
        entry.connect('realize', lambda e: e.select_region(0, -1))
        dialog.set_extra_child(entry)
        dialog.add_response('cancel', _('Cancel'))
        dialog.add_response('rename', _('Rename'))
        dialog.set_response_appearance('rename', Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response('rename')
        dialog.set_close_response('cancel')
        dialog.choose(self, None, lambda d, res: self._on_rename_response(
            d, res, entry, callback))

    def _on_rename_response(self, dialog, result, entry, callback):
        try:
            response = dialog.choose_finish(result)
        except Exception:
            return
        if response == 'rename':
            callback(entry.get_text())

    def show_confirm_delete(self, name, callback):
        dialog = Adw.AlertDialog(
            heading=_('Delete Profile?'),
            body=_('The profile «{}» will be removed').format(name))
        dialog.add_response('cancel', _('Cancel'))
        dialog.add_response('delete', _('Delete'))
        dialog.set_response_appearance('delete', Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_close_response('cancel')
        dialog.choose(self, None, lambda d, res: self._on_confirm_delete_response(
            d, res, callback))

    def _on_confirm_delete_response(self, dialog, result, callback):
        try:
            response = dialog.choose_finish(result)
        except Exception:
            return
        if response == 'delete':
            callback()

    # ---- 路径字段的行内错误 ----------------------------------------------

    def _make_error_row(self):
        '''字段下方的持续错误行：默认隐藏，出错时显示红字说明。'''
        row = Adw.ActionRow()
        row.set_activatable(False)
        row.add_css_class('error')
        row.set_visible(False)
        return row

    def show_path_errors(self, errors):
        '''在对应路径行下方显示（或清除）错误说明。

        `errors` 是 {字段: 文案}：字段名取 'root_document' 与
        'output_directory'。错误持续显示直到用户改字段或保存成功，
        焦点落在第一个出错的字段上，便于直接修改。
        '''
        rows = (
            ('root_document', self.root_document_entry,
             self.root_document_error_row),
            ('output_directory', self.output_directory_entry,
             self.output_directory_error_row),
        )
        for key, entry, row in rows:
            message = errors.get(key)
            # 错误行标题按 markup 解析，文案里可能有用户路径，需转义。
            row.set_title(escape_markup(message) if message else '')
            row.set_visible(bool(message))
        for key, entry, row in rows:
            if errors.get(key):
                entry.grab_focus()
                break

    def show_message(self, text):
        # 非模态反馈按规范走 toast（不弹 AlertDialog 打断）。
        toast = Adw.Toast.new(text)
        toast.set_timeout(5)
        self.toast_overlay.add_toast(toast)
