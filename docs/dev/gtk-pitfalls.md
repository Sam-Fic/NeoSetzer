# GTK4 / libadwaita 实测坑位

本文记录本项目在 GTK 4.22 / PyGObject / libadwaita 1.9 上实测踩过的 API 坑位：每条给出症状、正确写法与代码先例。「什么时候用哪种控件」的设计决策见 [ui-guidelines](../ui-guidelines.md)，本文只回答「怎么写才不会崩」。

| 章节 | 覆盖内容 |
|------|----------|
| 1 弹层与通知 | Banner、ToastOverlay、菜单生命周期、Popover 与锚点的销毁顺序、Adw.Dialog 的 Esc 焦点前提 |
| 2 行与分段控件 | ActionRow、ComboRow、Toggle / ToggleGroup、图标名 |
| 3 顶栏与容器 | HeaderBar reparent、ScrolledWindow 中的卡片 |
| 4 文本与绘制 | TextBuffer / TextTag、滚动判稳、折叠隐形区域与跳转可见性、离屏截图、输入法组字、`GtkSource.Map` 视口框对齐 |
| 5 事件与动画 | 手势、FlowBox 丢点击、FrameClock、过渡动画、绑定可用性 |
| 6 无显示环境与测试 | headless SIGSEGV、守卫判据、属性探查 |
| 7 SyncTeX 与预览跳转 | 非 TeX 输入、坐标解析、文本匹配、编译后滚动边界 |
| 8 快捷键解析 | accelerator 字符串书写规则 |
| 9 无障碍与主题状态 | AccessibleProperty / State、高对比度、主题色缓存 |

## 1 弹层与通知

### 1.1 Adw.Banner 没有内置关闭键

属性只有 `button-label` / `revealed` / `title` / `use-markup` 等，没有 close 或 `show-close-button`。想让用户能收掉，只能借 `button-label` 挂一个动作。

- `notify::revealed` 只在程序侧置 `False` 时发出——把它当「用户点了 ✕」永远不会由用户触发。
- 需要可关闭的持续提示，重新考虑用 Toast + 动作按钮（判据见 [ui-guidelines](../ui-guidelines.md) 第 7 章）。

### 1.2 ToastOverlay 包裹必须由内向外一次到位

`Adw.ToastOverlay.set_child()` 断言 child 无 parent，失败只打 CRITICAL、**静默拒绝**——界面渲染成空的 toast_overlay，headerbar/表单全丢，却没有任何异常可捕获。

正确嵌套顺序：

```python
content → toast_overlay → toolbar_view → dialog.set_child(...)
```

给已接线的弹窗「补包一层 ToastOverlay」时最容易踩：先把 `set_child(content)` 写在了 `toolbar_view.set_content(content)` 之后。

### 1.3 GtkPopoverMenu 的 closed 先于动作 activate

菜单项点击后的真实顺序是 `closed → activate`。在 `closed` 回调里立即 `unparent()`，会断开菜单项到父 widget 的 `win.*` 动作组查找；立即清空共享上下文，则会让 activate 回调读到 `None`。两种都会表现为菜单能弹出、点击却无反应。

临时菜单在 `closed` 中只用 `GLib.idle_add` 调度清理；idle 里先 `unparent()` 再清目标，并用 popover 身份防止旧菜单误清新菜单。编辑弹窗也要排在清理之后 present，避免 grab 冲突。先例：[ai_page.py](../../setzer/workspace/sidebar/ai_page/ai_page.py)。持久菜单在 `unmap` 时清理右键专属上下文，避免残留到 F8 菜单或下一次右键。

同步 `popup()` 若因事件序列或 grab 冲突立即关闭，延迟到 `GLib.idle_add` 再弹；该延迟只用于确实冲突的入口，不全局照搬。

### 1.4 Adw.Dialog 的 Esc 不是全局 shortcut，依赖焦点在弹窗内

libadwaita 并没有把 Esc 注册在 `AdwDialog` 类上；同窗口弹出的 dialog 由内部 `AdwFloatingSheet` / `AdwBottomSheet` 在 `sheet_bin` 上加一个 **LOCAL** `Gtk.ShortcutController`（libadwaita 1.9.1 源码确认，`present_as_window` 的独立窗口分支才是 MANAGED scope）。LOCAL 的含义是事件必须经过该 widget：焦点在弹窗子树里时 Esc 正常关闭；焦点仍在编辑器或为空时这条 shortcut 收不到，表现为 Esc 完全没反应。

修法不是在各弹窗里再挂一个 Esc 控制器（`DialogView` 曾在 CAPTURE 阶段这么干，抢先 `close()` 破坏内建关闭流程，第二次 present 后 Esc 彻底失效），而是在承载弹窗的窗口冒泡阶段兜底：没人消费 Esc 时才 `get_visible_dialog().close()`。弹窗内的 `Gtk.SearchEntry`（Esc 退出搜索）、快捷键捕获按钮、向导的 Esc 取消都在更里层先消费，不会被兜底抢走。先例：[dialog_viewgtk.py](../../setzer/dialogs/helpers/dialog_viewgtk.py) 的 `DialogEscapeController`，挂在主窗口；同样承载 `Adw.AlertDialog` 的 Agent 终端窗口也挂了一份。PDF 预览窗口没有弹窗，它的 Esc 是「取消框选/清选区 → 收回侧栏」两级语义，见 [pdf_preview_window.py](../../setzer/workspace/pdf_preview_window/pdf_preview_window.py) 的 `_on_key_pressed`。

`Gtk.SearchEntry` 的 Escape 是**类级绑定**（发 `stop-search` 并返回 TRUE，void 信号按已处理计），焦点在搜索框时连冒泡兜底也收不到。可收起的搜索栏应接 `stop-search` 收起搜索态；**常驻过滤框**没有这个中间态，要显式把 Esc 还原成关闭宿主弹窗/弹层（否则该焦点位置 Esc 完全无效）：弹窗用 `close_dialog_on_stop_search(entry)`，弹层直接 `popdown()`。现役落点：命令面板、文献管理/`@string` 弹窗、新建文档向导的主题与包过滤框、PDF 内查找弹层、文档切换/选择弹层。

### 1.5 不要在菜单展开途中 set_menu_model

`Gtk.MenuButton` 的 `notify::active` 在 popover 打开时发出。此时再
`button.set_menu_model(新模型)` 会替换 popover 正在使用的模型，popover 被拆掉，
但 `active` 已经是 `True`——按钮停在「按下高亮」，菜单永不出现，再点只是把
`active` 置回 `False`。用户看到的现象就是「这个按钮点了没反应」。

症状辨识：截图里按钮呈按下态且没有菜单。代码里则是「在
`notify::active` 里重建模型」。

正确做法是**事件驱动重建**：模型内容随文档/设置变化时刷新，打开菜单只读。

- 静态 `Gio.Menu` 直接原地 `remove_all()` + 重填即可——`GMenu` 会把子模型的
  `items-changed` 向上转发，popover 原地更新。汉堡菜单的 `tail_section`
  就是用这个手法在展开状态下换的标签。
- 需要「动态段 + 固定段」共存时，把两段各自建成 `Gio.Menu`，用
  `append_section(None, 段模型)` 组合成按钮上的模型；之后只改段模型。
- 先例：[shortcutsbar_viewgtk.py](../../setzer/workspace/shortcutsbar/shortcutsbar_viewgtk.py)
  的 `rebuild_static_more_menu` + `shortcutsbar.py` 的
  `latex_interpreter_changed` 连接（历史缺陷：文档菜单在 `notify::active`
  里重建模型，点了没反应）。

### 1.6 Popover 是锚点的子控件：锚点销毁前必须 popdown + unparent

`Gtk.Popover` 通过 `set_parent(widget)` 成为锚点的**子控件**。锚点被销毁时
GTK 不会替你回收它，只在 finalize 时打一条警告：

```
Gtk-WARNING **: Finalizing GtkButton 0x..., but it still has children left:
   - GtkPopover 0x...
```

后果不是「泄漏一点内存」那么温和：**popup 表面留在原地且仍处于 mapped**，
覆盖区域内所有点击都归它，下面的按钮再也点不动（非 autohide 的 hover 气泡
还会一直悬在屏幕上）。符号面板的「点几次只插几个」就是这么来的：每悬停一次
再触发一次列表重建，就多一块吃点击的隐形表面。

正确顺序是先收弹层、再拆锚点：

```python
if popover.get_visible():
    popover.popdown()
if popover.get_parent() is not None:
    popover.unparent()
```

先例：[symbol_preview.py](../../setzer/workspace/sidebar/symbols_page/symbol_preview.py)
的 `release_symbol_popovers()`，由 SymbolsPage 在摘除 Recent / Favorites 条目
前调用。同理，给「上千个按钮」的列表逐项 `set_parent` 一个常驻菜单也是错
的——按需构造，否则退出时逐个刷 warning。

**不要在 `destroy` 里遍历子件做这件事**：实测 GTK 先 finalize 子件、后发父件
的 `destroy`，此时在回调里访问那些子控件的包装对象是踩已释放内存（直接
SIGSEGV）。运行期在「确定要摘掉某个子件」的地方清理，销毁期的回收交给 GTK。

## 2 行与分段控件

### 2.1 Adw.PreferencesRow.activatable 默认 False

`Adw.ActionRow`（及受限行）不显式 `set_activatable(True)` 时，点击整行毫无反应，`activated` 信号永不发出。症状是「功能写好了但点不出来」，极难从代码看出。先例：[structure_widget.py](../../setzer/workspace/sidebar/document_structure_page/structure_widget.py)。

### 2.2 Adw.Toggle 是纯 GObject，不是 Widget

- 没有 `set_visible`——隐藏只能从 `ToggleGroup` 里 `remove`；置灰可用 `enabled` 属性。
- 没有 `update_property` / `set_accessible_role`（调用即 AttributeError）：无障碍名不能补在 model 上。真正进入无障碍树的是 `ToggleGroup` 内部生成的私有 `Adw.ToggleButton`——Typelib 未导出（`Adw.ToggleButton` 取不到），只能用 `get_first_child()` 遍历子件；子件按 `Separator, ToggleButton, Separator, ToggleButton…` 交替排列，与 `get_toggle(i)` 的 model 顺序一一对应。统一走 [helpers/a11y.py](../../setzer/helpers/a11y.py) 的 `label_toggle_group(group)`，增删档位重建后要重新调用。
- `Adw.ToggleGroup` 只有 `add` / `remove` / `remove_all`，**没有 `insert`**：往中间插档位只能 `remove_all` 后按序重建，普通 `add` 一律追加到末尾。动态档位通常只能接受「排在最后」。

### 2.3 动态增删档位必须按 name 定位

索引随档位出现/消失漂移（`set_active(2)` 原本指 help，多一档就指到别处）：

- `get_active()` 无选中返回 `G_MAXUINT`（判界写 `>= get_n_toggles()`，不要写 `< 0`）；
- `get_active_name()` 无选中返回 `None`；
- `set_active_name()` 对未知名字打 CRITICAL 并拒绝赋值——先用 `get_toggle_by_name(name) is None` 降级，再 `set_active_name`。

同步回调里用 `_syncing_*` 标志位压掉程序化触发的回环（设计规范见 [ui-guidelines](../ui-guidelines.md) 6.3）。

### 2.4 ComboRow.set_model 会同步选中第 0 项并触发写回

重建选项时，先读取当前 active 值，再调用 `set_model()`；用 `_rebuilding_combo` 一类守卫包住程序性重建和 `set_selected()`，防止 `notify::selected` / `notify::selected-item` 把临时第 0 项写回设置。顺序应是「读旧值 → 重建并恢复选中项 → 解除守卫」，不要先 `set_model` 再读 active。无头测试未必触发该同步信号，涉及真实 ComboRow 的修改仍需 GUI 验证。正确先例：[page_appearance.py](../../setzer/dialogs/preferences/pages/page_appearance.py) 的 `_rebuild_tool_combo`。

