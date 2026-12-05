@echo off
rem Copyright (C) 2026-present Sam-Fic
rem SPDX-License-Identifier: GPL-3.0-or-later
rem NeoSetzer development launcher for Windows.
rem Runs the meson-built setzer_dev.py with the correct environment.
rem Usage: scripts\dev\setzer.dev.bat

setlocal
set SRC_DIR=%~dp0..\..
set BLD_DIR=%SRC_DIR%\builddir

if not exist "%BLD_DIR%\setzer_dev.py" (
    echo Make sure to run "meson setup builddir" first.
    exit /b 1
)

cd /d "%SRC_DIR%"
rem The setzer package is not installed into site-packages, so add the
rem source root to PYTHONPATH. Also prepend ucrt64\bin to PATH so the
rem GTK/libadwaita DLLs and the correct python are found.
set "PYTHONPATH=%SRC_DIR%;%PYTHONPATH%"
if exist "%MSYSTEM_PREFIX%\bin" set "PATH=%MSYSTEM_PREFIX%\bin;%PATH%"
rem 后插入的前缀优先级更高：UCRT64 是当前的 Windows 构建环境。
if exist "C:\msys64\mingw64\bin" set "PATH=C:\msys64\mingw64\bin;%PATH%"
if exist "C:\msys64\ucrt64\bin" set "PATH=C:\msys64\ucrt64\bin;%PATH%"
python "%BLD_DIR%\setzer_dev.py" %*
