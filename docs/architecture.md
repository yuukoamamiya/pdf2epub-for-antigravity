# pdf2epub 架构说明

本文说明仓库当前的代码分层和模块边界，服务于维护、扩展和排查问题。
它不替代执行规范；翻译任务仍以 [`AGENTS.md`](../AGENTS.md) 为唯一执行规范源，
具体操作流程见 [`antigravity-workflow.md`](antigravity-workflow.md)。

## 文档分工

- `AGENTS.md`：给主 Agent 和工作区 Subagent 的强制操作手册，规定权限边界、命令顺序、
  交接方式、失败重试和打包门禁。
- `README.md`：给使用者的项目介绍，说明能处理什么、如何选择流程、需要哪些依赖以及产物在哪里。
- `docs/architecture.md`：本文，记录模块边界、数据契约、依赖方向和可扩展点。
- `docs/antigravity-workflow.md`：记录各阶段的详细交接合同、恢复语义和维护示例。
- `docs/html-translation-improvements.md`：EPUB HTML 路径的专门维护说明。
- `docs/agent-collaboration.md`：跨 Agent 交接指南——当前状态、契约→测试映射、
  已完成批次与遗留 backlog。

修改命令、配置或产物格式时，先改实现和测试，再按上述层次同步文档；不要把维护细节全部
塞进 README，也不要把执行规范只写在维护文档里。

## 1. 总体原则

项目采用“本地确定性处理 + IDE 工作区 Subagent 判断/翻译”的架构：

- Python 负责文件发现、拆分、压缩、合并、校验、哈希记录和 EPUB/TeX 打包。
- 正文翻译、修订、结构判断和术语提取交给工作区 Subagent。可选的外部审校仅报告问题。
- `argument_map.py` 定义可选论证简报。实体提取与提案汇总复用同一份源快照，
  `translation_entities.json` 保存全书概述和按文件索引的简报。单元投影只加本文件的
  `argument`，动态术语投影保留该字段。worker 上下文的 `arguments` 仅覆盖分配范围，
  不把概述或同章其他分片的简报广播给 worker。全量校验比对已验收的实体快照与单元投影。
- `proofreading/inputs.py` 从全量翻译收据和单元术语投影重建校对输入。`reviewer.py` 定义 JSON 输出、
  引文验证和外部 CLI 接口。`revisions.py` 将独立盲审与旧问题核对合并，按严重度和分歧分派。
  `service.py` 负责按书加锁、并发执行、历史报告哈希链、逐项人工决定、修订轮数和全量收据。
  只有 `proofread-run` 启动外部进程。启用时，译文构建还绑定校对收据，原语言 EPUB 不受影响。
  产物与恢复合同见[译后校对](proofreading.md)。
- 源文件、原始输入和已通过校验的中间结果不可被普通流程覆盖或删除。
- manifest、prompt、validation report 和源文件 SHA-256 共同构成可恢复的任务合同。
- 各工作流通过共享契约复用能力，但不直接互相调用另一种格式的业务实现。
- PDF 翻译与纯转换共享源稿准备、polish、校验和 EPUB 构建；流程差异由统一的
  `PipelinePolicy` 声明，不在各 command handler 中重复判断；未知 pipeline 在策略解析时统一拒绝。

## 2. 分层结构

```text
cli.py
└── commands/registry.py             argparse 接线
    └── commands/*.py                命令编排与用户可见返回值
        ├── commands/runtime.py      配置、书名、输出目录、日志上下文
        ├── commands/sources.py      PDF 源稿阶段选择与输入身份校验
        ├── pipeline_policy.py       PDF pipeline 能力和门禁策略
        ├── workflow_stages.py       PDF 阶段顺序的唯一来源（--help 由它渲染）
        └── 领域工作流模块
            ├── refine/              PDF 结构、分页、插图/脚注闸门和单元生成
            ├── html_translation/    EPUB HTML 解析、压缩、校验和重建
            ├── tex_translation/     TeX 项目扫描、编译和源文件解析
            ├── epub/                EPUB 通用构建能力、Markdown→XHTML 和 MathML
            └── ocr/                 页面 OCR 后端、sidecar 和双 OCR 共识

Subagent 合同层
├── markdown_handoff.py              Markdown handoff 编排
├── markdown_handoff_planning.py      源 inventory、统计和批次计划
├── markdown_handoff_context.py       已声明交接上下文的只读归一化
├── markdown_handoff_resume.py        旧 manifest 加载与恢复决策
├── markdown_handoff_manifest.py      manifest 字段组装与目录边界校验
├── markdown_handoff_prompt.py        根据 typed prompt 数据渲染提示词
├── markdown_subagent_validation.py  Markdown 输出校验和 validated staging
├── markdown_validation_context.py   校验路径、选中文件、选项和前轮状态加载
├── markdown_validation_audit.py     Markdown 单文件内容审计和批次汇总
├── markdown_validation_state.py     review 重试与人工升级决策
├── markdown_validation_persistence.py validated staging、报告/checkpoint 和隔离写入
├── markdown_validation_checkpoint.py 临时输出清理和无效目标隔离
├── markdown_validation.py           结构、脚注、双语和特殊标记规则
├── endnote_patterns.py              共享尾注正则与围栏掩码（无内部依赖）
├── special_role_audit.py            书目/索引标记审计（含显式范围、书目日期/期号与行号诊断）
├── document_roles.py                特殊单元角色和参考文献识别
├── entity_context.py               书内实体术语交接和新鲜度合同
├── page_furniture_rules.py          页眉、页脚、页码候选的纯规则
├── pdf_unit_roles.py                PDF 精修单元角色的只读投影
├── toc_translation_workflow.py      PDF TOC handoff、合并和校验
├── batching_service.py              公共批次配置、token 估算和文件批次规划
├── subagent_runtime.py              任务模型选择、scoped worker handoff 和 dispatch 编排
├── subagent_dispatch.py             assignment digest、原子 lease 和冲突检测
└── subagent_safety.py               拒答/免责声明检测
```

`utils/paths.py` 提供不依赖业务策略的书名路径处理；`utils/input_paths.py` 负责输入文件查找；
`utils/configuration.py` 负责 YAML 配置加载及 OCR/pipeline 合法性校验；
`utils/json_response.py` 负责模型响应 JSON 提取、解析与失败留档；
`utils/language_detection.py` 负责 Markdown 集合的语言探测；`utils/filesystem.py` 提供轻量目录操作。
`utils/common.py` 仅为旧调用方保留显式兼容导出；生产模块应直接导入上述职责 owner，避免公共入口
重新聚合不相关职责或让纯路径工具依赖业务策略。

#### 配置继承（`base:`）

`utils/configuration.py` 支持在配置顶层写 `base: <相对路径>`。路径相对**声明它的配置文件**解析，
基文件可以继续声明自己的 `base`，循环继承会以 `ValueError` 明确报错。合并规则是**顶层浅合并**：
除下述两个开关外，书目配置声明了哪个顶层键，就整体替换基文件里的同名键；要只覆盖
`subagent.batching.max_concurrency`，必须把整个 `subagent` 段重新写出。解析完成后 `base`
键不会保留在最终配置中，`validate_ocr_config` 和 `PipelinePolicy.from_config` 仍对合并结果
做原有校验。

公共基配置为 PDF 翻译和 HTML/EPUB 默认开启 `translation.argument_map` 与
`proofreading.enabled`。这两个开关单独继承，只改语言或模型不会关闭它们，单书显式设置优先。
禁用实体提取时不继承论证简报。纯转换、轻小说和 TeX 不继承这两个开关，显式设为 true 仍会报错。
单书声明的 `mode` 可覆盖继承的 `pipeline`。不使用基配置的旧文件不会被自动补写开关。

仓库根目录的 `config.base.yaml` 提取了公共默认值（`pipeline`、`ocr`、`footnotes`、
`subagent.models`/`batching`/`task_models`、`illustration`、`refine`）。两个模板
`config.yaml.example` 与 `config_epub.yaml.example` 已按此方式迁移，只保留书名、输入文件、
语言和少量单书覆盖。注意 `config.base.yaml` 通过 `.gitignore` 的 `!/config.base.yaml`
例外进入版本库，其他 `config*.yaml` 仍是本地私有配置。

其余书目配置**不强制迁移**：现有扁平配置继续有效，`base` 是可选字段。需要缩减重复配置时，
按模板方式添加 `base: config.base.yaml` 并删掉与基文件完全相同的顶层段；若某个段与基文件
只有部分子键不同，应整体重写该段，避免误以为会递归合并。不要跨书目共享含书目特有术语表或
输入路径的配置段，也不要把密钥写入任何 `config*.yaml`。


### 2.1 CLI 层

[`pdf2epub/cli.py`](../pdf2epub/cli.py) 只负责：

- 初始化 UTF-8 标准输入输出和基础日志；
- 创建全局参数和 argparse 子命令容器；
- 调用 `register_command_parsers`；
- 将解析后的参数交给 `run_command()`，由它提供唯一的错误边界：预期门禁失败仍由 handler
  返回非零码，未预期异常打印一行 `类型: 消息` 并返回 1，只有 `--debug` 或
  `PDF2EPUB_DEBUG=1` 才展开 traceback；`KeyboardInterrupt` 返回 130，`SystemExit` 不吞掉。
  handler 自己捕获的失败也通过 `pdf2epub/command_errors.py` 复用同一判定，不再只打印
  `str(exc)` 而丢掉异常类型。

命令注册集中在 [`commands/registry.py`](../pdf2epub/commands/registry.py)。注册模块只
定义命令名称、参数和 handler，不实现业务逻辑。这样新增命令时不会再次扩大 CLI 入口。
注册器只保存 handler 的模块路径和名称，在 argparse 真正选中命令后才导入所属工作流；因此
显示用法或构建参数表时不会加载 OCR、PDF、HTML、TeX 和翻译运行时。

### 2.2 命令编排层

`commands/` 中的模块负责把 CLI 参数转换成领域服务调用，并统一处理配置、日志、错误码
和下一步提示：

- `runtime.py`：提供 `BookCommandContext`、配置加载和输出目录解析。
- `sources.py`：选择原始 `ocr_markdown` 或已验证的 `polished_markdown`；所有 PDF 的翻译、实体提取和打包都必须使用后者。
  它还提供 `validate_pdf_source()`：`ocr-pages` 的输出目录来自配置书名，而 `-i` 只替换
  源路径，因此写命令会先校验后缀与 `%PDF-` 魔数，再把源哈希与本目录已记录的
  `pages/ocr_progress.json`、`pdf_text_probe.json`、`input_original.pdf` 比对；不一致时
  拒绝写入，只有显式 `--allow-source-change` 才放行。
- `ocr.py`：执行唯一允许调用 OCR 服务的入口；启用次 OCR 时只把差异页交给工作区 Subagent
  做视觉纠错。
- `ocr_pages.py`：逐页调度主 OCR 和可选次 OCR，持久化页面 Markdown、HTML、原始 HTML、
  layout sidecar 和共识记录；不把次 OCR 静默写回主 OCR。
- `ocr/backends/chandra.py`：调用 Chandra 原生 layout OCR，保留 block、bbox、图片资产和
  语义脚注；图片 alt 只作为证据元数据，不进入正文 Markdown。
- `ocr/backends/deepseek.py`：渲染单页 PNG，调用独立的多模态服务。按阅读顺序解析
  `ref`/`det`，以 JSON 校验检测框，生成 0–1000 坐标和像素框。主引擎从本地页图裁图，
  次引擎不写主图。sidecar 保留 `raw_text`、原标签和页眉页脚。显式纯 Markdown 模式允许无位置文本。
- `ocr/backends/deepseek_options.py`：离线参数校验与输出配置指纹。主进度和主次 sidecar 以
  `backend_config_sha256` 绑定服务、模型、DPI、输出模式、token 上限及 n-gram 设置，排除凭据和调度预算。
  恢复和离线重建还核对页码、`source_pdf_sha256` 和 `markdown_sha256`。详见[配置指南](deepseek-ocr.md)。
- `ocr_backends.py`：保留历史 VLLM chunk adapter。其 DeepSeek 分支要求显式服务地址。
- `refine/pdf_evidence.py`：统一决定当前页面集合使用旧 `native_text` 版面证据、`single_ocr`
  还是 `two_ocr` 共识，并集中校验共识检查点；脚注和插图阶段不得各自重新解释这个选择。
- `refine/toc_structure_review.py`：生成 `toc_heading_candidates.json` 和
  `toc_structure_review_manifest.json`，固定源页、OCR/layout 证据与视觉证据 allowlist；验证
  `toc_structure_decisions.json` 的逐候选处置、schema-2 节点身份/源范围和逐页覆盖。
  候选清单、review 决定和 TOC 树使用 schema 2。候选行用 `atx_level` 记录源 Markdown 自身的
  ATX 标题级别；该标记是必须解释的标题证据，不是层级或导航身份的证明。全页覆盖必须逐页标注
  `reviewed: true` 及 `visual` 或 `page_text` 证据；`unresolved` 候选、以及已接受单元页码范围内
  未建模且未写明 `reason` 的 ATX 标题候选都会阻断 refine-local。同一节点内已有数字被接受为
  TOC 节点时，夹在已接受数字标题之间的纯文本数字若仍判为 `body_text` 也必须写 `reason`；
  同一父节点下的兄弟必须使用同一逻辑 level。
- `refine/layout_evidence.py`：统一加载 layout sidecar、清理 block 文本和归一化 bbox；它只
  处理几何/文本证据，不包含脚注或插图的语义判断。
- `pdf2epub/commands/refine.py`：编排 TOC、整页插图和脚注的结构闸门；`pdf2epub/refine/main.py`
  负责本地分页和单元合并；`refine.unit_granularity` 为 `leaf` 时每个 TOC 叶子生成单元，
  `top_level` 或正整数 N 在指定深度合并单元，子标题仍由 ownership projection 绑定到父单元
  part 的导航锚点。页内章节
  边界通过 `boundary_info.start_line`/`end_line` 保留，避免把同页标题前的句子误归入新章节。
- `markdown.py`：PDF Markdown 的 polish、translate、readiness 和 validation 编排。
- readiness 对派生源稿使用显式依赖诊断：脚注归一化过期时只报告其哈希/证据根因，
  polish 与实体检查标记为 `blocked_by`，不把级联症状伪装成独立损坏。
- 单次 readiness 检查创建新的原始 OCR 证据快照：每页字节只读取一次，同时解码文本并计算
  SHA-256；异常结果和页面哈希显式传给同次检查中的 policy、纠错新鲜度与源稿选择。快照绑定
  到输出目录，不使用跨命令或模块级缓存；独立调用这些 helper 时仍按原行为自行扫描。
- `page_furniture.py`：已有 PDF 译文的页眉页脚修复交接和校验编排。
- `entities.py`：生成和校验书内实体表 handoff。
- `toc.py`：生成和校验独立的 PDF TOC 翻译 handoff。
- `pdf.py`：校验源稿/译稿并构建 PDF 路径 EPUB。
- `html.py`：编排 EPUB HTML 提取、实体表、正文/元数据 handoff、校验和重建。
- `novel.py`：编排轻小说文本提取、校验和重建。
- `tex.py`：编排 arXiv/本地 TeX 项目准备、校验和编译。
- `glossary.py`：扫描外部术语表候选，并区分权威表与显式选择的跨语言只读参考表；不自动选择模糊候选。外部表使用 schema 2 多语言概念格式，按当前源/目标语言直接投影，不从未提供的语言条目推断译法。改名后的表不提供旧路径别名，使用者需更新本地配置。

PDF 精修的核心领域模块如下：

- `ocr_options.py`：只解析 OCR 配置选项，不依赖后端或流程策略；`ocr_source.py`：统一读取 OCR progress 与旧 probe，progress 是 legacy 来源的权威记录，矛盾元数据阻断，单独的旧 probe 不足以跳过 OCR 门禁。`utils/paths.py` 提供不依赖业务策略的书名路径工具，供 OCR backend 与日志层使用。
- `ocr_consensus.py`：解释 `ocr.secondary.enabled`，生成 `single_ocr`/`two_ocr` 证据模式，
  校验次 OCR 配置、文件哈希和 `ocr_consensus.json` 是否仍对应当前页面集；提供
  `ocr-consensus-rebuild`，在已有两套 OCR 产物完整时离线重算共识而不重新调用后端。
- `refine/illustration_prepare.py`：只做整页插图候选筛选、局部审阅交接、决定校验和哈希绑定；
  不自行判断普通插图是否应该移动。
- `refine/toc_sanitization.py`：只在当前物理起始页同时提供匹配的印刷页码和去掉该数字后的
  正文标题时清洗 TOC 末尾页码；所有候选、证据和源/目标哈希写入
  `toc_title_normalization.json`，证据不足时保留原题名。
- `refine/toc_structure_review.py`：以源页和侧车哈希生成候选、清单及逐候选 review；schema 2
  要求处置独立阿拉伯/罗马/中文数字，并以精确行号投影页码决定。标题范围与布局插入都显式声明，
  当前性、源行范围、页面覆盖或决策矛盾时 fail closed。
- `refine/page_merger.py`：消费已验证的整页插图绑定，恢复“前页半句 → 插图页 → 后页续句”；
  并在 polish 前消费显式 heading bind/insert 与精确 page-number 源行投影。绑定范围按原始行坐标
  一次物化，逐行移除 ATX 标记并保留 inline markup、脚注和作者 ID；所有插入必须绑定布局证据及
  局部检查范围，不按身份字符串或近邻相似标题猜测，也不修改 `pages/`。
  图片及说明随后放回连续正文之后。普通页面边界也会在前后均为未结束的正文块时保守拼接，
  不把完整句子、标题、列表、脚注、图片或表格误合并。视觉 OCR sidecar 中跨至少两页、位于
  页顶的短 `Section-Header` 会按共享坐标归一化和去除有效阿拉伯/罗马页码前后缀后的重复文本作为页眉清除；`Chapter 1`、`Part II`、`Section 3` 等结构编号标题的尾号不作为页码清除。重复签名可由几何合格的 `Page-Header` 或 `Section-Header` 跨页共同确认，但此清理只删除重复的 `Section-Header`。单次出现或几何证据不足的标题保留；
  旧原生文字运行还会根据 page-point sidecar 在页边 5% 内确定性清除 DOI；所有数字页码仍须由当前
  TOC structure review 的精确 `page_number` 行决定删除，几何证据不能单独授权删除数字。它还仅清除
  跨页重复短页眉页脚；TOC 节点起始页的真实标题受精确文本和编号身份保护，嵌套节点同样
  适用；其他页面上的重复页眉仍按候选逐行删除，不会整页豁免。该策略版本参与 refine
  checkpoint，旧合并结果会在 `refine-local --resume` 时重建。原始 `pages/`
  不会被覆盖，sidecar 与页眉归一化策略版本都会参与 refine checkpoint 指纹，使合并规则更新后旧的 `ocr_markdown/` 通过 `refine-local --resume` 重建。