### 2.5 图标名先查主题

图标名不在 Adwaita 主题里时会退化成破图标（如 `changes-prevent-symbolic` 只存在于 breeze / HighContrast）。双栏/对照语义用 `view-dual-symbolic`（Adwaita `symbolic/actions`）。查法：

```bash
find /usr/share/icons/Adwaita -name '<name>-symbolic.svg'
```

### 2.6 不要在 ComboRow 自己的 notify::selected 里重建 model

用户点击下拉项时，`AdwComboRow` 的 `row_activated_cb` 先 `popdown`，再 `set_selected()`；Python 的 `notify::selected` 处理器此时仍处在弹层 `GtkListItem` 的点击/激活信号栈上。在里面 `set_model()` 会销毁并重建整个弹层列表（含正在派发事件的 `GtkListItem`），GTK 回调返回后继续访问该列表项即段错误——终端没有 Python traceback，`flatpak run` 也只静默退出。症状：选中下拉项（尤其非首项）瞬间整个应用消失。

- 选择的持久化只改状态数据，不要顺手重建控件；ComboRow 自己已显示新选中项，模型顺序不必跟着重排。
- 必须刷新模型时（如选项集合真的变了）用 `GLib.idle_add` 推迟到当前事件派发结束之后，并加可重入守卫。
- 先例：[page_general_settings.py](../../setzer/dialogs/document_wizard/pages/page_general_settings.py) 的 `update_languages_list` 只调用 gi-free 的 `move_language_to_front` 改映射，`add_languages_list` 仅用于页面构建/加载预设。

## 3 顶栏与容器

### 3.1 Adw.HeaderBar.pack_end 是栈式插入，且断言 child 无父

后 `pack_end` 的在更左边。把自有控件 reparent 进标题栏必须先 `unparent()`，收回时同样用 `unparent()`——父是 headerbar 内部 end box，`headerbar.remove()` 无效。需要与侧栏左→右顺序一致时，**反向遍历** pack。先例：[agent_terminal_window.py](../../setzer/workspace/agent_terminal_window/agent_terminal_window.py)。

### 3.2 ScrolledWindow 里的 boxed-list 卡片

viewport 会把 child 拉伸到视口高度，背景画在 ListBox 上就会一路铺到底：

- 给 ListBox 设 `set_valign(Gtk.Align.START)` 才只占内容高度（scroller 仍 vexpand）。
- **不要**给装 boxed-list 的 ScrolledWindow 设 `set_overflow(Gtk.Overflow.HIDDEN)` 做「圆角卡片蒙版」：overflow 裁剪子级**全部绘制，包括 `box-shadow`**。
- 阴影被裁的真正原因：`Gtk.ScrolledWindow` 内部包一层 `Gtk.Viewport`，视口把子控件裁到自己的矩形（滚动实现必需，与 `set_overflow` 无关）。libadwaita 的卡片投影（`0 0 0 1px …3%, 0 1px 3px 1px …7%, 0 2px 6px 2px …3%`，左右外扩约 5px）整块落在视口外，只要卡片与视口**同宽**，左右/上边就会被切。
- 官方做法（`Adw.PreferencesPage`）：`preferencespage > scrolledwindow > viewport > clamp > box { margin: 24px 12px }`——**边距留在视口内部**，卡片比视口窄，投影落在视口内的空白里。自己搭滚动列表要照这个结构：margin 加在 ListBox / 内容容器上（viewport 内）；加在 scroller 外面完全无效，视口照样把卡片投影裁掉。
- 不要试图把投影搬到 scroller 上（`overflow` 裁剪、`box-shadow` 搬运、按溢出切类都试过）：溢出时滚动区上下边是视口**裁切内容**的位置，不是卡片边界，在那里画阴影等于谎报「卡片到这儿结束」。投影归 `list.boxed-list` 自己，滚动区不画任何阴影。
- 先例：Git 侧栏 [git_section_viewgtk.py](../../setzer/workspace/sidebar/git/git_section_viewgtk.py) 给两个列表加 `.git-card-list`（ListBox 左右 edge 边距，margin 在 viewport 内），同栏其它控件由 `.git-section-box > *` 补同样的边距，`GitPageView.content_box` 的横向 margin 归零——三者合起来仍是全侧栏 10px 边缘线。
- 代价：视口是方的，列表溢出后滚动的行会走到视口方角处（卡片 12px 圆角只在首尾生效）；卡片左右阴影完整，上下只在未溢出（卡片边界在视口内）时可见。

### 3.3 设有 layout manager 的 widget，其 do_size_allocate vfunc 永不执行

GTK4 中 widget 一旦 `set_layout_manager(...)`，分配走 layout manager 的
`allocate` 路径，widget 子类覆写的 `do_size_allocate` vfunc **被静默跳过**
（PyGObject 3.56.2 + GTK 4.22 实测：连续缩放窗口零次进入）。也不报错、
不警告——写在里面的逻辑等于不存在。同理「measure 由 layout manager
处理」：Gtk.Box 子类覆写 `do_measure` 不生效，须覆写 layout manager 的
`do_measure` / `do_allocate`（`Gtk.BoxLayout.do_measure(self, ...)`
链入默认实现）。

排查信号：某段「每帧/每次分配都要跑」的逻辑从未执行、行为时有时无
（只有别的入口偶然触发时才生效）。先用普通方法打桩计数确认。

- 先例：ShortcutsBar 连续 overflow reflow 钩子曾在 `do_size_allocate`
  里，从不执行 → 窗口缩放不收按钮、按钮被裁一半；修复移入
  `_NoNaturalWidthLayout.do_allocate`（[shortcutsbar_viewgtk.py](../../setzer/workspace/shortcutsbar/shortcutsbar_viewgtk.py)），
  回归测试 [test_shortcutsbar_overflow_reflow.py](../../tests/python/test_shortcutsbar_overflow_reflow.py)。
- 附带口径：layout manager / `do_size_allocate` vfunc 收到的 width 都是
  **扣除 widget 自身 margin 的内容宽度**；`gtk_widget_measure` 的返回值
  **含** widget 自身 margin（overflow 按钮自然宽 40 = 分配 34 + margin_start 6）。

### 3.4 `measure()` 对不可见控件返回 (0, 0)

`Gtk.Widget.measure()` 会跳过 `visible=False` 的控件直接返回 `(0, 0, -1, -1)`，
不报错、不警告。任何「按当前分配宽度决定隐藏哪些子控件」的自适应逻辑，只要
在判定**现场**调 `measure()`，就会读到自己刚隐藏掉的那个子控件的 0 宽度：

- 隐藏 → 总量变小 → 「放得下」成立 → 放回 → 又量到真实宽度 → 再隐藏，逐帧
  ping-pong。表现为拖动窗口/分栏手柄时字段高频闪烁（NeoSetzer 状态栏折叠
  2026-12-10 回归：单调拖窄 700→400 一趟翻转 21 次，每 1~2px 一次）。
- 正确做法：**缓存每个子控件最后一次可见时的宽度**，判定只用缓存；当前可见的
  子控件每轮重量一次刷新缓存。刚放回、还没进缓存的字段要在应用可见性后再迭代
  一轮（跑到不动点），否则会停在「放得下」的错误状态直到下次宽度变化。
- 迟滞带与缓存是两件事，都要有：缓存消除**状态依赖**的 ping-pong，迟滞带
  （放宽阈值比收窄阈值多让若干像素）消除**分配宽度本身抖动**（分栏 fraction
  取整，见 3.3 与 issue #1）导致的阈值打摆。
- 同族约束：父容器（Gtk.Box 等）算 min/nat 时同样忽略不可见子控件，所以
  「隐藏子控件」会改变容器对外的宽度请求。自适应容器必须自己把横向 min/nat
  钉死（见 3.3 的 `_NoNaturalWidthLayout`），否则宽度反馈环叠加这条会震荡。
- 先例：状态栏折叠 `_refresh_width_cache` / `_COLLAPSE_HYSTERESIS`
  （[statusbar_viewgtk.py](../../setzer/document/statusbar/statusbar_viewgtk.py)），
  回归测试 [test_statusbar_narrow_collapse.py](../../tests/python/test_statusbar_narrow_collapse.py)。

### 3.5 `Gtk.Overlay` 不因 child 的 `unparent()` 放手

把面板在「右栏 overlay → 演示层 → 独立窗口」之间搬移时，`unparent()` 只改了
`child.get_parent()`，**overlay 内部仍持有那个 child 的引用**：
`overlay.get_child()` 继续返回它（此时它已挂在别处），而
`overlay.set_child(same_child)` 会被当成「已经有子件」**静默丢弃**——面板变成
孤儿，右栏空白，没有任何 warning（实测 GTK 4.22 / PyGObject）。

- 正确做法：往 overlay 里挂面板前先 `overlay.set_child(None)` 打断残留引用，
  搬走面板时也顺手清空。统一封装在
  [helpers/gtk_containers.py](../../setzer/helpers/gtk_containers.py) 的
  `attach_overlay_child` / `clear_overlay_child`，不要各处手写。
- 判据只能用 `child.get_parent() is overlay`，**不要**用 `overlay.get_child()`
  推断「面板还在右栏」。
- 先例：`workspace_viewgtk.show/hide_preview_presentation`、
  `workspace.pop_out_preview` / `pop_in_preview`；回归测试
  [test_preview_presentation.py](../../tests/python/test_preview_presentation.py)。

### 3.6 手动把列表选中行滚进视口：用内容层坐标，别用 viewport 坐标

焦点不在列表上时（如命令面板把焦点钉在搜索框、方向键由面板自己消费），
`Gtk.ListBox` 不会替我们把选中行带进视野，得自己调 `vadjustment`。两个坑
（GTK 4.22 / PyGObject 实测，见 [dialog.py](../../setzer/command_palette/dialog.py) 的 `scroll_row_into_view`）：

- `row.compute_bounds(viewport)` 返回的 y **含滚动偏移**，和
  `adjustment.get_value()` 不同坐标系：直接比 `top < value` 几乎永不成立，
  滚动完全不跟随。
- 同一帧内 `adjustment.set_value()` 之后，`compute_bounds(viewport)` 仍返回
  **旧几何**（要等下一帧布局才更新）。按差值增量修正（`value + top`）在
  按住方向键、同帧连推多步时会累加过头，越滚越偏。
- 正确做法：以视口内容层（`viewport.get_child()`，通常是 `Adw.Clamp`）为
  参照调 `compute_bounds(content)`，得到与滚动无关的绝对内容坐标，再和
  `value` / `value + page_size` 比并**设绝对值**。结果集重建后选中回第一行
  时，新行还没布局、拿不到坐标，直接 `set_value(0)` 归零。
- 回归测试 [test_command_palette_scroll.py](../../tests/python/test_command_palette_scroll.py)
  （含同帧多步与上移场景）。

## 4 文本与绘制

### 4.1 get_iter_at_line* 返回 (ok, iter) 元组

`Gtk.TextBuffer.get_iter_at_line` / `get_iter_at_line_offset` / `get_iter_at_line_index` 的 PyGObject 绑定保留了 GTK 的 out 参数，返回 `(ok, iter)` 元组，不是迭代器本身——对返回值直接调 `copy()` / `forward_to_line_end()` 会 AttributeError，必须解包。老代码里若没解包，说明那条路径从没被执行过。

### 4.2 select_range 的光标落在第一个参数

`buffer.select_range(ins, bound)` 的 insert mark 落在**第一个**参数上——要让光标停在选区末尾须 `select_range(end, start)`。先例：[actions.py](../../setzer/workspace/actions/actions.py)。

### 4.3 TextTag 的 foreground 只认具体颜色

