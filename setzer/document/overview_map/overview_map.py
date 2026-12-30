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
# along with this program. If not, see <http://www.gnu.org/licenses/>.

from setzer.app.color_manager import ColorManager
from setzer.app.service_locator import ServiceLocator
import setzer.document.overview_map.overview_map_viewgtk as overview_map_view


# Font size of the map in points. Its width follows from the font size.
DEFAULT_FONT_SIZE = 1.0
MINIMUM_FONT_SIZE = 0.75
MAXIMUM_FONT_SIZE = 4.0


def font_size_for_width(width, current_width, current_font_size):
    '''Font size that makes the map width pixels wide.'''
    if current_width <= 0:
        return current_font_size
    font_size = current_font_size * width / current_width
    return max(MINIMUM_FONT_SIZE, min(MAXIMUM_FONT_SIZE, font_size))


def get_line_marks(git_marks, error_lines, warning_lines, first, last):
    '''Return (line, kind) for the marked lines from first to last.

    These are the marks next to the line numbers, with the same order: a
    warning covers a Git mark, an error covers both. Lines count from 1.
    '''
    marks = list()
    for line in range(first, last + 1):
        if line in error_lines:
            marks.append((line, 'error'))
        elif line in warning_lines:
            marks.append((line, 'warning'))
        elif git_marks is None:
            continue
        elif git_marks == 'untracked' or line in git_marks['added']:
            marks.append((line, 'added'))
        elif line in git_marks['modified']:
            marks.append((line, 'modified'))
        elif line in git_marks['deleted_after']:
            marks.append((line, 'deleted'))
    return marks


class OverviewMap(object):
    '''Small version of the whole file beside the text, to move around in it.

    The map is only created while the setting is on, so it costs nothing
    otherwise.
    '''

    def __init__(self, document):
        self.document = document
        self.document_view = document.view
        self.settings = document.settings
        self.view = None
        self.font_size = DEFAULT_FONT_SIZE
        self.collaborator_peers = []

        self.settings.connect('settings_changed', self.on_settings_changed)
        self._update()

    def on_settings_changed(self, settings, parameter):
        section, item, value = parameter
        if item is None or item in (
                'show_overview_map', 'overview_map_font_size',
                'overview_map_size', 'enable_line_wrapping'):
            self._update()

    def _update(self):
        if not self.settings.get_value('preferences', 'show_overview_map'):
            self._remove()
            return
        if self.view is None:
            self.view = overview_map_view.OverviewMapView(
                self.document_view.source_view)
            self.view.on_resize = self.on_resize
            self.view.on_resize_done = self.on_resize_done
            self.view.on_reset = self.on_reset
            self.view.get_marks = self.get_marks
            self.view.get_mark_color = self.get_mark_color
            self.document_view.set_side_widget(self.view)
            self.document.connect(
                'build_diagnostics_changed', self.on_marks_changed)
            self.document.connect('git_marks_changed', self.on_marks_changed)
            self._pull_collaborator_peers()
        self.view.set_wrap(
            self.settings.get_value('preferences', 'enable_line_wrapping'))
        self._set_font_size(
            self.settings.get_value('preferences', 'overview_map_font_size'))
        self.view.set_size_mode(
            self.settings.get_value('preferences', 'overview_map_size'))

    def on_marks_changed(self, document, parameter=None):
        self.view.queue_draw_marks()

    def set_collaborator_peers(self, peers):
        self.collaborator_peers = list(peers or [])
        if self.view is not None:
            self.view.set_collaborator_peers(self.collaborator_peers)

    def _pull_collaborator_peers(self):
        peers = None
        try:
            workspace = ServiceLocator.workspace
            get_session = getattr(workspace, 'get_collab_session', None)
            session = get_session() if get_session is not None else None
            manager = getattr(session, 'cursor_overlays', None)
            get_peers = getattr(manager, 'get_peers_for_doc', None)
            if get_peers is not None:
                peers = get_peers(self.document)
        except Exception:
            peers = None
        self.set_collaborator_peers(
            self.collaborator_peers if peers is None else peers)

    def get_marks(self, first, last):
        diagnostics = self.document.build_diagnostics
        return get_line_marks(
            self.document.gutter.git_marks, diagnostics.error_lines,
            diagnostics.warning_lines, first, last)

    def get_mark_color(self, kind):
        diagnostics = self.document.build_diagnostics
        if kind == 'error':
            return diagnostics.ERROR_COLOR
        if kind == 'warning':
            return diagnostics.WARNING_COLOR
        return ColorManager.get_ui_color('git_' + kind)

    def _set_font_size(self, font_size):
        self.font_size = font_size
        self.view.set_font_size(font_size)

    def on_resize(self, width, start_width, start_font_size):
        self._set_font_size(
            font_size_for_width(width, start_width, start_font_size))

    def on_resize_done(self):
        # Saved once at the end. The maps of all other documents follow.
        self.settings.set_value(
            'preferences', 'overview_map_font_size', round(self.font_size, 3))

    def on_reset(self):
        self._set_font_size(DEFAULT_FONT_SIZE)
        self.on_resize_done()

    def _remove(self):
        if self.view is not None:
            self.document.disconnect(
                'build_diagnostics_changed', self.on_marks_changed)
            self.document.disconnect(
                'git_marks_changed', self.on_marks_changed)
            self.view.shutdown()
            self.document_view.set_side_widget(None)
            self.view = None
        self.collaborator_peers = []

    def shutdown(self):
        self.settings.disconnect('settings_changed', self.on_settings_changed)
        self._remove()
