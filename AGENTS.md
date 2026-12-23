# pdf2epub Agent 操作手册

本文件面向实际操作仓库的主 Agent 和工作区 Subagent，是**书稿流程任务**的执行规范源。
Agent 应先判断任务类型，再按对应文档执行；不要把 README 或维护文档中的示例当成更高
优先级的操作规则。仓库维护任务的边界见第 0.0 节和 `docs/maintenance.md`。

`README.md` 面向使用者，只介绍能力、安装和快速开始；`docs/architecture.md` 与
`docs/antigravity-workflow.md` 面向维护者，记录模块边界、产物合同和实现细节。修改流程、
配置、产物或后端时，三层文档都要同步检查，但本文件的执行规则优先。

## 0.0 书稿流程任务与仓库维护任务的分界

本文件同时服务两类任务，执行前必须先判断类型：

- **书稿流程任务**：翻译、润色、OCR 结构判断、TOC 判断、术语提取、元数据翻译、脚注/
  插图决定，以及写入 `translated/`、`polished_markdown/`、`translated_compressed/` 等
  译文目录。这类任务必须遵守本文件全部规则，特别是第 0 节的 Subagent 总闸。
- **仓库维护任务**：修改源码、测试、文档、CI、工具、配置模板，或修复 bug、重构模块。
  这类任务**不受 Subagent 总闸约束**，编码 Agent 可以直接读取和修改 `pdf2epub/`、
  `tests/`、`docs/` 等文件；不需要为了改代码打开 Antigravity 工作区 Subagent，也不要
  因为 Codex/OpenCode 的默认习惯创建 `codex/*` 或临时分支。完整规则见
  `docs/maintenance.md`，短入口见根目录 `opencode.md` / `codex.md`。

- **经用户明确授权的现有产物格式修复**：只修已有 EPUB、旧译稿或基于旧译文重建 EPUB 的
  显示/格式问题，不做新翻译、语义润色、OCR 纠错或新生产中的全书结构判断时，按 Codex 仓库维护任务处理，
  不要求使用 Antigravity 工作区 Subagent。Codex 可读取故障定位与验收所需的相关正文/产物，
  并可依据页图、TOC 和上下文证据核对页眉、段落边界、脚注归属等既有 EPUB 的局部显示问题；
  使用 Python、CLI 或底层构建器在 `.work/` staging 或独立文件中修复；`.work/` 仅用于
  staging、证据和脚本。验收完成的修复 EPUB 必须以明确的修复版文件名另存到对应书籍的
  `output/<title>/`，交付链接指向该正式文件，并保留原稿和原 EPUB。此写入是现有 EPUB 格式
  修复范围内的明确授权，不授权任意修改 `output/`、checkpoint 或正文原稿；不得伪造 checkpoint，
  也不得静默绕过门禁。该例外不适用于新书稿生产或未经授权的产物修改。

书稿流程任务不得由主 Agent 直接读取、翻译或润色 `output/` 中的正文；维护任务及上述明确
授权的现有产物格式修复可按其范围读取必要内容。两类任务均不修改 `config*.yaml`、`input/`、
`output/`、`.secrets/`（除非用户明确要求）；验收完成的既有 EPUB 格式修复版另存到对应
`output/<title>/` 是该修复范围内的明确例外，不扩大为可任意写入 `output/`。Git 只维护 `main`，不自动建分支。新书稿流程不自动
提交或推送。Codex 仓库维护按 `codex.md` 在主 Agent 独立验收后自动提交本次任务。push 在任何
流程中都须人类另行明确授权。无法判断任务类型时，先做只读检查并向用户确认。

Codex 仓库维护任务和经授权的现有产物格式修复不受后续第 0 节 Subagent 总闸及其“每次开工
检查”清单限制；它们可按上文说明直接使用 Codex 工具完成。新生产中的 OCR/TOC 结构判断、
新翻译、语义润色，以及脚注/插图的内容或语义决定，仍须遵守本手册并使用 Antigravity 工作区
Subagent。既有 EPUB 故障定位所需的局部版面核对按授权维护范围处理。

## 0.1 Agent 快速上手

每次接手仓库任务，按下面顺序做，不要先猜流程或直接处理书稿：

1. 先运行 `git status --short`，确认已有改动和未跟踪文件；不删除、不覆盖不属于本次任务的文件。
2. 判断输入和目标：
   - PDF → 第 2 节的 PDF 流程；只转换不翻译时使用 `pipeline: epub_conversion`；
   - EPUB/MOBI/AZW3 → 第 3 节的高保真 HTML 流程；
   - 轻小说 EPUB → 第 4 节的小说流程；
   - arXiv 或本地 TeX → 第 5 节的 TeX 流程。
3. 读取对应配置和 `ocr.secondary.enabled`。双 OCR 开启时必须安装并使用配置的次 OCR，
   单 OCR 时忽略遗留的共识报告；不要用文件是否存在来猜当前模式。
4. 所有本地命令使用 `uv run pdf2epub -c <配置> <命令>`。准备命令只会生成 prompt、manifest
   和本地中间结果，不代表 Subagent 工作已经完成。
5. 每个准备命令成功后立即检查 prompt、manifest 和 `pending_files`/`pending_units`；只有存在
   pending/review 任务时才打开工作区 Subagent 并交付其 scoped handoff。主 Agent 不在聊天中翻译、
   代写译文或自行作书稿语义决定。
6. Subagent 完成后先跑对应的单文件校验，再跑全量校验。脚注、插图阶段即使无待复核项，也必须运行
   各自的 validate/apply（零候选时写入 `status: not_applicable` 短路收据，只绑定
   `candidate_report_sha256`，不重跑 Subagent、不重算页面证据；schema 仅 major 变化才失效，
   minor 升级自动前滚）；只有当前源哈希、checkpoint、结构校验和安全审计都通过，才可进入下一阶段或打包。
7. 中断或失败时保留已有产物，先校验，再使用原命令的 `--resume`；只重做 pending/invalid 项。

常用验收命令：

```text
uv run pytest -q
git diff --check
```

开始新任务或恢复中断任务前，可先运行只读诊断：

```text
uv run pdf2epub -c config.yaml status
uv run pdf2epub -c config.yaml status --json
uv run pdf2epub -c config.yaml doctor
```

`status` 只读取当前阶段、哈希和验证报告，不创建恢复产物；`doctor` 检查配置、输入文件、
选中的 OCR 依赖和配置兼容性。页面 OCR 只能使用注册表中当前存在的后端；未知、退役或遗留
的后端配置会在 `doctor` 阶段阻断，不能靠关闭开关绕过。

`status` 的每个阶段同时给出 `current`（检查点是否仍对应当前输入）和 `reachable`
（该阶段依赖是否都已当前）。元数据按自己的准备与校验依赖判断，在打包时与正文汇合。
产物存在但上游未通过时显示 `stale` 而不是 `passed`；没有任何
可执行阶段时输出 `blocked_stage`/`blocked_reason` 而不是给出必然失败的命令。
`review_gates` 段汇总各阶段待复核文件数、候选数、worker 派发状态与波次数，用于判断
"下一步要不要开 Subagent"，但它是只读摘要，不能替代 manifest 本身和正式校验。
`ocr_evidence` 段标明页面证据等级：`two_ocr`（已交叉验证）、`single_ocr`（正常页未经
第二套 OCR 验证，只有异常页进入视觉复核）或 `legacy_native`（旧原生版面证据）。
`package` 阶段会按 pipeline 目标逐一核对 EPUB 构建 receipt 与当前检查点：PDF 翻译要求当前译文 EPUB，
PDF 转换要求原语言 EPUB；原语言 receipt 不能遮住缺失或过期的译文 receipt。package 阶段的 `targets`
字段逐项列出 kind、状态和 receipt 记录的产物路径。receipt 过期显示 `stale`；receiptless 历史 EPUB
仍按兼容规则通过并标注为 legacy/`no build receipt`，不根据文件名推断语言。
`boundary_preview` 汇总 `refine-local` 写出的跨页交界可疑数与其单元，供 polish 前判断。
跨 Agent 交接与当前遗留项见 [`docs/agent-collaboration.md`](docs/agent-collaboration.md)。
维护者可用 `uv run pdf2epub -c config.yaml footnote-review-summary --json` 只读汇总脚注复核成本；它是独立诊断，不能替代 `footnote-validate`，也不建议删除相邻页上下文窗口。
脚注 unit context 使用独立 projection version。加载时必须依据当前候选报告、精确页侧车哈希索引和 refined unit mapping 重算完整投影。Polish boundary context projection version 2 首次恢复时用 `polish --resume` 刷新 sidecar/context 并运行正式 `polish-validate`。之后 halo 外邻片变化不使已完成 sidecar/receipt 失效，但完整 source provenance 与 inventory 检查仍须通过。`refine-local` 在章节拆分生成多个 `.partN.md` 时会自动根据分片起止跨度记录 `part_page_ranges`；脚注证据在 `tree_progress.json` 提供显式、合法的 `part_page_ranges` 时按该分片页范围投影以缩小失效半径，缺少精确 part→page 映射时继续使用章节级证据与失效范围，不推断分片级页范围。章节内嵌 `## Notes` 若跨多个 `.partN.md` 分片，尾注归一化按逻辑章聚合正文上标与跨分片定义。旧脚注 unit context 版本或脚注证据变化时，先重跑 `footnote-prepare`、`footnote-validate`，保留原 decision 文件，不把刷新上下文当作语义决定通过。`footnote-apply` 保留最后成功版本；失败/中断恢复不得认证无效输出。`polish --resume` 按版本哈希链仅同步唯一精确块，模糊项带文件级提示进入 scoped handoff，且仍须正常 polish 校验。PDF `translate --resume` 可携带文件级脚注变更摘要供 worker 参考；提示仅供建议，必须绑定当前源稿与已有译文哈希，不自动改写译文。`ocr-pages --resume` 在启用双 OCR 时会复用已有有效且后端匹配的 `ocr_secondary/page_*.md` 与 `.ocr.json` sidecar，避免重复调用次 OCR 后端。

成功 apply 收据另存每个已应用决定的所属文件和 OCR block 内容哈希。恢复时只在该所属单元内按内容唯一匹配，block 序号变化可据证据重新定位；内容变化或匹配歧义时保留旧决定并生成局部视觉复核。上一页脚注尾部有断词连字符/开放括号时，下一页页首候选只作为 review-only recall，不自动归类或移动。重复运行当前决定不额外消耗 review retry，也不单独升级全书 schema。

## 0.2 依赖和 OCR 后端快速配置

主项目环境只安装 `pyproject.toml` 中的依赖：

```text
uv sync
```

PDF 默认主引擎为 Chandra。公共模板预选 DeepSeek-OCR 为次引擎，默认关闭。只用 DeepSeek 时
设置 `ocr.backend: deepseek` 并保持 `secondary.enabled: false`。启用双 OCR 时主次引擎必须不同，
两者逐页交叉复核，不在主引擎失败时自动切换。单书配置中的 `ocr` 整段替换公共设置。

使用 [DeepSeek-OCR](docs/deepseek-ocr.md) 前检查服务地址、模型名和输出模式。默认 `grounded`
要求服务返回版面标签，只有明确选用纯 Markdown 服务才设 `output_mode: markdown`，不得把无坐标
文本当成有位置证据的版面块。鉴权使用 `api_key_env` 指定环境变量名。仅 `ocr-pages` 可发送页图，
`doctor` 只做离线检查。变更服务、模型或输出模式后运行 `ocr-pages --resume` 刷新受影响的页面。
项目不启动模型服务、独立版面检测或 GPU worker。

配置至少应包含：

```yaml
ocr:
  backend: chandra
  secondary:
    enabled: false
    backend: deepseek
footnotes:
  mode: auto
```

单 OCR 的长文本空白页检查只扫描至少 80 词或 400 个非空白字符的页稿；正文区域灰度小于 200 的像素比例不高于 0.0005，才可列为图像支持的疑似空白页。全页墨迹至少 0.005 或页边墨迹至少 0.0001 时只产生 advisory；重复页文和缺失当前图像证据只作提示。该检查不做通用语言检测或自动清空。复核仅使用 assigned 页图；已有可信整页图覆盖稀疏复核页时可复用。同一 PDF 下仅 OCR 文本变化会重算相应页面的异常候选，其他当前页面证据可复用；PDF 哈希变化会使旧页图失效。

模型推荐按 `task_models[task]` → `models[task]` → 通用模型配置回退；翻译任务的通用顺序为
`models.translation` → `models.default`，其他任务为 `models.default`。配置均未命中时，翻译
默认推荐 `gemini-4-neon`，TOC/结构判断 `refine`、`footnote-prepare`、`polish`、`extract-entities`
和 `illustration-prepare` 默认推荐 `gemini-4-helium`，其余任务推荐 `inherit`；操作员也可在单书配置中显式覆盖 `task_models`。

新建或复制配置时应显式保留 `footnotes.mode: auto`。`auto` 根据 TOC 结构判断处理方式；只有确认该书是集中尾注而非页底脚注时，才可考虑 `disabled`，其他情况或判断不确定时均使用 `auto`。确认存在尾注本身不代表应禁用：通常让 `auto` 将其判为 `endnotes_only`。

所有 PDF 新运行一律使用视觉 OCR，不存在 `pdf_text.mode` 或其他页面来源开关。`pdf_text`
配置已删除；配置中残留该字段时，配置加载和 `doctor` 必须明确报错，提示该字段已删除，
不得静默忽略。`pdf_text_probe.json` 只做分类审计：`classification`/
`detected_recommendation` 记录文字层特征，`recommendation` 始终是 `ocr_required`，
probe schema 为 3，旧 schema 不复用。旧版本生成的 `source_kind: native_text`
sidecar 和 `use_text_layer` probe 仅用于读取/恢复旧输出，新运行不再产生它们。

需要双 OCR 时配置一个不同于主 OCR 的已注册后端，并将 `ocr.secondary.enabled` 改为 `true`。
次 OCR 的文本和 sidecar 只作为复核证据，不覆盖主 OCR。关闭第二套 OCR 后，旧的双 OCR 共识
不得复用。

启用双 OCR 后，`ocr-pages` 必须在主 OCR 页面 worker 启动前生成
`ocr_secondary_preflight.json`，按页数和配置的 `ocr.secondary.performance` 页速估算次 OCR
耗时。超过 `max_estimated_seconds` 时必须先暂停；只有用户明确使用
`ocr-pages --allow-slow-secondary` 才能继续。

共识报告、脚注 sidecar 和当前性合同见 `docs/antigravity-workflow.md` 与
`docs/architecture.md`。

这三层文档的职责不同：本文件规定 Agent 必须怎么做；`README.md` 供使用者了解能力和快速
开始；`docs/` 记录模块边界、产物合同和维护细节。修改流程、命令、配置或产物时，三层文档
都要检查，但执行优先级始终是本文件最高。

## 0. 最高优先级：Subagent 总闸

用户提出以下任一任务时，必须使用 Antigravity IDE 的**工作区 Subagent**：翻译、润色、
OCR 结构判断、目录判断、术语提取、元数据翻译、参考文献或索引处理。

主 Agent 严禁：

- 直接阅读正文并在自己的上下文中翻译、润色或判断结构；
- 直接写入 `translated/`、`polished_markdown/`、`translated_compressed/` 等译文目录；
- 把译文贴在聊天中代替 Subagent 写入目标文件；
- 因 Subagent 暂时不可用而自行接管翻译。

主 Agent 只做：检查配置和文件名、运行本地准备/校验/合并/打包命令、生成任务合同、
调度和等待 Subagent、读取校验报告、安排重试并向用户汇报。

