# 术语、实体和动态记忆

适用于 [PDF 翻译](../workflows/pdf.md) 和 [HTML 翻译](../workflows/epub.md)。
术语来源的选择、实体表是否已验证、当前文件收到哪些条目是三个独立问题。

## 选表与优先级

```text
uv run pdf2epub -c <配置> glossary-candidates
```

查看 `glossary_candidates.json`。程序只筛格式和语言，不按文件名猜领域。
唯一明确匹配且获准配置时才写 `translation.glossaries`。多候选或领域不清先问用户。
忽略示例、README 和输出快照。不替换旧路径，不自行加载目录中的其他表。

正式外部表使用 schema 2。每个概念直接从 `terms` 取源语言和目标语言，不通过第三语言推断。
跨语言参考表仅由用户显式配置到 `translation.reference_glossaries`。
需要命中的形式写入对应语言的 aliases。参考表只生成 `kind: reference` 提示，
不参与正式优先级，不覆盖权威条目。所有外部表及快照只读。

1. 外部领域固定专名优先于书内固定专名。`person`、`place`、`organization`、`work`、
   `proper_name` 投影为 `fixed_name`，须保持一致。无法解释的冲突先停止。
2. 其次为外部领域术语，再到书内术语和动态记忆。概念默认 `term`，投影为
   `term_reference`，属高权重参考，允许按上下文灵活翻译。短语优先于组成部分。
3. 作品名与概念同形时保留原拼写，分别设置 `match_context` 为 `work` 与 `concept`，
   并给出非空 `disambiguation`。同时命中按语境选义，斜体本身不能定性。
   同语境或别名冲突仍须解决，受控索引无法区分时走普通翻译。

核对 `glossary_selection.json` 的路径、选用状态、源哈希及 `translation_glossaries/`
快照哈希。尊重 `explicit_none`、`unconfigured`。正文和元数据 worker 不读完整参考表。

## 提取和验证实体

PDF 使用已验润色稿执行以下命令。HTML 的首次 `html-prepare` 已生成对应任务，
直接检查实体 prompt 和 manifest。排除项以当前清单为准。

```text
uv run pdf2epub -c <配置> extract-entities
```

- **单批**由工作区 Subagent 依模板完成 `translation_entities.json`。
- **多批**先查看下列计划。按[派发规则](dispatch.md)只发缺失、失效或过期的片。
  每片只读 `entity_worker_handoffs/<摘要>/` 中分配的证据，写自己的 `proposal.json`。
  保持 `metadata.source_files` 和 `metadata.assignment_sha256`，完整复核后设置
  `extraction_complete`。所有提案完成后才运行汇总准备命令。

```text
uv run pdf2epub -c <配置> dispatch-plan --task extract-entities --json
uv run pdf2epub -c <配置> extract-entities-aggregate
```

分片时另开 Reviewer，按 `entity_aggregate_prompt.md` 和 `entity_aggregate_manifest.json`
汇总提案、已有条目和移除项。将 `aggregate_sha256` 复制到最终表的 `metadata.aggregate_sha256`。
提案改变后重新准备并复核汇总。启用[论证简报](../proofreading.md#在实体提取时梳理论证脉络)
时同步填写单元与全书内容。两种模式最后都运行下列校验。

```text
uv run pdf2epub -c <配置> extract-entities-validate
```

成功后 PDF 继续译目录，HTML 再次准备。仅确实无需实体且简报关闭时，
才显式在适用的准备和就绪命令使用 `--skip-entities`，核对清单记录。

## 当前文件的上下文

| handoff | 可用对象 |
|---|---|
| 单章 | 一份 `entries` |
| 大章分片 | `shared_entries` 和本片 `local_entries` |
| 相邻多章 | `files` 中当前文件对应条目 |

相邻章节可共享风格，不得跨章广播条目。`unit_contexts/` 只使用本次投影。
恢复时比较最后已验实体快照和完整源清单。重复准备不推进基线。
纯格式变化可复用，实质变化仅复核变化单元和授权邻接摘录。保留旧条目，没有新增时允许原表不变。
无法证明旧验证及源清单时，旧表仅作提案。

## 动态记忆

`translation.dynamic_terminology.enabled` 默认关闭。仅正文 `translate` 和 `translate-html` 使用。
启用后每次准备或发布前须确认真实会话已停止，按要求传 `--confirm-no-active-sessions`。
`claimed`、`assigned`、`running` lease 都阻断。同级同源形式冲突不得自动选译法。

下例用于 PDF，HTML 改用 `--task translate-html`。可用一致的 `--wave N` 限定波次。

```text
uv run pdf2epub -c <配置> term-memory-review-prepare --task translate --confirm-no-active-sessions
```

worker 候选侧车绑定本次 assignment，默认只覆盖本章。提出全书作用域也只能引用授权文件。
交独立 Reviewer 逐候选、逐受影响译文决定。全书条目须明确批准。
`retranslate_required` 先修译稿。若一致性阻断普通校验，使用上述准备命令加
`--consistency-only-file <文件.md>` 做只读结构检查并交独立复核。

```text
uv run pdf2epub -c <配置> term-memory-publish --task translate --review "output/<书名>/dynamic_terminology/review.json" --confirm-no-active-sessions
```

相对路径从当前目录解析，最终须在本书工作区内，禁止用 symlink 或 junction 绕出。
只读检查不写正式 checkpoint。记忆快照不可原地编辑，后续批准基于父快照生成新快照。
发布后重新运行 `translate --resume` 或 `html-prepare --resume` 并附会话确认，
只发新清单待办，重新完成适用的单文件与全量校验。
