# NeoSetzer 发布流程

每次发布新版本时按以下步骤操作。所有步骤必须按顺序执行，`meson.build`、`CHANGELOG.md`、metainfo 的 `<release version>` 和 Git 标签必须使用同一个版本号。

## 检查清单

### 1. 确认上一版本以来的变更并设置新版本号

```bash
PREV_VERSION=$(git tag --sort=-creatordate | head -1 | sed 's/^v//')
NEW_VERSION=XX  # 替换为本次整数版本号，例如 92
echo "上一版本: ${PREV_VERSION}；新版本: ${NEW_VERSION}"
git log "v${PREV_VERSION}..HEAD" --oneline
```

浏览所有提交，排除 `ci:`、`chore:`（如 `.gitignore`）和 `docs:` 类提交，确定需要写入更新日志的功能、修复和重构。

### 2. 更新 CHANGELOG.md

在 `CHANGELOG.md` 顶部添加新版本条目，格式与历史条目一致：

```markdown
## vXX — YYYY-MM-DD

### 主要改进

- **新增/修复/重构/优化 描述**：详细说明（中文）。

### Improvements

- **feat/fix/refactor/perf**: Description (English).

---
```

**要求**：
- 「未发布」段落可能包含开发过程中的多轮方案。正式发布前按**最终行为**合并同一功能的重复条目，删除已被后续提交推翻的中间方案（例如先加入又移除的降级路径、过滤片或归属展示）；中英文两节同步收敛，不把开发流水账留给用户。
- 中文使用 `**加粗前缀**：描述` 格式（如 `**新增矩阵创建对话框**：...`）
- 英文使用 `**类型**: 描述` 格式（如 `**feat**: Add ...`）
- 类型前缀：`feat` / `fix` / `perf` / `refactor` / `ci` / `i18n` / `docs` / `chore`
- 以 `---` 结尾

### 3. 更新构建版本与 metainfo

```bash
# 将 version: 'XX' 改为本次版本号
sed -i "s/version: '[0-9]*'/version: '${NEW_VERSION}'/" meson.build
```

在 [data/io.github.sam_fic.NeoSetzer.metainfo.xml.in](../data/io.github.sam_fic.NeoSetzer.metainfo.xml.in) 的 `<releases>` 顶部增加：

```xml
<release version="${NEW_VERSION}" date="YYYY-MM-DD">
    <description>
        <p>用一段英文概括本次面向用户的主要变化。</p>
    </description>
</release>
```

日期使用实际发布日期；不要替换或删除历史 release 条目。

同时更新 [setzer/dialogs/about/about.py](../setzer/dialogs/about/about.py) 中 `set_release_notes()` 的条目，改为本次版本面向用户的变化要点（应用内「更新内容」直接读取这里，不会自动跟随 metainfo）。改动后按 [po/README.md](../po/README.md) 重新生成 POT 并同步各语言 po。

### 4. 提交并创建标签

```bash
git add meson.build CHANGELOG.md data/io.github.sam_fic.NeoSetzer.metainfo.xml.in \
  setzer/dialogs/about/about.py po
git commit -m "release: version ${NEW_VERSION}"
git tag -a "v${NEW_VERSION}" -m "NeoSetzer ${NEW_VERSION}"
git push origin master "v${NEW_VERSION}"
```

### 5. 创建 GitHub Release

```bash
# Release 正文顶部固定插入系统要求，避免旧发行版用户下载后才发现装不上
cat > /tmp/release_notes.md <<'EOF'
> **Linux（.deb）系统要求**：Ubuntu 26.04+ / Debian 14+（GTK 4.10+、libadwaita 1.9+）。
> 更旧的发行版无法安装，请升级系统或使用 Flatpak（离线包，不含 TeX，需另装 texlive 扩展）；Windows / macOS 资产为自包含包，无此限制。

---

EOF

# 提取 CHANGELOG.md 中新版本条目作为 Release 正文
python3 -c "
with open('CHANGELOG.md') as f:
    content = f.read()
start = content.find('## v${NEW_VERSION}')
end = content.find('\n---\n', start)
print(content[start:end])
" >> /tmp/release_notes.md
echo "---" >> /tmp/release_notes.md

# tag workflow 通常已自动创建 Release；不存在时才创建，已存在时更新正文。
if gh release view "v${NEW_VERSION}" --repo Sam-Fic/NeoSetzer >/dev/null 2>&1; then
  gh release edit "v${NEW_VERSION}" --repo Sam-Fic/NeoSetzer \
    --title "NeoSetzer ${NEW_VERSION}" --notes-file /tmp/release_notes.md
else
  gh release create "v${NEW_VERSION}" \
    --repo Sam-Fic/NeoSetzer \
    --title "NeoSetzer ${NEW_VERSION}" \
    --notes-file /tmp/release_notes.md
fi
```

### 6. 验证 Actions 通过

