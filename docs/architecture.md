# pdf2epub 架构与测试导航

本页供维护者查实现、数据依赖和回归测试。要运行一本书，从 [AGENTS.md](../AGENTS.md)
选择[操作流程](antigravity-workflow.md)。改动范围和验收要求见[维护指南](maintenance.md)。

## 从问题定位代码

以下路径相对 `pdf2epub/`。先查产生问题的边界，再沿依赖回溯最近一次有效输入。
各格式复用相同的交接与验证基础设施，格式专有判断留在自己的模块。

| 要回答的问题 | 实现入口 |
|---|---|
| 命令是否存在，选择了哪个 handler | [cli.py](../pdf2epub/cli.py)、[commands/registry.py](../pdf2epub/commands/registry.py) |
| 这本书属于哪条流程，哪些能力适用 | [pipeline_policy.py](../pdf2epub/pipeline_policy.py) |
| 配置如何继承，输出目录如何选取 | [utils/configuration.py](../pdf2epub/utils/configuration.py)、`commands/runtime.py` |
| PDF 阶段次序、CLI 帮助、只读状态 | [workflow_stages.py](../pdf2epub/workflow_stages.py)、`commands/diagnostics.py` |
| 哪种源可用，哪道门阻断下一步 | `commands/sources.py`、`commands/markdown_readiness.py` |
| 谁生成任务和派发计划 | `markdown_handoff.py`、`subagent_runtime.py`、`worker_grouping.py` |
| 哪些证据允许继续、复用或打包 | `workflow_contracts.py`、`validation_receipts.py`、`build_receipt.py` |
| 何时暂停自动复核 | `review_escalation.py`、`subagent_dispatch_recovery.py` |

### 分层

`cli.py` 处理参数、UTF-8 输出和统一错误边界。`commands/` 装配配置、路径和依赖，
调用具体服务并返回退出码。领域代码不解析命令行，不通过调用其他 CLI 拼装业务。
只有调用对应命令才执行外部操作。注册命令或解析文档示例不应触发生产逻辑。

`workflow_contract.py` 保存公开 CLI 清单，`workflow_contracts.py` 提供通用文件合同，
包括原子写入、哈希、相对路径和 schema 判断。二者用途不同。
`state_lock.py` 提供跨平台状态锁。HTML 单元校验和各类 EPUB 构建收据通过
`locked_json_update` 在锁内读取、合并并原子写回，避免并发完成的任务互相覆盖。
文件列表和指纹复用 `utils/inventory.py`、
`utils/fingerprints.py` 等工具，命名与展示分开。

只读诊断由 `commands/diagnostics.py` 组织。`diagnostic_stages.py` 计算阶段依赖和打包状态，
`ebook_diagnostics.py` 检查 HTML 与轻小说的当前证据，`review_diagnostics.py` 汇总复核待办。

### 配置与能力

`base:` 相对声明它的文件解析，递归加载时拒绝循环。单书通常按顶层键替换整个段。
子配置只指定 `mode` 时不能被继承的 `pipeline` 覆盖。解析后校验 OCR、元数据与流程策略。

[公共配置](../config.base.yaml) 为 PDF 翻译和 HTML 提供两个独立继承的默认值。
单书只改语言或校对模型时保留 `translation.argument_map` 和 `proofreading.enabled`，
显式值优先。`require_entities: false` 时不继承论证简报。纯转换、小说和 TeX 不继承两项。
独立旧配置不被改写。模板默认、运行时能力、单书实际值需要分开检查。

`PipelinePolicy` 集中解析别名和能力，未知类型在入口失败。`translation` 映射为
`pdf_translation`，`epub_conversion` 和 `ocr_to_epub` 映射为 `pdf_conversion`。
PDF 阶段排序以 `PDF_WORKFLOW_STAGES` 为准，条件阶段还取决于当前配置和已有证据。

## 一次任务的证据链

