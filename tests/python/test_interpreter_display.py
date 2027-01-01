#!/usr/bin/env python3
# coding: utf-8
#
# 引擎显示链：describe_interpreter 的来源标注 + 文档菜单的标题/说明行。
#
# 文档菜单和文档属性页都靠 describe_interpreter 回答"用哪个引擎、为什么"，
# 所以这里钉住来源映射与 PhiTeX 例外：两处 UI 一旦各自重新实现一遍优先链，
# 迟早会出现"实际用 A、界面显示 B"的漂移。

import ast
import types
import unittest
from pathlib import Path

import setzer.helpers.interpreter_labels as labels

# 应用启动时才把 _ 注入内建命名空间；测试里给这个模块补一份直通实现。
labels._ = lambda text: text

ROOT = Path(__file__).resolve().parents[2]
BUILD_SYSTEM = 'setzer/document/build_system/build_system.py'
DOCUMENT_MENU = 'setzer/popovers/shortcutsbar/document_menu.py'
DOCUMENT_PROPERTIES = 'setzer/dialogs/document_properties/document_properties.py'
DOCUMENT_PROPERTIES_VIEW = 'setzer/dialogs/document_properties/document_properties_viewgtk.py'
SHORTCUTSBAR = 'setzer/workspace/shortcutsbar/shortcutsbar.py'
SHORTCUTSBAR_VIEW = 'setzer/workspace/shortcutsbar/shortcutsbar_viewgtk.py'


def load_method(relative_path, class_name, method_name, namespace):
    source = ROOT / relative_path
    tree = ast.parse(source.read_text(encoding='utf-8'))
    cls = next(node for node in tree.body
               if isinstance(node, ast.ClassDef) and node.name == class_name)
    fn = next(node for node in cls.body
              if isinstance(node, ast.FunctionDef) and node.name == method_name)
    exec(compile(ast.Module(body=[fn], type_ignores=[]), str(source), 'exec'), namespace)
    return namespace[method_name]


class Magic:
    def __init__(self, program):
        self.program = program


class FakeBuildSystem:
    '''只实现 describe_interpreter 用到的访问点。'''

    def __init__(self, configured, source, document_override=None):
        self.latex_interpreter = document_override
        self.configured = configured
        self.source = source

    def _project_build_data(self):
        return None, {}

    def _effective_build_value_with_source(self, preference_key, project_data,
                                           project_key=None):
        return self.configured, self.source


def describe(build_system, text=''):
    namespace = {'parse_magic_comments': lambda t: Magic(t or None)}
    method = load_method(BUILD_SYSTEM, 'BuildSystem', 'describe_interpreter', namespace)
    return method(build_system, text)


class DescribeInterpreterTest(unittest.TestCase):

    def test_global_preference(self):
        self.assertEqual(describe(FakeBuildSystem('xelatex', 'global')), ('xelatex', 'global'))

    def test_project_configuration(self):
        self.assertEqual(describe(FakeBuildSystem('tectonic', 'project')),
                         ('tectonic', 'project'))

    def test_document_override_beats_project_and_global(self):
        bs = FakeBuildSystem('xelatex', 'global', document_override='lualatex')
        self.assertEqual(describe(bs), ('lualatex', 'document'))

    def test_magic_comment_overrides_the_configured_engine(self):
        self.assertEqual(describe(FakeBuildSystem('xelatex', 'global'), 'pdflatex'),
                         ('pdflatex', 'comment'))

    def test_magic_comment_cannot_replace_phitex(self):
        # PhiTeX 自己读注释挑引擎，外层再换成 texlive 引擎会绕过它的 session。
        self.assertEqual(describe(FakeBuildSystem('phitex', 'global'), 'xelatex'),
                         ('phitex', 'global'))

    def test_phitex_from_document_keeps_document_source(self):
        bs = FakeBuildSystem('phitex', 'global', document_override='phitex')
        self.assertEqual(describe(bs, 'xelatex'), ('phitex', 'document'))