```bash
gh run list --repo Sam-Fic/NeoSetzer --limit 5
```

确认以下 5 个 workflow 全部成功：
- Run unit tests
- Build Debian package
- Build Flatpak bundle
- Build Windows package
- Build macOS package

`Run unit tests` 只由 master push、PR 或手动触发，不由 tag 触发；应核对发布提交对应的 master run，或在该提交上手动运行。四个打包 workflow（deb / flatpak / Windows / macOS）由 `v*` tag 触发。

**合规检查**：发布的每个二进制资产都必须带许可证与第三方声明。

- `.deb`：`dpkg-deb -c` 应能看到 `usr/share/doc/neosetzer/{copyright,COPYING,NOTICE}`；`copyright` 是 Debian 格式，`COPYING` 是 GPL 全文。
- Flatpak：app 自身要有 `share/licenses/io.github.sam_fic.NeoSetzer/{COPYING,NOTICE}`，每个第三方模块还要有 `share/licenses/<module>/` 下的许可证文本；CI 的 smoke test 会逐项断言。
- Windows zip / macOS `.app`：应包含 `share/doc/neosetzer/{COPYING,NOTICE}`；Windows 还应带 MSYS2 的 `share/licenses`，macOS 还会带 Homebrew 的 `share/licenses`（若存在）。
- 改动打包流程后，确认对应的 `grep -q` / `test -f` 断言仍然通过；这些断言失败时 workflow 不会上传资产。
- 若新增或移除了第三方组件，同步更新 [NOTICE](../NOTICE)、[AUTHORS.md](../AUTHORS.md) 和 `data/debian/copyright`。

> `Build Flatpak bundle` 产出 `NeoSetzer-<version>-x86_64.flatpak`。它**不含 TeX**：用户首次编译前需自行安装 `org.freedesktop.Sdk.Extension.texlive//26.08`（3–4 GB），发布说明里要写这句。细节见 [Flatpak 打包说明](packaging/flatpak.md)。

> app id 已是 `io.github.sam_fic.NeoSetzer`。Flatpak 用户从 v92（`org.cvfosammmm.NeoSetzer`）升级时不会自动继承沙盒数据，发布说明里必须带上 [flatpak.md](packaging/flatpak.md)「从旧 app id 升级」一节里的拷贝命令；`.deb` / 源码用户不需要。

> 资产丢失或需替换时，可手动触发 [promote-artifact.yml](../.github/workflows/promote-artifact.yml)（`workflow_dispatch`，输入 run id、artifact 名与目标 tag）把指定 run 的 artifact 补传到已有 Release。

> `Build Debian package` 里包含一步「干净的 ubuntu:26.04 容器安装 + 启动」冒烟测试；它失败时不会上传 `.deb`，也不会更新 Release 资产。

