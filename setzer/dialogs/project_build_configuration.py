#!/usr/bin/env python3
# coding: utf-8

'''Dialog to manage per-project build configuration.

The configuration is organised as **named build profiles**. Each profile holds
a set of build settings (root document, output directory, interpreter, ...) and
an ordered list of *build tasks* (steps). One profile is *active* per project
and is used whenever any document in the project is built.

Only whitelisted, trusted build backends may appear as tasks — this dialog
never lets the user run an arbitrary command or shell script, honouring the
hard constraint that the editor must not execute arbitrary scripts.
'''

import os
import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gtk
from setzer.app.ui_zoom import UIZoomManager

from setzer.project.build_configuration import (
    ProjectBuildConfiguration,
    task_type_label,
    ALLOWED_TASK_TYPES,
    TASK_TYPE_LATEX,
    TASK_TYPE_BIBTEX,
    project_relative_path,
    profile_path_error,
    PATH_ERROR_OUTSIDE,
    PATH_ERROR_EXTENSION,
)
from setzer.app.service_locator import ServiceLocator
from setzer.helpers.interpreter_labels import interpreter_name


# shell escape 三档的严格程度；项目配置只能收紧全局，不能放宽。
_SHELL_MODE_ORDER = {'disable': 0, 'restricted': 1, 'enable': 2}