| 数据 | 作用 | 失效时看哪里 |
|---|---|---|
| 输入身份、源清单、内容哈希 | 确定本次处理的材料 | 格式入口、路径解析、快照 |
| 父 manifest | 全书统计、角色、分组、待办及上下文摘要 | `markdown_handoff_planning.py`、`markdown_handoff_manifest.py` |
| scoped handoff | 单次 assignment 的读写范围和必要证据 | `worker_manifest.py`、`worker_prompt.py` |
| 目标、单元 checkpoint | 对指定源、目标、上下文的局部证明 | `markdown_validation_checkpoint.py`、各格式校验器 |
| 全量 validation | 确认当前清单全部通过适用门禁 | `validation_receipts.py`、格式专用收据 |
| 构建收据 | 将具体成品与当时输入及决策关联 | `build_receipt.py`、`metadata_package.py` |

### 计划与执行分离

[派发规则](reference/dispatch.md)描述会话与预算。`markdown_handoff_context.py` 归一化已声明的
只读上下文，`markdown_handoff_resume.py` 决定哪些单元需要恢复，
`markdown_handoff_prompt.py` 将结构化数据渲染为提示。`worker_grouping.py` 按章节、
角色和预算装箱，`subagent_runtime.py` 生成最小分配及波次。实际调度仍由操作员执行。

`chapter_identity.py` 与 `pdf_unit_roles.py` 使用稳定身份关联 TOC 和 progress。
先按 `node_id` 对齐，再验证 `index_path`。显式冲突阻断。书目、索引、notes、author_notes
可穿过普通 chapter 继承，其余特殊角色不向下继承。角色和来源进入 assignment 和校验收据。
角色变化后即使连续恢复也须重新验收，不能靠重新生成清单消除 pending。

`subagent_dispatch.py` 管理租约，`subagent_dispatch_recovery.py` 记录限流与恢复状态。
二者无法证明 IDE 会话已结束。生成的 worker prompt 有独立合同测试，
缩短操作文档不改变 prompt 的内容、文件边界或派发机制。

### 校验与恢复

`markdown_subagent_validation.py` 组织校验。`markdown_validation_context.py` 加载路径、
选择范围和前次状态，`markdown_validation.py` 定义内容规则，`markdown_validation_audit.py`
处理逐文件与批次审计，`markdown_validation_state.py` 决定重试与升级。
`markdown_validation_persistence.py` 管理副本、报告和隔离。`review_escalation.json`
独立于 manifest，保留信号与人工决定。操作细节见[恢复](reference/recovery.md)。

- 复用需要源、目标和相关单元上下文一致。全书摘要变化不应令无关单元返工，
  缺少可证明的单元身份时保守扩大范围。只变投影版本和实际内容变化应分开判断。
- 提升成功副本前复查源、目标和上下文快照，暂存字节要与审计哈希相同。
  旧成功字节按内容哈希归档，新副本原子发布。失败不清除可复用的局部证明。
- 单文件校验与全量验收分别建模。全量失败后不能由单文件成功重新认证。
  清单外旧副本在全量成功后退出。只读检查不写验证状态。
- 诊断检查当前证据与上游可达性。打包逐项校验目标，历史无收据成品仅走明确兼容路径。

## PDF 页面到结构稿

[PDF 流程](workflows/pdf.md)覆盖翻译与纯转换共用的源稿链。区别集中在译文准备和交付目标。

### 页面身份、版面与纠错

`commands/ocr.py` 和 `ocr_pages.py` 管理输入与执行。`commands/sources.py` 统一核对
当前 PDF 字节和工作区记录。`ocr_resume.py` 检查逐页产物并恢复队列，
`ocr_preflight.py` 预估次 OCR 耗时并检查预算。
`ocr_backends.py` 及
`ocr/backends/` 隔离后端，`ocr_options.py` 校验配置，密钥由 `local_credentials.py` 读取。
新增后端检查注册、诊断、依赖、身份、侧车和恢复。部署细节见 [DeepSeek](deepseek-ocr.md)。

