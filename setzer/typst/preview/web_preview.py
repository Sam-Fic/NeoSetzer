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

'''Typst 文档的预览：内嵌 Tinymist 自带的 Web 预览页面。

与 LaTeX 的 Poppler PDF 预览不同，这里用 WebKit 加载 Tinymist 预览任务的
data plane 页面（`http://127.0.0.1:<port>/`）。页面本身负责渲染与交互，
因此不需要在 Python 侧重新实现 PDF 翻页、缩放或选区。

构建里没有 WebKit 时（典型：Flatpak 包不带 WebKitGTK）不内嵌，改为在预览
区给出「在浏览器中打开」按钮，把同一个 127.0.0.1 页面交给宿主浏览器；实时
刷新与反向同步仍由 Tinymist 维持，丢掉的只有「预览嵌在窗口里」这件事。

反向同步（点击预览 → 编辑器）走 Tinymist 的既有协议：前端把点击位置发回
服务端，服务端经 LSP `window/showDocument` 通知我们，由 TypstLanguageClient
定位到源码。编辑器 → 预览的 `panelScrollTo` 在当前嵌入方式下拿不到稳定的
位置解析结果，因此不暴露同步入口（见 can_sync 处的说明）。
'''

import os

import gi
gi.require_version('Gtk', '4.0')
from gi.repository import Gtk, GLib
from setzer.app.ui_zoom import UIZoomManager

try:
    gi.require_version('WebKit', '6.0')
    from gi.repository import WebKit
    HAS_WEBKIT = True
except (ValueError, ImportError):
    HAS_WEBKIT = False

from setzer.app.service_locator import ServiceLocator
from setzer.helpers import install_guide, sandbox, uri_launcher
from setzer.helpers.observable import Observable


# 语言服务就绪的轮询间隔与上限：Tinymist 冷启动通常 0.2–1 秒，首次拉取
# 字体/缓存时可能更久。超时后保持占位页，等下一次构建或截图事件重试。
_POLL_INTERVAL_MS = 250
_MAX_POLLS = 80
# HTML 加载完成到首帧 SVG 就绪之间的等待（实测约 0.5–1s）。
_READY_DELAY_MS = 1200

# 页码轮询间隔：Tinymist 页面没有向宿主暴露滚动事件，只能定期读取
# `currentPosition`。1s 的精度对"记住上次看到第几页"足够，且开销可忽略。
_PAGE_POLL_MS = 1000

# Tinymist 预览前端把 `currentPosition` / `handleTypstLocation` 挂在
# `#typst-container` 上，并在 window 上导出 `handleTypstLocation`。
# 读取时原样保存 `currentPosition` 返回的页码（canvas 模式从其
# `data-page-number` 来，可能是 0-based；SVG 模式是 1-based），跳转时
# 按 render-mode 补偿，这样对两种页码基数都成立。读不到时返回 -1，
# 以便把 canvas 的合法页码 0 与"尚未就绪"区分开。
_JS_CURRENT_PAGE = '''
(function () {
  try {
    var container = document.getElementById('typst-container');
    var doc = document.querySelector('.typst-doc');
    if (!container || !doc || typeof container.currentPosition !== 'function') {
      return -1;
    }
    var position = container.currentPosition(doc);
    if (!position || typeof position.page !== 'number') {
      return -1;
    }
    return position.page;
  } catch (e) {
    return -1;
  }
})()
'''

_JS_JUMP_TO_PAGE = '''
(function (page) {
  var attempts = 0;
  function step() {
    try {
      var doc = document.querySelector('.typst-doc');
      var container = document.getElementById('typst-container');
      if (doc && container && typeof window.handleTypstLocation === 'function') {
        var target = doc.getAttribute('data-render-mode') === 'canvas' ? page + 1 : page;
        window.handleTypstLocation(doc, target, 0, 0);
        return;
      }
    } catch (e) {}
    if (++attempts < 40) {
      setTimeout(step, 250);
    }
  }
  step();
})(%d)
'''


class _PageRendererStub(object):
    '''Preview 在文档切换/关闭时会调用 page_renderer 的生命周期方法。

    Web 预览没有 PDF 页渲染器，全部 no-op 即可（保留接口以免调用点分叉）。
    '''

    def shutdown(self):
        pass

    def activate(self):
        pass

    def deactivate(self):
        pass