`'alpha(currentColor, 0.45)'` 这类 CSS 函数会被 GTK 打 WARNING 并忽略；`foreground` 必须是具体颜色值，`background_rgba` 可使用 `Gdk.RGBA`。不要为此写死 `#8a8a8a` 等固定灰值：从 `ColorManager.get_ui_color('view_fg_color')` 等语义色取得颜色，需要 dim 时复制 RGBA 并使用 `ColorManager.OPACITY_DIM`，再用 `foreground_rgba` 设置；主题切换时同步更新标签。编辑器语法高亮使用用户配色方案的 foreground，不属于 UI 灰阶层级。

### 4.4 scroll_to_mark 是渐进生效的，idle 判稳会假稳定

GTK4 `TextView.scroll_to_mark` 的对齐跨多帧逐步逼近（实测滚动值继续漂移 ~100ms / 54px）：

- 低优先级 `GLib.idle_add` 轮询不可靠：idle 在同一帧内可连跑多次，「连续两次采样相等」在漂移开始前就假稳定；按 idle 次数计的上限（如 attempt >= 120）几十 ms 就烧完。
- 正确做法：`widget.add_tick_callback`（真帧节拍）+ 判稳标准「锚点矩形（buffer→widget 坐标）连续 N 帧不变」，**矩形一变即清零计数**（清零制，不是固定帧数），外加目标落入可见区检查；重锚同理，矩形变就 `set_pointing_to` 并清零，连续 ~20 帧不变才停，3s 兜底。
- 重锚的坐标系必须与 `set_pointing_to()` 的父控件一致：popover 挂在 `source_view` 上就用源码 widget 矩形（buffer→widget 换算），只有挂在 PDF 画布上时才用画布矩形。两种模式混用会把画布坐标当源码坐标，弹窗被 GDK 甩到窗口边缘（表现为贴顶边）。
- 换算别再手写：`helpers/text_view_geometry.py` 的 `iter_widget_rect` / `location_widget_rect` 负责「`get_iter_location` 的缓冲坐标 → 控件坐标」（`buffer_to_widget_coords` 优先，回退 `buffer_to_window_coords(WIDGET, …)`，零尺寸字符补 1px）。实测长文档滚到第 120 行时两者差 2160px——直接塞缓冲坐标，弹窗会偏出整屏。`actions.py` / `typst/lsp/ui.py` / `multicursor` / `document_controller` 里的既有手写版本早于该助手，新代码一律走助手。

先例：[actions.py](../../setzer/workspace/actions/actions.py) 的 `_ai_annotate_when_view_settled` / `_ai_reanchor_annotation_popover`；[command_peek.py](../../setzer/document/command_peek/command_peek.py) 的 `_present`（`iter_widget_rect`）、回归测试 [test_text_view_geometry.py](../../tests/python/test_text_view_geometry.py)。

### 4.5 TextBuffer.create_tag 同名不会更新已有 tag

对已存在的 tag 名再次 `create_tag()` 会打 `A tag named 'x' is already in the tag table` WARNING，并返回一个**未加入 tag table** 的新对象（表内仍是旧 tag）；拿它 `apply_tag()` 不可靠。正确做法：tag 只在构造时建一次并保存引用，主题切换时用 `tag.set_property('background-rgba', 新值)` 更新。先例：diff 对话框的 `diff-removed` / `diff-added`（[diff_dialog.py](../../setzer/workspace/sidebar/git/diff_dialog.py)）。

### 4.6 离屏截图

```python
paintable = Gtk.WidgetPaintable.new(widget)
# snapshot → get_renderer().render_texture(node) → save_to_png(...)
```

注意离屏渲染时 `@card_bg_color` 等语义色取浅色值，别据此判断暗色主题观感。

### 4.7 宽度变化后的滚动锚点：字符级 + 校验后再对齐

`GtkTextView` 内部的滚动锚点是 `first_para_mark`（首个可见**逻辑行**）+
`first_para_pixels`。开启自动换行后，列宽变化会重排换行点，逻辑行锚点保不住
视口顶部的**字符**：侧栏反复开合时每次都会偏一点，逐次累积漂移（关掉自动
换行不复现，因为没有重排）。

- 字符级锚点：`vadjustment.value` 与 `gtk_text_layout_get_line_at_y` 同为缓冲
  坐标，可直接作为 `get_iter_at_location(0, value)` 的 y；记录
  `(iter.get_offset(), value - get_iter_location().y)`（后者是字符在其**显示
  行**内被卷掉的像素）。恢复用 `get_iter_location(char).y + 偏移`，再按
  `upper - page_size` 夹取。钩子必须挂在 layout manager 的 `do_allocate`，
  见 3.3。
- 同一帧的恢复不够：`size_allocate` 里的 `validate_onscreen` 会触发
  `changed_handler`，它按 GTK 自己的逻辑行锚点再改一次 `vadjustment`；而且
  `set_value` 本身也会触发一轮校验。恢复循环最多尝试 3 轮（按重试后的几何
  重算，GTK 量化到整像素的 <1px 差异直接接受），并额外安排一次默认优先级
  `GLib.idle_add` 收尾——`GTK_TEXT_VIEW_PRIORITY_VALIDATE` / 重绘都排在它
  前面，收尾时拿到的是校验后的几何。
- `value-changed` 不能一概当用户滚动：分配/收尾期间（含收尾 idle 挂起时）
  GTK 自己的调整必须忽略，否则锚点每帧被清掉、下一帧又按漂移后的位置重新
  捕获，等于没修。
- 先例：[document_viewgtk.py](../../setzer/document/document_viewgtk.py)
  `_EditorBoxLayout` / `_restore_scroll_anchor`，回归测试
  [test_editor_scroll_anchor.py](../../tests/python/test_editor_scroll_anchor.py)。

### 4.8 用户数据进 title/subtitle 前必须转义（部分 API 吃 Pango markup）

libadwaita 里**会解析** Pango markup 的只有这几处（`use-markup` 默认 TRUE）：

| API | 字段 |
|-----|------|
| `Adw.ActionRow` / 其它 `Adw.PreferencesRow` | `title`、`subtitle` |
| `Adw.PreferencesGroup` | `title`、`description` |
| `Adw.StatusPage` | **`description`**（`title` 反而是纯文本） |
| `Adw.Toast` | `title` |

**纯文本**、不需要转义的：`Adw.WindowTitle`、`Adw.SidebarItem` /
`Adw.SidebarSection`、`Adw.Dialog` / `Gtk.Window` 的标题、`Adw.Banner.title`、
`Gtk.Label.set_text()`、所有 `set_tooltip_text()`（GTK 内部会转义）。这张表是
在 Xvfb 里逐个控件塞 `A & B <C>` 实测出来的，不是猜的。

解析失败**不会抛异常**：GTK 打一条 `Failed to set text '…' from markup due to
error parsing markup` WARNING，然后整段文本丢弃——行看起来是空的、toast 看起来
没弹，用户以为是"数据没加载"，极难从界面反推原因。

LaTeX 内容必踩：`&`（`matrix` / `align` 的列分隔）、`<`、`>` 到处都是；
文件路径、git 提交信息、编译器输出同理。规则：

- 用户/磁盘/编译器来源的文本一律 `escape_markup()`
  （[search_highlight.py](../../setzer/widgets/search_highlight.py)）后再 set；
- 只有 `highlight()` / `highlight_words()` / `highlight_fuzzy()` 这类自己拼 markup
  （内部已转义）的地方直接传原文，外层不要再叠一次 `escape_markup`；
- **`row.get_title()` / `get_subtitle()` 返回的是 markup 原串，不是纯文本**：一旦
  为了搜索高亮把 `<b>` 写进 `set_title()`，`get_title()` 就会原样吐出 `'<b>War</b>saw &amp; Co'`。
  过滤比对和业务键反查（如拿主题名查预览图）都必须用创建行时缓存/另存的原文
  （如 `row.theme_name`），不能读 `get_title()`，否则选中行反查直接失效；
- 搜索结果列表行的高亮统一用 `<b>` 加粗，选型与先例见
  [ui-guidelines.md §3.8](../ui-guidelines.md)；
- 想彻底关掉解析就用 `set_use_markup(False)`，但同一个控件别混用两种来源；
- toast 一律走 [helpers/toast.py](../../setzer/helpers/toast.py) 或各模块的
  `_toast()` / `_show_toast()` 出口，转义只在那一个出口做一次。

先例：[insert_snippet.py](../../setzer/dialogs/insert_snippet/insert_snippet.py)、
[welcome_screen_viewgtk.py](../../setzer/workspace/welcome_screen/welcome_screen_viewgtk.py)、
[git_section_viewgtk.py](../../setzer/workspace/sidebar/git/git_section_viewgtk.py)，
回归测试 [test_row_markup_escape.py](../../tests/python/test_row_markup_escape.py)
（含真实 `Adw.ActionRow` 往返）。

### 4.9 GtkSource 撤销只动文本：mark 会靠重力回位，但删掉的 mark 回不来

多光标（[multicursor.py](../../setzer/document/multicursor/multicursor.py)）用自定义
`Gtk.TextMark` 记附加光标、`Gtk.TextTag` 画附加选区。实测（Gtk 4.22 / GtkSource 5.18）
`buffer.undo()` 的语义边界：

- **mark 不用自己同步**：撤销删回插入的文本时，right-gravity 的 mark 自动回到插入前的
  偏移；重做再去。tag 覆盖的区间同样全程保持正确。以为"mark 没人重同步"而去手工搬
  偏移，反而会搬错。
- **自定义 mark 的创建 / 删除不进撤销栈**：打字盖过选区时 `_consume_selections()` 删掉
  anchor，撤销只还原文本，anchor 不会复活——光标停在恢复文本**之后**，下一次打字变成
  追加而不是替换。要还原选区只能自己记（本项目记 `(光标 mark, 原文)`，撤销后校验缓冲区
  里确实重新出现该文本再重建 anchor + tag；文本对不上就不动，避免被搜索替换、外部重载
  这些同样写撤销栈的操作带偏）。
- **主 caret 落在编辑点**，不回到撤销前的位置（原生行为，别去"修正"它）。它因此可能与某个
  附加光标重合——**不要**把重合的光标删掉（撤销 / 重做会白吃光标）：双份插入已由
  `_collect_edit_ranges` 的重叠区间合并挡下。
- `undo` / `redo` 是 **RUN_LAST** 信号：`connect` 的回调先于默认处理器，也就是**撤销还没
  发生**。此刻读 buffer 全是旧值，任何重建都要推到 `GLib.idle_add`（`Document`
  的 `_in_undo` 也在这一步清掉，见 [document.py](../../setzer/document/document.py) 的
  `_on_buffer_undo`）。

### 4.10 剪贴板与选区感知的两个盲区

- `source_view.emit('paste-clipboard')` 是 GtkTextView 的原生粘贴，**只认主 caret**；多光标
  下要自己 `clipboard.read_text_async(...)` 取回文本再逐光标插入。
- 用 `Gtk.TextTag` 画出来的"附加选区"不是 buffer 选区：`get_has_selection()` 为 False，
  `notify::has-selection` 也不发信号。因此菜单里 Copy/Cut 的 enabled 判据必须自己加一路
  （见 [actions.py](../../setzer/workspace/actions/actions.py) 的 `has_multi_selection`），
  并在光标集合每次变化时主动 `actions.update_actions()`（该方法已 idle 去抖，逐键调用无
  代价）。挂到重绘钩子上能少写几处，但滚动 / resize 也会走那里。

### 4.11 输入法组字期间不要抢键：CAPTURE 早于 IM 过滤

