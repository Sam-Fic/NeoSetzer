/*
 * Copyright (C) 2026-present Sam-Fic
 * SPDX-License-Identifier: GPL-3.0-or-later
 *
 * NeoSetzer Windows 启动器。
 *
 * 便携包里的解释器是 pythonw.exe（GUI 子系统），但 .bat 启动时仍会留下一个
 * cmd 控制台窗口，且资源管理器只能给 .bat 显示 shell 的脚本图标。这个 launcher
 * 取而代之：
 *
 *   1. 定位同目录的 pythonw.exe 与 setzer 脚本（扩展名为空，和 Unix 一致）；
 *   2. 按 CommandLineToArgvW / MSVCRT 的反向规则重新拼接参数，原样转发；
 *   3. CreateProcessW 以 bin 目录为工作目录启动，随即退出（不常驻进程）。
 *
 * 图标由构建时通过 windres 嵌入的 .ico 提供（见 .github/workflows/
 * build-windows.yml），文件图标与窗口图标因此都是应用图标。启动失败时用
 * MessageBox 说明原因，而不是像 .bat 那样一闪而过。
 */

#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <shellapi.h>
#include <wchar.h>

/* CreateProcessW 的命令行上限是 32767 个字符（不含结尾 NUL）。 */
#define NEOSETZER_CMDLINE_MAX 32767
#define NEOSETZER_PATH_MAX 32768

static wchar_t g_cmdline[NEOSETZER_CMDLINE_MAX + 1];

static void show_error(const wchar_t *message)
{
    MessageBoxW(NULL, message, L"NeoSetzer", MB_OK | MB_ICONERROR);
}

static BOOL append_char(size_t *length, wchar_t character)
{
    if (*length + 1 > NEOSETZER_CMDLINE_MAX)
        return FALSE;
    g_cmdline[*length] = character;
    *length += 1;
    g_cmdline[*length] = L'\0';
    return TRUE;
}

/*
 * 追加一个已被双引号包裹的参数，转义规则与 MSVCRT / CommandLineToArgvW 的
 * 解析规则互逆：引号前的反斜杠数量翻倍再加一，参数末尾的反斜杠翻倍。
 * 不做这一步时，含空格或引号的路径（例如用户目录里的空格）会被拆成两个参数。
 */
static BOOL append_quoted(size_t *length, const wchar_t *argument)
{
    size_t backslashes = 0;
    size_t i;

    if (!append_char(length, L'"'))
        return FALSE;

    for (i = 0; argument[i] != L'\0'; ++i) {
        size_t k;

        if (argument[i] == L'\\') {
            ++backslashes;
            continue;
        }
        if (argument[i] == L'"') {
            for (k = 0; k < backslashes * 2 + 1; ++k) {
                if (!append_char(length, L'\\'))
                    return FALSE;
            }
            if (!append_char(length, L'"'))
                return FALSE;
            backslashes = 0;
            continue;
        }
        while (backslashes > 0) {
            if (!append_char(length, L'\\'))
                return FALSE;
            --backslashes;
        }
        if (!append_char(length, argument[i]))
            return FALSE;
    }

    while (backslashes > 0) {
        if (!append_char(length, L'\\'))
            return FALSE;
        if (!append_char(length, L'\\'))
            return FALSE;
        --backslashes;
    }
    return append_char(length, L'"');
}

static BOOL join_path(wchar_t *out, size_t capacity,
                      const wchar_t *directory, const wchar_t *name)
{
    size_t directory_length = wcslen(directory);
    size_t name_length = wcslen(name);

    if (directory_length + 1 + name_length + 1 > capacity)
        return FALSE;
    wmemcpy(out, directory, directory_length);
    out[directory_length] = L'\\';
    wmemcpy(out + directory_length + 1, name, name_length + 1);
    return TRUE;
}

