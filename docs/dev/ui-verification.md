# UI 目检与人工验证

单元测试之外的外观确认流程，按环境二选一：**Xvfb headless**（流程 A）或本机 **niri 桌面**（流程 B）。自动化只用于启动、测试配置、进程管理、截图和只读检查，不使用模拟点击、键入等输入自动化；普通脚本与单元测试不受此限，本文中的界面操作由用户手动完成。

## 1 前置条件

### 1.1 必须用 dev 启动器

GUI 验证一律用 `./scripts/dev/setzer.dev`，确保导入仓库源码和源码内资源。`python -I` 或仓库内 `build/setzer` 可能绕过源码路径、导入系统旧版 Setzer，表现为无报错的 AttributeError。完整说明和临时脚本的 `sys.path` 设置见 [CONTRIBUTING.md](../../CONTRIBUTING.md)「开发环境」。

### 1.2 干净配置目录

`XDG_CONFIG_HOME` 指向**全新的**临时目录——配置目录用一次就被会话态污染，复用会导致首次引导/会话恢复不可控。需要特定初始状态时预种子 `<config>/setzer/settings.json`（部分键安全，其余按 defaults 回退），例如：

```json
{"window_state": {"show_document_structure": true, "width": 1600, "height": 1000}}
```

### 1.3 深色模式

**禁止 `GTK_THEME=Adwaita-dark`**：libadwaita 应用会部分退回 GTK 自带主题，`.accent` 着色等样式表特性失效，截出来的颜色不可信。深色模式用（需要 dbus session）：

```bash
gsettings set org.gnome.desktop.interface color-scheme prefer-dark
```

### 1.4 高对比度与无障碍

**高对比度**：应用样式用 `@media (prefers-contrast: more)`，GTK 侧输入是 `GtkSettings:gtk-interface-contrast`（GTK 4.22 实测存在且可写，1 = more）；libadwaita 组件自身的 `high-contrast` 由桌面 `org.gnome.desktop.interface:contrast`（GNOME 48+）或 `gtk-theme` 名称决定，两者可能不一致（见 [gtk-pitfalls 9.2](gtk-pitfalls.md)）。本机（Ubuntu + niri）两者都缺，可在临时 `XDG_CONFIG_HOME/gtk-4.0/settings.ini` 写：

```ini
[Settings]
gtk-interface-contrast=true
```

GTK 会警告 “value that cannot be interpreted”（忽略），属性读回 1，但 Adw 组件仍按普通主题渲染——此时只验证**本应用自己的**描边与聚焦兜底，不要据此判断 Adw 控件外观。

**无障碍名称**：静态守卫已覆盖调用形状与漏补名的纯图标档位（`test_a11y_api_signatures.py` / `test_a11y_helpers.py`）。需要检查实际控件树时，可在真实桌面用下面的只读脚本 dump；屏幕阅读器的实际朗读仍由用户人工确认。

1. 确认总线可用（socket 必须真实存在；`ss -xl` 里残留的监听项不算）：

   ```bash
   ls /run/user/$(id -u)/at-spi/
   ```

   目录为空时重启总线，等它按需重新激活：

   ```bash
   pkill -x at-spi-bus-launcher; sleep 1
   busctl --user call org.a11y.Bus /org/a11y/bus org.a11y.Bus GetAddress
   ```

2. **先起总线，再起应用**：GTK 只在启动时连一次 a11y 总线；总线晚于应用起来时该实例不会出现在无障碍树。私有 `dbus-run-session` 里同样依赖这个时序，且实测时好时坏，不作为可靠验证环境。

3. 起应用后 dump 树。应用以进程名（如 `setzer.dev`）出现在桌面顶层 `app` 节点：

   ```bash
   PYTHONPATH=. python3 - <<'PY'
   import gi; gi.require_version('Atspi', '2.0')
   from gi.repository import Atspi
   Atspi.init()
   desktop = Atspi.get_desktop(0)
   def walk(n):
       try:
           if n.get_role_name() in ('toggle button', 'push button', 'separator'):
               print(n.get_role_name(), repr(n.get_name()), repr(n.get_description()))
       except Exception:
           return
       for i in range(n.get_child_count()):
           walk(n.get_child_at_index(i))
   for i in range(desktop.get_child_count()):
       app = desktop.get_child_at_index(i)
       if app.get_name() == 'setzer.dev':
           walk(app)
   PY
   ```

   期望：图标按钮/档位有 name 或 description；侧栏分隔条应出现 `separator name='Sidebar width'`。隐藏页面里的控件不会上树；需要检查这些页面时，请用户先打开文档并切到对应面板。

## 2 流程 A：Xvfb headless

```bash
dbus-run-session -- bash -c '
  Xvfb :99 -screen 0 1400x900x24 & sleep 2
  export GDK_BACKEND=x11 DISPLAY=:99
  export XDG_CONFIG_HOME=/tmp/setzer-verify-config
  ./scripts/dev/setzer.dev >/tmp/verify-run.log 2>&1 &
  sleep 5
  # 等待启动后截图，不加入模拟交互
'
```

截图：

```bash
shot() { xwd -root -silent > f.xwd && ffmpeg -y -loglevel error -i f.xwd f.png; }
```

| 要点 | 说明 |
|------|------|
| `GDK_BACKEND=x11` 必设 | 不设则 GTK4 可能选择 Wayland 后端并渲染到本机桌面，Xvfb 截图为空或全黑 |
| 无窗口管理器 | 只做启动、截图和只读检查，不依赖窗口激活或合成点击 |
| 验证边界 | Xvfb 用于外观检查和代码推演；弹窗、点击、键盘等交互由用户在本机会话中确认 |

## 3 流程 B：本机 niri 桌面

不用 Xvfb，由用户在自己的 niri 会话中打开应用并手动完成交互。需要截图时，请用户先聚焦目标窗口，再执行：

```bash
niri msg action screenshot-window --path /tmp/shot.png
```

`screenshot-window` 拍摄当前焦点窗口；焦点在终端时会拍到终端。

需要控制会话恢复状态时，可在应用退出后直接修改 `~/.config/neosetzer/settings.json` 的 `window_state`（`show_git`、`sidebar_page` 等），再启动应用核对。

## 4 共同纪律

### 4.1 杀进程与启动必须分开

`pkill -f "[s]etzer.dev"` 的方括号技巧挡不住**日志路径**里的子串匹配——`>/tmp/setzer-dev3.log` 中的 `setzer-dev3` 也能被 `[s]etzer\.dev` 正则匹配（`.` 通配 `-`），会把自己的 shell 杀掉、命令静默无输出。规避：日志路径避开 `setzer` 字样，或杀进程与启动分两次调用。

### 4.2 像素级验证优先于目测

背景色用 PIL 采样并与理论值对比（如 `alpha(@theme_selected_bg_color, 0.12)` 叠已知底色可精确算出期望 RGB），比肉眼可靠。

### 4.3 启动参数与会话恢复

传文件参数启动并恢复上次会话时，文件打开与延迟恢复可能交错。若同一文件出现重复标签，先记录启动参数和 `workspace.json`，确认是否属于这条既有启动路径，再判断是否为新回归。

## 相关文档

- [gtk-pitfalls.md](gtk-pitfalls.md) — 无显示环境下的 SIGSEGV 守卫与属性探查
- [CONTRIBUTING.md](../../CONTRIBUTING.md) — 测试注册与运行方式
