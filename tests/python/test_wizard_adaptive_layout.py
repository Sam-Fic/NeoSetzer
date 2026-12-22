#!/usr/bin/env python3
# coding: utf-8

"""Contracts for the document wizard's responsive layout.

Most checks are cheap static contracts. The document-class reflow test is the
exception: it instantiates the real ``DocumentClassPageView`` under a display so
a regression like calling ``add_breakpoint`` on a plain ``Gtk.Box`` (no such
method) or referencing the non-existent ``size-request`` widget property fails
loudly instead of being "locked in" by a source-string grep.
"""

import ast
import builtins
import os
import time
import unittest


REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))

# Real-GTK section. Skip cleanly when no display is available; test-headless
# runs this under Xvfb with GDK_BACKEND=x11.
builtins._ = getattr(builtins, '_', lambda message: message)
gtk_ready = False
try:
    import gi
    gi.require_version('Gtk', '4.0')
    gi.require_version('Adw', '1')
    from gi.repository import Adw, Gdk, GLib, Gtk
    Gtk.init()
    gtk_ready = Gdk.Display.get_default() is not None
except Exception:
    gtk_ready = False

if gtk_ready:
    Adw.init()


def pump(ms=160):
    loop = GLib.MainLoop()
    GLib.timeout_add(ms, loop.quit)
    loop.run()


def pump_until(predicate, limit=1200):
    context = GLib.MainContext.default()
    for _ in range(limit):
        context.iteration(False)
        if predicate():
            return True
        time.sleep(0.002)
    return predicate()



def method_source(relative_path, class_name, method_name='__init__'):
    path = os.path.join(REPO, relative_path)
    with open(path, encoding='utf-8') as f:
        tree = ast.parse(f.read())
    cls = next(node for node in tree.body
               if isinstance(node, ast.ClassDef) and node.name == class_name)
    method = next(node for node in cls.body
                  if isinstance(node, ast.FunctionDef) and node.name == method_name)
    return ast.unparse(method)


def class_source(relative_path, class_name):
    path = os.path.join(REPO, relative_path)
    with open(path, encoding='utf-8') as f:
        tree = ast.parse(f.read())
    cls = next(node for node in tree.body
               if isinstance(node, ast.ClassDef) and node.name == class_name)
    return ast.unparse(cls)