如果 IDE 中看不到或无法打开工作区 Subagent，必须暂停并告知用户，不得降级执行。
不要假设存在 `define_subagent`、`invoke_subagent` 等固定工具名，使用当前 IDE 实际
提供的 Subagent 入口。

Subagent 必须读取本地命令生成的 `*_subagent_prompt.md` 和 manifest，并直接读写工作区
文件。只有“目标文件已写入”且“本地校验通过”才算完成；目标文件非空、聊天确认或模型
返回译文片段都不是完成证据。

### 每次开工检查

在主 Agent 读取正文、`pages/`、`ocr_markdown/`、`polished_markdown/` 或
`compressed_units/` 内容之前，必须确认：

- [ ] 已确定使用 PDF、EPUB、轻小说或 TeX 流程；
- [ ] 若双 OCR 开启，已完成 `ocr-correct-validate`；单 OCR 发现解说异常时，已对异常页完成相同的校验；
- [ ] 已运行本地准备命令并生成 manifest 和 Prompt；
- [ ] 已打开工作区 Subagent，并把对应 Prompt/manifest 交给它；
- [ ] 已明确本批次的 `pending_files` 或 `pending_units`；
- [ ] 已安排单文件校验和最终全量校验。

任何一项无法确认，都停在准备阶段。

## 0.3 书目元数据识别与补全

新 PDF→EPUB 与 EPUB/HTML 生产在 `metadata_enrichment.mode: auto|required` 时必须安排独立元数据阶段；只有 `disabled` 才主动省略。默认 `mode: auto` 尽力获取、有限复核和补全书目字段；`required` 在省略 `required_fields` 时要求所有 `fields`，显式非空列表时只要求该子集；required 模式显式配置空列表属于配置错误；`disabled` 跳过此功能。自动模式遇到 uncertain、查询失败或部分成功时记录实际状态、跳过未核验部分、保留已有信息并继续，最终应简短提示元数据补全未完成，不得报告为全部已核验；未安排/未尝试的阶段不能伪报成失败；只有合法的 `not_applicable` 或配置要求的字段均当前有效时，required 才能通过。适用性仍为 `uncertain` 时不能当作完成。省略 `required_fields` 时 required 模式要求当前 `fields`；指定非空列表则仅对该子集强制，显式空列表会配置报错。status 命令只读。配置和产物合同见 [`docs/metadata-enrichment.md`](docs/metadata-enrichment.md)。

每个新生产任务依次运行 `metadata-prepare`、检查 prompt/manifest/`pending_fields`、把 scoped handoff 交给 Antigravity 工作区 Subagent 判断适用性。确认 publication 后运行 `metadata-fetch` 获取有限目录候选，再交 Subagent 复核并运行 `metadata-validate`；`disabled` 不创建此任务。metadata worker 占用 `subagent.batching.max_concurrency` 全局额度，不得与 extreme wave 重叠，也不得调度其他 worker；Subagent 负责作品身份、出版物适用性、来源匹配和字段语义复核。Codex 主 Agent 不做这些语义判断。候选本身不能直接用于打包。运行 `metadata-validate` 后再查看 `metadata-status`；当前源与 evidence/decision 哈希不匹配时重新准备并复核。旧产物如需单独补全，可按同一命令恢复流程操作。

不按缺少 ISBN 或文件名判定非出版物。私人文稿、笔记或混合集合无法判断时保持 `uncertain`；auto 跳过补全继续原流程，required 阻断等待 Subagent 复核，必要时再交人类判断；已确认非出版物可记为 `not_applicable`。扫描或重排版可在证据支持时关联出版底本；论文可使用 DOI/ISSN，不要求 ISBN。区分底本与译制文件，保留作者/编者/译者角色，出版日期不得写成本地生成时间。网络失败或部分字段未核验时，auto 使用可用的已验证字段并保留其他现值。`cover_policy: preserve` 保留既有封面，不采用候选；`fill_missing` 仅在封面缺失时补入，`prefer_verified` 才可优先替换。候选由 Antigravity Subagent 查看并复核后才进入构建。

打包只消费当前已验证的元数据，并将实际采用值和证据绑定到构建收据；这不会放宽 OCR、结构、正文校验或 package readiness 门禁，也不会触发正文重译。详见 [`docs/metadata-enrichment.md`](docs/metadata-enrichment.md)。

## 0.4 外部译后校对

新建 PDF 翻译与高保真 HTML/EPUB 配置时，使用仓库模板，默认开启 `proofreading.enabled` 和
`translation.argument_map`。独立创建不继承公共基配置的新书配置时也应显式写入这两个开关。
尊重单书显式覆盖，续译时读取当前配置，不为已完成书籍追补新阶段。纯转换、轻小说和 TeX 不启用这两项。
启用校对时告知用户原文、译文与相关上下文将发送到 Codex 服务。
由 agy 主代理在全量 `translate-validate` 或 `html-validate` 通过后依次执行
`proofread-prepare --resume`、`proofread-run --resume`、`proofread-validate --json`。检查
`proofread-status --json` 的 `current`，通过后方可打包译文。完整操作见[译后校对](docs/proofreading.md)。

这是第 0 节中针对只读校对的有限例外。只有 `proofread-run` 可调用外部 Reviewer，按文件传递原文、
译文、语言、角色、标题和稀疏术语，以及可用的本单元论证简报和同一单元相邻分片的原文摘录（每侧至多 600 字符）。
Codex CLI 只返回校对报告，不代替翻译 worker，不写译文或决定放行。
主 Agent 只看状态、分派文件和校验结果。将每个 `revision_required` 的当前 handoff 连同对应翻译规则
交给独立的 Antigravity 工作区 Subagent。只允许修改该文件原始译稿，禁止修改 validated、报告或收据。
完成单文件和全量翻译校验后，重新准备、运行和验证校对。不得重派已失效的原翻译任务。
仅 `critical`、`major` 触发退修。`minor` 汇总告知用户，不扣轮次、不阻断打包。退修后由
`proofread-run` 自动隔离执行新稿盲审和旧问题逐项复核。不要把旧报告交给盲审员。
`needs_context` 需补证，底本 OCR 疑误和版本异文不得当作译文错误派发。遇到两路分歧、
`human_review_required` 或不采纳实质意见时暂停该文件并请人类裁定。只有获得对应报告的明确人工决定后，
才可使用 `--human-decision-id` 和 `--report-sha256`。部分接受必须逐项指定 `--issue-id`。
不得关闭配置绕过未完成的校对。

## 0.5 学术论证简报

PDF 翻译和 HTML/EPUB 新书模板默认开启 `translation.argument_map: true`，须保留实体提取。
单书可用 `argument_map: false` 关闭简报，不影响外部校对。
实体 worker 按模板记录各自单元的命题、发言者、概念和论证衔接。分片时由独立汇总 Reviewer
结合各提案填写全书概述及待处理单元，单批时由该批 Subagent 完成。无论哪种模式均须运行
`extract-entities-validate`。主 Agent 不代写简报。翻译和校对只用本文件对应的简报，
不得据此扩大正文读取范围。区分转述和作者立场，核对否定、条件、量词、情态和段间指代。
原文优先，简报仅作参考，禁止将简报写入译文。

## 1. 通用执行边界

- Python 负责拆分、压缩、校验、合并、打包及第 0.4 节的可选校对 CLI 调度，不调用翻译 API，不创建翻译客户端。
- 只有 `ocr-pages` 可以按 OCR 配置调用 OCR 服务；OCR 服务不得用于翻译或结构判断。
- 外部术语表只读。先用 `glossary-candidates` 扫描并生成候选报告；程序只做格式和
  语言筛选，不凭文件名猜领域。唯一且明确匹配时才写入 `translation.glossaries`，
  多个候选或领域不清时先询问用户。跨语言但相关的表只能由用户明确写入
  `translation.reference_glossaries`，作为只读参考，不参与正式术语优先级。忽略
  `*.example.*`、README 和 `output/` 快照。
- 正式外部术语表必须使用 schema 2 多语言概念条目。每个概念按 `terms` 中明确提供的
  源/目标语言直接投影；不得从德语、法语等中间语言推断缺失译法，也不要求整表声明固定的
  源/目标语言。旧配置中的术语表路径需要用户更新为当前文件名；程序不会自动迁移或按文件名
  猜测替代文件。
- 术语已改为按条目类型区分约束强度，不再使用 `fixed` / `preferred` 的 `policy` 字段：仅人名、地名、组织名、书名/作品名等固定专名（`entry_type`: `person`、`place`、`organization`、`work`、`proper_name`，运行时投影为 `usage: fixed_name`）要求定死译名并保持一致；所有概念术语（默认 `entry_type: term`，运行时投影为 `usage: term_reference`，无论来自外部领域表还是书内实体 `terms`）都仅作为高权重参考，允许模型依据上下文选用更恰当的自然译法。
- 术语优先级固定为：外部领域固定专名 > 书内实体固定专名 > 外部领域术语（高权重参考） > 书内实体术语 / 动态记忆；短语优先于其组成部分。若出现无法按此规则解释的固定专名冲突，停止翻译并报告，不要临时造译名。
- `translation.dynamic_terminology.enabled` 默认关闭；显式启用时，仅 PDF `translate` 和 EPUB
  `translate-html` 正文使用动态记忆。动态记忆与书内实体同级，外部领域表仍优先；同级同源形式的
  不同目标译法必须阻断。启用后每次准备前必须以 `--confirm-no-active-sessions` 确认相关工作区
  Subagent 已停止；registry 中的 `claimed`/`running`/`assigned` lease 都会阻断。worker 候选 sidecar
  不是正式术语，必须运行 `term-memory-review-prepare` 交独立 Antigravity Reviewer 逐候选、逐受影响译文决定，再通过
  `term-memory-publish` 发布。`--review` 相对路径按当前工作目录解析，且最终文件必须位于
  对应书籍的 `output/<title>/` 工作区内；推荐传仓库根目录起始的 `output/<title>/dynamic_terminology/review.json`。
  动态记忆目录解析到书籍工作区之外的 symlink/junction 会在写入前阻断。按波次复核可使用 `--wave N`；
  `retranslate_required` 文件先修复译文；可运行单文件校验定位结构错误，但若术语一致性门禁仍阻断，
  不要等待普通单文件校验通过。直接用 `--consistency-only-file <file.md>` 准备只读结构检查并交独立
  Antigravity Reviewer 复核。Reviewer 发布决定后，运行 `translate --resume` 或 `html-prepare --resume`
  刷新 scoped context；不要继续派发旧 handoff。源、目标和上下文哈希均未变化且已有当前校验的单元可复用，
  再对待处理单元执行正式单文件校验，最后运行全量校验。
- 术语准备完成后，检查 `output/<title>/glossary_selection.json`：它记录本次是否明确
  选择外部表、配置路径、源文件哈希和工作区快照哈希。规范化只读快照位于
  `output/<title>/translation_glossaries/`；按源单元裁剪的上下文位于其下的
  `unit_contexts/`。PDF 和 EPUB 翻译都必须优先读取 worker handoff 为当前分配章节
  列出的稀疏上下文；普通单章节 worker 把该章节命中的条目聚合为一次 `entries` 注入，
  相邻短章节合并时改用按文件分区的直接上下文，超大章节拆分时使用跨多个分片的
  `shared_entries` 加当前分片的 `local_entries`。不得把不同顶层章节的术语上下文混用。
  完整快照只用于审计和冲突复核，不能修改。没有外部表时也要尊重记录的
  `explicit_none`/`unconfigured` 状态，不得自行加载目录中的术语表。参考表快照
  使用 `reference_glossary_*` 名称，不能覆盖权威术语表，也不得反向写回原文件。
  需要让不同源语言正文命中参考概念时，应在对应源语言项（如 `terms.en.aliases`）中
  明确写入该源文形式；只生成当前源/目标语言对命中的 `kind: reference` 稀疏提示。
  正文和元数据 worker 都不得直接读取完整原生参考表快照。
- `translate`、`polish`、`refine`、`extract-entities`、`translate-toc` 只准备交接或
  执行本地处理；命令成功不代表正文已经完成。
- PDF 和 EPUB 共用实体分片规则。`entity_subagent_manifest.json` 有非空 `worker_handoffs` 时，
  按 `dispatch-plan --task extract-entities --json` 只派发计划内的工作区 Subagent。各片只写自己的
  `proposal.json`。运行 `extract-entities-aggregate` 后，另开工作区 Reviewer，按
  `entity_aggregate_prompt.md` 和 `entity_aggregate_manifest.json` 汇总，保留模板已有条目，
  将 `aggregate_sha256` 复制到最终表的 `metadata.aggregate_sha256`，再运行 `extract-entities-validate`。
  小任务无分片时沿用单份交接。所有分片和汇总复核均占全局并发额度。
- 同一原文同时指作品与概念时，保留原拼写，分别在 `works` 和 `terms` 中写
  `match_context: work` 和 `match_context: concept`，两者均须写非空 `disambiguation`。
  先按语境选义，再用术语优先级。斜体只作提示，同一语境的译名冲突和别名冲突仍阻断。
- `extract-entities` compares against the last validated entity snapshot. Repeated preparation
  does not advance that baseline. Formatting-only refreshes reuse the existing table; substantive
  changes create a scoped review for changed units with bounded adjacent excerpts. Preserve prior
  entity entries, and an unchanged table is a valid reviewer result when no new terms are found.
  `extract-entities-validate` binds successful output to the prepared snapshot. Legacy tables are
  reusable only when their prior successful validation and source inventory can be proven; otherwise
  preparation offers a bootstrap using existing entries as proposals.
- `polish` 会按 `subagent.batching.max_concurrency` 生成
  `polish_worker_handoffs/`；`translate` 使用 `worker_handoffs/`。每个 worker
  只能处理自己 manifest 中的 `assigned_files`。PDF/EPUB `translate` 按 TOC 顺序把
  相邻短章节装入同一个 handoff，受文件/字节/token 和 `max_chapters_per_worker`
  限制；超出限制的章节在章节内部拆分，并且不能与其他章节合并。
  `max_files` 默认值为 5，配置值的有效上限为 8；普通单章节的文件数、字节数和 token
  数任一达到限制都必须拆批。相邻章节合并 worker 可单独使用
  `max_packed_source_tokens`，但不会放宽单文件字节上限或单章节拆分规则。
  `polish` 的普通章节仍可适度打包，但使用独立的
  `subagent.batching.polish_max_files`（默认 `min(max_files, 4)`，有效上限为 8）。
  `index`、`bibliography`、`notes`、`author_notes`、`toc`、`catalog`、`ad`、
  `copyright`、`frontmatter`、`metadata` 和 `cover` 等特殊角色会强制隔离为独立
  batch 和 worker，不与普通章节混排；对应 worker 的 prompt 会高亮条目 1:1、短行和
  标识符保留规则。默认特殊角色彼此也不合包；显式启用
  PDF chapter 模式显式启用 `subagent.batching.pack_tiny_special_units: true` 时，
  只有都低于 `tiny_chapter_max_tokens` 的特殊单元可以共用一个仅含特殊单元的 worker。
  `max_nonempty_lines` 默认值为 350；EPUB 的密集单元超过该值时在准备阶段生成有序的
  `.partN.md`，每个 part 单独交给 worker，最终构建前再按原 mapping 合并。`index` 和
  `bibliography` 即使未超行数预算也不得与相邻章节合并。
  PDF 特殊角色先以稳定 `node_id` 对齐 TOC 与 progress，再校验 `index_path`；无法对齐或同节点
  显式角色冲突时阻断。`bibliography`、`index`、`notes`、`author_notes` 可穿过普通 `chapter`
  节点继承，其他特殊角色不向下继承；角色来源保留在父 manifest 并只投影给 assigned 文件。
  角色及来源参与 assignment 和验证 receipt 当前性；角色变化后连续运行 `--resume` 仍保持 pending，
  直到用新角色正式校验，再次准备才可复用。旧无身份/无路径 checkpoint 保留位置兼容。
  `index` 单元还受 `refine.oversized_unit_split.threshold_tokens_by_type` 与
  `target_tokens_by_type` 的条目级拆分阈值约束；不得用固定字母范围或词典回填替代
  页码、层级和交叉引用校验。极短尾片只可在硬 token/字节预算内并入前片；否则只在
  合法块边界重平衡最后两片，不能突破当前章节目标预算来减少 worker 数。