class FakeBuilder:
    '''记录 DocumentMenu.__init__ 的调用序列，不碰 GTK。'''

    def __init__(self):
        self.pages = []
        self.actions = []      # (page, label, action, parameter)
        self.labels = []       # (page, label)
        self.submenus = []     # (title, page)
        self.separators = []   # page

    def add_page(self, pagename, label=None):
        self.pages.append((pagename, label))

    def add_insert_symbol_item(self, *args, **kwargs):
        pass

    def add_before_after_item(self, *args, **kwargs):
        pass

    def add_action_button(self, page, title, action, parameter=None,
                          icon=None, shortcut=None):
        self.actions.append((page, title, action, parameter))

    def add_label_item(self, page, title):
        self.labels.append((page, title))

    def add_menu_button(self, title, page):
        self.submenus.append((title, page))

    def add_separator(self, page='main'):
        self.separators.append(page)


def build_menu(interpreter_info, interpreter_fallback=None):
    namespace = {
        'GioMenuBuilder': FakeBuilder,
        'GLib': types.SimpleNamespace(Variant=lambda kind, value: (kind, value)),
        '_': labels._,
        'interpreter_name': labels.interpreter_name,
        'interpreter_source': labels.interpreter_source,
    }
    init = load_method(DOCUMENT_MENU, 'DocumentMenu', '__init__', namespace)
    builder = FakeBuilder()
    init(builder, interpreter_info=interpreter_info,
         interpreter_fallback=interpreter_fallback)
    return builder


class DocumentMenuInterpreterTest(unittest.TestCase):

    def test_submenu_title_shows_the_effective_engine(self):
        menu = build_menu(('xelatex', 'global'))
        self.assertIn(('Build Interpreter: XeLaTeX', 'interpreter-submenu'),
                      menu.submenus)

    def test_info_row_explains_the_source(self):
        menu = build_menu(('xelatex', 'global'))
        self.assertEqual(menu.labels, [
            ('interpreter-submenu',
             'Currently using XeLaTeX (from preferences)'),
        ])
        self.assertIn('interpreter-submenu', menu.separators)

    def test_comment_source_names_the_magic_comment(self):
        menu = build_menu(('pdflatex', 'comment'))
        self.assertEqual(len(menu.labels), 1)
        self.assertIn('% !TEX program', menu.labels[0][1])

    def test_no_build_system_keeps_the_plain_submenu(self):
        menu = build_menu(None)
        self.assertEqual(menu.labels, [])
        self.assertIn(('Build Interpreter', 'interpreter-submenu'), menu.submenus)

    def test_override_entries_are_unchanged(self):
        menu = build_menu(('xelatex', 'global'))
        targets = [parameter for (page, _title, action, parameter) in menu.actions
                   if action == 'win.set-build-interpreter']
        self.assertEqual(targets, [
            ('s', 'default'),
            ('s', 'pdflatex'),
            ('s', 'xelatex'),
            ('s', 'lualatex'),
            ('s', 'tectonic'),
            ('s', 'phitex'),
        ])

    def test_default_item_names_the_project_fallback(self):
        # 项目 profile 覆盖了 Interpreter：清掉文档级覆盖落到项目值。
        menu = build_menu(('xelatex', 'document'),
                          interpreter_fallback=('tectonic', 'project'))
        default = [title for (page, title, action, parameter) in menu.actions
                   if page == 'interpreter-submenu'
                   and action == 'win.set-build-interpreter'
                   and parameter == ('s', 'default')]
        self.assertEqual(default, ['Follow Project Configuration (Tectonic)'])

    def test_default_item_names_the_global_fallback(self):
        menu = build_menu(('xelatex', 'document'),
                          interpreter_fallback=('xelatex', 'global'))
        default = [title for (page, title, action, parameter) in menu.actions
                   if page == 'interpreter-submenu'
                   and action == 'win.set-build-interpreter'
                   and parameter == ('s', 'default')]
        self.assertEqual(default, ['Follow Global Default (XeLaTeX)'])

    def test_default_item_without_fallback_stays_generic(self):
        menu = build_menu(None)
        default = [title for (page, title, action, parameter) in menu.actions
                   if page == 'interpreter-submenu'
                   and action == 'win.set-build-interpreter'
                   and parameter == ('s', 'default')]
        self.assertEqual(default, ['Follow Global Default'])


