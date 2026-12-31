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
from gi.repository import Gtk, Adw

from setzer.app.service_locator import ServiceLocator
from setzer.helpers import debug_info


class AboutDialog(object):

    def __init__(self, main_window):
        self.main_window = main_window

    def run(self):
        self.setup()
        self.view.present(self.main_window)

    def setup(self):
        self.view = Adw.AboutDialog()
        self.view.set_application_name('NeoSetzer')
        self.view.set_application_icon('io.github.sam_fic.NeoSetzer')
        self.view.set_version(ServiceLocator.get_setzer_version())
        self.view.set_developer_name('Robert Griesel, Sam-Fic')
        self.view.set_copyright('© 2017–2026 Robert Griesel; © 2026 Sam-Fic')
        self.view.set_comments(_('NeoSetzer is a LaTeX editor'))
        self.view.set_license_type(Gtk.License.GPL_3_0)
        self.view.set_website('https://github.com/Sam-Fic/NeoSetzer')
        self.view.set_support_url('https://github.com/Sam-Fic/NeoSetzer/discussions')
        self.view.set_issue_url('https://github.com/Sam-Fic/NeoSetzer/issues')
        self.view.add_link(_('Fork Repository'), 'https://github.com/Sam-Fic/NeoSetzer')
        # libadwaita 的 set_release_notes() 要求内容是合法 XML（含根元素）
        # 的 HTML 子集，裸纯文本无 <p>/<ul> 根会被解析器拒绝
        # （"Document must begin with an element"）。用 <ul><li> 包裹成列表。
        self.view.set_release_notes(_('''
<ul>
<li>New: TeXWerk live collaboration, with collaborator avatars, comment and unread badges, and live sync of web AI annotations</li>
<li>New: Local Agent / Editor mirror — launch your AI agent CLI directly in the live project folder, or mirror the session to a local folder, and use @agent in chat to talk to it</li>
<li>New: PDF find is a floating capsule with document-wide hit navigation, and the page indicator sits at the bottom left</li>
<li>New: Diff gains numbered change badges, a floating right-edge navigator, pending/batch accept, and bidirectional sync</li>
<li>New: a bookmarks sidebar, a multipage bibliography manager with inline citation editing, and Typst root documents</li>
<li>Improved: AI annotations can attach images and reference them in prompts</li>
<li>Improved: search and preview shortcuts yield to the input method while composing</li>
<li>Fixed: reverse sync scrolling no longer clips line starts, and read-only refreshes no longer trigger external repository hooks</li>
</ul>'''))
        # 环境信息与日志头共用一份实现：GTK/Adw 版本决定很多故障是否可复现，
        # Flatpak 决定宿主工具能否找到，会话后端影响窗口定位类问题。
        self.view.set_debug_info(
            debug_info.build(ServiceLocator.get_setzer_version()))
        self.view.set_developers(('Robert Griesel',))
        # Fork maintainer: shown as a separate credits section with a clickable
        # GitHub link. Adw.AboutDialog auto-detects URLs in credit entries.
        self.view.add_credit_section(_('Fork Maintainer'), ['Sam-Fic https://github.com/Sam-Fic'])
        # Code contributors, including upstream commits and pull requests to
        # this fork (translators are listed via translator-credits). Names
        # follow their git author identity.
        self.view.add_credit_section(_('Contributors'), [
            'Leo666 https://github.com/LEO666113',
            'Cameron Penne https://github.com/CameronLP',
            'Stephan Lachnit <stephanlachnit@protonmail.com>',
            'Óscar Fernández Díaz https://github.com/oscfdezdz',
            'Evamvid Sharma <evamvid@gmail.com>',
            'Lyes Saadi <mail@lyes.eu>',
            'kinten108101 <kinten108101@protonmail.com>',
            'Brage Fuglseth https://github.com/bragefuglseth',
            'Sabri Ünal <yakushabb@gmail.com>',
            'Andras Molnar <molnarandris@gmail.com>',
            'André Apitzsch <git@apitzsch.eu>',
            'Stéphane FEUGA OSHIMA <sfeuga@member.fsf.org>',
            'marco https://github.com/marcoSchr',
            'Michele <michele.mondelli@protonmail.com>',
            'david https://github.com/spekulatiusmensch',
            'Kieran Elmes <kieran.elmes@postgrad.otago.ac.nz>',
            'Robert Schütz <dev@schuetz-co.de>',
        ])
        # Third-party tools and projects NeoSetzer builds on. Each entry becomes
        # a clickable link (Adw.AboutDialog auto-detects URLs in credit entries).
        self.view.add_credit_section(_('Acknowledgements'), [
            'Setzer (upstream) https://github.com/cvfosammmm/Setzer',
            'GtkSourceView https://gitlab.gnome.org/GNOME/gtksourceview',
            'Adwaita icon theme https://gitlab.gnome.org/GNOME/adwaita-icon-theme',
            'LaTeX2e unofficial reference manual https://www.gnu.org/software/latex2e-help-texinfo/',
            'TeXstudio https://texstudio.sourceforge.net/',
            'Typesetter https://codeberg.org/haydn/typesetter',
            'GNOME Text Editor https://gitlab.gnome.org/GNOME/gnome-text-editor',
            'Icon Library https://gitlab.gnome.org/World/design/icon-library',
            'PhiTeX https://phitex.org/',
            'Typst https://typst.app/',
            'Tinymist https://github.com/Myriad-Dreamin/tinymist',
            'Third-party licenses (NOTICE) https://github.com/Sam-Fic/NeoSetzer/blob/master/NOTICE',
        ])
        # TRANSLATORS: 'Name <email@domain.com>' or 'Name https://website.example'
        self.view.set_translator_credits(_('translator-credits'))
