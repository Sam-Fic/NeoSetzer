#!/usr/bin/env python3
# coding: utf-8

'''Preview-first project-wide search and replacement dialog.'''

import os

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gtk

from setzer.app.ui_zoom import UIZoomManager

from setzer.helpers.text_input_card import create_text_input_card
from setzer.project.search_replace import ProjectSearchReplace


class ProjectSearchReplaceDialog:

    def __init__(self, main_window, workspace):
        self.main_window = main_window
        self.workspace = workspace
        self.plan = None
        self._plan_signature = None
        self.search_service = None
        self._skipped_files = ()
        self._undo_plan = None
        self._undo_filenames = ()
        self._build_view()

    def present(self, document, initial_query=None, regex=False):
        if document is None or document.get_filename() is None:
            self._show_toast(_('Save a LaTeX document before searching its project'))
            return
        self.search_service = ProjectSearchReplace(document.get_filename())
        self.plan = None
        self._plan_signature = None
        self._skipped_files = ()
        self._undo_plan = None
        self._undo_filenames = ()
        self.preview_buffer.set_text('')
        self._set_pattern_error('')
        self.apply_button.set_sensitive(False)
        if initial_query is not None:
            self.search_entry.set_text(initial_query)
            self.regex.set_active(bool(regex))
        self.dialog.present(self.main_window)
        if initial_query is not None:
            # 「查找全部引用」这类只读查询：直接跑一次预览，用户打开即有结果。
            self._on_preview()

    def _build_view(self):
        self.dialog = Adw.Dialog()
        # 宽度 720 为 §6.5 档位外特例：双栏编辑器（搜索结果 + 预览），
        # 拉宽是设计意图，不进档位。
        self.dialog.set_content_width(UIZoomManager.scale_px(720))
        self.dialog.set_content_height(UIZoomManager.scale_px(560))
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=UIZoomManager.scale_px(12))
        content.set_margin_top(UIZoomManager.scale_px(12))
        content.set_margin_bottom(UIZoomManager.scale_px(12))
        content.set_margin_start(UIZoomManager.scale_px(12))
        content.set_margin_end(UIZoomManager.scale_px(12))

        # 自建 HeaderBar（docs/ui-guidelines.md 规则#1）：悬浮态 Adw.Dialog 会
        # 自带右上角关闭按钮，必须禁掉，仅保留手动 Cancel 单一关闭入口。
        # 规则#2：文字按钮最多 2 个（Cancel / Apply），Preview 降级为 flat
        # 图标按钮 + tooltip。Apply 是唯一主确认，放 end 侧最右并加
        # suggested-action（docs/ui-guidelines.md §6：end 侧主确认按钮）；
        # 它只负责弹出确认框，真正写入由确认框里的 destructive 按钮执行。
        headerbar = Adw.HeaderBar()
        headerbar.set_show_end_title_buttons(False)
        headerbar.set_title_widget(Adw.WindowTitle(
            title=_('Search and Replace in Project')))
        cancel_button = Gtk.Button.new_with_mnemonic(_('_Cancel'))
        cancel_button.connect('clicked', lambda *_: self.dialog.close())
        headerbar.pack_start(cancel_button)
        # pack_end 按调用顺序从右往左排：先加的 Apply 占最右。
        self.apply_button = Gtk.Button.new_with_mnemonic(_('_Apply Replacements'))
        self.apply_button.add_css_class('suggested-action')
        self.apply_button.connect('clicked', self._on_apply)
        headerbar.pack_end(self.apply_button)
        self.preview_button = Gtk.Button()
        self.preview_button.set_icon_name('view-paged-symbolic')
        self.preview_button.add_css_class('flat')
        self.preview_button.set_tooltip_text(_('Preview Replacements'))
        self.preview_button.update_property(
            [Gtk.AccessibleProperty.LABEL], [_('Preview Replacements')])
        self.preview_button.connect('clicked', self._on_preview)
        headerbar.pack_end(self.preview_button)
        form = Adw.PreferencesGroup()
        self.search_entry = Adw.EntryRow()
        self.search_entry.set_title(_('Find'))
        self.pattern_error_label = Gtk.Label()
        self.pattern_error_label.set_xalign(0)
        self.pattern_error_label.set_wrap(True)
        self.pattern_error_label.add_css_class('error')
        self.pattern_error_label.set_margin_top(UIZoomManager.scale_px(6))
        self.pattern_error_label.set_margin_bottom(UIZoomManager.scale_px(6))
        self.pattern_error_label.set_margin_start(UIZoomManager.scale_px(12))
        self.pattern_error_label.set_margin_end(UIZoomManager.scale_px(12))
        self.pattern_error_row = Adw.PreferencesRow()
        self.pattern_error_row.set_activatable(False)
        self.pattern_error_row.set_child(self.pattern_error_label)
        self.pattern_error_row.set_visible(False)
        self.replace_entry = Adw.EntryRow()
        self.replace_entry.set_title(_('Replace with'))
        form.add(self.search_entry)
        form.add(self.pattern_error_row)
        form.add(self.replace_entry)
        self.case_sensitive = Adw.SwitchRow()
        self.case_sensitive.set_title(_('Match Case'))
        self.whole_word = Adw.SwitchRow()
        self.whole_word.set_title(_('Match Whole Word'))
        self.regex = Adw.SwitchRow()
        self.regex.set_title(_('Regular Expression'))
        form.add(self.case_sensitive)
        form.add(self.whole_word)
        form.add(self.regex)
        content.append(form)
        # 任何查找词、替换词或匹配选项的变化都会让已生成的计划失效。信号
        # 统一接到同一处，避免新增选项时忘记清空旧计划。
        self.search_entry.connect('changed', self._on_plan_input_changed)
        self.replace_entry.connect('changed', self._on_plan_input_changed)
        self.case_sensitive.connect(
            'notify::active', self._on_plan_input_changed)
        self.whole_word.connect('notify::active', self._on_plan_input_changed)
        self.regex.connect('notify::active', self._on_plan_input_changed)

        self.preview_buffer = Gtk.TextBuffer()
        preview = Gtk.TextView(buffer=self.preview_buffer)
        preview.set_editable(False)
        preview.set_cursor_visible(False)
        preview.set_monospace(True)
        preview.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        content.append(create_text_input_card(
            preview, hexpand=True, vexpand=True, text_margin=12))

        # 应用失败要留在弹窗里改条件重试，提示必须落在弹窗自身；发到主窗口
        # 会藏在这个模态弹窗背后。用 ToastOverlay 包一层是最小改动。
        # 包裹顺序：content → toast_overlay → toolbar_view → dialog，
        # 否则 content 先挂上 toolbar_view，set_child 会因已有 parent 被拒。
        self.toast_overlay = Adw.ToastOverlay()
        self.toast_overlay.set_child(content)
        toolbar_view = Adw.ToolbarView()
        toolbar_view.add_top_bar(headerbar)
        toolbar_view.set_content(self.toast_overlay)
        self.dialog.set_child(toolbar_view)

    def _options(self):
        return {
            'case_sensitive': self.case_sensitive.get_active(),
            'whole_word': self.whole_word.get_active(),
            'regex': self.regex.get_active(),
        }

    def _modified_open_files(self):
        blocked = []
        for document in self.workspace.open_documents:
            if (document.get_filename() is not None
                    and document.source_buffer.get_modified()):
                blocked.append(document.get_filename())
        return tuple(blocked)

    def _current_signature(self):
        return (self.search_entry.get_text(),
                self.replace_entry.get_text(),
                self.case_sensitive.get_active(),
                self.whole_word.get_active(),
                self.regex.get_active())

    def _plan_is_current(self):
        return (self.plan is not None
                and self._plan_signature == self._current_signature())

    def _invalidate_plan(self):
        self.plan = None
        self._plan_signature = None
        self._skipped_files = ()
        self._undo_plan = None
        self._undo_filenames = ()
        self.apply_button.set_sensitive(False)

    def _on_plan_input_changed(self, *_args):
        '''Invalidate the reviewed plan as soon as its inputs change.'''
        had_plan = self.plan is not None
        self._invalidate_plan()
        error_message = self._refresh_pattern_error()
        if had_plan:
            if not self.search_entry.get_text():
                message = _('Enter text to find.')
            else:
                message = (error_message
                           or _('The replacement plan is out of date. Preview again.'))
            self.preview_buffer.set_text(message)

    def _refresh_pattern_error(self):
        query = self.search_entry.get_text()
        message = ''
        if query and self.search_service is not None:
            options = self._options()
            error = self.search_service.pattern_error(query, **options)
            if error is not None:
                message = self._format_pattern_error(error)
            else:
                replacement_error = self.search_service.replacement_error(
                    query, self.replace_entry.get_text(), **options)
                if replacement_error is not None:
                    message = _('Invalid replacement: {error}').format(
                        error=getattr(replacement_error, 'msg',
                                      str(replacement_error)))
        self._set_pattern_error(message)
        return message

    def _set_pattern_error(self, message):
        self.pattern_error_label.set_text(message or '')
        self.pattern_error_row.set_visible(bool(message))
        if message:
            self.search_entry.add_css_class('error')
        else:
            self.search_entry.remove_css_class('error')

    @staticmethod
    def _format_pattern_error(error):
        message = _('Invalid regular expression: {error}').format(
            error=getattr(error, 'msg', str(error)))
        position = getattr(error, 'pos', None)
        if isinstance(position, int) and position >= 0:
            message += ' ' + _('(at position {position})').format(
                position=position + 1)
        return message

    def _on_preview(self, *_args):
        query = self.search_entry.get_text()
        replacement = self.replace_entry.get_text()
        options = self._options()
        error_message = self._refresh_pattern_error()
        if not query:
            self._invalidate_plan()
            self.preview_buffer.set_text(_('Enter text to find.'))
            return
        if error_message:
            self._invalidate_plan()
            self.preview_buffer.set_text(error_message)
            return
        blocked = self._modified_open_files()
        self.plan = self.search_service.create_replacement_plan(
            query, replacement, blocked_files=blocked, **options)
        self._plan_signature = self._current_signature()
        matches = self.search_service.search(query, **options)
        skipped = self.search_service.unsearchable_files()
        self._skipped_files = tuple(skipped)
        lines = [
            _('Search scope: {path}').format(
                path=self.search_service.project_root),
            _('Preview: {count} replacement(s) in {files} file(s)').format(
                count=self.plan.replacement_count, files=len(self.plan.files)),
        ]
        for match in matches[:250]:
            relative = os.path.relpath(match.filename,
                                       self.search_service.project_root)
            lines.append('{path}:{line}:{column}: {preview}'.format(
                path=relative, line=match.line, column=match.column + 1,
                preview=match.preview))
        if len(matches) > 250:
            lines.append(_('Only the first 250 matches are shown'))
        # 只有「确实含有待替换内容」的脏文件才阻止应用：无关文档开着没保存
        # 不应该让整个项目替换不可用。判定由 ReplacementPlan 按候选过滤。
        if self.plan.blocked_files:
            lines.append('')
            lines.append(_('Replacement is disabled because these open files have unsaved changes:'))
            lines.extend('• ' + os.path.basename(filename)
                         for filename in self.plan.blocked_files)
        if skipped:
            lines.append('')
            lines.append(_('Skipped files that are not UTF-8 text or exceed the size limit:'))
            for filename, reason in skipped:
                lines.append('• {} ({})'.format(
                    os.path.relpath(filename, self.search_service.project_root),
                    self._skipped_reason_text(reason)))
        self.preview_buffer.set_text('\n'.join(lines))
        self.apply_button.set_sensitive(
            bool(self.plan.files) and not self.plan.blocked_files)

    @staticmethod
    def _skipped_reason_text(reason):
        if reason == 'too_large':
            return _('too large')
        if reason == 'not_utf8':
            return _('not UTF-8')
        return _('unreadable')

    def _on_apply(self, *_args):
        if not self._plan_is_current():
            self._invalidate_plan()
            self._show_toast(
                _('The replacement plan is out of date. Preview again.'))
            return
        if not self.plan.files or self.plan.blocked_files:
            return
        scope_note = _('Only readable UTF-8 text files up to the size limit '
                       'are scanned; other files are left unchanged.')
        if self._skipped_files:
            scope_note = _(
                '{count} file(s) were skipped (not readable UTF-8 text or '
                'too large) and will be left unchanged.').format(
                    count=len(self._skipped_files))
        confirmation = Adw.AlertDialog.new(
            _('Apply project-wide replacements?'),
            _('Replace “{search}” with “{replacement}”. '
              'This writes {count} replacement(s) to {files} file(s).').format(
                search=self.plan.search_text,
                replacement=self.plan.replacement_text,
                count=self.plan.replacement_count,
                files=len(self.plan.files)) + '\n\n' + scope_note)
        confirmation.add_response('cancel', _('_Cancel'))
        confirmation.add_response('apply', _('_Apply Replacements'))
        confirmation.set_response_appearance('apply',
                                              Adw.ResponseAppearance.DESTRUCTIVE)
        confirmation.set_default_response('cancel')
        confirmation.choose(self.dialog, None, self._on_confirmation)

    def _on_confirmation(self, dialog, result):
        try:
            response = dialog.choose_finish(result)
        except Exception:
            return
        if response != 'apply':
            return
        plan = self.plan
        if plan is None or not self._plan_is_current():
            self._invalidate_plan()
            self._show_toast(
                _('The replacement plan is out of date. Preview again.'))
            return
        try:
            apply_result = plan.apply()
        except ValueError as error:
            self._show_toast(str(error))
            self._invalidate_plan()
            return
        undo_plan, undo_filenames = self._record_applied_for_undo(
            plan, apply_result.changed)
        self._reload_open_unchanged_documents(apply_result.changed)
        if apply_result.failures:
            self._show_apply_result(
                apply_result, undo_plan, undo_filenames)
            return
        message = _('Applied replacements to {count} file(s)').format(
            count=len(undo_filenames) or len(apply_result.changed))
        self.dialog.close()
        if undo_plan is not None and undo_filenames:
            self._show_undo_toast(
                undo_plan, undo_filenames, message, prefer_dialog=False)
        else:
            self._show_toast(message)

    def _record_applied_for_undo(self, plan, changed):
        if changed:
            if self._undo_plan is None:
                # 第一次部分成功时保留完整计划；后续重试只处理剩余文件，
                # 撤销时仍需要首份计划里的 original_text。
                self._undo_plan = plan
                self._undo_filenames = ()
            known = set(self._undo_filenames)
            self._undo_filenames = self._undo_filenames + tuple(
                filename for filename in changed if filename not in known)
        return self._undo_plan, self._undo_filenames

    def _show_undo_toast(self, plan, filenames, message, prefer_dialog=True):
        toast = Adw.Toast.new(message)
        toast.set_timeout(10)
        toast.set_button_label(_('Undo'))
        toast.connect('button-clicked', self._on_undo_clicked,
                      plan, tuple(filenames))
        if prefer_dialog and self.dialog.get_mapped():
            self.toast_overlay.add_toast(toast)
        elif hasattr(self.main_window, 'toast_overlay'):
            self.main_window.toast_overlay.add_toast(toast)

    def _on_undo_clicked(self, toast, plan, filenames):
        filenames = tuple(filenames)
        if not filenames:
            return
        targets = set(filenames)
        for document in self.workspace.open_documents:
            if (document.get_filename() in targets
                    and document.source_buffer.get_modified()):
                self._show_toast(
                    _('Undo skipped: an affected open file has unsaved changes'))
                return
        try:
            result = plan.undo(filenames)
        except ValueError:
            self._show_toast(
                _('Undo failed: a project file changed after the replacement'))
            return
        self._reload_open_unchanged_documents(result.changed)
        if result.failures:
            self._show_toast(
                _('Restored {restored} file(s); {failed} failed').format(
                    restored=result.applied_count, failed=result.failed_count))
        else:
            self._show_toast(_('Restored {count} file(s)').format(
                count=result.applied_count))

    def _show_apply_result(self, result, undo_plan=None, undo_filenames=()):
        total = result.applied_count + result.failed_count
        lines = [
            _('Applied replacements to {applied} of {total} file(s).').format(
                applied=result.applied_count, total=total),
        ]
        if result.changed:
            lines.append('')
            lines.append(_('Updated files:'))
            lines.extend('• ' + self._relative_name(filename)
                         for filename in result.changed)
        lines.append('')
        lines.append(_('These files could not be written:'))
        for failure in result.failures:
            lines.append('• {}: {}'.format(
                self._relative_name(failure.filename), failure.error))
        lines.append('')
        lines.append(_('Only the failed files remain in the plan. '
                       'Apply again to retry them.'))
        if undo_plan is not None and undo_filenames:
            lines.append('')
            lines.append(_('Choose Undo in the notification to restore the '
                           'updated files.'))
        self.preview_buffer.set_text('\n'.join(lines))
        if self.plan is not None:
            self.plan = self.plan.without_files(result.changed)
            self.apply_button.set_sensitive(
                bool(self.plan.files) and not self.plan.blocked_files)
        message = _('Applied {applied} file(s); {failed} failed').format(
            applied=result.applied_count, failed=result.failed_count)
        if undo_plan is not None and undo_filenames:
            self._show_undo_toast(
                undo_plan, undo_filenames, message, prefer_dialog=True)
        else:
            self._show_toast(message)

    def _relative_name(self, filename):
        return os.path.relpath(filename, self.search_service.project_root)

    def _reload_open_unchanged_documents(self, changed):
        changed = set(changed)
        self.workspace._loading_start()
        try:
            for document in self.workspace.open_documents:
                if (document.get_filename() in changed
                        and not document.source_buffer.get_modified()):
                    document.populate_from_filename()
        finally:
            self.workspace._loading_finish()

    def _show_toast(self, message):
        toast = Adw.Toast.new(message)
        toast.set_timeout(5)
        # 弹窗打开时用它的 overlay；未打开（如"先保存文档"那条）才回退主窗口，
        # 否则 toast 加到一个不在窗口里的 overlay 上什么都不会显示。
        if self.dialog.get_mapped():
            self.toast_overlay.add_toast(toast)
        elif hasattr(self.main_window, 'toast_overlay'):
            self.main_window.toast_overlay.add_toast(toast)
