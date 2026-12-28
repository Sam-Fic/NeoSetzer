#!/usr/bin/env python3
# coding: utf-8
#
# 自动构建的落盘时机。
#
# 用户停手后等到的 PDF 不是最后一次编辑的状态：旧实现在"构建忙"分支里只排
# 重试、不写盘，而在途构建（冷启动数十秒、wait 超时可达两分钟）期间的最新
# 编辑因此一直留在 buffer 里。PhiTeX live 的 watch 只认磁盘，`session wait`
# 的语义又是"等一次读过当前磁盘内容的构建，绝不返回更旧的"——磁盘没变，它
# 立刻把上一轮的 PDF 当结果返回。
#
# 这里钉住：空闲轮先落盘再开编（所有引擎）；PhiTeX live 忙轮也立即落盘，
# 否则 wait 会拿旧 PDF；传统引擎/Typst 忙轮不写盘，避免截断覆盖正在读取的
# 源文件，等空闲后的重试再保存。target（Magic Root）脏了同样要保存，哪怕
# 按键发生在子文件里。所有外部构建器都只接收文件名、从磁盘读源码。

import ast
import inspect
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
AUTO_BUILD = 'setzer/workspace/auto_build/auto_build.py'


def load_method(relative_path, class_name, method_name, namespace):
    source = ROOT / relative_path
    tree = ast.parse(source.read_text(encoding='utf-8'))
    cls = next(node for node in tree.body
               if isinstance(node, ast.ClassDef) and node.name == class_name)
    fn = next(node for node in cls.body
              if isinstance(node, ast.FunctionDef) and node.name == method_name)
    exec(compile(ast.Module(body=[fn], type_ignores=[]), str(source), 'exec'), namespace)
    return namespace[method_name]


class FakeBuffer:
    def __init__(self, modified):
        self.modified = modified

    def get_modified(self):
        return self.modified


class FakeBuildSystem:
    def __init__(self, state='idle', live=True):
        self.state = state
        self.live = live
        self.is_auto_build = False
        self.build_calls = []

    def get_build_state(self):
        return self.state

    def is_phitex_live_build(self, text=None):
        return self.live

    def build_and_forward_sync(self, active_document):
        self.build_calls.append(active_document)


class FakeDocument:
    filename = '/p/main.tex'

    def __init__(self, modified=False, state='idle', save_result=True,
                 live=True, typst=False):
        self.source_buffer = FakeBuffer(modified)
        self.build_system = FakeBuildSystem(state, live=live)
        self.save_calls = 0
        self.save_result = save_result
        self.typst = typst

    def save_to_disk(self):
        self.save_calls += 1
        if self.save_result:
            self.source_buffer.modified = False
        return self.save_result

    def is_typst_document(self):
        return self.typst


class FakeActions:
    '''复刻 F5 收集器的返回：root、活动文档，以及测试指定的依赖。'''

    def __init__(self, dependencies=()):
        self.dependencies = list(dependencies)
        self.calls = []

    def _build_documents_to_save(self, root, active):
        self.calls.append((root, active))
        result = []
        for document in [root, active] + self.dependencies:
            if document is not None and not any(
                    document is item for item in result):
                result.append(document)
        return result


class FakeWorkspace:
    def __init__(self, target, open_documents, active=None, typst_target=None,
                 dependencies=()):
        self.target = target
        self.typst_target = typst_target
        self.open_documents = list(open_documents)
        self.active = active
        self.actions = FakeActions(dependencies)

    def get_magic_root_or_active_latex_document(self, source=None):
        self.latex_source = source
        return self.target

    def get_root_or_active_typst_document(self, source=None):
        self.typst_source = source
        return self.typst_target

    def get_active_document(self):
        return self.active


class Holder:
    MAX_RETRIES = 10
    PHITEX_RETRY_INTERVAL_MS = 300
    RETRY_INTERVAL_MS = 1000

    def __init__(self, workspace):
        self.workspace = workspace
        self.timers = {}
        self._retry_counts = {}
        self.scheduled = []

    def _auto_build_values(self, document):
        return True, 150

    def schedule_build(self, document, delay_ms):
        self.scheduled.append((document, delay_ms))


