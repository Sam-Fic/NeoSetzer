## 变更说明

<!-- 简要描述本次 PR 的目的和改动内容 -->

## 检查清单

- [ ] CI 全部通过（Run unit tests）
- [ ] 如涉及 `.po` 翻译文件改动：
  - [ ] 已运行 `./po/sync-po.sh` 同步至最新模板
  - [ ] `./po/sync-po.sh --check` 全部通过
  - [ ] `po/setzer.pot` 已同步至最新（如改动了可翻译字符串）
  - [ ] 翻译由 AI agent（大语言模型）直接完成，无需人工校对；未使用传统机器翻译引擎（Google 翻译、DeepL 等）
- [ ] 如涉及代码改动：
  - [ ] 新增/修改的功能已测试
  - [ ] 提交信息遵循 Conventional Commits 格式
