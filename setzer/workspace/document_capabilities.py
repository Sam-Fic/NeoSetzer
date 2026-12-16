# coding: utf-8

'''Typst 与 LaTeX 共用的文档界面能力判断。'''

def _supports(document, method_name):
    if document is None:
        return False
    check = getattr(document, method_name, None)
    return callable(check) and bool(check())


def is_root_candidate(document):
    '''可作为工程根文档打开的文档。'''
    return _supports(document, 'is_buildable_document')


def can_show_preview(document):
    return _supports(document, 'is_buildable_document')


def can_show_document_structure(document):
    return _supports(document, 'is_buildable_document')


def can_show_symbols(document):
    '''符号页仍是 LaTeX 命令参考，不随 Typst 构建支持一起开放。'''
    return _supports(document, 'is_latex_document')


def can_toggle_left_sidebar(document):
    return (can_show_document_structure(document)
            or can_show_symbols(document))