class ProjectBuildConfigurationDialog():

    def __init__(self, main_window, document=None):
        self.main_window = main_window
        self.settings = ServiceLocator.get_settings()
        self.document = document if document is not None else main_window.close_popovers()
        if self.document == None: return

        configuration = ProjectBuildConfiguration.discover(self.document.filename)
        if configuration is None:
            # 文档不属于任何项目：以文档所在目录为项目根创建配置。
            configuration = ProjectBuildConfiguration(
                os.path.dirname(os.path.abspath(self.document.filename)))
        self.configuration = configuration

        profiles, active = configuration.load_profiles()
        # 深拷贝，避免编辑过程中误改磁盘缓存对象。
        self.profiles = [self._copy_profile(p) for p in profiles]
        self.active_name = active
        self.selected_name = active

        self.view = ProjectBuildConfigurationView(self.main_window)

        self.view.cancel_button.connect('clicked', self.on_cancel_button_clicked)
        self.view.save_button.connect('clicked', self.on_save_button_clicked)
        self.view.file_chooser_button.connect('clicked', self.on_file_chooser_button_clicked)
        self.view.folder_chooser_button.connect('clicked', self.on_folder_chooser_button_clicked)

        self._build_profile_ui()
        self._select_profile(self.selected_name)

    def present(self):
        # Adw.Dialog 以 present() 模态呈现（替代旧 Adw.Window + show()）。
        self.view.present(self.main_window)

    # ---- 数据工具 ---------------------------------------------------------

    @staticmethod
    def _empty_profile(name):
        # 可继承项一律留空（None）：新建 profile 默认跟随全局偏好，而不是
        # 把创建那一刻的取值固化成项目覆盖。
        return {
            'name': name,
            'root_document': None,
            'output_directory': None,
            'interpreter': None,
            'phitex_engine': None,
            'use_latexmk': None,
            'cleanup_build_files': None,
            'shell_mode': None,
            'bibliography_backend': None,
            'additional_arguments': (),
            'tasks': [TASK_TYPE_LATEX],
        }

    @staticmethod
    def _copy_profile(profile):
        copy = dict(profile)
        # 缺失配置时 load_profiles() 返回各键为 None 的占位 profile，
        # 此处须容忍 None（不能依赖 .get 的缺省值——键存在但值为 None）。
        copy['phitex_engine'] = profile.get('phitex_engine')
        copy['additional_arguments'] = tuple(profile.get('additional_arguments') or ())
        copy['tasks'] = list(profile.get('tasks') or [TASK_TYPE_LATEX])
        return copy

    def _find_profile(self, name):
        for profile in self.profiles:
            if profile['name'] == name:
                return profile
        return None

    def _selected_profile(self):
        return self._find_profile(self.selected_name)

    # ---- 继承（跟随全局默认）---------------------------------------------

    def _global_interpreter(self):
        return (self.settings.get_value('preferences', 'latex_interpreter')
                or 'pdflatex')

    def _global_bool(self, preference_key):
        return bool(self.settings.get_value('preferences', preference_key))

    def _global_shell_mode(self):
        value = self.settings.get_value(
            'preferences', 'build_option_system_commands')
        return value if value in _SHELL_MODE_ORDER else 'disable'

    def _global_phitex_engine(self):
        value = self.settings.get_value('preferences', 'phitex_engine')
        return value if value in ('auto', 'pdflatex', 'xelatex') else 'auto'

    @staticmethod
    def _phitex_engine_label(value):
        return {
            'auto': _('Automatic (from document)'),
            'pdflatex': 'PDFLaTeX',
            'xelatex': 'XeLaTeX',
        }.get(value, value)

    @staticmethod
    def _shell_mode_label(value):
        return {
            'disable': _('Disable'),
            'restricted': _('Restricted'),
            'enable': _('Enable'),
        }.get(value, value)

    @staticmethod
    def _flag_label(value):
        return _('On') if value else _('Off')

    def _display_switch_value(self, profile, profile_key):
        '''开关行展示的是生效值：未覆盖时取全局值。'''
        value = profile.get(profile_key)
        return self._global_bool(profile_key) if value is None else bool(value)

    def _switch_override(self, switch, preference_key):
        '''与全局值相同的开关不写成项目覆盖。'''
        return self._value_override(
            switch.get_active(), self._global_bool(preference_key))

    @staticmethod
    def _value_override(value, global_value):
        '''Normalize "same as global" to inheritance (None).'''
        if value is None or value == global_value:
            return None
        return value

    def _refresh_inheritance_states(self):
        for field in ('interpreter', 'phitex_engine', 'use_latexmk',
                      'cleanup_build_files', 'shell_mode'):
            self._refresh_inheritance_state(field)

    def _refresh_inheritance_state(self, field):
        '''把当前行是「跟随全局」还是「项目覆盖」写进副标题。'''
        if field == 'interpreter':
            row = self.view.interpreter_combo
            global_label = interpreter_name(self._global_interpreter())
            if row.get_active_id() is None:
                row.set_subtitle(_('Global default: {value}').format(
                    value=global_label))
            else:
                row.set_subtitle(_('Project override (global: {value})').format(
                    value=global_label))
        elif field == 'phitex_engine':
            row = self.view.phitex_engine_combo
            global_label = self._phitex_engine_label(
                self._global_phitex_engine())
            if row.get_active_id() is None:
                row.set_subtitle(_('Global default: {value}').format(
                    value=global_label))
            else:
                row.set_subtitle(_('Project override (global: {value})').format(
                    value=global_label))
        elif field == 'use_latexmk':
            self._refresh_switch_state(
                self.view.latexmk_switch, self.view.latexmk_reset_button,
                'use_latexmk')
        elif field == 'cleanup_build_files':
            self._refresh_switch_state(
                self.view.cleanup_switch, self.view.cleanup_reset_button,
                'cleanup_build_files')
        elif field == 'shell_mode':
            row = self.view.shell_mode_combo
            global_mode = self._global_shell_mode()
            global_label = self._shell_mode_label(global_mode)
            selected = row.get_active_id()
            if selected is None:
                row.set_subtitle(_('Global default: {value}').format(
                    value=global_label))
            elif (_SHELL_MODE_ORDER.get(selected, 0)
                  > _SHELL_MODE_ORDER[global_mode]):
                # 构建时项目配置只能收紧全局；选了更宽的档位不会生效，
                # 副标题直接说明，免得用户以为设置被忽略。
                row.set_subtitle(_(
                    'Project override — limited to {value} by the global '
                    'setting').format(value=global_label))
            else:
                row.set_subtitle(_('Project override (global: {value})').format(
                    value=global_label))

    def _refresh_switch_state(self, switch, reset_button, preference_key):
        global_value = self._global_bool(preference_key)
        if switch.get_active() == global_value:
            switch.set_subtitle(_('Global default: {value}').format(
                value=self._flag_label(global_value)))
            reset_button.set_visible(False)
        else:
            switch.set_subtitle(_('Project override (global: {value})').format(
                value=self._flag_label(global_value)))
            reset_button.set_visible(True)
            reset_button.set_sensitive(True)

    def _reset_switch(self, field):
        if field == 'use_latexmk':
            self.view.latexmk_switch.set_active(
                self._global_bool('use_latexmk'))
        elif field == 'cleanup_build_files':
            self.view.cleanup_switch.set_active(
                self._global_bool('cleanup_build_files'))

    # ---- Profile 列表 UI --------------------------------------------------

    def _build_profile_ui(self):
        self.view.profile_combo.remove_all()
        for profile in self.profiles:
            self.view.profile_combo.append_text(profile['name'])
        self.view.profile_combo.connect('changed', self.on_profile_combo_changed)
        self.view.add_button.connect('clicked', self.on_add_profile)
        self.view.duplicate_button.connect('clicked', self.on_duplicate_profile)
        self.view.rename_button.connect('clicked', self.on_rename_profile)
        self.view.delete_button.connect('clicked', self.on_delete_profile)
        self.view.active_button.connect('clicked', self.on_set_active)

        self.view.task_add_combo.remove_all()
        for task_type in sorted(ALLOWED_TASK_TYPES):
            self.view.task_add_combo.append_text(task_type_label(task_type))
        self.view.task_add_combo.set_active(0)
        self.view.task_add_button.connect('clicked', self.on_add_task)

        # 可继承项：改动后立即刷新副标题里「跟随全局 / 项目覆盖」的说明与
        # 恢复按钮状态。这里只刷新展示，不写回 profile（保存时才读取 UI）。
        self.view.interpreter_combo.connect(
            'notify::selected',
            lambda *args: self._refresh_inheritance_state('interpreter'))
        self.view.phitex_engine_combo.connect(
            'notify::selected',
            lambda *args: self._refresh_inheritance_state('phitex_engine'))
        self.view.shell_mode_combo.connect(
            'notify::selected',
            lambda *args: self._refresh_inheritance_state('shell_mode'))
        self.view.latexmk_switch.connect(
            'notify::active',
            lambda *args: self._refresh_inheritance_state('use_latexmk'))
        self.view.cleanup_switch.connect(
            'notify::active',
            lambda *args: self._refresh_inheritance_state(
                'cleanup_build_files'))
        self.view.latexmk_reset_button.connect(
            'clicked', lambda *args: self._reset_switch('use_latexmk'))
        self.view.cleanup_reset_button.connect(
            'clicked', lambda *args: self._reset_switch('cleanup_build_files'))

        self._refresh_active_button()

    def _refresh_active_button(self):
        is_active = self.selected_name == self.active_name
        self.view.active_button.set_sensitive(not is_active)
        self.view.active_button.set_label(
            _('Active') if is_active else _('Set Active'))

    def _select_profile(self, name):
        # 切换前先把当前选中 profile 的 UI 改动写回，避免编辑 A 后切到 B 时
        # A 的未保存修改被无声丢弃（data-loss bug）。
        if name != self.selected_name and self._selected_profile() is not None:
            self._commit_selected_profile()
        self.selected_name = name
        index = 0
        for i, profile in enumerate(self.profiles):
            if profile['name'] == name:
                index = i
                break
        self.view.profile_combo.set_active(index)
        profile = self._selected_profile()
        if profile is None:
            return
        self.view.root_document_entry.set_text(profile.get('root_document') or '')
        self.view.output_directory_entry.set_text(profile.get('output_directory') or '')
        # None 在组合框中对应首项「Follow global default」。
        self.view.interpreter_combo.set_active_id(profile.get('interpreter'))
        self.view.phitex_engine_combo.set_active_id(profile.get('phitex_engine'))
        self.view.additional_arguments_entry.set_text(
            ' '.join(profile.get('additional_arguments') or ()))
        self.view.latexmk_switch.set_active(
            self._display_switch_value(profile, 'use_latexmk'))
        self.view.cleanup_switch.set_active(
            self._display_switch_value(profile, 'cleanup_build_files'))
        self.view.shell_mode_combo.set_active_id(profile.get('shell_mode'))
        bib_backend = profile.get('bibliography_backend')
        # 旧文件可能保存 'auto'（与构建器的自动检测同义），UI 里归并到
        # 首项「自动」，再次保存时不再写成项目覆盖。
        if bib_backend == 'auto':
            bib_backend = None
        self.view.bib_backend_combo.set_active_id(bib_backend)
        self._refresh_inheritance_states()
        self._refresh_tasks(profile)
        # 切回来的 profile 可能带着一个还没修好的非法路径：重新就地报错。
        self.view.show_path_errors(self._current_path_errors())
        self._refresh_active_button()
        self._refresh_delete_sensitivity()

    def _refresh_delete_sensitivity(self):
        # 至少保留一个 profile。
        self.view.delete_button.set_sensitive(len(self.profiles) > 1)

    def _refresh_tasks(self, profile):
        list_box = self.view.tasks_list_box
        while list_box.get_first_child() is not None:
            list_box.remove(list_box.get_first_child())
        for position, task in enumerate(profile['tasks']):
            row = self._make_task_row(task, position, profile)
            list_box.append(row)

    def _make_task_row(self, task, position, profile):
        row = Adw.ActionRow()
        row.set_title(task_type_label(task))
        row.set_activatable(False)

        # 行内操作按钮：Adwaita 标准符号图标（go-up/down + window-close），
        # flat 无边框样式与 page_build_system 的行内删除按钮一致。
        up = Gtk.Button(icon_name='go-up-symbolic')
        up.set_tooltip_text(_('Move Up'))
        up.update_property([Gtk.AccessibleProperty.LABEL], [_('Move Up')])
        up.connect('clicked', lambda b: self._move_task(profile, position, -1))
        down = Gtk.Button(icon_name='go-down-symbolic')
        down.set_tooltip_text(_('Move Down'))
        down.update_property([Gtk.AccessibleProperty.LABEL], [_('Move Down')])
        down.connect('clicked', lambda b: self._move_task(profile, position, 1))
        remove = Gtk.Button(icon_name='window-close-symbolic')
        remove.set_tooltip_text(_('Remove Task'))
        remove.update_property([Gtk.AccessibleProperty.LABEL], [_('Remove Task')])
        remove.connect('clicked', lambda b: self._remove_task(profile, position))
        for button in (up, down, remove):
            button.set_has_frame(False)
            button.set_valign(Gtk.Align.CENTER)
            button.add_css_class('flat')

        up.set_sensitive(position > 0)
        down.set_sensitive(position < len(profile['tasks']) - 1)
        # 空任务列表存盘时会被 _validate_tasks 还原成默认 latex 步：既然
        # 不允许为空，就在 UI 上挡住最后一项，而不是保存后悄悄加回来。
        remove.set_sensitive(len(profile['tasks']) > 1)

        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=UIZoomManager.scale_px(4))
        box.append(up)
        box.append(down)
        box.append(remove)
        row.add_suffix(box)
        return row

    # ---- Profile 操作回调 -------------------------------------------------

    def on_profile_combo_changed(self, combo):
        text = combo.get_active_text()
        if text:
            self._select_profile(text)

    def on_add_profile(self, button):
        base = _('New profile')
        name = base
        index = 1
        existing = {p['name'] for p in self.profiles}
        while name in existing:
            index += 1
            name = f'{base} {index}'
        profile = self._empty_profile(name)
        profile['tasks'] = [TASK_TYPE_LATEX, TASK_TYPE_BIBTEX, TASK_TYPE_LATEX, TASK_TYPE_LATEX]
        self.profiles.append(profile)
        self.view.profile_combo.append_text(name)
        self._select_profile(name)
        self._refresh_delete_sensitivity()

    def on_duplicate_profile(self, button):
        if self._selected_profile() is None:
            return
        # 复制的是当前界面上的配置（含尚未保存的修改），先写回再拷贝。
        self._commit_selected_profile()
        source = self._selected_profile()
        base = source['name'] + ' ' + _('copy')
        name = base
        index = 1
        existing = {p['name'] for p in self.profiles}
        while name in existing:
            index += 1
            name = f'{base} {index}'
        copy = self._copy_profile(source)
        copy['name'] = name
        self.profiles.append(copy)
        self.view.profile_combo.append_text(name)
        self._select_profile(name)
        self._refresh_delete_sensitivity()

    def on_rename_profile(self, button):
        profile = self._selected_profile()
        if profile is None:
            return
        self.view.show_rename_dialog(profile['name'], self._do_rename)

    def _do_rename(self, new_name):
        new_name = (new_name or '').strip()
        if not new_name or new_name == self.selected_name:
            return
        existing = {p['name'] for p in self.profiles}
        if new_name in existing:
            self.view.show_message(_('A profile with this name already exists'))
            return
        if self._selected_profile() is None:
            return
        # 改名前先把界面上的未保存修改写回当前 profile：改名后 selected_name
        # 已是旧名、找不到该 profile，_select_profile 里的提交会空转，随后
        # 按旧数据重载界面把刚输入的内容还原（data-loss bug）。
        self._commit_selected_profile()
        profile = self._selected_profile()
        old_name = profile['name']
        profile['name'] = new_name
        if self.active_name == old_name:
            self.active_name = new_name
        self.selected_name = new_name
        # 重建下拉列表文本。
        self.view.profile_combo.remove_all()
        for p in self.profiles:
            self.view.profile_combo.append_text(p['name'])
        self._select_profile(new_name)

    def on_delete_profile(self, button):
        if len(self.profiles) <= 1:
            return
        profile = self._selected_profile()
        if profile is None:
            return
        self.view.show_confirm_delete(profile['name'], self._do_delete)

    def _do_delete(self):
        name = self.selected_name
        self.profiles = [p for p in self.profiles if p['name'] != name]
        if self.active_name == name:
            self.active_name = self.profiles[0]['name']
        self.view.profile_combo.remove_all()
        for p in self.profiles:
            self.view.profile_combo.append_text(p['name'])
        self._select_profile(self.profiles[0]['name'])
        self._refresh_delete_sensitivity()

    def on_set_active(self, button):
        if self.selected_name != self.active_name:
            self.active_name = self.selected_name
            self._refresh_active_button()

    # ---- Task 操作回调 ----------------------------------------------------

    def on_add_task(self, button):
        profile = self._selected_profile()
        if profile is None:
            return
        label = self.view.task_add_combo.get_active_text()
        task = self._task_type_from_label(label)
        if task is None:
            return
        profile['tasks'].append(task)
        self._refresh_tasks(profile)

    def _task_type_from_label(self, label):
        for task_type in ALLOWED_TASK_TYPES:
            if task_type_label(task_type) == label:
                return task_type
        return None

    def _move_task(self, profile, position, direction):
        target = position + direction
        if 0 <= target < len(profile['tasks']):
            profile['tasks'][position], profile['tasks'][target] = (
                profile['tasks'][target], profile['tasks'][position])
            self._refresh_tasks(profile)

    def _remove_task(self, profile, position):
        if 0 <= position < len(profile['tasks']):
            profile['tasks'].pop(position)
            self._refresh_tasks(profile)

    # ---- 字段回调 ---------------------------------------------------------

    def on_file_chooser_button_clicked(self, button):
        def callback(filename):
            if filename != None:
                self.view.root_document_entry.set_text(filename)
                # 选到项目外的文件时立刻就地报错，不等用户点保存。
                self.view.show_path_errors(self._current_path_errors())
        self.view.run_file_chooser(callback, _('Select root document'), False)

    def on_folder_chooser_button_clicked(self, button):
        def callback(foldername):
            if foldername != None:
                self.view.output_directory_entry.set_text(foldername)
                self.view.show_path_errors(self._current_path_errors())
        self.view.run_file_chooser(callback, _('Select output directory'), True)

    # ---- 保存 / 取消 ------------------------------------------------------

    def on_save_button_clicked(self, button):
        # 先把当前 UI 值写入选中 profile。
        errors = self._commit_selected_profile()
        if errors:
            # 项目外（或不合法）的路径存不进去：就地报错并保持对话框打开，
            # 不能把字段悄悄清空后照常关闭——用户会以为刚选的路径生效了。
            self.view.show_path_errors(errors)
            return
        self.configuration.save_profiles(self.profiles, self.active_name)
        workspace = ServiceLocator.get_workspace()
        if workspace is not None:
            workspace.invalidate_project_root_cache()
        # 通知构建系统：生效 profile 可能已变更，刷新 tooltip 等。
        build_system = getattr(self.document, 'build_system', None)
        if build_system is not None:
            build_system.add_change_code('project_profile_changed')
        self.view.close()

    def on_cancel_button_clicked(self, button):
        self.view.close()

    def _commit_selected_profile(self):
        profile = self._selected_profile()
        if profile is None:
            return {}
        # 文件/目录选择器返回绝对路径：合法路径归一为项目相对路径，保证
        # 合法选择不会被保存层丢弃；非法路径原样保留（见 _profile_path_value）。
        profile['root_document'] = self._profile_path_value(
            'root_document',
            self.view.root_document_entry.get_text().strip())
        profile['output_directory'] = self._profile_path_value(
            'output_directory',
            self.view.output_directory_entry.get_text().strip())
        profile['interpreter'] = self._value_override(
            self.view.interpreter_combo.get_active_id(),
            self._global_interpreter())
        profile['phitex_engine'] = self._value_override(
            self.view.phitex_engine_combo.get_active_id(),
            self._global_phitex_engine())
        # 开关/下拉只有真的偏离全局值才落成项目覆盖，其余保持 None（跟随）。
        profile['use_latexmk'] = self._switch_override(
            self.view.latexmk_switch, 'use_latexmk')
        profile['cleanup_build_files'] = self._switch_override(
            self.view.cleanup_switch, 'cleanup_build_files')
        profile['shell_mode'] = self._value_override(
            self.view.shell_mode_combo.get_active_id(),
            self._global_shell_mode())
        profile['bibliography_backend'] = self.view.bib_backend_combo.get_active_id()
        args_text = self.view.additional_arguments_entry.get_text().strip()
        profile['additional_arguments'] = tuple(args_text.split()) if args_text else ()
        return self._current_path_errors()

    # ---- 路径字段校验 -----------------------------------------------------

    def _profile_path_value(self, key, text):
        '''路径字段写回 profile 时的取值。

        合法路径归一为项目相对路径；非法路径（项目外、逃逸链接、非 .tex）
        原样保留，避免切换 profile 时无声丢失用户刚填的内容——保存层仍会
        把它挡掉，对话框里也会就地报错。
        '''
        if not text:
            return None
        if profile_path_error(self.configuration.folder, key, text) is not None:
            return text
        return project_relative_path(self.configuration.folder, text)

    def _current_path_errors(self):
        '''当前界面上路径字段的错误（{字段: 文案}）。'''
        errors = {}
        fields = (
            ('root_document', self.view.root_document_entry),
            ('output_directory', self.view.output_directory_entry),
        )
        for key, entry in fields:
            reason = profile_path_error(self.configuration.folder, key,
                                        entry.get_text().strip())
            if reason is None:
                continue
            message = self._path_error_message(key, reason)
            if message:
                errors[key] = message
        return errors

    def _path_error_message(self, key, reason):
        '''把校验原因翻成给用户看的文案。'''
        if reason == PATH_ERROR_OUTSIDE:
            if key == 'root_document':
                return _('The root document must be inside the project folder')
            return _('The output directory must be inside the project folder')
        if reason == PATH_ERROR_EXTENSION:
            return _('The root document must be a LaTeX (.tex) file')
        return ''


# 延迟导入以避免循环依赖（view 引用 controller 仅在回调中）。
from setzer.dialogs.project_build_configuration_viewgtk import (
    ProjectBuildConfigurationView)