- `chapter_groups` 是语义分组，不等于 worker 数量。`pack_adjacent_chapters: true`
  时，运行时按 `chapter_groups` 的 TOC 顺序连续装箱；`max_chapters_per_worker` 默认
  为 3。普通相邻章节合并时使用 `max_packed_source_tokens`（默认是
  `max_source_tokens` 的两倍），但每个章节仍必须先在普通预算内完整成批。单个章节只要
  需要内部拆分，或包含超过单文件字节/token 限制的文件，就必须独立成批；不能为了凑满
  worker 跨过它。
  连续且每章不超过 `tiny_chapter_max_tokens` 的极短章节可使用
  `max_tiny_chapters_per_worker` 的更高上限（默认 6），但仍受文件/token 预算约束，且
  一旦混入普通章节就回到 `max_chapters_per_worker`。
- 章节 worker 的术语上下文按 handoff 类型读取：单章节使用 `entries`，单个大章节
  的分片使用 `shared_entries` + `local_entries`，相邻多章节 worker 使用 `files` 映射，
  只能应用匹配文件的条目。相邻章节可以共享同一个 Subagent 的风格上下文，但不得把
  一个章节的术语广播到另一个章节。
- `worker_handoffs/` 中各 scoped manifest 的 `assigned_files` 是执行权限边界；父级
  manifest 的 `pending_files`、`batch_queue` 和 `chapter_groups` 只用于审计和恢复，不能
  作为某个 worker 额外读取文件的授权。`chapter_ids`/`chapter_file_counts` 是合并 worker
  的必要章节元数据，不要把完整全书章节列表复制进 scoped manifest。
- 父级 manifest 保留全书文件、统计、章节映射和上下文哈希，供审计与恢复使用；worker
  manifest 只能是当前 worker 的最小投影（当前文件、当前批次、当前文件统计/层级/术语哈希
  和必要的章节元数据），不得复制全书 `file_stats`、`chapter_groups`、推荐队列或审计快照路径。
  章节术语上下文只记录 `chapter_file_count` 或 `chapter_file_counts`，不得重复写入完整
  `chapter_files` 列表。
- 翻译 worker 必须按 manifest 的 `atomic_output_contract` 先写入临时同级文件，再原子替换
  正式目标；校验器会清理遗留临时文件，把无效/半截目标移到 `scratch/<task>/invalid_outputs/`
  供恢复诊断，并在 CLI 输出隔离保存路径（不会无提示丢失已写稿件）。`--resume` 重建 handoff 时，所有 assigned 文件均已有当前校验 checkpoint 的旧
  handoff 标记为 `completed`，源哈希已变化的旧 handoff 标记为 `superseded`，不得再次派发。
- 父级 manifest 可提供 `dispatch_plan`，按波次给出 `worker_ids`、`max_concurrency` 和
  `reason`（`ordinary`、`large_units` 或 `extreme_unit`）；handoff 的 `dispatch_wave`、
  `dispatch_wave_max_concurrency` 和 `dispatch_wave_reason` 是派发提示。每个不同 assignment
  使用独立的新工作区 Subagent 会话；同一 assignment 的修复重试可保留原会话。同波必须按可用 IDE
  槽位和 wave cap 并发派发独立 worker；有空槽时不得改用旧会话串行排队。可用容量不足，或当前任务有
  已记录的服务商临时更低并发上限时，按实际剩余启动额度分组派发，并如实记录实际峰值；总并发 cap
  包含所有正在运行的 worker 和 metadata。完成整波且主 Agent 验收后才能开始下一波。禁止把新 assignment
  或后续 wave 顺延到旧 worker 会话。`subagent.batching.max_concurrency`（有效上限 6）是全局上限；
  普通波不超过配置额度，大单元波不超过 2，极大单元波不超过 1。元数据任务也占用同一波额度，不能与极大单元波重叠。这是操作员合同，不会启动模型
  或强制 IDE 的实际并发信号量，也不授权 worker 调度其他 worker。波次数量由 worker 数和
  wave cap 决定（`ceil(worker_count / cap)`）；装箱只能减少 worker 数，不能在不减少
  worker 的情况下压缩波次。主 Agent 完成后保留结果和审计记录，
  确认会话终止再调用 `release_dispatch_lease`；恢复时检查真实活动会话，避免重复派发，也不得盲目释放活跃 lease。
- 不删除源文件、输出目录或已有中间结果。额度中断或失败时先校验，再使用原命令的
  `--resume`，只处理 pending 项。
- 新 manifest 的 `--resume` 按单元比较 `unit_context_sha256` 和该单元的精确 TOC 上下文；
  只有源文件、校验 checkpoint 和该单元上下文都未变化时才复用。全书上下文哈希变化不会
  自动使所有单元失效；缺少单元哈希的旧 manifest 无法安全定位影响范围时，才采用整批重做
  的兼容兜底。
- Markdown 校验保留最后成功的 `validated/` 副本。全量失败时仍保存当前逐文件有效证明，
  `--resume` 只重派缺失、变化或无效单元。新副本先暂存，匹配审计目标哈希并复查源/目标/上下文快照后才原子替换；
  替换前将旧成功字节按内容哈希留存在 `scratch/<task>/previous_validated/`，失败或中断时可恢复。当前全量 receipt 失效时保留副本不能通过 readiness 或 build；全量成功后才把清单之外的旧 Markdown 副本移入 `scratch/<task>/retired_validated/`。translate 单文件校验先对原始目标运行局部 TOC 标题门禁，再决定是否提升副本；check-only 不改副本。translate 的单文件结果不会把失败的全量报告重新认证为通过，必须再次运行全量校验。
- 中文目标语言的普通正文翻译必须通过目标语言内容审计：高置信度的原文长段落未变化、
  中文密度明显不足或模型敷衍套话都会进入失败报告。`bibliography` 和 `index` 文件
  不使用中文密度门禁，但仍保留数字标记与拒答检测（`bibliography` 接受显式范围如
  `dal A al B`/`A至B` ↔ `A-B` 与自然中文日期/期号如 `25 giugno 1945` ↔ `1945年6月25日`、
  `n. 5, 1952` ↔ `1952年第5期`，严格校验数字和范围边界不被篡改，并在失败时报告
  `source line` / `target line`）。密度审计会先剥离
  `[^n]: ...` 脚注定义及其续行，再统计正文；不要因为某个 part 尾注较多就把它自动
  标成 `notes`/`reference` 角色，角色必须由 TOC/结构证据决定。
- 本地校验报告中的 `safety_blocked`、拒答或免责声明不得进入 `validated`，也不得通过打包。
- 阻断必须区分处理：`retry_required` 是 Subagent 通常可以修复的明确错误，主 Agent 应直接按清单
  重新派发；首次出现的 `review_required`（疑似原文引用、疑似页边装饰等）也先用 `--resume`
  交给 Subagent 复核；同一文件在该轮复核后仍触发 review 信号时，报告进入
  `human_review_required`，必须停止自动重试并询问人工。只有确认是合法例外并完成复核后，才可显式
  使用对应校验命令的 `--allow-review-warnings`，且该次放行会写入报告和 checkpoint。信息性记录
  （如 TOC 的安全格式规范化、已确认的重复标题消歧和高置信度参考文献标题修复）不属于阻断。
  人工明确要求再试时，才可在准备命令上使用 `--retry-after-human-review`；该开关只允许再次
  派发 Subagent，不等于接受 warning。
  所有 `review_required → human_review_required` 升级统一由 `pdf2epub/review_escalation.py`
  记录到书籍工作区的 `review_escalation.json`：每个信号保存 `signal_id`、`first_seen_hash`、
  `retry_count`、`state`（`retry`/`human_review_required`/`resolved`）。该回执独立于
  hand-off manifest，删除并重建 manifest 不会重置计数；同一文件收敛后信号标记为 `resolved`，
  再次出现时重新获得完整重试额度。`--allow-review-warnings` 和 `--retry-after-human-review`
  都必须同时提供 `--human-decision-id`，二者共享同一个显式人工裁决：前者确认警告并把信号标记为
  resolved，后者为该文件重置一次重试预算，裁决本身写入 `human_decisions` 审计。脚注侧的
  reviewer `override`、`result_audit_reviews` 的 `review_required` 升级、集中尾注未决定义的重复
  升级也走同一服务，不再依赖可被删除的决定文件或 `review_attempt` 计数。

标准调度循环：

```text
本地准备 → 检查 manifest/Prompt → 打开工作区 Subagent →
Subagent 直接写文件 → 单文件校验 → 收集完成结果 → 下一批/失败重试 →
全量校验 → 打包
```

Provider 429 恢复使用 `dispatch-record-failure` / `dispatch-status` / `dispatch-resume` 操作员命令。每波前读取最新状态；短时 `rate_limit` 与 `unknown_429` 使用有界退避，`quota_exhausted` 必须记录 reset 时间，缺失时保持人工阻断。恢复前核对真实 IDE 会话、lease 和验证报告，只重新处理 pending/invalid 项；确认会话结束后再按原规则释放 lease。操作员确认只记审计，不自动释放 lease、重试网络请求或验证译文。小时额度下调并发可能仍无法避免额度耗尽。
`dispatch-plan --task <task>` 只读打印 manifest 的分波计划、每个 worker 的 scoped prompt 与
assigned_files，不写文件、不占额度；它不能替代真实 IDE 会话与 `dispatch-status` 的容量核对。
若旧工作区会话已结束或其模型标识在当前执行环境不可用，先核对真实会话、lease 与当前校验结果，
随后对现有输出运行对应的单文件校验和适用的全量校验，确认可复用的已完成工作；再用原准备命令
`--resume` 更新 pending/invalid handoff，按最新 `dispatch-plan` 只派发待处理 assignment，
在新的 IDE 会话中使用当前可用的继承/默认模型。保留已验证输出；不得反复重试失效会话/模型标识，也不得
自动释放仍活跃 lease。工具状态不代表 IDE 会话状态。

### 1.1 主 Agent 的快速执行表

开始 PDF 任务时先看 `output/<title>/pdf_text_probe.json` 和
`pages/ocr_progress.json`。所有新 PDF 运行都走视觉 OCR；probe 的
`classification`/`detected_recommendation` 只用于审计，`recommendation` 始终是
`ocr_required`。`ocr.secondary.enabled` 只控制视觉 OCR 的单 OCR/双 OCR：

| 页面来源 | 配置 | 实际证据模式 | 处理方式 |
|---|---|---|---|
| 视觉 OCR | `ocr.secondary.enabled: false` | `single_ocr` | 正常页使用 `pages/` 主 OCR并忽略旧共识；检测到疑似 OCR 解说而非转录时，只把异常页交给现有 `ocr-correct` 视觉复核，其他页作为未复核直通副本。 |
| 视觉 OCR | `ocr.secondary.enabled: true` | `two_ocr` | 必须配置 `ocr.secondary.backend`；`ocr-pages` 生成次 OCR 和当前共识报告，差异页进入 Subagent 复核。 |
| 旧原生产物（legacy） | 无新配置入口 | 原生 PDF layout；报告兼容字段为 `single_ocr` | 仅用于读取旧运行：`pages/ocr_progress.json` 为 `native_text`、每页 sidecar 的 `source_kind` 为 `native_text`。不运行视觉 OCR、`ocr-correct` 或共识检查。 |

已有完整的 `pages/`、`ocr_secondary/` 和次 OCR sidecar，且只是修改了共识判定规则时，按以下
恢复路径执行，不要重新 OCR：

1. 确认配置仍为视觉 PDF 且 `ocr.secondary.enabled: true`，然后运行
   `uv run pdf2epub -c config.yaml ocr-consensus-rebuild`。
2. 检查 `output/<title>/ocr_consensus.json` 的 `complete: true`、`failed_pages: []`，并按每条
   record 的 `action` 统计 `auto_accept` 与 `visual_review`；先区分文本差异和布局粒度差异，
   不要把单纯的 sidecar 几何差异当成整页 OCR 错误。
3. 运行 `ocr-correct`，只把 `action: visual_review` 对应的 `assigned_files` 交给工作区
   Subagent；Subagent 必须对照页图写入 `ocr_corrected_pages/` 和逐页 review JSON，再运行
   `ocr-correct-validate`。双 OCR 只处理 `visual_review`；单 OCR 只处理 anomaly report 中的
   异常页，不得把次 OCR 文本直接覆盖主 OCR。异常页输出须明确记录图像支持的转录或经图像确认的
   原文例外；不确定时保持阻断。
4. 只有 `ocr-correct-validate` 通过后，才继续 `refine-prepare` → 目录 Subagent 写
   `toc_tree.json` → `illustration-*` → `refine-local` → `footnote-*`。`footnote-prepare`
   依赖当前 `tree_progress.json`，不能在 `toc_tree.json`/`refine-local` 完成前提前运行。

`ocr-consensus-rebuild` 只重算既有产物，不启动 OCR 后端；缺页、缺 sidecar、源 PDF 哈希
或次 OCR 配置不匹配时必须失败并回到 `ocr-pages --resume`，不得以旧报告或文件存在性强行继续。

原生文本输入路径已删除，不再有 `pdf_text.mode` 或 `use_text_layer` 的新运行分支。
即使 PDF 可以复制文字，`ocr-pages` 也一律使用视觉 OCR；probe 只把文字层特征写入审计字段，
schema 3 的 `recommendation` 始终是 `ocr_required`。

旧原生产物只读兼容：旧运行可能留下以下组合，refine、脚注和插图阶段仍可读取它们来恢复
旧输出，但不得据此为新 PDF 选择原生输入，也不得生成新的 native 页面：

- 旧 `pdf_text_probe.json` 的 `recommendation` 为 `use_text_layer`；
- `pages/ocr_progress.json` 的 `mode` 和 `backend` 为 `native_text`；
- 每一页都有 `pages/page_NNN.ocr.json`，sidecar 的 `source_kind` 为 `native_text`、
  `coordinate_system` 为 `page_points`；
- 即使配置中 `ocr.secondary.enabled: true`，旧原生运行也不要求 `ocr_consensus.json`，
  `footnote-prepare` 只使用原生 sidecar。

双 OCR 只作为可选复核通道。主/次 OCR 的文本、数字和 sidecar 差异不能由本地脚本自动选择，
必须交给工作区 Subagent；次 OCR 的连续物理行可以合并为一个复核窗口。

手动指定页面时，重复 `ocr-correct --file PAGE.md` 会累积请求，源变化后重新指定按当前完整 OCR 页清单确认。无 `--file` 的
`ocr-correct --resume` 恢复原请求。单文件 validate 只写页检查点，全量 `ocr-correct-validate` 才写整书收据并允许
refine 读取 `ocr_corrected_pages/validated/`。请求绑定 PDF、数字排序的完整 raw-page inventory 及逐页 Markdown/sidecar
哈希。变化会使请求过期。若 handoff 的 `manual_review_files` 或 `manual_review_selection_sha256` 非空，即使没有
validation receipt 或请求合同损坏，仍禁止 raw fallback。用 `--file` 恢复时保留 handoff/receipt 中可恢复的安全页名并合并新页，
若仅有选择哈希而无文件名，必须显式重选全部目标页。重复选择幂等，视觉复核记录绑定当前 source、target 和 image 哈希。

