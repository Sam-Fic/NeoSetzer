#!/usr/bin/env python3
# coding: utf-8

# Copyright (C) 2026-present Sam-Fic
# SPDX-License-Identifier: GPL-3.0-or-later

'''Headless tests for Flatpak single-file access detection.'''

import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

from setzer.helpers import sandbox
from setzer.helpers.flatpak_access import (
    is_loose_flatpak_document, missing_project_files)
from setzer.vcs import git_repository as git_module


class PortalPathTest(unittest.TestCase):

    def test_only_runtime_doc_tree_is_portal(self):
        with tempfile.TemporaryDirectory() as runtime:
            portal_file = os.path.join(runtime, 'doc', 'abc', 'main.tex')
            host_file = os.path.join(runtime, 'other', 'main.tex')
            self.assertTrue(
                sandbox.is_document_portal_path(portal_file, runtime))
            self.assertFalse(
                sandbox.is_document_portal_path(host_file, runtime))
            self.assertFalse(sandbox.is_document_portal_path('', runtime))

    def test_platform_without_getuid_is_not_a_portal(self):
        # Windows 的 os 没有 getuid，也没有 document portal；不能因此抛异常。
        class OsWithoutGetuid:
            def __getattr__(self, name):
                if name == 'getuid':
                    raise AttributeError(name)
                return getattr(os, name)

        with mock.patch.object(sandbox, 'os', OsWithoutGetuid()):
            self.assertFalse(
                sandbox.is_document_portal_path('/tmp/main.tex', runtime_dir=''))


class PortalGitTest(unittest.TestCase):
    '''Git runs on the host, where a portal folder has another path.'''

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        base = os.path.realpath(self._tmp.name)
        self.host = os.path.join(base, 'host', 'paper')
        self.portal = os.path.join(base, 'run', 'doc', 'abc', 'paper')
        os.makedirs(os.path.join(self.host, 'chapters'))
        os.makedirs(os.path.dirname(self.portal))
        os.makedirs(os.path.join(self.portal, 'chapters'))
        self.spawned = []
        real_run = subprocess.run

        def run(argv, **kwargs):
            # Stand in for flatpak-spawn: start the command in --directory.
            self.spawned.append((argv, kwargs['cwd']))
            assert argv[1] == '--host' and argv[2].startswith('--directory=')
            kwargs['cwd'] = argv[2].split('=', 1)[1]
            return real_run(argv[3:], **kwargs)

        def host_path(path):
            if path == self.portal or path.startswith(self.portal + os.sep):
                return self.host + path[len(self.portal):]
            return None

        for patch in (
                mock.patch.object(sandbox, 'document_portal_host_path', host_path),
                mock.patch.object(sandbox, 'host_command',
                                  lambda name, args=(): ['flatpak-spawn', '--host', name] + list(args)),
                mock.patch.object(git_module.subprocess, 'run', run)):
            patch.start()
            self.addCleanup(patch.stop)

    def init(self, directory):
        subprocess_env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull)
        subprocess.Popen(['git', 'init', '-q', directory], env=subprocess_env).wait()

    def test_root_is_the_path_the_app_can_open(self):
        self.init(self.host)
        os.mkdir(os.path.join(self.portal, '.git'))
        find = git_module.GitRepository._find_root
        self.assertEqual(find(self.portal), self.portal)
        self.assertEqual(find(os.path.join(self.portal, 'chapters')), self.portal)
        self.assertTrue(all(cwd == '/' for _argv, cwd in self.spawned))

    def test_root_above_the_opened_folder_is_not_used(self):
        self.init(os.path.dirname(self.host))
        self.assertIsNone(git_module.GitRepository._find_root(self.portal))

    def test_folder_without_repository(self):
        self.assertIsNone(git_module.GitRepository._find_root(self.portal))


class SpawnInDirectoryTest(unittest.TestCase):

    def test_portal_folder_uses_the_host_path(self):
        with mock.patch.object(sandbox, 'document_portal_host_path',
                               return_value='/home/me/paper'):
            self.assertEqual(
                sandbox.spawn_in_directory(
                    ['flatpak-spawn', '--host', 'git', 'status'], '/run/flatpak/doc/a/paper'),
                (['flatpak-spawn', '--host', '--directory=/home/me/paper',
                  'git', 'status'], '/'))

    def test_other_folders_and_commands_are_unchanged(self):
        argv = ['flatpak-spawn', '--host', 'git', 'status']
        self.assertEqual(sandbox.spawn_in_directory(argv, '/home/me/paper'),
                         (argv, '/home/me/paper'))
        with mock.patch.object(sandbox, 'document_portal_host_path',
                               return_value='/home/me/paper'):
            self.assertEqual(
                sandbox.spawn_in_directory(['git', 'status'], '/run/flatpak/doc/a/paper'),
                (['git', 'status'], '/run/flatpak/doc/a/paper'))


class LooseDocumentTest(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.runtime = self._tmp.name
        self._old_runtime = os.environ.get('XDG_RUNTIME_DIR')
        os.environ['XDG_RUNTIME_DIR'] = self.runtime
        self.doc = os.path.join(
            self.runtime, 'doc', 'abc', 'paper', 'main.tex')
        os.makedirs(os.path.dirname(self.doc))

    def tearDown(self):
        if self._old_runtime is None:
            os.environ.pop('XDG_RUNTIME_DIR', None)
        else:
            os.environ['XDG_RUNTIME_DIR'] = self._old_runtime
        self._tmp.cleanup()

    def test_non_flatpak_and_host_paths_do_not_qualify(self):
        host = os.path.join(self.runtime, 'host', 'main.tex')
        self.assertFalse(is_loose_flatpak_document(
            self.doc, (), flatpak=False))
        self.assertFalse(is_loose_flatpak_document(
            host, (), flatpak=True))

    def test_registered_project_directory_suppresses_hint(self):
        project = os.path.join(self.runtime, 'doc', 'abc')
        self.assertFalse(is_loose_flatpak_document(
            self.doc, (project,), flatpak=True))
        self.assertTrue(is_loose_flatpak_document(
            self.doc, (), flatpak=True))


class MissingProjectFilesTest(unittest.TestCase):

    def test_system_packages_are_ignored_but_local_files_are_reported(self):
        with tempfile.TemporaryDirectory() as folder:
            main = Path(folder) / 'main.tex'
            main.write_text(
                '\\documentclass{article}\n'
                '\\usepackage{amsmath}\n'
                '\\input{chapter}\n'
                '\\includegraphics{figure}\n'
                '\\bibliography{refs}\n', encoding='utf-8')
            missing = {os.path.basename(path)
                       for path in missing_project_files(str(main))}
            self.assertEqual(missing, {'chapter.tex', 'figure', 'refs.bib'})


if __name__ == '__main__':
    unittest.main()