class TestWizardAdaptiveLayout(unittest.TestCase):

    def test_dialog_gets_a_comfortable_minimum_size(self):
        '''对话框有明确的初始/最小内容尺寸，但不锁死为单一桌面尺寸。'''
        source = method_source(
            'setzer/dialogs/document_wizard/document_wizard_viewgtk.py',
            'DocumentWizardView')
        self.assertIn('self.set_content_width(UIZoomManager.scale_px(840))', source)
        self.assertIn('self.set_content_height(UIZoomManager.scale_px(900))', source)
        self.assertNotIn('topbox.set_size_request(', source)

    def test_template_actions_are_grouped_in_a_menu(self):
        source = method_source(
            'setzer/dialogs/document_wizard/document_wizard_viewgtk.py',
            'DocumentWizardView')
        self.assertIn('Gtk.MenuButton()', source)
        self.assertIn('Gio.Menu()', source)
        self.assertIn('set_menu_model', source)
        self.assertIn("'wizard.save-as-preset'", source)
        self.assertNotIn("'wizard.save-document-template'", source)
        self.assertIn('self.headerbar.pack_start(self.template_actions_button)', source)
        self.assertNotIn('template_actions_box.append(self.save_template_button)', source)
        self.assertNotIn(
            'template_actions_box.append(self.save_document_template_button)', source)
        self.assertNotIn('self.headerbar.pack_start(self.save_template_button)', source)
        self.assertNotIn(
            'self.headerbar.pack_start(self.save_document_template_button)', source)

    def test_document_class_chooser_uses_breakpointbin_host(self):
        '''文档类选择页的断点必须挂在真正的宿主上，而不是 PageView(Box)。

        运行时的真实重排行为见 DocumentClassReflowBehaviorTest；这里只守住两条
        源码结构约束（这两点若被改回去会让 GTK 报 CRITICAL / AttributeError，
        但没有便宜的方式静态发现）：断点宿主是 Adw.BreakpointBin，且预览用的是
        合法的 width-request 而非不存在的 size-request。'''
        source = method_source(
            'setzer/dialogs/document_wizard/pages/page_document_class.py',
            'DocumentClassPageView')
        # 宿主：BreakpointBin 包住滚动容器，断点加在 bin 上。
        self.assertIn('Adw.BreakpointBin()', source)
        self.assertIn('self.layout_bin.set_child(scrolled)', source)
        self.assertIn('self.layout_bin.add_breakpoint(', source)
        self.assertIn('self.append(self.layout_bin)', source)
        # 绝不能再调用 Box 上不存在的 add_breakpoint（历史崩溃点）。
        self.assertNotIn('self.add_breakpoint(', source)
        # 预览重排用的是合法属性 width-request，不是 size-request。
        self.assertIn("self.preview_container, 'width-request', -1", source)
        self.assertNotIn("'size-request'", source)
        # 阈值仍按并排算术，宿主/滚动下限改为堆叠后的最宽行，保证可被压窄。
        self.assertIn(
            "self.inner, 'orientation', Gtk.Orientation.VERTICAL", source)
        self.assertIn('Adw.BreakpointConditionLengthType.MAX_WIDTH', source)
        self.assertIn('minimum_size=self.NARROW_STACK_MIN_WIDTH', source)
        # Adw.breakpoint_add 只持弱引用：presenter 必须保住断点。
        observe_source = method_source(
            'setzer/dialogs/document_wizard/pages/page_document_class.py',
            'DocumentClassPage', 'observe_view')
        self.assertIn('self.layout_breakpoint = self.view.layout_breakpoint',
                      observe_source)

    def test_group_titles_are_plain_labels_not_list_rows(self):
        '''分组标题是普通 Gtk.Label，不能作为 Gtk.ListBoxRow 塞进列表。'''
        source = method_source(
        'setzer/dialogs/document_wizard/pages/page_document_class.py',
        'DocumentClassPageView')
        self.assertIn('heading = Gtk.Label(label=group_title)', source)
        self.assertIn("heading.add_css_class('heading')", source)
        self.assertIn('self.class_groups_box.append(heading)', source)
        self.assertNotIn('Gtk.ListBoxRow()', source)
        self.assertIn('self.inner.append(self.class_groups_box)', source)

    def test_document_class_groups_have_exclusive_selection(self):
        '''两个独立 ListBox 之间只能保留一个文档类选中项。

        BROWSE 会拒绝清空已有选择，必须使用允许空选择的 SINGLE；恢复预设
        时即使目标行已选中、不会再发 row-selected，也要显式同步其它分组。
        '''
        view_source = method_source(
            'setzer/dialogs/document_wizard/pages/page_document_class.py',
            'DocumentClassPageView')
        observe_source = method_source(
            'setzer/dialogs/document_wizard/pages/page_document_class.py',
            'DocumentClassPage', 'observe_view')
        load_source = method_source(
            'setzer/dialogs/document_wizard/pages/page_document_class.py',
            'DocumentClassPage', 'load_presets')
        clear_source = method_source(
            'setzer/dialogs/document_wizard/pages/page_document_class.py',
            'DocumentClassPage', '_sync_document_class_selection')
        self.assertIn(
            'group_list.set_selection_mode(Gtk.SelectionMode.SINGLE)', view_source)
        self.assertNotIn(
            'group_list.set_selection_mode(Gtk.SelectionMode.BROWSE)', view_source)
        self.assertIn('self._sync_document_class_selection(row)', observe_source)
        self.assertIn('self._sync_document_class_selection(row)', load_source)
        self.assertIn('for other_class, other_row in self.view.list_rows.items():', clear_source)
        self.assertIn('if other_class != document_class:', clear_source)
        self.assertIn('other_row.get_parent().unselect_row(other_row)', clear_source)
        self.assertIn('self.view.list = current_row.get_parent()', clear_source)

    def test_template_combo_explains_its_empty_state(self):
        '''预设下拉必须用 tooltip 说明：只有先保存过才会有选项。

        向导里只有“预设”（wizard settings），没有源模板：模板已合并为
        ~/Templates 里的 .tex 文件，入口在菜单的 “New Document from Template…”。
        '''
        source = method_source(
            'setzer/dialogs/document_wizard/pages/page_document_class.py',
            'DocumentClassPageView')
        self.assertIn('self.templates_combo.set_tooltip_text(', source)
        self.assertIn('“Save as Preset”', source)
        self.assertIn('otherwise only “None” is listed.', source)
        self.assertNotIn('document_templates_combo', source)

    def test_scroll_policies_use_set_policy_not_dead_attributes(self):
        '''Gtk.ScrolledWindow 的滚动策略只认 set_policy()；给对象赋
        .hscrollbar_policy / .vscrollbar_policy 不会调用 Gtk 属性 setter，
        真属性仍是 AUTOMATIC，等于“禁用横向滚动”从未生效。'''
        files = [
            'setzer/dialogs/document_wizard/pages/page.py',
            'setzer/dialogs/preamble_assistant.py',
        ]
        for relative_path in files:
            with open(os.path.join(REPO, relative_path), encoding='utf-8') as f:
                text = f.read()
            ast.parse(text)
            self.assertNotIn('.hscrollbar_policy =', text, relative_path)
            self.assertNotIn('.vscrollbar_policy =', text, relative_path)
            self.assertIn('set_policy(', text, relative_path)

        page_view = method_source(
            'setzer/dialogs/document_wizard/pages/page.py', 'PageView', 'wrap_content')
        # 具备窄屏重排的子级（传 minimum_size）关闭横向滚动；其余子级
        # 退回 AUTOMATIC，宁可滚动也不裁掉右侧。
        self.assertIn('set_policy(', page_view)
        self.assertIn('Gtk.PolicyType.NEVER if minimum_size is not None', page_view)
        self.assertIn('else Gtk.PolicyType.AUTOMATIC', page_view)


