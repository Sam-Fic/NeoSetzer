# NeoSetzer macOS 打包与发布

NeoSetzer 提供 **macOS Apple Silicon（ARM64）** 应用包。正式产物由 GitHub Actions 的 Apple Silicon macOS 运行器构建，文件名为 `setzer_<version>_macos_arm64.zip`。

## 使用发布包

解压 ZIP 后会得到 `NeoSetzer.app`。应用包已包含 NeoSetzer 的 Python 代码、GTK4/libadwaita/GtkSourceView 运行时、资源、翻译，以及 **Adwaita symbolic 图标主题**，无需用户预装 Homebrew、Python 或 GTK。

当前发布包是 **ad-hoc 签名**（`codesign --sign -`，没有 Developer ID 证书），因此**不可能通过 Apple Notarization**。首次启动被 Gatekeeper 拦下是预期行为，不代表包有问题：

1. 双击一次 `NeoSetzer.app`，让系统记下「已阻止」；
2. 打开 **系统设置 → 隐私与安全性**，在「安全性」区点 **NeoSetzer 仍要打开**，验证密码后即可正常启动，之后不再提示。

macOS 15（Sequoia）及更新版本已经取消 Finder 里 Control/右键「打开」的绕过入口，必须走上面这条路。清除隔离属性只作为兜底，别当首选——`xattr -cr NeoSetzer.app` 等于自己关掉苹果对下载来源的检查：

```bash
xattr -cr NeoSetzer.app
```

> 若提示的是「**NeoSetzer.app 已损坏**，无法打开」，那不是 Gatekeeper 放行问题，而是包内有二进制没签上名。这个报错没有任何用户侧绕过入口，请带版本号与系统版本提 issue；CI 侧的守卫见下面「签名」一节。

## 正式发布