- `refine/footnote_prepare.py`：只编排按页面 layout sidecar 生成脚注候选、结构排除和双 OCR
  比较，不负责页面扫描细节、区域策略、视觉证据或报告持久化；这些职责分别由
  `footnote_page_scan.py`、`footnote_continuation_regions.py`、`footnote_regions.py` 和
  `footnote_report.py` 承担。`footnote_handoff.py` 编排 Subagent manifest、Prompt
  和准备阶段调度，并委托 `footnote_handoff_prompt.py`、`footnote_handoff_visual.py` 和
  `footnote_handoff_recovery.py` 负责提示词组装、视觉裁剪上下文和恢复重定位；
  `footnote_unit_contexts.py` 独立负责稀疏 unit projection 的写入、读取和 freshness 校验。
  projection 使用独立版本，并根据当前 report、精确页侧车路径/哈希索引和 refined unit mapping 重算；
  父 manifest 保留全书 packet freshness，单元 context 只携带本单元的局部证据。旧 projection 要求重新
  prepare/validate，decision 文件保留且仍须通过原语义校验。`commands/markdown.py` 和 validation
  直接调用 context API，不依赖 handoff coordinator。视觉 OCR 先用
  宽松的页底召回地板收集候选，再结合页面自身的内容尾部、相对块间距和独立语义证据决定是否本地接受；
  全书固定的 `bbox[3]` 不再是自动判定条件。标签只能作为辅助证据，不能单独绕过几何条件。它排除
  页眉、页脚、纯页码和引用标签，把连续数字开头块（例如
 `18, 19, 20, 21`）及其相邻续文组织为一个区域；如果数字组已有明确的 `Footnote` 标签，普通
 `Text` 块默认不会被机械回溯，只有同样带脚注标签的相邻块才可作为续文加入；若紧邻上一页已有脚注
 证据，则恢复无编号续文回溯并交给视觉审核，以覆盖跨页的“正文 → 上一脚注续文 → 新脚注”布局。
明确标注的区域首块也不会仅因上方相邻正文触发边界不确定审核。连续数字区向上回溯得到的普通 `Text` 块若
 没有跨页证据或只有低置信度且数字区已有 `Footnote` 标签，只写入 `suppressed_continuation_candidates`
 作为上下文，不触发视觉任务；明确标注、较强连续性和真正的边界冲突仍保留审核。清晰区域由本地接受；边界不清、区域内有未分类
 block、只有连续数字而没有独立证据、正文流延伸到页尾、OCR 证据冲突或几何漏检则生成
 `footnote_visual_audit_manifest.json`，并附页面图和可用的
  区域裁剪图，交给视觉 Subagent。`suspected_missed_count` 对应的可疑漏检会进入
  `audit_candidates`，不再只是静态统计。旧原生文字运行仍使用 PDF 坐标、文本块和字体元数据。
  跨页候选还会写入 `continuation_evidence`，记录上一页最后一个物理脚注、当前页候选前的最近正文块、
  bbox/字号/字体对齐、块间距和句子边界连续性；上一页其他脚注只保留为审计背景，不作为续文匹配目标。候选
  会在“延续上一页脚注”与“当前页正文”两个假设之间做无外部模型的保守词汇连续性比较；正文块内保留的
  `<sup>…</sup>` 引用是强正文信号。只有普通 `Text` 块的正文假设明显胜出时才降为
  `suppressed_continuation_candidates` 上下文，不会自动移动；脚注假设胜出或比较不分明时仍由 Subagent
  决定。中/高置信度且最后一个物理脚注的文本未明显闭合时，本地可生成 `footnote_continuation` 决定；最后一个
  脚注已闭合或证据不足的候选仍由 Subagent 决定。上一页脚注编号是否唯一不参与自动判断，因为单个脚注可能
  跨页，多个脚注时也只有物理上最后一个脚注具备自然续接位置。视觉审核必须以整页图判断整体边界，区域裁剪图只
  用于放大细节。
  `footnotes.auto_accept` 是两种来源共用的区域级本地接受策略；双 OCR 模式比较主/次候选差异，
  并把次 OCR 的连续物理行合并成一个 secondary-only 复核窗口。`resolve_footnote_options()` 集中
  处理配置默认值和 CLI 覆盖。它不直接改写 Markdown，也不把引用推断成脚注。
`footnotes.mode` 可设为 `auto`、`footnotes`、`endnotes_only` 或 `disabled`，默认 `auto`。
显式值直接生效；`auto` 由 `resolve_effective_footnote_mode()` 读取
`ocr_markdown/tree_progress.json` 的 `book_metadata.footnote_mode`，再回退到
`toc_tree.json` 顶层 `footnote_mode`，都没有有效值时才回退 `footnotes`。
`endnotes_only` 跳过页面脚注提取，但仍归一化 typed Notes；`disabled` 才原样生成后续阶段使用的源稿。
`footnote_candidates.json` 同时记录 effective `footnote_mode`、配置态
`configured_footnote_mode` 和 `footnote_mode_source`（`config`/`toc`/`default`）。
候选、决定校验、materialize 和 status 阶段都用当前 effective mode 比较 checkpoint；
TOC 的 `footnote_mode` 变化导致 effective mode 改变时视为 stale，必须重跑
`footnote-prepare → footnote-validate → footnote-apply`。
Footnote normalization schema 7 originally changed how non-footnote superscripts are
classified. Schema 8 now also changes HTML visible-text matching and entity provenance.
Existing schema 1–7 normalization checkpoints are stale and must be regenerated with `footnote-prepare → footnote-validate → footnote-apply`,
then checked with `polish-validate`. If normalized source hashes change, inspect
translation readiness and revalidate affected translation units before
packaging; this rules-only upgrade does not require OCR again.
脚注匹配使用 `pdf2epub/footnote_keys.py` 中的 dependency-free marker codec：打印标签与内部安全 key
分开记录，数字/圈号保持数字别名，特殊符号和明确上标字母采用独立 key；读者显示层不暴露重复编号
所用的内部 occurrence suffix。候选中的 `layout_scope` 仅为几何提示；同一 key 跨空间 lane 时必须经
`marker_context` 唯一绑定正文引用。裸 `a)`、乘法符号或 Markdown 强调不会自动升级为脚注标记。
集中 typed Notes 的特殊标记路径只接收成对的显式上标定义/引用；通用文字行不进入该匹配器。
TOC 中标记为
  `toc`、`notes`、`bibliography`、`index`、`author_notes`、
  `catalog`、`ad`、`copyright`、`frontmatter`、`metadata` 或 `cover` 的单元也不会进入
  页面脚注候选。
- `refine/footnote_options.py`：集中维护脚注模式、默认阈值、CLI/config 覆盖解析和
  `auto` → effective mode 的只读解析；候选、校验和 materialize 阶段共享同一个不可变
  选项对象，避免各阶段各自解释配置。该模块只读取 TOC/进度元数据，不扫描页面。
- `refine/endnote_scopes.py`：从 `toc_tree.json`、`ocr_markdown/tree_progress.json` 和
  当前 Markdown 构建只读的按章 scope 目录。顶层单元使用 `u<unit_order>`，后代使用
  `u4c1`、`u4c1c2`；正文只按 Markdown 标题行切分 span。Notes 标题可以是 Markdown
  标题，也可以是独立短行（1..120 字符、前后为空行/文件边界、非编号定义且不以句末标点
  结尾），两者都通过剥离 `Chapter N:`/`N:`/前导 `N.` 后的标题变体匹配回正文 scope。
  `Notes to Chapter N` 等页眉和未匹配标题保持当前 scope；歧义标题只记录，不猜测。
- `refine/endnote_review.py`：只收集前一行为非空、非句末标点且非 Markdown 标题的
  numbered punctuation 定义行（`N.`、`N)`、`N：` 等，可带 OCR 产生的可选
  `-`/`*`/`+` 列表标记），写
  `endnote_definition_ambiguities.json`，并校验 Subagent 在
  `endnote_definition_decisions.json` 中为每条歧义给出的 `definition`/`continuation`
  决定。`N text` 日期续行、Markdown/HTML 定义和 scope 识别不进入该队列；缺失、重复、
  多余或 `review_required` 决定都视为未解决并阻断。
- `refine/endnote_normalization.py` 与 `refine/endnote_embedded.py`：前者处理 `type: notes` 单元中的集中尾注定义及普通单元
  上标引用的确定性归一化，后者负责非 `notes` 章节单元内嵌 `## Notes`/`## Note` 区块的分段扫描与混合注释
  归一化（当编号跨章重复或与既有 `[^k]:` 页底脚注冲突时自动改写为 `fnc-ch<idx>-<key>`，
  并在 `endnotes` 报告中记录 `embedded_note_files`；两类来源均无定义时返回 `not_applicable`），
  同时提供构建前的残留检查；不参与页面脚注候选识别。存在重复
  打印编号时，它消费 `endnote_scopes.py` 的目录，只把需要去重的 key 改写为
  `fnc-<scope>-<number>`（第 N 个定义再加 `-oN`），并支持“外层页计数器 + 内层真实
  注释号”的双层编号判定。后代 scope 的引用在本 scope 无定义时向最近祖先 scope 查找同一
  key；恰好一个祖先有定义时继承其 note pool 并写入 `inherited_reference_scopes`，多个祖先
  都有定义时 fail closed。无 scope 目录或无重复 key 时保持原有全局行为。明确的 numbered
  punctuation 定义仍由本地接受；边界歧义行必须带已校验的 `definition`/`continuation`
  决定，`continuation` 不创建定义，未决定时在错误中给出 `file:line` 并 fail closed。
- `refine/footnote_consensus.py`：只读取当前双 OCR 共识中的视觉复核页并解析匹配的次 OCR
  sidecar 路径；不决定候选，也不绕过 `pdf_evidence.py` 的 freshness 闸门。
- `refine/footnote_page_scan.py`：统一 primary/secondary OCR 的区域扩展、孤立续注召回、跨页
  评分与候选排序，并返回带类型的扫描结果；来源信任和复核要求仍分别处理，不写最终脚注角色。
- `refine/footnote_polish_review.py`：把 polish semantic issues 映射到唯一的当前 OCR block，生成
  精确页图复核任务；映射不唯一或证据过期时记录 stale finding，不扩大到整页或整单元。
- `refine/footnote_continuation_regions.py`：只负责连续数字区域的几何识别、相邻块回溯和
  续文候选扩展；不评估跨页语义、不写 Markdown，也不决定最终脚注角色。
- `refine/footnote_effective_decisions.py`：按精确 page/source/block 地址索引候选，并编译带 provenance
  的有效决定集，`footnote_validation_audit.py` 复用同一索引规则，避免 validate 与 apply 对重复候选地址理解不一致。
- `refine/footnote_report.py`：汇总跨页窗口、视觉页面/区域证据、统计和哈希快照，并原子写入
  `footnote_candidates.json`；不重新扫描 sidecar 或推断脚注语义。
- `refine/footnote_contracts.py`：集中维护决定角色和可移动角色集合，供准备、校验和应用阶段
  共享；不依赖准备编排模块，避免契约层反向导入业务流程。
- `refine/footnote_apply.py`：只消费已验证的脚注决定，按完整 TOC `unit_id` 合并脚注到单元末尾，
  保留 `citation`、`bibliography` 和普通正文原位。次 OCR 独有脚注必须带显式文本、来源单元
  和 `primary_disposition`；主 OCR 重复块只有在明确列出 `primary_block(s)` 时才会删除，重复
  编号引用无法唯一定位时阻断而不猜测。章节定义转换、normalized unit 原子持久化/inventory
  和成功 checkpoint 写入由独立 helper 承担；apply 编排不复制这些持久化合同。
- `refine/footnote_matching.py`：集中处理 sidecar block 到 Markdown 源文的安全定位、文本变体和
  非重叠编辑区间；统一提取普通块与列表项可见文本，inline HTML 连写、块级标签分隔，且实体解码保留
  原文偏移。含尖括号实体的块仅用保留实体编码的候选定位，无法证明源跨度时阻断；不读取工作流状态，
  也不执行脚注物化。
- `refine/footnote_status.py`：集中计算脚注归一化 checkpoint 的哈希和 freshness 状态；不依赖
  apply/prepare 编排，供命令层和 readiness 诊断复用。
- `refine/footnote_result_audit.py`：纯函数生成归一化结果审计与待复核证据，不读取工作区文件、不验证审核提交。`audit_footnote_result()` 只做编排；源稿侧的截断定义、跨页注释边界和编号序列分别由 `_audit_truncated_definitions()`、`_audit_cross_page_note_boundaries()`、`_audit_note_numbering()` 负责（编号审计通过 `printed_label_from_key()` 解码 `fnm-*`/`fnc-*` 内部 key 并按物理段顺序检查递增/复位），归一化稿侧由 `_audit_normalized_targets()` 配合 `_TargetAuditContext` 负责，并将真实来源标注为 `origin: "normalized_target"` / `"source_markdown"` 及绑定 `evidence_target_sha256`。目标侧尾注豁免按 `chapter_id` 限定作用域，仅收集已确认 `Notes` 区块/单元内的定义并显式排除 `expected_by_target_key` 中被移动的页底脚注；注释边界污染检查按 `(target_file, output_key)`（基于 `expected_by_target_key`，或仅传 `resolved_blocks` 时回退其 `file`）隔离并保持既有 finding 身份、task_id 与 evidence 哈希稳定。
- `refine/footnote_result_review.py`：读取当前源/归一化稿、sidecar、页图和图像 manifest，验证 scoped result review 的地址、决定及 evidence freshness；当 `footnote_normalization_attempt.json` 记录了失败回滚快照目录 `attempt_evidence_dir` 时，通过 `resolve_audit_target_dir()` 从该快照而非已回滚的 `footnote_normalized/` 核对 `evidence_target_sha256` 与截断定义上下文，并把 `confirmed_footnote` 保留到后续 `footnote-prepare` 验证范围。