class _ZoomManagerStub(Observable):
    '''预览面板会读 zoom_manager 的档位/模式来更新工具栏。

    Web 页面自己管理缩放；这里给一个不参与计算的对象，使共用的工具栏
    更新逻辑无需分叉（相关按钮在 Typst 文档下会隐藏）。
    '''

    def __init__(self):
        Observable.__init__(self)
        self.zoom_mode = 'fit_to_width'
        self.zoom_level = None

    def get_zoom_level(self):
        return self.zoom_level


class TypstPreviewView(Gtk.Box):
    '''WebKit 页面 + 占位提示的容器。

    WebView 是 Overlay 的主子控件，占位提示作为覆盖层；两者不共享布局
    协商，WebView 从第一帧起就是最终尺寸。

    无 WebKit 的构建（Flatpak）没有 WebView，占位层兼职出口：说明 +「在
    浏览器中打开」按钮，其余布局不变，面板侧无需分支。
    '''

    def __init__(self):
        Gtk.Box.__init__(self)
        self.set_orientation(Gtk.Orientation.VERTICAL)
        self.set_vexpand(True)
        self.set_hexpand(True)
        self.add_css_class('typst-preview')

        self.overlay = Gtk.Overlay()
        self.overlay.set_vexpand(True)
        self.overlay.set_hexpand(True)
        self.append(self.overlay)

        self.web_view = None
        if HAS_WEBKIT:
            self.web_view = WebKit.WebView()
            self.web_view.set_vexpand(True)
            self.web_view.set_hexpand(True)
            self.overlay.set_child(self.web_view)

        self.placeholder = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=UIZoomManager.scale_px(12))
        self.placeholder.set_valign(Gtk.Align.CENTER)
        self.placeholder.set_halign(Gtk.Align.CENTER)
        self.placeholder.set_vexpand(True)
        self.placeholder.set_hexpand(True)
        self.overlay.add_overlay(self.placeholder)

        self.placeholder_label = Gtk.Label()
        self.placeholder_label.set_wrap(True)
        self.placeholder_label.set_max_width_chars(48)
        self.placeholder_label.set_justify(Gtk.Justification.CENTER)
        self.placeholder_label.add_css_class('dimmed')
        self.placeholder.append(self.placeholder_label)

        # 无 WebKit 时的出口：Tinymist 的预览页在宿主浏览器里打开。
        # 样式沿用预览区「说明 + pill 按钮」的先例（snippet_preview_view）。
        self.placeholder_button = Gtk.Button()
        self.placeholder_button.set_halign(Gtk.Align.CENTER)
        self.placeholder_button.add_css_class('pill')
        self.placeholder_button.set_visible(False)
        self.placeholder.append(self.placeholder_button)

        # 重度 Typst 用户的去处：本应用的 Typst 支持是附带功能，没有 WebKit
        # 的构建里内嵌预览更是只剩浏览器出口。推荐专用编辑器比自己补
        # WebKit（+150 MB / 构建 +30 分钟）更划算。
        self.placeholder_link = Gtk.Label()
        self.placeholder_link.set_wrap(True)
        self.placeholder_link.set_justify(Gtk.Justification.CENTER)
        self.placeholder_link.set_max_width_chars(48)
        self.placeholder_link.add_css_class('dimmed')
        self.placeholder_link.set_use_markup(True)
        self.placeholder_link.set_visible(False)
        self.placeholder_link.connect('activate-link', self.on_activate_link)
        self.placeholder.append(self.placeholder_link)

        self._action_handler_id = None

        self.show_placeholder(_('Waiting for the preview…'))

    def show_placeholder(self, message, action_label=None, on_click=None,
                         link_markup=None):
        '''显示占位说明；给了动作就顺带显示一颗按钮，给了 markup 就带一行链接。

        按钮只服务当前这条消息：每次调用都先解绑旧回调，否则上一屏的按钮
        会跟着新消息留下来，点下去执行的是上一条消息的动作。链接同理，
        默认不显示，避免残留在别的提示下面。
        '''
        self.placeholder_label.set_text(message)
        if self._action_handler_id is not None:
            self.placeholder_button.disconnect(self._action_handler_id)
            self._action_handler_id = None
        if action_label is not None and on_click is not None:
            self.placeholder_button.set_label(action_label)
            self._action_handler_id = self.placeholder_button.connect(
                'clicked', on_click)
            self.placeholder_button.set_visible(True)
        else:
            self.placeholder_button.set_visible(False)
        if link_markup is not None:
            self.placeholder_link.set_markup(link_markup)
            self.placeholder_link.set_visible(True)
        else:
            self.placeholder_link.set_visible(False)
        self.placeholder.set_visible(True)

    def on_activate_link(self, label, uri):
        '''Label 里的 <a href> 不会自己打开：GTK4 只发信号，必须自己接。

        沙盒内要走 portal，所以统一交给 uri_launcher；返回 True 阻止 GTK
        继续做它自己那套（在无沙盒的旧版本里会再开一次）。
        '''
        uri_launcher.open_uri(uri, self.get_root())
        return True

    def show_web(self):
        self.placeholder.set_visible(False)


