# NeoSetzer

<div align="center">
  <img src="data/io.github.sam_fic.NeoSetzer.svg" alt="NeoSetzer" width="128" height="128">
</div>

[English](README.md)

---

一款简单但功能完整的 LaTeX 编辑器，支持 Linux、Windows 和 macOS，遵循 GNOME HIG。

> 这是 [Setzer](https://github.com/cvfosammmm/Setzer) 的一个 fork，原作者为 Robert Griesel（[@cvfosammmm](https://github.com/cvfosammmm)）。
> 原项目官网 <https://www.cvfosammmm.org/setzer/>，基于 GPL-3.0-or-later 许可证。

![截图](data/screenshot.png)

欢迎通过本仓库的 GitHub Issue 提供关于设计、代码架构、错误报告和功能请求的反馈。

在原项目的基础上遵循 GNOME HIG 重新设计，现代且美观。

全面优化的 UI/UX 设计，希望你能感受到我打磨的各处细节: )

## 功能特性

NeoSetzer 保留 Setzer 熟悉的「编辑—构建—预览」工作流，同时加入现代化的 GNOME 界面，以及大量写作、诊断与 AI 辅助工具。依赖外部程序的功能（PhiTeX、chktex、Git、AI Agent CLI）均为可选项；未安装时应用会正常降级，不影响基本使用。

### 新增功能

| 方面 | 亮点 |
|------|------|
| 界面 | 基于 GTK 4 / libadwaita 全面遵循 GNOME HIG 重新设计，原生 Adwaita |
| 命令查找 | 内置**命令面板**（`Ctrl+.`），支持模糊搜索、分类、关键词与最近使用命令 |
| AI 辅助 | 源码选区或 PDF 区域的 **AI 批注**、针对构建错误的 **AI Fix**、内嵌 **Agent 终端**，适配 opencode / claude / codex / gemini / aider / pi / codebuddy，并可显示 AI 编辑后的 PDF diff |
| 实时编译 | **PhiTeX** 快速增量编译与实时预览、双向精确 SyncTeX |
| 实时预览 | **TikZ 片段预览**、**数学公式悬停预览**、PDF 搜索、文字选择、放大镜工具栏、独立预览窗口、外部修改监控 |
| Git | 行号栏改动标记、**Changes / Commits** 侧栏、暂存/提交/推送，文件 diff |
| 结构化写作 | 文档向导、用户文档模板、支持 CSV/TSV 导入的插入表格、矩阵对话框、插入图片、文献管理器与文献格式化、导言区助手 |
| 编辑 | 多光标与列选择、代码折叠、粘性滚动、代码片段、智能引号、上下标自动花括号、列表续行、括号补全、书签、带词表管理的拼写检查 |
| 实时协作 | 基于 **TeXWerk**（NeoSetzer fork）的浏览器实时共编：编译仍由本机 **PhiTeX** 掌控，链接与二维码分享弹窗，源码/PDF **AI 批注同步与网页触发发送**，以及双向实时评论与聊天 |
| Typst | 使用外部 `typst` 命令行编辑、构建并预览 `.typ` 文档；语法高亮、结构大纲，以及可选的 [Tinymist](https://github.com/Myriad-Dreamin/tinymist) 语言服务带来的实时诊断、悬停与跳转定义 |

## 平台支持

| 平台 | 运行时栈 |
|------|----------|
| Linux（Ubuntu 26.04+、Debian 14+、Fedora、Arch 等） | 系统 GTK4 + libadwaita 1.9+ |
| Linux（Flatpak，x86_64） | `org.gnome.Platform//51` + TeX Live SDK 扩展 |
| Windows 10/11（x86_64） | 便携式 MSYS2 UCRT64 GTK4 栈 |
| macOS Apple Silicon（ARM64） | 自包含 `.app` 发布包 |
| WSL（Windows Subsystem for Linux） | WSL 内的 Linux 发行版 |

## 安装

预编译包发布在 [GitHub Releases](https://github.com/Sam-Fic/NeoSetzer/releases)：Debian/Ubuntu `.deb`、Flatpak bundle、Windows 便携 zip 与 macOS Apple Silicon `.app`；也支持在 Linux 和 Windows（通过 MSYS2）从源码构建。

前置依赖、各平台详细步骤、LaTeX 发行版，以及 Typst/Tinymist 与 TeXWerk 实时协作的可选配置见[安装指南](docs/INSTALL.zh-CN.md)（[English](docs/INSTALL.md)）。

构建文档前，请在「偏好设置 → 构建系统」中选择 LaTeX 解释器，推荐使用 [PhiTeX](https://phitex.org/)。

## 联系方式

本 fork 的开发和讨论在 GitHub 上进行，地址为 [https://github.com/Sam-Fic/NeoSetzer](https://github.com/Sam-Fic/NeoSetzer "项目地址")。
关于原上游项目，请参见 [https://github.com/cvfosammmm/setzer](https://github.com/cvfosammmm/setzer)。

## 致谢

NeoSetzer 是 [Setzer](https://github.com/cvfosammmm/Setzer) 的 fork，原作者为 Robert Griesel 及其贡献者。上游项目与本 fork 的代码贡献者（含 PR 提交者）与译者已在 [AUTHORS.md](AUTHORS.md) 和应用内“关于”对话框中标注。

NeoSetzer 从其他 LaTeX 编辑器中汲取了一些灵感。例如，侧边栏中的符号大多与 LaTeXila 中的相同、自动补全建议参考了 Texmaker，且命令数据主要源自 TeXstudio 的补全文件。语法高亮方案基于 GtkSourceView 中的 Tango 方案和 Gnome Builder 方案。

源码树和二进制包中包含的第三方组件（GtkSourceView 语言定义、来自 Typesetter 的 `typst.lang`、LaTeX2e 非官方参考手册、源自 TeXstudio 的 LaTeX 命令数据、Adwaita 图标主题与 GNOME Icon Library，以及随包分发的运行库）及其许可证均列在 [NOTICE](NOTICE) 中；各文件内部的许可证声明优先。

图标：[Icon Library](https://gitlab.gnome.org/World/design/icon-library)

用户界面部分设计参考：[GNOME Text Editor](https://gitlab.gnome.org/GNOME/gnome-text-editor)

AI 批注功能的参考项目：[Papilot](https://papilot.ai/)

快速的 LaTeX 编译器：[PhiTeX](https://phitex.org/)

Typst 编译器：[Typst](https://typst.app/)

Typst 语言服务器：[Tinymist](https://github.com/Myriad-Dreamin/tinymist)

实时协作与 WebUI：[TeXWerk](https://github.com/vsitzmann/texwerk)

CRDT 协同模型：[Yjs](https://github.com/yjs/yjs)

共享弹窗二维码编码：[libqrencode](https://github.com/fukuchi/libqrencode)

## 参与贡献

欢迎参与贡献。开发流程见 [CONTRIBUTING.md](CONTRIBUTING.md)，社区行为规范见 [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md)。安全问题请按 [SECURITY.md](SECURITY.md) 私下报告。

## 许可证

NeoSetzer 是自由软件：你可以依据自由软件基金会发布的 GNU 通用公共许可证（GPL）第 3 版或更高版本的条款重新分发和/或修改它。完整许可证文本见 [COPYING](COPYING)。

NeoSetzer 是 Setzer 的修改版本。本 fork 创建于 2026 年 7 月，修改内容记录在 [CHANGELOG.md](CHANGELOG.md) 与 Git 历史中。第三方组件及其许可证见 [NOTICE](NOTICE)，贡献者名单见 [AUTHORS.md](AUTHORS.md)。