`pdf_text_probe.py` 仅记录文字层特征。`ocr_progress.py` 记录逐页进度。
`ocr_consensus.py` 对照主次证据，`ocr_anomalies.py` 和 `ocr_note_signals.py` 查异常，
`ocr_review_selection.py` 维护人工选择，`ocr_correction.py` 管理复核交接。
是否强制纠错还要查询当前异常与选页，不能只根据次 OCR 开关判断。

`refine/pdf_evidence.py` 统一判断页面来源和模式，`refine/layout_evidence.py` 统一文本、
坐标与版面事实。插图和脚注分别解释候选，不能在两个模块重复实现来源判断。
[OCR 专题](reference/ocr.md)说明旧 native 证据、共识重算与人工请求失效条件。

### 目录、插图与单元身份

`refine/toc_structure_review.py` 记录页覆盖和候选决定，`refine/heading_ranges.py`
验证绑定和插入区间，`refine/illustration_prepare.py` 形成整页插图绑定。
两条路径并行消费同一页源，`refine/review_recovery.py` 判断可复用性。
`refine/main.py` 合流，`page_merger.py`、`unit_splitter.py` 和 `unit_mapping.py`
负责页面合并、分片和追溯。`boundary_preview.py` 只发出边界提示。

`refine/pagination.py` 和 `toc_sanitization.py` 将印刷页码候选与起始页标题联合核对。
标题清洗保留原值、证据和新旧哈希。`tree_progress.json` 绑定实际页源和规范化树，
记录分片起止跨度。索引按条目边界和专用 token 预算拆分，极短尾片在硬预算内才能合并。

`toc_model.py`、`toc_translation_workflow.py` 和 `toc_navigation.py` 分离节点身份、
文字翻译与阅读导航。节点在结构树中可以存在而不显示在目录中。
标题的物理归属使用源 Markdown 可见文本、实际分片、候选类型和出现次数确定。

- 优先标题候选，即使标题在后续 part。无标题时才用段落。显式 `container_only`
  不消耗同名候选，落到所属文件或首个有内容的后代。
- Markdown 按渲染语义提取可见文本，HTML 不二次解析 Markdown。
  保留转义、代码、数学、上下标和标识符的字面含义。使用 Unicode lower 和空白规范化，
  不扩展为近义匹配。格式容差不改写已存译名。
- `toc_heading_contexts` 对本文件可见标题有约束力。全书概览按预算压缩，仅辅助理解。
  单文件验收先查原始标题绑定，构建再查指定 part、类别、occurrence、count 与最终锚点。
  编号格式回退须排除冲突，只有一侧缺编号时还须去编号后精确且唯一。
- HTML TOC 与 NCX 共用已解析树。保留原有 id，校验文件、fragment 和 XHTML 目标。
  缺少可见标题锚点时阻断，不能凭相似度链接到其他章节。

### 脚注、尾注与润色依赖

[脚注专题](reference/footnotes.md)集中说明判断和复核。以下模块位于 `refine/`。

| 边界 | 关键模块 | 约束 |
|---|---|---|
| 候选与证据 | `footnote_page_scan.py`、`footnote_regions.py`、`footnote_continuation.py` | 页面扫描可提前，单元归属依赖实际 mapping |
| 脚注恢复 | `footnote_handoff_recovery.py`、`footnote_recovery_evidence.py` | 依据原块证据重定位上次成功决定 |
| 脚注候选补充 | `footnote_admission.py`、`footnote_supplemental.py` | 区分截断续块准入与补充任务绑定 |
| 分片与复核 | `footnote_review_packet.py`、`footnote_shards.py`、`footnote_unit_contexts.py` | 只投影授权范围，邻页证据保留 |
| 决定 | `footnote_effective_decisions.py`、`footnote_validation.py` | 绑定候选身份、来源、角色和覆盖决定 |
| 应用 | `footnote_apply.py`、`footnote_edit_plan.py`、`footnote_versions.py` | 重算有效决定，按块定位，失败不认证 |
| 尾注 | `endnote_scopes.py`、`endnote_embedded.py`、`endnote_review.py` | 按章与 occurrence 关联定义、引用和歧义 |
| 审计 | `footnote_result_audit.py`、`footnote_result_review.py` | 对实际物化结果生成精确复核任务 |

