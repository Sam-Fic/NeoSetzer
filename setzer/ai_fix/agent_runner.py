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

"""调用外部 Agent CLI 的运行器。

有头模式（`run_headed`）：在主线程同步启动外部终端窗口跑 Agent 的交互式
TUI。`start_new_session=True` 让终端脱离 Setzer 进程组，Setzer 退出不杀
终端。组装方式因终端而异（见 TERMINAL_CHAIN 注释）。Flatpak 下用
flatpak-spawn --host 包裹。

无头自动改文件模式已移除：Agent 在后台直接修改文件存在安全风险（用户看
不到过程、无法审批）。保留 `run_once` 仅用于「生成提交信息」这类只读任务：
捕获 stdout 回填输入框，不写 index、不提交；安全边界由工具模板（如
`pi --no-tools`、`codex exec --sandbox read-only`）保证。文件重载由 Setzer
现有的 2 秒轮询机制（auto_reload_on_external_change）自动完成。

模板渲染：把 `{prompt}` / `{file}` / `{cwd}` 占位符替换为实际值后整体作为列表
传给 Popen（不用 shell=True，避免转义与注入问题）。

剪贴板兜底：仅当自定义工具的 headed_template 不含 `{prompt}` 时，把 prompt
复制到剪贴板并返回提示串，由 controller 侧 Toast 展示。
"""

import base64
import copy
import os
import shlex
import shutil
import subprocess
import sys
import time

from setzer.ai_fix.commit_message import strip_ansi
from setzer.ai_fix.presets import (
    PLACEHOLDER_PROMPT, PLACEHOLDER_FILE, PLACEHOLDER_CWD,
    builtin_names, default_tools,
)
from setzer.helpers import install_guide, sandbox