class SaveBeforeBuildTest(unittest.TestCase):

    def setUp(self):
        self.on_timer = load_method(
            AUTO_BUILD, 'AutoBuild', 'on_timer', {'inspect': inspect})

    def test_dirty_document_is_written_while_a_build_is_running(self):
        '''忙时也必须落盘，否则停手后的编辑要等重试才进 PDF。'''
        document = FakeDocument(modified=True, state='building_in_progress')
        holder = Holder(FakeWorkspace(document, [document], active=document))
        self.on_timer(holder, document)
        self.assertEqual(document.save_calls, 1)
        self.assertEqual(holder.scheduled, [(document, 300)])
        self.assertEqual(document.build_system.build_calls, [])

    def test_traditional_engines_save_the_root_before_building(self):
        '''非 PhiTeX 引擎同样从磁盘编译：脏 root 不能被漏掉。'''
        child = FakeDocument(modified=False, live=False)
        root = FakeDocument(modified=True, live=False)
        holder = Holder(FakeWorkspace(root, [child, root], active=child))
        self.on_timer(holder, child)
        self.assertEqual(root.save_calls, 1)
        self.assertEqual(root.build_system.build_calls, [child])
        self.assertEqual(holder.scheduled, [])

    def test_busy_traditional_engine_defers_the_write_until_idle(self):
        '''非原子覆盖可能被在途编译器读到，忙时只排重试、不写盘。'''
        document = FakeDocument(modified=True, state='building_in_progress', live=False)
        holder = Holder(FakeWorkspace(document, [document], active=document))
        self.on_timer(holder, document)
        self.assertEqual(document.save_calls, 0)
        self.assertEqual(holder.scheduled, [(document, 1000)])

    def test_typst_root_is_saved_before_compiling(self):
        '''typst compile 同样只读磁盘；显式主文档脏了也要先保存。'''
        child = FakeDocument(modified=False, live=False, typst=True)
        root = FakeDocument(modified=True, live=False, typst=True)
        workspace = FakeWorkspace(
            root, [child, root], active=child, typst_target=root)
        holder = Holder(workspace)
        self.on_timer(holder, child)
        self.assertEqual(root.save_calls, 1)
        self.assertEqual(root.build_system.build_calls, [child])

    def test_dirty_target_is_written_even_when_the_edit_is_in_a_child(self):
        '''按键在子文件、脏 buffer 在 root 上时，root 也要落盘。'''
        child = FakeDocument(modified=False)
        root = FakeDocument(modified=True)
        holder = Holder(FakeWorkspace(root, [child, root], active=child))
        self.on_timer(holder, child)
        self.assertEqual(root.save_calls, 1)
        self.assertEqual(root.build_system.build_calls, [child])

    def test_reloaded_chapter_without_build_system_builds_the_root(self):
        # Restored tabs have no build_system until they are first activated.
        child = FakeDocument(modified=False)
        del child.build_system
        root = FakeDocument(modified=False)
        holder = Holder(FakeWorkspace(root, [child, root], active=root))
        self.on_timer(holder, child)
        self.assertEqual(root.build_system.build_calls, [child])

    def test_target_without_build_system_is_skipped(self):
        document = FakeDocument(modified=False)
        del document.build_system
        holder = Holder(FakeWorkspace(document, [document]))
        self.assertFalse(self.on_timer(holder, document))
        self.assertEqual(document.save_calls, 0)
        self.assertEqual(holder.scheduled, [])

    def test_open_dependencies_are_saved_too(self):
        '''已打开且脏的 \\input / .bib 不能被自动构建漏掉。'''
        document = FakeDocument(modified=False)
        root = FakeDocument(modified=False)
        bibliography = FakeDocument(modified=True)
        workspace = FakeWorkspace(
            root, [document, root, bibliography], active=document,
            dependencies=[bibliography])
        holder = Holder(workspace)
        self.on_timer(holder, document)
        self.assertEqual(bibliography.save_calls, 1)
        self.assertEqual(root.build_system.build_calls, [document])

    def test_trigger_is_saved_after_switching_tabs(self):
        '''倒计时期间切走，触发文档仍要落盘，即使它已不是活动文档。'''
        root = FakeDocument(modified=False)
        trigger = FakeDocument(modified=True)
        current = FakeDocument(modified=False)
        workspace = FakeWorkspace(root, [trigger, current, root], active=current)
        workspace.actions._build_documents_to_save = (
            lambda build_root, active: [build_root, active])
        holder = Holder(workspace)
        self.on_timer(holder, trigger)
        self.assertEqual(trigger.save_calls, 1)

    def test_timer_uses_trigger_project_and_cursor_after_switching_tabs(self):
        '''切到另一工程后，旧倒计时不能拿当前活动文档去编译/同步。'''
        trigger = FakeDocument(modified=False)
        root = FakeDocument(modified=False)
        current = FakeDocument(modified=False)
        workspace = FakeWorkspace(root, [trigger, root, current], active=current)
        holder = Holder(workspace)

        self.on_timer(holder, trigger)

        self.assertIs(workspace.latex_source, trigger)
        self.assertEqual(root.build_system.build_calls, [trigger])
        self.assertEqual(current.build_system.build_calls, [])

    def test_a_failed_save_stops_an_idle_round(self):
        '''空闲时保存失败（toast 已弹）不应继续构建，也不该排重试。'''
        document = FakeDocument(modified=True, save_result=False)
        holder = Holder(FakeWorkspace(document, [document], active=document))
        self.on_timer(holder, document)
        self.assertEqual(document.save_calls, 1)
        self.assertEqual(document.build_system.build_calls, [])
        self.assertEqual(holder.scheduled, [])

    def test_running_phitex_compare_defers_the_build_without_a_timer(self):
        '''compare 占住 watch 时只落盘、不起构建，等 compare 腾空再补编。

        否则 session wait 会排在同步 compare 后面，界面一直计时且 PDF 不更新。
        '''
        document = FakeDocument(modified=True)
        running = [True]
        document.build_system.diff_review = SimpleNamespace(
            is_query_running=lambda: running[0])
        holder = Holder(FakeWorkspace(document, [document], active=document))
        self.on_timer(holder, document)
        self.assertEqual(document.save_calls, 1)
        self.assertEqual(document.build_system.build_calls, [])
        self.assertEqual(holder.scheduled, [(document, 300)])

        running[0] = False
        self.on_timer(holder, document)
        self.assertEqual(document.build_system.build_calls, [document])

    def test_a_failed_phitex_save_keeps_retrying_while_busy(self):
        '''忙时写盘失败不能断掉重试链：磁盘恢复后仍要补上这次编辑。'''
        document = FakeDocument(
            modified=True, state='building_in_progress', save_result=False)
        holder = Holder(FakeWorkspace(document, [document], active=document))
        self.on_timer(holder, document)
        self.assertEqual(document.save_calls, 1)
        self.assertEqual(holder.scheduled, [(document, 300)])
        self.assertEqual(document.build_system.build_calls, [])