单元证据投影必须从当前报告、逐页侧车哈希和 refined mapping 重算。有合法 `part_page_ranges`
时限制到分片，否则保守使用章节范围。成功决定记录所属文件和 OCR 块内容哈希。
块序号变动仅可在所属单元内唯一重定位，歧义或内容变化生成局部复核。
零候选的短路收据绑定候选报告，按适用 schema major 判断，无需重算完整页证据。

`footnote_versions.py` 保留成功版本、变更日志和中断标记。`polish_footnote_semantics.py`
处理语义侧车和回流。任务身份基于源哈希和规范化摘录，改变显示编号不重置预算。
相邻上下文只影响实际投影覆盖的片，完整来源和清单仍须匹配。
脚注只读提示变化不应自动推翻源与边界上下文都未变的已验润色稿。

`endnote_normalization.py` 组织尾注规范化。`endnote_decisions.py` 解析复核决定，
`endnote_references.py` 按作用域匹配和改写引用，`endnote_validation.py` 验证结果。
`endnote_patterns.py` 共享上标、引用和围栏掩码。校验只需识别定义前缀，
应用还要求行尾有内容，不能把两种正则强行合并。

### 正文和 EPUB 构建

`document_roles.py` 与 `special_role_audit.py` 按角色处理保真检查。
普通中文正文密度统计剔除脚注定义和续行，书目与索引另查数字、层级和条目边界。
书目允许等价日期、期号、页码范围和明确卷册语境的数字形式，仍保留数值和范围边界。
索引歧义给源、目标行号和邻项，不自动改写。`special_unit_translation.py`
仅为显式开启且可严格解析的受控单元提供局部映射。

`commands/markdown.py` 编排润色和翻译。`markdown_source.py` 选择源和上下文，
`markdown_checkpoints.py` 保存校验结果并同步清单进度。

`build_epub.py` 选择原稿或译稿及其验证证据。`epub_structure.py` 组织章节和分片，
`epub_rendering.py` 渲染正文、目录与脚注链接。
`markdown_to_html.py` 与 `epub/`
负责 XHTML、脚注和资源。公式优先 Unicode，复杂表达式经 `latex2mathml` 生成 MathML。
`epub/endnote_build_validation.py` 等按来源与 occurrence 核验实际链接去向。
仅验证 ZIP 能打开无法证明引用完整或导航正确。

## 跨流程的翻译上下文

- [术语](reference/terminology.md)由 `glossary.py`、`entity_context.py`、`entity_snapshot.py`、
  `entity_shards.py` 和 `worker_glossary_context.py` 协作。父级保存快照与单元投影哈希，
  worker 只含自身投影。`dynamic_terminology.py` 与 `terminology_memory*.py` 处理复核和发布。
  [补充词表设计](glossary-supplement-design.md)是草案。
- 实体复用依赖最后已验基线。脚注移动仅在结构和 OCR 证据一致、版本链连续、
  备份对应基线、应用日志可精确重建当前源且定义内容相同时机械复用，否则局部复核。
- `argument_map.py` 将全书概述与各文件论证记录附在实体表中。普通、动态和合批投影
  只下发获分配文件的简报。上下文变化参与当前性检查。
- [书目补全](metadata-enrichment.md)由 `metadata_enrichment/` 生成本地证据、检索候选、
  校验决定。`metadata_package.py` 将已确认的实际采用值绑定到构建。身份、字段和封面
  的核验独立于正文翻译状态。
- [译后校对](proofreading.md)从全量验证记录重建输入。`proofreading/inputs.py` 选择证据，
  `reviewer.py` 定义只读外部调用及引文校验，`revisions.py` 合并盲审和逐项复核，
  `service.py` 负责按书加锁、并发、报告链、人工决定与收据。只有启用的译本需要此收据。

