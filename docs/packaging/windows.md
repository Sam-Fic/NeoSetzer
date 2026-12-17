# NeoSetzer Windows 打包与发布

NeoSetzer 提供 **Windows x64 便携版**。正式包由 GitHub Actions 的 MSYS2 UCRT64 环境构建，文件名为 `setzer_<version>_windows_x64.zip`。

> **为什么用 UCRT64 而不是 MINGW64**：MSYS2 自 2026-10 起逐步撤下 leaf 包的 MINGW64 构建（gtk4、libadwaita、gtksourceview5 等已不再提供 mingw64 版本），官方建议改用 UCRT64 或 CLANG64。构建环境因此迁移到 UCRT64，便携包内的顶层目录相应从 `mingw64` 变为 `ucrt64`。

## 使用发布包

下载并解压 ZIP 后，运行：

```text
ucrt64\bin\setzer.exe
```

`setzer.exe` 是打包时编译的原生启动器：GUI 子系统，不打开控制台窗口，文件图标就是应用图标；它定位同目录的 `pythonw.exe` 与 `setzer` 脚本后启动，自己随即退出。需要看 `stderr` / traceback 时改用同目录的 `setzer.bat`（会保留一个 cmd 控制台，输出不丢）。

便携包包含 Python、GTK4、libadwaita、运行时 DLL、GObject typelib、GLib schema、翻译、应用资源和 **Adwaita symbolic 图标主题**。最终用户无需预先安装 MSYS2。

> **AI 内嵌终端在 Windows 上不可用**：内嵌 Agent 终端依赖 Linux 的 VTE（`Vte-3.91` typelib），便携包不包含它。应用会自动回退：AI 发送（选区批注、构建日志 AI 修复）改为打开外部终端运行 Agent，并同时把 prompt 复制到剪贴板备用。这是预期行为，无需修复。

## 应用图标

任务栏和 Alt-Tab 里的图标由 GTK 设置到窗口的图标属性上（GTK4 的标题栏不画应用图标），链路是：

1. `setzer.in` 在启动时调用 `Gtk.Window.set_default_icon_name('io.github.sam_fic.NeoSetzer')`；
2. 窗口 realize 时 GTK 到图标主题里按这个名字查图，`data/meson.build` 把图标装进 `share/icons/hicolor`，Win32 后端再用 `WM_SETICON` 设到窗口上。

不设这一步时 GTK 不会给窗口设置图标，Windows 会回退到窗口类图标，也就是解释器 `pythonw.exe` 的图标。

`data/icons/hicolor/<尺寸>x<尺寸>/apps/` 里必须同时有 16/24/32/48/64/128/256 的 PNG：GTK 的 Win32 后端只接受位图，如果只有 scalable SVG，`gtk_window_realize_icon` 只会按固定 48px 渲染一张，任务栏 16/32px 小图标由 Windows 缩放，会发糊。nightly 包安装 `data/icons/devel/hicolor` 下的 Devel 版本，文件名仍是标准 id。

PNG 由 `data/io.github.sam_fic.NeoSetzer*.svg` 按上述七档尺寸渲染（任何支持 SVG 的光栅化工具均可，仓库内使用 `cairosvg`）。改图标时两套 PNG 必须一起重渲染，否则小尺寸仍然是旧图。

`setzer.exe` 的文件图标来自构建时嵌入的 `.ico`（nightly 用 Devel 版），资源管理器、快捷方式和固定到任务栏都按它显示。`setzer.bat` 保留作调试入口，批处理文件在资源管理器里仍是 shell 的脚本图标——这是 Windows 对 `.bat` 的固定行为，不是打包遗漏。

## 正式发布