# 终端检测链：按优先级尝试。
#
# 每个 spec 支持以下字段（均可选，缺省 None）：
#   - sep:         终端与要执行的命令之间的分隔符。
#                  gnome-terminal 系用 '--'；xterm/urxvt 系用 '-e'；
#                  xfce4-terminal 用 '-x'。
#   - workdir_arg: 显式指定工作目录的 flag。
#                    None  → 不支持，靠 Popen 的 cwd 参数继承
#                    str   → 生成 '--flag=<cwd>'（等号格式，GNOME/GTK 系）
#                    tuple → 生成 '--flag' '<cwd>'（空格格式，kitty/konsole 等）
#   - prefix:      终端名与子命令之间的前缀参数列表。
#                  wezterm 需要 ['start'] 才能进入启动模式。
#   - extra_args:  默认 None。detect_terminal 对用户自定义命令会注入额外参数。
#
# 命令格式参考（2026-07 web 核实）：
#   gnome-terminal --working-directory=/tmp -- cmd arg
#   kgx            --working-directory=/tmp -- cmd arg
#   ptyxis         --working-directory=/tmp -- cmd arg
#   blackbox       --working-directory=/tmp -- cmd arg
#   tilix          --working-directory=/tmp -e cmd arg
#   mate-terminal  --working-directory=/tmp -- cmd arg
#   xfce4-terminal --working-directory=/tmp -x cmd arg
#   terminator     --working-directory=/tmp -x cmd arg
#   alacritty      --working-directory=/tmp -e cmd arg
#   kitty          --directory=<dir> -- cmd arg   （--directory 也接受空格格式）
#   wezterm        start --cwd=<dir> -- cmd arg
#   foot           --working-directory=<dir> -- cmd arg
#   konsole        --workdir <dir> -e cmd arg
#   qterminal      -e cmd arg                      （不支持 workdir flag）
#   xterm          -e cmd arg
#   st             -e cmd arg
#   urxvt / rxvt   -e cmd arg
#   lxterminal     -e cmd arg
#   terminology    -e cmd arg
#   sakura         -e cmd arg
#   cool-retro-term -e cmd arg
TERMINAL_CHAIN = [
    # === GNOME 系：--working-directory=<dir> + -- ===
    ('gnome-terminal',   {'sep': '--', 'workdir_arg': '--working-directory'}),
    # ptyxis 仅在显式新建窗口/标签/执行命令时才应用 --working-directory。
    ('ptyxis',           {'sep': '--', 'workdir_arg': '--working-directory',
                          'prefix': ['--new-window']}),
    ('kgx',              {'sep': '--', 'workdir_arg': '--working-directory'}),
    ('blackbox',         {'sep': '--', 'workdir_arg': '--working-directory'}),

    # === GTK 系：--working-directory=<dir> + -e/-x/-- ===
    ('tilix',            {'sep': '-e', 'workdir_arg': '--working-directory'}),
    ('mate-terminal',    {'sep': '--', 'workdir_arg': '--working-directory'}),
    ('xfce4-terminal',   {'sep': '-x', 'workdir_arg': '--working-directory'}),
    ('terminator',       {'sep': '-x', 'workdir_arg': '--working-directory'}),

    # === 现代 GPU/独立终端 ===
    ('alacritty',        {'sep': '-e', 'workdir_arg': '--working-directory'}),
    ('kitty',            {'sep': '--', 'workdir_arg': '--directory'}),
    ('wezterm',          {'sep': '--', 'workdir_arg': '--cwd', 'prefix': ['start']}),
    ('foot',             {'sep': '--', 'workdir_arg': '--working-directory'}),

    # === KDE 系 ===
    ('konsole',          {'sep': '-e', 'workdir_arg': ('--workdir',)}),
    ('qterminal',        {'sep': '-e', 'workdir_arg': None}),

    # === 极简系（不支持 workdir flag，靠 Popen cwd 继承）===
    ('xterm',            {'sep': '-e', 'workdir_arg': None}),
    ('st',               {'sep': '-e', 'workdir_arg': None}),
    ('urxvt',            {'sep': '-e', 'workdir_arg': None}),
    ('rxvt',             {'sep': '-e', 'workdir_arg': None}),
    ('lxterminal',       {'sep': '-e', 'workdir_arg': None}),
    ('terminology',      {'sep': '-e', 'workdir_arg': None}),
    ('sakura',           {'sep': '-e', 'workdir_arg': None}),
    ('cool-retro-term',  {'sep': '-e', 'workdir_arg': None}),

    # === Windows 系 ===
    # Windows Terminal: wt --startingDirectory <dir> -- powershell.exe -NoProfile -EncodedCommand <b64>
    #
    # 不能用 --cwd：wt 用 CLI11 解析参数，工作目录只认 -d/--startingDirectory，
    # 未知 flag 会直接弹 Error 对话框（"The following arguments were not expected"）。
    # 也不能把 Agent argv 直接交给 wt：wt 会先把 argv 拼回一条命令行字符串，
    # 再按 ';' 拆成多条命令、按空格重新加引号，prompt 里的分号 / 双引号会把
    # 内层命令截断。因此把内层命令包进 PowerShell -EncodedCommand，wt 只看
    # 到一个纯 base64 的参数（不含空格和分号）。
    ('wt',               {'sep': '--', 'workdir_arg': ('--startingDirectory',),
                          'encoded_shell': ['powershell.exe', '-NoProfile',
                                            '-EncodedCommand']}),
    # PowerShell: 不能用 -Command 直接接参数——PowerShell 会把后面的参数
    # 当命令文本再解析一遍。改为 -EncodedCommand，由
    # _build_terminal_command 生成 base64(UTF-16LE) 脚本，参数用单引号字面量
    # 转义，prompt 里的 $ / ` / 引号不会被当作命令执行。
    ('powershell',       {'sep': None, 'workdir_arg': None,
                          'encoded_command': True, 'prefix': ['-NoProfile']}),
    # cmd: cmd /c "<command>"（workdir 靠 Popen cwd 继承）
    ('cmd',              {'sep': '/c', 'workdir_arg': None}),
]


def is_flatpak():
    '''检测是否运行在 Flatpak 沙盒内。

    实现在 setzer/helpers/sandbox.py（终端、Typst、Git、PhiTeX 共用同一
    份探测），这里保留同名入口是因为本模块内的调用点与单元测试都按这个
    名字打桩。
    '''
    return sandbox.is_flatpak()