## 其他格式

### 高保真 HTML

[HTML 流程](workflows/epub.md)由 `commands/html.py` 编排。下列模块在 `html_translation/`。

- `package_locator.py`、`package_paths.py`、`package_identity.py` 解析 OPF 与 ZIP 身份。
  URI 路径只解码一次，在包内规范化。远程 spine、越界、缺件和重复项阻断。
  非 spine 的远程资源可保留描述，本地不下载。导航保留 fragment。
- `extraction.py`、`compressor.py` 和 `compressed_cache.py` 负责提取、压缩、缓存。
  单元身份来自完整成员路径。TOC 分支按解析后的目标匹配，一个文件归入第一次命中的分支，
  未覆盖文件有独立回退组。密集单元按完整行拆分，构建按原映射还原。
- `translation_validation.py`、`metadata_validation.py` 和 `skeleton.py` 保护正文骨架、
  元数据字段和复杂单元的受保护重试。单文件校验只读取对应映射与单元。
- `validation_identity.py` 统一核对全书清单、重建映射、准备时的实际语言对、上下文与元数据。
  状态和校对检查当前文件，构建在原子替换成品前再次核对源、译文和这些证据。
- `reconstruction.py`、`package_navigation.py` 和 `builder.py` 恢复 XHTML、更新导航并重建包。
  清理旧派生 XHTML，防止残留章节混入。导航异常、EPUBCheck 和视觉回归分别报告。

### 轻小说和 TeX

[小说](workflows/novel.md)使用 `commands/novel.py` 和 `html_translation/novel_extractor.py`，
保护行文、图片标记与元数据。按完整 ZIP 成员路径替换章节，核对实际替换数。
[TeX](workflows/tex.md)使用 `commands/tex.py` 和
`tex_translation/`，将源快照身份、布局、编译结果与每个已验译文哈希分别绑定。
编译失败保留 `last_success` 供恢复，只有相同上下文和匹配的目标字节可复用，失败稿不获认证。

## 测试映射

表中为 `tests/` 下的代表文件。跨阶段变更同时检查上游准备、下游验收和恢复。

| 改动区域 | 回归入口 |
|---|---|
| CLI、配置和工作流 | `workflow_stages_test.py`、`configuration_inheritance_test.py`、`diagnostics_test.py` |
| 文档、示例与链接 | `documentation_contract_test.py`、[工作流检查脚本](../scripts/check_workflow_contract.py) |
| OCR 输入与后端 | `ocr_input_identity_test.py`、`ocr_backend_registry_test.py`、`deepseek_ocr_backend_test.py` |
| 纠错与复核 | `ocr_consensus_test.py`、`ocr_anomalies_test.py`、`manual_ocr_review_test.py` |
| 目录和插图 | `toc_structure_review_test.py`、`toc_reviewed_heading_e2e_test.py`、`illustration_workflow_test.py` |
| 脚注与尾注 | `footnote_*_test.py`、`endnote_normalization_test.py`、`build_footnote_scope_test.py` |
| 派发与限流 | `worker_dispatch_plan_test.py`、`subagent_dispatch_test.py`、`dispatch_recovery_test.py` |
| 验证和状态锁 | `markdown_validation_*_test.py`、`validation_receipts_test.py`、`state_lock_test.py` |
| 上下文与恢复 | `entity_shards_test.py`、`argument_map_test.py`、`dynamic_terminology_test.py`、`receipt_refresh_test.py` |
| 书目与校对 | `metadata_build_integration_test.py`、`proofreading_test.py` |
| HTML | `html_package_identity_test.py`、`html_skeleton_test.py`、`html_translation_validation_test.py` |
| EPUB 成品 | `html_epub_builder_test.py`、`epub_visual_regression_test.py`、`build_epub_only_translated_test.py` |
| 小说与 TeX | `novel_epub_rebuild_test.py`、`tex_resume_test.py`、`tex_compiler_test.py` |