CJK 用户症状：组字（preedit）时敲 `"` 变成 ``` `` ```、敲 `(` 出半角 `()`、多光标把拼音
字母插到每个光标、Enter 选候选词顺带续行一个 `\item`。根因是相位顺序：编辑器所有
`Gtk.EventControllerKey` 都挂在 **CAPTURE**，而 GtkTextView 是在自己的内部按键控制器里
才把事件喂给 IMContext 的——**祖先 widget 的 capture → 目标 widget 的 capture（按挂载
逆序）→ 视图内部 IM 过滤**。控制器返回 True 之后输入法永远收不到这个键。

- 判据只能问 IMContext：`preedit-start` / `preedit-end` 是 **`Gtk.IMContext`** 上的信号
  （不是 TextView，也不是控制器），回调只带 `context` 一个参数。
- GTK4 的 `Gtk.TextView` / `GtkSource.View` **没有公开 `get_im_context()`**，也读不到
  `im-context` 属性。唯一入口是 `view.observe_controllers()` 里那个带 IMContext 的
  `Gtk.EventControllerKey`（视图内部另有一个**不带** IMContext 的 CAPTURE 控制器，必须跳过）。
- 状态要挂在与文档类型无关、且**同步**构造的对象上：`autocomplete` / `bracket_completion` /
  `snippet_expansion` 都是 LaTeX 专属且由 idle 延迟构造，把组字状态放在它们身上，typst /
  bibtex 与 idle 未跑完的窗口期就没有任何保护。现役落点：`DocumentController.ime_preedit`。
- 只连 `preedit-start/end` 会卡死：外部输入法在切引擎等场景可能漏发 `preedit-end`，
  残留的 True 让所有打字规则静默失效。GTK4 保证组字结束时 `preedit-changed` 会以**空串**
  再发一次（Gtk-4.0.gir），所以把 changed 也接上做权威派生，并在失焦时用
  `get_preedit_string()` 校正一次（只降不升）。取元组首项写 `[0]`，不要用 `_, ...` 解包。
- 闸门要放在**每个**吃键入口的第一行，别只挡「可打印键」：`keyval_to_unicode` 对
  Escape / KP_Enter / ISO_Left_Tab 都返回 0，光靠可打印判定会漏掉它们；Return / Tab /
  BackSpace 恰好非零（13/9/8），但别依赖这个巧合，整组显式列出
  （`_IME_YIELD_KEYVALS`）。Delete 的 unicode 是 0x7F，不是 0。
- **让路的边界**：无修饰键的可打印键与取消/选词/翻页键（Esc、Return、Tab、Shift+Tab、
  Backspace、Delete、裸方向键）归输入法；带 Ctrl/Alt 的和弦留在编辑器（Ctrl+S 保存、
  Ctrl+Z 撤销在组字中也得可用）。唯一例外是 `Ctrl+Backspace` / `Ctrl+Delete`——拼音引擎
  用它们删掉一个音节，所以这两把删除键无论有没有修饰都让路。
- **别以为给 `document_controller.on_keypress` 加了闸门就挡住了裸键**：
  `ShortcutControllerDocument` 挂在同一 source_view 的 CAPTURE 且**挂载更晚 → 先跑**，
  裸 Escape 的「清除多光标」走的是 [actions.py](../../setzer/workspace/actions/actions.py)
  的 `clear_multi_cursor`。让路必须做在动作里（返回 False 让键继续传播），否则
  清掉光标的同时拼音还挂在屏幕上。同理要复查其他裸键 accel（目前只有 F2 翻页书签，
  输入法不占功能键）。
- 残留缺陷（不可探测，别再尝试补救）：中文输入法在「英文标点」开关下，`"` `(` 不进
  preedit 而是直接 commit，闸门拿不到任何信号。多光标激活时**全新开始**的组字同样进不了
  输入法——正解是放弃在 CAPTURE 里吞可打印键、改为监听 insert-text 把提交文本镜像到各副
  光标，属架构级改动。
- **弹层里的搜索框同属这一坑**：命令面板、文档切换器、Insert Snippet 在弹层/搜索框上挂
  CAPTURE 处理器接管 ↑/↓/Enter，预览区悬浮页码框（`Gtk.SpinButton`）也在 CAPTURE 里拦截
  Return 做「单次 Enter 提交」，祖先的 capture 早于输入框自身的 IM 过滤，组字中按
  Enter 选词会直接激活选中行或提前跳页。修法是对**该输入控件**建
  `ImePreeditTracker(entry)`，在吃键入口第一行 `if tracker.is_composing: return False`，
  弹层关闭时调 `on_focus_out()` 兜底；不要复用编辑器的 tracker。注意
  `Gtk.SearchEntry` / `Adw.EntryRow` / `Gtk.SpinButton` 把 IM 控制器挂在内部子件
  `Gtk.Text` 上，只对入口自己 `observe_controllers()` 拿不到（返回 None），
  `find_im_context` 现在会沿子件树下探。  快捷键录制按钮是刻意在输入法之前捕获按键，
  不该加闸门；原生 `activate` / 对话框冒泡阶段的处理天然在 IM 过滤之后，无需处理。
  另一类不是挂在输入控件自身、而是挂在**祖先容器**上的 CAPTURE 阅读器快捷键（如 PDF
  预览的 Space/PgDn/方向键/Esc，见
  [preview_controller.py](../../setzer/document/preview/preview_controller.py)）也会扫到
  锚在视图里的弹层输入框（Find in PDF 搜索框、批注 TextView）：按焦点控件回溯到最近
  的 `Gtk.Editable` / `Gtk.TextView` 就直接放行，避免组字按空格/方向键时翻页。

先例：[ime_preedit.py](../../setzer/document/ime_preedit.py)（`find_im_context` +
`ImePreeditTracker` + `is_composing(document)`），消费点见
[document_controller.py](../../setzer/document/document_controller.py) 的
`_ime_composing`、[bracket_completion.py](../../setzer/document/bracket_completion/bracket_completion.py)、
[update_matching_blocks.py](../../setzer/document/update_matching_blocks/update_matching_blocks.py)、
[autocomplete_controller.py](../../setzer/document/autocomplete/autocomplete_controller.py)、
[snippet_expansion_controller.py](../../setzer/document/snippet_expansion_controller.py)、
[typst/lsp/ui.py](../../setzer/typst/lsp/ui.py)；回归测试
[test_ime_preedit.py](../../tests/python/test_ime_preedit.py)（含真 `GtkSource.View` 的
preedit 信号往返）。

### 4.12 判「字面上下文」要两层：`%` 注释按文本判，其余问 code-context

在注释或 verbatim 里弹命令补全 / 自动配对括号，接受之后就把 `\section{•}` 这类模板写进了
原文。判据不能只问语法引擎：项目自带的
[latex.lang](../../data/resources/language-specs/latex.lang) 给行内 `%` 注释只挂了
`style-ref="comment"`，**不带** `code-context` class，只有 `\begin{comment}` / verbatim /
alltt / lstlisting / minted / R 块 / `\url` / lstinline / mintinline / `\verb` 才带
`no-spell-check code-context`。所以两层缺一不可：

- `%` 注释：`is_in_line_comment(line, offset)`
  （[begin_end_match.py](../../setzer/document/update_matching_blocks/begin_end_match.py)，
  按反斜杠奇偶判定，`\%` 不算注释）。
- 其余字面环境：`document.has_syntax_class(iter, 'code-context')`。

**别用 `no-spell-check` 代替**——命令名、`\label` 参数与数学区都带它，会连坐误伤。也**别用
`'comment'` / `'verbatim'` class**：这两个 class 在本项目的 spec 里不存在。行末的 iter 没有
字符可归属，`_has_syntax_class` 已带「借前一字符」回退，跨行环境由解析器继承状态，无需扫全文。

先例：[bracket_completion.py](../../setzer/document/bracket_completion/bracket_completion.py)
的 `_in_code_context`、[autocomplete.py](../../setzer/document/autocomplete/autocomplete.py)
的 `_in_literal_context`；回归测试
[test_manual_completion_trigger.py](../../tests/python/test_manual_completion_trigger.py) 的
`LiteralContextActivationTest`（真 `GtkSource.Buffer` + 项目 language-specs）。

### 4.13 代码折叠是隐形 tag：跳转前必须展开，否则视图"看起来"已经到位

本项目**不用** GtkSourceView 的 `code-folding`，而是
[code_folding.py](../../setzer/document/code_folding/code_folding.py) 给 buffer 打一个
`invisible=1` 的 tag（`invisible_region`）藏起区块。三个后果：

1. **隐藏集合是 `(starting_line, ending_line]`，不含头行。**
   `_hide_region` 从起始行的 `forward_to_line_end()` 开始打 tag，折叠标题始终可见。
   判"这行看不看得见"要用这个半开区间，别写成闭区间——按头行展开等于什么都没做。
2. **整段隐藏字符塌缩到同一个几何点，位置不可用于判断可见性。** Xvfb + GtkSource
   5.18 实测：折叠 11..20 后，这十行的 `get_iter_location().y` **完全相同**（等于
   隐藏段末端那一行本该在的位置），未折叠行之间仍按行高等距推进。折叠块只要有一部分
   在视口内，那个塌缩点就在视口内，于是
   [document.py](../../setzer/document/document.py) 里 `scroll_cursor_onscreen` 的
   可见性短路把看不见的光标判成"已在视口内"并直接 `return`——症状是**按了跳转键、
   视图一动不动**（书签、Ctrl+L、SynTeX 反查这类按行号落点的路径最容易踩）。
   判可见性只有一个可靠口径：`iter.has_tag(code_folding.tag)`（先例：
   [gutter.py](../../setzer/document/gutter/gutter.py) 画行号时用同一个 `has_tag`
   跳过隐藏行，且其注释早已说明折叠行的 `get_iter_location` 不保证与可见行单调）。
3. **`GtkSource.SearchContext` 会跳过隐形 tag 覆盖的文本，所以搜索与替换压根碰不到
   折叠内容——方向和大家的直觉相反。** Xvfb + GtkSource 5.18 实测：60 行各含同一
   词，未折叠 `get_occurrences_count() == 60`，折叠 11..20 后变成 **50**；对只出现在
   折叠区内的词 `forward()` 直接返回未命中；此时 `replace_all()` 之后展开检查，
   隐藏正文**一字未改**。于是：
   - "全部替换静默改写隐藏正文"不成立，真正发生的是静默**排除**；
   - 计数口径是"可见区内 N 处"，用户不知道还有 M−N 处存在。这条只能说明、不能事后
     统计：摘掉 tag（甚至 `_show_region` + 跑一轮主循环）都不会让 SearchContext 重新
     扫描，被排除的数量测不出来。做法是给计数器挂 tooltip
     （`Search._set_folding_caveat`），而不是 toast——这是常驻前提，不是一次性结果。
   - 搜索路径因此**不需要** `unfold_for_reveal`：命中不可能落在隐藏文本上。

**规则：所有"用户主动跳过去看"的路径一律走 `Document` 上的定位漏斗，不要手搓**
`place_cursor` + `scroll_cursor_*`（历史上 13 条路径里只有构建日志做了展开）：

| 入口 | 用在 |
|------|------|
| `document.reveal_line(line, mode=..., grab_focus=True)` | 已知目标行：跳行、书签、大纲 / TODO / 标签、`\ref`→`\label`、`\begin/\end` 配对、构建日志错误行 |
| `document.reveal_cursor(mode='center')` | 光标已由他人落点：SynTeX 反查（块吸附 + 词级精修之后，**不是**在 `set_synctex_position` 里面） |
| `document.reveal_cursor(mode='onscreen')` | 不移动光标、只把已有光标带到可见处：文件面板双击打开子文件 |
| `document.unfold_for_reveal(start_line, end_line)` | 自带 `scroll_to_iter` 对齐语义、无法套漏斗的路径：Typst LSP 跳转、AI 批注侧栏、PDF 选区映射（**搜索不在其中**，见上面第 3 条） |

