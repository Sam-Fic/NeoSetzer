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
# along with this program. If not, see <http://www.gnu.org/licenses/>

'''点击 diff 高亮矩形时的改动详情弹窗。

数据来自 `phitex session compare --json` 的单个 change（kind/file/line/
old_text/new_text/section）。只读展示：非模态的信息反馈本该走 Toast，
但前后文本可能各占多行，Toast 装不下——用弹窗展示、不做任何决定项，
符合 ui-guidelines「需要用户做出决定的场景才用 AlertDialog」之外的
轻量替代（关闭走窗口原生关闭按钮，可选动作放底部动作条）。
'''

import builtins


def _(s):
    '''翻译函数。运行时委托 builtins._（由 setzer.in 注入 trans.gettext），
    未注入时回退到原字符串——便于开发/测试。'''
    fn = getattr(builtins, '_', None)
    return s if fn is None else fn(s)


import os


import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import GLib, Gtk, Adw

from setzer.app.ui_zoom import UIZoomManager
from setzer.helpers.clamp import scale_dialog_clamps_on_map
from setzer.helpers.ellipsize import ellipsize_window_title_subtitle
from setzer.document.diff_view.blocks import clean_latexdiff_text


# kind → (徽章文案, 文本着色 class)。error/success/warning 是 Adwaita 内建
# 的文本着色 class，主题感知，不必自定义 CSS。
_KIND_INFO = {
    'add': ('Added', 'success'),
    'del': ('Deleted', 'error'),
    'moved': ('Moved', 'accent'),
    'change': ('Changed', 'warning'),
}


def confirm_diff_revert(parent, revert_info, on_confirmed):
    '''撤销前的统一确认；详情弹窗与右键菜单共用，避免文案漂移。'''
    revert_info = revert_info or {}
    confirm = Adw.AlertDialog()
    confirm.set_heading(_('Revert This Change?'))
    path = revert_info.get('path') or ''
    if not revert_info.get('undoable', True):
        body = (_('The earlier text will be written to {} on disk. This '
                  'cannot be undone with Ctrl+Z because the file is not '
                  'open in the editor.').format(path) if path else
                _('The earlier text will be written to the file on disk. '
                  'This cannot be undone with Ctrl+Z because the file is '
                  'not open in the editor.'))
    elif revert_info.get('target') == 'subfile-open' and path:
        body = _('The earlier text will be written back to {}. You can '
                 'undo it afterwards.').format(path)
    else:
        body = _('The earlier text will be written back to the document. '
                 'You can undo it afterwards.')
    confirm.set_body(body)
    confirm.add_response('cancel', _('Cancel'))
    confirm.add_response('revert', _('Revert'))
    confirm.set_response_appearance('revert',
                                    Adw.ResponseAppearance.DESTRUCTIVE)
    confirm.set_default_response('cancel')
    confirm.set_close_response('cancel')
    confirm.connect(
        'response',
        lambda dialog, response: on_confirmed() if response == 'revert' else None)
    confirm.present(parent)

