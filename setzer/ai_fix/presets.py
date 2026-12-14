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

"""内置 Agent 工具预设。

每个工具的字段：
  - name:             唯一标识（同时用作显示名，settings.ai_fix_active_tool 指向它）
  - executable:       CLI 二进制名，用于可用性检测（subprocess '<exe> --version'）
  - headed_template:  有头模式命令模板（仅 Agent 命令本身，终端由 agent_runner 包裹）。
                      所有内置预设均自动发送 {prompt}，无需手动粘贴。
                      支持 {prompt} / {file} / {cwd} 占位符。
  - message_template: 一次性只读命令模板，stdout 即提交信息（空列表 = 不支持）。
                      只允许 {prompt}；不走 stdin，避免多一套管道协议。
  - builtin:          True 表示内置预设（不可删除，可编辑/重置）。

无头自动改文件模式已移除（安全考虑：Agent 在后台直接修改文件不安全）。
保留有头模式（用户在终端里看到 Agent 的每一步操作）；另有 message_template
用于只读的一次性提交信息生成，stdout 回填输入框，不写 index、不提交。

CLI 调用形式已核实（opencode / pi / codebuddy 2026-11 本机 PTY 实测；
claude / codex / gemini / aider 2026-11 web 核实官方文档，本机未装）：
  - opencode: TUI `opencode --prompt "{p}"`（初始 prompt 注入 TUI 并自动
              提交。2026-11 本机实测 2.0.29：自动发送；TUI 开启 bracketed
              paste（ESC[?2004h），内嵌终端的多行注入按单条消息处理）
  - claude:   `claude "{p}"`（位置参数=初始 prompt，官方 CLI reference）
  - codex:    `codex "{p}"`（位置参数=TUI 初始 prompt，官方参考；
              脚本化一次性运行才用 `codex exec`，本预设走交互 TUI）
  - gemini:   `gemini -i "{p}"`（--prompt-interactive，初始 prompt 提交后
              保持交互会话，官方文档）
  - aider:    `aider --message "{p}" --no-auto-commits`（可见终端一次性运行，
              不加 --yes 让用户在终端审批。Aider 的 TUI 无「交互+初始 prompt」flag，
              这是其 CLI 客观限制，故有头为可见一次性运行而非多轮交互）。
  - pi:       `pi -- "{p}"`（`--` 结束选项解析，其后位置参数即初始 message，
              TUI 打开即自动提交，不逐行误拆。2026-11 本机实测 pi 1.1.0：
              初始 prompt 自动发送；TUI 自身开启 bracketed paste
              （ESC[?2004h），内嵌终端的多行注入按单条消息处理）。
  - codebuddy: `codebuddy "{p}"`（位置参数=初始 prompt，与 claude 同款。
              2026-11 本机实测 CodeBuddy Code 2.184.0：首次进某目录弹信任
              确认（回车选默认「Trust folder only」），确认后初始 prompt
              自动发送；TUI 开启 bracketed paste，多行注入按单条消息处理。
              别名 cbc 同用法）。
"""

import copy


# 占位符：模板中支持替换的标记。
PLACEHOLDER_PROMPT = '{prompt}'
PLACEHOLDER_FILE = '{file}'
PLACEHOLDER_CWD = '{cwd}'