class InterpreterFallbackTest(unittest.TestCase):
    '''清除每文档覆盖后的落点：项目配置 > 全局偏好，且不受文档覆盖影响。'''

    class Resolver:
        def __init__(self, project_data, global_value):
            self.project_data = project_data
            self.settings = types.SimpleNamespace(
                get_value=lambda section, key: global_value)

        def _project_build_data(self):
            return None, self.project_data

    def resolve(self, project_data, global_value):
        def fail_if_called(document, key):
            raise AssertionError('fallback must skip document overrides')
        namespace = {
            'DocumentSettings': types.SimpleNamespace(
                get_document_override=fail_if_called),
        }
        with_source = load_method(
            BUILD_SYSTEM, 'BuildSystem',
            '_effective_build_value_with_source', namespace)
        fallback = load_method(
            BUILD_SYSTEM, 'BuildSystem',
            'describe_interpreter_fallback', namespace)
        resolver = self.Resolver(project_data, global_value)
        resolver._effective_build_value_with_source = (
            lambda *args, **kwargs: with_source(resolver, *args, **kwargs))
        return fallback(resolver)

    def test_project_override_beats_global(self):
        self.assertEqual(self.resolve({'interpreter': 'tectonic'}, 'xelatex'),
                         ('tectonic', 'project'))

    def test_global_used_when_profile_inherits(self):
        self.assertEqual(self.resolve({'interpreter': None}, 'xelatex'),
                         ('xelatex', 'global'))

    def test_missing_project_configuration_falls_back_to_global(self):
        self.assertEqual(self.resolve({}, 'lualatex'), ('lualatex', 'global'))


class InterpreterLabelsTest(unittest.TestCase):

    def test_typst_fixed_engine_label(self):
        self.assertEqual(labels.interpreter_name('typst'), 'Typst')

    def test_properties_row_omits_empty_source_parentheses(self):
        class Row:
            subtitle = None
            visible = None

            def set_subtitle(self, text):
                self.subtitle = text

            def set_visible(self, visible):
                self.visible = visible

        row = Row()
        dialog = types.SimpleNamespace(
            view=types.SimpleNamespace(row_interpreter=row),
            document=types.SimpleNamespace(
                is_latex_document=lambda: True,
                build_system=types.SimpleNamespace(
                    describe_interpreter=lambda: ('typst', None))))
        namespace = {
            '_': lambda text: text,
            'interpreter_name': labels.interpreter_name,
            'interpreter_source': labels.interpreter_source,
        }
        sync_row = load_method(DOCUMENT_PROPERTIES, 'DocumentPropertiesDialog',
                               '_sync_interpreter_row', namespace)
        sync_row(dialog)
        self.assertEqual(row.subtitle, 'Typst')
        self.assertTrue(row.visible)

    def test_non_latex_document_hides_interpreter_row(self):
        class Row:
            subtitle = 'stale'
            visible = True

            def set_subtitle(self, text):
                self.subtitle = text

            def set_visible(self, visible):
                self.visible = visible

        row = Row()
        dialog = types.SimpleNamespace(
            view=types.SimpleNamespace(row_interpreter=row),
            document=types.SimpleNamespace(is_latex_document=lambda: False))
        namespace = {
            '_': lambda text: text,
            'interpreter_name': labels.interpreter_name,
            'interpreter_source': labels.interpreter_source,
        }
        sync_row = load_method(DOCUMENT_PROPERTIES, 'DocumentPropertiesDialog',
                               '_sync_interpreter_row', namespace)
        sync_row(dialog)
        self.assertFalse(row.visible)
        self.assertEqual(row.subtitle, '')

    def test_known_engine_names(self):
        self.assertEqual(labels.interpreter_name('phitex'), 'PhiTeX')
        self.assertEqual(labels.interpreter_name('pdflatex'), 'PDFLaTeX')

    def test_unknown_engine_passes_through(self):
        self.assertEqual(labels.interpreter_name('some-engine'), 'some-engine')

    def test_source_phrases(self):
        self.assertEqual(labels.interpreter_source('global'), 'from preferences')
        self.assertEqual(labels.interpreter_source('project'), 'from project configuration')
        self.assertEqual(labels.interpreter_source('document'), 'set for this document')