@unittest.skipUnless(gtk_ready, 'GTK display not available')
class DocumentClassReflowBehaviorTest(unittest.TestCase):
    '''Instantiate the real DocumentClassPageView and drive its allocated width,
    asserting the breakpoint actually reflows the layout (and that none of the
    host wiring raises at runtime — the crash the static grep used to hide).'''

    def setUp(self):
        from setzer.app.ui_zoom import UIZoomManager
        from setzer.app.service_locator import ServiceLocator
        self._saved_zoom = (
            UIZoomManager.zoom_level, UIZoomManager.system_scale,
            UIZoomManager._explicit_init, UIZoomManager._dpi_ready,
            UIZoomManager._level_restored)
        # The breakpoint arithmetic is written in design pixels (762); freeze the
        # effective zoom to 1.0 so allocations match it instead of drifting per
        # machine DPI.
        UIZoomManager.zoom_level = 1.0
        UIZoomManager.system_scale = 1.0
        UIZoomManager._explicit_init = True
        UIZoomManager._dpi_ready = True
        UIZoomManager._level_restored = True

        self._saved_resources = ServiceLocator.resources_path
        ServiceLocator.set_resources_path(
            os.path.join(REPO, 'data', 'resources'))

        from setzer.dialogs.document_wizard.pages.page_document_class import (
            DocumentClassPageView)

        # Constructing the view is itself the regression check: the old code
        # called Gtk.Box.add_breakpoint (AttributeError) and an add_setter on the
        # non-existent 'size-request' property (Adwaita CRITICAL).
        self.view = DocumentClassPageView()

        self.window = Gtk.Window()
        self.holder = Gtk.Fixed()
        self.holder.put(self.view, 0, 0)
        self.window.set_child(self.holder)
        self.window.present()
        pump(180)
        self.addCleanup(self.window.destroy)
        self.addCleanup(self._restore)

    def _restore(self):
        from setzer.app.ui_zoom import UIZoomManager
        from setzer.app.service_locator import ServiceLocator
        (UIZoomManager.zoom_level, UIZoomManager.system_scale,
         UIZoomManager._explicit_init, UIZoomManager._dpi_ready,
         UIZoomManager._level_restored) = self._saved_zoom
        ServiceLocator.set_resources_path(self._saved_resources)

    def _set_width(self, width):
        self.view.set_size_request(width, 640)
        self.assertTrue(
            pump_until(lambda: self.view.get_width() == width),
            'view 未分配到请求宽度：%s / %s' % (width, self.view.get_width()))

    def _inner_orientation(self):
        return self.view.inner.get_orientation()

    def _preview_width_request(self):
        return self.view.preview_container.get_size_request()[0]

    def test_wide_allocates_side_by_side(self):
        self._set_width(900)
        self.assertTrue(pump_until(
            lambda: self._inner_orientation() == Gtk.Orientation.HORIZONTAL))
        self.assertEqual(self._preview_width_request(), 366)

    def test_narrow_allocates_vertical_stack(self):
        # 900 first so the horizontal baseline is established, then shrink below
        # the 762 breakpoint threshold.
        self._set_width(900)
        pump_until(
            lambda: self._inner_orientation() == Gtk.Orientation.HORIZONTAL)
        self._set_width(500)
        self.assertTrue(pump_until(
            lambda: self._inner_orientation() == Gtk.Orientation.VERTICAL),
            '窄于断点阈值时未改为纵向堆叠')
        self.assertEqual(self._preview_width_request(), -1)

    def test_reflow_is_reversible(self):
        self._set_width(500)
        self.assertTrue(pump_until(
            lambda: self._inner_orientation() == Gtk.Orientation.VERTICAL))
        self._set_width(900)
        self.assertTrue(pump_until(
            lambda: self._inner_orientation() == Gtk.Orientation.HORIZONTAL))
        # Adw restores the value captured before the breakpoint applied.
        self.assertEqual(self._preview_width_request(), 366)

    def test_host_is_breakpointbin_not_the_page_box(self):
        self.assertIsInstance(self.view.layout_bin, Adw.BreakpointBin)
        # The page view is a plain Box and must not host breakpoints itself.
        self.assertFalse(hasattr(self.view, 'add_breakpoint'))


if __name__ == '__main__':
    unittest.main()