class DiffChangeDialog(Adw.Dialog):

    def __init__(self, change, crop_provider=None, on_accept=None,
                 on_revert=None, revert_info=None, on_undecided=None,
                 undecided=False, on_restore=None):
        super().__init__()
        self._on_accept = on_accept
        self._on_revert = on_revert
        self._on_undecided = on_undecided
        self._on_restore = on_restore
        self._revert_info = revert_info or {}
        self._revert_info_given = revert_info is not None
        change_n = change.get('n')
        section = (change.get('section') or '').strip()
        title_text = (_('Change {}').format(change_n)
                      if section == '' else section)
        self.set_title(title_text)
        # 宽度 480 为 §6.5 档位外特例：预览浮层，跟手小窗，不进档位。
        # §6.5「高度不设档」→ 高度按内容定值：360 = 标题栏 46 + 前/后文本卡
        # 各约 120 的正文视区 + 12 外距，够看清一处改动的上下文而不至于
        # 在预览旁遮掉半页 PDF。
        #
        # 固定尺寸：**不能**再开 set_follows_content_size。开了它，Adw 会把
        # 窗口收到内容的 natural size，上面两个值退化成“上限”而非设计尺寸
        # ——改动只有一行 short text 时弹窗会缩成一条横带（这就是「弹窗太小」
        # 的成因）。正文较长时由内部 ScrolledWindow 滚动，不做尺寸跟随。
        self.set_content_width(UIZoomManager.scale_px(480))
        self.set_content_height(UIZoomManager.scale_px(360))

        # 改动类型与文件位置作为标题副标题（原生 WindowTitle 结构）。
        kind = change.get('kind') or 'change'
        kind_text, _color_class = _KIND_INFO.get(kind, _KIND_INFO['change'])
        subtitle_text = _(kind_text)
        file_name = change.get('file')
        line = change.get('line')
        if file_name:
            location = '{}:{}'.format(
                file_name, line if isinstance(line, int) else '?')
            subtitle_text = '{} · {}'.format(subtitle_text, location)
        self.window_title = Adw.WindowTitle(
            title=title_text, subtitle=subtitle_text)
        ellipsize_window_title_subtitle(self.window_title)
        self.window_title.set_tooltip_text(subtitle_text)

        header = Adw.HeaderBar()
        header.set_title_widget(self.window_title)
        # 关闭入口交给窗口原生关闭按钮（headerbar 默认的右上角 X），
        # 不再放手动 Close 文字按钮，也不禁用默认标题栏按钮。
        self.toolbar_view = Adw.ToolbarView()
        self.toolbar_view.add_top_bar(header)

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=UIZoomManager.scale_px(12))
        content.set_margin_top(UIZoomManager.scale_px(12))
        content.set_margin_bottom(UIZoomManager.scale_px(12))
        content.set_margin_start(UIZoomManager.scale_px(12))
        content.set_margin_end(UIZoomManager.scale_px(12))

        # 前后文本卡：del 只显示旧文本，add 只显示新文本，change 两个都显示。
        # 文本 selectable=True：审阅时常要复制原文去搜索。
        old_text = clean_latexdiff_text(change.get('old_text') or '')
        new_text = clean_latexdiff_text(change.get('new_text') or '')
        if old_text:
            content.append(self._build_text_card(_('Before'), old_text, 'error'))
        if new_text:
            content.append(self._build_text_card(_('After'), new_text, 'success'))
        if not old_text and not new_text:
            content.append(Gtk.Label(label=_('No text recorded for this change')))

        # 排版裁剪图：这处改动在 diff 构建里的样子（latexdiff 标记排版）。
        # 取图是一次 png 子进程调用（秒级），放后台线程，回来自动替换占位。
        self._crop_closed = False
        if crop_provider is not None and change_n is not None:
            content.append(self._build_crop_section(crop_provider, change_n))

        # 不可撤回时把原因写在正文最下方：不在 action bar、不用 tooltip。
        # 静默少一个按钮会让人以为新增块本来就不支持撤回。
        if (self._on_revert is None and self._revert_info_given
                and not self._revert_info.get('available', True)):
            content.append(self._build_revert_unavailable_note())

        clamp = Adw.Clamp()
        clamp.set_child(content)
        scrolled = Gtk.ScrolledWindow()
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scrolled.set_child(clamp)
        scrolled.set_vexpand(True)
        self.toolbar_view.set_content(scrolled)

        # 底部动作条：回退在左（破坏性，二次确认），接受在右（主操作）。
        # 接受只是显示层决定，使用普通按钮，避免与 Revert 形成两个强强调动作。
        actions = Gtk.ActionBar()
        if self._on_revert is not None:
            info = self._revert_info
            undoable = info.get('undoable', True)
            self.revert_button = Gtk.Button(label=_('Revert'))
            self.revert_button.add_css_class('destructive-action')
            # 子文件若没在编辑器里打开，撤销是直接写磁盘、没有 undo 栈：
            # 按钮上就要说清，不能等用户按了 Ctrl+Z 才发现回不去。
            self.revert_button.set_tooltip_text(
                _('Write this block back to the earlier text (undoable)')
                if undoable else
                _('Write this block back to the file on disk (cannot be '
                  'undone with Ctrl+Z)'))
            self.revert_button.connect('clicked', self._on_revert_clicked)
            actions.pack_start(self.revert_button)
        if self._on_accept is not None:
            self.accept_button = Gtk.Button(label=_('Accept'))
            self.accept_button.set_tooltip_text(
                _('Stop marking this block; the document is not changed'))
            self.accept_button.connect('clicked', self._on_accept_clicked)
            actions.pack_end(self.accept_button)
        if self._on_undecided is not None:
            self.undecided_button = Gtk.ToggleButton(label=_('Undecided'))
            self.undecided_button.set_active(bool(undecided))
            self.undecided_button.set_tooltip_text(
                _('Keep this change for later; Accept All will skip it'))
            self.undecided_button.connect(
                'toggled', self._on_undecided_toggled)
            actions.pack_end(self.undecided_button)
        if self._on_restore is not None:
            self.restore_button = Gtk.Button(label=_('Restore'))
            self.restore_button.set_tooltip_text(
                _('Move this change back to pending review'))
            self.restore_button.connect('clicked', self._on_restore_clicked)
            actions.pack_end(self.restore_button)
        if (self._on_revert is not None or self._on_accept is not None
                or self._on_undecided is not None
                or self._on_restore is not None):
            self.toolbar_view.add_bottom_bar(actions)
        self.set_child(self.toolbar_view)
        scale_dialog_clamps_on_map(self)

    def _build_revert_unavailable_note(self):
        """正文下方的说明卡：圆角卡片里放信息图标 + 说明文字。"""
        reason = self._revert_info.get('reason')
        messages = {
            'file-unresolved': _(
                'Revert unavailable: the file for this change could not be '
                'found'),
            'target-unreadable': _(
                'Revert unavailable: the file for this change cannot be read'),
            'not-locatable': _(
                'Revert unavailable: this block cannot be located uniquely '
                'in the current text'),
        }
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        card.add_css_class('card')
        # 2px：卡片相对上方 caption 标题的光学缩进，表达层级归属（§2.2）。
        card.set_margin_start(UIZoomManager.scale_px(2))
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL,
                      spacing=UIZoomManager.scale_px(6))
        row.set_margin_top(UIZoomManager.scale_px(12))
        row.set_margin_bottom(UIZoomManager.scale_px(12))
        row.set_margin_start(UIZoomManager.scale_px(12))
        row.set_margin_end(UIZoomManager.scale_px(12))
        icon = Gtk.Image.new_from_icon_name('dialog-information-symbolic')
        icon.set_valign(Gtk.Align.START)
        # 2px：图标盒顶与多行 wrap 文字首行顶的视觉对齐（§2.2 光学例外）。
        icon.set_margin_top(UIZoomManager.scale_px(2))
        icon.add_css_class('dimmed')
        label = Gtk.Label(label=messages.get(
            reason, _('Revert unavailable for this change')))
        label.add_css_class('caption')
        label.add_css_class('dimmed')
        label.set_wrap(True)
        label.set_xalign(0.0)
        label.set_hexpand(True)
        row.append(icon)
        row.append(label)
        card.append(row)
        return card

    def _build_text_card(self, title, text, color_class):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=UIZoomManager.scale_px(6))
        header_label = Gtk.Label(label=title)
        header_label.set_halign(Gtk.Align.START)
        header_label.add_css_class('caption')
        header_label.add_css_class('dimmed')
        box.append(header_label)
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        card.add_css_class('card')
        # 2px：卡片相对上方 caption 标题的光学缩进，表达层级归属（§2.2）。
        card.set_margin_start(UIZoomManager.scale_px(2))
        label = Gtk.Label(label=text)
        label.set_wrap(True)
        # 不能用 WORD_CHAR：该模式下 GTK 报告的最小宽度等于整段文本的自然
        # 宽度，长改动会把固定 480 的弹窗撑到整屏（无最大宽度限制）。
        label.set_wrap_mode(Gtk.WrapMode.CHAR)
        label.set_selectable(True)
        label.set_xalign(0.0)
        label.set_margin_top(UIZoomManager.scale_px(12))
        label.set_margin_bottom(UIZoomManager.scale_px(12))
        label.set_margin_start(UIZoomManager.scale_px(12))
        label.set_margin_end(UIZoomManager.scale_px(12))
        label.add_css_class(color_class)
        card.append(label)
        box.append(card)
        return box

    def _build_crop_section(self, crop_provider, change_n):
        '''排版裁剪图区块：先放占位，后台线程取到 PNG 后回填。

        取图走 `phitex session png --compare --change N`（一次子进程，秒级），
        失败/取不到就整个区块让位——它只是弹窗里的锦上添花，不该以错误状态
        露脸。'''
        import threading

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=UIZoomManager.scale_px(6))
        header_label = Gtk.Label(label=_('Typeset'))
        header_label.set_halign(Gtk.Align.START)
        header_label.add_css_class('caption')
        header_label.add_css_class('dimmed')
        box.append(header_label)

        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        card.add_css_class('card')
        # 裁剪图横向铺满卡片，overflow HIDDEN 把 Gtk.Picture 的直角贴图裁进圆角。
        card.set_overflow(Gtk.Overflow.HIDDEN)
        # 2px：卡片相对上方 caption 标题的光学缩进，表达层级归属（§2.2）。
        card.set_margin_start(UIZoomManager.scale_px(2))
        placeholder = Adw.Spinner()
        placeholder.set_margin_top(UIZoomManager.scale_px(12))
        placeholder.set_margin_bottom(UIZoomManager.scale_px(12))
        card.append(placeholder)
        box.append(card)
        self._crop_card = card

        def _load():
            path = None
            try:
                path = crop_provider(change_n)
            except Exception:
                path = None
            GLib.idle_add(self._apply_crop, card, placeholder, path)

        threading.Thread(target=_load, daemon=True).start()
        return box

    def _apply_crop(self, card, placeholder, path):
        '''把取到的裁剪 PNG 换进卡片；弹窗已关（_crop_closed）或没取到则让位。'''
        if self._crop_closed:
            return False
        card.remove(placeholder)
        if not path or not os.path.isfile(path):
            label = Gtk.Label(label=_('No Typeset Crop Available'))
            label.add_css_class('caption')
            label.add_css_class('dimmed')
            label.set_margin_top(UIZoomManager.scale_px(12))
            label.set_margin_bottom(UIZoomManager.scale_px(12))
            card.append(label)
            return False
        picture = Gtk.Picture.new_for_filename(path)
        picture.set_content_fit(Gtk.ContentFit.SCALE_DOWN)
        picture.set_hexpand(True)
        picture.set_margin_top(UIZoomManager.scale_px(6))
        picture.set_margin_bottom(UIZoomManager.scale_px(6))
        card.append(picture)
        # 高度是固定设计尺寸（见 __init__），裁剪图回填后不重新量尺寸：
        # 多出来的部分交给外层 ScrolledWindow，弹窗大小不随图片加载跳动。
        return False


    def _on_accept_clicked(self, button):
        if self._on_accept is not None:
            self._on_accept()
        self.close()

    def _on_undecided_toggled(self, button):
        if self._on_undecided is not None:
            self._on_undecided(bool(button.get_active()))

    def _on_restore_clicked(self, button):
        if self._on_restore is not None:
            self._on_restore()
        self.close()

    def _on_revert_clicked(self, button):
        """撤销要改文档：先确认，确认后交给回调，再关闭。"""
        confirm_diff_revert(self, self._revert_info, self._on_revert_confirmed)

    def _on_revert_confirmed(self):
        if self._on_revert is not None:
            self._on_revert()
        self.close()

    def do_close(self):
        '''弹窗关掉时立牌子：在途的取图线程回来后不再动 widget。'''
        self._crop_closed = True
        Adw.Dialog.do_close(self)


def show_diff_change_dialog(parent_widget, change, crop_provider=None,
                            on_accept=None, on_revert=None,
                            revert_info=None, on_undecided=None,
                            undecided=False, on_restore=None):
    '''在 parent_widget 所在窗口展示改动详情。

    crop_provider：可选的 (change_n) → PNG 路径 回调，在后台线程调用——
    由调用方（preview controller）绑定 PhitexSession 与基线快照。'''
    dialog = DiffChangeDialog(change, crop_provider=crop_provider,
                              on_accept=on_accept, on_revert=on_revert,
                              revert_info=revert_info,
                              on_undecided=on_undecided,
                              undecided=undecided,
                              on_restore=on_restore)
    root = parent_widget.get_root() if parent_widget is not None else None
    dialog.present(root)
