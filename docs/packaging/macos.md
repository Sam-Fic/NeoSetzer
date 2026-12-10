# NeoSetzer macOS 打包与发布

NeoSetzer 提供 **macOS Apple Silicon（ARM64）** 应用包。正式产物由 GitHub Actions 的 Apple Silicon macOS 运行器构建，文件名为 `setzer_<version>_macos_arm64.zip`。

## 使用发布包

解压 ZIP 后会得到 `NeoSetzer.app`。应用包已包含 NeoSetzer 的 Python 代码、GTK4/libadwaita/GtkSourceView 5 运行时、语言定义、配色、应用资源和翻译，以及 **Adwaita symbolic 图标主题**，无需用户预装 Homebrew、Python 或 GTK。

当前发布包使用临时签名，**尚未经过 Apple Notarization**。首次启动若被 Gatekeeper 阻止，请在系统“隐私与安全性”中确认打开；确认来源可信后，也可以执行：

```bash
xattr -dr com.apple.quarantine NeoSetzer.app
```

## 正式发布

macOS 包不单独创建 Release。请遵循 [Debian 发布流程](debian.md#正式发布)：同步 `meson.build` 与 `CHANGELOG.md`，然后推送匹配的 `v*` 标签。`build-macos.yml` 会生成 `.app`、压缩为 ZIP，并上传到与 Linux 和 Windows 资产相同的 GitHub Release。

工作流会验证应用入口可执行，并检查包内是否存在：

| 路径或资源 | 用途 |
|---|---|
| `NeoSetzer.app` | macOS 应用包。 |
| `share/icons/Adwaita/index.theme` | GTK 主题索引。 |
| 代表性 symbolic SVG 图标 | 防止非 GNOME 平台图标回退失败。 |
| `libgtksourceview-5.0.dylib` 与 `share/gtksourceview-5` | 编辑器运行库、LaTeX 语法和配色；CI 实际加载动态库并调用版本函数。 |
| Python site-packages 与 NumPy | 保证应用和预览模块的启动依赖完整。 |

## CI 运行器

macOS 包固定使用 `macos-15`（Apple Silicon）运行器。

macos-14 的运行器配置（`macos-14-arm64-us-default`）已被 GitHub 下线：tag 触发的任务会在 1 秒内以 `The configuration 'macos-14-arm64-us-default' is not supported` 取消，既不产出资产，也不会有编译错误可看。**不要把 `runs-on` 改回 `macos-14`。**

另一种失败形态是**排队失败**：公共 arm64 runner 容量紧张时，任务排队十几分钟仍分配不到机器，最终以 `The job was not acquired by Runner of type hosted even after multiple attempts` 失败。这不是运行器下线（下线的报错是 1 秒内 `not supported`），直接重跑即可：

```bash
gh run rerun <run-id> --repo Sam-Fic/NeoSetzer --failed
```

一般几分钟内就能拿到机器并跑完。**不要为此改 `runs-on`**——换更新的标签排的是同一个公共 pool，等于把「重跑就好」的偶发问题换成依赖组合未验证的常发问题。

升级到更新的运行器时：

1. 只改 `.github/workflows/build-macos.yml` 的 `runs-on` 一处（构建脚本按 `uname -m` 与 `brew --prefix` 取架构和路径，不绑系统版本）；
2. 同步更新本节；
3. 先在 `master` 上手动触发一次构建（`gh workflow run build-macos.yml --ref master`），确认任务能被调度且打包成功，再随 `v*` 标签发版。

发布包在 macOS 15 环境下用 Homebrew 依赖构建，更旧的 macOS 版本不在验证范围内。

## 本地构建说明

macOS 打包涉及 GTK、PyGObject、libadwaita、Python 运行时和 PyInstaller 资源收集。为避免本机环境差异，**GitHub Actions 是当前唯一受支持的正式构建路径**。开发者如需修改打包逻辑，应直接更新 `.github/workflows/build-macos.yml`，并通过手动触发工作流验证生成的应用包。

## 支持范围与后续工作

| 项目 | 当前状态 |
|---|---|
| Apple Silicon（M1/M2/M3/M4） | 已支持并由 CI 验证。 |
| Intel Mac（x64） | 暂未提供发布包。 |
| Universal 双架构包 | 暂未提供。 |
| Developer ID 签名与 Notarization | 尚未配置；需提供 Apple Developer 凭据后单独接入。 |
