#!/usr/bin/env python3
# coding: utf-8

'''Flatpak 单文件授权的判定与项目依赖缺失探测。'''

import os

from setzer.helpers import sandbox
from setzer.project.files import ProjectFileResolver


def is_loose_flatpak_document(filename, project_directories, flatpak=None):
    '''是否是通过单文件选择器交给 Flatpak 沙盒、且尚未授权整个目录的文档。'''
    if flatpak is None:
        flatpak = sandbox.is_flatpak()
    if not flatpak or not isinstance(filename, str) or not filename:
        return False
    if not sandbox.is_document_portal_path(filename):
        return False
    real = os.path.realpath(os.path.abspath(filename))
    for directory in project_directories or ():
        if not directory:
            continue
        root = os.path.realpath(os.path.abspath(directory))
        try:
            if os.path.commonpath((real, root)) == root:
                return False
        except ValueError:
            continue
    return True


def missing_project_files(filename):
    '''当前沙盒看不到、但源码明确引用的项目内文件。'''
    if not isinstance(filename, str) or not filename:
        return ()
    try:
        return ProjectFileResolver(
            filename, project_root=os.path.dirname(filename)).collect().missing_files
    except (OSError, ValueError):
        return ()