macOS 包不单独创建 Release。请遵循 [Debian 发布流程](debian.md#正式发布)：同步 `meson.build` 与 `CHANGELOG.md`，然后推送匹配的 `v*` 标签。`build-macos.yml` 会生成 `.app`、压缩为 ZIP，并上传到与 Linux 和 Windows 资产相同的 GitHub Release。

工作流会验证应用入口可执行，并检查包内是否存在：

| 路径或资源 | 用途 |
|---|---|
| `NeoSetzer.app` | macOS 应用包。 |
| `Contents/Resources/NeoSetzer.icns`，且 `Info.plist` 的 `CFBundleIconFile` 指向它 | Dock / Finder 应用图标。 |
| `Contents/Resources/share/icons/hicolor/`（多尺寸 PNG + scalable SVG） | About 对话框等按标准图标名查找的应用图标。 |
| `Info.plist` 的 `CFBundleShortVersionString` / `CFBundleVersion` | 与 `meson.build` 版本一致；Finder「显示简介」和崩溃报告读这里。 |
| `share/icons/Adwaita/index.theme` | GTK 主题索引。 |
| 代表性 symbolic SVG 图标 | 防止非 GNOME 平台图标回退失败。 |
| Python site-packages 与 NumPy | 保证应用和预览模块的启动依赖完整。 |
| `Contents/Frameworks/libgtksourceview-5.0.dylib` | GtkSourceView 运行库（经 typelib 延迟加载，PyInstaller 看不到）。 |
| `Contents/Frameworks/libpoppler-glib.8.dylib` | Poppler GLib 绑定，PDF 预览同样经 typelib 延迟加载。 |
| `share/Setzer/resources/` | 应用自带的语言定义（`latex.lang` 等）与配色样式，由 `service_locator` 注册为搜索路径。 |
| `share/gtksourceview-5/` | GtkSourceView 的语言定义校验 schema（`.rng`/`.dtd`）与字体；语言定义与配色本身编译在 dylib 的 GResource 里。 |
| 包内每个 Mach-O 都带签名 | 漏签的包在用户侧报「已损坏，无法打开」，且无法绕过；见「签名」一节。 |

## GtkSourceView / Poppler 与 typelib 校验

这两个库不是通过 Mach-O 链接进入进程的，而是运行期由 GObject Introspection
按 typelib 里记录的 `shared-library` 名字 `dlopen` 进内存。PyInstaller 只顺着
链接关系收集 dylib，因此**只拷 typelib 会得到「元数据在、库不在」的包**：应用
能启动，但第一次取 GtkSourceView 版本、建缓冲区或打开 PDF 时抛 `GLib.GError`
退出（issue #17 正是前者）。

打包脚本因此用 PyInstaller 的 `--add-binary` 显式加入两个 dylib（它会接着递归
收集依赖并改写成包内 `@rpath`），用 `--add-data` 补 `share/gtksourceview-5`
的语言定义校验 schema 与字体，然后在签名前做两层检查：

1. 清空 `DYLD_*` 搜索路径后 `ctypes.CDLL` 真正加载这两个 dylib，并调用
   `gtk_source_get_major_version()`——只查文件存在挡不住依赖缺失，也挡不住
   依赖路径没被改写成包内路径；
2. `tools/macos/verify_bundle_typelibs.py` 扫描 `setzer/` 里所有
   `gi.require_version`，逐个读取包内 typelib 的 `shared-library` 字段，确认
   对应文件确实在 `Contents/Frameworks` 里。应用不 require 的命名空间（如
   `Vte`、`GdkX11`）在 macOS 上没有 typelib，会被跳过，不会误报。

macOS 的 `--version` 只打印版本号就退出，不初始化 GTK，所以不能当作启动冒烟；
这两道检查是当前能自动拦住此类问题的最便宜手段。将来新增通过 GI 延迟加载
的依赖时，只要源码里有对应的 `gi.require_version`，就会被第 2 道检查覆盖。

## 签名

包内**每一个** Mach-O 都必须有自己的签名：arm64 内核拒绝加载未签名镜像，
Gatekeeper 在首启时还会检查嵌套代码。漏签的表现不是「无法验证开发者」那种可以
放行的弹窗，而是「已损坏，无法打开」。PyInstaller 的包里有几百个 Homebrew dylib
与 Python 扩展模块，因此 CI 按 inside-out 顺序签名，**不使用 `codesign --deep`**：
Apple 明确说 `--deep` 只签它自己扫得到的文件，并且会把同一套签名参数与
entitlements 套给所有嵌套代码。

顺序见 [build-macos.yml](../../.github/workflows/build-macos.yml)：

1. `tools/macos/verify_bundle_signatures.py --list` 按 Mach-O 魔数（不是按文件名
   后缀猜）列出包内全部二进制，逐个 `codesign --force --sign -`；
2. `find -mindepth 1 -depth` 以 deepest-first 封嵌套 bundle（`.framework` /
   `.bundle` / `.xpc` / 嵌套 `.app`）。当前产物里没有这些，留着是为了以后
   引入 helper 时不会退化成漏签；
3. 最后封 `NeoSetzer.app`；
4. `verify_bundle_signatures.py --check` 复查包内不存在未签名 Mach-O，再跑
   `codesign --verify --deep --strict`（**校验**时用 `--deep` 遍历嵌套代码是
   Apple 推荐的写法，与签名时用 `--deep` 是两回事）。

`.app` 一旦封签就封住了 `Info.plist` 与目录结构，所以 bundle 版本、typelib 校验
都必须早于第 1 步；这条顺序由 `tests/python/test_macos_packaging.py` 锁住。

ad-hoc 签名只解决「签名结构正确」，不改变 Gatekeeper 的结论。将来接 Developer ID
时在这个顺序上补三件事即可：`--options runtime --timestamp`，一份带
`com.apple.security.cs.disable-library-validation` 的 entitlements——包里的
GTK/Poppler/GtkSourceView 来自 Homebrew，运行期由 GI typelib `dlopen`，Team ID 不是
打包者的，开启库校验会直接加载失败（代价是硬化运行时被削弱一档，要在文档里写
清楚）。公证票据用 `stapler staple` 写进 `.app` 内部，随 ZIP 一起分发，不需要改成
dmg / pkg。

## 应用图标

应用图标不在仓库里存 `.icns`，而是构建时从 `data/io.github.sam_fic.NeoSetzer.svg`
（nightly 构建用 `data/io.github.sam_fic.NeoSetzer.Devel.svg`）生成，保证与 Linux /
Windows 包、`metainfo` 用同一份素材：

1. `rsvg-convert` 渲染 1024×1024 PNG（源 SVG 的 viewBox 不是正方形，用
   `--keep-aspect-ratio` 留边而不是拉伸）；
2. `sips` 生成 16/32/128/256/512 及各自 `@2x` 的 `.iconset`；
3. `iconutil` 打包成 `NeoSetzer.icns`，通过 PyInstaller `--icon` 传给 bundle。

`.icns` 不是唯一一处图标身份：包内 `share/icons/hicolor/` 下的 PNG 与 SVG、
`setzer/_build_info.py` 的 `NIGHTLY`（决定窗口是否挂 `devel` 斜纹样式）都由
`meson setup -Dnightly=` 决定。打包脚本的 `NIGHTLY_BUILD` 必须同时传给 meson 和
`.icns` 生成步骤，否则同一次构建会出现「Dock 图标是 Devel 版、About 对话框图标
和窗口标记却是正式版」的错配。

**不要省略 `--icon`**：PyInstaller 缺省时会写入自带的 `icon-windowed.icns`，并把
`CFBundleIconFile` 指向它，用户看到的是 PyInstaller 的默认图标（v92 的 macOS
包就是这样，bundle 里只有 `icon-windowed.icns`）。CI 会校验 `.icns` 文件名与
`Info.plist` 一致。

改图只需改 `data/` 里的 SVG；`.icns` 由流水线现算，不需要提交二进制。macOS 会缓存
应用图标，替换 `.app` 后若 Dock/Finder 仍显示旧图标，执行 `killall Dock`，或把 app
移到别处再移回。

## bundle 版本

`Info.plist` 的 `CFBundleShortVersionString` 由打包脚本在 `codesign` 之前用
`plutil` 写成 `meson.build` 的版本（nightly 带 `-nightly.YYYYMMDD` 后缀），
`CFBundleVersion` 只写数字部分（如 `92`）——带连字符的串不是合法 bundle 版本，
将来接 Notarization 时不该踩这颗雷。两者写完会回读校验。

PyInstaller 的命令行没有版本参数，缺省写 `0.0.0`。应用内的版本号、About 对话框和
更新检查走的是构建期写入的 `setzer_version`，不受这个字段影响；但 Finder「显示
简介」、`system_profiler` 和 macOS 崩溃报告读的是 plist。留 `0.0.0` 的代价是
线上崩溃报告无法对应到具体构建，所以这里对齐。

真要改 app 版本号仍然只改 `meson.build`，不要手改 `Info.plist`。

## CI 运行器

macOS 包固定使用 `macos-15`（Apple Silicon）运行器。

macos-14 的运行器配置（`macos-14-arm64-us-default`）已被 GitHub 下线：tag 触发的任务会在 1 秒内以 `The configuration 'macos-14-arm64-us-default' is not supported` 取消，既不产出资产，也不会有编译错误可看。**不要把 `runs-on` 改回 `macos-14`。**

另一种失败形态是**排队失败**：公共 arm64 runner 容量紧张时，任务排队十几分钟仍分配不到机器，最终以 `The job was not acquired by Runner of type hosted even after multiple attempts` 失败。这不是运行器下线（下线的报错是 1 秒内 `not supported`），特征是该 job 被取消、`runner_name` 为空、零 step 执行。

这类失败已由 workflow 自动重试：tag 发版由 `build-macos.yml` 的 `retry-release-macos` job、夜间构建由 `nightly.yml` 的 `nightly-macos` job，在确认为排队失败后自动 `workflow_dispatch` 独立 run 并退避重排（最多 8 / 12 轮），成功后由新 run 的 `release-macos` 补传 macOS 资产到 Release。只在「没拿到 runner」时重试，真实的编译/打包失败不会自动重跑。自动重试耗尽或需要立即手动处理时，可自行重跑：

```bash
gh run rerun <run-id> --repo Sam-Fic/NeoSetzer --failed
```

一般几分钟内就能拿到机器并跑完。**不要为此改 `runs-on`**——换更新的标签排的是同一个公共 pool，等于把「重跑就好」的偶发问题换成依赖组合未验证的常发问题。

升级到更新的运行器时：

1. 只改 `.github/workflows/build-macos.yml` 的 `runs-on` 一处（构建脚本按 `uname -m` 与 `brew --prefix` 取架构和路径，不绑系统版本）；
2. 同步更新本节；
3. 先在 `master` 上手动触发一次构建（`gh workflow run build-macos.yml --ref master`），确认任务能被调度且打包成功，再随 `v*` 标签发版。

发布包在 macOS 15 环境下用 Homebrew 依赖构建，更旧的 macOS 版本不在验证范围内。
issue #17 报告了 macOS 26 上的启动崩溃（GtkSourceView 未打进包），由上面的
typelib 校验覆盖；除此之外没有在 macOS 15 以外的系统上做人工验证。

## 本地构建说明

macOS 打包涉及 GTK、PyGObject、libadwaita、Python 运行时和 PyInstaller 资源收集。为避免本机环境差异，**GitHub Actions 是当前唯一受支持的正式构建路径**。开发者如需修改打包逻辑，应直接更新 `.github/workflows/build-macos.yml`，并通过手动触发工作流验证生成的应用包。

## 支持范围与后续工作

| 项目 | 当前状态 |
|---|---|
| Apple Silicon（M1/M2/M3/M4） | 已支持并由 CI 验证。 |
| Intel Mac（x64） | 暂未提供发布包。 |
| Universal 双架构包 | 暂未提供。 |
| 包内二进制签名 | CI 按 inside-out 逐个 ad-hoc 签名并复查，签名结构可靠；首启仍需用户在系统设置里放行。 |
| Developer ID 签名与 Notarization | 尚未配置；需提供 Apple Developer 凭据后单独接入，要补的参数见「签名」一节末尾。 |