对视觉 OCR，脚注和整页插图读取同一个开关。旧原生运行使用独立的原生版面证据（legacy
artifact only）；双 OCR 模式下，`footnote-prepare` 和 `illustration-prepare` 必须看到当前
共识检查点；主/次 OCR 的候选差异不能由本地脚本自动选择，必须进入工作区 Subagent。切换
页面来源或 OCR 模式后，旧的脚注决定、插图绑定和 `refine-local` 检查点不能复用。

脚注和整页插图共享 `pdf2epub/refine/pdf_evidence.py` 的页面来源/证据模式判断，以及
`pdf2epub/refine/layout_evidence.py` 的 sidecar 文本和坐标归一化；不要在新的 PDF 阶段复制
这两类逻辑。共享层只提供坐标和文本事实，脚注/插图模块仍分别负责自己的候选语义和 Subagent
决定。

PDF 结构阶段按以下并行轨道执行：

```text
ocr-pages
→ [双 OCR 或单 OCR 有必审页时执行 ocr-correct → ocr-correct-validate]
├─ A1 refine-prepare → [待复核时由工作区 Subagent 写目录树和决定] → refine-validate --json
└─ A2 illustration-prepare（只读 pages/ 与 sidecar，不等待 toc_tree.json）
       → [待复核时由工作区 Subagent 写 illustration_decisions.json]
       → illustration-validate → illustration-apply
→ refine-local（合并时同时校验 TOC structure receipt 与 illustration binding receipt）
→ footnote-prepare（可用 --scan-only 在 refine-local 前预扫描候选；之后只做 unit scope 绑定）
→ [有分片时按 dispatch-plan --task footnote 派发，完成后运行 footnote-merge]
→ footnote-validate → footnote-apply
→ polish → polish-validate
```

单、双 OCR 都会检查疑似退化上标。有同页未配对定义支持的异常交视觉复核，只有缺口时只作提示。
不得直接补引用、删行或改写公式。旧双 OCR 共识缺少该检查时，先用 `ocr-consensus-rebuild` 离线重算。
目录和插图分别检查准备清单的 `review_recovery.status`。仅 `reused` 可免去对应的重复语义复核。
没有可用基线或依赖变化时按当前待复核项派发。只读 `refine-validate --json` 不写成功记录，
不能代替正式的 `illustration-validate`、`illustration-apply` 或 `refine-local`。

`refine-prepare` 与 `illustration-prepare` 是独立轨道：两者都只读 `pages/` 和版面
sidecar，`illustration-prepare` 不以 `toc_tree.json` 为前提（存在 TOC 时只启用封面确定性
快速通道）；`refine-local` 在合流时同时要求当前 TOC structure receipt 和 illustration
binding receipt。可用 `check-ready --stage structure` 只检查两轨共同依赖的 OCR/纠错门禁。
`footnote-prepare` 必须在 `refine-local` 后完成 scope 绑定，因为脚注归并范围取自实际生成的
TOC 单元；`--scan-only` 只提前做候选版面扫描，不写决定或归一化源稿。
没有候选时仍保留本地生成的报告和 manifest，并继续执行下一个阶段。

对所有 PDF，`polish` 都是翻译前的必经质量闸门，不是可选的版式优化；只有
`polish-validate` 通过后，才能提取实体表或准备正文翻译。旧原生文字运行也必须通过
`polish` 判断视觉换行与真实段落边界；其 polish 不得进行无依据的拼写或字形改写，重点是
合并软换行并保留真实段落、标题和块级结构。
polish handoff 按显式 part mapping 为每个单元提供前后各最多 256 token、合计最多 512 token 且不超过单文件剩余预算的只读正文上下文。优先使用完整块，超预算时使用带明确裁剪标记的句子或完整词片段；裁剪片段不能用来判断段落边界或要求合并块。只读取 scoped manifest
列出的投影，不打开邻片全文，也不把上下文写入目标。源文或相关 refined mapping 变化会使 polish 验收和
resume 失效。脚注模式启用时，`polish_footnote_reviews/<stem>.json` 采用按需上报模式：干净分片免写 sidecar（缺失即隐式 `clear`），且只读 `footnote_contexts` 变更不再使 `source_sha256` 与边界上下文未变的 `polish` 产物失效。仅当发现漏网的脚注粘连或跨页续注污染时，才写出 `status: issues` 的 sidecar 并按报告回到
`footnote-prepare` 的单页视觉复核、`footnote-validate` 和 `footnote-apply`；若所有上报 issue 对应的精确 `task_id` 均已在当前有效的 `footnote_normalization.json` 及已应用结果审计裁决（`confirmed_not_a_footnote`、`legitimate_non_footnote`、`truncated_source_exception`、`deferred_to_polish`）中正式关闭，`polish` 语义校验收敛通过，不再循环退回脚注阶段。正式 `polish-validate`（含 `--file` 单文件校验同步合并更新主 `polish_validation.json`）会更新
当前 receipt 和 validated 副本并由 `polish --resume` 复用；不得手工重算哈希恢复旧检查点。

索引粘连拆分是需要显式提交 `clear` 侧车的例外。仅限已启用语义复核且分配为 `index` 的 polish 单元。
保留原文、缩进、页码、次序和交叉引用，在合同指定的侧车中写入文件名、版本、源/目标/上下文三项哈希、
`status: clear`、`reviewed_all: true`、`issues: []` 和 `reviewed_index_splits`。
每项含一基原文行号 `source_line`、递增的零基 Unicode 码点位置 `split_offsets`（下一条首字符）及
非空 `reason`。缺少显式复核时不得拆分。参考文献同一条目内的跨行页码范围可合行，保留两端数字和顺序。

polish 语义问题到脚注工作流的分流是**有界**的：回执写入书籍工作区的
`review_escalation.json`（不依赖 polish manifest，删除并重建 manifest 不会重置轮数）。计数按
source、target、context 哈希及规范化 issue task ID 集合绑定；对相同证据的重复 `polish-validate`
不增加轮数，改动源/目标/上下文或 issue 身份后仍报告问题才计为新的尝试。最多允许 2 轮
`footnote-prepare → footnote-validate →
footnote-apply → polish --resume`；超过后 `footnote-prepare` 不再派发新的视觉任务，
manifest/validation 进入 `human_review_required`，`polish --resume` 也拒绝继续，必须由人工作出
一次明确决定并记录其 ID 后，显式使用 `polish --resume --retry-after-human-review --human-decision-id <id>` 才重置该文件的计数并允许再走
一轮。语义 sidecar 变回 `clear` 时本地会将该文件信号标记为 resolved；人工授权重试后，下一次观测
即使证据哈希不变也从第 1 轮重新计数。Polish issue 的 `task_id` 按
`source_sha256 + 规范化 source_excerpt` 内容寻址，Reviewer 改 `issue_id` 或只调整空白不会产生
新任务 ID；真正改变引用文本才会形成新任务。单个 issue 无法唯一映射到 primary OCR block 时不再
全局阻断：该 issue 写入 `polish_semantic_unmapped` 警告并保持未映射，其他可映射 issue 照常生成
视觉任务、校验和 apply；只有 malformed/coverage 失败的语义 sidecar 仍作为全局 blocker。修复
未映射 issue 后重跑 `footnote-prepare` 即可，不需要重置整个脚注阶段。
`refine-local` 的页面合并器会保守地拼接跨页未完的普通正文；完整句子、标题、列表、脚注、
图片和表格仍保持块边界。Markdown→XHTML 默认遵循标准 Markdown 语义：单换行是软换行，
空行才创建新段落；只有显式 `<br />` 才生成硬换行。
正文若由连续的长编号段落组成，应依据上下文确认它们是普通论述后将数字标记转义为 `17\.`，使每段保留原编号且输出为普通段落；真实枚举仍用 Markdown 列表。明确编号的短注释可在一条编号对应一条注释时规整为有序列表；不得给可能续接前条的作者名/续文补号。已有 Markdown 脚注定义及其缩进续段必须留在原定义下；多章重复编号且没有明确作用域映射时不得改造成同名 `[^N]` 定义，证据不足应报告复核，不能为了通过段落碎片审计凭空造列表或脚注结构。`translate` 必须保留源稿中已转义的编号标记和顺序，校验会核对这些标记。
视觉 OCR sidecar 若在页顶将跨页重复的 `Section-Header` 标为章节标题，页面合并器会按共享坐标归一化和去除印刷页码后的重复文本识别页眉；只处理至少出现在两页的短块，正文位置的真实标题保留。润色交接还要求标题保持独立，不得把后续正文拼入标题。
`polish-validate` 还会报告高置信度的残留页码/页边行；这些候选默认进入
`review_required`；首次出现时必须先让 Subagent 重新判断，复核后仍存在则升级为
`human_review_required`，不授权本地脚本自动删除或继续。仅在明确确认合法保留后使用
`--allow-review-warnings --human-decision-id <id>`。
润色还必须保留源稿标题的规范化有序序列和每次出现；删掉重复标题、改变标题文字或交换同级标题都会被校验阻断。
EPUB、轻小说和 TeX 流程不使用这一 PDF 润色阶段。

PDF 的具体循环为：`ocr-pages →（若启用第二套 OCR：ocr-correct → ocr-correct-validate）→ [refine-prepare ‖ illustration-prepare] →（有候选时交给 Subagent）→ illustration-validate → illustration-apply → refine-local → footnote-prepare →（有待复核时交给 Subagent）→ footnote-validate → footnote-apply → polish → polish-validate`。
`polish-validate` 之后，原语言 `build-epub` 与 `extract-entities`/`translate-toc` 是两条
可并行轨道：三者都只读当前 `polished_markdown/validated/`，互不写对方产物，可用
`check-ready --stage translate-prep` 确认共同前提，不必等原稿 EPUB 构建完成再开始实体/TOC
准备。随后执行
`translate-toc-validate → translate → translate-validate → build-epub --only-translated`。
可搜索但由扫描图像叠加 OCR 文字层的 PDF 仍必须重新视觉 OCR。

PDF 纯转换模式使用 `pipeline: epub_conversion`（兼容别名
`mode: ocr_to_epub`），循环为：
`ocr-pages →（若启用第二套 OCR：ocr-correct → ocr-correct-validate）→ [refine-prepare ‖ illustration-prepare] →（有候选时交给 Subagent）→ illustration-validate → illustration-apply → refine-local → footnote-prepare →（有待复核时交给 Subagent）→ footnote-validate → footnote-apply → polish → polish-validate → build-epub`。
该模式不读取语言设置，不执行实体提取、翻译 TOC 或正文翻译；但 polish 仍是所有 PDF
必须通过的结构质量门禁。构建时不得使用 `build-epub --translated` 或
`build-epub --only-translated`。

统一的 pipeline 能力和门禁定义位于 `pdf2epub/pipeline_policy.py`。命令模块不得重新
实现 `pipeline`/`mode` 的特殊判断；需要新增流程能力时先更新该策略对象，再更新对应
的命令合同和测试。

并发任务必须各自使用 worker handoff 中的 `assigned_files`。超过 30,000 字节的单元必须
独立成批。TOC 必须由正文翻译前的独立 Subagent 完成，正文 worker 不得修改翻译 TOC。
PDF 正文 Prompt 还会从已验证的 `toc_tree_translated.json` 生成一个全书方向性轮廓：
它依据实际树深、分支规模和 `subagent.batching.global_toc_tokens`（默认 1,200）
自适应压缩，不固定保留某几个标题级别。该轮廓只用于理解全书主题推进，当前章节的
精确 `toc_heading_contexts` 才是可见标题和措辞的权威来源；完整 TOC 不得重复注入每个章节。
TOC 绑定校验对连续空白、Markdown 外层标记和成对书名号/引号只在运行时匹配时做规范化容差，
不改写已存标题；近义词或
独立改译仍必须失败。源 ownership 标题计数、分片 occurrence 分配和 HTML 锚点匹配先按 Markdown
renderer 语义提取可见文本；HTML 已渲染文本只提取可见文本，不再解析为 Markdown。字面转义标记、代码、
链接、实体、数学和上下标遵循实际渲染结果；legacy TOC 中的强调语法必须有 owning Markdown 的原始标题
语法证据，不能只靠去标记猜测。标识符下划线和字面 `*A*` 不得误配。投影使用 Unicode `lower()`
与连续空白归一化，不使用 `casefold()` 扩大等价关系；
这不放宽译文与 TOC 的逐字标题绑定。worker Prompt 必须把当前文件的标题锚定清单置于 assigned 任务附近，
要求对应的第一个匹配标题逐字使用 TOC 文本，但不强制其成为物理首行。
当前 TOC 合同要求每个节点有唯一、显式的 `node_id`；数组路径只表示结构位置，标题文字不作身份。
构建器通过 `tree_progress.json` 和源 Markdown 的共享 ownership projection 确定节点所属的物理文件
及 `visible`/`container_only` 状态，并记录 `source_candidate_kind`（`heading`、`paragraph`、
`container_only`）。同一逻辑单元优先使用标题候选，即使其位于后续 part；只有没有标题候选时才用
段落候选。源 Markdown 计数与生成 HTML 锚点匹配必须使用相同候选类别，并严格核对 occurrence 和
count。可见标题缺少已绑定锚点时必须阻断 EPUB 构建；容器节点按合同落到所属内容文件或首个有内容
的后代。新 `toc_heading_contexts` 使用 `projection_version: 5`；旧 context 运行一次
`translate --resume` 即可，`version_only` pending 会由本地自动重盖章前滚；只有
`projection_bytes_changed`、`source_changed` 或 `review_reopened` 的 assignment 需要重新派发，
完成后运行全量 `translate-validate`。只重派上下文/源哈希失效的 assignment，不因 projection
升级盲目重译全书，也不迁移旧树或旧翻译结果。
TOC heading binding 是增量门：单文件 `translate-validate --file` 立即校验本文件的可见标题，
全量校验只汇总当前所有已验证文件的同一门，未完工文件记为 pending 而不是最后统一爆错；
`--final` 才强制检查全书清单。

