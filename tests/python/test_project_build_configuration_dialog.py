#!/usr/bin/env python3
# coding: utf-8

'''构建配置对话框的路径校验契约。

项目外的路径存不进去：保存前必须就地报错并保持对话框打开，不能把字段
悄悄清空（= 跟随全局默认）后照常关闭——用户会以为刚选的路径生效了，
却看不到任何原因。
'''

import builtins
import json
import os
import sys
import tempfile
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO)

builtins._ = lambda s: s

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gdk, Gtk

gtk_ready = False
try:
    Gtk.init()
    gtk_ready = Gdk.Display.get_default() is not None
except Exception:
    gtk_ready = False

if gtk_ready:
    Adw.init()
    from setzer.app.service_locator import ServiceLocator
    from setzer.dialogs.project_build_configuration import (
        ProjectBuildConfigurationDialog)
    from setzer.dialogs.project_build_configuration_viewgtk import (
        ProjectBuildConfigurationView)


class _FakeSettings:
    '''ServiceLocator 需要的最小设置接口。'''

    def get_value(self, section, key):
        return None


class _FakeWorkspace:
    def __init__(self):
        self.invalidated = 0

    def invalidate_project_root_cache(self):
        self.invalidated += 1


class _FakeBuildSystem:
    def __init__(self):
        self.change_codes = []

    def add_change_code(self, code):
        self.change_codes.append(code)


class _FakeDocument:
    def __init__(self, filename):
        self.filename = filename
        self.build_system = _FakeBuildSystem()