int main(void)
{
    wchar_t module_path[NEOSETZER_PATH_MAX];
    wchar_t directory[NEOSETZER_PATH_MAX];
    wchar_t interpreter[NEOSETZER_PATH_MAX];
    wchar_t script[NEOSETZER_PATH_MAX];
    wchar_t *separator = NULL;
    wchar_t **arguments = NULL;
    int argument_count = 0;
    DWORD module_length;
    size_t length = 0;
    int i;
    STARTUPINFOW startup_info;
    PROCESS_INFORMATION process_info;

    module_length = GetModuleFileNameW(NULL, module_path,
                                       (DWORD)(sizeof(module_path) / sizeof(module_path[0])));
    if (module_length == 0 || module_length >= sizeof(module_path) / sizeof(module_path[0])) {
        show_error(L"NeoSetzer could not determine its installation directory.");
        return 1;
    }
    wmemcpy(directory, module_path, module_length + 1);
    separator = wcsrchr(directory, L'\\');
    if (separator == NULL) {
        show_error(L"NeoSetzer could not determine its installation directory.");
        return 1;
    }
    *separator = L'\0';

    /* 优先 pythonw（无控制台）；包内缺 pythonw 时退回 python，宁可多一个
     * 控制台窗口也不要完全起不来。 */
    if (!join_path(interpreter, sizeof(interpreter) / sizeof(interpreter[0]),
                   directory, L"pythonw.exe")) {
        show_error(L"NeoSetzer could not build the interpreter path.");
        return 1;
    }
    if (GetFileAttributesW(interpreter) == INVALID_FILE_ATTRIBUTES) {
        if (!join_path(interpreter, sizeof(interpreter) / sizeof(interpreter[0]),
                       directory, L"python.exe")) {
            show_error(L"NeoSetzer could not build the interpreter path.");
            return 1;
        }
        if (GetFileAttributesW(interpreter) == INVALID_FILE_ATTRIBUTES) {
            show_error(L"pythonw.exe was not found next to setzer.exe.\n\n"
                       L"Unpack the complete portable ZIP and run "
                       L"ucrt64\\bin\\setzer.exe again.");
            return 1;
        }
    }

    if (!join_path(script, sizeof(script) / sizeof(script[0]),
                   directory, L"setzer")) {
        show_error(L"NeoSetzer could not build the program path.");
        return 1;
    }
    if (GetFileAttributesW(script) == INVALID_FILE_ATTRIBUTES) {
        show_error(L"The NeoSetzer entry point (setzer) was not found next to "
                   L"setzer.exe.\n\nUnpack the complete portable ZIP and run "
                   L"ucrt64\\bin\\setzer.exe again.");
        return 1;
    }

    if (!append_quoted(&length, interpreter) || !append_char(&length, L' ') ||
        !append_quoted(&length, script)) {
        show_error(L"The command line for NeoSetzer is too long.");
        return 1;
    }

    arguments = CommandLineToArgvW(GetCommandLineW(), &argument_count);
    if (arguments != NULL) {
        for (i = 1; i < argument_count; ++i) {
            if (!append_char(&length, L' ') ||
                !append_quoted(&length, arguments[i])) {
                LocalFree(arguments);
                show_error(L"The command line for NeoSetzer is too long.");
                return 1;
            }
        }
        LocalFree(arguments);
    }

    ZeroMemory(&startup_info, sizeof(startup_info));
    startup_info.cb = sizeof(startup_info);
    ZeroMemory(&process_info, sizeof(process_info));

    if (!CreateProcessW(interpreter, g_cmdline, NULL, NULL, FALSE, 0, NULL,
                        directory, &startup_info, &process_info)) {
        show_error(L"NeoSetzer could not start pythonw.exe.\n\n"
                   L"The portable package may be incomplete, or antivirus "
                   L"software may have blocked the launcher.");
        return 1;
    }

    CloseHandle(process_info.hThread);
    CloseHandle(process_info.hProcess);
    return 0;
}