Windows 包不单独创建 Release。请遵循 [Debian 发布流程](debian.md#正式发布)：更新版本号和 `CHANGELOG.md`，然后推送与 `meson.build` 匹配的 `v*` 标签。`build-windows.yml` 会自动构建并把 ZIP 上传到同一 GitHub Release。

工作流会检查以下条件：

| 检查 | 目的 |
|---|---|
| 标签与 `meson.build` 版本一致 | 防止发布资产与源码版本不匹配。 |
| `setzer.exe` / `setzer.bat` 和 Python 入口存在 | 确保解压后可启动（exe 为正常入口，bat 为调试入口）。 |
| Adwaita 主题元数据和 symbolic 图标存在 | 防止非 GNOME 环境出现缺失图标。 |
| 应用图标（hicolor 多尺寸 PNG + SVG）存在 | 保证窗口 / 任务栏显示 NeoSetzer 图标，而不是解释器的图标。 |
| 压缩包内容可解压 | 防止上传损坏的便携包。 |

## 本地构建（开发验证）

本地打包应在 **MSYS2 UCRT64** 环境中执行，而不是 MSYS 或 MINGW64 环境。

```bash
pacman -S --needed \
  mingw-w64-ucrt-x86_64-meson mingw-w64-ucrt-x86_64-ninja \
  mingw-w64-ucrt-x86_64-gtk4 mingw-w64-ucrt-x86_64-libadwaita \
  mingw-w64-ucrt-x86_64-gtksourceview5 mingw-w64-ucrt-x86_64-poppler \
  mingw-w64-ucrt-x86_64-python mingw-w64-ucrt-x86_64-python-cairo \
  mingw-w64-ucrt-x86_64-python-gobject mingw-w64-ucrt-x86_64-python-numpy \
  mingw-w64-ucrt-x86_64-gcc unzip gettext zip

meson setup builddir
meson compile -C builddir
```

然后以 `.github/workflows/build-windows.yml` 为唯一参考完成 `DESTDIR` 安装、MSYS2 运行时复制、Adwaita 主题复制、`setzer.exe` 启动器编译与 ZIP 校验。启动器用 `gcc` 链接 `tools/windows/setzer-launcher.c`，图标由 `windres` 从 `data/io.github.sam_fic.NeoSetzer*.ico` 嵌入。工作流包含已经验证过的动态 `DESTDIR` 路径处理；不要重新引入硬编码的 `C:\msys64` 路径假设。

## 常见问题

| 现象 | 处理方式 |
|---|---|
| `pip install numpy` 找不到可用版本 | 使用 `pacman` 安装 `mingw-w64-ucrt-x86_64-python-numpy`，不要从 PyPI 安装 NumPy。 |
| 双击后无法找到 Python 或 GTK DLL | 使用完整的便携 ZIP，确认运行的是 `ucrt64\bin\setzer.exe`。 |
| 双击 `setzer.exe` 毫无反应 | 改为运行同目录的 `setzer.bat`，控制台会给出 traceback；`setzer.exe` 启动失败时也会弹 MessageBox 说明原因。 |
| 工具栏 / 菜单图标缺失 | 确认包内存在 `ucrt64/share/icons/Adwaita/index.theme`；该检查已在 CI 中强制执行。 |
| 窗口 / 任务栏显示的是 Python 图标 | 确认包内存在 `ucrt64/share/icons/hicolor/32x32/apps/io.github.sam_fic.NeoSetzer.png`；该检查已在 CI 中强制执行。 |
| `pacman` 报 `target not found: mingw-w64-x86_64-gtk4` | 环境仍是 MINGW64。gtk4 等包已无 mingw64 构建，请改用 UCRT64 环境并按上文重装。 |
| 125% / 150% / 175% 分数缩放下界面偏小或比例与系统不一致 | GTK4 Win32 后端只按整数 `floor(dpi / 96)` 取缩放因子，小数部分由应用的 `UIZoomManager.system_scale` 补到字体、图标及组件几何量（按钮高度/内边距/圆角/标题栏等，整表缩放 libadwaita 主题与自研样式表的 `px`，见 `setzer/helpers/zoom_css.py`、`setzer/helpers/win_dpi.py`；`pt`/`em` 字号随 `gtk-xft-dpi` 自动缩放，不可再乘）。异常时先确认没有手工改过 `gtk-xft-dpi` 或设置 `GDK_WIN32_*` 环境变量；200%/250% 等由 GTK 的整数缩放原生处理（250% 只补 1.25× 的小数部分）。修改系统缩放比例后需重启应用。 |
| 窗口没有系统阴影、Windows 11 圆角，最大化/全屏后边缘异常 | GTK4 的自定义顶栏（`Adw.HeaderBar`）让窗口走 CSD，GTK 会剥掉 `WS_CAPTION` / `WS_THICKFRAME` 等装饰位，DWM 因此不画投影和圆角。`setzer/helpers/win_frame.py` 在窗口 realize/map 与最大化/全屏/主题变化时调用 `DwmExtendFrameIntoClientArea(1,1,1,1)`、`DWMWA_WINDOW_CORNER_PREFERENCE` 与 `DWMWA_USE_IMMERSIVE_DARK_MODE`（全屏时取消外扩与圆角）；不改窗口样式位、不子类化 WndProc。排查时先确认其它原生应用（记事本/资源管理器）有阴影以排除系统级「性能选项 → 在窗口下显示阴影」/远程会话/DWM 问题；需要对照原始 GTK 外观时设 `NEOSETZER_NO_NATIVE_FRAME=1` 启动。若日志出现 `[win_frame]` 开头的警告，按 [gtk-pitfalls 第 10 节](../dev/gtk-pitfalls.md#10-windows-窗口外观dwm-投影圆角)核对。 |
| 资产未进入 Release | 检查标签与项目版本是否一致，并查看 Windows 打包工作流日志。 |
