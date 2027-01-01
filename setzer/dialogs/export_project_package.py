#!/usr/bin/env python3
# coding: utf-8

'''User-facing safe export of a LaTeX project's source package.'''

import os

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gio, GLib, Gtk

from setzer.app.ui_zoom import UIZoomManager

from setzer.helpers.ellipsize import ellipsize_row_title
from setzer.helpers import path as path_helpers
from setzer.project.package_export import (
    ProjectPackageExporter, find_unsaved_package_documents)


class ExportProjectPackageDialog:

    def __init__(self, main_window, workspace):
        self.main_window = main_window
        self.workspace = workspace
        self._context = None

    def run(self, document):
        if document is None or document.get_filename() is None:
            self._show_toast(_('Save a LaTeX document before exporting its project'))
            return
        exporter = ProjectPackageExporter(document.get_filename())
        context = {'exporter': exporter}
        self._context = context
        unsaved = find_unsaved_package_documents(
            self.workspace.get_all_documents(), exporter.project_root)
        if unsaved:
            self._ask_about_unsaved(context, unsaved)
        else:
            self._show_missing_dependencies(context)

    def _ask_about_unsaved(self, context, documents):
        dialog = Adw.AlertDialog(
            heading=_('Unsaved Changes in Project'),
            body=_('The ZIP contains the last saved versions of project files. '
                   'Save these documents before exporting, or continue without '
                   'their unsaved changes?'))
        dialog.set_extra_child(self._build_file_list(
            documents, lambda document: document.get_filename(),
            context['exporter'].project_root))
        dialog.add_response('cancel', _('Cancel'))
        dialog.add_response('export_saved', _('Export Saved Versions'))
        dialog.add_response('save', _('Save and Export'))
        dialog.set_response_appearance('save', Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response('save')
        dialog.set_close_response('cancel')
        dialog.choose(
            self.main_window, None,
            lambda alert, result: self._on_unsaved_response(
                alert, result, context))

    def _on_unsaved_response(self, dialog, result, context):
        try:
            response = dialog.choose_finish(result)
        except GLib.Error:
            self._finish_context(context)
            return
        if response == 'save':
            documents = find_unsaved_package_documents(
                self.workspace.get_all_documents(),
                context['exporter'].project_root)
            self.workspace.actions._save_documents_sequentially(
                documents,
                lambda success: self._on_documents_saved(context, success))
        elif response == 'export_saved':
            self._show_missing_dependencies(context)
        else:
            self._finish_context(context)

    def _on_documents_saved(self, context, success):
        if success:
            # 保存可能让新写入的 \input / \includegraphics 第一次出现在磁盘上，
            # 必须重新扫描，不能沿用保存前的依赖计划。
            self._show_missing_dependencies(context)
        else:
            self._finish_context(context)

    def _show_missing_dependencies(self, context):
        exporter = context['exporter']
        plan = exporter.create_plan()
        context['plan'] = plan
        if not plan.missing_files:
            self._choose_destination(context)
            return

        count = len(plan.missing_files)
        body = ngettext(
            'This missing dependency will be recorded in MANIFEST.json but '
            'not included in the package:',
            'These {count} missing dependencies will be recorded in '
            'MANIFEST.json but not included in the package:',
            count).format(count=count)
        dialog = Adw.AlertDialog(
            heading=ngettext(
                'Missing Project Dependency',
                'Missing Project Dependencies', count),
            body=body)
        dialog.set_extra_child(self._build_file_list(
            plan.missing_files, lambda filename: filename, plan.project_root))
        dialog.add_response('cancel', _('Cancel'))
        dialog.add_response('continue', _('Continue Export…'))
        dialog.set_response_appearance(
            'continue', Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response('continue')
        dialog.set_close_response('cancel')
        dialog.choose(
            self.main_window, None,
            lambda alert, result: self._on_missing_response(
                alert, result, context))

    def _on_missing_response(self, dialog, result, context):
        try:
            response = dialog.choose_finish(result)
        except GLib.Error:
            self._finish_context(context)
            return
        if response == 'continue':
            self._choose_destination(context)
        else:
            self._finish_context(context)

    def _choose_destination(self, context):
        plan = context['plan']
        dialog = Gtk.FileDialog()
        dialog.set_modal(True)
        dialog.set_title(_('Export Project Package As…'))
        dialog.set_initial_name(plan.archive_root + '.zip')
        dialog.set_initial_folder(Gio.File.new_for_path(plan.project_root))
        zip_filter = Gtk.FileFilter()
        zip_filter.add_mime_type('application/zip')
        zip_filter.add_pattern('*.zip')
        zip_filter.set_name(_('ZIP Archives'))
        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(zip_filter)
        dialog.set_filters(filters)
        dialog.set_default_filter(zip_filter)
        dialog.save(
            self.main_window, None,
            lambda file_dialog, result: self._on_response(
                file_dialog, result, context))

    def _on_response(self, dialog, result, context):
        try:
            destination = dialog.save_finish(result)
        except GLib.Error:
            self._finish_context(context)
            return
        if destination is None:
            self._finish_context(context)
            return
        try:
            context['exporter'].export(destination.get_path(), context['plan'])
        except FileExistsError:
            self._show_toast(_('A file with that name already exists; choose a new name'))
        except Exception as error:
            self._show_toast(_('Could not export project package: {error}').format(
                error=str(error)))
        finally:
            self._finish_context(context)
        # 导出成功不弹 toast：选择器关闭即完成确认（「非必要不打扰」）。

    def _build_file_list(self, items, filename_getter, project_root):
        listbox = Gtk.ListBox()
        listbox.set_selection_mode(Gtk.SelectionMode.NONE)
        listbox.add_css_class('boxed-list')
        for item in items:
            filename = filename_getter(item)
            try:
                label = os.path.relpath(filename, project_root)
            except ValueError:
                label = filename
            row = Adw.ActionRow()
            row.set_title(label)
            row.set_tooltip_text(path_helpers.collapse_home(filename))
            row.set_activatable(False)
            ellipsize_row_title(row)
            listbox.append(row)

        scrolled = Gtk.ScrolledWindow()
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scrolled.set_propagate_natural_height(True)
        scrolled.set_max_content_height(UIZoomManager.scale_px(260))
        scrolled.set_child(listbox)
        return scrolled

    def _finish_context(self, context):
        if self._context is context:
            self._context = None
        context.clear()

    def _show_toast(self, message):
        toast = Adw.Toast.new(message)
        toast.set_timeout(5)
        self.main_window.toast_overlay.add_toast(toast)
