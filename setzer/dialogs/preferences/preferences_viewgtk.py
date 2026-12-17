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

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw

from setzer.helpers.clamp import scale_preferences_dialog_on_map


class Preferences(Adw.PreferencesDialog):

    # libadwaita Adw.PreferencesDialog 默认 content-width（100% 设计值）。
    DESIGN_CONTENT_WIDTH = 640

    def __init__(self):
        Adw.PreferencesDialog.__init__(self)
        self.set_title(_('Preferences'))
        self.set_search_enabled(True)
        self.add_css_class('preferences')
        scale_preferences_dialog_on_map(self, self.DESIGN_CONTENT_WIDTH)