父 manifest 的 `pending_reasons`（以及汇总的 `pending_reason_counts`）按文件说明 pending 原因：
`source_changed`、`version_only`、`projection_bytes_changed`、`context_changed`、
`receipt_missing`、`target_missing`、`review_reopened`、`checkpoint_invalid`、`fresh_run`。
第一次 resume 前先读它：`version_only` 表示旧 receipt 与当前投影除 `projection_version` 外
完全一致，本地会自动重盖章并前滚，不需要再跑 `prepare → validate → prepare`；
`projection_bytes_changed` 才表示投影载荷真的变化，必须交回 Subagent；`source_changed` 或
`review_reopened` 也表示需要 Subagent 重新处理。`receipt_missing` 只是 receipt 缺失，
不得据此重译。`status` 的 `review_gates` 会同步显示这些计数。该字段只用于诊断，不改变
复用判定。准备前可用 `translate --resume --dry-run` 或 `polish --resume --dry-run` 只读预览
`pending_reasons` 与 worker 批次；translate dry-run 同时打印 `check-ready` 的全部门禁结果，
不需要先单独运行 `check-ready`。preview 不写 manifest、prompt 或 worker handoff。
`--refresh-checkpoints` 仍可显式要求同一次前滚；任何投影载荷变化都会拒绝，仍按
`prepare → validate → prepare` 处理。术语链固定为
`snapshot_sha256 → unit_projection_sha256 → worker_projection_sha256`：父 manifest 保存
`terminology_projection_chain` 的 snapshot 和 unit 层，scoped worker manifest 只引用自己的
`worker_projection_sha256`，不需要重复快照或全书 unit 哈希。
EPUB 构建器分配子章节锚点时先选精确标题，再接受仅前导编号格式差异；编号只在一侧缺失时，
仅当去编号后的标题正文精确且全书分片中唯一、没有不同编号冲突时才回退。模糊相似标题不绑定，
原有 HTML `id` 保留。
  `toc_heading_contexts.binding_mode: container_only` 表示源单元没有可见 TOC 标签（例如
  纯图片封面或边界片段）；此时 EPUB 构建器负责章节容器标题，Subagent 不得在 Markdown
  中凭空新增标题或纯段落标签。续文分片仍保持原样，不生成“续”标题。大章节拆分时每个 part
  收到独立的 scoped context：子标题只下发到其源标题首次出现的 part，父标题只在可见的 part
  标记 `visible`；所有 part 都找不到源标题的子标题只挂到第一个 part 并标记 `container_only`。
  `container_only` 节点不伪造 Markdown 标题锚点；TOC 层级保留，并导航到所属文件或首个有内容的
  后代。显式 `container_only` 节点在分配可见标题候选前跳过匹配，不消耗同名候选；`build-epub`
  在注入子章节锚点时也会直接跳过 `container_only` 节点而不输出无效的源标题绑定警告；后续可见节点仍须
  在其实际所属 part 中通过 occurrence/count 与导航锚点校验。`visible` 锚点必须出现在其投影指定的
  part 中并落在对应标题上，缺失时构建阻断。
  阅读目录是完整书稿结构树的展示投影。`navigation_visibility` 可设 `auto`、`include` 或 `exclude`；
  `auto` 仅隐藏明确的 `cover`、`copyright`、`metadata`、`catalog`、`ad`、`toc` 角色，不能整类隐藏
  `frontmatter`。经复核的献辞/题名页可设 `exclude`，前言/年表可设 `include`。隐藏父节点时后代仍进入
  阅读目录，树、spine 和正文文件分配不变。行内标题可在 `boundary_info.heading_prefix` 提供源行精确
  Markdown 前缀，复核校验可见文本后才可物化；不得按句号或长度猜范围。`numbering_label` 必须附有
  支持它的 `numbering_evidence` 源页、行及原文摘录。
  HTML TOC 与 NCX 在内容渲染后共用同一份已解析导航树；打包前核对目标文件、fragment 和
  XHTML id。NCX depth 按实际逻辑层级计算；构建不再注入合成的目录入口。

## 2. PDF 翻译流程（扫描/混合稿）

### 2.1 准备、OCR 和结构

1. 检查 `input/` 中的 PDF，在 `config.yaml` 填写 `title`、`input_pdf` 和 OCR 后端；
   翻译模式还需填写源语言、目标语言，纯转换模式只需增加 `pipeline: epub_conversion`；
   不要覆盖用户真实配置。
2. 如需选择外部术语表，先执行 `uv run pdf2epub -c config.yaml glossary-candidates`，
   查看 `output/<title>/glossary_candidates.json`，再明确写入配置；没有明确匹配时留空，
   不得因为目录中存在术语表就自动加载。
3. 执行：

   ```text
   uv run pdf2epub -c config.yaml ocr-pages --resume
   ```

   `ocr-pages` 的输出目录由配置的 `title` 决定，`-i/--input` 只替换源文件路径。因此该命令
   会先校验输入确实是 PDF（后缀与 `%PDF-` 魔数），并把它与本目录已记录的源哈希
   （`pages/ocr_progress.json`、`pdf_text_probe.json`、`input_original.pdf`）比对；
   不一致时拒绝写入并提示改用独立书目目录，或显式加 `--allow-source-change`
   （会使现有 OCR、脚注、润色和翻译检查点失效）。不要用 `-i` 把另一本书或 EPUB
   指进现有书目目录。

   程序会先生成 `pdf_text_probe.json`。所有新运行都使用视觉 OCR；扫描 PDF、可搜索 OCR
   PDF 和混合稿都生成视觉 OCR 的 `pages/page_XXX.md`。probe schema 为 3，
   `recommendation` 始终是 `ocr_required`。旧版本可能留下 `source_kind: native_text`
   的原生 layout sidecar（`coordinate_system: page_points`），它们只供旧输出恢复读取，
   新运行不再生成，也没有配置入口。若
   `pages/ocr_progress.json` 的 `mode` 为 `native_text`，说明这是旧原生运行；不要再执行
   视觉 OCR。若同目录的新 probe 与旧 native 进度冲突，先核对 PDF 哈希、运行标识/时间和逐页
   sidecar 的 `source_kind`/`backend`；无法确认属于同一运行时人工核对恢复元数据，不得一律重新 OCR；
   确认是完整旧原生运行后继续只读恢复。当 `ocr.secondary.enabled: true` 且配置了有效次 OCR 时，
   此命令还会逐页复核主 OCR，生成
   `ocr_secondary/` 和 `ocr_consensus.json`。两套 OCR 有实质差异、命中共同漏检哨兵或
   疑似退化上标有对应未配对定义的页面进入视觉复核。
   哨兵默认每 20 页抽查一页，并把内部文本密度显著低于相邻页的页面列为风险页；这些规则
   只增加复核，不会自动改写页面。`enabled: false` 时只运行主 OCR，按异常报告和人工选页决定复核范围。
   如果只是修改了共识判定规则而已有两套 OCR 产物完整，可运行
   `uv run pdf2epub -c config.yaml ocr-consensus-rebuild` 离线重建共识；该命令不得重新调用
   OCR 后端，也不能绕过当前性校验。
4. 双 OCR 或单 OCR 有必审页、人工选页时执行 `ocr-correct`。有待复核页时打开工作区 Subagent，读取
   生成的 Prompt，按 `ocr-correct_worker_handoffs/` 中 manifest 的 `assigned_files` 对照同名页图；
   该 handoff 只包含当前待复核页。将纠错后的同名文件写入
   `ocr_corrected_pages/`，并为每页写入 `ocr_correction_reviews/page_NNN.json`，再运行
   `ocr-correct-validate`。校验会拒绝缺少审阅记录、标记为不确定、或比原始 OCR 少行的页面。
   原始 `pages/` 不得覆盖；未通过该校验不得继续。旧 native artifact 且
   `recommendation == "use_text_layer"` 的运行跳过该阶段。
5. 执行 `refine-prepare`。若已复用目录决定，直接做只读预检。需要复核时打开工作区 Subagent，读取
   `output/<title>/refine_subagent_prompt.md`，按清单读取当前页稿。已纠错时使用经过校验的
   `ocr_corrected_pages/validated/`，未要求纠错的单 OCR 和旧原生运行使用 `pages/`，写入 `toc_tree.json`。
   同时读取 `toc_heading_candidates.json` 与 `toc_structure_review_manifest.json`，只依据 manifest
   允许的页面/图像/正文证据完成全页审阅；写入 `toc_structure_decisions.json`，为每页记录覆盖证据，
   并为每个候选记录唯一处置。候选带 `atx_level` 时表示源 Markdown 自身标成了 ATX 标题；
   `## I` 这类纯数字标题必须按标题证据复核，不能仅因它是数字就判为正文。已接受节点的页码范围内，
   每个 ATX 标题候选必须成为 `toc_node`，或在决定中写入非空 `reason` 说明为何不进入阅读目录。
   未决候选、缺失页审阅、未解释的 ATX 标题、节点起始位置与接受候选不一致都会阻断。
   `toc_tree.json` 使用 schema 2，每个节点有稳定唯一 `node_id`；结构数组路径仅用于定位。
   Subagent 应从书名页/版权页提取作者和出版社，并按内容标注 `notes`、`bibliography`、
   `index`；版权页/CIP 页标注 `type: "copyright"`，其他装饰性前置页（如献词、题词、
   书名页）标注 `type: "frontmatter"`，仅在证据明确时才使用 `type: "cover"` 或
   `type: "metadata"`。前言/导论（Vorrede/Einleitung 等含正文与脚注的说明性文字）属于
   普通正文，不写 `type`，以便脚注阶段正常提取其页脚注；只有献词、题词、书名页等
   装饰性前置页才用 `frontmatter`。这些角色会贯通到 translate/polish 的特殊单元隔离；普通正文节点
   不写 `type`，也不得为了规避普通正文规则而滥用这些角色。普通 `chapter` 子节点不打断上述四种
   可继承角色；TOC/progress 显式特殊类型冲突会阻断。
6. 在 `refine-local` 前处理整页插图候选：

   ```text
   uv run pdf2epub -c config.yaml illustration-prepare
   ```

   若 manifest 状态为 `pending_review`，打开工作区 Subagent，读取
   `illustration_subagent_prompt.md`，只复核列出的候选页及其前后页，并写入
   `illustration_decisions.json`。然后执行：

   ```text
   uv run pdf2epub -c config.yaml illustration-validate
   uv run pdf2epub -c config.yaml illustration-apply
   ```

   `full_page_insert` 才允许改变页面物理顺序；`ordinary_illustration`、`blank_scan` 和
   `body` 不改变顺序。若没有候选，`illustration-validate`/`illustration-apply` 会生成空绑定，
   仍可继续。双 OCR 模式下，主/次 OCR 的候选存在性或 layout 证据不一致会进入复核；单 OCR
   模式只看主 OCR，且忽略旧共识报告。
7. 执行：

   ```text
   uv run pdf2epub -c config.yaml refine-local --resume
   ```

   本地程序校验页码范围、父子关系、兄弟节点重叠，并生成 `ocr_markdown/`。
   `toc_tree.json` 中的 `boundary_info.start_line`/`end_line` 是对应
   `page_XXX.md` 的 1-based 行号，其中 `start_line` 包含该行、`end_line` 不包含该行。
   每个可见标题必须在 `boundary_info` 明确写入 `heading_action: bind`、`start_line` 和 exclusive
   `heading_end_line`；布局侧车中 Markdown 缺失的标题只能显式 `heading_action: insert`，同时提供
   `heading_evidence_id` 和覆盖插入锚点的非空 `heading_checked_range`。源行范围按原始页行号编辑，
   保留 inline markup、脚注引用和作者 ID；矛盾、重叠、超出源页或陈旧范围阻断。每个独立阿拉伯、
   罗马和中文数字候选必须明确判为 TOC 节点、正文、页码或页边装饰；数字值和靠近页边都不能证明
   页码。所有数字页码都必须有当前 review 的精确 `page_number` 行决定；布局/几何证据只用于
   其他已确认的页边装饰，不能单独授权删除数字。无法确定时保留。同一节点内已有独立数字被接受
   为 TOC 节点时，夹在已接受数字标题之间的纯文本数字若仍判为 `body_text`，必须写非空
   `reason`；同一父节点下的兄弟必须使用同一逻辑 level，禁止把 OCR 的 `#` 深度直接当作树层级。
   `refine.unit_granularity` 默认 `leaf`；设为 `top_level` 或正整数 N 时在指定树深度生成
   合并单元，子标题仍作为多级导航节点绑定到父单元的 part，不再为了导航而强制切碎文件。
   新章节从页面中部开始时，上一单元保留同页标题前的前缀。父节点与首个子节点同页开始时，
   首个子节点必须提供 `start_line`。可见父标题须起始更早，唯一例外是由版面证据确认缺失、
   检查区间覆盖该行的父标题 `insert` 可在直接首子标题的 `bind` 行前插入。两个绑定不能共用源行。
   本地步骤把父标题和导语
   放入首个子章节单元。仅作结构分组的 `container_only` 父节点可省略起始行，若提供则不得晚于首个子节点。
   `refine-local` 还会从当前页面生成 `pagination_map.json`，并以页码候选加起始页正文标题
   的双重证据保守清洗 TOC 末尾页码；所有修改、未修改候选和源/目标哈希写入
   `toc_title_normalization.json`，证据不足时保持原题名。`tree_progress.json` 会锁定规范化后的
   TOC/OCR 指纹；输入变化后必须重新生成受影响单元。
   侧车中漏掉的真实标题必须在结构 review 中绑定到页面布局候选并显式插入；程序不再从页眉/页脚
   HTML 自动恢复标题。重复页眉清理不得删除当前 review 绑定的标题。
   对旧原生文字运行，`refine-local` 仍会只读当前页的 PDF 坐标 sidecar，在不改写原始
   `pages/` 的前提下处理页边 5% 内的 DOI 和跨页重复短页眉页脚。数字页码只能按当前 TOC
   structure review 中精确绑定的 `page_number` 行决定移除；sidecar 几何位置不能单独授权删除数字。
   唯一正文或书目 DOI 不因单次出现而删除。