class SaveReferencesTest(unittest.TestCase):
    """保存范围扫描不再为每个文档跑完整 initial_parse。"""

    def setUp(self):
        self.method = load_method(
            'setzer/workspace/actions/actions.py', 'Actions',
            '_document_save_references', {})

    def test_latex_uses_lightweight_scan_without_full_parse(self):
        class FakeParser:
            symbols = {}

            def initial_parse(self, text):
                raise AssertionError('auto-build save scan must not full-parse')

        class Doc:
            parser = FakeParser()

            def __init__(self, name):
                self.filename = name

            def get_filename(self):
                return self.filename

            def is_latex_document(self):
                return True

            def get_all_text(self):
                return '\\input{child}\n\\bibliography{refs}\n'

        root = Doc('/p/main.tex')
        child = Doc('/p/child.tex')
        actions = SimpleNamespace(
            workspace=SimpleNamespace(open_documents=[root, child]))
        references = self.method(actions, root, root)
        self.assertEqual(
            [entry[0] if isinstance(entry, tuple) else entry for entry in references],
            ['child.tex', 'refs.bib'])

    def test_single_open_document_skips_scan_entirely(self):
        class Doc:
            parser = None

            def __init__(self):
                self.text_reads = 0

            def get_filename(self):
                return '/p/main.tex'

            def is_latex_document(self):
                return True

            def get_all_text(self):
                self.text_reads += 1
                return '\\input{missing}\n'

        document = Doc()
        actions = SimpleNamespace(
            workspace=SimpleNamespace(open_documents=[document]))
        self.assertEqual(self.method(actions, document, document), [])
        self.assertEqual(document.text_reads, 0)


if __name__ == '__main__':
    unittest.main()