另外 `Document.apply_restored_cursor`（会话恢复光标/选区）自己按恢复区间调
`unfold_for_reveal`：这条不走漏斗（它恢复的是 mark 而不是"跳过去"），但不展开的话
用户打开文档会看见"光标停在别处"——滚动到一个塌缩点并不会让隐藏文本变可见。

**顺序不可颠倒：先展开，再落光标，最后滚动。** `buffer.place_cursor` 会同步触发
`notify::cursor-position` → `on_cursor_position_change` → 自动滚动；折叠未解开时那一步
读到的就是塌缩几何。滚动模式（`onscreen` / `center` / `top` / `context`）沿用
`scroll_cursor_*` 四个既有方法，漏斗不自己写滚动；`highlight_section` 留在调用方。

**展开后同步滚动就够，不必上 §4.4 的 tick 判稳机。** `_show_region` 摘掉 tag 后
`scroll_to_mark` 会按新几何重新 validate；§4.4 的 ~100ms 渐进漂移只咬**像素锚定**的
消费者（`popover.set_pointing_to`），那条链自己有 settle loop，且其"锚点矩形一变就
清零稳定计数"的判据天然容忍展开引起的重排。sticky 标题条同理不构成竞态：
`on_folding_state_changed` **同步**置空 `_visibility_cache` 与 `_last_first_line`
（只有重绘走 `_schedule_refresh` 的 idle），而 `get_navigation_reserved_height` 按需
惰性重算，所以"先展开、随后算保留高度"读到的是展开后的结果。

**`cursor_hidden` 守卫是兜底，不是主修复。** 实测（行高 18px、视口 220px，三组折叠
构型）：只有"折叠段足够长、塌缩点落进可见区"那一组会让 `scroll_cursor_onscreen` 的
落点 differ（约 13px），另两组两种实现同结果。也就是说用户报的"计数涨、视图不动"
由漏斗的展开消除，守卫只兜住"光标已被别人放到隐藏行"的窗口（如 `apply_restored_cursor`
展开之前那一步），所以它只需要静态钉桩，不该为它写依赖像素的断言。

**编辑类路径不要展开。** 补全、片段、括号匹配、键入后的 `scroll_cursor_onscreen()`
本来就发生在用户眼皮底下，在这些地方展开折叠等于和用户对着干。

回归测试：[test_code_folding_reveal.py](../../tests/python/test_code_folding_reveal.py)
（真 buffer：隐藏集合口径、区间判据与单行等价、嵌套内层保持隐藏、批量只发一次
`folding_state_changed`；真窗口布局：隐藏段塌缩到同一点、`reveal_line` 之后目标
确实落进可见区并且视口移动过、`mode='top'` 时 `scroll_cursor_to_top` 向 sticky 索取
保留高度发生在展开**之后**、`SearchContext` 确实跳过隐藏匹配且 `replace_all`
不改动隐藏正文）、
[test_fold_aware_reveal.py](../../tests/python/test_fold_aware_reveal.py)（钉住"展开早于
落光标"、各调用点走漏斗、搜索路径**不**接展开、选区模式仍不动光标、
`set_synctex_position` 不滚动）。

**测滚动要钉住视口高度，否则断言随环境翻脸。** 没有窗口管理器时 `Gtk.Window`
直接铺满屏幕，`set_default_size()` 被忽略；`ScrolledWindow` 的
`set_max_content_height()` 还要 `set_propagate_natural_height(True)` 才生效，且它
只影响 natural，不影响 toplevel 拿到的分配。真窗口用例里把滚动区包进一层
`set_vexpand(False)` + `valign=START` 的 `Box`，视口才会稳定等于
`max_content_height`——不然"整篇都装得下、滚动不该发生"会被读成"跳转没生效"。

### 4.14 `modified` 的保存点按**撤销栈位置**判定：会卡 True，也会误判干净

直觉上 `Gtk.TextBuffer` 的 `modified` 像是"内容与磁盘不同"，其实它是"当前撤销栈位置
不等于 `set_modified(False)` 那一刻记录的栈位置"。于是这些真实场景会把标志卡在 True：

```python
b.set_text('one\n'); b.set_modified(False)          # 保存：记录栈位 P1
b.begin_user_action(); b.insert(end, ' X'); b.end_user_action()
b.set_modified(False)                                # 保存：记录栈位 P2
b.apply_tag(tag, b.get_start_iter(), b.get_end_iter())   # 诊断/折叠/高亮：栈位移动
b.undo(); b.undo()                                   # 正文回到 'one\n'
b.get_modified()   # True —— 内容已经等于磁盘，`*` 却不肯灭
```

`apply_tag` 本身不改正文（单独测甚至不进撤销栈、也不会置脏），但它与应用的 500 ms
打字合并组、`begin_irreversible_action` 的整篇写入一起让"栈位"与"保存那一刻"错开，
撤销就再也踩不回那个点。NeoSetzer 保存后必然还会动标签（构建诊断、代码折叠、搜索高亮、
AI 批注、拼写波浪线），所以这条路径是常态而非边角。

**同一个机制也会反向误报。** 撤销只要回到它记录的那个栈位，GTK 就把 `modified` 清成
False——可"栈位对上了"并不等于"内容等于磁盘"：未命名文档压根没有磁盘对照物；基线因
外部删文件、恢复副本写入、换行符目标改变而作废后，磁盘上是另一份内容。这两种情况下
用户全部撤销，标志灭了、关标签不再提示，改动就这么丢了。所以判定必须双向：相等才清，
**无从证明就得补脏**。

**没有可用的纠正手段**：gtksourceview 5.18 / GTK 4.22 的 `GtkSource.Buffer` 只暴露
`get_can_undo()` / `get_can_redo()`，`GtkSource.UndoManager` 与 `Gtk.UndoManager` 都没有
导出到 GI typelib（`change-completed` / `apply-edit` / `change-recorded` 信号查询结果均为
不存在），拿不到栈深度，也就算不出"距保存点还差几步"。

结论：**保存点必须按内容判定**。`Document` 在成功写盘 / 读盘时存一份缓冲区全文基线
（`capture_save_point`），在撤销重做收尾的 idle、500 ms 打字分组计时器与程序化编辑组
收尾（`user_action_group`）三处比对（`_reconcile_save_point`），相等才
`set_modified(False)`——所有消费方都只读 `modified_changed`，改标志即可全线跟随。
四个坑位：

1. 基线取 `get_all_text()` 的缓冲区文本，不取文件字节也不取 `_get_text_for_save()`
   的结果：缓冲区里 `\r` 是**原样保留**的（GTK4 不再把 `\r` 规范成 `\n`），编码后
   的文本永远比不上。
2. 比对要在 `get_char_count()` 预筛之后——它与 `len(get_text())` 口径一致（emoji、
   `\\r`、制表符、空串都验过），能在打字热路径上 O(1) 早退，不取全文。
3. 只能在 idle / timeout 里清标志：`insert-text` / `changed` 的默认处理器收尾时会把
   `modified` 重新置 True，在信号发射过程中改等于白改。
4. 补脏靠闩锁而不是比对：`on_modified_change` 在**无基线**状态下看到标志转 True 就置
   `_dirty_unverified`，对账时发现"标志被清但基线仍缺失"就 `set_modified(True)` 补回。
   `invalidate_save_point` 在已脏时要就地置闩锁——很多调用点先 invalidate 再
   `set_modified(True)`，而 True→True 不发 `modified-changed`，漏了这一步闩锁永远
   建不起来。`set_filename(None)` 必须作废基线，以维持「有基线 ⇒ 有文件名」的不变式。

回归测试：[test_save_point.py](../../tests/python/test_save_point.py)（基线同源、预筛
不取全文、闩锁双向、失败保存不移动基线、reconcile 不碰用户动作组、强制置脏处必须
`invalidate_save_point` 且该门禁自带反向对照、标签页 indicator 同步）与
[test_save_point_undo.py](../../tests/python/test_save_point_undo.py)（**真**
`GtkSource.Buffer`：复现"保存后施加标签 → 撤销回原文 → 标志不灭"、`get_char_count()`
与全文长度在 emoji / `\\r` / 制表符下同口径、CRLF 与重做往返、未命名与基线作废后补脏）。

### 4.15 `GtkSource.Map` 滑块与自滚动：折行不一致时全局比例必错位，勿回写 `map` 的 `vadjustment`

`GtkSource.Map`（5.18）内部是一个**自己也会滚动**的 `Gtk.TextView`：`update_child_vadjustment` 在 tick 里按 `(value / (upper - page)) * (child_upper - child_page)` 改 `map` 自己的 `vadjustment`，而原生滑块位置 `get_slider_position` 用的是全局线性比例 `them_visible_rect.y / them_height * us_height - us_visible_rect.y`（`them_height`/`us_height` 取自两端 `end_iter` 位置）。一旦编辑器与窄 minimap 折行宽度不同（编辑器宽、minimap 约 50px 文字宽），某行在 map 里的 layout y 与编辑器 layout y 不成全局比例，原生滑块会整段偏离编辑器可见行（实测可见行在 minimap `y=437..564`，滑块却画在 `y=281..412`），而按真实行位置画的标记自然也跟着「对不上」。

四条实测边界：

- **不要在 `map` `vadjustment` 的 `value-changed` 里回写它的值去抢滚动控制权**：C 侧 `gtk_text_view_value_changed` / `set_vadjustment_values` 会按 `first_para` 锚点再次写值，与外部纠正叠加造成每帧重排/信号风暴，主循环被高优先级源占满（实测测试主循环卡死超时）。
- **不要拿编辑器实时 `vadjustment.upper` 或未校验行 `y` 当滑块行程分母/总高**：`source_view` 的折行布局是 GTK 惰性 + idle 分块校验的——开启自动换行后初始 `upper` 是估计值（实测某 1500 行混合文档 `ed_width=520` 初值约 6.2 万，idle 校验约 1.4s 后收敛到 99.2 万；`ed_width=1250` 从 8.9 万涨到 40.7 万），滚动或拖拽快速进入未校验区域时 `changed` 不断触发、分母成段跳变；未校验行的 `get_line_yrange` y（含末行 `e_max`）同样随校验上移。一旦缓存/冻结了拖拽 `per_px` 而框顶公式仍读实时 `upper`，框顶就不再等于 `box0 + offset_y`。对照之下，`map` 因被分配全内容高度，其所有行 `get_line_yrange` 已完整校验、跨滚动恒定（但 `map` 自己的 `vadjustment.upper` 估计值仍会跳变，别混用）。GTK4 已移除 `TextIter.forward_display_line`，`GtkSource.View.forward_display_line` 虽可按视图折行走 Pango 断行但全篇 Python 逐行循环是 O(显示行数)（实测 1500 行约 130ms），不能放进逐帧几何计算。
- **不要每帧用瞬时可见区 map 跨度当框高，也不要在 update 里重读实时滑块高度/行程当比例分母**：短行与长段落在窄 map 里折出的显示行数不同（实测同为 16px 高的编辑器逻辑行，在 1pt map 里可占 1px 或 3px，高度比相差约 3 倍），瞬时 `k_bot - k_top` 随可见段落构成来回变（框「呼吸」）；底部 margin 处可见文本跨度还会被 `e_max` 钳小而缩水。分母/框高随滚动变会让同一指针位置算出不同滚动值（反馈抖动、框顶倒退）。
- **取消滚动动画用 `adjustment.set_value(get_value())`**：`scroll_to_iter` 走的是 `gtk_adjustment_animate_to_value`（默认约 200ms 逐帧写值），非动画 `set_value` 会无条件调用 `gtk_adjustment_end_updating` 取消该动画，即使数值不变；`set_value` 不会触发居中或横向对齐（`scroll_to_iter(..., use_align=True, xalign=1.0, yalign=0.5)` 两者都会改）。

**可行结构（线性轨道滑块 + 行位置锚定画布）**：对应到本项目：