BUILTIN_TOOLS = [
    {
        'name': 'opencode',
        'executable': 'opencode',
        'headed_template': ['opencode', '--prompt', '{prompt}'],
        # `opencode run` 没有只读开关；提示词要求不使用工具，默认权限不
        # 跳过审批。2026-12 本机核实的只有 `run` 子命令本身。
        'message_template': ['opencode', 'run', '{prompt}'],
        'builtin': True,
    },
    {
        'name': 'claude',
        'executable': 'claude',
        'headed_template': ['claude', '{prompt}'],
        # --print + --output-format text：一次性输出，退出即结束。
        'message_template': ['claude', '--print', '--output-format', 'text',
                             '{prompt}'],
        'builtin': True,
    },
    {
        'name': 'codex',
        'executable': 'codex',
        'headed_template': ['codex', '{prompt}'],
        # exec 的默认沙盒即只读；显式写出，避免版本差异。
        'message_template': ['codex', 'exec', '--sandbox', 'read-only',
                             '--color', 'never', '{prompt}'],
        'builtin': True,
    },
    {
        'name': 'gemini',
        'executable': 'gemini',
        'headed_template': ['gemini', '-i', '{prompt}'],
        'message_template': ['gemini', '--prompt', '{prompt}'],
        'builtin': True,
    },
    {
        'name': 'aider',
        'executable': 'aider',
        'headed_template': ['aider', '--message', '{prompt}', '--no-auto-commits'],
        # 官方仅有 --message + --chat-mode ask；stdout 混有版本/模型/Token/Cost
# 横幅，ask 模式也不保证不写历史文件，没有干净的只读一次性输出。
        'message_template': [],
        'builtin': True,
    },
    {
        'name': 'pi',
        'executable': 'pi',
        'headed_template': ['pi', '--', '{prompt}'],
        # --no-tools 硬关闭工具；其余关闭会话/扩展/上下文文件，保证只读
        # 且输出稳定。2026-12 本机 pi 1.1.0 `--help` 核实。
        'message_template': ['pi', '--print', '--no-tools', '--no-session',
                             '--no-extensions', '--no-skills',
                             '--no-context-files', '--', '{prompt}'],
        'builtin': True,
    },
    {
        'name': 'codebuddy',
        'executable': 'codebuddy',
        'headed_template': ['codebuddy', '{prompt}'],
        # 官方 CLI 参考（2026-12）：-p/--print 打印响应后退出；
# --output-format text 只把纯文本响应写到 stdout；--tools "" 关闭全部
# 内置工具。因此这条命令是只读的，且输出无需剥离横幅。
        'message_template': ['codebuddy', '--print', '--output-format', 'text',
                             '--tools', '', '{prompt}'],
        'builtin': True,
    },
]


def default_tools():
    '''返回内置预设的深拷贝，供 settings 默认值与「重置/添加内置」按钮复用。

    深拷贝避免调用方修改污染 BUILTIN_TOOLS 常量（settings 持久化后会回写
    用户自定义的模板，绝不能反向写回本常量）。
    '''
    return copy.deepcopy(BUILTIN_TOOLS)


def builtin_names():
    '''返回内置预设的 name 列表，供「不可删除」判断使用。'''
    return [t['name'] for t in BUILTIN_TOOLS]


def message_template_for(tool):
    '''返回工具的一次性提交信息模板；不支持时返回 None。

    空列表、字段缺失、非 list、或模板不含 {prompt} 都视为不支持——宁可不
    生成，也不把用户 prompt 当成 CLI 子命令参数乱传。
    '''
    if not isinstance(tool, dict):
        return None
    template = tool.get('message_template')
    if not isinstance(template, list) or not template:
        return None
    if not any(isinstance(arg, str) and PLACEHOLDER_PROMPT in arg
               for arg in template):
        return None
    return list(template)


def merge_missing_builtins(tools):
    '''把已保存工具列表中缺失的内置预设补进去（按内置顺序追加到尾部）。

    内置预设不可经 UI 删除（见 builtin_names），保存列表缺某个内置只可能
    来自旧版本 settings（升级场景：内置清单随版本演进新增，而 ai_fix_tools
    一旦持久化就会被原样读回）。据此补全是安全的。同名工具以已保存版本
    为准（内置模板可编辑，不覆盖用户的修改）；用户自定义工具与既有顺序
    保持不变。

    另外为旧版保存的内置工具补齐后来新增的字段（目前是 message_template）：
    只在键缺失时写入内置默认值，键已存在（哪怕用户/旧版本写了空列表）一律
    不动。

    Args:
        tools: 已保存的工具列表；非 list（异常落盘）时回退内置预设全量，
               空列表原样返回（运行时回退与偏好页自愈已覆盖）。

    Returns:
        list：无缺失时原对象原样返回（调用方据此判断是否需要回写）；
        有补充时返回补全后的新列表。
    '''
    if not isinstance(tools, list):
        return default_tools()
    if not tools:
        return tools
    builtin_by_name = {t['name']: t for t in BUILTIN_TOOLS}
    existing = {t.get('name') for t in tools if isinstance(t, dict)}
    merged = []
    changed = False
    for tool in tools:
        if isinstance(tool, dict):
            builtin = builtin_by_name.get(tool.get('name'))
            if builtin is not None and 'message_template' not in tool:
                tool = dict(tool)
                tool['message_template'] = copy.deepcopy(
                    builtin.get('message_template', []))
                changed = True
        merged.append(tool)
    missing = [copy.deepcopy(t) for t in BUILTIN_TOOLS if t['name'] not in existing]
    if missing:
        merged.extend(missing)
        changed = True
    return merged if changed else tools