8. `refine-local` 完成后处理脚注：

   ```text
   uv run pdf2epub -c config.yaml footnote-prepare
   ```

   新建或复制配置时显式写入 `footnotes.mode: auto`；其他情况或注释类型不确定时也使用 `auto`。
   refine 阶段的 TOC Subagent 在 `toc_tree.json` 顶层写入 `footnote_mode`（`footnotes` 或
   `endnotes_only`），本地按 effective mode 执行。只有确认该书是集中尾注而非页底脚注时，才可考虑
   `disabled`；确认尾注存在本身不等于应禁用，通常由 `auto` 判为 `endnotes_only`。`disabled` 会同时
   关闭脚注处理和尾注归一化；仅在确认是纯尾注且用户明确不需要任何脚注/尾注处理时才设置。
   EPUB 构建中的链接作用域独立于该页面候选模式：Notes 单元仍启用跨文件链接；局部定义按结构 scope
   优先匹配，缺少目标时不得借用其他局部 scope 的同号定义。Markdown 脚注引用在构建产物中未链接时会阻断构建。
   EPUB 验收按构建前每个源文件/引用 occurrence 的预期映射，对照实际 XHTML 引用和定义目的地；
   引用全部消失、没有链接或跳到错误定义都阻断。另有保守的 legacy 复核：未链接的数字 `<sup>N</sup>`
   位于同一文件的水平分隔线之前，且分隔线后有编号匹配的 `N.`/`N)` 行时阻断构建并要求结构复核；
   不自动改写正文。扫描排除代码/注释和已链接标记，并用启发式排除部分变量上标；不做通用公式解析。
   不得为省步骤或规避校验而关闭。也可在配置中显式固定 `footnotes` / `endnotes_only` / `disabled`，
   显式值始终覆盖 TOC 判断。TOC 中标记为
   `toc`、`notes`、`bibliography`、`index`、`author_notes`、`catalog`、`ad`、
   `copyright`、`frontmatter`、`metadata` 或 `cover` 的单元不会把其内容
   当作页面脚注；若这类单元与正文共用一页，优先依据 `boundary_info.start_line`/
   `end_line` 做块级过滤，缺少边界证据时采用保守的整页排除。

   `endnotes_only` 支持集中 Notes 中每章从 1 重新编号的“按章作用域尾注”。`footnote-apply`
   会从 `toc_tree.json` 和 `ocr_markdown/tree_progress.json` 构建只读 scope 目录，按
   Markdown 标题或保守识别的独立纯文本标题把正文引用和 Notes 定义配到具体章。纯文本标题
   必须同时满足：strip 后 1..120 字符、前后为空行或文件边界、不以 Markdown/HTML 标记或
   `N.`/`N)`/`N、` 定义开头、不以句末标点结尾，并与正文 scope 的标题变体精确匹配。
   `Notes to Chapter N` 等页眉和 `Abbreviations` 等未匹配标题不切换 scope；同一标题匹配
   多个 scope 时只记录 ambiguity 并保持当前 scope。scope key 形如 `u4c1`，内部 key 为
   `fnc-<scope>-<key>`，同一 scope 的第 N 个重复定义为 `...-oN`。跨 scope 重复或
   同一 scope 内重复定义的 key 会改写；未重复 key 保持原 marker key。scope 目录没有独立文件，
   相关事实写入 `footnote_normalization.json` 报告字段。Notes 的“外层页计数器 +
   内层真实注释号”只在当前 scope 的正文引用集合
   包含内层数字且内层不小于外层时采用内层，否则保留外层，避免把 `3. 2005 was...` 误判为
   第 2005 条。后代 scope 的正文引用若在本 scope 没有对应定义，会向最近祖先 scope 查找同一
   key；恰好一个祖先有定义时继承其 note pool 并写入 `inherited_reference_scopes`，多个祖先
   都有定义时 fail closed。这样嵌套 TOC 与章末集中尾注可以共存，不需要把 TOC 拍平。
   重复 key 没有章标题、引用所在 scope 没有定义、定义 scope 没有正文 span
   或同一 key 有多个定义且引用数超过定义数时必须 fail closed，并提示修复 TOC/章标题后重跑 `footnote-prepare → footnote-validate →
   footnote-apply`；不得改用 `footnotes.mode: disabled` 绕过。一个作用域内只有一个
   定义时可供多个正文引用共同使用；多个定义仍按出现顺序保守配对，超出定义数时停止归一化，
   不作猜测。尾注段落和列表、引文、表格等 Markdown 块应保留边界。
   `endnotes` 报告记录
   `scope_mode`、`scopes`、`scoped_keys`、`double_numbered_definition_count`、
   `duplicate_definition_occurrences`、`orphan_scoped_definitions` 与 `embedded_note_files`（混合注释
   书稿中，页底脚注与章节末尾显式 `## Notes`/`## Note` 区块的尾注会一并归一化并避免键冲突）。EPUB 中的引用和定义
   显示由内部 key 解码；集中尾注中的数字/圈号别名可规范化为数字，去重后缀不会显示，内部 key 用于链接和锚点。

   Notes 定义还支持 OCR 产生的可选无序列表标记 `- N.`、`* N.`、`+ N.`；它们与
   `N.`/`N)`/`N：` 等价，由 `footnote-apply` 的本地 normalization 直接改写为
   `[^N]: ...`，不进入 polish 或 translate Subagent。

   集中尾注的定义边界采用混合识别：文件开头、前一行空行、前一行以句末标点结束，
   或前一行是 Markdown 标题的 `N.`/`N)`/`N：`（含可选 `-`/`*`/`+` 标记）行由本地直接接受。前一行以 `:`、`,`、
   `;`、`-` 或普通单词结尾的 numbered punctuation 行写入
   `endnote_definition_ambiguities.json`，只把这些少量歧义行交给 Subagent 判断
   `definition` / `continuation`；`N text` 日期续行仍走既有 `previous_line_blank` 规则，
   Markdown/HTML 定义和 scope 识别不受影响。未对歧义行作出决定时 `footnote-apply`
   fail closed，并在错误中给出 `file:line`，不得把页码或多行引文静默当成新定义。

   若 `worker_handoffs` 非空，运行 `dispatch-plan --task footnote --json`，按全局额度和各波限制
   只派发待处理片。每个工作区 Subagent 只读其 prompt、manifest 和列明的证据，邻页仅供参考。
   将 `assignment_sha256` 复制到各自的 `decisions.json`，不得写总文件。全部完成后运行
   `footnote-merge` 生成 `footnote_decisions.json`，再正式校验和应用。后文提到的区域、续注、
   结果审计决定均遵循此写入范围。无分片时按父清单处理。当 manifest 的 `endnote_ambiguity_count` 大于 0 时，
   还要读取 `endnote_definition_ambiguities.json`，为每条歧义写入
   `endnote_definition_decisions.json`（`role` 只能是 `definition` 或
   `continuation`；`review_required` 视为未解决）。schema 2 决定必须按 manifest 的
   `file`、`line`、`kind`、`column`、`key` 精确对应；`kind: line` 的列为 1，
   `kind: inline` 的列是一基源行位置（`<sup>` 内容首个数字）。行内不同位置不能共用决定。
   随后执行：

   ```text
   uv run pdf2epub -c config.yaml footnote-validate
   uv run pdf2epub -c config.yaml footnote-apply
   ```

   `footnote_decision_validation.json` 的 `endnote_definitions` 和
   `endnote_definition_validation.json` 都绑定 `manifest_sha256`、`decisions_sha256`、
   `source_sha256`。validate 会核对当前源与 manifest 记录的源哈希；apply 前会只读核对
   manifest、decisions、source 仍与 validation 收据一致，不会静默重做验证。准备后源文件改变时
   重跑 `footnote-prepare`；只有 decisions 改变时重跑 `footnote-validate`，再运行 apply。

   有效脚注决定使用 `effective_decisions_version: 1`。若 Subagent 决定与已接受的
   `confidence: high` 候选在角色、key 或 marker 上冲突，决定必须显式带
   `override: true`，validate 会报告本地候选、提议决定和具体地址。对尚待复核的角色决定，
   Reviewer 可直接确认角色，无需 override。validation receipt 保存带 provenance 和
   `candidate_evidence_id` 的有效决定集，apply 必须重算并逐项比对该集合。

   当前脚注 prepare/decision validation 使用 schema 4；尾注边界歧义及其决定使用独立 schema 2，
   normalization 使用 schema 10，结果审计使用独立 version 4。旧 normalization schema 1–9、
   旧 result audit version 1–3 和旧 prepare checkpoint 不能复用，
   endnote decision schema 1 仅兼容没有 inline 候选的旧式行边界清单，当前新决定文件使用 schema 2：
   旧 prepare schema 4 保持有效，若旧 validation 缺少有效决定集或 `source_sha256`，重跑
   `footnote-validate → footnote-apply`。旧 schema 9 normalization 也重跑 validate/apply，
   再以 `polish --resume` 刷新并正式验证，若源证据或 unit context 本身 stale，先 prepare。
   不需仅因合同升级重新 OCR。apply 会重建
   `footnote_normalized/` 和成功 checkpoint，需保留旧派生版本时先备份。

   标记身份解析分别记录可见标记和内部 key：全角/阿拉伯/上标十进制数字归一到 ASCII 数字逻辑 key，
   但保留原始可见 label；`①` 至 `㊿` 映射到 1 至 50 的数字 key。星号/匕首号及显式上标字母使用
   分离的 ASCII key，字母区分大小写。裸 `a)`、乘法星号和 Markdown 强调不因形状相似而自动成为脚注；
   重复标记跨空间 lane 时必须提供能包含目标标记的精确 `marker_context`，apply 不按“最后一个匹配”猜测。
   明确 `Footnote` 标签在可靠窄边栏或表格邻接位置进入候选后仍需视觉复核。
   集中尾注的符号/字母扩展仅接受 typed Notes 中显式 `<sup>…</sup>` 定义与正文显式上标引用配对；
   不从裸 `a)` 或普通段首字母推断尾注。
   对旧原生文字运行，页底以数字开头的文本块只是版面事实：`bbox[3]`、它与页底带的相交比例、相对正文的字号、字体名和
   原生上标都要一起看，不能单独自动判定为脚注。扫描/OCR 与旧原生文字运行都先由本地按块间距、
   左右对齐、连续编号和跨块连续性推断页面级区域。清晰的底部编号区域可以本地接受；边界不清、
   无编号续文、正文/脚注重叠、OCR 证据冲突以及疑似漏检会写入
   `footnote_visual_audit_manifest.json`，交给 Antigravity 视觉 Subagent。连续的递增数字开头块
   （如 `18、19、20、21`）默认会向上回溯相邻无编号块，形成一个区域任务；但如果这组数字中已经
   出现明确的 `Footnote` 标签，普通 `Text` 块默认不会再被机械回溯；即使为了覆盖“正文 → 上一脚注续文 →
   新脚注”而保留跨页回溯，低/无跨页证据的普通 `Text` 也只作为 `suppressed_continuation_candidates`
   上下文，不触发视觉任务。明确标注的无编号脚注、具有中/高置信度连续性的块和边界冲突仍交给视觉审核。
   页眉、页脚和纯页码仍会排除；页面图和可用的区域裁剪图会随任务提供。
   `footnote_candidates.json` 还会记录跨页续文的置信度：它综合上一页最后一个物理脚注、当前页候选前的
   最近正文块、当前/上一页的 bbox 对齐、字号/字体、块间距和句首句末连续性。候选会在“延续上一页脚注”
   与“当前页正文”两个假设之间做保守的本地词汇连续性比较；正文块中保留的 `<sup>…</sup>` 引用是
   强反证。只有正文假设有明确优势的普通 `Text` 块才降为上下文，不会静默移动；脚注假设胜出或两者
   接近时仍交给视觉 Subagent。上一页其他脚注只作为审计背景，不参与续文竞争；中/高置信度且最后一个
   物理脚注的文本未明显闭合时，可本地归类为该脚注的 `footnote_continuation`。最后一个脚注已闭合、
   版面证据不足或 OCR 顺序有冲突时仍交给视觉 Subagent，因为“上一页只有一个编号”本身不能证明它
   续页，也不能排除续页。
   `suspected_missed_count` 不再只是报告警告：达到回溯审计条件的漏检块会成为 `audit_candidates`，
   必须由视觉任务确认。默认使用 `footnotes.auto_accept: true`，只把异常区域交给 Subagent；需要
   全部候选复核时再设置 `false` 或运行 `footnote-prepare --review-all`。
   如果最后一个明确标注的物理脚注候选（包括 review-all 产生的 review 项）以断词连字符结束，且下一张实际 PDF 页没有可追溯的续文候选，
   若下一页是未编号的普通 `Text` 块，块中有行内 `<sup>…</sup>` 通常支持正文判断，但当上一页最后一条脚注
   以断词连字符结束，且当前块续接该词、与脚注列左右边缘及宽度对齐，并有字号/字体或词汇连续性等独立脚注证据时，
   不得静默排除该块。它保留为无 key 的低置信度精确候选，进入相邻页视觉复核及 scoped unit context，只看语义相似度
   仍不足以自动移动。普通正文更相似、列不对齐、上一脚注已闭合、页眉页脚或引用标签等反例仍应排除。
   `footnote-prepare` 会将前后两页加入 `continuation_reviews` 并提供两页图像。Subagent 必须
   明确记录图像支持的 `truncated_source_exception`、`confirmed_not_a_footnote` 或从下一页图像恢复出的续文；普通
   `footnote_start` 决定不能代替该结论。PDF 末页也会检查最后一个物理脚注，但只允许确认
   原文截断/合法连字符，不允许从不存在的后页恢复续文。缺少页图、续文键或显式结果时，
   `footnote-validate` 和 `footnote-apply` 均阻断。
   显式 `footnotes.mode: disabled` 仍覆盖 TOC 决定；若 TOC 标记页底脚注，prepare、validate、
   apply 会在机器报告和 CLI 中警告本次关闭页脚注自动提取/链接创建；既有 Markdown 脚注链接仍可能构建。若 TOC 标记集中尾注，警告会说明
   Markdown 尾注链接仍可能生成；`auto` 或无冲突时不产生该警告。
   Subagent 必须输出区域级审计和其中每个 review block 的角色，在脚注、引用、参考文献、普通正文和
   不确定项之间作出决定；区域或 block 使用 `review_required` 时校验阻断。原生上标引用在 `pages/`
   中保留为 `<sup>…</sup>`，后续只有确认存在对应脚注定义时才转换为 `[^N]`。

   `footnote-apply` 只移动已确认的 `footnote_start`、`footnote_continuation` 和
   `footnote_definition`；`citation`、`bibliography` 和 `body` 保持原位。脚注按实际
   `tree_progress.json` 单元的完整 `unit_id` 归并到单元末尾，不使用顶层 TOC 作为唯一范围，
   因而能处理同一章内脚注编号重启。跨页脚注按页面实际顺序拼接，允许出现“正文 → 上一脚注续文
   → 新脚注”，不会默认把续文放到下一页开头。双 OCR 模式会再次检查当前共识报告和次 OCR
   sidecar；旧原生文字运行的 `ocr_evidence_mode` 虽为兼容性的 `single_ocr`，但其实际
   证据是 native layout，不能读取旧的双 OCR 报告。切换页面来源、OCR 模式或 PDF 后，旧的
   脚注决定不能复用。
   双 OCR 下若只有次 OCR 发现脚注，Subagent 必须在决定中写入最终可见的 `text`、目标
   `source_file` 和 `primary_disposition`：`absent` 表示主 OCR 确实缺失，`remove` 表示
   主 OCR 有重复块并必须同时给出 `primary_block(s)`。同一脚注编号存在多个正文引用时还要
   给出唯一 `marker_context`；缺少这些信息时 `footnote-apply` 必须阻断，不能静默追加或
   选择最后一个编号。
   `secondary_only_candidates` 会把连续次 OCR 物理行合并成一个窗口：`block` 是窗口首行的
   锚点，`block_indices`/`block_span` 记录覆盖的物理行；决定仍只引用这个首行 `block`，不要
   为窗口内每一行重复写决定。最小的次 OCR 独有脚注决定形状为：

   ```json
   {
     "page": 126,
     "source": "secondary",
     "block": 21,
     "role": "footnote_start",
     "key": "37",
     "source_file": "chapter_1.md",
     "text": "The final visible footnote text.",
     "primary_disposition": "absent",
     "confidence": "high"
   }
   ```
   当 `primary_disposition` 为 `remove` 时，必须改为附带 `primary_block` 或
   `primary_blocks`；当同编号 marker 不止一个时附带 `marker_context`。不满足合同的决定属于
   `retry_required`/阻断，不得靠 `--allow-review-warnings` 放行。