1. 隐藏原生 `slider`，自绘全宽视口框，标记与框统一画在**外层视图坐标**（经 `_map_layout_to_view_y` = `origin + scale * widget_y` 换算，`widget_y` 由 `buffer_to_window_coords` 给出）。`_viewport_layout_bounds` 直接把 `visible.y` 与 `visible.y + visible.height` 交给 `_editor_y_to_map_y`（内部夹逻辑行号与行内 `frac`），不再用未校验末行 `e_max` 预钳位。
2. 逻辑行 knots（`get_line_yrange` 的行顶 y）在编辑器 layout y 与 map layout y 之间做**分段线性互逆映射**（`_editor_y_to_map_y` / `_map_y_to_editor_y`），供画布锚定、轨道点击跳转和固定画面框定位使用。
3. `map` 放进 `Overflow.HIDDEN` 的 `_MinimapCanvas`，用自定义 `Gtk.LayoutManager` 把 `map` 从 `(0, 0)` 按**全内容高度**分配（`page_size >= upper`，GTK 自己把 `map` `vadjustment` 钳到 0，`GtkSourceMap` tick 也无法滚动它）。平移与纵向缩放**不在 `do_allocate` 改 `rect.y`**，而由 `_MinimapCanvas.do_snapshot` 用同一 `_map_view_transform()` 施加 `push_clip` + `Gsk.Transform(translate(0, origin).scale(1, scale))`（先 scale 后 translate）再 `snapshot_child`——`map` 自身排版不变、纯滚动不重分配子件，框/标记/字形严格同一映射、零信号回写。
4. **线性轨道模式（`proportional`、长文件 `fill`，`_has_fixed_picture()` 为 False）**：框高取 `_slider_height()`（`_slider_height_cache`：全局平均跨度 `(k_max-k_min) * visible.height / (upper-lower)`，夹到 `[MIN_VIEWPORT_HEIGHT, H]`，只在非拖拽的 `vadjustment.changed` 或 wrap/字号/尺寸模式变更缓存失效时重算，普通滚动 `value-changed` 不重算）；框顶 `top = (H - box_h) * box_frac`，`box_frac` 分母用 `_scroll_value_span()`（拖拽冻结值 > `_value_span_cache` > 实时值），不用未缓存实时 `upper`。画布 `origin = target_top - widget_y(k_top)` 保持浮点不取整，使编辑器顶部可见点 `k_top` 正好画在框顶——框高与框顶轨迹完全稳定/线性，同时框顶行始终对准编辑器可见首行、标记贴合 minimap 行（底边因局部折行差与固定框高允许数行内偏差，且画面与框整体同步平移不撕裂）。
5. **拖动与松手连续性**：按下时冻结 `_drag_value_span`、`_drag_box_height`（取当前缓存值保证按下前后公式分母一致）和 `per_px = value_span / (H - box_h)`，更新公式 `value = start_value + offset_y * per_px`，幂等、回原点精确归零；拖拽期间 `_on_editor_vadj_changed` 不刷新缓存，故即使拖动穿过未校验区触发 `upper` 跳变，`box_top` 仍严格等于 `box0 + offset_y`、框高不变。`_reset_scroll_drag` 先把 `_drag_*` 写回 `_value_span_cache` / `_slider_height_cache` 再清空拖拽字段——松手瞬间公式分母不变、零跳变；随后 150ms 单次定时器 `_on_slider_refresh_timeout` 在无新拖拽时刷新缓存到最新 `upper`（新拖拽按下取消该定时器，`shutdown` 移除）。
6. **垂直大小模式（固定画面分支：`_has_fixed_picture()` 为 True，即 `fit` 恒成立、`fill` 且 `H > C` 短文件拉伸）**：`origin = -scale*widget_y(k_min)`、`scale = min/max(1, H/C)`（`C = k_max - k_min`），画面静止；框仍由 `_viewport_layout_bounds` 经 `_map_layout_to_view_y` 映射紧贴可见行（便于框与标记精确框住画面上的行），拖拽 `per_px` 取 `_box_view_top_at_value` 在 `[lower, lower+value_span]` 上的总行程比值，避免拿 `H - box_h` 近似静止画面行程。注意不要把字号当缩放用（会改字宽与折行），也不要靠 `pixels-above/below-lines` 做 `fit`（间距不能为负，压不到字高以下）。

先例：[overview_map_viewgtk.py](../../setzer/document/overview_map/overview_map_viewgtk.py)；回归测试：[test_overview_map.py](../../tests/python/test_overview_map.py)（窄/宽编辑器折行失配下的框行号对应、框高跨滚动恒定与框顶线性、拖拽精确跟手无倒退且松手无跳变、布局 idle 校验未收敛期拖拽冻结稳定、框像素行与标记像素位置一致、XTest 真实事件流，以及 `fill`/`fit` 的像素级拉伸/缩放与画面静止校验、右键菜单动作链路）。

## 5 事件与动画

### 5.1 手势与修饰键
- 同一手势组内 `GestureDrag` 的 `drag-begin` 先于 `GestureClick` 的 `pressed` 触发；两者可共存，按下时都会收到事件（先例：[gutter.py](../../setzer/document/gutter/gutter.py) 的拖动选行）。
- PyGObject 没有 `Gdk.Event.get_current_event()`；读修饰键用 `controller.get_current_event()` + `event.get_modifier_state()`。
- **触摸板捏合只有 1 个 sequence**：`GtkGestureZoom` 识别触摸板 pinch 时用的是事件自带的 `n_fingers == 2`（`gtk_gesture_zoom_filter_event`），而 `gtk_gesture_get_sequences()` 只登记一个 sequence——Wayland 的 `emit_gesture_pinch_event` 传单个 `GDK_SLOT_TO_EVENT_SEQUENCE(...)`，X11 的 XI2 分支显式传 `NULL`（源码注释 `FIXME make up sequences`）。因此**不要用 `len(gesture.get_sequences()) < 2` 判断「是否双指」**，那会让触摸板捏合恒定被丢弃（先例：ScrollingWidget 的捏合缩放曾因此从未生效）。双指过滤交给手势自己；中心点用 `get_bounding_box_center()`，它对触摸板走 `gtk_gesture_get_point` 返回指针位置，是有效坐标。
- 触摸板与触摸屏手势互斥：`_gtk_gesture_update_point` 在已有另一类设备的点时会直接拒绝新设备，同一次交互内不要混用两套判定。

### 5.2 FrameClock 处理器泄漏

`Gdk.FrameClock::after-paint` 处理器只收 `clock` 一个参数，且 `return False` **不会**断开连接（每帧重入，泄漏）。要自动注销用 `widget.add_tick_callback(cb)`（签名 `(widget, frame_clock)`）。

### 5.3 RevealerTransitionType.NONE 不等于零高度

