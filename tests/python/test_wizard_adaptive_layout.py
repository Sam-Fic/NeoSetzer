#!/usr/bin/env python3
# coding: utf-8

"""Static contracts for the document wizard's responsive layout."""

import ast
import os
import unittest


REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))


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

    def test_document_class_chooser_reflows_to_one_column_when_narrow(self):
        '''文档类选择页默认双栏（列表 + 预览并排），窄于并排所需宽度时
        通过本页断点改为纵向堆叠，而不是让固定宽度的两栏溢出视口。
        横向滚动必须关闭，否则窄屏下只是出现横向滚动条/右侧被裁切。'''
        source = method_source(
            'setzer/dialogs/document_wizard/pages/page_document_class.py',
            'DocumentClassPageView')
        observe_source = method_source(
            'setzer/dialogs/document_wizard/pages/page_document_class.py',
            'DocumentClassPage', 'observe_view')
        self.assertIn(
            'Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, '
            'spacing=UIZoomManager.scale_px(24))',
            source)
        self.assertIn('self.inner.append(self.class_groups_box)', source)
        self.assertIn('self.inner.append(self.preview_container)', source)
        self.assertIn('self.content.append(self.inner)', source)
        self.assertIn('self.append(self.wrap_content(', source)
        self.assertIn('minimum_size=self.WIDE_LAYOUT_MIN_WIDTH', source)
        # 断点条件用并排所需宽度（348 + 366 + 24 + 2 × 12 边距）。
        self.assertIn('WIDE_LAYOUT_MIN_WIDTH = 348 + 366 + 24 + 24',
                      class_source(
                          'setzer/dialogs/document_wizard/pages/page_document_class.py',
                          'DocumentClassPageView'))
        self.assertIn('Adw.BreakpointConditionLengthType.MAX_WIDTH', source)
        self.assertIn(
            "self.inner, 'orientation', Gtk.Orientation.VERTICAL", source)
        self.assertIn("self.preview_container, 'size-request', -1", source)
        self.assertIn('self.add_breakpoint(self.layout_breakpoint)', source)
        # Adw.breakpoint_add 只持弱引用：presenter 必须保住断点。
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

if __name__ == '__main__':
    unittest.main()
