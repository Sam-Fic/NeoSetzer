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
gi.require_version('Adw', '1')
from gi.repository import Adw


class DocumentChangedOnDiskDialog(object):

    def __init__(self, main_window):
        self.main_window = main_window
        self.parameters = None
        self.callback = None
        # 'changed'（状态栏警告触发的重载决策）/ 'save_conflict'（保存前）
        self._mode = None

    def run(self, parameters, callback):
        if parameters['document'] is None:
            self.parameters = None
            self.callback = None
            return

        self.parameters = parameters
        self.callback = callback
        self._mode = 'changed'

        self.setup(self.parameters['document'])
        self.view.choose(self.main_window, None, self.dialog_process_response)

    def run_save_conflict(self, document, callback):
        '''保存前发现磁盘版本被外部修改：比较 / 重新载入 / 覆盖 / 取消。

        callback 收到响应 id：'compare'、'reload'、'overwrite' 或 'cancel'。
        '''
        if document is None:
            return

        self.parameters = {'document': document}
        self.callback = callback
        self._mode = 'save_conflict'

        self.setup_save_conflict(document)
        self.view.choose(self.main_window, None, self.dialog_process_response)

    def setup(self, document):
        self.view = Adw.AlertDialog(
            heading=_('Document "{document}" has changed on disk').format(document=document.get_displayname()),
            body=_('Should NeoSetzer reload it now? Reloading will discard your unsaved changes.'))
        self.view.add_response('keep', _('Keep the Current Version'))
        self.view.add_response('reload', _('Reload From Disk'))
        self.view.set_response_appearance('reload', Adw.ResponseAppearance.DESTRUCTIVE)
        self.view.set_default_response('keep')
        self.view.set_close_response('keep')

    def setup_save_conflict(self, document):
        self.view = Adw.AlertDialog(
            heading=_('Document "{document}" has changed on disk').format(document=document.get_displayname()),
            body=_('Saving now would overwrite the version on disk. Compare both versions, reload from disk, or overwrite the file.'))
        self.view.add_response('cancel', _('Cancel'))
        self.view.add_response('compare', _('Compare'))
        self.view.add_response('reload', _('Reload From Disk'))
        self.view.add_response('overwrite', _('Overwrite'))
        self.view.set_response_appearance('overwrite', Adw.ResponseAppearance.DESTRUCTIVE)
        self.view.set_default_response('cancel')
        self.view.set_close_response('cancel')

    def dialog_process_response(self, dialog, result):
        response_id = dialog.choose_finish(result)
        callback = self.callback
        mode = self._mode
        # parameters 同时持有 Document；响应后不能继续留在进程级单例里。
        self.parameters = None
        self.callback = None
        self._mode = None
        if callback is None:
            return
        if mode == 'save_conflict':
            callback(response_id)
        else:
            callback(response_id == 'reload')