按章尾注 scope 是归一化用的派生数据，没有独立 scope 文件；其事实嵌入
`footnote_normalization.json` 的 `endnotes` 报告。`footnote_apply.py` 在生成
`footnote_normalized/` 前加载 `toc_tree.json` 和 `ocr_markdown/tree_progress.json`；
缺少 TOC 或 scope 构建失败时，如果 Notes 仍有重复 key，归一化必须失败并提示，不能静默退回
`footnotes.mode: disabled`。scope 触发条件为同一 marker key 在至少两个 scope 有定义，或同一
`(scope, key)` 有多个定义。跨 scope 重复或同一 scope 内重复定义的 key 会改写为
`fnc-<scope>-<key>` / `...-oN`；未重复 key 保持原 marker key。定义多于
引用时多出的定义保留为 orphan；引用所在 scope 无定义、定义 scope 无正文 span、存在多个
定义且引用数超过定义数或重复 key 落在未匹配区域时 fail closed。单一定义可由同一 scope
内的多条引用共享。标记形式、结构续接及恢复合同详见
[`docs/antigravity-workflow.md` 脚注与尾注合同](antigravity-workflow.md#pdf-footnote-and-endnote-contract)。EPUB 侧由 `pdf2epub/footnote_keys.py` 的共享 `printed_label_from_key()` 与 `pdf2epub/epub/footnotes/keys.py` 的 `display_footnote_key()` 统一把内部 key 还原为读者可见标记；集中尾注中的数字/圈号别名可规范化为数字，去重后缀不会显示；scanner、链接、锚点与 `toc_model.py` 的扁平脚注标题解码均共用这套映射。

EPUB 构建的链接作用域独立于页面脚注候选模式：存在 Notes 单元时，即使有效
`footnote_mode` 为 `footnotes`，也启用跨文件链接映射。映射保留所有源定义，优先使用同一
结构局部 scope 内的定义；单一局部定义可由该 scope 多次引用共享。只有没有局部目标时才尝试
真正集中的定义，不能把另一局部 scope 的同号注释当作目标。任何 Markdown 脚注引用未链接时构建失败；
图检查 API 仍保留未链接引用报告供审计。
`FootnoteManager` 在每次扫描当前 Markdown 后核对 `footnote_boundary_bindings.json` 中的相邻文件绑定。
文件名只去掉已知扩展名，保留 `chapter_1.1` 等小节标识。引用按文件、脚注键和文件内出现次序定位，
不依赖可能随润色变动的原行号。仅当引用仍存在、引用文件内没有同键定义且目标文件内有唯一匹配定义时，
才采用该绑定。失效的绑定交回常规映射处理。有效的跨文件回链与定义所在文件的本地回链均保留。
链接图在构建前由 FootnoteManager 的源引用扫描生成预期 occurrence 投影，记录 `source_file`、
`reference_id`、key、重复 occurrence 及目标 `target_file`/`target_id`。验证器逐项检查最终 XHTML
引用和实际定义目标，因此空图、源引用消失和跨到错误脚注定义均不能假通过。另有保守的 legacy 复核：
未链接的数字 `<sup>N</sup>` 位于同一文件的水平分隔线之前，且分隔线后有编号匹配的 `N.`/`N)` 行时
阻断构建并要求结构复核；不自动改写正文。扫描排除代码/注释和已链接标记，并用启发式排除部分变量上标；
不做通用公式解析。
父结构 scope 的归组按脚注 key 分别推断；某个 key 的跨分支链接不会提升并吞并其他 key 下自含的兄弟分支。

集中尾注定义边界的手递合同位于 `endnote_review.py`：
`footnote_subagent_manifest.json` 增加 `endnote_ambiguity_count`、`endnote_ambiguities`、
`endnote_decision_file` 和 `endnote_definition_file`；`status` 在页面复核或尾注歧义任一
存在时为 `pending_review`。Subagent 只读 `endnote_definition_ambiguities.json` 并按
`file`/`line`/`kind`/`column`/`key` 精确 identity 写 `endnote_definition_decisions.json`
（schema 2，决定角色为 `definition` 或 `continuation`）。行内上标决定中的一基 `column` 是
原 Notes 行 `<sup>` 内容的第一个数字位置；整行候选使用 `kind: line, column: 1`。`footnote-validate` 把校验结果并入
`footnote_decision_validation.json` 的 `endnote_definitions` 字段，同时写
`endnote_definition_validation.json`。两处 validation 都绑定当前 manifest、decision 文件和
源文件内容的 `manifest_sha256`、`decisions_sha256`、`source_sha256`；validate 前会核对
manifest 中记录的源哈希，apply 前只读核对这三类哈希仍与当前产物一致。源文件在准备后改变时
重新运行 `footnote-prepare`，只有 decisions 改变时重新运行 `footnote-validate`；apply 不会
静默重做验证。`footnote-apply` 只有在
`endnote_definitions.valid` 为真且决定文件存在时才把 decisions 传给
`normalize_endnotes()`。`footnote_normalization.json` 在存在歧义时记录
`endnote_definition_ambiguities_sha256` 和 `endnote_definition_decisions_sha256`；
`footnote_status` 对已记录文件做哈希检查，缺失或变化时 stale，并提示重跑相应阶段。没有歧义时
不要求 ambiguity/decision 哈希。

`pipeline_policy.py` 是 PDF pipeline 的策略边界。`PipelinePolicy.from_config()` 将缺省
配置视为传统翻译流程，将 `pipeline: epub_conversion` 和兼容别名
`mode: ocr_to_epub` 规范化为纯转换流程，并声明是否需要翻译、实体表、翻译 TOC 和
polish。`commands/markdown.py`、`entities.py`、`toc.py` 和 `pdf.py` 均应依赖该策略；
不要在这些模块重新解析 `pipeline` 或 `mode`。

新命令应优先使用 `runtime.py` 的公共上下文；不要从 `cli.py` 导入业务函数，也不要把
配置解析和输出目录推断复制到每个 handler 中。

PDF 阶段顺序由 `workflow_stages.py` 的 `PDF_WORKFLOW_STAGES` 声明，`cli.py` 的 `--help`
epilog 直接由它渲染；`status` 的阶段名与命令必须与表中 `key`/`command` 一致。
`tests/workflow_stages_test.py` 会同时校验阶段表、已注册子命令、epilog 和 `status` 输出，
因此新增或改名阶段时必须改这一处并同步测试，不要再去手写 epilog。

`cli.py` 仅保留命令注册和启动逻辑。为兼容历史上从入口模块导入工作流 helper 的调用方，
少量旧名称通过模块级懒加载映射按需解析；新代码必须直接从所属领域模块导入。这样普通 CLI
启动不会预先导入全部 OCR、PDF、HTML、TeX 和翻译工作流，也不会把入口文件变成共享服务层。

#### 2.2.1 OCR 后端边界和运行时隔离

OCR 后端通过 `ocr/backends/__init__.py` 的 `OCRBackendSpec` 延迟注册。注册层只描述后端
能力，不在导入阶段初始化网络客户端、GPU runtime 或模型：

| 能力字段 | 用途 |
|---|---|
| `chunk_processor` | 兼容旧的 PDF chunk 调用，当前仅由 VLLM 使用 |
| `native_page_processor` | 返回单页 OCR 结果和可用的版面证据，由 Chandra 和 DeepSeek 使用 |

Azure Document Intelligence 与 Google Cloud Vision 页面后端已移除；配置中出现这两个名字
时按退役 backend 处理，`doctor`/配置校验会阻断，不会退回其他后端。

启用次 OCR 时，`ocr_pages.py` 会在任何主 OCR 页面 worker 启动前生成
`ocr_secondary_preflight.json`。它按页数、次 OCR worker 数和
`ocr.secondary.performance.estimated_seconds_per_page` 计算保守耗时；超过
`max_estimated_seconds` 会阻断本次运行，只有用户显式传入 `--allow-slow-secondary` 才继续。
若用户要切换到单 OCR，必须明确关闭 `ocr.secondary.enabled` 后重新运行，旧的双 OCR 共识不会
参与后续结构阶段。

单 OCR 原始页会由 `ocr_anomalies.py` 扫描疑似模型解说，写入源页集合哈希和异常原因到
`ocr_anomaly_report.json`。异常页进入现有视觉纠错 handoff，未异常页仅作未复核直通副本。校验
要求异常决定绑定原始页、纠正稿和页图哈希；下游还要求纠正检查点与 `refine-local` 页面指纹当前。
启发式只提供复核信号，不能推断正确转录，也可能漏报或误报。
同一扫描还窄范围检查至少 80 词或 400 个非空白字符的 OCR 页稿：PDF 当前页图的正文区域灰度小于 200 的像素比例不高于 0.0005 时才生成空白页 review finding；全页墨迹比例不低于 0.005 或页边墨迹比例不低于 0.0001 时作为 advisory。重复文本只作 advisory，缺失或过期图像不支持空白判断。扫描不调用语言检测，也不自动删除页文。review image manifest 记录 PDF 身份与每张图的 SHA-256；稀疏页需求可由当前完整整页图覆盖，同一 PDF 下 OCR 文本的局部变化只使对应页面异常证据重算。

手动 OCR 纠错请求由 `ocr-correct --file PAGE.md` 显式选择，可重复传入并累积，无 `--file` 的 `--resume` 恢复原选择。
请求合同绑定 PDF、数字排序的完整原始页清单及逐页 Markdown/sidecar 哈希。单文件 validate 只写单页检查点。全量
`ocr-correct-validate` 才生成允许 refine 读取 validated 副本的整书收据。handoff 的非空
`manual_review_files` 或 `manual_review_selection_sha256` 即表示存在 manual contract 依赖，缺失/损坏合同仍禁止
raw fallback，即使 validation receipt 不在。恢复时保留 handoff/receipt 中可恢复的安全页名并合并新增选择。只有选择哈希
而无法还原文件名时，需显式重选全部目标页。复核决定同时绑定当前 source、target 和 image 哈希。

`local_credentials.py` 负责读取被 Git 忽略的本地凭据；DeepSeek 仅读取 `api_key_env` 指定的环境变量。各 OCR 后端不共享运行时状态。

`commands/diagnostics.py` 提供只读的 `status` 和 `doctor`（`STATUS_SCHEMA_VERSION` 4）。
每个阶段同时给出 `current`（检查点仍对应当前输入）和 `reachable`（更早阶段都已当前）；
产物存在但上游未通过时报告 `stale`，没有可执行阶段时输出 `blocked_stage`/`blocked_reason`
而不是给出必然失败的命令。`ocr_evidence` 记录页面证据等级与是否交叉验证
（`two_ocr` / `single_ocr` / `legacy_native` / `indeterminate`），避免单 OCR 被读成已复核。
`boundary_preview` 汇总 `refine_boundary_preview.json` 的可疑跨页交界数与涉及单元。
`review_gates` 汇总 `refine`/`ocr-correct`/`illustration`/
`footnote`/`polish`/`entities`/`translate`/`translate-html` manifest 的待复核文件数、候选数、
worker `dispatch_status` 计数与波次数，用于判断是否需要开 Subagent；它只是只读摘要，
不替代 manifest 与正式校验。`commands/footnote_diagnostics.py`
通过纯读取 JSON 的 `refine/footnote_review_diagnostics.py` 汇总既有脚注复核页面、区域、候选地址、决定和证据图成本；它不写入报告，也不代表生产校验通过。`status` 根据当前输入哈希、阶段
检查点和验证报告给出恢复顺序；`doctor` 在载入完整工作流前拒绝未知或退役的 OCR backend
以及缺失的选配 SDK。诊断命令不写入 readiness 或其他恢复产物。

发布边界是“发布接口，不发布运行时”：应包含后端源码、注册表、测试、配置模板和维护文档；
应排除 `.secrets/`、真实 `config.yaml`、`input/`、`output/` 和一次性工作脚本。维护者在发布前用
`git status --short` 与 `git check-ignore` 审核，而不是无选择地执行 `git add .`。

### 2.3 Subagent 合同层

这些模块是格式无关或 Markdown/TOC 专用的本地合同实现：

- `markdown_handoff.py`：协调规划、上下文、恢复、manifest 和 prompt 服务，写入本次 handoff 产物。
- `markdown_handoff_planning.py`：以 `MarkdownHandoffPlan` 返回已校验的源文件 inventory、哈希、统计、有效角色及来源、续文信息、只读前后边界上下文和默认批次计划。polish 只按显式 part mapping 选择邻片，前后各最多 256 token、合计最多 512 token，并受单文件剩余 token 预算约束。优先投影完整正文块，超预算时回退到完整句或完整词片段并标记为 context-only。裁剪片段不能决定段落边界或授权合并块。脚注定义及其续行会排除。unit context hash 表示该单元实际使用的映射、邻片和 halo 投影，全书 context/source hash 保留作 provenance 与 inventory 审计，不扩大单元依赖。重新 prepare 后，halo 外邻片内容变化可复用未受影响的 sidecar/receipt，但仍核对完整 source provenance。translation 保持原 preceding context 行为。显式角色优先于共享推断，推断角色也参与普通/特殊 worker 隔离。不读写 manifest/prompt，也不导入 handoff 编排器。
- `markdown_handoff_context.py`：将已声明的上下文文件投影为 handoff 可用路径和 hash；不读取未声明上下文。
- `markdown_handoff_resume.py`：读取旧 manifest 和校验检查点，判断单元上下文、有效角色与角色来源是否仍可复用，并生成恢复决定。`unit_context_mismatch_reason()` 返回具体变化分量（`special_unit_mode`、`file_role`、`unit_context`、`boundary_context`、`heading_context` 等），`unit_context_is_current()` 只是它的布尔投影。`ResumeDecision.pending_reasons` 把每个 pending 单元归类为 `source_changed`、`version_only`、`projection_bytes_changed`、`context_changed`、`receipt_missing`、`target_missing`、`review_reopened`、`checkpoint_invalid` 或 `fresh_run`，父 manifest 以 `pending_reasons` 和 `pending_reason_counts` 暴露；它只解释既有判定，不参与复用决策。`version_only` 表示旧快照与当前投影除 `projection_version` 外完全一致，`refresh_version_only_receipts()` 会自动重盖章前滚，不需要显式 flag 或三段恢复；`projection_bytes_changed` 表示载荷本身变化，仍必须走 validate。术语投影是单一链：父 manifest 的 `terminology_projection_chain` 保存 `snapshot_sha256` 与 `unit_projection_sha256`，scoped worker manifest 只引用 `worker_projection_sha256`。PDF `translate`/`polish` validation receipt 按文件记录验证时的 `unit_context_sha256`、TOC heading context、语言及角色来源；polish 还绑定 `boundary_context_sha256`。准备 manifest 更新不会刷新该 receipt。已有上下文而旧 receipt 缺少快照时，先 prepare、正式 validate，再 resume；旧 polish receipt 缺少边界投影哈希时重新进入 pending。
- `markdown_handoff_manifest.py`：组装 manifest 数据，并检查可选视觉复核、次 OCR、review 输出目录相对 output 的边界；不负责协调器提供的 source/target/scratch 字符串，也不渲染 prompt。
- `markdown_handoff_prompt.py`：从明确的 prompt identity、batching 和路径数据渲染提示词，不读取工作区文件。
- `markdown_subagent_validation.py`：负责校验命令的协调，按顺序调用上下文加载、内容审计、review 状态决策和持久化服务；仅对通过当前验收的 `valid_files` 应用 `normalized_targets` 写回（失败或待确认文件保留磁盘原始字节与 `evidence_hash`），并在 `record_review_signals(..., partial_scope=partial)` 中把“单文件 `--file` 后紧跟同哈希全量校验”合并为一次重试预算；不承载规则实现。
- `markdown_validation_context.py`：只读加载 manifest review/protected-workspace 快照，解析选中文件范围，并构造路径、审计选项和上下文类型。
- `markdown_validation_audit.py`：`load_file_input()` 负责读取一次源/目标字节快照；`audit_markdown_file()` 接收 typed 字节输入和审计选项，不读写路径，执行 TOC 标签、结构标记、目标语言、特殊角色、脚注、拒答及 polish 内容/版面审计。普通上标文字、星号和匕首号必须保留；显式 Markdown 脚注引用和生成的 HTML 脚注引用不重复计入普通上标审计；批次入口仅聚合逐文件结果。
- `markdown_validation_state.py`：纯函数决定首次 review 的 Subagent 重试和同一 review 信号持续后的人工升级。
- `markdown_validation_persistence.py`：formal 校验的唯一副作用层，清理 assigned 文件的遗留临时文件，应用规范化计划、维护 validated staging、合并局部 ledger、写报告并隔离无效目标。polish 还会核对当前 tree_progress 的相关 part 邻接映射和邻片源哈希，映射或源内容变化会作为 `prepared_context` 失效。过期时清除对应 validated 副本并要求刷新上下文后重新校验，但保留 target 原文；若同一文件还有内容错误，仍按普通无效输出隔离。Full PDF validation supersede 旧 partial ledger 前，将原始 bytes 按内容哈希归档到 `scratch/<task>/superseded_checkpoints/`，并在 full report 记录归档路径与哈希；check-only 不创建归档。
- `markdown_validation_checkpoint.py`：清理 atomic-write 遗留临时文件、隔离无效输出供恢复诊断；不执行内容审计，也不导入 validator。
- 依赖方向保持单向：handoff/validation 协调入口调用各自的 context、planning/resume、audit/state、manifest/prompt 或 persistence 服务；纯审计和状态服务不导入协调器，checkpoint 工具也不反向导入 validator。Markdown 校验报告和 manifest 保持既有字段结构；校验规则改变时仍须提升版本以使旧 checkpoint 失效。
- `markdown_validation.py`：提供纯函数式的 Markdown 风险检测、目标语言审计、规范化辅助
  函数和 polish 内容保真检查；它会阻断结构性空父标题导致的重复正文，并对 `notes`
  单元中的标准尾注章节标题、`toc` 非重复页码行、独立日期行（EN/DE/FR/IT/ES/中文）以及已登记或带编号/脚注的 TOC Markdown 标题提供误报豁免；`_polish_tokens()` 复用 `detect_polish_page_furniture()` 决定可删除的页边装饰，不包含单书硬编码标题。PDF polish/translate 的 Markdown validation
  translate schema 5 和 polish schema 6 分别维护 PDF validation receipt。polish schema 6 还要求当前脚注语义 sidecar。有序标题保真规则变更前的全量 receipt 和逐文件 ledger 失效。OCR correction 与
  HTML validation 仍使用 schema 3。必须用当前校验器
  重新校验后才能作为 checkpoint。polish 按标题层级及共享 TOC Markdown 语义规范化后的文本序列
  保留每次出现，因此删除重复标题和交换同级标题都会阻断；translate 仍验证译文结构，不比较源语言标题文字。已登记的 TOC Part/Chapter
  **Markdown 标题行**也会从 `running_title_plus_page_label` 候选中豁免，纯文本重复页眉
  仍按候选检测；`bilingual_warnings` 只在 translate 阶段运行，polish 不因源语言未变化
  触发双语警告。该模块把角色判断委托给
  `document_roles.py`，把页眉页脚候选判断委托给 `page_furniture_rules.py`，避免校验模块
  反向依赖具体修复工作流。
- `special_role_audit.py`：为 PDF/EPUB 共用的 `bibliography`/`index`/`notes`/`author_notes`/`catalog`/`ad` 单元审计数字与条目身份标记（HTML 验证仅对这六类特殊角色启用，`toc` 等不触发）；支持 `17xx`–`20xx` 日期（含 `Jan.`/`Feb.` 缩写及月日配对）、`1939年至1941年` 范围、`1911-26` ↔ `1911-1926` 两位年份缩写展开、`1920s`/`19th` 年代序数，以及剥离 Markdown/HTML 强调后的 `*See also*` / `siehe` / `voir` 索引交叉引用；不依赖 Markdown validator 或 HTML builder。
- `footnote_normalization.py`：提供 polish 阶段的尾注引用/定义迁移校验；它只校验
  Subagent 输出，不负责识别页面脚注或修改源稿。
- `polish_footnote_semantics.py`：构造和校验 polish 脚注语义 sidecar。schema 1 sidecar 将每个 assigned 文件的检查绑定到源、目标及 context 哈希，并要求 `coverage` 三项均为 `{"status": "reviewed"}` 对象（布尔值会明确报错）；只有当前有效的 `footnote_normalization.json`（且无未解决 `footnote_normalization_attempt.json`）才允许闭环上游已裁决任务。该模块不改变脚注归属，也不修改 Markdown。
- `commands/markdown_context.py`：只读加载 TOC、续文和章节分组上下文；准备、校验和
  worker 装箱共享同一份 PDF 单元投影，`commands.markdown` 不再承载这组状态读取细节。
- `document_roles.py`：集中维护特殊翻译角色、参考文献/前置内容/注释章节识别、目标语言密度豁免和
  文件名角色回退规则。编号书目标题按有限多语言完整标签（含 `Selected bibliography` 等）及纯净标题标签（兼容内联上标/脚注）识别，独立 `Notes`/`Endnotes` 等标签优先归入 `notes` 而非 `bibliography`；续页需要重复的书目条目结构，
  普通正文的年份、引用或 DOI/URL 本身不触发豁免。它只处理文本与文件名事实，不读取工作流状态，也不执行写入。
- `entity_context.py` 维护 PDF/EPUB 共用的实体增量交接与已完成快照。
  `entity_snapshot.py` 独立核对已验收快照与当前源文件，供翻译和校对复用。
  准备快照身份由有序 Markdown 结构与语言对确定，普通空白/换行刷新可复用；变更文件进入
  增量复核并附有限长邻片摘录。模板保留已有条目，输出 metadata 回写快照身份；准备不推进
  已完成基线，只有成功的 `extract-entities-validate` 才记录新基线。可证明的 polish 脚注移动
  还要求有效规范化版本链、未变 OCR provenance、哈希匹配的旧 polish 备份、逐补丁精确重建和
  脚注定义内容守恒。`commands.entities` 负责验证并写入完成回执；HTML、Markdown、glossary
  validation 和诊断均消费共享合同。
- `dynamic_terminology.py` 与 `terminology_memory.py`：提供默认关闭的动态术语候选、作用域投影、
  Reviewer packet 和不可变快照发布。候选绑定 worker assignment、语言对、源/目标哈希和章节；
  本地流程不批准候选。worker 默认提交章节 scope；只有显式提出 book scope 且 Reviewer 批准后才跨章节
  生效，review packet 会枚举所有命中的现存目标。发布时重验 candidate sidecar、worker manifest、基础上下文、书内实体和当前
  文件证据，并用父快照 CAS 避免并发覆盖。单元上下文只记录实际命中的有效条目；领域固定专名 > 书内实体固定专名 > 领域术语（高权重参考） > 书内实体术语和记忆，同优先级冲突阻断。历史 review 记录既有目标的一致性。`retranslate_required` 目标修复后，
  可用普通单文件校验定位结构错误；若动态术语门禁仍阻断，则运行 consistency-only 准备命令做只读结构检查并交
  独立 Antigravity Reviewer。发布后以 `translate --resume` 或 `html-prepare --resume` 刷新 scoped context，
  不再派发旧 handoff；源、目标、上下文哈希和校验均当前的已完成单元可复用，再运行正式单文件及全量校验。
- `page_furniture_rules.py`：提供无副作用的页眉、页脚、页码和出版信息候选识别；候选只是
  交给 Subagent 复核的提示，绝不在规则层删除正文。`page_furniture_repair.py` 只负责编排、
  快照和校验，并直接依赖规则模块的正式接口。
- `pdf_unit_roles.py`：从当前 `tree_progress.json` 与 `toc_tree.json` 投影 PDF 单元角色，并提供带来源的只读详细结果。
  优先以 node_id 对齐并验证 index_path；旧的无身份/无路径产物保留位置回退。`bibliography`、`index`、`notes`、`author_notes` 可跨普通 chapter 继承，其他角色仅适用自身；相同节点的 progress/TOC 显式特殊角色冲突和畸形数据均明确报错。
  投影覆盖 `toc`、`notes`、`bibliography`、`index`、`author_notes`、`catalog`、`ad` 以及
  `copyright`、`frontmatter`、`metadata`、`cover`；refine 写入的 `type` 会经该模块进入
  translate/polish 的 `file_roles`，其中版权页/CIP 和前置页在 polish 中作为 isolated batch
  使用专属短行/标识符规则。`commands.markdown` 和页眉页脚修复命令共享该只读投影，不再互相
  导入私有 helper。
- Markdown→XHTML 默认遵循标准 Markdown 的软换行语义：单换行不会生成 `<br />`，只有
  空行或显式硬换行标记创建段落/硬换行；需要旧式单换行渲染时只能显式启用兼容参数。
- `footnote_markdown.py` 为 footnote scanner 与 XHTML renderer 提供同一个定义块解析器：只将
  四空格或 Tab 缩进视为续块，保留内部换行、缩进和空行供 Markdown 解析块级内容。`manager.py`
  将脚注定义渲染在稳定的 `.footnote-def` 锚点内，构建后的引用/回链 ID 不变。
- `utils/html_safety.py` 对 XHTML 内容片段使用 XML 序列化，确保安全过滤后 `<img>`、`<br>` 等
  void 元素仍是自闭合形式；输出的章节文档可由严格 XML parser 读取。
- 连续的长编号论述由 polish handoff 要求保留为转义数字标记（如 `17\.`）的普通段落；真实枚举
  仍保留列表结构。translate handoff 和本地校验共同保证已转义标记不退化为有序列表。
  短注释只有在编号与独立条目边界明确时才规整为有序列表，不给可能续接前条的作者名补号；
  polish 结构审计复用 `footnote_markdown.py` 识别定义和缩进续段，只从碎片统计中排除这些结构行，
  不豁免后续未缩进正文。没有显式作用域映射时，不把多章重复注号改造成冲突的同名脚注定义。
  EPUB 有序列表将编号写成 XHTML 列表项中的标记 span，保留嵌套结构和续号，同时避免依赖阅读器
  对 CSS counter 的支持；XHTML 1.1 输出不需要 `ol start` 属性。
- `batching_service.py`：公共拥有 batch 配置、token 估算、文件安全批次算法和 pending queue；
  worker 文件数的有效上限为 8。`markdown_handoff`、`page_furniture_repair`、HTML builder
  和 Markdown command 应依赖该服务，不应导入 `subagent_runtime` 的私有 batching helper。
- `subagent_runtime.py`：保留模型选择、handoff 生命周期与旧调用兼容入口。`resolve_subagent_model`
  对翻译任务按 `task_models[task]` → `models[task]` → `models.translation` → `models.default`
  回退，其他任务按 `task_models[task]` → `models[task]` → `models.default` 回退；都未配置时
  翻译返回 `gemini-4-neon`，`refine`/`footnote-prepare`/`polish`/`extract-entities`/`illustration-prepare`
  均返回 `gemini-4-helium`，其他任务返回 `inherit`。操作员可通过单书 `task_models` 覆盖。
  生产装箱、manifest 投影、提示词渲染和术语
  上下文各由下列窄服务拥有。它只为实际旧调用重导出必要 helper。
- `worker_grouping.py`：纯 worker 分组和章节装箱；输入是父 manifest/queue 与额度，不读写文件。
- `worker_manifest.py`：把一个 worker assignment 投影成最小 scoped manifest，不读取工作流状态。
- `worker_prompt.py`：按显式 assignment/context 数据渲染 worker prompt 文本，不写文件。
- `worker_glossary_context.py`：从已加载的单元条目纯构建紧凑术语上下文；运行时负责读取源上下文、
  原子写入 worker context 并登记其哈希。
- `html_translation/compressed_cache.py`：独立验证 EPUB 输入哈希、压缩 mapping、有效 translation
  parts 及行数预算，并写入/检查压缩提取 receipt；不导入 HTML pipeline/builder。builder 保留薄包装
  以兼容既有调用。
- `utils/paths.py`、`ocr_options.py`、`ocr_source.py`：分别提供书名路径处理、次 OCR 开关读取、
  OCR progress/probe 页面来源读取。`ocr_source.py` 以旧 progress 识别已知 legacy 来源；progress
  记录损坏或不是 JSON object 时抛 `ValueError`（缺失才视为没有记录），probe 只作审计、
  读取失败按缺失处理；命令和
  refine 编排依赖这些窄服务，不复制各自的底层解析。
- `subagent_safety.py`：集中处理拒答、免责声明和翻译占位套话检测，避免各工作流使用不同规则。
- `toc_translation_workflow.py`：维护 TOC 的原始结构、节点数量、非标题字段和翻译结果校验。
  prepare 阶段同时生成源合同和扁平模板；Subagent 只提交
  `toc_translation_result.json`，本地程序从当前且哈希匹配的不可变源树合并生成
  `toc_tree_translated.json`，再从已验证的译文 TOC 生成按 token 预算自适应的全书方向性轮廓。
  `status`/`doctor` 调用只读校验，不物化合并文件；不匹配或旧版本合同必须重新准备并审阅 TOC。
- `toc_model.py`：提供显式 `node_id` 身份、锚点和遍历合同；节点数组路径只用于定位结构，不能
  代替身份。`project_toc_ownership()` 依据 TOC、`tree_progress.json` 和通过 `_resolve_ownership_source_inventory()` 解析出的当前单一阶段源 Markdown（不跨阶段按单文件混用）为物理文件
  确定节点所有权及 `visible`/`container_only` 绑定状态，并记录
  `source_candidate_kind`（`heading`、`paragraph` 或 `container_only`）。当 `toc_tree.json` 将源标题脚注标记扁平为数字/符号（如 `Heading1` ↔ `# Heading[^fnm-number-1-o7]`）时，`project_toc_ownership()` 通过 `printed_label_from_key()` 还原并在无脚注/有脚注变体间优先绑定对应候选（记录 `flattened_footnote` 与 `expected_visible_title`），`build_epub.py` 据此在源构建中传播 `navigation_expected_title`/`navigation_display_title`。同一逻辑单元中只要有
  标题候选，就优先绑定标题，包括位于后续 part 的标题；否则才选段落候选。源 Markdown 和
  渲染 HTML 都按这个候选类别核对 occurrence/count，不能靠跨类别的相似文本凑数。
- `toc_navigation.py`：在 HTML 内容完成渲染后，将逻辑 TOC 节点解析成唯一的不可变导航树。
  HTML TOC 和 NCX 共用该模型与目标，不分别推测链接。打包前验证目标文件、fragment 和 XHTML
  `id` 与标题落点；ownership projection 也驱动在实际所属 part 内放置可见结构祖先锚点。可见
  绑定缺失时阻断，容器节点按 ownership 合同落到所属文件或首个内容后代。NCX depth 按逻辑
  TOC 的真实层级计算，不再向 TOC/NCX 注入合成目录入口。导航投影在完整解析和校验后执行；
  `navigation_visibility` 支持 `auto`、`include`、`exclude`，默认 `auto` 隐藏 `cover`、
  `copyright`、`metadata`、`catalog`、`ad`、`toc` 角色并保留 `frontmatter`。隐藏节点的子节点仍
  按完整树计算 ownership 和目标，不能因投影跳过 XHTML 锚点或标题层级校验。
- TOC 可选 `numbering_label` 与带页/行/excerpt 的 `numbering_evidence` 保存经复核的结构编号；
  翻译模板将其作为不可变元数据传递。正文标题缺少编号时，EPUB 只在标题裸文本全局唯一时补入该编号，
  已有相同编号只呈现一次，冲突或歧义则阻断。编号参与 HTML TOC、NCX 和正文 heading 的同一显示合同。
- TOC 源标题计数、分片 occurrence 分配和 HTML 锚点匹配先按 Markdown renderer 语义提取可见文本，再共用 `toc_title_match_key()` 做连续空白归一化和 Unicode `lower()`；HTML 已渲染文本只提取可见文本，不再解析为 Markdown。legacy 标记标题必须有 owning Markdown 原始标题语法证据；字面星号、标识符下划线、代码、链接、实体、数学和上下标按渲染结果区分。新 context 使用 `projection_version: 5`。不使用 `casefold()`，因此 `Straße` 不会被当作 `STRASSE`。规范化只用于运行时绑定比较，不改写存储标题；近义词和独立改译仍失败。该规则不放宽译文与 TOC 的逐字标题绑定。TOC 标题绑定区分 `visible` 与 `container_only`：无可见源标签的纯图片/边界单元不要求
  worker 伪造 Markdown 标题，章节容器标题由 EPUB 构建器生成；可见子标题仍使用严格绑定。
  大章节拆成多个物理 part 时，`build_toc_heading_contexts` 为每个 part 生成独立 context：
  父标题只在源标题实际出现的 part 标记 `visible`，其余 part 标记 `container_only`；
  每个子标题按其源标题首次出现的 part 归属，源标题在所有 part 都缺失时只挂到第一个
  part 并标记 `container_only`，避免 scoped worker 收到其他分片的标题或凭空新增标题。
  `container_only` 节点不生成虚构的 Markdown 锚点；它保留 TOC 层级，并导航到所属文件或首个
  含内容的后代。显式容器在源候选分配前跳过可见标题匹配，不消耗同名候选；可见节点仍按原有
  occurrence/count 和 DOM 锚点合同校验。`visible` 节点的投影锚点缺失或落在不同标题时阻断构建。
  新 handoff context 使用 `projection_version: 5`。旧 projection 不可用于 TOC heading binding。
  旧 context 运行一次 `translate --resume` 即可：`version_only` pending 自动重盖章前滚，只有
  `projection_bytes_changed`、`source_changed` 或 `review_reopened` 的 assignment 才需要重新派发，
  最后运行全量 `translate-validate`。TOC heading binding 是增量门：单文件 validate 立即检查
  本文件，全量 validate 只汇总当前已验证文件（`_aggregate_toc_heading_bindings`），未完工文件
  记为 pending；`--final` 才强制全书清单。对 normalization 变化后的 polished 文本也先做
  `polish-validate`，仅将实际失败项交回 Subagent。

Subagent 合同由上述具体模块按职责拥有，不新增聚合式兼容门面。`subagent_runtime.py` 仍只为
历史调用保留必要的 helper 重导出；生产调用应直接依赖所属服务。移动公共函数时必须同步更新
调用方、文档和契约测试。

### 2.4 按 TOC 章节装箱的实现边界

正文翻译的“章节”与“worker”是两个不同的概念。`chapter_groups` 是稳定的语义索引：
有序地把一个顶层 TOC 分支映射到它拥有的源单元文件；`worker_handoffs` 是本次运行按
额度和断点状态生成的执行投影。前者用于恢复、审计和术语作用域，后者用于授权某个
Subagent 实际读写哪些文件。两者不能互相替代。

章节映射由格式命令建立：

- PDF 的 `commands.markdown._load_pdf_chapter_groups()` 优先读取
  `ocr_markdown/tree_progress.json` 的完整单元/part 关系，再用 `ChapterIdentity` 作为旧
  产物的文件名回退；因此同一大章节的 part 文件仍属于一个语义组。
- EPUB 的 `commands.html._load_html_chapter_groups()` 通过 `TOCExtractor` 把目录 href
  映射到压缩单元文件，并递归收集子目录单元。一个文件只归入第一次命中的 TOC 分支；
  没有被目录覆盖的文件会生成 `unit:<filename>` 的单文件回退组，不能静默丢失。
- `markdown_handoff.prepare_markdown_subagent()` 只接收一个 `MarkdownHandoffRequest`
  （字段定义集中在 `markdown_handoff_context.py`，路径与元组在 `__post_init__` 归一化），
  只把声明过的源文件写入映射，并把不在映射中的源文件补成单文件组。它同时计算源哈希、
  单元上下文哈希和 `pending_files`，所以装箱器不需要重新猜测哪些文件可用。
  `markdown_handoff.preview_markdown_handoff()` 复用同一 planning/resume 决定，只返回
  `pending_reasons`、worker 批次与并发度，不写 manifest、prompt 或 handoff。

`worker_grouping._chapter_worker_groups()` 的处理顺序是固定的：先按 TOC 顺序读取待处理
章节，对每个章节单独运行 `_recommended_batches()`；若章节需要多个批次，或任一文件超过
字节/token 上限，就先冲刷当前短章节队列，再只在该章节内部生成 part worker。普通短章节
才会进入连续装箱，单章节仍受 `max_source_tokens`、`max_files` 和单文件字节上限约束；
多个相邻且各自完整的普通章节合并时使用独立的 `max_packed_source_tokens` 总预算。
连续且每章不超过 `tiny_chapter_max_tokens` 的极短章节可在同一批次中使用
`max_tiny_chapters_per_worker` 的更高章节上限，但也不能突破合并总预算或文件字节上限。
已完成而被 `--resume` 跳过的章节会冲刷当前队列，作为相邻性
屏障；这保证恢复时不会把两个原本不相邻的章节拼到一起。这个过程只合并 worker 的文件
清单和上下文，不把源 Markdown/HTML 物理拼接。

并发配置的默认值保持保守；`max_concurrency` 是配置和调度的全局上限（运行时硬上限 6），
不会绕过模型或 IDE 的额度。只有 dispatch wave 的并发额度会按最大单个文件大小降低，
不按 worker 聚合 token 或字节总量降低全局上限。
索引、参考文献、notes/author_notes/toc 等所有特殊角色和需要内部拆分的章节继续保持
语义隔离，不因提高并发而跨章节合批；PDF chapter 模式与 polish 使用同一组
`POLISH_ISOLATED_ROLES`。默认每个特殊单元独立 worker；显式启用
`pack_tiny_special_units` 时，只有都低于 `tiny_chapter_max_tokens` 的特殊单元可以合包，
且绝不能混入普通章节。

最终 worker handoff 还可按 wave 生成父级 `dispatch_plan`（`wave`、`worker_ids`、
`max_concurrency`、`reason`），并在每个 handoff 写入 `dispatch_wave`、
`dispatch_wave_max_concurrency` 和 `dispatch_wave_reason`。配置并发是全局上限（最多 6）；普通
波使用配置值；按最大单文件的 `estimated_tokens`，达到 `large_file_token_threshold`
（默认 12,000 tokens）时 worker 波限为 2，达到 `extreme_file_token_threshold`
（默认 24,000 tokens）时该单元独占波限为 1。波次数量由 worker 数和 wave cap 决定
（`ceil(worker_count / cap)`）；装箱只能减少 worker 数，不能在不减少 worker 的情况下
压缩波次。
metadata 也占同一波额度，且不与极大单元波重叠。父级 `dispatch_contract` 与每个 scoped prompt
共用 `worker_prompt.py` 的单一操作员合同。不同 assignment 使用独立新会话；同一 assignment 的修复
重试可保留原会话。同波必须按可用 IDE 槽位和 wave cap 并发派发独立 worker；有空槽时不得通过旧会话
串行排队。可用容量不足，或当前任务有已记录的服务商临时更低并发上限时，按实际剩余启动额度分组，
并如实报告实际峰值。总并发 cap 包含正在运行的所有 worker 与 metadata。整波完成且主 Agent 验收后才进入
下一波。普通波不超过
配置额度，large wave 不超过 2，extreme wave 不超过 1。合同不授权 worker 调度其他 worker。完成后主 Agent 保留结果/审计记录，确认会话
终止再释放 lease；恢复时检查真实活动会话，避免重复派发或误释放活跃 lease。lease API 继续负责原子
claim/renew/release，但不强制 IDE session 生命周期，也不启动模型或实现 IDE 实际并发信号量。
`state_lock.py` 是 lease 与恢复状态 JSON 共用的独立跨平台文件锁实现，避免两个状态模块相互导入。
两个平台共用同一套有界退避：Windows 用 `msvcrt.LK_NBLCK`，POSIX 用
`fcntl.flock(LOCK_EX|LOCK_NB)`，进程内互斥锁也按同一 `timeout` 获取，超时抛 `TimeoutError`。
任务级 `subagent_dispatch_recovery.py` 以 schema 1 JSON
记录 provider 限流、操作员确认和实际峰值，并与 validation receipt 分离。CLI 提供
`dispatch-status`（只读）、`dispatch-record-failure` 与 `dispatch-resume`；`dispatch-plan`
只读打印当前 manifest 的分波计划与 scoped prompt，不占额度也不改变派发状态。运行时不会自动重试
网络请求、换模型、释放 lease 或假定 IDE session 已结束。短时 rate limit 尊重 Retry-After，
quota block 需明确 reset/操作员确认；temporary cap 只约束后续分组，降低并发也不保证绕过小时额度。


HTML EPUB handoff 使用专属 `ordinary_before_large_with_extreme_barriers` 调度策略：在每个
extreme worker 边界内，ordinary worker 按原相对顺序先装波，large worker 再按原相对顺序装波；
worker 列表、ID、assigned files 和 assignment digest 不因调度重排而改变。此策略不影响 PDF
translate/polish。`translate-html_dispatch_prompt.md` 是主 Agent 专用静态操作清单，父 manifest
记录相对路径和策略名；它不属于任何 scoped worker handoff。CLI 打印首波 scoped 入口，清单列出
所有波次的入口。

`polish` 复用同一个装箱器，但普通章节的文件预算取 `polish_max_files`（默认
`min(max_files, 4)`，硬上限 8）。准备阶段从 `file_roles` 识别 `index`、
`bibliography`、`notes`、`author_notes`、`toc`、`catalog`、`ad`、`copyright`、
`frontmatter`、`metadata` 和 `cover` 等特殊角色，把它们标记为 `isolated` batch。
`_worker_groups()` 先为每个 isolated batch（在 `polish` 下还包含含 large/extreme/超字节文件的 batch）建立只含该批次的独立 worker，再把其余普通
batch 在 `polish` 下按 `polish_max_files` 与 `max_packed_source_tokens` 预算封顶装箱（其他非 chapter 模式继续 LPT 分组）；普通 batch 不会进入隔离 worker。PDF chapter 模式的
`_chapter_worker_groups()` 使用同一角色集合隔离；`pack_tiny_special_units` 只允许特殊
单元之间合包。`max_concurrency` 仍是同时运行
上限，不限制 handoff 总数，因此特殊角色可能产生更多 handoff。`write_worker_handoffs()`
只为当前 worker 的 `assigned_files` 追加对应 special-unit 规则，不把其他角色的规则
广播给所有 worker。

`write_worker_handoffs()` 随后把父级 manifest 投影为每个 worker 的最小 manifest：

1. `assigned_files`、对应的 file stats、单元/TOC 上下文哈希和必要的章节元数据被保留；
   父级的全书 `file_stats`、`chapter_groups`、推荐队列和审计快照路径不作为 worker 权限。
2. 单章节 handoff 保留兼容字段 `chapter_id`、`chapter_file_count`；多章节 handoff 使用
   `chapter_ids`、`chapter_count` 和 `chapter_file_counts`，方便日志、校验和恢复识别边界。
3. 合并章节使用 `adjacent_chapter_direct_file_contexts`，把术语条目写成
   `files: {filename: entries}`；普通单章节使用 `chapter_sparse_direct_context`，大章节
   分片使用 `chapter_shared_local_direct_context`。上下文 schema 的选择由 handoff 范围
   决定，不能由 Subagent 自行改用完整术语快照。
4. worker prompt 再次列出同一组 `assigned_files`，并明确不得读取或修改其他 worker 的
   文件。翻译输出仍是每个源文件一个同名目标文件，因此单文件校验和 `--resume` 可以继续
   精确到单元。
5. 每个 handoff 记录 `assignment_sha256`，由任务、worker、批次、文件清单和当前源哈希
   组成；重新生成完全相同的 assignment 时只继承 `assigned`/`running` 的 lease 元数据，
   不继承 `completed` 状态。该字段帮助调度端去重，但不伪装成 IDE 进程锁；真正派发前仍
   需要查询工作区 Subagent 的实际活动状态。
6. 翻译 handoff 的 `atomic_output_contract` 要求临时同级文件原子替换正式目标；校验器会
   清理遗留临时文件，把无效目标移入可恢复的 scratch 区。恢复重建不会重新派发已有当前
   checkpoint 的 worker，旧 handoff 会保留为 `retired_worker_handoffs` 审计记录并标记
   `completed` 或 `superseded`。

这一设计的可维护不变量是：TOC 顺序不变、章节组不跨越大单元硬边界、worker 不拥有组外
文件权限、术语上下文不跨文件广播、输出文件集合与源文件集合保持一一对应。任何改变装箱
或 context schema 的代码，都必须同时更新 `AGENTS.md`、`docs/antigravity-workflow.md`、
相应格式维护文档和 `tests/workflow_optimizations_test.py` 的合同测试。

## 3. 主要工作流的数据流

### 复核与恢复的模块边界

- `ocr_note_signals.py` 为单 OCR 异常扫描和双 OCR 共识提供同一套上标信号。只有上标形态异常且
  同页缺相应引用时才要求视觉复核。旧共识缺少 `footnote_marker_findings` 时可从现有文件离线重建。
- `refine/validation.py` 在内存中校验原树、分页与标题清洗后的树、复核决定和标题编辑预演。
  `refine-validate` 只返回报告，`refine-local` 通过后才发布分页和规范化结果。
  `refine/review_recovery.py` 使用成功的 `tree_progress.json` 和 `illustration_bindings.json`
  中的依赖快照，分别比对目录候选、行数和标题范围，以及插图窗口、图像和侧车。准备阶段的差异报告
  不能替代成功记录。复用以整套目录或整套插图决定为单位。
- `refine/footnote_shard_plan.py` 合并跨页依赖、投影证据窗口并按预算装箱。
  `footnote_shards.py` 重建任务和唯一归属，校验独立决定后原子写入总文件。正式校验时再次比对。
  `footnote_boundary_preflight.py` 将归一化预演文本交给 EPUB 的 `FootnoteManager`，
  通过 `epub/footnotes/boundary.py` 按键及文件内序号复核跨文件提示。最终 EPUB 仍检查实际双向链接。
- `entity_sources.py` 独立提供路径检查、文件清单和快照校验。`entity_context.py` 维护成功基线，
  `entity_shards.py` 只准备分片和汇总任务。分片身份绑定本片源稿与相邻摘录，汇总身份另绑定
  模板、源快照和全部提案。正文、元数据和压缩后的 worker 术语上下文都保留同形词的适用语境。
- `special_role_audit.py` 在比较时临时拼合同条文献中的断行页码范围。索引仅允许在
  `polish_footnote_semantics.py` 验证明确拆分决定后投影逻辑条目。检查点继续绑定原始文件与侧车，
  `validation_receipts.py` 和 `markdown_handoff_resume.py` 防止关掉复核后复用拆分许可。
- `commands/diagnostics.py` 分别追踪正文和元数据阻塞项，在 package 汇合。
  `metadata_enrichment/network.py` 按查询和来源记录限流时间，保留同查询下其他来源的成功结果。

### 3.1 PDF 工作流

```text
ocr-pages
  → pdf_text_probe.json（只做分类审计；recommendation 始终为 ocr_required）
  → pages/（所有新运行都使用视觉 OCR；旧 native sidecar 仅只读兼容）
ocr-pages 可选：主 OCR + 配置的次 OCR（文本/版面共识）→ ocr_consensus.json
（仅当 ocr.secondary.enabled=true）ocr-correct + 工作区 Subagent + ocr-correct-validate
（只复核差异页、共同漏检风险页和确定性抽样页；一致页其余页面自动接受；旧原生运行跳过）
  → ocr_corrected_pages/validated/
（单 OCR 无异常和人工选页时直接使用 pages/）
refine-prepare + 按需工作区 Subagent
  → toc_tree.json + toc_structure_decisions.json → refine-validate --json
illustration-prepare + 工作区 Subagent（只复核疑似整页插图页；只读 pages/+sidecar，
                                  不以 toc_tree.json 为前提，可与 refine-prepare 并行）
  → illustration_candidate_report.json → illustration-validate → illustration-apply
  → illustration_bindings.json
refine-local（合流：同时校验 TOC structure receipt 与 illustration binding receipt）
  → pagination_map.json + toc_title_normalization.json
  → refine_boundary_preview.json（只读跨页交界预检，供 polish 使用）
  → 当前 review 行投影（heading source ranges + page-number dispositions）
  → ocr_markdown/ + tree_progress.json
footnote-prepare（可在 refine-local 前用 --scan-only 只做候选扫描）；
  正式运行在 refine-local 后把候选绑定到实际 unit scope
  → footnote_candidates.json → [分片复核 → footnote-merge] → footnote-validate → footnote-apply
  → footnote_normalized/
polish + 工作区 Subagent + polish-validate（所有 PDF 必需；review_required 默认阻断，持续则人工；另做内容保真检查）
  → polished_markdown/validated/

`polish` worker 写完每个 assigned file 后运行
`polish-validate --file <file> --check-only` 做只读自检。该模式只校验：不写
`polish_file_validation.json`，不创建或清理 `polished_markdown/validated/`，也不移动或删除
已暂存文件，因此多个 worker 可并发执行而不会争写共享 checkpoint。Worker 全部结束后，主
Agent 仍运行正式 `polish-validate --file`（或全量 `polish-validate`）写入权威 checkpoint；
worker 自检通过不代表 checkpoint 已建立。check-only 即使识别出 Markdown 外层 fence 或可
修复的参考文献标题，也只在内存中校验规范化候选，不改目标 Markdown、validated 副本、临时
文件、ledger 或报告。formal 校验才会应用规范化；目标 hash 在写入后按实际落盘字节计算，
validated 副本和 checkpoint 以该内容为准。后续打包和翻译门禁只认主 Agent 的权威校验记录。

翻译分支：
check-ready --stage translate-prep（只校验 polished source receipt，不要求实体/TOC）
├─ build-epub（原语言正式书名 EPUB）→ 检查目录/段落/脚注/插图排版
└─ extract-entities → 单份复核或分片提案与 extract-entities-aggregate 汇总复核 → extract-entities-validate
     → translation_entities.json
translate-toc + 工作区 Subagent + translate-toc-validate → check-ready --stage translate
  → toc_translation_result.json →（本地合并）toc_tree_translated.json
translate + 按 TOC 顺序装箱的 worker_handoffs + 工作区 Subagent
  （相邻短章节可合并；超大章节只在章节内部拆分；Prompt 另含预算化的全书 TOC 方向性轮廓）
  → translated/
translate-validate → translate_validation.json（retry_required 自动返工；持续 review 升级人工）
build-epub --only-translated → 最终译文 EPUB

默认 PDF 翻译流程先从当前 `polished_markdown/validated/` 构建原语言 EPUB 并检查版面；翻译继续读取
同一份 Markdown，不重新提取 EPUB。若源稿存在问题，按原有 Subagent 流程修复、重新 polish-validate
并重建原稿，再准备或恢复翻译；按当前哈希和校验结果重处理失效项。`scripts/build_all_epubs.sh` 是
翻译验收后的可选两版本重建工具。

`build-epub --translated` 是双语构建：先尝试源语言 `<code>.epub`（如 `_en.epub`/`_de.epub`），
再构建译文；源语言构建失败时记录 `[<source> Build Failed]` 并继续尝试译文，译文失败记录
`[Translated Build Failed]`，
原稿模式失败记录 `[Original Build Failed]`。任一请求的构建失败时命令返回非 0，已成功
的产物保留。只构建译文版可使用 `build-epub --only-translated`（别名 `--target-only`），
它不触发源语言 `<code>.epub`（如 `_en.epub`/`_de.epub`）；与 `--translated` 同时出现时以
`--only-translated` 为准，但仍
要求当前有效的 polish 和 translate checkpoint。`pipeline: epub_conversion` 拒绝这两个
译文构建开关。

`build-epub --translated` 只生成源语言 `<code>.epub`（如 `_en.epub`/`_de.epub`）和译文 EPUB，
不生成正式书名的原稿；如需三种产物，
正式书名原稿必须已由先前的 `build-epub` 构建。

翻译流程中，若 `translate_validation.json` 对当前 `polished_markdown/validated/` 和
`translated/validated/` 仍为 current，而 `build-epub` 未带 `--translated`，命令只打印警告
并继续构建原稿 EPUB；默认行为不变，译文版仍必须显式传 `--translated` 或
`--only-translated`。

PDF `build-epub` 的默认输出文件名由 `utils.common.sanitize_filename()` 从当前书名生成：
Windows 禁止字符和控制字符替换为 `_`，首尾空格/句点会去除，保留设备名会加前缀，长度
限制为 200 个字符；Unicode 和全角标点保持不变。`output_epub` 显式路径是例外，会按用户
给定路径写入。输出目录在命令上下文创建时已由配置书名确定，因此翻译后的文件名和输出目录
可能使用不同书名。

已有译文的单次页眉页脚修复：
repair-page-furniture（候选片段扫描/worker handoff） + 工作区 Subagent
→ translated/（同名文件定点修复）
repair-page-furniture-validate → translated/validated/
build-epub --only-translated → 最终译文 EPUB

纯转换分支（`pipeline: epub_conversion`）：
check-ready --stage package → build-epub → 原语言 EPUB
```

`build-epub` 与 `build-html-epub` 在产物旁写入 `epub_build_receipt.json`，记录 EPUB 的
sha256 和构建时的输入检查点（polish/translate/HTML validation、`toc_tree.json`、译文版的 `toc_tree_translated.json` 等）；若显式 `-o` 输出到 `output_dir` 之外，会额外记录 `external_epub_path` 并在校验相对路径时拒绝目录穿越或符号链接/junction。`status`
的 `package` 阶段按 pipeline 目标分别判断产物是否对应当前检查点：翻译 pipeline 要求
`pdf-translated` receipt，转换 pipeline 要求 `pdf-source` receipt。一个 kind 当前不能遮盖
另一个 kind 的 stale/missing 状态；`targets` 字段列出每个 kind、状态和 receipt 记录的路径。
receiptless 历史 EPUB 仍按兼容规则通过并标明 legacy/`no build receipt`，其目标语言归属保持未知，
不会按文件名猜测。`build-epub` 默认仍只生成原语言版；`--translated` 生成两版，
`--only-translated` 只生成译文版。

### Controlled bibliography and index units

`translation.special_units` is an opt-in policy map with `bibliography: controlled` and/or
`index: controlled`. Omission preserves the historical translator hand-off. The PDF Markdown
`translate` command uses the same strict parser as `special-unit-prepare` and removes only
eligible files from ordinary pending worker assignments; names remain in the full source
inventory and are recorded as `special_pending_files`. Ineligible mixed or ambiguous structures
remain ordinary pending work.

Each hand-off is file-scoped. Bibliography accepts a heading followed by unordered list entries;
the result confirms stable entry IDs and supplies only a translated heading, while apply preserves
all remaining source bytes. Index accepts plain entries with terminal page/range fields or
explicit `see` references. Results map stable IDs to translated terms; apply preserves order,
indentation, list prefixes, blank lines, page references, and heading structure. Unsupported
structures and unresolved cross-references fail closed. Apply receipts bind source, result, policy
version, and target hashes; present controlled-unit artifacts also enter the translated build
freshness receipt. Dedicated outputs still require ordinary per-file and full
`translate-validate` before packaging.

结构判断、润色和翻译不会在本地 Python 进程中完成。每个 Subagent 只处理 worker
manifest 指定的文件；大单元单独成批。polish 使用 `polish_worker_handoffs/`，正文翻译
使用按 TOC 顺序装箱的 `worker_handoffs/`。相邻短章节可以共享一个 worker，但每个
章节仍是独立的语义组；合并 worker 使用按文件分区的直接术语上下文，避免不同章节
串词。同一大章节拆分时，worker 共享章节级术语上下文，但不读取其他章节的上下文。
翻译 TOC 是正文 worker 启动前的独立前置任务，正文 worker 不得修改翻译 TOC。PDF 正文
还接收一个按 `global_toc_tokens` 预算压缩的全书方向性轮廓，但当前章节的精确 TOC
heading contract 始终优先；标题绑定只容忍安全的展示格式差异，不容忍语义改写。普通中文正文还必须通过目标语言内容审计。纯转换分支不生成实体表或
翻译 TOC，但仍必须通过 polish。

### 3.1.1 OCR 证据模式和结构闸门

所有新 PDF 运行都使用视觉 OCR，不存在 `pdf_text.mode` 或其他页面来源开关；
`ocr.secondary.enabled` 是视觉 OCR 结构判断的单一开关，不应在脚注或插图模块中再添加
平行开关。`pdf_text_probe` 只写分类审计信息，`recommendation` 始终是 `ocr_required`。
`refine/pdf_evidence.py` 是脚注和插图共同使用的证据选择边界；旧原生运行使用独立的
native layout 证据（legacy artifact only），它不属于双 OCR，也不因配置残留而运行第二套
OCR：

| 页面来源 | 配置 | 主/次证据 | 结构阶段行为 |
|---|---|---|---|
| 视觉 OCR | `ocr.secondary.enabled: false` | 只有 `pages/` 主 OCR | 忽略旧共识产物；明确的高置信度 OCR 脚注可本地接受，疑难候选交给 Subagent。 |
| 视觉 OCR | `ocr.secondary.enabled: true` | 当前 `ocr_secondary/` + `ocr_consensus.json` | 共识报告和次 OCR sidecar 参与脚注/插图候选比较；差异页必须复核。 |
| `native_text`（legacy artifact） | 无新配置入口 | PDF 原生文本块/坐标/字体；报告兼容字段为 `single_ocr`；多栏页额外记录 `column_major` 阅读顺序 | 仅用于读取旧运行：不运行视觉 OCR、`ocr-correct` 或 OCR 共识；同页上标+小字号的高置信度候选本地接受，其余候选交 Subagent。 |

准备阶段把 `source_kind` 和 `ocr_evidence_mode` 写入候选报告和 manifest。脚注和插图都从
同一个 `pdf_evidence_mode()` 获取该值，并通过 `require_current_consensus()` 检查双 OCR
检查点；它们不直接依赖彼此的 prepare 模块。对视觉 OCR，
校验/应用阶段比较当前配置、候选报告、主/次 sidecar 哈希和共识检查点；对旧原生文字稿，
比较原生 sidecar 哈希，并明确排除次 OCR 文件。任何一项变化都阻断旧结果。这样单 OCR
运行不会误读上一次双 OCR 的 `ocr_consensus.json`，旧原生运行也不会因为目录中存在旧
共识文件而切换证据路径。

整页插图只在 `illustration_bindings.json` 中出现 `full_page_insert` 时影响 `PageMerger`；
脚注只在本地规则接受或 Subagent 决定并经校验后，候选角色为 `footnote_start`、
`footnote_continuation` 或 `footnote_definition` 时移动。脚注的作用域来自 `tree_progress.json` 的完整 `unit_id`，
而不是顶层 TOC；相同 marker key 在不同实际单元中可以重新开始。跨页顺序由页面和 block 顺序保留，
所以“正文 → A 脚注 → B 正文 → A 脚注续文 → B 脚注”不会被错误重排。

集中尾注走独立的确定性归一化路径：`tree_progress.json`/TOC 中 `type: notes` 的文件是
尾注定义源，不要求 Markdown 内再次出现 `# Notes` 标题。定义语法、块续接、marker key
和 schema 恢复合同见[脚注与尾注合同](antigravity-workflow.md#pdf-footnote-and-endnote-contract)。
`footnote-apply` 在生成
`footnote_normalized/` 时识别 `N. text`、`- N. text`/`* N. text`/`+ N. text`、
`N text`、`<sup>N</sup> text` 和已有 `[^N]: text`，并只把与这些定义匹配的普通单元上标
转为 `[^N]`。带列表标记的定义在本地 normalization 中直接改写为 `[^N]: text`，不交给
polish 或 translate Subagent。原始 OCR 单元不覆盖。
对 numbered Notes 定义行中的内嵌 `<sup>N</sup>` 边界，`endnote_review.py` 生成 file/line/kind/column
精确候选；schema 2 决定逐位置审阅，validation 将 `inline_text` 写为 marker、单个空格和去除首尾空白的
后续内容。apply 把已审阅 continuation 写入 `reviewed_inline_continuations`。EPUB 构建从当前
`footnote_normalized/` Notes 中按精确 inline text 和原 key 定位，再从已验证的归一化定义块推导
当前 owner key（可能经过 scope 重编号或定义拆分）；它不依赖原始 `owner_key` 作为最终 owner。
构建还按文件、owner key
和 inline key 比较源与最终文本中的 occurrence 数。证据只在当前 normalization、polish receipt
（译文构建还包括 translate receipt）有效时接受。
可按章重启的重复编号由 `endnote_scopes.py` 配对后改写为 `fnc-<scope>-<number>`；无法
唯一配对（缺少章标题、scope 没有正文 span，或同一 key 有多个定义且引用数超过定义数）时
阻断归一化。围栏代码中的标题和编号行只作为当前 note 的内容，不参与 scope 切换或定义发现。
尾注定义的后续段落和 Markdown 块通过四空格续行保留在定义内，并在下一个定义、明确标题或
已知 scope 边界处停止。单一 `(scope, key)` 定义可供该 scope 的多个引用共同使用；同一范围
存在多个定义时仍按顺序逐次配对，额外引用不猜测目标。
当前 `footnote_candidates.json`、`footnote_decisions.json` 和
`footnote_decision_validation.json` 使用 prepare/decision schema 4；尾注边界歧义及其决定独立使用
schema 2。该输出合同已更新到 `footnote_normalization.json` schema 10，并绑定 version 4 的结果审计。旧 schema 1–9 checkpoint 会失效。
须重新运行 `footnote-prepare`，按新 manifest 的 pending 状态复核并写决定，再运行
`footnote-validate → footnote-apply`。无需重跑 OCR。本次文档/代码维护不自动处理书稿产物；
恢复命令会更新准备合同，并由 apply 重建 `footnote_normalized/` 与成功 checkpoint，用户需按需
备份旧派生结果。

`footnote_subagent_manifest.json` schema 4 绑定 `footnote_review_packet.json` 的 SHA-256。
Reviewer 常规读取 compact packet 和 visual audit manifest；完整 `footnote_candidates.json`
保留作审计与恢复。packet 在准备时从无决定的候选证据生成，validation 回写已验证决定不会改写
packet 或其哈希。缺失、哈希不符或旧 handoff 必须重新运行 `footnote-prepare`，不得跳过证据检查。
各 Markdown unit context 仅内嵌该 unit 所需的候选事实和 exact refs；packet 路径/哈希只作来源证明，
不授权 polish worker 打开全书 packet。manifest 同时绑定每个 unit context 的 SHA-256；loader 验证
source_units、packet provenance、局部 facts/ref 一致性和文件哈希。
`footnote_normalization.json` 的 `endnotes` 子报告记录最终定义键、转换引用数、scope 统计、
双层编号识别数、重复定义和孤立定义，供后续审计。

Polish 校验依据文件角色而不是正文标题检查尾注；EPUB 构建还会拒绝 Notes 单元中残留的
原始编号定义或正文中残留的对应上标。这样页脚脚注仍由页面版面证据决定，集中尾注则由
TOC 语义角色决定，两者不会互相吞并。

### 3.1.2 页面 layout sidecar 和共识比较

每个页面至少有以下文件；旧原生文字运行的 sidecar 使用相同文件名合同，但其 `backend` 和
`source_kind` 为 `native_text`，坐标单位为 PDF page points。新运行不再生成这类 sidecar：

```text
pages/page_001.md          # 主 OCR 的工作流文本
pages/page_001.html        # 有 layout 时的 HTML
pages/page_001.raw.html    # 原始模型 HTML（如后端提供）
pages/page_001.ocr.json    # OCR 或 native-text layout sidecar
```

双 OCR 时，次 OCR 使用同样的文件名写入 `ocr_secondary/`，`ocr_consensus/` 保存逐页比较，
顶层 `ocr_consensus.json` 保存当前配置、源 PDF、失败页和复核页索引。`OCRPageResult` 是
后端之间的共同接口；后端可以只提供 Markdown，也可以提供 `html`、`raw_html`、`blocks`、
`assets`、bbox 和模型信息等增强字段。

共识分两层：

1. 文本比较规范化换行、Markdown 外层格式、链接和脚注分隔符；
2. layout 比较脚注标签、脚注编号序列和垂直范围。

主/次 OCR 可能使用不同的段落粒度。行数、数字序列和脚注垂直范围差异会保留在诊断与候选
报告中；实质文本差异、空结果和共同漏检哨兵才触发正文视觉复核。脚注/插图模块仍可把
候选存在性差异交给各自的 Subagent。

共识 record 的职责边界如下：

- `comparison.status` 和顶层 `action` 只表示正文 OCR 是否需要 `ocr-correct`；`action` 不再
  因 `compare_ocr_layouts()` 的脚注标签、编号序列或垂直范围差异单独变为 `visual_review`。
- `comparison.diagnostics.line_counts_differ` 和 `numeric_markers_differ` 是审计信号；是否
  阻断正文复核由统一的文本比较阈值决定。
- `layout_comparison` 与 `layout_review` 仍必须保留，供 `footnote-prepare` 和
  `illustration-prepare` 作为候选证据使用。它们不能覆盖主 OCR 文本，也不能由本地脚本直接
  决定脚注归属。
- `ocr_consensus.json` 的 schema 当前为 4。`ocr-consensus-rebuild` 必须读取当前
  `pages/ocr_progress.json`、主/次 Markdown、两套 layout sidecar 和当前配置哈希，逐页重写
  record；它不调用 OCR 后端。任何缺失或过期输入都使 manifest 不完整。

因此，维护者不能通过提高 `max_line_delta` 或放宽数字正则来“修复”本问题；正确做法是保持
正文共识与脚注/版面证据分层，并让真正的内容差异进入页图复核。

`agree` 只表示该页通过筛查；`review_required` 表示必须把页图、主 OCR 和次 OCR 一起交给
`ocr-correct` 的 Subagent。任何后端都不能在共识阶段自动取代主 OCR。共同漏检由固定抽样和
页面密度异常信号补充发现。

#### 3.1.2.1 旧原生文字 sidecar 的只读兼容

原生文本输入路径已经删除，`pdf_text.mode`、`extract_native_text_pages()` 和
`use_text_layer` 的新运行分支都不再存在。`pdf_text_probe` 只做分类审计：
`classification`/`detected_recommendation` 保留文字层特征，`recommendation` 始终是
`ocr_required`。probe schema 为 3，旧 schema 不会复用。旧版本生成的
`source_kind: native_text` sidecar 仍可被 refine、脚注和插图阶段只读读取，用于恢复旧输出；
新运行绝不会生成这类页面。

旧 sidecar 的字段合同保持不变：`pages/page_NNN.md` 与带源坐标的
`pages/page_NNN.ocr.json` 并存，后者是脚注和整页插图的版面证据，不是另一套 OCR 结果，
也不是让本地脚本直接替代 Subagent 判断的标签。探测器仍会记录旧 PDF 的多栏审计信息
（`layout_mode`、`reading_order`、`multi_column_pages`），但这些字段不再改变页面来源。

最小结构如下（字段值为示意）：

```json
{
  "schema_version": 1,
  "page_number": 125,
  "backend": "native_text",
  "source_kind": "native_text",
  "coordinate_system": "page_points",
  "page_box": [0, 0, 612, 792],
  "body_font_size": 10.2,
  "formats": {"markdown": "page_125.md"},
  "blocks": [
    {
      "order": 3,
      "label": "Text",
      "bbox": [72, 690, 540, 735],
      "text": "12 A note definition...",
      "html": "12 A note definition...",
      "line_count": 2,
      "source_block": 4,
      "font_size": 8.4,
      "font_names": ["MinionPro-Regular"],
      "flags": 0
    }
  ],
  "assets": []
}
```

维护约定：

- `page_box` 和 `blocks[].bbox` 使用 PyMuPDF/PDF page points；原生稿不能套用 OCR 的
  `0..1000` 坐标启发式。`layout_evidence.normalized_bbox()` 先按 page box 转成 `0..1`
  比例。`bottom_ratio: 0.50` 和 `bottom_intersection_ratio: 0.08` 只是候选召回地板，不能
  单独决定脚注；页面自身的内容尾部和相对块间距会产生自适应版面证据，独立的脚注标签、同页
  上标引用或原生字号/标记证据才可支持本地接受。正文流异常、证据冲突或只有连续数字的区域
  必须降级到视觉审计。
- `body_font_size` 是该页文本 span 字号的中位数。它只用于计算候选块的
  `font_size_ratio`；字号小不等于脚注。
- 每个原生文本 block 的 `source_block` 指向 PDF 原始 block，`order` 保持页面阅读顺序。
  原生文本提取会在一个 PDF block 内按“页底数字开头”拆成多个 layout block，使同页多条
  脚注可以独立复核和定位。
- 识别到的短数字/符号上标在 Markdown 中保留为 `<sup>…</sup>`；sidecar 的原始 `text`
  不被改写。PDF superscript flag 和“字号明显小且位于行上方”只提供上标证据。
- 原生候选检测要求块位于页面候选尾部、以数字加分隔符开头且不是纯数字页码。默认只有同页
  更早位置存在对应 `<sup>N</sup>` 引用、字号比例不超过 `0.88`，并且所在区域与页面相对
  内容尾部对齐的候选，才标记为 `confidence: high`/`local_candidate`，由 apply 后端按
  `footnote_start` 处理；其他候选标记为 `review_required`。字号、坐标、字体和上标仍只是
  证据，不能把普通上标或引用单独升级成脚注。
- `footnotes.auto_accept: true` 会让清晰的页面脚注区域走本地路径，只把异常区域交给视觉
  Subagent；设为 `false` 或使用 CLI 的 `--review-all` 才会把所有候选区域纳入视觉复核。
  `footnotes.native_max_font_ratio`（默认 `0.88`）仍只调节旧原生 PDF sidecar 的字号门槛。

候选报告还会写入 `bottom_detection`：页底 block 总数、页底数字 block 总数、进入候选的数字
block 数、被排除的页眉/页脚与纯数字页码数，以及 `suspected_missed_count`。达到审计条件的漏检
还会进入 `audit_candidates` 和 `footnote_visual_audit_manifest.json`，因此不会只停留在统计层。
只要存在异常区域，准备阶段会复用 OCR 校正阶段的当前 PDF 页面 PNG，并尽量生成区域裁剪图，
把 `visual_file`/`region_visual_file` 写入 manifest 和 Prompt；没有源 PDF 的 sidecar-only 运行会
明确记录图像证据不可用。Subagent 可提交新版 `region_audits`，旧版 flat `decisions` 仍可恢复。

脚注准备报告还记录 `sidecar_sha256`。`footnote_decisions.json` 只能引用候选报告中的
`page`/`block` 地址；`footnote-validate` 会检查 source kind、sidecar 哈希、决定覆盖率、
脚注键和 continuation 的可追溯性。`footnote-apply` 再用相同地址在当前章稿中唯一定位
文本，定位不到、定位到多个或命中正文不唯一时阻断，不猜测替换。

两类来源之所以可以复用同一套 apply 后端，是因为它们都最终提供：

1. 有序的 `page`/`block` 地址和紧凑 review window；
2. 相同的 decision roles（`body`、`citation`、`bibliography`、三种脚注角色）；
3. `tree_progress.json` 的完整 `unit_id` 作用域与跨页顺序；
4. sidecar/source/checkpoint 哈希，可在 apply 前重新验证。

#### 双 OCR 脚注差异合同

主 OCR 可能把页底脚注识别成普通正文，或完全漏掉脚注；次 OCR 也可能把同一脚注拆成多条
物理行。`footnote_prepare` 不把这些行逐条交给 Subagent，而是对 secondary-only 候选按物理
block 顺序聚合：候选的 `block` 是首行锚点，`block_indices` 和 `block_span` 是窗口事实，
Subagent 只需为首行写一条决定。

secondary-only 的 moved decision 必须包含：

| 字段 | 约束 |
|---|---|
| `source: "secondary"`、`page`、`block` | 必须精确命中 `secondary_only_candidates` 的首行锚点 |
| `text` | Subagent 根据页图确认后的最终可见脚注文本；不能直接信任次 OCR 摘要 |
| `source_file` | 当前 `tree_progress.json` 中覆盖该页的 refinement unit Markdown 文件名 |
| `primary_disposition` | `absent` 表示主 OCR 中没有该脚注；`remove` 表示主 OCR 存在重复块 |
| `primary_block`/`primary_blocks` | 仅 `remove` 时必填；apply 会用主 sidecar 唯一定位并删除这些块 |
| `marker_context` | 同一逻辑单元内同编号 marker 不唯一时必填，用来选择正文引用 |

`primary_disposition: absent` 不允许附带主 block 地址；`remove` 找不到、跨 refinement unit
或无法唯一定位主 block 时失败。secondary-only 脚注的正文 marker 也不再使用整个源文件的
“最后一个同编号 marker”作为隐式选择：候选不唯一且没有 `marker_context` 时，
`footnote-apply` 生成阻断报告，不写 `footnote_normalized/`。这是防止复杂脚注被重复追加或
错误绑定到另一处引用的故意 fail-closed 设计。

- `epub/endnote_build_validation.py` 与 `epub/carryover.py`：前者负责 EPUB 构建前按作用域验证集中尾注残留与已核准 inline continuation；后者负责页面边界 XHTML carry-over 段落及其独占脚注的前移和引用重连（`build_epub.py` 保留公开重导出）。
- `refine/footnote_handoff.py`：编排脚注 Subagent manifest 和 Prompt 准备，并委托 `footnote_handoff_prompt.py`、
  `footnote_handoff_visual.py` 与 `footnote_handoff_recovery.py` 处理文本拼接、视觉上下文及恢复定位；
  不持有 projection 或 freshness 实现。
- `refine/footnote_unit_contexts.py`：集中实现 canonical sparse projection、上下文写入/加载、投影重算、
  manifest 哈希核对和输出路径安全校验，供 validation 与 Markdown handoff 直接使用。当单元提供显式、合法的 `part_page_ranges` 时按分片页范围投影以缩小失效半径；
  缺少精确 part→page 映射时继续使用章节级证据与失效范围，不推断分片级页范围。
- `refine/footnote_polish_review.py`：负责 polish 脚注语义问题的证据定位和 scoped review task 构造；
  handoff 只消费其结果，不承载该映射规则。
- `refine/footnote_validation.py`：编排证据加载、纯决策审计与结果持久化；只有已验证结果才会
  更新候选报告并写入稀疏 unit context，不修改原始 Markdown。
- `refine/footnote_validation_evidence.py`：读取并核对当前页面来源/OCR 模式、配置脚注模式、
  sidecar 哈希、双 OCR 共识和视觉审计 manifest；不规范化 Subagent 决策。
- `refine/footnote_validation_audit.py`：纯校验必需候选地址、区域审计和兼容 flat/nested 决策，
  归一化逐条决定并确认 continuation key 可追溯；不访问文件系统或写报告。
- `refine/footnote_continuation.py`：评估跨页续文的版面/语义证据并汇总可审计信号；通过
  惰性候选构造回调复用候选逻辑，不直接决定脚注角色。
- `refine/footnote_signals.py`：集中维护脚注/引用/页眉页脚标签、编号边界和上标解析，
  供候选识别与续文证据层复用。
- `refine/footnote_layout.py`：只提供 sidecar 的归一化版面事实、页尾相对布局、区域 bbox、
  漏检召回统计和紧凑 block 投影；不判断脚注语义，也不写工作流产物。
- `refine/footnote_candidates.py`：构造 OCR/旧 native-text 候选、有限 review window、次 OCR 物理行
  聚合和主次候选匹配；只返回候选事实，不做区域级接受或最终角色决定。
- `refine/footnote_regions.py`：把候选事实聚合为页面区域，集中执行区域边界、独立证据和本地
  接受策略；不构造候选、不渲染图像、不校验 Subagent 决定。
- `refine/footnote_structure.py`：加载 refinement unit/TOC 角色并把 typed unit 边界映射到
  sidecar block；为脚注候选提供保守排除范围，也供 handoff 生成稀疏 unit context。
- `refine/footnote_windows.py`：只生成相邻页面的有序 review window，不猜测跨页续文角色。
- `refine/footnote_visual.py`：复用 OCR 校正的整页渲染，生成区域裁剪图并写入区域级视觉审计
  manifest；不改变候选、决定或 Markdown。

来源差异只停留在“如何生成候选”和“需要多少 Subagent 复核”：OCR layout 可以在明确
标签和几何证据下产生高置信度候选，旧 native layout 则只自动接受同页上标与字号双重匹配的
候选，其余候选保留给 Subagent。

### 3.1.4 PDF 阶段的复用边界

PDF 结构阶段采用“共享证据、分离语义”的边界：

| 共享层 | 负责 | 不负责 |
|---|---|---|
| `pdf_evidence.py` | 页面来源、OCR 证据模式、共识检查点 freshness | 脚注/插图候选的语义判断 |
| `layout_evidence.py` | sidecar JSON、block 文本、bbox 和坐标系归一化 | 修改 Markdown、决定是否移动内容 |
| `footnote_prepare.py` | 脚注阶段编排 | 页面扫描、区域策略、报告写入、Subagent 交接、决定校验、插图分类、页面物理合并 |
| `footnote_options.py` | 配置默认值、模式和选项解析 | 页面扫描、候选判定、Subagent 决定、Markdown 修改 |
| `footnote_consensus.py` | 共识复核页和次 OCR sidecar 路径解析 | freshness 校验、候选判定、Subagent 决定 |
| `footnote_page_scan.py` | 主次 OCR 区域扩展、孤立续注召回、跨页评分和有类型的扫描结果 | 最终脚注角色、报告写入、Markdown 修改 |
| `footnote_continuation_regions.py` | 连续数字区域、几何回溯和候选扩展 | 跨页语义评分、最终脚注角色、Markdown 修改 |
| `footnote_report.py` | 跨页窗口、视觉证据、统计和候选报告持久化 | sidecar 扫描、候选语义、脚注角色决定 |
| `footnote_contracts.py` | 决定角色和可移动角色集合 | 候选识别、视觉渲染、Markdown 修改 |
| `footnote_layout.py` | 归一化 bbox、页尾布局、区域事实和漏检统计 | 脚注语义、视觉渲染、Subagent 决定、Markdown 修改 |
| `footnote_candidates.py` | OCR/旧 native 候选、review window 和双 OCR 候选匹配 | 区域接受、Subagent 决定、Markdown 修改 |
| `footnote_regions.py` | 页面区域分组、边界判断和本地接受证据 | 候选构造、视觉渲染、Subagent 决定、Markdown 修改 |
| `footnote_structure.py` | refinement unit/TOC 角色和 sidecar 排除映射 | 候选语义、视觉渲染、Subagent 决定、Markdown 修改 |
| `footnote_windows.py` | 相邻页面 review window 的有序构造 | 续文角色判断、候选修改、Markdown 修改 |
| `footnote_visual.py` | 整页/区域视觉证据和审计 manifest | 候选识别、脚注角色决定、Markdown 修改 |
| `footnote_handoff.py` | 脚注 manifest、Prompt 与准备阶段编排（委托 `footnote_handoff_prompt.py` / `footnote_handoff_visual.py` / `footnote_handoff_recovery.py`） | 候选识别、context projection/freshness、决定校验、插图分类 |
| `epub/endnote_build_validation.py` | 构建前按作用域检查集中尾注残留与 continuation 凭据 | 改写 Markdown、EPUB 渲染与 ZIP 打包 |
| `epub/carryover.py` | 页面边界 XHTML carry-over 前移与脚注链接重连 | 改写源 Markdown、TOC 解析与 ZIP 打包 |
| `footnote_unit_contexts.py` | 稀疏 unit context 的规范投影、持久化、加载和 freshness/path 校验 | 决定角色、候选识别、Subagent Prompt 编排 |
| `footnote_polish_review.py` | polish issue 到精确 OCR block 的证据定位 | 页面扫描、最终脚注角色、Markdown 修改 |
| `footnote_validation.py` | 编排证据读取、纯决策审计和验证结果持久化 | 候选识别、Markdown 修改、插图分类 |
| `footnote_validation_evidence.py` | 配置/页面来源、哈希 freshness、共识和视觉 manifest 读取 | 决策角色归一化、Markdown 修改 |
| `footnote_validation_audit.py` | 必需地址、区域/决定合同、continuation key 的纯审计 | 文件读取/写入、候选识别、Markdown 修改 |
| `footnote_continuation.py` | 跨页续文版面/语义证据和汇总 | 连续区域发现、最终脚注角色、Markdown 修改、插图分类 |
| `footnote_signals.py` | 共用标签、编号和上标识别信号 | 页面候选编排、Subagent 决策、Markdown 修改 |
| `illustration_prepare.py` | 整页插图候选、图片复核窗口和页面角色 handoff | 脚注归并、章节末尾注释 |
| `footnote_source.py` | 快照只读 refined unit mapping 与原始 Markdown 字节哈希 | TOC JSON 解析、OCR block 定位、脚注归属、编辑或写派生稿 |
| `footnote_apply_inputs.py` | 脚注决定合同、模式和共识 freshness 门禁，并组合 source snapshot 与 endnote 决定 | OCR block 定位、脚注归属、编辑或写派生稿 |
| `footnote_normalization_plan.py` | 读取当前 sidecar evidence，将已验证决定和源快照解析为完整计划，再执行内存转换 | 写派生稿/checkpoint、扫描候选、推断未提供的决定 |
| `footnote_apply_resolution.py` | 将候选与已验证决定按 page/block 定位到源 unit，处理 primary/secondary 来源、`primary_disposition`、章节归属、续注和 `marker_context` 引用绑定 | 修改 Markdown、写 normalization checkpoint |
| `footnote_edit_plan.py` | 持有纯内存 `FootnoteEditPlan`，验证越界/重叠编辑，应用编辑、放置章节末脚注（多片长章脚注总量超过 40k 字符阈值时按引用分片就近落盘并记录 `note_target_files`，避免制造 60k–76k 巨型尾片）并按已给 TOC scope 归一化 endnotes | 文件读取/写入、决定脚注语义或猜测缺失引用 |
| `footnote_apply.py` / `page_merger.py` | apply 协调器先完成计划与转换，再检查源 Markdown inventory 和目标 stale unit，原子写派生稿，最后写有效 normalization checkpoint；page merger 消费已验证决定并生成派生源稿 | 再次猜测 Subagent 决定、在验证计划前写派生正文 |
| `footnote_matching.py` | block 文本变体、源文签名匹配、marker 查找与替换工具 | 工作流编排、决定脚注角色、写 normalization checkpoint |
| `footnote_status.py` | 归一化 checkpoint 的哈希和 freshness 诊断 | 候选扫描、脚注物化、修改 Markdown |
| `footnote_result_audit.py` | 纯函数生成源稿/归一化稿残留标记、scope 编号信号、疑似截断/未闭合定义及 apply 完整性任务 | 文件 IO、校验审核提交、推断脚注语义、移动块、自动补注或翻译 |
| `footnote_result_review.py` | 读取并验证视觉结果审查的精确地址、决定、源/目标/sidecar 哈希与页图 freshness | 生成审计 findings、修改源/归一化稿、决定脚注语义 |

Polish issue 回流诊断区分 `stale_contract` 与当前 `current_issue_mapping_failure`/`invalid_review`。映射在严格唯一性（`match_count == 1`）前提下支持空白/软换行归一化与同页相邻双块唯一匹配；无法唯一映射或 sidecar 无效时写入 result audit blocker 并由 `footnote-validate` fail closed，prepare 仍保留其他成功映射的视觉任务。`polish_footnote_reviews/<stem>.json` 采用按需上报模式：干净分片免写 sidecar（隐式 `clear`），且 `semantic_context_sha256` 与 `polish` resume 上下文仅绑定 `boundary_context_sha256` 而不再绑定只读 `footnote_contexts`；单文件 `polish-validate --file` 同步合并更新主 `polish_validation.json`。首轮 `footnote-prepare` 还会对自动接受候选做纯内存 dry-run `result_audit`，将锚定到 `ocr_markdown` 的残余源标记提前纳入第一轮视觉复核。当当前有效的 `footnote_normalization.json` 及已应用结果审计裁决（`confirmed_not_a_footnote`、`legitimate_non_footnote`、`truncated_source_exception`、`deferred_to_polish`）已精确关闭 sidecar 上报的全部 issue `task_id` 时，`polish_footnote_semantics.py` 允许校验收敛通过（`resolved_by_upstream_audit: true`），避免死循环退回脚注流程。 回流计数由共享 `review_escalation.json` 保存，并按 source/target/context 哈希及排序后的 issue task ID 集合做幂等；相同证据的重校验不重复记轮，授权重试后的首次观测仍从第 1 轮起算。跨页候选报告中的 lifecycle trace 只用于审计，review packet 与 unit context 使用显式字段投影，避免审计措辞变化令无关单元失效。

脚注识别规则或评分发生变化时，应修改 `footnote_page_scan.py`、`footnote_continuation_regions.py` 或 `footnote_regions.py` 对应层，并覆盖主次 OCR 差异与跨页边界；候选到决定的物化规则应进入 `footnote_normalization_plan.py`，由统一计划承接；该 planner 可以读取当前证据以完成定位和计划校验，但不得写派生稿或 checkpoint。Context consumers 依赖 `footnote_unit_contexts.py` 的公开 API，不从 handoff coordinator 取 context。脚注 apply 按“前置门禁/证据快照 → block 定位和 unit/lane 归属 → 引用与定义绑定 → 编辑冲突校验 → 内存纯转换 → 原子写入派生稿 → 结果审计 → success checkpoint”的顺序运行。Apply 在新物化前快照最后成功版本；失败保留诊断证据、恢复原文本并写入独立失败收据，成功版本之间记录逐文件源/目标哈希、resolved block 身份和锚点。Polish resume 只沿旧 polish source 哈希到当前 normalized 哈希的完整链同步唯一精确块；歧义项保持局部 worker 提示，不改写整文件或语义 sidecar。PDF translate resume 可向对应 worker 提供文件级脚注变更摘要建议，提示绑定当前 polish source 与已有译文哈希且不会自动编辑译文。计划和所有绑定必须完整通过后才允许写入；源 unit 的哈希在读取原始字节时快照，写入前重新扫描 `ocr_markdown/*.md` 并与该快照逐项比较，同时先检查 `footnote_normalized/` 是否有不属于当前源 inventory 的 stale Markdown。
候选/决定报告在重流准备期间刷新时，polish 源选择可继续使用仍与 OCR、归一化稿及已记录结构输入匹配的成功基线；这仅用于准备修复，不表示脚注阶段当前有效。Readiness 与 EPUB 构建仍要求完整当前的脚注验证和 apply 收据。

apply 写入 `footnote_normalized/` 后运行 `footnote_result_audit.json`（version 4），并把其文件哈希/版本绑定到 `footnote_normalization.json`（schema 10）。有效决定使用 effective decision version 1，边界上下文投影使用 version 2。该报告也绑定源稿、归一化稿、候选报告和决定校验的当前哈希。只有审计通过，apply 才写有效 normalization checkpoint，未解决 findings 不会通过 `footnote_normalization_status()`，因此 polish/readiness/build 门禁也会阻断。即使派生 Markdown 已写出，它仍是未验证结果，不能据文件存在推断阶段完成。
成功 apply receipt 另记录每个已应用决定的拥有文件和 OCR block 内容哈希。恢复时在 owning unit 内按内容做唯一匹配；若 cleanup 仅改变 block 序号，可据证据重绑决定地址；内容变化或匹配歧义则保留决定并生成局部视觉复核。上一物理脚注末尾出现断词连字符或开放括号等 continuation signal 时，可把下一页第一个合格页首文本块纳入 review-only top recall。召回不会自动决定脚注角色或移动正文；相同当前决定再次运行保持幂等，不提升全局 schema。

apply 后的结果审计输出需视觉判读的线索，包括归一化稿中残留数字上标/疑似编号注释、可能截断或未闭合的定义、定义后的正文边界污染，以及确认候选未进入应用计划。每个非脚注例外绑定一个精确 marker occurrence identity。同一 key 或同一文本重复出现时仍逐 occurrence 核查。疑似注释内标题只有在 reviewed TOC heading span 与实际 consumed source span 于同一页唯一定位并相交时才标为 `confirmed_toc_heading_in_note`，其他情况都保持 `suspected_heading_in_note` 并交视觉复核。编号范围依据 TOC/refinement unit 与章节映射，单文件章节和多分片章节均按实际顺序检查。下降序列仅在精确页面边界分隔记录或 `section_id` 明确变化时作为编号重启，缺少边界证据时生成 `scoped_numbering_reset_uncertain` 视觉复核，不跨重启推断缺号。上游候选召回会把通用 OCR `Text` 块中行首 `<sup>…</sup>` 补入视觉任务，跨页续词若被 OCR 标为普通 `Text` 且含行内上标，在上一物理脚注开放、文本续接断词、脚注列几何对齐并有独立字号/字体或词汇证据时，也会以无 key 的低置信度精确地址进入 visual audit 和 unit context。它只创建复核任务，不自动分类或移动。后续 prepare 会把当前 apply 报告中的未决结果任务投影到同一审阅流程，仅在源稿与归一化稿哈希匹配时复用。已识别的脚注定义和缩进行续段、代码及注释排除在相应正文标记扫描外。

结果审计由现有 `footnote-prepare → footnote-validate → footnote-apply` 循环处理，不增加 operator 命令或独立生产阶段。Reviewer 在 `footnote_decisions.json.result_audit_reviews` 对每个任务提交当前 task ID、证据哈希、全部指定页图和图像理由。确认脚注还要引用精确候选，并在普通决定中具有匹配角色；apply 再验证物化结果。validate 对未决任务要求重新 prepare 生成补充任务，任务仍按源地址和哈希绑定；同一任务第二轮仍不确定则为 `human_review_required`。`disabled` 下审计状态为 `not_applicable`；`endnotes_only` 跳过页脚注候选扫描，但仍审计适用的尾注定义、截断和物化完整性；单/双 OCR 和 legacy native-text 继续按当前证据模式处理。

任一计划、绑定、冲突或写前 inventory 校验失败时只写无效诊断 checkpoint，不写有效 checkpoint。`footnote_candidates.json`/决定验证使用 prepare schema 4，`footnote_result_audit.json` 使用 version 4，`footnote_normalization.json` 使用 schema 10。旧 prepare handoff 和旧 schema 1–9 normalization checkpoint 需重跑 `footnote-prepare → footnote-validate → footnote-apply`，无需重新 OCR。结果审计 version 1–3 的旧 normalization receipt 同样失效。apply 后还需 `polish --resume` 刷新 semantic sidecar，再运行正式 `polish-validate`。旧原始 Markdown、原 OCR 与已有归一化产物不由升级说明授权覆盖或清理，apply 按当前源重建正式派生稿。

新增 PDF 结构信号时，先判断它是共享的几何/证据事实还是某个领域的语义规则。前者进入
共享模块并补一组跨阶段测试，后者只进入对应的 prepare/apply 模块。命令 handler 只读取
配置、传递 CLI 覆盖和报告状态，不复制 sidecar 解析、证据模式或 checkpoint 校验。

### 3.1.3 公式输出契约

PDF/EPUB 的 Markdown→XHTML 处理目前采用两级公式策略：

- 可直接表达的行内公式优先使用 `unicodeitplus` 转成 Unicode；
- 复杂行内公式、块公式和 OCR 后端输出的原始 `<math>` 片段使用 `latex2mathml` 转成 MathML；
- 代码块、行内代码和已生成的公式片段在 Markdown 预处理期间使用占位保护，避免 `*`、表格
  或属性处理器破坏公式；
- 公式失败时保留可读的 LaTeX 退路，并记录日志；公式不是翻译 API 的调用点。

当前没有 `dvisvgm`/XeLaTeX SVG 渲染器，因而普通 EPUB 构建不依赖 TeX Live。若未来增加
SVG，必须作为显式可选能力设计：配置开关、工具链预检、缓存目录、SVG 安全清洗、失败策略、
跨平台测试和 README/AGENTS/维护文档必须同时更新，不能让构建隐式要求安装系统 TeX。

### 3.2.1 书目元数据识别与补全

`metadata_enrichment` 是 PDF→EPUB 与 HTML/EPUB 构建前的独立、证据绑定阶段。`metadata-prepare` 只收集限量本地证据并写 scoped handoff；Antigravity Subagent 对作品身份、出版物适用性、底本关系和字段作语义判断。`metadata-fetch` 在身份和适用性已审核后查询有限公共目录，写入候选缓存；候选不会自动成为可打包值。`metadata-validate` 检查当前 source/evidence 哈希、decision schema、精确 evidence references 和 requested fields；构建器只接收有效报告中的 verified 字段。`metadata-status` 查看阶段状态。默认 `mode: auto`，`required` 仅对明确列出的字段应用要求，`disabled` 跳过。

PDF 和 HTML/EPUB 构建器将 verified metadata 映射到 OPF，并在 build receipt 中绑定有效元数据及其证据/封面依赖；失效或过期收据不能代表当前 package。metadata enrichment 不重跑正文翻译，也不绕过正文和 pipeline readiness 门禁。字段关系、handoff schema、恢复路径和操作员边界见 [`metadata-enrichment.md`](metadata-enrichment.md)。Calibre 自动入库当前不属于系统边界。

### 3.2 高保真 EPUB 工作流

```text
html-prepare（首次）
  → compressed_units/ + 实体提取 handoff
工作区 Subagent 写入 translation_entities.json
html-prepare（再次）
  → 正文 handoff + 元数据 handoff
工作区 Subagent 写入 translated_compressed/ 和 translated_metadata.json
html-validate
  → translate-html_validation.json
build-html-epub
  → 保留原始 HTML 结构的译文 EPUB
```

HTML 翻译服务边界：

```text
commands.html
  → HTMLEpubPipeline（公开兼容 API；高层阶段编排与薄适配）
      ├→ extraction → metadata_preparation
      ├→ translation_validation → metadata_validation + unit_files
      ├→ reporting
      └→ reconstruction
          └→ build_html_epub / HTMLEpubBuilder（公开构建 API）
              ├→ build_contracts
              ├→ package_locator → package_paths
              ├→ package_metadata → metadata_values + package_paths
              ├→ package_navigation → package_paths
              └→ package_resources

commands.novel → NovelExtractor（小说正文提取） + HTMLEpubPipeline metadata API /
                 HTMLMetadataValidator → HTMLEpubBuilder（EPUB 重建/打包）
```

`HTMLEpubPipeline`、`HTMLEpubBuilder`、`build_html_epub` 及其包级导出继续作为调用接口。
`builder.py` 保留公开方法及必要的私有兼容适配（例如分片合并、缓存、report/validation
服务转发）；提取、校验、重建和报表主体分别由下列服务拥有。服务层不反向导入 `builder.py`
或 `commands/`；command handler 通过现有 pipeline/build API 编排阶段。
`html_translation.__init__` 通过惰性公开导出保留包级兼容名称；直接导入 translation validator
不会加载 builder 或 `package_resources`，访问 builder/build API 时才按需载入对应实现。

- `build_contracts.py`：定义 `BuildConfig` 和导航更新失败类型，供构建与重建边界共享。
- `package_paths.py`：提供 EPUB 内相对 href、包内路径限制、安全 XML parser 和导航元素小工具。
  `package_locator.py`：从 extracted package 定位 OPF、NCX 和 nav 文档，并使用这些路径规则。
- `metadata_values.py`：提供书名/作者排序值和 JSON 安全转换；metadata preparation、extraction
  和 OPF 更新共享这些值操作。
- `package_metadata.py`：把已校验的翻译元数据写入 OPF。`package_navigation.py` 更新 NCX/nav
  目标并记录组件状态、warning 和更新数。`package_resources.py` 负责 EPUB 解包、XHTML 替换、
  CSS 归一化、ZIP 打包和输出校验；替换前会校验 ZIP 成员、完整 package path 映射和 Windows
  casefold 冲突，扁平旧译文只在 basename 唯一时兼容。
- `package_identity.py`：校验解码后的 package-relative ZIP 成员路径，并根据完整路径生成稳定、
  Windows 文件名安全的翻译单元 ID。
- `archive_limits.py`：为 EPUB ZIP 中央目录的成员数、单成员展开字节数和总展开字节数提供
  可注入的库级预算。解包在写入前预检声明值，并以有界流复制再次校验实际展开字节；直接 ZIP
  解析器也在打开时预检，并累计有界读取的实际字节。默认值为 100,000 个成员、单成员 512 MiB、
 归档总展开 2 GiB；调用库 API 可传入 `EPUBArchiveLimits` 覆盖预算。
- `extraction.py`：准备 XHTML 压缩单元、mapping、分片和提取 cache，并触发单独的 metadata
  handoff 准备；它拥有源正文提取和压缩阶段。
- `metadata_preparation.py`：生成 `metadata_translation_source.json` 与 prompt，并管理该任务
  使用的上下文；`metadata_validation.py`：独立检查翻译元数据字段、来源 hash 和拒答信号。
- `translation_validation.py`：按单文件或全量检查翻译单元、metadata、标签和角色内容，写入
  schema 3 文件校验 ledger/checkpoint。无版本号 legacy translate-html ledger 仅在有效性检查通过，
  且源、目标和逐单元上下文均当前时兼容复用；安全检查仍照常执行。通过现有
  `validate_translated_units()` 入口可单独运行该阶段，
  不会因此重新提取源 XHTML。
  完整报告按文件写入 `resume_contexts`，ledger 每条记录的 `resume_context` 保存校验时的语言和
  单元术语/TOC 上下文（仅在缺少单元上下文时回退全局上下文）。恢复比较收据绑定的上下文与当前值，
  不只比较最近准备 manifest。上下文变化导致旧版无绑定检查点失效时，父级 manifest 的
  `html_invalidated_checkpoints` 持久化其 fingerprint，防止重复 prepare 重新接受陈旧收据；当前校验
  通过后清除对应记录。
- `unit_files.py`：维护映射合同中的翻译文件 inventory、part 排序/合并与逻辑单元记录。
  `reporting.py`：汇总阶段和导航状态，写翻译报告。
- `reconstruction.py`：按现有 mapping 恢复最终 XHTML，执行构建前校验门禁，读取已翻译 metadata，
  并调用公开 EPUB 构建接口；可用当前产物独立重建，不重新提取源 XHTML。

正文提取、元数据准备/校验、翻译校验、恢复和 EPUB 打包是可分别调用的服务边界。metadata
或导航值在重建/打包阶段更新时不会因此触发 XHTML extraction；重新准备 metadata handoff
仍通过 metadata preparation 阶段显式执行。此拆分没有改变 HTML 工作流顺序或 manifest/report
schema。

HTML 单元要求非空内容一一对应；标签、属性、实体、容器和嵌套关系由本地校验器检查。
HTML 构建还会把 NCX/nav 更新结果写入导航报告；已有导航文档更新失败时默认阻断打包，
只有显式确认参数才能放行。EPUB 只提供其中一种导航格式时，另一种记录为缺失而不是异常。
EPUBCheck 是外部 Java 工具，需安装官方 W3C EPUBCheck 发布版本，并经 PATH 或
`html_translation.epubcheck_path` 提供；warn 模式缺工具时记录跳过（不代表验证成功），strict
模式缺工具时失败。
两个 EPUB 构建路径都先在目标文件同目录写临时 ZIP，再用 `os.replace` 发布；ZIP 写入或
完整性检查失败时异常向上传播并保留已有 EPUB。HTML 重建在发布前按配置运行 EPUBCheck，
严格校验失败时也保留已有成品；warn 模式继续发布并记录告警。HTML packager 直接调用时
同样采用临时文件和原子替换。PDF Markdown 构建和 HTML 重建都通过 PyMuPDF 打开并实际渲染
最终 EPUB；合成回归夹具覆盖中文长段落与标点、多段脚注及双向链接、跨页表格、普通编号段落
与真实列表区分，以及嵌套 TOC 的 XHTML/NCX 锚点。检查包括可见文本、分页顺序、文本边界和
导航目标，不依赖外部字体或固定像素金图。默认测试只写 pytest 临时目录；设置
`PDF2EPUB_VISUAL_QA_DIR` 可额外导出最终合成 EPUB、各页 PNG 和联系表 PNG，供人工检查。

EPUB 正文也使用 2.4 节的章节装箱器。`html-prepare` 先依据原始 TOC 生成
`chapter_groups`，再让 `write_worker_handoffs()` 按 TOC 顺序装入
`translate-html_worker_handoffs/`；
默认允许相邻短分支共享一个 worker，超过文件数、token、单文件字节数、非空行数或章节数
上限时封箱。默认 `max_nonempty_lines` 为 350；超过该值的 EPUB 压缩单元会按连续、平衡的完整非空行
生成有序 `.partN.md`，不拆开标签行或段落行，并在最终恢复时按原 mapping 合并。升级时已属当前的提取缓存
保留既有分片，不重新拆分或重排。`Index` 和 `Bibliography`
即使未超行数预算也会独立成批。
大分支只能在自己的单元列表内拆分，不能和邻章拼接。元数据翻译始终是独立的
`translated_metadata.json` 任务，不计入正文 worker 的章节装箱。

HTML mapping 以 `package_relative_path` 记录解码一次后的完整 ZIP 成员路径；单元 ID 对完整路径
做稳定区分，目录中的同 basename 页面以及同 stem 不同扩展名不会覆盖。TOC 章节装箱使用导航文档
解析出的完整 package path。重建在 `final_xhtml/` 中保留 package-relative 目录，并生成路径身份清单，
让替换阶段把译文写回唯一的原成员。mapping 缺少完整路径的旧产物只在当前 spine basename 唯一时
迁移并复用旧单元名；迁移不改动 `translated_compressed/`，歧义或不支持的 Windows 路径会在解包、
重建或替换前失败。缓存 schema 2 校验路径身份；旧缓存不会绕过新 mapping 合同。

`html_prepare_cache.json` 记录输入 EPUB、当前压缩单元和行数预算的哈希。第二次运行
`html-prepare` 在快照仍然有效时跳过 XHTML 解包、图片/CSS 重读和压缩，只重新生成实体、
术语上下文、元数据与 worker handoff。EPUB 实体提取默认只读取正文等高价值单元，
排除 `Index`、`Bibliography`、`Copyright` 和 `Cover`，排除清单和版本写入实体 manifest。

EPUB 的“合并”只影响 Subagent 的工作上下文：`adjacent_chapter_direct_file_contexts`
按文件提供术语条目，同时允许同一个 Subagent 维持相邻章节的风格连续；恢复和校验仍以
`compressed_units/<name>.md` 与 `translated_compressed/<name>.md` 为粒度。这样不会因为
共享 worker 而破坏 HTML 单元 1:1、目录 href/anchor 或构建时的文件映射。

PDF EPUB 构建中的子章节锚点采用跨 HTML parts 的全局候选排序：精确文本优先，其次只规范化
前导编号分隔符，再允许去编号正文精确且唯一的缺号回退；不同编号、标点差异和相似文本不会
自动命中。标题块优先于段落，原 HTML `id` 保留，稳定锚点以独立别名插入。该构建定位规则不
改变翻译阶段更严格的 TOC 标题绑定校验。

### 3.3 轻小说和 TeX 工作流

- 轻小说：`translate-novel` 准备文本单元和元数据 handoff，Subagent 写入译文，
  `translate-novel-validate` 通过后才能 `build-novel-epub`。
- TeX：`translate-arxiv` 建立独立运行目录和 `translated_tex_units/`，Subagent 只修改译文单元；
  `source/` 通过 `source/` 目录旁的身份记录（本地规范路径、目录/TeX 依赖树或归档文件内容指纹，或规范化 arXiv ID）和源树 SHA-256 核验后恢复。
  旧的无记录快照仅在本地输入可用且树摘要完全相同时兼容恢复；不匹配或无法验证时明确失败并保留旧目录。
  `translate-arxiv-validate` 重建项目并进行本地编译，不能把未翻译的原始工程当作完成结果。

## 4. 依赖方向

推荐依赖方向如下：

```text
CLI → command registry → command handlers
                         ├→ command runtime/context
                         ├→ pipeline policy
                         ├→ format workflow services
                         └→ Subagent contract modules

Subagent contract modules → shared utilities/domain services
Format workflow services  → shared utilities/domain services
```

需要避免的方向：

- 业务模块依赖 `cli.py`；
- 一个格式的 command handler 依赖另一个格式的打包实现；
- 通过兼容门面反向调用具体实现；
- 为了复用一小段逻辑而加载完整的 CLI 或模型客户端；
- 让源文件或 Subagent 生成的文本改变任务合同、访问外部文件或发起网络请求。

## 5. 校验和恢复模型

“目标文件存在”不等于“任务完成”。恢复条件必须同时满足：

1. 目标文件非空且结构校验通过；
2. validation report 记录了对应源文件的 SHA-256；
3. 当前源文件、该单元的 TOC 上下文、实体/术语投影和对应记录一致；全书级上下文变化不再默认使未受影响单元失效；
4. 普通正文的目标语言审计、特殊角色数字保护、TOC 绑定和全量流程报告全部通过后，才允许打包。

Markdown validated 副本遵循 last-good 保留：启动校验不会清空接受目录；各文件通过审计后先写临时候选，核对候选内容哈希及源/目标/上下文快照，再原子替换接受副本。替换前的旧成功字节按内容哈希保存于 `scratch/<task>/previous_validated/`，因此多个文件依次提升时的中断仍留有恢复来源。全量失败的报告只认证当前逐文件结果；旧副本不能替代全量 receipt 通过 readiness/build。全量成功后清单之外的旧副本移至 `scratch/<task>/retired_validated/`，防止旧文件使当前目录 inventory 永远失配。translate 单文件校验在提升候选前检查原始目标的局部 TOC 标题；失败保留旧副本。单文件成功也不把此前失败的 full report 升级为成功，仍需完整的全量校验。

实体表恢复以最后一个成功完成的源快照为基线；prepare 重写 manifest 不会认证旧结果。新增、
删除或修改单元进入局部增量复核，未变化单元保留。格式刷新或满足脚注迁移证明的结果可机械复用；
legacy 输出只在旧成功验证报告哈希与源清单可证明时保留为明确标注的旧基线，否则进入 bootstrap。
语言对变化需重新复核。OCR 的第二套后端则在配置加载阶段完成一致性校验，避免策略层、命令层和
实际 OCR 执行层对同一开关产生不同解释。

脚注候选报告至少绑定主 OCR sidecar 哈希、`source_kind`、证据模式和（双 OCR 时）次 OCR
sidecar 哈希；旧原生文字运行还必须保留 `coordinate_system: page_points` 的 sidecar。脚注决定
只能引用当前候选报告中的 page/block 地址。插图绑定还绑定候选报告哈希、源页哈希、sidecar
哈希和证据模式。`refine-local`、`footnote-apply` 和插图加载阶段都会重新检查这些绑定；
配置从单 OCR 切换到双 OCR，或反向切换时，必须重新准备对应阶段。

### 5.0 PDF 标题范围与独立数字合同

结构 review inventory 收集 heading-like 候选与独立 Arabic、Roman、中文数字行。代码块、缩进代码、
真实 Markdown 列表和脚注定义不作为裸数字候选。任何源行若带 ATX 标记，候选会额外记录
`atx_level`；纯数字 ATX 标题（如 `## I`）因此同时保留“独立数字”和“ATX 标题”两类证据，
Reviewer 不能仅因它是数字就当作普通正文。Reviewer 对每个候选逐项决定 `toc_node`、
`body_text`、`page_number`、`running_header` 或 `ornament`；数字、字号、所在页边都不能自动决定
语义。只有显式 Page/PDF Page 标签、已审核 `page_number` 的精确源行或经校验几何证据允许删除，
其他独立数字保留。

可见标题须在 `boundary_info` 写入 `heading_action: bind`、`start_line` 和 exclusive
`heading_end_line`。布局标题仅在 Markdown 缺失时允许 `heading_action: insert`，并绑定
`heading_evidence_id` 与覆盖插入位置的非空 `heading_checked_range`。插入重复检查只检查锚点起始的
连续标题块；其他位置的同名标题不影响决定。范围重叠、陈旧、无证据、内部切分冲突和页码/绑定标题
同一原行冲突均阻断。PageMerger 对原始源坐标生成一次 edit plan，保留行/边界映射、inline markup、
脚注引用和作者 ID，并将多行标题只物化一次。任何阶段都不通过 node ID 前缀猜测标题来自 layout。

目录层级必须依据原目录和正文共同复核；印刷目录可能省略小节，扁平 outline 不能自动接受。独立裸
数字只能采用 Reviewer 结合上下文明确给定的同级层级。前置封面或编委会可按 review 排除导航，前言
保留。程序不从旧 flat tree 推断缺失语义，也不再从 HTML/sidecar 自动恢复被漏掉的标题。

ATX 标题是正文结构的直接证据，不能被静默降级为普通正文。已接受 TOC 节点的页码范围内，每个带
`atx_level` 的候选必须成为 `toc_node`，或在该候选决定中写明非空的 `reason`（例如 OCR 误把重复
页眉标成标题的局部噪声）。缺少理由时 `refine-local` 直接阻断，避免正文存在多级标题而阅读目录被
压成一级。本地校验只比较源页 ATX 标题、候选决定和树范围，不根据编号值或 `atx_level` 自动生成
层级；是否接受仍是 Reviewer 的语义决定。

### 5.1 原生文字脚注的恢复合同

原生文字运行的最小恢复链是：

```text
ocr-pages --resume
→ refine-local --resume
→ footnote-prepare
→ [Subagent 写 footnote_decisions.json]
→ footnote-validate
→ footnote-apply
```

其中：

- 旧运行若没有 `pages/page_*.ocr.json`，即使 `pages/*.md` 仍在，也必须重新运行
  `ocr-pages --resume`；不能从 Markdown 反推 PDF 坐标和字体。
- PDF 源哈希、页 sidecar、TOC 或已应用的整页插图发生变化时，`tree_progress.json` 和
  脚注的 page/block 地址可能失效。先让 `refine-local --resume` 更新单元，再重新准备
  脚注候选；不直接重用旧决定。
- `footnote_candidates.json` 是候选事实和哈希快照，
  `footnote_subagent_manifest.json` 是 handoff 索引，`footnote_decisions.json` 是唯一的
  人工/模型决定来源，`footnote_decision_validation.json` 是决定门禁，
  `footnote_normalization.json` 是 apply 后的结果检查点。它们的职责不能互换。
  `footnote_candidates.json.continuation_reviews` 保存最后一个显式脚注标签页尾候选出现断词且下一实际页无可追溯续文的缺口；
  `footnote_visual_audit_manifest.json` 为每项列出前后页图及哈希。决定文件必须为每个任务记录
  图像支持的 `truncated_source_exception`、`confirmed_not_a_footnote` 或带可见文本/key 的 `recovered_continuation`。
  校验独立要求该结果，不接受普通 block 角色作为替代；应用只把恢复文本写入唯一匹配的注释定义，
  并要求源注释仍以断词连字符结尾。末页任务只允许原文截断/合法连字符结果；源 Markdown
  与 OCR sidecar 均保持只读。
- `warnings` 是报告和阶段结果中的机器可读记录。显式 `footnotes.mode: disabled` 与 TOC
  `footnote_mode: footnotes` 冲突时必须提示页脚注自动提取/链接创建已关闭，既有 Markdown 脚注仍可能构建；TOC 为 `endnotes_only` 时提示
  集中 Markdown 尾注链接仍可能创建。警告不阻断流程。
- `No page layout sidecars found`、`source_kind`/`coordinate_system` 不一致、sidecar
  hash 过期、page/block 地址无法唯一命中或缺少正文命中，都是源阶段/定位失败，应阻断并
  重建候选；不能用手工改 JSON 或 `--allow-review-warnings` 绕过。

单文件校验会先执行该文件绑定的可见 TOC heading 局部检查，报告写入
`toc_heading_bindings_local`；绑定失败时该文件从 `valid_files` 移除，保留对应的
`translated/validated/` 副本并写入 `retry_required`。该局部门禁在候选提升前针对原始目标执行；check-only 不修改副本。单文件结果仍只提供
checkpoint，不能替代全量校验。源稿、实体表、TOC 或术语上下文变化
只应使受影响的 checkpoint 重新进入 `pending`；旧 manifest 没有单元级上下文哈希时，
为安全起见按整批重新处理。父 manifest 是完整审计/恢复索引，worker handoff 则是只含
当前 assignment 的最小运行投影。

polish 校验对续片的 TOC 保护是上下文感知的：只有文件开头、且确认为当前分支顶层祖先
的重复标签可记录为窄范围例外；书目和索引的页眉启发式则要求重复证据，不以单个短标题、
页码或无句号的出处条目为阻断依据。

## 6. 扩展和维护约定

新增功能时按以下顺序处理：

1. 先确定它属于命令编排、领域服务还是 Subagent 合同层。
2. 将可复用的纯逻辑放入对应的共享模块，不复制到多个 command handler。
3. 在 `commands/registry.py` 注册参数和 handler。
4. 为模块边界、旧导入兼容性、失败恢复和结构校验增加测试。
5. 更新本文件中的模块地图；如果 pipeline 选择、Subagent 总闸、校验门禁或恢复规则
   发生变化，同时更新 `AGENTS.md`。
6. 如果改变使用者可见的功能、配置示例、依赖或命令顺序，同时更新 `README.md`；如果改变
   handoff、manifest、sidecar、validation report 或恢复语义，同时更新
   `docs/antigravity-workflow.md` 或对应专项维护文档。

测试入口为 `uv run pytest -q`（本地约 40 秒，1600+ 用例）。CI 在
`.github/workflows/tests.yml` 中于 `windows-latest` 和 `ubuntu-latest`、Python 3.12 上运行
同一命令；跨平台代码（文件锁、路径处理）必须在两个平台都通过。代码重构不应读取、改写或重新生成用户的书稿和译文输出；
涉及实际翻译时必须重新遵守 [`AGENTS.md`](../AGENTS.md) 的 Subagent 总闸和开工检查。

### 本地工作文件归档

仓库根目录只保留源码、配置模板、文档和可重复运行的测试。一次性翻译脚本、实验切片、
比对结果、审计报告和调试输出统一放在 `.work/<task>/`；`.work/` 是本地工作台，不进入 Git。
PDF/EPUB 流程自己的 scratch 文件放在 `output/<title>/scratch/<task>/`，而 `scripts/` 只放
可复用且准备纳入仓库的工具。正式术语表仍属于 `glossaries/`，不应被移动到工作台。历史
临时文件迁移时要先确认用途，并采用可恢复的移动，不得批量删除未知文件。
