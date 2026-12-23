# OpenCode 仓库维护入口

```text
git status --short
git branch --show-current
```

确认在 `main`，保留既有修改和未跟踪文件，不创建临时分支。
先读[维护指南](docs/maintenance.md)，按[架构与测试映射](docs/architecture.md)定位改动。

- 源码、测试、文档、CI、工具与配置模板可直接维护，不依赖 Antigravity。
- 明确授权的旧 EPUB 或译稿格式修复按[专项规则](docs/maintenance.md#既有产物格式修复)
  在隔离副本中处理，保留原稿和原 EPUB，渲染验收后独立命名交付。
- 新书稿翻译、润色、OCR 和结构语义决定转到 [AGENTS.md](AGENTS.md)。
  不为验证代码调用生产服务或写入书籍工作区。

先复现再修复。按[本地验收](docs/maintenance.md#本地验收)检查实际 diff、
运行适用测试，代码改动执行 DeepSec。交接说明验证证据和未完成项。

**OpenCode 默认不提交。** 用户明确要求时才选择性暂存并提交。
[Codex 的提交规则](codex.md)仅适用于 Codex 维护任务。
任何 push 都需人类另行授权，禁止强推或改写已推送历史。