def _which_on_host(name, timeout=3):
    '''跨沙盒 which：非 Flatpak 等同 shutil.which，Flatpak 下问宿主。

    实现在 setzer/helpers/sandbox.py，原因同上。
    '''
    return sandbox.which_on_host(name, timeout)


def _split_windows_command_line(text):
    '''按 CommandLineToArgvW 的引号/反斜杠规则拆分 Windows 命令行。

    这里不调用 shell，也不做环境变量展开。单独实现解析规则是为了让偏好
    设置在所有平台都能校验配置，并在 Linux 测试中覆盖 Windows 路径。
    '''
    arguments = []
    index = 0
    length = len(text)
    while index < length:
        while index < length and text[index] in ' \t':
            index += 1
        if index >= length:
            break
        argument = []
        quoted = False
        while index < length:
            char = text[index]
            if char == '\\':
                start = index
                while index < length and text[index] == '\\':
                    index += 1
                slash_count = index - start
                if index < length and text[index] == '"':
                    argument.append('\\' * (slash_count // 2))
                    if slash_count % 2:
                        argument.append('"')
                        index += 1
                    else:
                        quoted = not quoted
                        index += 1
                else:
                    argument.append('\\' * slash_count)
                continue
            if char == '"':
                quoted = not quoted
                index += 1
                continue
            if char in ' \t' and not quoted:
                break
            argument.append(char)
            index += 1
        if quoted:
            raise ValueError('unclosed quote')
        arguments.append(''.join(argument))
    return arguments


def split_command_template(text, platform=None):
    '''把命令模板文本拆成 argv；空文本表示未填写。'''
    if not isinstance(text, str):
        raise ValueError('command template must be text')
    if not text.strip():
        return []
    platform = sys.platform if platform is None else platform
    if platform == 'win32':
        return _split_windows_command_line(text)
    return shlex.split(text, posix=True)


def join_command_template(arguments, platform=None):
    '''把 argv 无损格式化为可再次编辑的命令模板文本。'''
    if not isinstance(arguments, (list, tuple)):
        raise ValueError('command template must be a list')
    platform = sys.platform if platform is None else platform
    if platform == 'win32':
        return subprocess.list2cmdline(list(arguments))
    return shlex.join([str(argument) for argument in arguments])


def validate_command_template(arguments):
    '''拒绝无法安全显示在单行 EntryRow 或传给 Popen 的参数。'''
    if not isinstance(arguments, list):
        raise ValueError('command template must be a list')
    for argument in arguments:
        if not isinstance(argument, str):
            raise ValueError('command arguments must be strings')
        if '\x00' in argument or '\n' in argument or '\r' in argument:
            raise ValueError('command arguments contain an invalid character')
    if arguments and not arguments[0]:
        raise ValueError('the command name cannot be empty')
    return arguments


def edited_tool_config(original, name, executable, headed_template,
                        message_template):
    '''合并对话框结果，保留工具身份与未知的兼容字段。

    内置工具的名称由界面锁定；这里仍按原名称恢复 builtin，防止旧配置缺少
    该字段时保存后变成可删除的自定义工具。executable 改变时同步两个模板
    的旧首项；用户显式填写的其他启动命令不覆盖。
    '''
    original_tool = original if isinstance(original, dict) else {}
    tool = copy.deepcopy(original_tool)
    old_executable = tool.get('executable')
    is_builtin = bool(
        original_tool and (original_tool.get('builtin')
                           or original_tool.get('name') in builtin_names()))
    if is_builtin and original_tool.get('name'):
        name = original_tool['name']
    tool.update({
        'name': name,
        'executable': executable,
        'headed_template': list(headed_template or [executable]),
        'message_template': list(message_template or []),
    })
    for field in ('headed_template', 'message_template'):
        template = tool[field]
        if (old_executable and template
                and template[0] == old_executable):
            template[0] = executable
    tool['builtin'] = is_builtin
    return tool


def _terminal_spec_for(name):
    '''按终端名查 TERMINAL_CHAIN 的 spec 副本；未收录返回 None。

    比较时忽略大小写、目录前缀与 .exe 后缀：Windows 下用户填
    "wt.exe"、"powershell.exe" 或完整路径也能命中内置 spec，而不是退回
    无 workdir 的通用默认值。
    '''
    base = os.path.basename(str(name).replace('\\', '/')).lower()
    if base.endswith('.exe'):
        base = base[:-4]
    for chain_name, chain_spec in TERMINAL_CHAIN:
        if chain_name == base:
            return dict(chain_spec)
    return None


def detect_terminal(user_terminal_cmd=None):
    '''检测可用终端，返回 (terminal_executable, spec_dict) 或 None。

    优先级：
      1. 用户在 Preferences 显式指定的 terminal_cmd（若可执行）
         支持带参数，如 'gnome-terminal --maximize'。
      2. 自动检测链（gnome-terminal → ptyxis → kgx → ... → xterm）

    Returns:
        tuple (terminal_path, spec) 或 None（全部不可用）。
        terminal_path 是终端可执行文件的绝对路径（Flatpak 下为 host 路径）。
        spec 可能含 extra_args 字段（用户自定义命令的额外参数）。
    '''
    if user_terminal_cmd:
        # 用 shlex split 处理带参数的自定义终端命令：
        #   'gnome-terminal --maximize' → ['gnome-terminal', '--maximize']
        # 第一个 token 是终端名，其余作为额外参数注入 spec.extra_args。
        try:
            parts = shlex.split(user_terminal_cmd)
        except ValueError:
            # 未闭合引号等无效自定义命令不应让启动终端的回调崩溃；与
            # “指定的可执行文件不存在”一样回退到自动检测链。
            parts = []
        if parts:
            name = parts[0]
            extra_args = parts[1:]
            path = _which_on_host(name)
            if path:
                # 用户指定的终端若在已知 spec 表里，复用其 sep/workdir_arg；
                # 否则默认用 '--' 分隔（对大多数现代终端安全）。
                spec = (_terminal_spec_for(name)
                        or {'sep': '--', 'workdir_arg': None})
                if extra_args:
                    spec['extra_args'] = extra_args
                return (path, spec)

    for name, spec in TERMINAL_CHAIN:
        path = _which_on_host(name)
        if path:
            return (path, dict(spec))
    return None


def check_tool_available(tool_config):
    '''检测工具可执行文件是否在 PATH 中。供 Preferences 页可用性提示使用。

    注意：Agent CLI 通常安装在 host 系统，Flatpak 下必须跨沙盒探测。
    '''
    executable = tool_config.get('executable')
    if not executable:
        return False
    return _which_on_host(executable) is not None


def resolve_tool_config(tools, active_tool_name):
    '''按 active_tool_name 解析工具配置。

    显式选中的工具即使 executable 不在 host PATH 里也原样返回：调用方
    （spawn / run_headed / run_headed_bare / run_once）会据此报「工具不可
    用」。不能在这里静默换成另一个已安装的工具——用户明确选择了 A，却
    偷偷用 B 发送，比直接报错更危险。

    只有 active_tool_name 在列表里找不到（旧配置/工具已被删除）时，才
    回退到第一个 _which_on_host 可探测到的工具；全部不可用时返回列表
    第一项，让上层报具体原因（缺 executable / 不在 PATH）。
    '''
    if not tools:
        # 内置预设不可经 UI 删除，空列表只可能来自异常落盘/旧实例回写：
        # 回退内置预设，避免发送路径报“未配置工具”（与偏好页 _get_tools 自愈一致）。
        tools = default_tools()
    match = next((t for t in tools if t.get('name') == active_tool_name), None)
    if match is not None:
        # 尊重显式选择：可用性检查留给真正启动进程的调用方。
        return match
    # 选择失效（不在列表里）：挑第一个可用的；保留顺序以便用户偏好
    #（列表前 = 优先）。
    for t in tools:
        if check_tool_available(t):
            return t
    # 没有任何工具可用：返回第一个，让上层报具体原因。
    return tools[0]


def render_template(template, prompt, filename, cwd):
    '''把模板里的占位符替换为实际值，返回新列表（不改原模板）。

    Args:
        template: list[str]，如 ['opencode', 'run', '{prompt}']。
        prompt: str，组装好的 prompt 文本。
        filename: str 或 None，活动文档路径。
        cwd: str 或 None，工作目录。

    Returns:
        list[str]，每个元素的 {prompt}/{file}/{cwd} 被替换。
    '''
    out = []
    for arg in template:
        if not isinstance(arg, str):
            out.append(arg)
            continue
        s = arg
        if PLACEHOLDER_PROMPT in s:
            s = s.replace(PLACEHOLDER_PROMPT, prompt or '')
        if PLACEHOLDER_FILE in s:
            s = s.replace(PLACEHOLDER_FILE, filename or '')
        if PLACEHOLDER_CWD in s:
            s = s.replace(PLACEHOLDER_CWD, cwd or '')
        out.append(s)
    return out


def _escape_winps_native_arg(argument):
    '''为 Windows PowerShell 5.1 调 native 子进程预先转义参数。

    PS 5.1 给含空格/引号的参数套双引号时不转义内部引号（PS 7.3+ 才修复），
    native 子进程（Agent CLI 本体，或 npm 安装的 *.ps1 垫片再调 node）按
    CommandLineToArgvW 规则会把内部引号当成引号边界，含 " 的参数被拆成
    多个 argv。这里按 CRT 规则预先把引号与尾随反斜杠转义，PS 5.1 原样套
    引号后，native 侧还原出的仍是原文。不含空格/引号的参数不会被套引号，
    原样返回。
    '''
    if not any(ch in argument for ch in ' \t"'):
        return argument
    out = []
    backslashes = 0
    for ch in argument:
        if ch == '\\':
            backslashes += 1
        elif ch == '"':
            out.append('\\' * (backslashes * 2 + 1) + '"')
            backslashes = 0
        else:
            out.append('\\' * backslashes + ch)
            backslashes = 0
    out.append('\\' * (backslashes * 2))
    return ''.join(out)


def _powershell_encoded_command(inner_args, escape_native_quotes=False):
    '''把 Agent 命令编码成 PowerShell -EncodedCommand 需要的 base64 脚本。

    单引号字符串是 PowerShell 的字面量（$ 与反引号都不展开），内部单引号
    用两个单引号转义；整体以 & 调用，参数不会再被解析成命令文本。
    escape_native_quotes=True 时额外做 Windows PowerShell 5.1 的 native 参数
    转义（见 _escape_winps_native_arg）。
    '''
    def quote(argument):
        text = str(argument)
        if escape_native_quotes:
            text = _escape_winps_native_arg(text)
        return "'" + text.replace("'", "''") + "'"

    script = '& ' + ' '.join(quote(argument) for argument in inner_args)
    return base64.b64encode(script.encode('utf-16-le')).decode('ascii')


def _build_terminal_command(terminal_path, spec, cwd, inner_args):
    '''组装终端启动命令（不启动），供 _launch_in_terminal / launch_plain_terminal 共用。

    组装规则：
      [flatpak-spawn --host] + [terminal] + [prefix?] + [extra_args?] +
      [workdir?] + [sep] + [inner_args...]

    inner_args 为空时（只开一个 shell 窗口）省略 sep，避免在 gnome-terminal
    等终端上留下一个多余的 '--'。
    '''
    sep = spec.get('sep', '--')
    workdir_arg = spec.get('workdir_arg')
    prefix = spec.get('prefix')           # 如 wezterm 的 ['start']
    extra_args = spec.get('extra_args')   # 用户自定义终端命令的额外参数

    final_cmd = []
    if is_flatpak():
        flatpak_spawn = shutil.which('flatpak-spawn')
        if flatpak_spawn:
            final_cmd.extend([flatpak_spawn, '--host'])

    final_cmd.append(terminal_path)

    # prefix：终端自身需要的子命令（如 wezterm 的 'start'）
    if prefix:
        final_cmd.extend(prefix)

    # 用户自定义终端命令的额外参数（如 'gnome-terminal --maximize' 中的 --maximize）
    if extra_args:
        final_cmd.extend(extra_args)

    # 工作目录
    if workdir_arg and cwd:
        # workdir_arg 支持两种写法：
        #   - str:  生成 '--flag=<cwd>'（等号，GNOME/GTK 系）
        #   - tuple: 生成 '--flag' '<cwd>'（空格，kitty/konsole 等）
        if isinstance(workdir_arg, (list, tuple)):
            final_cmd.extend(list(workdir_arg))
            final_cmd.append(cwd)
        else:
            final_cmd.extend([workdir_arg + '=' + cwd])

    if inner_args and spec.get('encoded_command'):
        # PowerShell 只接受一条已编码的脚本，避免把参数当命令文本解析。
        # Windows PowerShell 5.1 需要预先转义 native 参数的引号；pwsh 7.3+
        # 已正确处理，不能重复转义。
        escape_native_quotes = os.path.basename(terminal_path).lower().startswith(
            'powershell')
        final_cmd.append('-EncodedCommand')
        final_cmd.append(_powershell_encoded_command(
            inner_args, escape_native_quotes))
    elif inner_args and spec.get('encoded_shell'):
        # wt 这类会把 argv 拼回字符串再拆词的终端：只把 shell 与 base64 交给
        # 它，prompt 原文留在编码脚本里，不经过分号切分与引号重排。
        # 内层 shell 是 Windows PowerShell 5.1，同样需要 native 引号转义。
        final_cmd.append(sep)
        final_cmd.extend(spec['encoded_shell'])
        shell_name = os.path.basename(spec['encoded_shell'][0]).lower()
        final_cmd.append(_powershell_encoded_command(
            inner_args, shell_name.startswith('powershell')))
    elif inner_args:
        final_cmd.append(sep)
        final_cmd.extend(inner_args)

    return final_cmd


def _spawn_detached(final_cmd, cwd):
    '''以独立会话启动命令，返回值同 _launch_in_terminal。'''
    try:
        # Unix: start_new_session=True 脱离 Setzer 进程组，Setzer 退出不杀终端
        # Windows: creationflags=CREATE_NEW_PROCESS_GROUP 达到类似效果
        # DEVNULL：避免管道死锁（终端不读 stdin/stdout 也无碍）
        popen_kwargs = dict(
            cwd=cwd or None,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if sys.platform == 'win32':
            popen_kwargs['creationflags'] = subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            popen_kwargs['start_new_session'] = True
        proc = subprocess.Popen(final_cmd, **popen_kwargs)
        # ptyxis 等客户端向 D-Bus 守护进程交接后会立即退出；后台回收避免僵尸残留。
        import threading
        threading.Thread(target=proc.wait, daemon=True).start()
    except FileNotFoundError:
        return (False, _('Terminal executable not found: {}').format(final_cmd[0]))
    except Exception as e:
        return (False, _('Failed to launch terminal: {}').format(str(e)))

    return (True, None)


def launch_plain_terminal(cwd, terminal_cmd=None):
    '''在 cwd 打开一个系统默认终端窗口（不执行额外命令）。

    与 Agent 终端无关：只是让用户在当前项目目录拿到一个 shell，例如手动跑
    构建脚本。终端本身用 detect_terminal 的检测链（与有头 Agent 启动一致，
    尊重 Preferences 里的自定义终端），并用各终端自己的 workdir flag 对齐
    工作目录。

    Args:
        cwd: str，终端的工作目录；为空时退回用户主目录。
        terminal_cmd: 用户指定的终端命令（覆盖自动检测），可带参数。

    Returns:
        tuple (success:bool, message:str)。
    '''
    terminal_info = detect_terminal(terminal_cmd)
    if terminal_info is None:
        return (False, install_guide.missing_terminal_message())

    terminal_path, spec = terminal_info
    final_cmd = _build_terminal_command(terminal_path, spec, cwd, [])
    return _spawn_detached(final_cmd, cwd)


def launch_argv_in_terminal(agent_args, cwd, terminal_cmd=None):
    '''在检测到的外部终端里直接运行给定 argv（不拼 prompt 模板）。'''
    return _launch_in_terminal(list(agent_args), cwd, terminal_cmd)


def _launch_in_terminal(agent_args, cwd, terminal_cmd=None):
    '''组装并启动终端命令（run_headed / run_headed_bare 共用）。

    Args:
        agent_args: list[str]，要在终端里执行的命令（Agent CLI 部分）。
        cwd: str，工作目录。
        terminal_cmd: 用户指定的终端命令（覆盖自动检测），可带参数。

    Returns:
        tuple (success:bool, message:str)。成功时 message 为 None；
        失败时 message 为给用户的错误提示。
    '''
    terminal_info = detect_terminal(terminal_cmd)
    if terminal_info is None:
        return (False, install_guide.missing_terminal_message())

    terminal_path, spec = terminal_info
    final_cmd = _build_terminal_command(terminal_path, spec, cwd, agent_args)
    return _spawn_detached(final_cmd, cwd)


def run_headed(tool_config, prompt, cwd, filename, terminal_cmd=None):
    '''有头模式：启动外部终端跑 Agent 交互式 TUI。

    主线程同步执行（终端自身接管交互，不阻塞 Setzer）。

    Args:
        tool_config: dict，含 headed_template 等。
        prompt: str，组装好的 prompt。
        cwd: str，工作目录。
        filename: str 或 None，活动文档路径。
        terminal_cmd: 用户指定的终端命令（覆盖自动检测），可带参数。

    Returns:
        tuple (success:bool, message:str)。
        message 含给用户的提示（如剪贴板兜底说明 / 失败原因 / 启动成功提示）。
    '''
    template = tool_config.get('headed_template', [])
    rendered = render_template(template, prompt, filename, cwd)

    # 剪贴板兜底：自定义工具模板不含 {prompt} 时，复制 prompt 并提示用户粘贴
    needs_clipboard_fallback = not any(
        PLACEHOLDER_PROMPT in arg for arg in template if isinstance(arg, str)
    )
    if needs_clipboard_fallback:
        try:
            from gi.repository import Gdk
            display = Gdk.Display.get_default()
            if display is not None:
                display.get_clipboard().set(prompt or '')
        except Exception:
            pass  # 剪贴板失败也不阻止启动

    success, message = _launch_in_terminal(rendered, cwd, terminal_cmd)
    if not success:
        return (False, message)

    tool_name = tool_config.get('name', 'agent')
    if needs_clipboard_fallback:
        return (True, _('Opened {} in terminal. The prompt was not submitted automatically — copied to clipboard; paste it there.').format(tool_name))
    return (True, _('Opened {} in terminal with the prompt — review and submit it there.').format(tool_name))


def run_headed_bare(tool_config, cwd, terminal_cmd=None):
    '''裸启动：终端 + 工具 executable（无参数），进入交互 TUI。

    供「快速打开 Agent 终端」使用：不预填 prompt，用户在 TUI 里自行输入。
    所有内置 Agent CLI（opencode / claude / codex / gemini / aider / pi /
    codebuddy）无参数启动即进入交互模式。终端运行在 host 上，命令由 host
    shell 解析，
    传裸名 executable 即可（与 run_headed 渲染模板传裸名一致）。

    Args:
        tool_config: dict，至少含 name / executable。
        cwd: str，工作目录（通常为活动文档所在目录）。
        terminal_cmd: 用户指定的终端命令（覆盖自动检测），可带参数。

    Returns:
        tuple (success:bool, message:str)。
    '''
    executable = tool_config.get('executable')
    tool_name = tool_config.get('name', 'agent')
    if not executable:
        return (False, _('{tool} has no executable configured. '
                          'Set one in Preferences → General → AI Settings.').format(tool=tool_name))
    if _which_on_host(executable) is None:
        return (False, _('{tool} is not available on this system. '
                          'Check the executable name in Preferences → General → AI Settings.').format(tool=tool_name))

    success, message = _launch_in_terminal([executable], cwd, terminal_cmd)
    if not success:
        return (False, message)

    return (True, _('Opened {} in terminal').format(tool_name))


def _stderr_tail(text, limit=500):
    '''失败提示只取末尾一段，避免把整段日志塞进侧栏。'''
    text = strip_ansi(text or '').strip()
    if len(text) > limit:
        return '…' + text[-limit:]
    return text


def run_once(tool_config, prompt, cwd, timeout=120, cancel_event=None):
    '''一次性执行只读 Agent 命令，返回 (ok, stdout, error)。

    用工具配置里的 message_template（必须含 {prompt}）跑非交互模式，捕获
    stdout 作为提交信息。与 run_headed 不同：这里需要读输出，所以不把
    stdio 丢进 DEVNULL；进程仍在独立会话里，超时或取消可整树终止。

    cancel_event 由调用方的后台任务持有；取消检查与进程终止都发生在本
    函数所在的工作线程，不能放到 GTK 主线程。timeout 是从进程启动后开始
    计算的总时限，短间隔轮询取消不会延长它。

    模板由内置预设/用户配置决定，本函数不猜测 CLI 的权限参数；安全边界
    由模板本身（如 pi --no-tools、codex exec --sandbox read-only）保证。
    '''
    if cancel_event is not None and cancel_event.is_set():
        return (False, '', '')

    template = tool_config.get('message_template') or []
    if not any(isinstance(arg, str) and PLACEHOLDER_PROMPT in arg
               for arg in template):
        return (False, '', _('This agent tool cannot generate commit messages.'))
    executable = tool_config.get('executable')
    if not executable:
        return (False, '', _('{tool} has no executable configured. '
                             'Set one in Preferences → General → AI Settings.')
                .format(tool=tool_config.get('name', 'agent')))
    resolved = _which_on_host(executable)
    if resolved is None:
        return (False, '', _('{tool} is not available on this system. '
                             'Check the executable name in Preferences → '
                             'General → AI Settings.')
                .format(tool=tool_config.get('name', 'agent')))

    rendered = render_template(
        [resolved] + list(template[1:]), prompt, None, cwd)
    final_cmd = sandbox.spawn_argv(rendered)
    env = dict(os.environ)
    env.update({'NO_COLOR': '1', 'TERM': 'dumb',
                'GIT_TERMINAL_PROMPT': '0'})

    if cancel_event is not None and cancel_event.is_set():
        return (False, '', '')

    from setzer.document.build_system.builder.builder_build import (
        popen_group, terminate_process_tree)
    try:
        process = popen_group(
            final_cmd, cwd=cwd or None, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            encoding='utf-8', errors='replace', env=env)
    except FileNotFoundError:
        return (False, '', _('Agent executable not found: {}').format(executable))
    except OSError as error:
        return (False, '', _('Failed to start {}: {}').format(executable, error))

    deadline = time.monotonic() + timeout
    stdout, stderr = '', ''
    cancelled = False
    timed_out = False
    while True:
        if cancel_event is not None and cancel_event.is_set():
            cancelled = True
            break
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            timed_out = True
            break
        try:
            # TimeoutExpired 后重试 communicate 不会丢失已读取的输出。
            stdout, stderr = process.communicate(
                timeout=min(0.2, remaining))
        except subprocess.TimeoutExpired:
            continue
        if cancel_event is not None and cancel_event.is_set():
            # 进程已自行结束，但本次结果已被用户取消，不能再采用其输出。
            return (False, stdout or '', '')
        break

    if cancelled or timed_out:
        terminate_process_tree(process)
        try:
            stdout, stderr = process.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            stdout, stderr = '', ''
        if cancelled:
            return (False, stdout or '', '')
        return (False, stdout or '',
                _('The agent tool did not finish in time.'))

    if process.returncode != 0:
        return (False, stdout or '',
                _stderr_tail(stderr) or
                _('The agent tool exited with code {}.').format(process.returncode))
    if not (stdout or '').strip():
        return (False, '', _stderr_tail(stderr) or
                _('The agent tool returned no output.'))
    return (True, stdout, None)


def _(s):
    '''占位 i18n 钩子。本模块刻意不直接依赖 gettext（避免循环依赖），
    controller 侧若需本地化可重写本模块的 _ 引用。'''
    return s