# 批注预制提示词：选区批注 / 单条直发时可选的指令模板。
# （新增 Git AI 提交提示词见文件末尾 GIT_COMMIT_PROMPT。）
# name 同时用作显示名与 settings.ai_annotation_presets 的键；
# instruction 是注入 prompt 的英文指令（与 build_log AI fix 的 prompt 一致，
# 面向模型用英文）。用户批注（comment）作为附加要求拼在指令之后。
# 可选 read_only=True 表示只在聊天中解释、禁止编辑/写入文件；缺省时从
# instruction 的明确只读措辞推断，以兼容尚未保存该字段的旧配置。
ANNOTATION_PRESETS = [
    {
        'name': 'Improve writing',
        'instruction': 'Improve the wording, clarity and flow of the annotated passages. '
                       'Keep the LaTeX markup intact and preserve the original meaning.',
    },
    {
        'name': 'Fix LaTeX code',
        'instruction': 'Fix the LaTeX code in the annotated passages (syntax, packages, '
                       'typography). Make sure the document still compiles.',
    },
    {
        'name': 'Explain',
        'instruction': 'Explain the annotated passages. Answer in the chat only.',
        'read_only': True,
    },
    {
        'name': 'Refactor',
        'instruction': 'Refactor the annotated passages for better structure and '
                       'maintainability without changing the rendered output.',
    },
]


def default_annotation_presets():
    '''返回批注预制提示词的深拷贝，供 settings 默认值使用。'''
    return copy.deepcopy(ANNOTATION_PRESETS)


def _find_annotation_preset(presets, name):
    if not name:
        return None
    return next((p for p in (presets or [])
                 if isinstance(p, dict) and p.get('name') == name), None)


def annotation_preset_instruction(presets, name):
    '''按 name 查指令文本；找不到（含 None/自定义）返回空串。'''
    match = _find_annotation_preset(presets, name)
    return match.get('instruction', '') if match else ''


def annotation_preset_is_read_only(presets, name):
    '''该预设是否要求只解释、不写文件。

    新预设用显式 ``read_only: True`` 声明。旧版 settings.json 没有这个
    字段，因此同时识别 instruction 中明确的只聊天措辞。``read_only: False``
    只表示没有额外声明，不能抵消 instruction 自身的禁止修改要求。
    '''
    match = _find_annotation_preset(presets, name)
    if match is None:
        return False
    if match.get('read_only') is True:
        return True
    instruction = match.get('instruction', '')
    if not isinstance(instruction, str):
        return False
    normalized = ' '.join(instruction.lower().split())
    return ('answer in the chat only' in normalized or
            'respond in the chat only' in normalized or
            'reply in the chat only' in normalized)


# Git「AI 提交」预制提示词：面向模型用英文（与批注 / 构建修复一致）。
# staged_only=True 时只能提交现有 index；smart commit 才允许暂存列出的路径。
GIT_COMMIT_PROMPT = '''You are working in the git repository at {cwd}.

Commit the changes in the following files (this is the allowed scope):

{files}

Instructions:
1. Inspect the changes with `git status` and `git diff --cached`.
2. Review the staged diff and create the requested commit(s) without
   changing the index. If several commits are truly required, only an
   already separated index may be committed independently; never split
   hunks by resetting or re-staging files.
3. Commit only content that is already staged. Do not run `git add`,
   `git commit -a`, `git restore`, `git reset`, or any command that stages
   unstaged edits or changes the work tree. Never commit, revert, modify or
   discard any unlisted file.
4. Write commit messages in the imperative mood: a short subject line and,
   when useful, a body explaining why.
5. Do not push.
6. When done, reply with a one-line summary for each commit you created.
'''

GIT_COMMIT_ALL_PROMPT = '''You are working in the git repository at {cwd}.

Commit the changes in the following files (this is the allowed scope):

{files}

Instructions:
1. Inspect the changes with `git status`, `git diff` and `git diff --cached`.
2. Group the changes into logically coherent commits. If the listed files
   contain unrelated changes, split them into multiple commits; never split
   one logical change across commits.
3. Stage and commit only paths from the list above. Never stage, commit,
   revert, modify or discard any other file.
4. If a listed file has unstaged edits, you may run `git add -A -- <path>`
   for that listed path to include its current content.
5. Write commit messages in the imperative mood: a short subject line and,
   when useful, a body explaining why.
6. Do not push.
7. When done, reply with a one-line summary for each commit you created.
'''


def build_git_commit_prompt(files, message_hint=None, cwd=None, staged_only=True):
    '''组装 AI 提交提示词：文件清单 + 可选用户草稿。

    默认保护现有 index（只提交暂存块）；仅 smart commit 在调用方确认
    index 原本为空时传入 staged_only=False。'''
    paths = '\n'.join('- ' + path for path in (files or []))
    template = GIT_COMMIT_PROMPT if staged_only else GIT_COMMIT_ALL_PROMPT
    prompt = template.format(cwd=cwd or '', files=paths)
    hint = (message_hint or '').strip()
    if hint:
        prompt += ('\nThe user drafted this commit message; use it as guidance '
                   'and complete or adjust it as needed:\n\n' + hint + '\n')
    return prompt