> macOS 任务若在 1–2 秒内被取消、提示 `The configuration 'macos-XX-...' is not supported`，说明运行器标签已被 GitHub 下线，改 `.github/workflows/build-macos.yml` 的 `runs-on` 即可，详见 [macOS 打包说明](packaging/macos.md#ci-运行器)。

### 7. 修复失败（如需要）

**最常见的失败原因**：`meson.build` 版本号与 tag 不一致。

```bash
# 修正 meson.build 版本号；若 metainfo 也写错，在同一提交中一并修正
# 提交、更新标签、强制推送
git add meson.build data/io.github.sam_fic.NeoSetzer.metainfo.xml.in
git commit -m "chore: fix release metadata for ${NEW_VERSION}"
git tag -d "v${NEW_VERSION}"
git tag -a "v${NEW_VERSION}" -m "NeoSetzer ${NEW_VERSION}"
git push origin +refs/tags/v${NEW_VERSION} master
```

重新检查 Actions 直到全部通过。

## Nightly 构建

[nightly.yml](../.github/workflows/nightly.yml) 每天 UTC 03:17（也可手动触发）从 master 构建四个平台资产，覆盖 rolling tag `nightly` 的 pre-release：

- 范围：`.deb` 与 Flatpak（Linux `x86_64`）、Windows x64 zip、macOS arm64 zip。
- 资产名固定为 `setzer_nightly_amd64.deb`、`NeoSetzer-nightly-x86_64.flatpak`、`setzer_nightly_windows_x64.zip`、`setzer_nightly_macos_arm64.zip`，每次 `--clobber` 覆盖，不在 release 上堆积旧文件。
- publish 使用 `!cancelled()`：任一平台构建失败仍会上传已成功的资产；Linux 两个缺失才算失败，Windows 缺失只跳过对应文件。
- **macOS 不在主 publish 里**：arm64 runner 排队可能耗时很久，不该阻塞其余平台发布。macOS 由单独的 `nightly-macos` 编排 job 处理（见下），拿到产物后自行上传到同一 release。
- deb 包内版本为 `<meson version>~nightly.YYYYMMDD`，dpkg 排序低于同名正式版，装了 nightly 的用户可以直接升级到正式发布。Flatpak 的 appstream 版本仍是整数，升级靠重新安装 bundle；Windows / macOS 文件名带日期，应用内版本仍是整数。
- 图标与窗口标记：夜间构建以 `-Dnightly=true` 把 [data/io.github.sam_fic.NeoSetzer.Devel.svg](../data/io.github.sam_fic.NeoSetzer.Devel.svg) 安装成标准图标名，并让应用启动时给所有窗口挂 libadwaita 的 `devel` 样式类（标题栏显示斜纹水印）。四个平台的构建命令都传了这个开关：deb / Flatpak 直接传给 meson；Windows 另用 `data/io.github.sam_fic.NeoSetzer.Devel.ico` 作 `setzer.exe` 的文件图标，macOS 另用 Devel SVG 现算 `.icns`。漏传会导致同一次构建里 `.icns` / 启动器图标是 Devel 版、包内 hicolor 图标和窗口标记却还是正式版。
- macOS 仍是 ad-hoc 签名（包内二进制由 CI inside-out 逐个签好，不会报「已损坏」）、未公证，首次打开要在**系统设置 → 隐私与安全性**点「仍要打开」，macOS 15 起右键打开已不再提供绕过入口；Windows zip 未签名，可能触发 SmartScreen。
- `nightly` 是 rolling tag：publish 每晚用 `gh api -X PATCH .../git/refs/tags/nightly`（`force=true`）把它强制移到当次构建的提交上，release 说明里写着构建日期与 commit。**不要改回「固定占位 tag」**：Releases 列表没有置顶功能，顺序按每个 release 的 `created_at` 倒序，而 `created_at` 取的是它指向的 tag 的日期（注释 tag 用 tagger 日期，轻量 tag 用提交日期），tag 不动它就会永远停在创建那天——固定 tag 期间 `nightly` 就夹在 v92 与 v93 之间，之后每发一版还要再往下沉一格。tag 跟着 master 走之后，它的日期每天刷新，条目自然排在最前（GitHub 上同样的做法见 Ghostty 的 `tip` release：`created_at` 随 tag 走、`published_at` 停在 2022 年）。代价：`nightly` 变成移动目标，本地 `git fetch` 会提示该 tag 被改写，`/releases/tag/nightly` 的源码包内容每天跟着变。
- 它始终是 pre-release，不会顶掉 Latest；publish job 有断言防止被误改。
- 计划任务在仓库 60 天无提交后会被 GitHub 自动停用；重新启用即可。
- 失败通常来自上游（Flathub runtime、MSYS2、Homebrew）而不是本仓库提交；GitHub 会把计划任务失败通知发给最后修改该 workflow 的人。

### macOS 重试编排（nightly-macos job）

Apple Silicon runner 是公共池，容量紧张时任务排队十几分钟后以 `The job was not acquired by Runner` 取消，而且这个失败发生在**任何 step 之前**，单次排队的等待窗口由 GitHub 调度器决定、无法配置。nightly 里 `nightly-macos` job 用「反复重新排队」来等效延长等待：

- 主 `publish` 完成后，`nightly-macos` 用 `gh workflow run` 把 `build-macos.yml`（`nightly: true`）**dispatch 成独立 run**，轮询到终态。
- 单轮排队上限 900s（覆盖调度器自己的窗口）；未成功就退避 120s 再 dispatch，最多 12 轮（job `timeout-minutes: 330`）。
- 拿到成功的 run 后，下载 `_macos_arm64.zip` 产物、改名 `setzer_nightly_macos_arm64.zip`、`--clobber` 上传到 `nightly` release。
- macOS 是 best-effort：耗尽重试只发 `::warning::`，**不让整个 nightly 变红**，也不影响已发布的 Linux / Windows 资产。

> 为什么不用 `gh run rerun` 重试：那会连 `nightly-macos` job 自己一起重跑，形成死循环。dispatch 独立 run 才能安全地反复重试。

三个 Linux / Windows 构建 workflow 通过 `workflow_call` 复用（`nightly: true`），不要为 nightly 复制 YAML；macOS 则由 `nightly-macos` 以 `workflow_dispatch` 派发。加平台时给对应 workflow 加 `workflow_call`，再在 nightly.yml 增加 job 和 publish 资产名。

## 常见错误

| 问题 | 原因 | 处理 |
|---|---|---|
| CI 报 `test "$project_version" = "$tag_version"` 失败 | `meson.build` 版本号与 tag 不匹配 | 更新 `meson.build` 版本号，重新打 tag 并强制推送 |
| Release 资产未生成 | tag 未推送或 Actions 未触发 | 确认 `git push origin master "v${NEW_VERSION}"` 成功 |
| CHANGELOG.md 为空或不完整 | 未按格式填写 | 参考历史条目补充 |
