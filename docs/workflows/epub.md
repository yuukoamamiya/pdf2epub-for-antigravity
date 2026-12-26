# 高保真 EPUB、MOBI 与 AZW3 翻译

按 [AGENTS.md](../../AGENTS.md) 开工。用 [HTML 模板](../../config_epub.yaml.example) 设置
`pipeline: html`、书名、输入与语言。MOBI 和 AZW3 先由本地转换。
不执行 PDF OCR 或结构润色。按配置独立完成[书目补全](../metadata-enrichment.md)。

## 1. 提取与实体

```text
uv run pdf2epub -c <配置> html-prepare
```

核对 `input.epub` 快照、`compressed_units/`、`mapping.json` 和实体交接。
`package_relative_path` 是解码后的完整 ZIP 成员路径。文件名只是稳定 ID，
不得用 basename 猜页面。旧映射仅在能唯一匹配当前 spine 时迁移。歧义时停止并保留译稿。

按[术语专题](../reference/terminology.md)处理实体 prompt 与 manifest。
默认排除确定的 Index、Bibliography、Copyright 和 Cover，按清单处理其他源文件。
完成单批或分片汇总，正式校验通过后再次准备，使正文和元数据使用当前实体和术语。

```text
uv run pdf2epub -c <配置> html-prepare --resume
```

当前输入、路径身份、源单元和行数预算未变则复用提取缓存，刷新上下文和交接。
新提取的密集单元按完整非空行拆成有序 `.partN.md`，默认每片最多 350 行。
不拆标签行或段落行，不为改分片算法重做当前缓存。

## 2. 正文和书内元数据

读取 `translate-html_subagent_manifest.json`、`translate-html_dispatch_prompt.md`
和当前 worker handoff。按[派发规则](../reference/dispatch.md)执行。
正文待办为空时只检查剩余元数据。实际有极大单元运行时不启动其他任务。

- 正文 worker 按 `assigned_files` 逐个同名写 `translated_compressed/`。合批也不能合文件。
  只译文本节点，非空行 1:1 对齐，行内不增加换行。保留标签、属性、实体、占位符、
  链接、锚点、图片、表格、脚注以及 `<div>`、`<i>` 的数量、顺序与嵌套。
- 元数据 worker 读 `metadata_translation_prompt.md` 和授权来源，整体写 `translated_metadata.json`。
  `original_title`、作者、出版社逐字保留。使用 `translated_title`，保留顶层
  `translated_description` 和 `translated_rights`。只翻译目录显示文本，
  顺序、href、anchor、level 不变。书目补全的候选不直接覆盖这些字段。
- 每片写完后由对应 worker 运行下列单文件校验。退出码为零才报告完成，禁止改源和 mapping。

```text
uv run pdf2epub -c <配置> html-validate --file <文件.md>
```

### 复杂标签反复损坏

只对问题单元执行第一条，将生成的受保护 token 任务交给工作区 Subagent。
检查任务完成后再还原并复验。保留原始压缩单元。

```text
uv run pdf2epub -c <配置> html-skeleton-retry --file <文件.md>
uv run pdf2epub -c <配置> html-skeleton-restore --file <文件.md>
uv run pdf2epub -c <配置> html-validate --file <文件.md>
```

## 3. 全量验收与构建

正文、分片和元数据都就绪后由主 Agent 运行全量校验。

```text
uv run pdf2epub -c <配置> html-validate
```

核对 `translate-html_validation.json`。输入快照、源清单或源哈希变化时重新准备。
缺件、空文件、行数或标签结构变化、元数据保护字段变化和长段未译均须修复。
按[恢复指南](../reference/recovery.md)只重派失效项。通过后按配置完成[译后校对](../proofreading.md)。

```text
uv run pdf2epub -c <配置> build-html-epub
```

- 根据 mapping 按序合并分片并恢复 XHTML，检查 `translation_report.json`、目录与链接。
  只有一种导航格式时另一种可为 `not_found`。已有 NCX 或 nav 更新失败默认记录警告
  并继续打包，请核对导航报告；`--allow-navigation-warnings` 保留为向后兼容可选标记。
- `--allow-partial` 只用于明确的预览，不能交付为正式译本，也不能绕过启用的校对。
- EPUBCheck 是外部 Java 工具。用 PATH 或 `html_translation.epubcheck_path` 指向官方版本。
  `warn` 找不到工具时报告跳过，`strict` 缺失则失败。导航警告放行不代替 EPUBCheck。
- 运行 `uv run pytest -q tests/epub_visual_regression_test.py` 检查项目渲染回归。
  夹具通过不能证明本书实际显示正确。核对成品可打开、导航目标和代表页渲染。
