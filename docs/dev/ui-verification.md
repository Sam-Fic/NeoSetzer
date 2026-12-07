# UI 目检与端到端验证

单元测试之外的外观与交互确认流程，按环境二选一：CI 同构的 **Xvfb headless**（流程 A）或本机 **niri 桌面**直接终验（流程 B）。

| 章节 | 覆盖内容 |
|------|----------|
| 1 前置条件 | 启动入口、干净配置、深色模式、高对比度与无障碍 |
| 2 流程 A：Xvfb headless | 无显示截图与局限 |
| 3 流程 B：本机 niri 桌面 | 截图、程序化驱动、会话恢复 |
| 4 共同纪律 | 进程管理、自动化局限、像素级验证 |

## 1 前置条件

### 1.1 必须用 dev 启动器

GUI 验证一律用 `./scripts/dev/setzer.dev`：它把仓库源码注入 `sys.path` 并指向源码内资源（改 CSS 即时生效，无需 ninja）。其它入口会静默导错包：

- `/usr/lib/python3/dist-packages` 装有系统级旧版 Setzer；`python -I`（隔离模式）会忽略 `PYTHONPATH` 直接落到旧版；
- 仓库内 `build/setzer` 不注入 `sys.path`，同样落到系统旧版——表现为「对象没有某方法/属性」的诡异 AttributeError，且毫无报错。

临时脚本需在文件头部显式 `sys.path.insert(0, <仓库根>)` 再 import。详见 [CONTRIBUTING.md](../../CONTRIBUTING.md)「开发环境」。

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

**无障碍名称**：静态守卫已覆盖调用形状与漏补名的纯图标档位（`test_a11y_api_signatures.py` / `test_a11y_helpers.py`），实机读屏核对按下面流程。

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

   期望：图标按钮/档位有 name 或 description；侧栏分隔条应出现 `separator name='Sidebar width'`。隐藏页面里的控件不会上树，验证前先打开文档并切到对应面板。

## 2 流程 A：Xvfb headless

```bash
dbus-run-session -- bash -c '
  Xvfb :99 -screen 0 1400x900x24 & sleep 2
  export GDK_BACKEND=x11 DISPLAY=:99
  export XDG_CONFIG_HOME=/tmp/setzer-verify-config
  ./scripts/dev/setzer.dev >/tmp/verify-run.log 2>&1 &
  sleep 5
  # …交互/截图脚本…
'
```

截图：

```bash
shot() { xwd -root -silent > f.xwd && ffmpeg -y -loglevel error -i f.xwd f.png; }
```

| 要点 | 说明 |
|------|------|
| `GDK_BACKEND=x11` 必设 | 不设则 GTK4 选 Wayland 后端直接渲染到本机 niri 桌面，Xvfb 的 root 无任何窗口、截图全黑 |
| 无 WM | `xdotool windowactivate` 报错可忽略；合成点击不进窗口时改用绝对坐标 `xdotool mousemove x y; click 1` |
| XTEST 合成点击不可靠 | 对 GTK4 按钮行/列表行多次实测无效（hover 无高亮、`getmouselocation` 报 window:0）——截图验证可靠，**交互验证不可依赖** |
| 自动化点击不稳定 | 重开弹窗等操作多次不生效属自动化问题，别把自动化失败当应用回归 |
| 找窗口 | `xdotool search --onlyvisible --name "NeoSetzer"`（标题形如 `main.tex — NeoSetzer`） |

交互路径的验证策略：截图 + 代码推演为主，真实点击留给用户在自己的会话里确认。

## 3 流程 B：本机 niri 桌面

不用 Xvfb，直接在用户的 niri 会话里终验，三件套：

**1. 截图**（`screenshot-window` 拍的是**焦点窗口**，必须先 focus，否则拍到的是终端自己）：

```bash
niri msg action focus-window --id <N>
niri msg action screenshot-window --path /tmp/shot.png
# 窗口 id：niri msg windows | grep -B4 "io.github.sam_fic.NeoSetzer"
```

**2. 程序化驱动 UI**（窗口级 GAction 全部可用，见 `shortcut_accels.py` 注册的 `win.*` 动作）：

```bash
gdbus call --session --dest io.github.sam_fic.NeoSetzer \
  --object-path /io/github/sam_fic/NeoSetzer/window/1 \
  --method org.gtk.Actions.Activate <action> "[]" "{}"
# 返回 () 即成功
```

**3. 会话恢复路径**：直接改 `~/.config/neosetzer/settings.json` 的 `window_state`（`show_git`、`sidebar_page` 等）再重启应用，比点按钮可靠。

## 4 共同纪律

### 4.1 杀进程与启动必须分开

`pkill -f "[s]etzer.dev"` 的方括号技巧挡不住**日志路径**里的子串匹配——`>/tmp/setzer-dev3.log` 中的 `setzer-dev3` 也能被 `[s]etzer\.dev` 正则匹配（`.` 通配 `-`），会把自己的 shell 杀掉、命令静默无输出。规避：日志路径避开 `setzer` 字样，或杀进程与启动分两次调用。

### 4.2 自动化失败 ≠ 应用回归

XTEST 点击失灵、弹窗重开不生效都是自动化层的问题；确认应用侧无 bug 后，不要为「点不动」反复改代码。

### 4.3 像素级验证优先于目测

背景色用 PIL 采样并与理论值对比（如 `alpha(@theme_selected_bg_color, 0.12)` 叠已知底色可精确算出期望 RGB），比肉眼可靠。

### 4.4 已知既有问题

传文件参数启动 + 已有会话恢复 → 文档重复出现在切换列表。属既有 bug，验证时注意别误判为新回归。

## 相关文档

- [gtk-pitfalls.md](gtk-pitfalls.md) — 无显示环境下的 SIGSEGV 守卫与属性探查
- [CONTRIBUTING.md](../../CONTRIBUTING.md) — 测试注册与运行方式