候选/决定报告在重流准备期间刷新时，polish 源选择可继续使用仍与 OCR、归一化稿及已记录结构输入匹配的成功基线；这仅用于准备修复，不表示脚注阶段当前有效。Readiness 与 EPUB 构建仍要求完整当前的脚注验证和 apply 收据。

   `footnote-apply` 会在生成 `footnote_normalized/` 后写入 `footnote_result_audit.json`，再决定是否写有效 normalization checkpoint。该结果审计报告残留数字上标/疑似编号注释、明确 scope 内的编号缺口、疑似未闭合或截断定义，以及归一化后的注释边界和物化完整性问题。编号顺序按 TOC/refinement scope 逐项核对，覆盖单文件和多分片章节；有精确页面边界或不同 `section_id` 的下降序列作为重启，不跨该边界推断缺号，缺少这类边界证据时生成 `scoped_numbering_reset_uncertain` 视觉复核。审计产生的语义疑问由视觉复核决定，apply 不移动未确认内容或翻译内容。

   另有一项上游候选召回改进：首次 `footnote-prepare` 会把通用 `Text` 块中的行首数字 `<sup>…</sup>` 作为视觉复核候选，即使常规候选逻辑会把该块压制为普通编号列表上下文，也按精确页/来源/block 和侧车哈希交给 Subagent。图像复核该块角色。apply 后的结果审计只检查转换后的稿件；若仍需复核，下一次 `footnote-prepare` 会把当前结果报告中的任务投影为补充视觉任务，且仅在报告绑定的源稿与归一化稿哈希仍匹配时复用。代码/注释、Markdown 脚注定义及其续行等结构会排除在对应残留标记扫描之外。主/次 OCR 及旧原生 layout 沿用各自当前证据模式；`endnotes_only` 不扫描页脚注候选，但会审计尾注定义、截断及归一化物化完整性；`disabled` 的状态为 `not_applicable`。

   Subagent 在分配的决定文件中写 `result_audit_reviews`，逐项绑定当前 `task_id` 和 `evidence_sha256`，并提供所有指定页的图像依据。结果可以确认为合法非脚注、图像确认的原文截断，或确认某个精确候选为脚注；确认脚注还必须在普通 `decisions` 中有匹配的页/来源/block 决定。校验会验证地址、页图和哈希；apply 还会确认已确认的候选确实进入转换计划。审计任务缺决定或仍有歧义时，不得继续成功 checkpoint。

   非脚注例外绑定到具体 marker occurrence。相同 key 或相同文本的重复位置必须逐项复核。疑似脚注定义内的标题只有在 TOC 已复核标题范围与 consumed source span 于同一页精确、唯一定位并实际相交时才标为 confirmed，其他情况保留为 suspected 并交图像复核，不自动挪出注释。

   若 `footnote-validate` 提示某个结果审计任务仍需复核，重跑同一 `footnote-prepare` 以生成带当前证据的补充视觉任务，再由 Subagent 处理并重复 validate/apply。决定只对相同任务和证据哈希有效；同一任务再次仍不确定时升级为 `human_review_required`，停止自动重试。视觉复核提交角色决定；编号规则不负责移动定义或补写翻译。

   脚注阶段至少核对以下产物后才能继续 polish：

   - `footnote_candidates.json`：`source_kind`、`ocr_evidence_mode`、`sidecar_sha256`、
     `review_pages`、页面区域、`audit_candidates` 与候选数量；旧原生稿还要确认候选带有
     `font_size_ratio`/`font_names` 等可用的版面证据；
   - `footnote_visual_audit_manifest.json`：异常区域、区域 bbox、审计原因、页面图/裁剪图和
     review block 清单；有 `pending_review` 任务时不能跳过视觉 Subagent；
   - `footnote_subagent_manifest.json`：`status`、`review_candidate_count` 和
     `visual_audit_task_count`、`review_packet`/`review_packet_sha256`、`unit_context_files`、`endnote_ambiguity_count` 和审计
     manifest；`pending_review` 时不能跳过 Subagent；
   - `footnote_review_packet.json`：Reviewer 的紧凑输入，必须与 manifest 哈希一致；完整
     `footnote_candidates.json` 保留作审计和恢复，不能代替 packet；相邻页窗口、primary/secondary
     sidecar、整页图和 gap review 图都必须保留并检查。
   - `footnote_decision_validation.json`：必须是 `valid: true` 且 `status: validated`，
     或明确的 `no_subagent_review_required`；`retry_required` 和 `human_review_required`
     都阻断；有尾注歧义时还要检查 `endnote_definitions.valid` 和
     `endnote_definition_validation.json`；
   - `footnote_result_audit.json`：`footnotes` 与 `endnotes_only` 模式在没有未决 findings 时必须是 `valid: true`、`status: validated`；`endnotes_only` 不运行页脚注候选扫描，但仍审计适用的尾注定义、截断和物化完整性。存在 findings 时须完成 scoped 视觉复核；`disabled` 模式为 `not_applicable`。适用时报告必须绑定当前源稿、归一化稿、候选报告和决定校验；存在 findings 时不能继续。
   - `footnote_normalization.json`：必须存在且 `valid: true`、`status: validated`，其源稿、
     候选报告、决定校验、结果审计和尾注歧义/决定哈希必须通过当前性检查；不能只凭
     `footnote_normalized/` 中有文件判断完成。
9. 所有 PDF 都必须执行 `polish`，打开工作区 Subagent 读取
   `polish_subagent_prompt.md`，并按 `polish_worker_handoffs/` 中各 manifest 的
   `assigned_files` 写入 `polished_markdown/`，然后运行 `polish-validate`。
   `refine-local` 会同时写入只读的 `refine_boundary_preview.json`：它列出跨页合并后
   脚注行与正文落在同一段、或开句跨页的情况。polish 规则会带上可疑边界数量；Worker
   应据此检查自己 assigned 文件的交界，但 preview 只是布局证据，不得据此移动正文、改写
   脚注或新增 Markdown 结构。
   每个 Worker 写完一个 assigned file 后，必须先运行只读自检
   `uv run pdf2epub -c <config> polish-validate --file <file> --check-only`（translate 同样支持
   `translate-validate --file <file> --check-only`）；该命令只校验，
   不规范化写回目标 Markdown、不写报告或 checkpoint、不创建或清理 `validated/`，因此多个 Worker 可安全并发。自检不通过时
   格式或检查记录错误由 Worker 在原地修复并重跑。脚注语义 issue 须保留目标和 sidecar，报告主 Agent 回到脚注视觉复核流程。
   Worker 全部结束后，主 Agent 仍须运行
   正式的 `polish-validate --file`（或全量 `polish-validate`）写入权威 checkpoint；单文件 `--file` 校验产生同一 `evidence_hash` 的 review 信号时，紧随其后的全量 `<task>-validate`（目标未变化）只汇总合并而不额外叠加 retry 计数，但连续两次全量未改写重试仍按 `retry_count == 2` 升级人工复核，且未通过或未确认的文件不会把格式规范化写回磁盘。
   若启用第二套 OCR，对 OCR/混合型 PDF，前置 `ocr-correct` 通过校验后的字符、词语和符号视为权威；
   该步骤只处理残留换行、段落边界和块级结构，不再纠正 OCR 字符、拼写或措辞。普通正文段落内部不得为了视觉排版新增换行；若仍疑似有 OCR 错误，应退回
   `ocr-correct`，不得在 polish 中改写。若只启用一套 OCR，则没有 page-level 视觉纠错闸门，polish 仍只处理
   结构，不应静默改写 OCR 字符。对旧原生矢量文本运行，该步骤用于从视觉行重建语义段落，同时保留
   原文字符和块级结构。`polish-validate` 还会将源稿与润色稿按忽略换行、Markdown 外层标记和已确认页边装饰的
   方式做内容保真比较；正文 token 或数字标记大量丢失时会阻断。未通过
   `polish-validate` 不得继续实体提取或翻译。
   PDF translate 使用 Markdown validation schema 5，polish 使用 schema 6；OCR correction 和 HTML translation 仍用 schema 3。
   schema 6 要求当前脚注语义 sidecar 和双向上下文 freshness。恢复旧 polish 目标时先运行 `polish --resume`，
   让 worker 复核已有目标并写入当前 semantic sidecar，再运行正式 `polish-validate` 更新 receipt 与 validated 副本。
   只把内容或语义复核实际失败的目标重新润色；旧目标可作为复核输入保留。
   `footnote-prepare` 回流当前 polish semantic issue 时，先区分真实 hash/contract stale 与当前 issue excerpt 无法唯一
   映射到 raw source/primary OCR block。后者保留其他可映射任务，但写入结构化 blocker，`footnote-validate` 必须失败；
   由原 Polish Reviewer 修正现有 semantic sidecar 的精确 excerpt 后直接重跑 `footnote-prepare`。不要用
   `polish --resume` 绕过该 blocker，也不要手工改写语义或伪造 OCR 地址。
   若 translation context/receipt 旧，运行一次 `translate --resume`：`version_only` pending 会由
   本地自动重盖章前滚；只有 `projection_bytes_changed`、`source_changed` 或
   `review_reopened` 的 assignment 才重新派发，随后运行全量 `translate-validate`。
   逐文件 ledger 若单独作为恢复依据，按文件重新校验。规则版本升级本身不要求重跑 OCR。
   polish 还必须清除已确认的页眉、页脚、独立印刷页码和人工 OCR 页码标记；
   诸如 `Preface XII` 的短标题加页码组合在确认属于页边装饰后应整行删除。
   正文数字、标题编号、日期、引用、脚注、参考文献和索引中的页码不得删除。
   润色不得把普通粗体、罗马数字、编号或序数上标升级成 Markdown 标题；普通上标文字、星号和
   匕首号须原样保留。显式 Markdown 脚注引用和生成的 HTML 脚注引用不作为普通上标迁移；裸四位年份
   邻接上标本身不足以判定版次，只有同一行明确的引文列表/页码线索才允许保留为版次上标。
   已确认的 `<sup>N</sup>` 注脚才可规范化为 `[^N]`。
   全量 polish 校验通过后，运行 `uv run pdf2epub -c config.yaml build-epub` 构建原语言正式书名 EPUB，
   并检查目录、段落、脚注和插图排版。翻译继续读取当前 `polished_markdown/validated/`，不重新从 EPUB
   提取；若检查发现源稿问题，按既有 Subagent 流程修复，重新 polish-validate 并重建原稿，再准备或恢复
   翻译，按当前哈希和校验结果重处理失效项。
  当前 TOC 标签会作为 polish 的保护证据；唯一出现且与 TOC 标签相同的源行被删除时，
  必须进入 `review_required`，不能仅因该行位于页首就自动视为页眉。已登记的 TOC
  Part/Chapter **Markdown 标题行**（含编号与内联脚注变体）在页边装饰检测中豁免，独立日期行和 `toc` 非重复页码行同样豁免；例如 `# PART I`、`## PART II`
  不会因尾部罗马数字被误判为 `running_title_plus_page_label`；TOC 标题带副标题时，冒号前
  的短标签也可作为豁免前缀。纯文本 `PART I` 等重复页眉仍按页边装饰候选检测，不因匹配
  TOC 标题而豁免。`bilingual_warnings`/未翻译长英文段落门禁只在 `translate-validate`
  生效，polish 阶段输入输出同为源语言，不触发该警告；遇到有效的 `polish_footnote_reviews` `status: "issues"` sidecar 时，`--check-only` 也会返回非零退出码以路由回脚注复核。

### 2.2 术语提取和翻译

可选的受控书目/索引处理仅适用于 PDF Markdown translation pipeline，并通过配置显式开启：

```yaml
translation:
  special_units:
    bibliography: controlled
    index: controlled
```

运行普通 `translate` 后，严格可解析的已标注角色单元会列入父 manifest 的
`special_pending_files`，不会进入普通 `worker_handoffs/`。对每个文件分别运行
`special-unit-prepare --kind bibliography|index --file <文件名>.md`，只让工作区 Subagent
填写生成的 JSON 小结果，再运行同参数的 `special-unit-apply`。命令完整形式为
`uv run pdf2epub -c config.yaml special-unit-prepare --kind <bibliography|index> --file <文件名>.md`
与 `uv run pdf2epub -c config.yaml special-unit-apply --kind <bibliography|index> --file <文件名>.md`。
Bibliography 仅翻译标题，条目正文
按源文精确保留；Index 仅按条目ID映射术语，页码、顺序、层级和交叉引用需保持。混合正文、模糊
边界、无法精确确认的交叉引用必须回退普通 `translate`，不得按年份/DOI猜测边界或让实体表代替
索引翻译。apply 后仍须执行单文件及全量 `translate-validate`。该模式不替代 PDF 的强制 polish gate。

原语言 EPUB 检查通过后，按以下顺序准备实体、翻译目录和正文；实体提取前不运行
`check-ready`。此处的结构完整门禁在 TOC 翻译校验后执行；此时不得提前开始正文翻译。

1. 执行 `extract-entities`，检查 manifest。按第 1 节选择单份交接或分片加独立汇总，
   仅在需要复核时派发，最终表为 `translation_entities.json`。
2. 执行 `extract-entities-validate`。失败时不得继续。
3. 执行 `translate-toc`，打开独立的工作区 Subagent，按目录 Prompt 写入
   `toc_translation_result.json`，然后运行 `translate-toc-validate`。本地校验会从不可变
   的 `toc_tree.json` 合并生成 `toc_tree_translated.json`。TOC 必须在正文翻译 worker
   启动前完成；正文 worker 不得修改这两个 TOC 产物。
4. 执行完整门禁：

   ```text
   uv run pdf2epub -c config.yaml check-ready --stage translate
   ```

5. 执行 `translate`。该命令会生成 `translate_subagent_prompt.md`、父级 manifest 和
   `worker_handoffs/`。先检查父级 manifest 的 `pending_files`、`batching`、
   `chapter_groups` 和 `worker_handoffs`；随后逐个打开 handoff 对应的工作区 Subagent。
   每个 Subagent 只处理自己 scoped manifest 的 `assigned_files`，同名译文写入
   `translated/`，不得读取或修改其他 worker 的文件。超过 30,000 字节的大单元仍必须
   独立派发；相邻短章节可以在预算内共享一个 worker，但不能把大章节与其他章节合并。
   Prompt 会同时提供一次按预算稀释的全书 TOC 轮廓，以及当前 assigned 文件精确的已翻译
   TOC 标题/子标题上下文；后者对输出标题具有最高权威。拆分单元的后续 part 会在 scoped
   manifest 中收到只读 `preceding_context`（前一分片源文尾部，已剔除脚注定义），只用于
   承接代词和论证语气，不计入输出、不得翻译或复制。术语上下文按 handoff 类型读取：
   合并章节使用 `files` 映射并按文件应用，完整快照只用于审计，不能修改。标题绑定允许
   安全的格式规范化，但不允许近义词替换。
6. 每完成一个单元可运行：

   ```text
   uv run pdf2epub -c config.yaml translate-validate --file <文件名>.md
   ```

   单文件校验会检查本文件绑定的可见 TOC 标题（`toc_heading_bindings_local`）；绑定失败时
   该文件会移出 `valid_files`，保留既有成功的 `translated/validated/` 副本，并进入
   `retry_required`。单文件结果仍只作为 checkpoint，不能替代最终全量校验。
7. 所有单元完成后运行 `translate-validate`。翻译未完工时，全量命令会先输出完成度和
   pending 清单，并暂缓 TOC heading binding；只有所有目标文件存在时才运行该终审门，或显式
   使用 `translate-validate --final` 强制检查不完整输出。`retry_required` 中的明确错误直接重新交给
   Subagent；首次 `review_required` 也重新派发。若报告出现 `human_review_required`，必须暂停
   并询问人工，不能继续自动重试。只有完成复核后才可显式使用
   `translate-validate --allow-review-warnings` 放行。
10. `translate-validate` 通过后，若启用外部校对须先按第 0.4 节通过校对，再执行 `build-epub --only-translated` 构建使用译名的译文 EPUB。
   原语言 EPUB 已在翻译准备前构建并检查。若需在翻译验收后从当前产物一次重建两个正式版本，
   可选运行便利脚本：

   ```text
   bash scripts/build_all_epubs.sh config.yaml
   ```

   该可选脚本依次执行：

   ```text
   uv run pdf2epub -c config.yaml build-epub
   uv run pdf2epub -c config.yaml build-epub --only-translated
   ```

   第一条重建使用正式书名的原稿 EPUB；第二条只生成使用译名的译文 EPUB，不生成
   源语言 `<code>.epub`（如 `_en.epub`、`_de.epub`，由 `source_language` 决定）。需要额外的
   源语言 `<code>.epub` 时可改用 `build-epub --translated`，它生成
   源语言 `<code>.epub`（如 `_en.epub`、`_de.epub`，由 `source_language` 决定）和使用译名的
   译文 EPUB，不会生成正式书名的原稿 EPUB；要交付三种产物，
   必须已有此前构建的正式书名原稿 EPUB。
   源语言版失败时不会中止，仍会继续尝试译文版。`--only-translated`（别名
   `--target-only`）不触发源语言 `<code>.epub`（如 `_en.epub`、`_de.epub`，由
   `source_language` 决定），与 `--translated` 同时出现时以
   `--only-translated` 为准，但仍要求当前有效的 polish 和 translate checkpoint。任一
   请求的构建失败时命令最终返回非 0，已成功的产物保留。单独运行
   `build-epub --only-translated` 只构建译文 EPUB；若原稿尚未构建或已过期，应先重建并检查原稿。
   只运行不带目标参数的 `build-epub` 会缺少译文 EPUB，不得视为翻译流程完成打包。
   `pipeline: epub_conversion` 不得使用本脚本，也不得使用 `--translated` 或
   `--only-translated`，只运行一次 `build-epub`。

   默认拒绝不完整译文；`--allow-partial` 仅用于明确的预览。翻译流程中若
   `translate_validation.json` 对当前 polished source 和 `translated/validated/` 仍有效，
   但本次未带 `--translated` 或 `--only-translated`，命令会打印醒目警告说明只构建原稿
   EPUB。该警告不改变默认构建目标，也不替代显式目标选项。