class TypstWebPreview(Observable):
    '''Typst 文档的预览对象，接口与 setzer.document.preview.preview.Preview 对齐。'''

    # 预览面板据此跳过 LaTeX 专属的页码/缩放/diff 逻辑。
    is_typst_preview = True

    def __init__(self, document):
        Observable.__init__(self)
        self.document = document
        self.settings = document.settings

        self.view = TypstPreviewView()
        self.page_renderer = _PageRendererStub()
        self.zoom_manager = _ZoomManagerStub()
        # 构建产物路径（导出 PDF 用）；Web 预览本身不读它。
        self.pdf_filename = None
        # 兼容 LaTeX 预览的字段检查：Typst 没有 Poppler 文档、没有 diff。
        self.poppler_document = None
        self.pdf_is_stale = False
        self.layout = None
        self.diff_result_usable = False
        self.diff_refreshing = False
        self.showing_diff_pdf = False
        # 面板/菜单会读它决定"反色 PDF"这个开关的状态；Web 页面自己管主题。
        self.recolor_pdf = False
        # 编辑器 → 预览的滚动依赖 Tinymist 的 `panelScrollTo` 命令，由服务端
        # 用源码位置反查渲染坐标。在嵌入式 WebView 与会话组合下该反查拿不到
        # 稳定结果（独立运行 `tinymist preview` 的正常），因此不暴露同步
        # 入口，避免给出一个点了不动的按钮。反向不受影响。
        self.can_sync = False

        self._task_id = 'neosetzer-web-%d' % id(self)
        self._port = None
        self._loaded_url = None
        self._starting = False
        self._closed = False
        self._start_session = None
        self._kill_requested = False
        self._poll_count = 0
        self._poll_source = None
        self._ready_source = None
        self._pending_url = None
        self._load_polls = 0
        # 页码状态：current_page 由轮询从 Tinymist 页面读出；_restore_page
        # 是文档状态恢复时待跳转的页码（页面就绪后应用一次）。
        self.current_page = None
        self._restore_page = None
        self._page_ready = False
        self._page_poll_source = None

        self.document.connect('filename_change', self.on_filename_change)
        GLib.idle_add(self._schedule_start)

    # ---- 生命周期 --------------------------------------------------------

    def _session(self):
        client = getattr(self.document, 'typst_lsp', None)
        if client is None:
            return None
        return getattr(client, 'session', None)

    def _filename(self):
        filename = self.document.get_filename()
        if filename is None:
            return None
        return os.path.abspath(filename)

    def ensure_started(self):
        '''面板把本预览设为当前展示目标时调用：补一次启动尝试。'''
        if self._closed:
            return
        if self._loaded_url is not None:
            # 任务已在跑：无 WebKit 时把出口按钮摆回来（切走时被覆盖过）。
            if not HAS_WEBKIT:
                self._show_browser_action()
            return
        self._poll_count = 0
        # 已有轮询链时只重置计数；重复 timeout_add 会覆盖 source id，
        # 导致旧链无法在 shutdown 时取消。
        if self._poll_source is None:
            self._schedule_start()

    def _on_poll(self):
        # timeout 已触发，先清空 source id；回调返回 False 后 GLib 不会再移除它。
        self._poll_source = None
        return self._schedule_start()

    def _schedule_start(self):
        if self._closed:
            return False
        filename = self._filename()
        if filename is None:
            self.view.show_placeholder(_('Save the document to see its preview'))
            return False
        if self._loaded_url is not None:
            if not HAS_WEBKIT:
                self._show_browser_action()
            return False
        # 多个 Typst 文档共享一个 Tinymist 工程时，每个 preview 任务都会抢
        # 同一个 primary 预览槽。只让当前预览目标启动任务，其余等面板切过来
        # 再启动（见 ensure_started）。
        workspace = ServiceLocator.get_workspace()
        if workspace is not None:
            try:
                target = workspace.get_preview_target_document()
            except Exception:
                target = None
            if target is not None and target is not self.document:
                self.view.show_placeholder(
                    _('The preview follows the active document'))
                return False
        session = self._session()
        if session is None or not session.ready:
            # 语言服务可能还没构造（工具链挂接顺序）或仍在 initialize。
            self._poll_count += 1
            if self._poll_count > _MAX_POLLS:
                self.view.show_placeholder(
                    _('Tinymist is not available. Typst preview needs tinymist.'))
                return False
            if self._poll_source is None:
                self._poll_source = GLib.timeout_add(_POLL_INTERVAL_MS, self._on_poll)
            return False
        self._start_preview(session, filename)
        return False

    def _start_preview(self, session, filename):
        if self._starting or self._closed:
            return
        self._starting = True
        self._start_session = session
        self._kill_requested = False
        self.view.show_placeholder(_('Starting preview…'))

        root = ''
        client = getattr(self.document, 'typst_lsp', None)
        if client is not None:
            root = client._root_dir() or ''
        args = ['--task-id', self._task_id, '--data-plane-host', '127.0.0.1:0',
                '--invert-colors', 'auto']
        if root:
            args.extend(['--root', root])
        args.append(filename)

        session.start_preview_task(self._task_id, args, self._on_preview_started)

    def _on_preview_started(self, result, error):
        self._starting = False
        if self._closed:
            # shutdown 时启动请求仍在途，无法确认服务端是否已创建任务。
            # 现在响应已返回，补发一次 kill；_start_session 不依赖可能已
            # detach 的 document.typst_lsp。
            self._kill_preview()
            return
        # 正常响应后不再需要额外持有 session；后续关闭仍可从 document 取得，
        # 且 Document.shutdown 已调整为先于 LSP detach 关闭预览。
        self._start_session = None
        port = None
        if isinstance(result, dict):
            port = result.get('dataPlanePort')
        if not port:
            self.view.show_placeholder(
                _('Tinymist could not start the preview'))
            return
        self._port = port
        self._pending_url = 'http://127.0.0.1:%d/' % port
        self._loaded_url = self._pending_url
        if not HAS_WEBKIT:
            self._show_browser_action()
            return
        self.view.show_web()
        self.view.web_view.connect('load-changed', self._on_load_changed)
        # 等 GTK 完成一轮布局、WebView 拿到真实尺寸后再 load_uri：WebKit 在
        # 0×0 视口下初始化会让页面按错误尺寸排版。
        self._load_polls = 0
        GLib.timeout_add(400, self._load_when_ready)

    def _show_browser_action(self):
        '''无 WebKit 时的预览出口：说明 +「在浏览器中打开」（Flatpak 里再推荐一次专用编辑器）。

        可重复调用——预览任务还活着但占位区被别的消息（「预览跟随当前文档」）
        覆盖过之后，靠它把按钮摆回来。没有它的话，切走再切回来会永远停在
        那句「跟随当前文档」上，按钮消失。
        '''
        if self._loaded_url is None:
            return
        # 两种情形要分开说：deb / 发行版缺的是「装个包就好」，Flatpak 里
        # WebKit 根本不在运行时，装不了——那种情况才该把人引向别的应用。
        if sandbox.is_flatpak():
            message = _('This build has no embedded WebKit. The Typst preview opens in your browser.')
            # 本应用的 Typst 支持是附带功能，为它编 150 MB 的 WebKit 不划算，
            # 重度用户直接推荐专用编辑器。
            link = _('For serious Typst work, use <a href="https://flathub.org/apps/net.trowell.typesetter">Typesetter</a> — a dedicated Typst editor')
        else:
            message = install_guide.missing_webkit_message()
            link = None
        # flatpak 默认与宿主共享网络命名空间，宿主浏览器能直连这个
        # 127.0.0.1 端口；页面实时刷新与「点预览跳源码」由 Tinymist 维持。
        self.view.show_placeholder(
            message, _('Open preview in browser'), self._on_open_in_browser,
            link)

    def _on_open_in_browser(self, button=None):
        '''把 Tinymist 预览页丢给宿主浏览器（沙盒内必须走 portal）。'''
        if self._loaded_url is None:
            return
        uri_launcher.open_uri(self._loaded_url, self.view.get_root())

    def _load_when_ready(self):
        if self._closed:
            return False
        web_view = self.view.web_view
        if web_view is None:
            return False
        if web_view.get_width() < 2 or web_view.get_height() < 2:
            self._load_polls += 1
            if self._load_polls < 100:
                return True
        web_view.load_uri(self._pending_url)
        return False

    def _on_load_changed(self, web_view, event):
        if event != WebKit.LoadEvent.FINISHED:
            return
        if self._ready_source is not None:
            return
        # FINISHED 只代表 HTML/JS 加载完，首帧 SVG 还要再等一次编译回流；
        # 稍后再通知面板刷新，避免读到空页面尺寸。
        self._ready_source = GLib.timeout_add(_READY_DELAY_MS, self._mark_ready)

    def _mark_ready(self):
        self._ready_source = None
        if self._closed:
            return False
        self._page_ready = True
        # 通知面板刷新（按钮/占位状态）。
        self.add_change_code('pdf_changed')
        self._apply_restore_page()
        self._schedule_page_poll()
        return False

    # ---- 页码持久化 ------------------------------------------------------

    def set_initial_page(self, page):
        '''文档状态恢复时调用：页面就绪后跳到保存的页码。

        页码沿用 `currentPosition` 的原始基数（canvas 可能从 0 开始），
        负数视为无效。
        '''
        try:
            page = int(page)
        except (TypeError, ValueError):
            return
        if page < 0:
            return
        self._restore_page = page
        if self._page_ready:
            self._apply_restore_page()

    def get_current_page(self):
        page = self.current_page
        if isinstance(page, int) and page >= 0:
            return page
        # 页面尚未就绪（重启后刚开始加载就退出）：保存值仍是"上次看到第几页"。
        if isinstance(self._restore_page, int) and self._restore_page >= 0:
            return self._restore_page
        return None

    def _apply_restore_page(self):
        if self._restore_page is None or self.view.web_view is None:
            return
        page = self._restore_page
        self._restore_page = None
        self._evaluate(_JS_JUMP_TO_PAGE % page, None)

    def _schedule_page_poll(self):
        if self._page_poll_source is None:
            self._page_poll_source = GLib.timeout_add(
                _PAGE_POLL_MS, self._poll_page)

    def _poll_page(self):
        if self._closed or self._loaded_url is None:
            self._page_poll_source = None
            return False
        self._evaluate(_JS_CURRENT_PAGE, self._on_page_result)
        return True

    def _evaluate(self, script, callback):
        web_view = self.view.web_view
        if web_view is None:
            return
        try:
            web_view.evaluate_javascript(
                script, -1, None, None, None, callback, None)
        except Exception:
            pass

    def _on_page_result(self, web_view, result, user_data=None):
        if self._closed:
            return
        try:
            value = web_view.evaluate_javascript_finish(result)
        except GLib.Error:
            return
        if value is None or not value.is_number():
            return
        page = value.to_int32()
        if page >= 0:
            self.current_page = page

    def _stop_page_poll(self):
        if self._page_poll_source is not None:
            GLib.source_remove(self._page_poll_source)
            self._page_poll_source = None

    def _kill_preview(self):
        '''停止当前任务；启动请求在途时由完成回调再次调用。'''
        if self._kill_requested or self._starting:
            return
        session = self._start_session or self._session()
        if session is not None:
            try:
                session.execute_command(
                    'tinymist.doKillPreview', [self._task_id],
                    lambda result, error: None)
            except Exception:
                pass
        self._kill_requested = True
        # 不在启动请求在途时释放 session：完成回调还要用它补发 kill。
        self._start_session = None

    def shutdown(self):
        if self._closed:
            return
        self._closed = True
        self._stop_page_poll()
        if self._poll_source is not None:
            GLib.source_remove(self._poll_source)
            self._poll_source = None
        if self._ready_source is not None:
            GLib.source_remove(self._ready_source)
            self._ready_source = None
        try:
            self.document.disconnect('filename_change', self.on_filename_change)
        except (TypeError, KeyError, AttributeError):
            pass
        if self._loaded_url is not None or self._starting:
            self._kill_preview()
        if self.view.web_view is not None:
            self.view.web_view.stop_loading()

    def on_filename_change(self, document, filename=None):
        '''另存为后预览任务仍指向旧文件：销毁并重建。'''
        if self._closed:
            return
        if self._loaded_url is None:
            self._schedule_start()
            return
        self._kill_preview()
        self._port = None
        self._loaded_url = None
        self.can_sync = False
        self._poll_count = 0
        self._page_ready = False
        self._stop_page_poll()
        if self._ready_source is not None:
            GLib.source_remove(self._ready_source)
            self._ready_source = None
        GLib.idle_add(self._schedule_start)

    # ---- 与 LaTeX Preview 的兼容接口 ------------------------------------

    def set_pdf_filename(self, pdf_filename):
        self.pdf_filename = pdf_filename
        self.add_change_code('pdf_changed')

    def set_pdf_is_stale(self, stale):
        # Web 预览跟随编辑器实时刷新，没有"过期 PDF"概念。
        pass

    def load_pdf(self, external_reload=False, display_path=None):
        pass
