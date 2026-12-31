# 安装 NeoSetzer

[English](INSTALL.md)

各支持平台的详细安装说明。功能特性与项目概览见[主 README](../README.zh-CN.md)。

> **未上架 Flathub。** 本 fork 仅通过本仓库的 [GitHub Releases](https://github.com/Sam-Fic/NeoSetzer/releases) 分发。Flatpak 版是挂在 Release 上的普通 `.flatpak` 文件，不是 Flathub 上的条目。

> **Nightly 构建（仅供测试）。** Linux `.deb`/Flatpak、Windows x64 和 macOS arm64 产物每天从 `master` 重新构建，挂在 [nightly 预发布](https://github.com/Sam-Fic/NeoSetzer/releases/tag/nightly) 上。它们随时可能出错，不是推荐的安装来源；Windows 和 macOS 包未签名。

## 安装方式概览

1. **Debian 系软件包**——预编译的 `.deb` 包已发布在本 fork 的 [GitHub Releases](https://github.com/Sam-Fic/NeoSetzer/releases) 中。请在那里查看最新构建版本。deb 包名是 `neosetzer`（顶替 Debian 官方仓库里上游的 `setzer` 包），安装后的命令仍是 `setzer`。
2. **Flatpak bundle**——同一个 Releases 页面里的 `NeoSetzer-<版本号>-x86_64.flatpak`。见[在 Flatpak 上运行 NeoSetzer](#在-flatpak-上运行-neosetzer)；注意包里**不含** TeX Live。
3. **Windows 便携 zip**——本 fork 的 [GitHub Releases](https://github.com/Sam-Fic/NeoSetzer/releases) 中的 `setzer_<版本号>_windows_x64.zip`。解压到任意目录后运行 `ucrt64\bin\setzer.exe` 即可，无需 MSYS2、无需安装程序。详见[使用便携 zip](#使用便携-zip)。
4. **macOS Apple Silicon 应用包**——下载 `setzer_<版本号>_macos_arm64.zip` 并解压 `NeoSetzer.app`；当前 Gatekeeper 与签名状态见 [macOS 打包说明](packaging/macos.md)。
5. **从源码构建**——见[在 Debian/Ubuntu 上运行](#在-debianubuntu-上运行-neosetzer)或[从源码构建（Windows）](#从源码构建windows)，适用于任何 Linux 发行版或 Windows（通过 MSYS2），只要依赖可用。

## 在 Debian/Ubuntu 上运行 NeoSetzer

NeoSetzer 在 Ubuntu 上开发和测试。

> **支持的发行版：** 预编译 `.deb` 需要 **GTK 4.10+**、**libadwaita 1.9+**（GNOME 50 或更新；应用还使用了 `Adw.ToggleGroup`、`Adw.Spinner`、`Adw.ShortcutsDialog`、`Adw.Sidebar`）和 **Python 3.10+**，这些版本约束已写入包的 `Depends`，因此适用于 **Ubuntu 26.04 及以上**、**Debian 14（forky）及以上**。更旧的发行版不满足约束：apt 会直接拒绝安装（Ubuntu 24.04 自带 libadwaita 1.5、Ubuntu 25.10 自带 1.8），从源码运行也不行（上述 GI 绑定在导入时就要求对应版本），请升级系统。
>
> `gir1.2-webkit-6.0` 和 `gir1.2-vte-3.91` 都是**可选**依赖（Recommends）。WebKit 用于帮助窗口内嵌浏览器和 Typst Web 预览的内嵌显示：缺少时帮助页与 Typst 预览都改用系统浏览器（装上 `gir1.2-webkit-6.0` 即可内嵌）。VTE 用于 AI 内嵌终端：缺少时 AI 发送回退到外部终端 + 剪贴板。两者都不影响应用正常启动。

1. 运行以下命令安装前置软件包：

   ```bash
   # 在 Linux 终端中执行
   apt-get install meson ninja-build python3-gi gir1.2-gtk-4.0 gir1.2-gtksource-5 gir1.2-pango-1.0 gir1.2-poppler-0.18 gir1.2-soup-3.0 gettext python3-cairo python3-gi-cairo gir1.2-adw-1 python3-numpy gir1.2-xdp-1.0
   ```

   可选的 WebKit/VTE 集成：

   ```bash
   apt-get install gir1.2-webkit-6.0 gir1.2-vte-3.91
   ```

   > 注：`gir1.2-xdp-1.0`（libportal 的 GIR）仅用于 Linux/Flatpak 检测。Windows 不使用这些 apt 包名；WebKit/VTE 在对应 GI 绑定时仍为可选功能，缺失时按上文说明降级。

2. 从 GitHub 克隆 NeoSetzer 仓库：

   ```bash
   # 在 Linux 终端中执行
   git clone https://github.com/Sam-Fic/NeoSetzer.git
   ```

3. 进入 NeoSetzer 目录：

   ```bash
   # 在 Linux 终端中执行
   cd NeoSetzer
   ```

4. 运行 meson：

   ```bash
   # 在 Linux 终端中执行
   meson setup builddir
   ```

   > 注意：某些发行版可能不包含未从发行版软件包安装的 Python 模块的系统级安装。在这种情况下，你需要将 NeoSetzer 安装到主目录中，使用 `meson setup builddir --prefix=~/.local`。

5. 使用以下命令安装 NeoSetzer：

   ```bash
   # 在 Linux 终端中执行
   ninja install -C builddir
   ```

   或本地运行：

   ```bash
   # 在 Linux 终端中执行
   ./scripts/dev/setzer.dev
   ```

## 在 Flatpak 上运行 NeoSetzer

Flatpak 版以单文件 bundle 的形式挂在本 fork 的 [GitHub Releases](https://github.com/Sam-Fic/NeoSetzer/releases) 上，未上架 Flathub。Flathub 仍然要用，但只是作为运行时的来源：

```bash
flatpak remote-add --user --if-not-exists flathub https://flathub.org/repo/flathub.flatpakrepo
flatpak install --user ./NeoSetzer-<版本号>-x86_64.flatpak
```

**包里不含 TeX Live。** 装好 TeX 之前什么也编译不了，需要自行安装 TeX Live SDK 扩展——下载 3–4 GB，而且分支号必须与运行时的 freedesktop-sdk 底座一致：

```bash
flatpak install flathub org.freedesktop.Sdk.Extension.texlive//26.08
```

找不到解释器时，偏好设置里显示的也是这条命令。扩展是只读挂载，`tlmgr` 写不进去，额外宏包放进 `~/texmf`。

**从旧 app id（`org.cvfosammmm.NeoSetzer`）的版本升级？** Flatpak 把新 id 当成另一个应用，沙盒里的设置不会自动继承。先退出新旧两版，拷一次：

```bash
old="$HOME/.var/app/org.cvfosammmm.NeoSetzer"; new="$HOME/.var/app/io.github.sam_fic.NeoSetzer"
mkdir -p "$new/config/neosetzer" "$new/data/io.github.sam_fic.NeoSetzer"
cp -a "$old/config/neosetzer/." "$new/config/neosetzer/"
cp -a "$old/data/org.cvfosammmm.NeoSetzer/." "$new/data/io.github.sam_fic.NeoSetzer/"
```

确认新版正常后用 `flatpak uninstall org.cvfosammmm.NeoSetzer` 删掉旧应用。`.deb` 和源码运行不需要这一步：配置目录名没变，用户模板目录由应用启动时自动迁移。

从 `.deb` 版切过来之前值得知道的差异：

- WebKit 不在运行时里，帮助页与 Typst 预览改为在系统浏览器中打开，不再内嵌。
- 打印到物理打印机不受支持；导出 PDF 仍然可以。
- 沙盒默认可读 Documents、Downloads、Desktop，以及只读的 `~/texmf`。其他位置的工程用菜单里的 **Open a Folder…** 打开：文件选择器会把整个目录树交给沙盒，且授权跨重启保留。必须不经选择器直接使用的路径（自定义 `TEXMFHOME`、固定的外部资源目录）需要 Flatseal 或 `flatpak override`；首次引导里有可复制的命令（偏好设置 ▸ 通用 ▸ Flatpak 设置与疑难解答 可重开）。另外仍申请 `org.freedesktop.Flatpak` 总线权限，因为外部 PDF 查看器、Typst/Tinymist、PhiTeX、Git 都直接调用宿主自己的工具。

更新方式是下载新 bundle 覆盖安装：

```bash
flatpak install --user --reinstall ./NeoSetzer-<版本号>-x86_64.flatpak
```

## 在 Windows 上运行 NeoSetzer

NeoSetzer 原生支持 Windows。GTK4 运行时栈由 **MSYS2** 提供（这是 Windows 上获取最新 GTK4 / libadwaita / GtkSourceView 5 / Poppler 二进制文件的唯一可靠来源）。

有两种使用方式：

- **便携 zip** —— 最省事，无需安装 MSYS2。见下文。
- **从源码构建** —— 适合开发或需要修改 NeoSetzer 的场景。见[从源码构建（Windows）](#从源码构建windows)。

### 使用便携 zip

`setzer_<版本号>_windows_x64.zip` 是一个自包含的构建产物（约 128 MB，解压后约 349 MB），已打包 Python、GTK4 以及全部运行时依赖。无需安装任何东西，也不会写注册表。

1. 从 [GitHub Releases](https://github.com/Sam-Fic/NeoSetzer/releases) 页面下载 `setzer_<版本号>_windows_x64.zip`。

2. 解压到**任意目录**——U 盘、`D:\Apps\NeoSetzer`、桌面都可以，没有固定的安装路径要求。

   > 在资源管理器里右键 →「全部解压缩」即可。也可以用 PowerShell：
   >
   > ```powershell
   > Expand-Archive setzer_74_windows_x64.zip -DestinationPath D:\Apps\NeoSetzer
   > ```

3. 运行解压目录下的 **`ucrt64\bin\setzer.exe`**——在资源管理器里双击，或从 cmd / PowerShell 调用。它不打开控制台窗口，任务栏与资源管理器里的图标都是 NeoSetzer。

   > **PowerShell 注意：** 运行时**不要加引号**，或者在前面加调用运算符（`& "…\setzer.exe"`）。只加引号的路径会被当作字符串回显，不会执行。

   > 排错需要控制台输出时，改运行同目录的 `setzer.bat`，它会保留控制台并打印 traceback。

4. 想固定到任务栏或开始菜单，给 `setzer.exe` 创建一个快捷方式即可（右键 →「发送到」→「桌面快捷方式」）。

卸载时直接删除该文件夹即可。个人设置保存在 `%LOCALAPPDATA%\setzer`（即 `C:\Users\<你的用户名>\AppData\Local\setzer`），跨版本保留——想彻底清理的话把这个目录一并删掉。

> **还需要装 MSYS2 吗？** 不需要，所有依赖都已打包。另外**不要**把解压出来的 `ucrt64\bin` 加进系统 `PATH`——如果你机器上同时装了 MSYS2，两套 GTK4 运行时会互相遮蔽，引发很难排查的 DLL 报错。
>
> **LaTeX 仍需单独安装。** zip 里只有编辑器，不含 LaTeX 发行版，参见[安装 LaTeX 发行版](#安装-latex-发行版)。

### 从源码构建（Windows）

在 Windows 上从源码构建，需先安装 [MSYS2](https://www.msys2.org/)，然后按 [docs/packaging/windows.md](packaging/windows.md) 中的依赖安装和构建步骤操作。

## 安装 LaTeX 发行版

NeoSetzer 是编辑器，不自带 TeX 引擎。构建文档前请先按你的平台安装发行版；解释器需在 `PATH` 中（也可在「偏好设置 → 构建系统」里指定自定义路径）。

- **Windows：** `winget install -e --id MiKTeX.MiKTeX`，或从 <https://miktex.org/download> 下载 MiKTeX 安装程序。MiKTeX 可按需自动安装缺失的宏包。
- **macOS：** `brew install --cask mactex`，或从 <https://tug.org/mactex/> 下载 MacTeX。想要更小的下载体积可用 `brew install --cask basictex`，再用 `tlmgr` 按需补装宏包。
- **Linux（Debian/Ubuntu）：** `sudo apt install texlive-latex-base`（XeLaTeX 和更多宏包再加 `texlive-xetex` / `texlive-latex-extra`）。Fedora：`sudo dnf install texlive-scheme-medium`。Arch：`sudo pacman -S texlive-core`。
- **Flatpak：** 运行 `flatpak install org.freedesktop.Sdk.Extension.texlive//26.08` 安装 TeX Live SDK 扩展，然后重启 NeoSetzer。宿主系统上安装的 TeX 也会被检测到。

## 在应用内构建文档

要指定构建命令，请打开"偏好设置"对话框，在"LaTeX 解释器"下选择你想要的命令。

推荐使用一款新的快速编译器 [PhiTeX](https://phitex.org/)，本应用为其做了适配。

### Typst 文档

Typst 支持使用官方 `typst` 命令行编译器。请从
<https://github.com/typst/typst/releases>（或发行版包管理器）安装并确保它在
`PATH` 中；也可以在「偏好设置 → 构建系统 → Typst」里指定自定义路径。
打开或新建 `.typ` 文件后，用与 LaTeX 相同的构建按钮编译。PDF 会写在源文件
旁边（用于导出与打印），预览面板则内嵌 Tinymist 自带的实时网页预览——
点击预览里的文字会跳到编辑器对应行。

预览与可选的语言功能（补全、悬停、跳转定义与实时诊断）由
[Tinymist](https://github.com/Myriad-Dreamin/tinymist) 语言服务器提供。
安装 `tinymist` 并放入 `PATH`（或在偏好设置中填写路径），保持「使用 Tinymist
语言服务器」开启即可。未安装时 Typst 文档仍可正常构建，`typst` 命令的编译
错误会显示在编辑器和构建日志中，预览面板会提示需要 Tinymist。

> **关于定位。** 这里的 Typst 支持是给 LaTeX 编辑器附加的便捷支持：编译、
> 语言服务、预览面板。如果 Typst 是你的主要写作方式，建议改用
> [Typesetter](https://flathub.org/apps/net.trowell.typesetter)——专为 Typst
> 做的编辑器（Rust + GTK，源码在
> [Codeberg](https://codeberg.org/haydn/typesetter)）。

## 配置实时协作与 Web UI（TeXWerk）

NeoSetzer 通过 [TeXWerk](https://github.com/Sam-Fic/texwerk)（[vsitzmann/texwerk](https://github.com/vsitzmann/texwerk) 的 NeoSetzer fork）提供浏览器实时共编、评论/聊天与共享 PDF 预览。**NeoSetzer 不会下载或安装 TeXWerk**：需要你自己克隆并构建这个 fork，再把目录告诉 NeoSetzer。你的项目目录不会被移动——NeoSetzer 在需要时通过 bubblewrap 沙箱把原目录映射进去启动服务，会话结束即回收。编译始终由本机 NeoSetzer / PhiTeX 执行，浏览器端只负责协作。

请使用 **NeoSetzer fork**（`Sam-Fic/texwerk`），而非上游 TeXWerk：fork 加入了 `src/server/hostCompile.ts` 与 `--external-compile`，服务端不再自己调用 `latexmk`，而是把编译请求转交给 NeoSetzer。缺少这个文件时，无法启用宿主接管编译。

### 前置依赖

- **Node.js 22.18 及以上**与 npm（`node --version`）。NeoSetzer 会自动搜索 `PATH`、宿主 `PATH`（Flatpak 下）以及常见版本管理器（fnm、nvm、Volta）；若没有满足版本要求的 Node.js，可在「偏好设置 → 构建系统 → TeXWerk 实时协作」里手动指定 Node.js 可执行文件路径。
- **Linux 上的 bubblewrap（`bwrap`）**——用于隔离共享的项目目录，必需。用包管理器安装，例如 `sudo apt install bubblewrap`（Debian/Ubuntu）、`sudo dnf install bubblewrap`（Fedora）、`sudo pacman -S bubblewrap`（Arch）。由于沙箱依赖 `bwrap`，实时协作目前**仅 Linux 可用**：Windows 与 macOS 构建会直接提示「实时协作仅支持 Linux」；Windows 用户可改用 **WSL2**——在 WSL2 的 Linux 发行版里安装并运行 Linux 版 NeoSetzer（以及 Node.js、bubblewrap 和上面构建好的 TeXWerk），再按本节的步骤开启共享。
- **可选：** 想通过 Tailscale 组网分享而不是局域网时安装 [Tailscale](https://tailscale.com/)；宿主编译器推荐 [PhiTeX](https://phitex.org/)。

### 构建 TeXWerk 检出目录

把 fork 克隆到一个不会被删除的用户目录（不要用 `/tmp` 之类的临时位置），安装 npm 依赖并构建网页客户端：

```bash
git clone https://github.com/Sam-Fic/texwerk
cd texwerk
npm install
npm run build
```

`npm run build` 会生成 `dist/client/index.html`。**不要**用 `npm run serve`，也不要让 TeXWerk 常驻守护进程——NeoSetzer 会按会话自行启停。确认检出目录里包含：

- `package.json`
- `src/server/main.ts`
- `src/server/hostCompile.ts`（宿主接管编译 / PhiTeX 模式）
- `dist/client/index.html`（构建好的 Web UI）
- `node_modules/`

### 配置与分享

1. 打开「偏好设置 → 构建系统 → TeXWerk 实时协作」，把 **TeXWerk 检出目录** 设为构建好的 checkout 根目录（也可直接粘贴绝对路径）。状态图标会立即探测目录与 Node.js，缺什么就提示具体原因。
   - 也可以从主菜单「分享项目…」打开共享对话框填写同一目录；对话框里还提供「获取 TeXWerk」链接和「复制 AI 代理安装提示」按钮。
2. 可选设置「协作方看到的显示名」、「分享链接可达范围」（局域网（同一网络）/ Tailscale 网络（无则回退到局域网）/ 仅本机）和「网页编译请求（分支版）」（自动：由 NeoSetzer 编译 / 编译前先询问 / 禁用：仅本机 NeoSetzer）。编译器始终是本机 NeoSetzer。
3. 打开一个已保存的文档后，从主菜单选「分享项目…」，复制分享链接或二维码，在可访问该地址的设备上用浏览器打开即可协作。服务端只绑定某个具体的 IPv4 地址（绝不绑 `0.0.0.0`）和随机端口；检测不到局域网或 Tailscale 地址时，可达范围回退到 `127.0.0.1`。

### 常见问题

| 状态提示 | 原因 / 处理 |
|---|---|
| `Folder not found` / `This does not look like a TeXWerk checkout` | 指向克隆的 `Sam-Fic/texwerk` 仓库根目录（含 `package.json`）。 |
| `TeXWerk server entry (src/server/main.ts) is missing` | 目录不对或检出不完整。 |
| `TeXWerk web client is not built yet` | 在检出目录运行 `npm run build`（不是 `npm run serve`）。 |
| `TeXWerk npm dependencies are not installed yet` | 在检出目录运行 `npm install`。 |
| `bubblewrap (bwrap) is required` | 安装 `bubblewrap`；实时协作仅支持 Linux。 |
| `Live collaboration is only available on Linux` | Windows / macOS 不支持实时协作；Windows 请在 WSL2 里运行 Linux 版 NeoSetzer。 |
| `Node.js 22.18 or newer is required` / `Node.js >= 22.18 was not found` | 升级 Node.js，或在偏好设置里指定自定义 Node.js 路径。 |
| 未显示「Fork ready for PhiTeX host compilation」 | 用的是上游 TeXWerk，缺少 `src/server/hostCompile.ts`；换成 NeoSetzer fork 才能启用宿主接管编译。 |