# 「生成提交信息」提示词：面向模型的英文硬性约束；文件清单/diff/历史都是
# 数据段，避免把用户输入当指令。只在输入框回填，不提交。
GIT_MESSAGE_PROMPT = '''You write a single Git commit message for the changes below.

Hard rules:
- Output ONLY the commit message. No preamble, explanation, surrounding
  quotes, or Markdown code fences.
- Do not use any tools and do not modify any files.
- First line: imperative subject, at most 72 characters.
- Add a body separated by one blank line only when it explains why/what.
- Match the language, tone and prefix style of the recent commit subjects
  below. If they are Chinese, write Chinese; if English, write English.
  Keep prefixes such as "feat:", "fix:", "docs:" when the history uses them.

Repository root: {cwd}

Recent commit subjects (newest first):
{history}

Files in this change:
{files}

New untracked files (content is not in the diff):
{untracked}

Diffstat:
{stat}

Diff (unified; may be truncated):
{diff}
'''


def _render_untracked_files(untracked_files):
    '''把未跟踪文件元数据渲染为有界文本/类型说明段。'''
    items = [item for item in (untracked_files or []) if isinstance(item, dict)]
    if not items:
        return '(none)'
    lines = []
    for item in items:
        path = item.get('path', '')
        kind = item.get('kind', 'missing')
        size = item.get('size')
        size_text = '{} bytes'.format(size) if isinstance(size, int) else ''
        if kind == 'text':
            suffix = ', truncated' if item.get('truncated') else ''
            header = '- {} (new text file{}{})'.format(
                path, ', ' + size_text if size_text else '', suffix)
            lines.append(header)
            content = item.get('content') or ''
            if content:
                fence = '~~~'
                while fence in content:
                    fence += '~'
                lines.extend([fence + 'text', content.rstrip('\n'), fence])
            else:
                lines.append('  (empty file)')
        elif kind == 'binary':
            lines.append('- {} (new binary file{}; content omitted)'.format(
                path, ', ' + size_text if size_text else ''))
        elif kind == 'symlink':
            lines.append('- {} (new symlink; content omitted)'.format(path))
        elif kind == 'omitted':
            lines.append(
                '- {} (new file{}; content omitted: total limit reached)'.format(
                    path, ', ' + size_text if size_text else ''))
        else:
            lines.append('- {} (new file; content unavailable)'.format(path))
    return '\n'.join(lines)


def build_git_message_prompt(files, untracked=None, history=None,
                             diff_text='', stat_text='', draft=None, cwd=None,
                             untracked_files=None):
    '''组装「生成提交信息」提示词。

    files 是仓库相对路径；untracked 兼容旧的路径列表，untracked_files 是
    GitRepository.message_context 提供的带内容/类型元数据列表。diff_text
    由调用方先按字节上限截断。draft 是输入框里已有的草稿，作为可改写的
    意图提示，不是必须照抄的答案。'''
    file_lines = ['- ' + path for path in (files or [])]
    known = set(files or [])
    metadata_items = [item for item in (untracked_files or [])
                      if isinstance(item, dict)]
    metadata_paths = set()
    for item in metadata_items:
        path = item.get('path', '')
        metadata_paths.add(path)
        if path and path not in known:
            file_lines.append('- ' + path + ' (new file)')
    for path in (untracked or []):
        if not isinstance(path, str):
            continue
        if path not in known and path not in metadata_paths:
            file_lines.append('- ' + path + ' (new file, content not shown)')
    files_block = '\n'.join(file_lines) or '(none)'
    untracked_block = _render_untracked_files(metadata_items)

    subjects = [c.get('subject', '') for c in (history or []) if c.get('subject')]
    history_block = '\n'.join('- ' + subject for subject in subjects[:8])
    if not history_block:
        history_block = '(no commits yet)'

    diff_block = (diff_text or '').strip() or '(diff unavailable)'
    stat_block = (stat_text or '').strip() or '(not available)'
    prompt = GIT_MESSAGE_PROMPT.format(
        cwd=cwd or '', history=history_block, files=files_block,
        untracked=untracked_block, stat=stat_block, diff=diff_block)

    hint = (draft or '').strip()
    if hint:
        prompt += ('\nThe user\'s current draft (may be incomplete; refine it '
                   'while keeping their intent):\n\n' + hint + '\n')
    return prompt