若已有译文只需要修复页眉、页脚或印刷页码，不要直接用脚本改写 `translated/`，也不必
因此重译全书。可使用一次性的 `repair-page-furniture`：本地命令会快照现有译文，生成
Prompt、manifest 和 worker handoff。准备阶段会扫描译文和对应润色稿，只把疑似页眉页脚的
编号、短标题加页码行及重复短行的局部窗口写入 `repair_candidates`；worker 按候选窗口
分批，而不是按全文 token 分批。工作区 Subagent 只删除确认属于页边装饰的内容，并直接
写回同名译文。完成后运行 `repair-page-furniture-validate`，通过后再运行
`build-epub --translated`。该修复不得改写正文、术语、标题、脚注、参考文献或索引页码；
不确定的候选必须保留并报告。候选窗口只是判断提示，不是本地自动删除授权；没有候选的
文件应保持不变。

若确实不需要书内实体表，必须显式使用 `translate --skip-entities`，并让 manifest 记录
这一选择。不得默默跳过实体提取。

### 2.3 PDF 翻译保真规则

- 保持 Markdown 标题层级、公式 `$...$`、脚注 `[^...]`、图片链接和表格结构。
- 正文翻译 prompt 要求人名地名首次出现附原文、古希腊语标注原文和拉丁化拼写、拉丁语标注
  原文；这些是编辑规则，不改变结构、术语优先级或校验门禁。并行 part worker 按 assigned
  unit 和 scoped context 判断首次出现，跨 unit 的绝对首次以实体表或上下文证据为准。
- EPUB 公式目前使用 Unicode 优先、`latex2mathml` 复杂公式回退的 MathML 路径；不要默认引入
  XeLaTeX/`dvisvgm` SVG 渲染或新增系统依赖。只有用户明确要求并完成独立依赖设计时，才可另立任务评估。
- 源文件末尾的 `REFERENCES`、`Literatur`、`Notes` 等若不是标题，译文也不得升级为标题；
  只有高置信度的单个末尾标签可用 `--fix-reference-heading` 修复。
- `bibliography` 必须保留作者、书名、年份、版次、DOI/URL/ISBN、页码和引用标点。
- `index` 必须保留条目层级、页码、页码范围、交叉引用和条目数量。
- 索引校验按条目行、缩进层级、续排及页码锚点诊断疑似合并/拆分，短的无页码缩进行无法确定是子条目还是续排时，按源/目标对应结构报告歧义，并给出源和目标行号及附近条目。它不自动改译文。
- `translate-validate` 会额外比对参考文献/索引中的数字标记；发现数字丢失、改写或重排
  时必须返工。普通中文正文中的 `untranslated_source_detected` 和目标语言审计失败是
  阻断条件；普通正文中的 `bilingual_warnings` 首次进入 `review_required` 并重新派发，
  同一文件复核后仍存在则进入 `human_review_required`，不再出现“打印 warning 后无事发生”的
  隐式继续。参考文献和索引仍按其专门规则校验。
  `Volume II`、`Part IV` 等明确卷册语境的罗马数字按数值与阿拉伯数字比较；裸 `I`/`II`
  不作为数字标记，不得凭空添加或改写卷册语义。

### 2.4 PDF 纯转换流程

纯转换模式不需要伪造 `source_language: Chinese` 和 `target_language: Chinese`。
最小配置如下：

```yaml
title: "Your Book Title"
input_pdf: "input/your_book.pdf"
pipeline: epub_conversion
```

完成 `polish-validate` 后可运行：

```text
uv run pdf2epub -c config.yaml check-ready --stage package
uv run pdf2epub -c config.yaml build-epub
```

`extract-entities` 和 `translate-toc-validate` 在该模式下会明确标记为不适用；
`translate`、`translate-validate` 和 `build-epub --translated` 会被拒绝。该模式生成
原语言 EPUB，不生成 `translation_entities.json` 或 `toc_tree_translated.json`。

## 3. EPUB 高保真翻译流程

1. 检查 `input/` 中的 EPUB（也支持 MOBI/AZW3），在 `config_epub.yaml` 填写书名、输入文件、
   源语言和目标语言。外部术语表按第 1 节规则选择。
2. 如需选择外部术语表，先执行 `uv run pdf2epub -c config_epub.yaml glossary-candidates`，
   查看候选报告后再明确写入 `translation.glossaries`；跨语言参考表明确写入
   `translation.reference_glossaries`，只能作为只读参考，并由当前源/目标语言词形投影为稀疏上下文。
3. 执行：

   ```text
   uv run pdf2epub -c config_epub.yaml html-prepare
   ```

   首次产物包括 `compressed_units/`、mapping、元数据输入/Prompt 和实体提取 Prompt。
   mapping 以 `package_relative_path` 记录 EPUB 内解码后的完整 ZIP 成员路径；翻译单元名由该完整路径
   稳定生成，不能按 basename/stem 推断页面身份。`html-prepare` 会记录包含路径身份的缓存；旧缓存或
   缺少路径身份的旧 mapping 不会直接复用。旧 mapping 只有在可唯一匹配当前 spine 页面时才迁移，
   并保留其现有译文文件；无法唯一匹配时停止并提示处理，不删除或覆盖译文。
   当前输入 EPUB、压缩单元和行数预算未变化时，后续运行复用该缓存，只刷新实体/术语上下文和 worker
   handoff，不重复解包和压缩。新提取的密集单元按连续的完整非空行平衡拆为不超过
   `max_nonempty_lines`（默认 350）的
   `.partN.md`；不得拆开 HTML 标签行或段落行，顺序和 mapping 必须保留。升级时已属当前的提取缓存
   保持原样，不因新拆分算法重新分片。
4. 立即打开工作区 Subagent，读取实体 Prompt/manifest，写入 `translation_entities.json`；
   完成后再次运行 `html-prepare`，让正文和元数据任务挂载当前实体表及外部术语表。
   EPUB 实体提取默认排除 `Index`、`Bibliography`、`Copyright` 和 `Cover` 等确定性附录，
   其余正文章节仍按 manifest 逐文件读取。
   确实不需要实体表时才使用 `html-prepare --skip-entities`。
   确认实体表当前并重新运行 `html-prepare` 后，按父级 manifest 的 `dispatch_plan` 顺序派发；
   主 Agent 读取 manifest 关联的 `translate-html_dispatch_prompt.md` 派发清单。清单列出每波
   scoped prompt/manifest。先核实真实活动会话和 lease，扣除活跃 worker 与 metadata 占用的波次额度，
   再按剩余 wave cap 与 IDE 槽位同时打开首波 eligible 独立 worker，并等待结果。`active_same_assignment`/assigned/running
   需要接回或等待，conflict 需先解决；实际 extreme worker 活跃时不启动普通波。无待处理正文时
   不重派正文，只检查仍 pending 的 metadata 并完成全量校验。一波完成后再开始下一波。
   metadata 占用同一波的并发名额。波次额度是本地静态操作提示，不会启动模型或强制 IDE 信号量；
   每个 worker 仍只处理其 `assigned_files`。translate-html 在每个 extreme worker 边界内将
   ordinary worker 稳定收集并按配置 cap 装波，再将 large worker 稳定收集并按 `min(2, cap)` 装波；
   extreme worker 仍独占，assignment、worker id 和文件顺序不变。PDF translate/polish 继续按原顺序规划。
5. 读取第二次生成的 `translate-html_subagent_prompt.md`、父级 manifest 和
   `translate-html_worker_handoffs/`，打开每个 handoff 对应的工作区 Subagent，将同名译文写入
   `translated_compressed/`。单元文件名是稳定身份标识但对 worker 属于 opaque ID；必须按
   handoff 原名写译文，不重命名、不合并文件，也不得改 mapping。mapping 中的
   `package_relative_path` 是构建器恢复到原 EPUB 成员的权威路径。只处理 scoped manifest 的
   `assigned_files`。
   正文 worker 按 TOC 顺序把相邻短分支装入同一任务；合并任务使用 `files` 映射并按文件
   应用稀疏术语上下文，大分支拆分时使用 `shared_entries` 和 `local_entries`，不得读取
   或混用其他分支的上下文。不得把多个 HTML 单元合并成一个输出文件。
6. EPUB 正文必须保持非空翻译单元 1:1 对齐；不得在单元内部增加换行；HTML 标签、属性、
   实体、占位符、`<div>` 容器、`<i>` 数量/顺序/嵌套必须原样保留。
   章节分组按 mapping 中的完整 package path 与 TOC 的解析后目标路径匹配，不按文件名 stem 猜测。
7. Subagent 按 `metadata_translation_prompt.md` 写入 `translated_metadata.json`：
   `original_title`、作者和出版社保留原文；译名写入 `translated_title`；目录顺序、href、
   anchor、level 不变；`translated_description` 和 `translated_rights` 保留为顶层字段。
8. 正文 worker 只对自己 `assigned_files` 中的文件（包括 `.partN.md`）运行
   `html-validate --file <文件名>`，退出码为 0 才报告完成，不运行全书校验。正文分片和
   `translated_metadata.json` 全部完成后，由主代理运行全量 `html-validate`。
9. 全量通过后，若启用外部校对须先按第 0.4 节通过校对，再执行下列命令。

   ```text
   uv run pdf2epub -c config_epub.yaml build-html-epub
   ```

   如果构建报告出现导航更新 warning，暂停并检查报告；确认可以接受后，才可显式使用
   `build-html-epub --allow-navigation-warnings` 放行。不要默认放行 warning。完成后运行
   项目的最终 EPUB 渲染回归测试。EPUBCheck 是外部 Java 工具；安装官方 W3C EPUBCheck
   发布版本并通过 PATH 或 `html_translation.epubcheck_path` 指定可执行文件。`warn` 模式找不到工具时
   只记录跳过信息，不代表校验通过；`strict` 模式找不到工具会失败。

## 4. 轻小说 EPUB 流程

1. 执行 `translate-novel -i <input.epub>`，生成 `novel_units/`、manifest 和 Prompt。
2. 打开工作区 Subagent，只处理 manifest 的 `pending_files`，写入 `translated_novel/` 和
   `translated_metadata.json`。
3. 作者、出版社、图片标记和段落边界必须保留；运行 `translate-novel-validate` 后才能
   执行 `build-novel-epub`。

## 5. arXiv / LaTeX 流程

1. 执行 `translate-arxiv <source>`，打开工作区 Subagent，按
   `.pdf2epub/tex_subagent_prompt.md` 和 manifest 处理 `pending_units`，写入
   `translated_tex_units/`；不得修改 `source/`。
2. 执行 `translate-arxiv-validate --output-dir <run_dir>`；通过后才交付编译产物。
3. `source/` 快照只有在旁置身份记录、规范化输入身份/内容指纹和源树 SHA-256 均匹配时才可恢复；旧的无记录快照
   仅在本地输入可用且文件树完全相同时兼容恢复。身份不明或输入已切换时命令会失败并
   保留旧快照；请使用新的运行目录继续处理，不要手工覆盖 `source/`。
4. TeX manifest schema 2 只复用当前校验过的单元：源指纹、布局指纹、源/目标语言、主文件和
   `unit_chars` 必须与上次验证一致；每个单元的源哈希和已验证目标文件哈希也必须匹配。
   编译成功后会记录 `validated_units` 与 `validated_target_sha256`，连续 `--resume` 保留这些
   检查点。旧 manifest 没有目标哈希时一律视为未验证，重新交给 Subagent 并运行校验；不能
   仅凭非空译文或旧 `validated_units` 跳过。

## 6. 断点、失败和打包禁令

- 额度耗尽、模型 500、Subagent 超时或输出截断：保留已有文件，先运行对应校验，再用
  `--resume` 重建 manifest；只重试 pending 或 invalid 项。
- 不要凭目标文件非空判断完成；必须有同源文件 SHA-256 匹配的本地校验记录。
- 实体表、TOC、术语上下文或源稿哈希变化后，旧 checkpoint 不得复用。
- 旧原生运行若缺少 `pages/page_*.ocr.json`，新版本无法再生成 native sidecar；保留现有
  产物并用旧版本恢复，或把该页集视为没有原生版面证据，不能用新的视觉 OCR 静默补齐后
  继续复用旧的脚注/插图决定。
  如果 PDF、页源、TOC 或已确认插图绑定发生变化，按顺序重新检查
  `illustration-validate`/`illustration-apply`、`refine-local --resume`、
  `footnote-prepare`、`footnote-validate` 和 `footnote-apply`，不要直接复用旧的
  `footnote_decisions.json` 或 `footnote_normalization.json`。
- 出现 `No page layout sidecars found`、`source_kind` 不一致、sidecar 哈希过期、原生
  page/block 地址无法唯一定位或缺少正文命中时，保留现有产物，先修复源阶段并用原命令的
  `--resume` 重建；不要手工编辑决定文件来绕过校验。
- 元数据 JSON 必须整体重写为合法 JSON；拒答/免责声明、缺失文件、结构不匹配或全量
  校验失败时禁止打包。
- 所有写入 JSON、manifest、Prompt 索引的工作区相对路径必须使用 `/`；读取历史产物时
  可以兼容 Windows `\\`，但不得继续生成反斜杠路径。

## 7. 安全、Git 和 Windows 约定

- 严禁硬编码未经授权的内部项目 ID、伪造请求头或冒用云服务凭据文件。
- 不从 Python 调用翻译 API；所有翻译和结构判断使用 Antigravity 工作区 Subagent，
  消耗官方 IDE 会话配额。
- 工作区内的编辑和测试可自动执行；仓库外路径或不可逆操作先确认。
- 本仓库直接维护当前主分支，不创建临时分支；用户明确要求上传 GitHub 时才提交并推送 fork。
- GitHub 发布只上传源码、测试、配置模板和维护文档。不要使用无选择的 `git add .`：
  明确排除 `.secrets/`、`config.yaml`、`input/`、`output/` 以及根目录的一次性翻译脚本和报告。
  本地凭据读取接口位于 `pdf2epub/local_credentials.py`，密钥和本地运行时不能上传。
- 上传前至少执行 `git status --short`、`git diff --check`、`uv run pytest -q`，并确认
  `git check-ignore -v .secrets config.yaml` 均命中忽略规则。
- Windows 普通命令优先使用 Git Bash；复杂文本/JSON 处理优先使用 UTF-8 Python；不要把
  复杂 Bash 语法传给 PowerShell，也不要为一次性翻译交接制造临时脚本。

## 8. 本地临时文件归档约定

- 临时脚本、翻译实验、中间切片、比对结果、审计报告和一次性调试输出统一放在
  `.work/<task>/`，不得散落在仓库根目录。`.work/` 是本地工作台，不进入 Git。
- PDF/EPUB 流程自身的 scratch 文件继续放在 `output/<title>/scratch/<task>/`；不得把流程
  生成的中间结果复制到根目录或提交到源码目录。
- `scripts/` 只放可复用、经过测试并准备纳入仓库的工具；一次性翻译脚本放 `.work/`。
  `tests/` 只放可重复运行的测试，不放临时验证脚本或数据快照。
- 正式术语表、配置模板、源码、文档和测试不属于临时文件；尤其不能因为“看起来像数据”
  就把 `glossaries/`、`input/` 或 `output/` 内容移动到工作台。
- 现有历史临时文件迁移前必须先确认用途；迁移应使用可恢复的移动并保持任务子目录，
  不得用清理命令批量删除未知文件。