过渡入口、禁止裸调 `set_transition_type` 及 CI 检查统一见 [ui-guidelines 8.2](../ui-guidelines.md#82-动画)。额外注意：`RevealerTransitionType.NONE` 收起时仍按子控件全高申请尺寸。需要完全收起：Stack 用 `NONE` + duration 0；Revealer 保留滑动 type + duration 0。

### 5.4 系统 GTK 版本号 ≠ PyGObject 绑定可用性

`GtkWidget.set_height_request`（GTK 4.12+）在当前 PyGObject 绑定上不存在（GTK 库 4.22 也没有），调用即 AttributeError。等价写法 `widget.set_size_request(-1, 72)`。**新 widget 方法用前先 `hasattr` 验证。**

同类误判：设置无障碍属性抛 `TypeError` 时先核对调用形状（`update_property` / `update_state` 需要「属性列表 + 值列表」两个序列），不要归因于 PyGObject 版本并用 `except` 吞掉。先例：结构树 `LEVEL` / 展开状态、符号面板名称因此静默失效，实为单值调用。

`Gtk.Widget.translate_coordinates()` 在 PyGObject 上成功返回 `(x, y)` 二元组、失败返回 `None`（gboolean 返回值被折叠成 None），不是 `(ok, x, y)` 三元组；按三元组取 `[2]` 会抛 `tuple index out of range`。先例：[annotation_popover.py](../../setzer/document/ai_annotations/annotation_popover.py) 的 `_adaptive_position`（曾因此崩溃）。

### 5.5 Adw.OverlaySplitView 开合动画会逐帧重排整棵内容子树

Adw 的滑入/滑出不是「只动侧栏」：**侧栏自己保持全宽、被平移并裁剪，但内容列的分配宽度逐帧变化**，于是内容子树每帧重新测量、换行、分配、重绘。1690×990 + 4405 行文档 + PDF 预览实测每帧 update→after-paint 均值 13–15ms（p95 20–40ms），60Hz 勉强、高刷必掉帧；应用自己的 Python 回调只占其中零点几毫秒，**瓶颈是 GTK 的重排，不是 Python**。

**已否决的解法（2026-12-09）：动画期间冻结内容列。** 在 split 与内容之间插一个自定义容器，动画开始前把内容一次性布局成动画结束后的宽度并锚在不动的那条边，水平方向向父级报告最小宽度 0 让 Adw 照旧逐帧分配；每帧工作量确实减半（侧栏 15.2→6.5ms，预览栏 13.3→6.8ms），但**代价是文本不再随动画连续重排，而是在第 0 帧瞬间重排一次**，观感上就是一次明显跳跃（收起时瞬间变宽、展开时瞬间变窄）。冻结与无缝在原理上不可兼得：重排本身是离散的，要省掉逐帧重排就必须把它挪到某一帧集中发生。**要提速只能找不改变观感的减负手段**（例如动画期间抑制 PDF 重渲染这类与文本重排无关的开销），不要动内容列的分配宽度。

若以后仍要尝试类似手法，两个已踩过的坑：`Gtk.Overlay` + `set_size_request` 冻结会产生负宽度分配（`attempt to allocate ... with width -2147481858`），必须自己实现 `do_measure` / `do_size_allocate` 并用 `Gsk.Transform().translate()` 定位子控件；结束判定要用 `add_tick_callback`（见 5.2）加超时兜底，不能只等一帧。

### 5.6 GtkFlowBox 会静默丢弃「指针漂移」的点击

`GtkFlowBox::child-activated` 的判据比想象中严得多，**点击会凭空消失，没有任何日志**：

- `GtkGestureClick` 在指针移动超过 `gtk-dnd-drag-threshold`（默认 **8px**）时调用 `_gtk_gesture_click_stop()` 并发 `stopped`（`gtkgestureclick.c` 的 `gtk_gesture_click_update`）。
- `GtkFlowBox` 的 `stopped` 回调把 `priv->active_child` 置 NULL（`gtk_flow_box_click_gesture_stopped`）。
- `released` 里 `priv->active_child == gtk_flow_box_get_child_at_pos()` 不成立 → **`child-activated` 根本不发**。

对比 `GtkButton`：`click_released_cb` 只判 `gtk_widget_contains(widget, 松手点)`，松手还在按钮上就发 `clicked`，与漂移无关。所以同一根手指点在按钮上，`clicked` 会来、`child-activated` 不来——一个 40px 的图标格子，8px 门槛被越过太容易（触控板轻点、手指抖动、点击时手在移动）。

**写法**：单元格里包着 `GtkButton` 时，用 `GtkButton::clicked` 当鼠标激活主通路，FlowBox 的 `child-activated` 只留给键盘（Space/Enter 走 `gtk_flow_box_child_activate`，与手势无关）。一次干净的点击两条都会来（`GtkButton` 的 `GtkGestureClick` 在 CAPTURE 阶段，先于 FlowBox 的 BUBBLE 阶段手势），必须去重——用极短的（10ms）时间窗把同一次松手合成一次插入。先例：[symbols_page.py](../../setzer/workspace/sidebar/symbols_page/symbols_page.py) 的 `_wire_symbol_button` / `_insert_from_activation`。

同类风险：任何「点击靠 `GtkFlowBox` / `Gtk.ListBox` 的 activated 信号」的入口都会这样丢点击，哪怕子件是按钮也补不回来——要么改走子件自己的 `clicked`，要么接受 8px 门槛。

### 5.7 GTK4 的 `GtkTextBuffer` 不归一化 `\r`，`get_text()` 会把 CRLF 原样还给你

GTK3 时代 `gtk_text_buffer_real_insert_text()` 会把插入文本里的 `\r\n` / `\r` 折成 `\n`，很多人据此以为「缓冲区内部一律 LF，原始换行符只能外部记录」。GTK4 **没有这段代码**：只有 `\n` 算段落分隔，`\r` 是普通字符，原样存、原样回。实测（gtksourceview 5）：

```python
b = GtkSource.Buffer(); b.set_text('a\r\nb\rc\n')
b.get_text(b.get_start_iter(), b.get_end_iter(), True)  # 'a\r\nb\rc\n'
b.get_line_count()                                      # 4，不是 3
```

三个后果：

- **行号与 `\r`**：`get_line_count()` / `get_iter_at_line()` 只认 `\n`，`\r` 所在的「行」不会另起一行，但渲染时可能被当成控制字符画出来。凡是拿缓冲区文本做行匹配、块吸附、diff 归一化的地方，都要自己先 `\r\n|\r|\n → \n`（先例：[blocks.py](../../setzer/document/diff_view/blocks.py) 的 `_normalize`、[prompt_builder.py](../../setzer/ai_fix/prompt_builder.py) 的 `rstrip('\r')`）。
- **保存链路不能假设「缓冲区已归一化」**：`Document._get_text_for_save()` 必须以缓冲区实际内容为准做统一替换，且只能一趟（分步 `replace` 会把 `\r\n` 变成 `\r\r\n`）。统一走 [line_ending.py](../../setzer/helpers/line_ending.py) 的 `convert_line_endings`，别再散写 `replace` 链。
- **单元测试别复刻这份误解**：AST 提取保存逻辑的用例（[test_line_ending.py](../../tests/python/test_line_ending.py)）里，`_FakeDocument.get_all_text()` 返回混入 `\r` 的文本才是真实场景。

## 6 无显示环境与测试

### 6.1 无显示时实例化 Python widget 子类会 SIGSEGV

GTK ≥ 4.14 的无显示环境下 `Gtk.init()` **成功**、`Gdk.Display.get_default()` 返回 `None`、`Gtk.is_initialized()` 为 True，但实例化任何 Python 定义的 GTK widget 子类（`class MyBox(Gtk.Box)`）会在 libgtk 内部 SIGSEGV（`g_object_new → g_type_create_instance` 链），不可捕获。纯 `Gtk.Button` 等非 Python 子类实例化不崩——容易误判成业务代码 bug。

- 测试守卫必须写成「`Gtk.init()` 成功 **且** `Gdk.Display.get_default() is not None`」（先例：[test_agent_terminal_tabs.py](../../tests/python/test_agent_terminal_tabs.py)）。CI 无显示器，这类用例跳过属预期。
- 本地复现 CI 行为：`env -u DISPLAY -u WAYLAND_DISPLAY meson test -C builddir`。

### 6.2 无显示环境可以探查 API

真构造 Banner / ToggleGroup 等 widget 需要显示；无显示环境可 `Adw.Banner.list_properties()` / `dir(Adw.ToggleGroup)` 列属性做 API 断言，不需要起显示。UI 目检的替代流程见 [ui-verification.md](ui-verification.md)。

## 7 SyncTeX 与预览跳转

### 7.1 不要给输入文件类型或根文档加额外门控

反向跳转的 `Input:` 可能来自 `.tex`、`.bbl`、`.bib`、代码清单等非 TeX 文件。只要路径非空，就应走统一的打开/跳转流程；同文件直接跳转，跨文件按工作区、显式根文档或文件名解析。不要重新加入「仅限 `.tex`」或「必须已确定 root」的判断。先例：[builder_backward_sync.py](../../setzer/document/build_system/builder/builder_backward_sync.py)。

### 7.2 解析与文本匹配不能丢掉合法结果

- `synctex view` 的 `h` 等坐标可能为负数，正则要允许负号；`Column` / `Offset` 也可能为负。
- 源码行与 PDF 行比较前做 NFKC 标准化，并统一弯引号、破折号等字符。
- PhiTeX 行号成片错位时，可用 [synctex_line_repair.py](../../setzer/helpers/synctex_line_repair.py) 做模糊匹配；必须保留覆盖率、最低得分和领先第二名的要求，重复行或证据不足时放弃修正，不能猜一个位置。
- `.synctex.gz` 可能晚于 PDF 写入；等待同步文件时要校验 mtime，避免复制到上一轮产物。
- `session where --at` 返回的 origins 已是该源码行的字形并集，不能再按 PDF 提取文本二次筛选。
- viewer 的 `origins` 事件是 `{pages, edits}`：`pages` 只列出"应用 edits 增量后答案仍变了"的页，纯字节偏移平移的页不会出现。`edits` 非空时必须整表作废 origins 缓存（或自己平移并处理跨删除区间的字形），只按 `pages` 清会留下过期字节偏移，Ctrl+点击会跳到错行。

### 7.3 编译附带同步只高亮，显式正向同步才滚动

`set_synctex_rectangles(..., scroll=False)` 只显示高亮，不移动视野，也不发出用于抬起独立预览窗口的 `synctex_forward`。手动编译、自动编译和保存并编译都走这一行为；只有 Shift+F7 / 工具栏的显式正向同步使用 `scroll=True`（F7 仅查看 PDF）。空结果、无目标矩形或 `_scroll_to_rectangle()` 失败时也不应抬窗。回归测试：[test_preview_build_no_scroll.py](../../tests/python/test_preview_build_no_scroll.py)。

### 7.4 源码→PDF 正向同步的落点纵向居中

正向同步跳到 PDF 时，落点应落在**视口高度中点**（`_scroll_to_rectangle(..., center_y=True)`），不要贴顶：贴顶时目标上方没有任何上下文，读者只看到一行孤字，跳完还得自己往下滚才知道落在哪一段。居中后目标上下各留半页。

- `center_y=True` 只管纵向，横向仍走"最小位移滚进视野"（`center=True` 才会连横向一起居中，那是 Diff 导航 / 预览内查找的用法）。
- 文档开头处上方没有内容，纵向居中算出的负偏移由 `scroll_to_position` 夹到 0（目标仍贴顶，属物理上限）；结尾处同理受 adjustment 上界限制。
- 回归测试：[test_preview_dest_scroll.py](../../tests/python/test_preview_dest_scroll.py)（`test_vertical_centered_scroll_puts_rectangle_mid_viewport`）。
### 7.5 多行命中按整块居中，不要只盯第一个盒

一行源码在 PDF 里可能占多行（自动换行的段落、align/多行公式、表格行、item 的长文本），synctex 会返回多个盒；只按第一个盒定位的话，其余行落在视口外，读者只看到一行字。`_merge_hit_rectangles` 先把**首个命中所在页**的所有盒合成一个纵向块（`_scroll_to_rectangles` 再按块居中）。

- 横向保留首个命中的左右边界：横向若也用整块边界，表格行那种横跨整页宽度的命中会把视野拽到块的最右端，原目标行反而滑出画面。
- 只合并同页的盒：跨页命中时长出巨大包围盒，居中后落点会跑到两页之间。
- 回归测试：[test_preview_dest_scroll.py](../../tests/python/test_preview_dest_scroll.py)（`test_multi_line_hit_is_centered_as_one_block` 等）。
### 7.6 跳转要带一小段滚动动画

源码→PDF 的跳转用 `scroll_to_position_animated`（`ScrollingWidget`）而不是瞬移：瞬移会丢掉空间感，用户看不出往哪跳、跳了多远。一小段平滑滚动把过程演出来就够了。

**保持曲线形状，用时长控制速度。** 曾试过给每帧位移加硬上限（限速），结果曲线中段被压成匀速直线，观感像滑轨而不是滚动——硬截断会把曲线形状毁掉。正确做法是：

- 曲线固定 ease-out（起步快、收尾稳），峰值速度是平均速度的 3 倍；
- 时长由「峰值单帧位移」反推：`3 × 距离 / (峰值位移 × 60)`，峰值位移取视口高度的 1/3（至少 260px），时长夹在 0.14s~0.45s。峰值那一帧也只走约 1/3 屏，视觉上连续；跳转要利索，宁短勿拖；
- 每帧位移另留一个宽松硬上限（1.5 视口），只在帧率极低时兜底，正常情况永远碰不到，因此不影响曲线形状；
- 帧率低时动画自动拉长而不是跳帧（每帧仍不超过硬上限），看门狗 timeout 也要按 `距离 / 上限` 额外留时间。

- 动画由 FrameClock 的 tick callback 驱动，与显示器刷新率对齐；只写 adjustment，不重绘画布（GSK 平移已渲染的纹理），开销与惯性减速同量级。
- 「减弱动画」偏好开启时直接落位（等于瞬移）；用户滚轮一动手、或发生缩放（画布几何重建、目标失效）都会立即中止动画。
- 动画进行中若帧回调没跑起来（窗口不可见/无刷新），看门狗 timeout 会兜底直接落到目标，绝不把用户留在半路。
- 惯性减速（`_decel_tick`）与程序化动画必须互斥：两者都写 adjustment，同时跑会互相拉扯。
- 回归测试：[test_scrolling_widget_animation.py](../../tests/python/test_scrolling_widget_animation.py)。

### 7.7 滚动动画的每帧成本：掉帧多半不是位移，是每帧重绘

「跳转动画很卡」的第一反应常是调曲线，实际多数情况是**每帧都在重画整幅画布**。排查顺序（从贵到便宜）：

- **整幅画布重绘**：滚动本身不重绘（GSK 平移快照纹理），但「视口滚出上次绘制范围就补绘」会在快速滚动时每帧触发一次整幅重绘（Python draw + 若干页 cairo 绘制）。跳转动画期间把超扫扩到覆盖整条路径（`_overscan_height`，最多额外 3 个视口），起点重绘一次就够，动画全程纯平移。
- **纹理到达引发的重绘**：动画途中页面纹理陆续到达，每批都立刻重绘 = 每帧重画。动画期间合并成最多每 60ms 一次（`_schedule_anim_redraw`）。
- **页码徽章定位**：徽章坐标只随布局变，不随滚动变。滚动每帧重复 `Gtk.Fixed.move` 会让**画布尺寸**的 Overlay/Fixed 每帧重新布局（长 PDF 上极贵）。位置没变就别动它。
- **命中测试**：`update_cursor()` 在鼠标不在预览上时本就很早返回，通常不是瓶颈。

回归测试：[test_preview_scroll_frame_cost.py](../../tests/python/test_preview_scroll_frame_cost.py)。

### 7.8 编辑器侧高亮淡出要从 tag 的实际浓度起算，不能重乘 accent 原始 alpha

编辑器侧的高亮 tag 建时用降过 alpha 的副本（`_HIGHLIGHT_SECTION_MAX_ALPHA`，0.20）。淡出循环若按 `ColorManager.get_ui_color('highlight_tag_textview')` 的**原始 alpha**（accent 不透明，1.0）重新乘满强度，淡出第一帧 alpha 会从 0.20 突跳到 1.0：肉眼看到「淡橙 → 闪一下特别浓的纯橙 → 消失」。

- 淡出的起点必须是 tag 创建时的浓度，不是主题色的原始 alpha；两者一旦不同步就会出现浓度闪跳。
- 系数沿用 PDF 侧 `start_fade_loop` 的同一条 ease 曲线（编辑器与 PDF 两边手感一致），且不要把系数取整成固定档数（如 `int(... * 20)`）——取整会在淡出过程中留下台阶。
- `get_ui_color` 返回缓存共享引用，不能就地改 alpha；要改色值必须新建 `Gdk.RGBA` 副本（见 §3.2 的取色约定）。
- 回归测试：[test_highlight_fade.py](../../tests/python/test_highlight_fade.py)。

## 8 快捷键解析

### 8.1 accelerator 字符串解析大小写敏感

GTK4 的 accelerator 解析写错不报错、只是永不触发或渲染成空白。标注规则与数据源见 [ui-guidelines 4.5](../ui-guidelines.md#45-快捷键标注)，书写规则如下：

| 规则 | 正确 | 错误 | 后果 |
|------|------|------|------|
| 功能键 keysym 大写 | `F2`、`<Control>F2` | `f2`、`<Control>f2` | 解析返回 `NULL`：键不生效，快捷键窗口该行渲染成空白 |
| 特殊键不带尖括号 | `Tab`、`<Shift>Tab` | `<Tab>` | 解析失败，菜单该列渲染成空白 |
| 字母键小写 | `<Control>s` | `<Control>S` | 能解析，但与 `accelerator_name` 存储格式不一致，冲突检测漏判 |
| 标点用 keysym 名 | `<Control>slash`、`<Control>period`、`<Control>quotedbl` | `<Control>/` | 解析失败 |

校验：[test_shortcut_display_consistency.py](../../tests/python/test_shortcut_display_consistency.py) 钉住默认键位串语法、无重复绑定、注册表对齐与别名齐备。

### 8.2 CAPTURE 抢键会遮蔽控件内置绑定，隐形硬编码键用户无从取消

挂在 `source_view` 捕获相位的快捷键控制器（[shortcut_controller_document.py](../../setzer/keyboard_shortcuts/shortcut_controller_document.py)）与 `on_keypress` 都先于 GtkTextView / GtkSourceView 自己的绑定看到按键，回调返回 `True` 即消费，上游内置行为**静默失效**。上游绑定不在本项目代码里，只能查源码：

- `<Ctrl><Shift>Up/Down` = 按段落扩展选区。`gtktextview.c` 的 `add_move_binding` 在注册 `<Ctrl>Up/Down`（`GTK_MOVEMENT_PARAGRAPHS`）时**连带注册**一份 `modmask | GDK_SHIFT_MASK` 的选择扩展版，光看 `Ctrl+↑/↓` 那一行想不到它顺带占了下拉键。
- `<Alt>Up/Down` = GtkSourceView 的 `move-lines`，`<Alt><Shift>Up/Down` = `move-viewport`。
- 桌面侧：`<Ctrl><Alt>Up/Down` 是 GNOME 的 switch-to-workspace，`<Ctrl><Shift><Alt>Up/Down` 是 move-to-workspace（本机 `gsettings get org.gnome.desktop.wm.keybindings move-to-workspace-down` 可查）。

因此新增箭头键位时，修饰键从少到多的四档里通常只剩一档真空闲，动手前先按上面的表核一遍。

另一类同源的坑是**在按键处理器里硬编码组合键**：它不进 `keyboard_shortcuts` 默认值、不进偏好设置 Keyboard 页、不进快捷键窗口，也不进冲突检测，用户改绑别的动作后它照样抢键，且没有任何地方能看到它。键位一律走 `settings['keyboard_shortcuts']` + `create_and_add_shortcut(shortcuts.get(...))`；确实要固定不可改绑的，登记进 `shortcut_accels.FIXED_SHORTCUTS`（并在 `test_shortcut_display_consistency.HARDCODED_ACCELS` 里出现）。先例：曾有一条 `<Ctrl><Alt>Up/Down` 添加光标的硬编码分支与可配置键同功能同门控，现已删除；门禁 `CaptureKeyConsumptionTest` 会在任何人再写一条地图外的组合键时报出该键串。

## 9 无障碍与主题状态

### 9.1 AccessibleProperty / AccessibleState 的边界

- `LABEL`、`LEVEL`、`VALUE_MIN` / `VALUE_MAX` / `VALUE_NOW` 在 `Gtk.AccessibleProperty`（GTK 4.22 实测存在；`VALUE_*` 较新，取用前用 `getattr` 兜底旧版本）。
- `EXPANDED` 等交互状态在 `Gtk.AccessibleState`，**不在** Property；两者都要求 `update_property` / `update_state` 的序列形式。用 `getattr` 取不到时会得到 None，别让防御分支把「取错枚举」也静默吞掉。
- 自绘可聚焦控件用 `:focus-visible` 画焦点（GTK 4.22 CSS 解析器接受），用 inset `box-shadow` 不改变尺寸。先例：`.split-resize-handle:focus-visible`。

### 9.2 高对比度：GTK 与 libadwaita 是两个开关

- `Adw.StyleManager:high-contrast` **只读**（没有 `set_high_contrast`），由桌面 `org.gnome.desktop.interface:contrast`（GNOME 48+）或 `gtk-theme` 名称决定。
- GTK 侧 `Gtk.Settings:gtk-interface-contrast` 存在且可写（GTK 4.22 实测），应用自定义 CSS 的 `@media (prefers-contrast: more)` 以 GTK 的对比度状态为准。
- 两者可能不一致：实测把 `gtk-interface-contrast` 置 1 时，`Adw.StyleManager.high-contrast` 仍为 False，Adw 组件仍按普通主题渲染。因此「应用自定义 CSS 的 HC 兜底」与「Adw 组件自身的 HC 外观」要分开验证（见 [ui-verification 1.4](ui-verification.md#14-高对比度与无障碍)）。
- 主题色缓存（[ColorManager](../../setzer/app/color_manager.py)）必须同时监听 `notify::dark` 与 `notify::high-contrast`，否则 HC 切换后 Cairo 侧继续用旧色。

## 10 Windows 窗口外观（GTK 原生 CSD 阴影）

### 10.1 结论：GTK4 Win32 自己能画 CSD 阴影，别让 CSS 把 `window` 清零

- 窗口外框（圆角、1px 描边、三段柔和投影）本来就由 libadwaita 的 `window.csd` 画出，GTK4 Win32 后端能完整渲染：CSD toplevel 拿得到 alpha 合成（`gdk_win32_surface_enable_transparency` 走 `DwmEnableBlurBehindWindow` + 空 region），GTK 会按 `box-shadow` 的范围给 surface 四周各让出一圈透明边距，投影、圆角和描边都画在这圈边距里，桌面从圆角外和投影渐变中透出。实测 GTK 4.22.4 / libadwaita 1.9.1（Win11 build 26200）：默认 420×280 的 `Adw.ApplicationWindow`，surface 为 470×330（四周各 25px 边距；应用 UI 缩放 1.5 时按比例放大到 38px/边，1920×1200 内容 → surface 1996×1276）。
- libadwaita 1.9.1 的 `window.csd` 规格（从已安装库的 gresource `/org/gnome/Adwaita/styles/gtk.css` 导出，非猜测）：`--window-radius: 15px`；`box-shadow: 0 0 14px 5px RGB(0 0 0 / 15%), 0 0 5px 2px RGB(0 0 0 / 10%), 0 0 0 1px RGB(0 0 0 / 5%)`；`outline: 1px solid RGB(255 255 255 / 7%); outline-offset: -1px`；`:backdrop` 换成 `0 0 14px 5px transparent, 0 0 10px 5px RGB(0 0 0 / 8%), 0 0 0 1px RGB(0 0 0 / 5%)`。`.maximized` / `.fullscreen` 置 `--window-radius: 0; outline: none; box-shadow: none`，边距随之归零，surface 正好等于工作区（实测最大化后 `win.get_width() == surface.get_width() == 2520×1608`，还原后恢复边距）。GTK 会异步处理外部 `SW_MAXIMIZE` / `SW_RESTORE`，两种路径都实测过。
- 之前 Windows 上「没有阴影、描边、圆角不对」不是 Win32 后端的锅，而是 `data/resources/style_gtk.css` 清分隔线的核弹规则把 `window` 也写进了 `box-shadow: none; border: none; outline: none; background-image: none;`。清完之后 window 自身的三段投影、15px 圆角外轮廓和 1px outline 全没了，只剩一块无阴影的光板（实测 surface 仍留 12px 空边距，420×280 内容 → 444×304）；再叠 DWM（`DwmExtendFrameIntoClientArea` + `DWMWA_WINDOW_CORNER_PREFERENCE=ROUND`）就换成另一套外观：固定的系统圆角、紧贴窗口矩形的系统投影、DWM 自己的 1px 边框——和 GTK 的 15px 圆角 / 19px 柔和阴影 / 内描边都对不上。那张「DWM 方案」（`setzer/helpers/win_frame.py`，commit c65f24b4）已整体回退，Windows 上不再有任何 Win32 窗口外观专用代码。
- 正确做法只有一条：**核弹规则的选择器绝不能包含 `window` 本身**，分隔线交给 `window > headerbar` 及以下的 `headerbar` / `toolbarview` 各层清除；不要给 `window` 写 `box-shadow` / `outline` / `border-radius`，也不要调 DWM 外扩帧或圆角偏好。回归由 `tests/python/test_window_decoration.py` 守住（扫 `style_gtk.css`：不得存在以裸 `window` 为选择器、清 `box-shadow`/`outline` 的规则，且核弹规则块必须保留 `window > headerbar`）。
- 顺手修掉的几何坑：`save_window_state` 以前存 `surface.get_width()/get_height()`（含 CSD 阴影边距），恢复时又用 `set_default_size`（不含边距），等价于每次启动都把窗口放大一圈（1× 时 +50px、1.5× 时 +76px）。现在改存 `main_window.get_width()/get_height()`（窗口自身宽高，与 `set_default_size` 互逆）。实测：1920×1200 内容 → surface 1996×1276 → 关窗写回 1920×1200 → 重启仍 1996×1276。
- 走过、已证伪、别再试的弯路：给窗口补 `WS_THICKFRAME | WS_CAPTION`（`_gdk_win32_adjust_client_rect()` 读 `GWL_STYLE` 调 `AdjustWindowRectExForDpi`，与 GTK 自算尺寸互相顶牛，渲染异常/尺寸膨胀）；`GTK_CSD=0`（对设了自定义 titlebar 的窗口无效）；在 `window` 上自绘 shell + 透明外边距（GTK 已经原生让出边距，多此一举且会引入输入命中、几何换算等一堆特例）。

### 10.2 验收清单（Windows 实机）

- 普通窗口：四角为 libadwaita 的 15px 圆角（UI 缩放时按比例放大），一圈 1px 描边，窗体外是约 19px×缩放 的柔和投影；在浅色桌面与深色桌面、浅色/深色主题、失焦（backdrop）下逐像素对吗（参考 `win_shell_probe.py` 的 GDI 采样，或直接截图量）。
- 最大化 / 全屏：圆角、描边、投影全部消失，内容铺满工作区、四边不留透明缝；还原后恢复。
- 主窗口、帮助窗口、PDF 独立预览、Agent 终端、Diff 窗口、窗口式对话框都走同一份 `window.csd`，逐个确认没有第二套外观。
- 拖到屏幕边缘贴靠、Win+←/→ 贴靠后外观正常（贴靠后的窗口由系统摆放，GTK 仍以普通窗口绘制）。
- 几何：改窗口尺寸 → 关闭 → 重开，尺寸不变（不逐次长大）。
- 分隔线：标题栏与内容区之间不应有横贯窗口的亮线/暗线（`window > headerbar` 及 toolbarview 各层仍被核弹规则清零）。

## 相关文档

- [ui-guidelines.md](../ui-guidelines.md) — 设计规范（令牌、控件语义、打扰阶梯）
- [ui-verification.md](ui-verification.md) — UI 目检与人工验证流程（Xvfb / niri）
- [CONTRIBUTING.md](../../CONTRIBUTING.md) — 测试注册与无显示约定