class MenuRefreshWiringTest(unittest.TestCase):
    '''菜单模型是静态快照：必须在「事件发生时」重建，而不是打开菜单时。

    历史坑位：旧实现在 MenuButton 的 notify::active（popover 已打开）里
    set_menu_model()，把 popover 正在用的模型换掉，popover 被拆、按钮却停在
    按下态——用户看到的是「点了没反应」。现在改成文档切换 +
    latex_interpreter_changed 驱动，打开菜单只读模型。
    '''

    def test_menu_rebuild_is_event_driven_not_activation_driven(self):
        source = (ROOT / SHORTCUTSBAR).read_text(encoding='utf-8')
        self.assertIn('rebuild_static_more_menu', source)
        self.assertIn('latex_interpreter_changed', source)
        self.assertNotIn("'notify::active'", source)
        self.assertNotIn('rebuild_document_menu', source)

    def test_view_never_swaps_the_model_while_open(self):
        '''视图侧不得再出现「展开瞬间 set_menu_model」的重建入口。'''
        source = (ROOT / SHORTCUTSBAR_VIEW).read_text(encoding='utf-8')
        self.assertIn('describe_interpreter()', source)
        self.assertIn('describe_interpreter_fallback()', source)
        self.assertIn('interpreter_info=interpreter_info', source)
        self.assertIn('interpreter_fallback=interpreter_fallback', source)
        self.assertNotIn('rebuild_document_menu', source)

    def test_static_section_rebuild_avoids_nested_submenu_duplicates(self):
        '''静态段每次重建整棵模型并换 popover。

        Gtk.PopoverMenu 的嵌套子菜单页面不会被递归销毁，原地 remove_all()
        重填会持续报 "duplicate child name in GtkStack" 并残留旧页面。
        '''
        source = (ROOT / SHORTCUTSBAR_VIEW).read_text(encoding='utf-8')
        self.assertIn('_refresh_more_menu_model', source)
        self.assertIn('set_popover(None)', source)
        self.assertNotIn('self._static_model.remove_all()', source)


class DocumentPropertiesConsolidationTest(unittest.TestCase):
    '''每文档引擎只保留文档菜单一个入口；属性页只读显示。'''

    def test_properties_view_has_no_interpreter_combo(self):
        source = (ROOT / DOCUMENT_PROPERTIES_VIEW).read_text(encoding='utf-8')
        self.assertNotIn('combo_interpreter', source)
        self.assertIn('row_interpreter', source)

    def test_properties_apply_does_not_write_the_interpreter(self):
        source = (ROOT / DOCUMENT_PROPERTIES).read_text(encoding='utf-8')
        tree = ast.parse(source)
        cls = next(node for node in tree.body
                   if isinstance(node, ast.ClassDef)
                   and node.name == 'DocumentPropertiesDialog')
        apply_fn = next(node for node in cls.body
                        if isinstance(node, ast.FunctionDef)
                        and node.name == '_on_apply')
        self.assertNotIn('latex_interpreter', ast.dump(apply_fn))

    def test_properties_row_reads_the_shared_resolver(self):
        source = (ROOT / DOCUMENT_PROPERTIES).read_text(encoding='utf-8')
        tree = ast.parse(source)
        cls = next(node for node in tree.body
                   if isinstance(node, ast.ClassDef)
                   and node.name == 'DocumentPropertiesDialog')
        sync_fn = next(node for node in cls.body
                       if isinstance(node, ast.FunctionDef)
                       and node.name == '_sync_interpreter_row')
        rendered = ast.dump(sync_fn)
        self.assertIn('describe_interpreter', rendered)
        self.assertNotIn('DocumentSettings', rendered)


if __name__ == '__main__':
    unittest.main()