@unittest.skipUnless(gtk_ready, 'GTK display not available')
class ProjectBuildConfigurationDialogTest(unittest.TestCase):

    def setUp(self):
        self._saved_settings = ServiceLocator.settings
        self._saved_workspace = ServiceLocator.workspace
        ServiceLocator.settings = _FakeSettings()
        ServiceLocator.workspace = _FakeWorkspace()

    def tearDown(self):
        ServiceLocator.settings = self._saved_settings
        ServiceLocator.workspace = self._saved_workspace

    def _dialog(self, project):
        document = _FakeDocument(os.path.join(project, 'main.tex'))
        return ProjectBuildConfigurationDialog(None, document)

    def _config_path(self, project):
        return os.path.join(project, '.neosetzer', 'build.json')

    def _spy_close(self, dialog):
        '''记录对话框是否被关闭。'''
        calls = []
        dialog.view.close = lambda: calls.append(True)
        return calls

    def test_outside_root_document_blocks_save_and_reports_in_place(self):
        with tempfile.TemporaryDirectory() as project:
            dialog = self._dialog(project)
            closed = self._spy_close(dialog)
            dialog.view.root_document_entry.set_text('/etc/passwd')
            dialog.on_save_button_clicked(None)
            # 对话框保持打开，没有落盘。
            self.assertEqual(closed, [])
            self.assertFalse(os.path.isfile(self._config_path(project)))
            # 错误就地显示在对应输入行下方。
            row = dialog.view.root_document_error_row
            self.assertTrue(row.get_visible())
            self.assertIn('project folder', row.get_title())
            # 字段没有被悄悄清空：原值仍在 profile 里（会话内不丢内容）。
            self.assertEqual(
                dialog._selected_profile()['root_document'], '/etc/passwd')

    def test_outside_output_directory_blocks_save_and_reports_in_place(self):
        with tempfile.TemporaryDirectory() as project:
            dialog = self._dialog(project)
            closed = self._spy_close(dialog)
            outside = os.path.join(tempfile.gettempdir(), 'outside-build')
            dialog.view.output_directory_entry.set_text(outside)
            dialog.on_save_button_clicked(None)
            self.assertEqual(closed, [])
            self.assertFalse(os.path.isfile(self._config_path(project)))
            row = dialog.view.output_directory_error_row
            self.assertTrue(row.get_visible())
            self.assertIn('project folder', row.get_title())

    def test_root_document_must_be_a_tex_file(self):
        with tempfile.TemporaryDirectory() as project:
            dialog = self._dialog(project)
            closed = self._spy_close(dialog)
            dialog.view.root_document_entry.set_text('main.txt')
            dialog.on_save_button_clicked(None)
            self.assertEqual(closed, [])
            self.assertFalse(os.path.isfile(self._config_path(project)))
            row = dialog.view.root_document_error_row
            self.assertTrue(row.get_visible())
            self.assertIn('.tex', row.get_title())

    def test_valid_project_path_saves_and_closes(self):
        with tempfile.TemporaryDirectory() as project:
            dialog = self._dialog(project)
            closed = self._spy_close(dialog)
            dialog.view.root_document_entry.set_text(
                os.path.join(project, 'main.tex'))
            dialog.on_save_button_clicked(None)
            # 合法选择照常保存并关闭。
            self.assertEqual(closed, [True])
            self.assertTrue(os.path.isfile(self._config_path(project)))
            with open(self._config_path(project), encoding='utf-8') as file:
                payload = json.load(file)
            self.assertEqual(payload['profiles'][0]['root_document'],
                             'main.tex')

    def test_non_buildable_document_saves_and_closes(self):
        with tempfile.TemporaryDirectory() as project:
            dialog = self._dialog(project)
            del dialog.document.build_system
            closed = self._spy_close(dialog)
            dialog.view.root_document_entry.set_text(
                os.path.join(project, 'main.tex'))
            dialog.on_save_button_clicked(None)
            self.assertEqual(closed, [True])
            self.assertTrue(os.path.isfile(self._config_path(project)))

    def test_rename_keeps_unsaved_ui_edits(self):
        with tempfile.TemporaryDirectory() as project:
            dialog = self._dialog(project)
            old_name = dialog.selected_name
            dialog.view.root_document_entry.set_text('main.tex')
            dialog.view.additional_arguments_entry.set_text('-shell-escape')
            dialog._do_rename('renamed')
            # 改名后仍选中该 profile，界面与数据都保留刚才的修改。
            self.assertEqual(dialog.selected_name, 'renamed')
            self.assertIsNotNone(dialog._selected_profile())
            self.assertEqual(dialog.view.root_document_entry.get_text(),
                             'main.tex')
            self.assertEqual(
                dialog.view.additional_arguments_entry.get_text(),
                '-shell-escape')
            profile = dialog._selected_profile()
            self.assertEqual(profile['name'], 'renamed')
            self.assertEqual(profile['root_document'], 'main.tex')
            self.assertEqual(profile['additional_arguments'],
                             ('-shell-escape',))
            self.assertNotEqual(old_name, 'renamed')

    def test_duplicate_copies_unsaved_ui_edits(self):
        with tempfile.TemporaryDirectory() as project:
            dialog = self._dialog(project)
            dialog.view.root_document_entry.set_text('main.tex')
            dialog.on_duplicate_profile(None)
            self.assertEqual(len(dialog.profiles), 2)
            self.assertNotEqual(dialog.profiles[1]['name'],
                                dialog.profiles[0]['name'])
            copy = dialog._selected_profile()
            self.assertEqual(copy['name'], dialog.profiles[1]['name'])
            self.assertEqual(copy['root_document'], 'main.tex')

    def test_phitex_engine_override_and_inheritance_roundtrip(self):
        with tempfile.TemporaryDirectory() as project:
            dialog = self._dialog(project)
            # 全局默认 auto（FakeSettings 返回 None → 回落 auto）。
            self.assertEqual(dialog._global_phitex_engine(), 'auto')
            dialog.view.phitex_engine_combo.set_active_id('xelatex')
            dialog._commit_selected_profile()
            self.assertEqual(dialog._selected_profile()['phitex_engine'],
                             'xelatex')
            # 选回全局默认值（auto）时落继承 None。
            dialog.view.phitex_engine_combo.set_active_id('auto')
            dialog._commit_selected_profile()
            self.assertIsNone(dialog._selected_profile()['phitex_engine'])
            # 选跟随全局（首项）也落继承 None。
            dialog.view.phitex_engine_combo.set_active_id('pdflatex')
            dialog.view.phitex_engine_combo.set_active_id(None)
            dialog._commit_selected_profile()
            self.assertIsNone(dialog._selected_profile()['phitex_engine'])

    def test_error_row_clears_once_the_field_is_edited(self):
        with tempfile.TemporaryDirectory() as project:
            dialog = self._dialog(project)
            dialog.view.show_path_errors(
                {'root_document': 'The root document must be inside the '
                                  'project folder'})
            self.assertTrue(dialog.view.root_document_error_row.get_visible())
            dialog.view.root_document_entry.set_text('main.tex')
            self.assertFalse(
                dialog.view.root_document_error_row.get_visible())


@unittest.skipUnless(gtk_ready, 'GTK display not available')
class ProjectBuildConfigurationViewTest(unittest.TestCase):

    def test_error_rows_are_hidden_until_an_error_occurs(self):
        view = ProjectBuildConfigurationView(None)
        self.assertFalse(view.root_document_error_row.get_visible())
        self.assertFalse(view.output_directory_error_row.get_visible())
        view.show_path_errors({'output_directory': 'boom'})
        self.assertTrue(view.output_directory_error_row.get_visible())
        self.assertFalse(view.root_document_error_row.get_visible())
        view.show_path_errors({})
        self.assertFalse(view.output_directory_error_row.get_visible())


if __name__ == '__main__':
    unittest.main()
