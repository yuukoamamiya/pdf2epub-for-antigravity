# Antigravity Subagent 工作流

本项目的推荐翻译路径不从 Python 调用 Google 或 Antigravity API。需要判断和翻译的工作交给 Antigravity IDE 中的 Subagent，Python 做本地文件处理和确定性校验。显式启用外部译后校对时，主代理另行通过 `proofread-run` 调度只读 Codex CLI。

## 译后校对与论证简报

PDF 翻译和 HTML/EPUB 新书模板默认启用论证简报与校对，可分别关闭。校对会将原译文及上下文
发送给 Codex 服务。正文翻译全量校验通过后，启用 `proofreading.enabled` 的书籍进入
`proofread-prepare → proofread-run → proofread-validate`。主代理用 `proofread-status --json`
查看当前进度。只将 `revision_required` 中的当前任务交给工作区 Subagent，修订后重跑单文件、
全量翻译校验和校对。命令分别执行盲审和旧问题复核，分歧或缺证据时暂停并交人类。
轻微问题留在 `minor` 清单。仅校对通过且其他门禁也通过时才可打包。未启用时沿用下文的原有顺序。
独立开关 `translation.argument_map: true` 可让实体提取同时生成学术论证简报，
通过原有实体校验后按文件提供给翻译与校对，无须提前试译。
详见[校对配置及恢复](proofreading.md)。

执行时以仓库根目录的 `AGENTS.md` 为唯一规范源；本文档只提供背景说明和示例，
不应被主 Agent 当作独立的简化 SOP。尤其是正文翻译、润色、结构判断和术语提取，
必须先打开工作区 Subagent；Subagent 入口不可用时应暂停，不得由主 Agent 代做。

本文是维护者用的阶段合同文档：它解释每个命令生成什么、Subagent 读取什么、校验器如何
判断 freshness，以及下一阶段消费哪个目录。使用者快速了解功能和流程请看
[`README.md`](../README.md)；需要直接执行任务时只看 [`AGENTS.md`](../AGENTS.md)。

## 当前实现基线

- 默认 PDF 主 OCR 是 Chandra。公共模板预选 DeepSeek-OCR 作为次引擎，默认关闭，也可[单独主用](deepseek-ocr.md)。
- `ocr.secondary.enabled` 是单 OCR/双 OCR 的唯一开关，同时约束 OCR 纠错、脚注候选和整页插图候选。
- 原生文本输入路径已删除：所有新 PDF 运行都使用视觉 OCR，不存在 `pdf_text.mode` 或
  其他页面来源开关。旧版本留下的 `source_kind: native_text` page-point layout sidecar
  只作为旧产物兼容读取，不再由新运行产生。
- Chandra 和 DeepSeek 的 grounded 模式写入 layout sidecar。次 OCR 只写入独立的逐页文本和 layout sidecar，不静默
  覆盖主 OCR。
- EPUB 公式使用 Unicode 优先、MathML 回退方案；当前没有 SVG 公式渲染器，也不要求
  `dvisvgm`、XeLaTeX 或 TeX Live 参与普通 EPUB 构建。
- 任何“存在文件即可继续”的旧流程都不再成立：必须检查当前源哈希、manifest、validation
  report 和证据模式。

### OCR 后端的维护边界

当前 OCR 后端通过延迟注册保持可选依赖隔离：

| 后端 | 运行位置 | 进入主流程的接口 | 本地运行时是否随项目发布 |
|---|---|---|---|
| Chandra | 主项目 Python 进程 | `ocr/backends/chandra.py` 的 page result | 否；只发布接口和配置模板 |
| DeepSeek-OCR | 主项目客户端连接独立模型服务 | `ocr/backends/deepseek.py` 的 page result | 否，模型与推理服务另行部署 |

兼容性页面后端 VLLM 仍可作为显式主后端使用，但不属于默认双 OCR 路径；它的 SDK 通过可选
依赖安装。Azure Document Intelligence 与 Google Cloud Vision 后端已移除；配置中出现
未注册或退役的 backend（包括这两个旧名字）时，`doctor` 会直接失败，不能把它当作可选依赖
缺失来处理。

本地凭据使用被 Git 忽略的凭据目录。DeepSeek 通过 `api_key_env` 指定环境变量名。发布源码时不包含
`.secrets/` 或 `config.yaml`。

## Subagent 模型配置

在开始长任务或恢复中断任务前，推荐先运行只读诊断：

```text
uv run pdf2epub -c config.yaml status
uv run pdf2epub -c config.yaml status --json
uv run pdf2epub -c config.yaml doctor
```

`status` 不创建或更新 checkpoint；它只读取当前 manifest、哈希和 validation report。`doctor`
还会检查配置中的 OCR backend、已选择的可选 SDK 和输入文件。

在 `config.yaml` 或 `config_epub.yaml` 中设置：

```yaml
subagent:
  models:
    translation: <configured translation model>
    default: <configured default model>
  batching:
    # Optional PDF whole-book TOC orientation budget; the exact chapter TOC
    # contract remains separate and authoritative.
    global_toc_tokens: 1200
    pack_adjacent_chapters: true
    max_chapters_per_worker: 3
    # Opt-in: let tiny special units share one special-only worker.
    pack_tiny_special_units: false
    # Conservative default; up to 6 independent hand-offs may be enabled when
    # the IDE/model quota permits it.
    max_concurrency: 3
    # Packed adjacent chapters may use this combined source-token budget;
    # default is twice max_source_tokens.
    max_packed_source_tokens: 24000
  # 可选：覆盖某个具体任务
  # task_models:
  #   refine: <configured task model>
```

默认规则是：先读取 `task_models[task]`、`models[task]`；翻译任务随后读取 `models.translation`、`models.default`，其他任务随后读取 `models.default`。配置均未命中时，翻译任务推荐 `gemini-4-neon`，`refine`（TOC/结构判断）、`footnote-prepare`、`polish`、`extract-entities` 和 `illustration-prepare` 统一推荐 `gemini-4-helium`；其他任务推荐 `inherit`。显式配置仍可覆盖相应任务。每个生成的 `*_subagent_manifest.json` 和提示词都会写出推荐模型，供 Antigravity 中的 Subagent 选择。这里是任务合同，不是 Python 对模型 API 的调用或强制切换。

## 额度耗尽与断点续传

正文任务按文件拆分。使用 `--resume` 重新准备任务时，manifest 会根据目标目录写出 `completed_files` 和 `pending_files`；提示词要求 Subagent 只处理 `pending_files`。已经通过校验的输出不会被重新覆盖。新 manifest 还会按单元比较 `unit_context_sha256` 和精确 TOC 上下文，因此外部术语表变化只会使受影响单元重新进入 `pending`；没有单元哈希的旧 manifest 才采用整批重做的兼容策略。Subagent 输出遵守 `atomic_output_contract`：先写临时同级文件，再原子替换正式文件；校验器会清理遗留临时文件，并把无效目标移到可恢复的 scratch 区。恢复前建议先运行对应的 `*-validate`，这样可以先发现空文件、行数不一致或标签损坏。

PDF `translate`/`polish` 的全量报告和逐文件 ledger 会保存 validation-time `unit_context_sha256` 与 TOC heading context。上下文改变或移除后，重复 prepare 不能刷新旧 receipt；先 prepare 更新 manifest，再正式 validate 现有目标，之后 resume 才能复用。旧 receipt 缺少上下文快照时，若当前单元没有上下文仍兼容复用；若已有 unit/heading 或全书 context，则要求一次正式校验。校验发现 `prepared_context` 文件实际哈希与 manifest 不符时，保留最后成功的 validated 副本并提示刷新 context、重新校验；合法 target 保留不移动。若同单元另有内容错误，内容错误仍会隔离当前 target。Full validation 替代旧 partial ledger 前会保留原始 ledger bytes 到 `scratch/<task>/superseded_checkpoints/`，并在最新报告记录相对路径和 SHA-256；check-only 不创建此归档。

正式 Markdown 校验不会在开始时清空 `validated/`。每个通过核心校验的文件先写入临时候选副本，再核对候选 SHA-256 与审计目标，并复查源、目标、语义侧车和 prepared context 快照；只有这些检查通过才原子替换接受副本。替换前的最后成功字节按内容哈希保存到 `scratch/<task>/previous_validated/`，以便中断或后续替换失败时恢复。全量失败仍保存逐文件结果，当前有效的兄弟文件可由 `--resume` 复用；但旧副本本身不能让过期全量 receipt 通过 readiness/build。全量成功时，源清单之外的接受副本移至 `scratch/<task>/retired_validated/`，避免阻塞新的完整 inventory。translate `--file` 的局部 TOC 标题检查在候选提升前对原始目标运行；失败时只更新文件 checkpoint，不删除旧接受副本。translate 的局部成功不会把之前失败的全量 receipt 升级为通过，需再次运行全量校验。多个文件的候选提升中断时，已替换的旧内容仍在 `previous_validated/`，混合目录哈希也会使旧 receipt 失效。

脚注 handoff 的 unit context 使用独立的 `projection_version`：`refine-local` 在大章拆分后会根据各分片跨页 span 自动写入 `part_page_ranges`，当单元在 `tree_progress.json` 中提供显式、合法的 `part_page_ranges` 时按该分片页范围投影以缩小失效半径；缺少精确 part→page 映射时继续使用章节级证据与失效范围，不推断分片级页范围。`footnote-apply` 在写入成功证据时若多片共享边界页，会结合计划归属与块文本唯一解析所属分片。加载时以候选报告和 review packet 的页来源重新核对侧车路径，context 自身的页/fact/hash 不能作为来源证明。旧 context 缺少当前 projection version 时，重新运行 `footnote-prepare` 与 `footnote-validate`，原有 decision 文件保留，只有当前证据身份仍一致且校验通过时才可复用。此刷新不会调用 OCR，也不会放宽语义决定门禁。
成功 apply receipt 还会记录已应用决定的拥有文件和 OCR block 内容哈希。恢复时仅在该文件所属单元内查找唯一内容匹配；若清理改变了 block 序号，可据此恢复地址，内容变化、无匹配或多重匹配会保留旧决定并创建局部视觉复核。上一页最后物理脚注以断词连字符、开放括号等形式结束时，下一页页首（含跨 `part` 边界及块 0）或既有底部候选紧邻上方的合格文本块可作为带 `result_audit_admitted: true` 的 review-only recall 进入现有审阅流程；它会自动保持 `review_pages` 有序并补齐新增页面的视觉图，不会自动分类或移动正文。重复准备/校验同一当前决定保持幂等，不增加 retry 计数；这次证据字段变化没有提升全局 schema。

PDF/EPUB 的 `translate` manifest 会在 `worker_handoffs/` 按 TOC 顺序为相邻短章节装箱，生成隔离的最小 manifest 和提示词；拆分单元的后续 part 会收到只读的 `preceding_context`（前一分片的源文尾部，已剔除脚注定义），仅用于承接代词和论证语气，不计入输出、不得翻译或复制；父级 manifest 保留完整审计索引，worker 只接收自己的文件、批次、上下文哈希和必要的章节元数据，不重复携带全书文件统计、章节映射或审计快照路径；
`polish` 使用独立的 `polish_worker_handoffs/`，避免不同阶段的任务被误认。每个 Subagent
只读取自己 handoff 的 `assigned_files`；包含 large/extreme 或超过 30,000 字节单元的 batch 自动独立占用单独 worker，不能与
其他普通分片混装。polish 的普通章节仍可适度打包，文件与 token 预算受
`subagent.batching.polish_max_files`（默认 `min(max_files, 4)`）和 `max_packed_source_tokens` 双重封顶；`index`、
`bibliography`、`notes`、`author_notes`、`toc`、`catalog`、`ad`、`copyright`、
`frontmatter`、`metadata` 和 `cover` 会标记为 isolated batch，并各自占用独立 worker，
不与普通章节或其他特殊角色混排。隔离 worker 的 prompt 只针对其 assigned files 高亮
index 条目 1:1、书目逐条、notes 标记和 CIP/版权页短行标识符规则。其中 `special_role_audit.py` 支持显式文本范围（如 `dal A al B`、`1939年至1941年`、`1911-26` ↔ `1911-1926`）与书目/`notes` 自然中文日期/年代/期号（如 `25 giugno 1945` ↔ `1945年6月25日`、`Jan. 1922` ↔ `1922年1月`、`1920s` ↔ `20世纪20年代`、`n. 5, 1952` ↔ `1952年第5期`），并在索引条目解析中识别带强调的 `*See also*`/`siehe`/`voir` 交叉引用；它仍严格拒绝数字篡改或范围边界重组，并在不匹配时输出精确的 `source line` / `target line` 与局部上下文；校验失败的无效目标会保留并移动到 `scratch/<task>/invalid_outputs/`，CLI 同时打印隔离路径供定位修改。普通单章节 worker 的
术语上下文只注入一次；相邻章节合并 worker 使用按
文件分区的直接上下文；大章节拆分时使用 `shared_entries` 和当前分片的 `local_entries`。

PDF 角色使用 TOC 与 `tree_progress.json` 的稳定 `node_id` 对齐，并校验两者的路径一致。
只有兼容旧 checkpoint 时才使用无身份/无路径的顺序回退。`bibliography`、`index`、`notes`、
`author_notes` 会穿过普通 `chapter` 子节点继承；其他特殊角色只作用于显式声明节点，普通
chapter 不会清除上述可继承角色。同一节点在 TOC 与 progress 中显式声明不同特殊角色时阻断。
TOC 范围诊断会明确报告父子页/行范围和实际 next sibling；exclusive `end_line` 是首个不属于
该节点的行，子节点页/行范围必须包含在祖先范围内。共享页边界仅在存在明确行证据时给出待审阅的
候选范围；校验只给出修正建议，不自动修改 TOC、扩展父范围或应用候选。原生 outline 与 TOC
冲突只写入 draft warning，供操作员对照 OCR 复核。
父 manifest 记录每个物理文件的角色与来源；scoped worker manifest 只投影 assigned 文件条目。
显式角色与保守文本推断结果统一进入隔离分批、assignment 哈希和 validation-time role receipt。
角色或来源改变后，`--resume` 会让受影响文件保持 pending；准备 manifest 的刷新本身不能更新旧验证
receipt，必须用当前角色运行正式校验，再次准备才会复用该文件。旧 receipt 缺少角色快照时，只在
观察到当前角色/来源与旧记录不同时失效；普通角色未变化的旧单元仍可复用。

父级 worker manifest 可附带 `dispatch_plan`，按波次列出 `worker_ids`、`max_concurrency` 和
`reason`（`ordinary`、`large_units`、`extreme_unit`）；worker handoff 对应记录
`dispatch_wave`、`dispatch_wave_max_concurrency` 和 `dispatch_wave_reason`。操作时顺序完成每一波
再开始下一波：配置并发（有效上限 6）是全局上限，普通波使用配置额度；按最大单文件大小，
达到 `large_file_token_threshold`（默认 12,000 tokens）时 worker 波限为 2，达到
`extreme_file_token_threshold`（默认 24,000 tokens）时该单元独占额度 1。metadata 与正文共用波次额度，不能和极大单元波重叠。
该计划是操作员合同，不会启动模型或强制 IDE 实际信号量，也不授权 worker 调度其他 worker。每个
不同 assignment 必须使用独立的新工作区 Subagent 会话；同一 assignment 的修复重试可保留原会话。
同波必须按可用 IDE 槽位和 wave cap 并发派发独立 worker；有空槽时不得通过旧会话串行排队。可用容量不足，
或当前任务有已记录的服务商临时更低并发上限时，按实际剩余启动额度分组，并须记录实际峰值、如实报告，
不要求占满 4 个槽位。总并发 cap 包含正在运行的所有 worker 与 metadata。普通波
不超过配置额度，大单元波不超过 2，极大单元波不超过 1。禁止把新 assignment 或后续 wave 顺延到旧
worker 会话。整波完成且主 Agent 验收后才开始下一波。完成后主 Agent 保留结果和审计记录，确认会话终止再调用 `release_dispatch_lease()`；恢复时
先检查真实活动会话以避免重复派发，不得盲目释放活跃 lease。lease API 继续提供原子 claim/renew/release，
不强制绑定 IDE session 生命周期。

provider 429 的操作员恢复状态与译文验证 receipt 分开，使用 `dispatch-record-failure`、
`dispatch-status`、`dispatch-resume`。`dispatch-plan --task <task>` 只读复用 manifest 的
`dispatch_plan`，列出本波 worker、scoped prompt 与 assigned_files；它不写文件、不占额度，
也不能替代真实会话与容量核对。`rate_limit` 用 Retry-After 或有界指数退避；
`quota_exhausted` 需提供 timezone-aware `--reset-at`，缺失时进入 operator block；
`unknown_429` 有界重试后也需人工确认。例：
`uv run pdf2epub -c config.yaml dispatch-record-failure --task translate --worker-id worker_001 --assignment-sha256 <current-digest> --kind rate_limit --retry-after 120 --actual-peak-concurrency 2 --temporary-cap 2`。
每波前及恢复后读取最新 status，报告实际空闲 IDE 槽位和当前运行中的任务 worker 数（包含 metadata）。
`concurrency_cap=min(configured,wave,temporary)` 是总并发上限，`new_worker_slots=max(0,min(free_slots,concurrency_cap-active_workers))`
才是本次最多新派发数；活动数未知时该字段为 `null`，不能从 lease 数推断。temporary cap 只影响之后的派发，不终止运行中的 worker；extreme wave 总 cap 为 1。
恢复时先核对 IDE 活跃会话、lease 与 validation，再用 `dispatch-resume --confirm-sessions-reconciled`
（quota 类还需 `--confirm-quota-available`）。这只记录操作员审计，不释放 lease、不校验译文、
不重试网络请求或切换模型；只恢复 pending/invalid 单元。降低并发不保证解决小时额度耗尽。
若旧工作区会话已结束，或保存的模型标识在当前执行环境不可用，保留已有输出，先运行对应的单文件校验
和适用的全量校验以确认已完成结果；再运行原准备命令 `--resume`
更新 pending/invalid handoff，再看最新 `dispatch-plan` 的 scoped prompt 和 assigned files，
只将 pending assignment 交给新的工作区会话，并选用当前可用的继承/默认模型。不要重复尝试失效会话或旧模型标识；
确认会话结束后才释放 lease。上述状态命令不读取或控制 IDE 会话，也不会自动释放活跃 lease。


`translate-html` 按原 worker 顺序保留 assignment 身份，只调整 dispatch wave：每个 extreme
worker 是不可跨越的边界；边界内 ordinary workers 稳定收集后按配置 cap 装波，large workers
随后稳定收集并按 `min(2, cap)` 装波。`max_concurrency: 1` 仍逐个派发。父 manifest 的
`dispatch_strategy` 记录该策略，并关联主 Agent 专用 `translate-html_dispatch_prompt.md`；此清单
列出波次及 scoped handoff 路径，不得交给 worker，也不复制到 scoped manifest。CLI 报告计划 worker
数、波数、首波规模/cap 和 scoped 入口。它只生成静态计划，不表示已启动会话或确认 IDE 槽位。
恢复时先核实会话与 lease：assigned/running/active_same_assignment 应接回或等待，conflict 先解决；
实际 extreme 活跃时不得启动普通波。没有 pending 正文时不重派正文，只处理仍 pending 的 metadata
并完成全量校验。PDF translate/polish 保持 source-order 规划。

polish/translate worker 的 scoped prompt 会在 assigned task 前给出只读自检命令：
`uv run pdf2epub -c <config_path> polish-validate --file <assigned_file> --check-only`（`translate-validate` 同样支持 `--file <assigned_file> --check-only`）。
manifest 记录当前 hand-off 的 `config_path`（POSIX `/` 分隔）；若旧 manifest 没有该字段，
prompt 使用“本次 hand-off 使用的同一配置”措辞，不编造路径。`--check-only` 必须与
`--file` 同时使用，只运行单文件校验，不写 `polish_file_validation.json`/`translate_file_validation.json`，不创建或清理
`validated/`，也不移动或删除已暂存文件。这样每个 worker 可以独立闭环，
又不会并发争写共享 checkpoint。worker 全部结束后，主 Agent 仍运行正式
`polish-validate --file`/`translate-validate --file`（或全量 `<task>-validate`）写入权威 checkpoint；只有该权威记录
才可作为后续打包和翻译门禁。check-only 识别到 Markdown 外层 fence 或可修复的参考文献标题时，
只审计内存中的规范化候选，不写回目标 Markdown；它也不清理临时文件、不写 partial ledger、
验证报告或 checkpoint。formal 校验也仅对通过验收的目标应用规范化并重新计算实际落盘 SHA-256；未通过或未确认的目标保留原文以保持 `evidence_hash` 一致。单文件 `--file` 记录的 review 信号若紧接同一 `evidence_hash` 的全量校验会合并计算为同一轮（不重复计次），随后再次未改动重跑全量才升级人工复核。
PDF translate 使用 Markdown validator schema 5，polish 使用 schema 6。各自的版本升级会使旧 receipt 和逐文件 ledger 失效。
保留已有目标时，旧 translate 目标可由正式 `translate-validate` 重新验收；单文件 ledger 需按文件重新校验。
旧 polish 目标要先运行 `polish --resume`，交 worker 完成当前脚注语义检查并写入 sidecar，再运行正式
`polish-validate` 建立 receipt 和 validated 副本。旧目标可作为复核输入保留。只有新报告列出 pending/invalid
或源上下文确实变化时才重新润色。规则升级本身不要求重跑 OCR。
对于旧 TOC projection，运行一次 `translate --resume` 即可：`version_only` pending 会由本地
自动重盖章前滚，`projection_bytes_changed`、`source_changed` 或 `review_reopened` 的 assignment
才需要重新派发，随后运行全量 `translate-validate`。`translate --resume --dry-run` 已在 preview
中打印 check-ready 门禁和 pending 原因，不需要再单独运行 `check-ready`。TOC heading binding
是增量门：单文件 `translate-validate --file` 立即检查本文件，全量只汇总已验证文件；`--final`
才强制全书清单，不会等到最后一份文件完成才统一爆错。
旧 polish receipt 需先用 `polish --resume` 刷新 sidecar 合同并完成 worker 语义复核，再运行正式 `polish-validate`。
当前有效的旧目标可在校验后进入 validated 副本；只把内容或 semantic review 实际失败的文件交回 Subagent。
Markdown worker 的提示词还明确禁止修改 `pdf2epub/`、`tests/`、`docs/`、`glossaries/` 和项目
配置。准备阶段会对这些受保护文件记录哈希；校验阶段发现 Worker 改动其中任何文件时，
本轮会进入 `safety_blocked`，不会生成可恢复的内容 checkpoint，必须先由主 Agent 处理代码变更。
`translate-toc` 是正文 worker 启动前的独立任务。Subagent 只写
`toc_translation_result.json`；`translate-toc-validate` 从 `toc_tree.json` 本地合并生成
`toc_tree_translated.json`，正文 worker 不写入这两个文件。

恢复重建时，当前校验 checkpoint 已覆盖全部 `assigned_files` 的旧 handoff 不会重新生成；
父级 manifest 在 `retired_worker_handoffs` 中保留 `completed` 审计记录。源哈希变化导致
assignment 失效的旧 handoff 标记为 `superseded`，只生成新的 pending assignment。

每个 worker handoff 还记录由任务、worker、批次和当前源哈希计算的
`assignment_sha256`，并把 `assigned_files` 作为显式授权字段。`--resume` 重建完全相同的
assignment 时只保留旧的 `assigned`/`running` lease 元数据；它是文件合同中的恢复提示，
不等于 IDE 已确认存在对应会话。实际派发前仍必须检查当前工作区 Subagent 列表，确认没有
相同 `assigned_files` 的活动任务；不同源哈希或不同分配会生成新的 assignment，不能复用旧 lease。
调度器可通过 `subagent_dispatch.py` 的 `claim_dispatch_lease()`、
`renew_dispatch_lease()` 和 `release_dispatch_lease()` 完成原子认领、续租和释放；lease 仅用于
协调和审计，不能替代对真实活动会话的检查。发现
`already_active` 或 `conflict` 时必须停止派发，而不是覆盖旧 handoff。

元数据是单个 `translated_metadata.json`，必须整体是合法 JSON；如果额度中断留下半个文件，校验会拒绝它，下一次 Subagent 会完整重写。

## 章节组与 worker 装箱合同

正文翻译 prompt 还包含两条编辑规则：人名地名首次出现时附源语言原文（如`康德（Kant）`），
古希腊语标注原文和拉丁化拼写、拉丁语标注原文。并行 part worker 按 assigned unit 和
scoped context 判断首次出现；跨 unit 的绝对首次以实体表或上下文证据为准。

PDF 和 EPUB 的正文翻译有两个不能混淆的范围：`chapter_groups` 是语义范围，
`worker_handoffs` 是执行范围。一个章节组可以包含一个章节的多个 Markdown/HTML 单元；
一个 worker handoff 可以包含多个相邻的短章节组，但不能因此改变源文件、TOC 或输出文件
的边界。

### 装箱规则

运行时按 `chapter_groups` 的 TOC 顺序从前往后装箱，默认受以下限制约束：

| 设置 | 作用 |
| --- | --- |
| `pack_adjacent_chapters` | 是否允许相邻顶层章节组进入同一 worker，默认 `true` |
| `max_chapters_per_worker` | 一个 worker 最多容纳的章节组数量，默认 `3` |
| `max_tiny_chapters_per_worker` | 连续 tiny 章节的更高上限，默认 `6`；只在批次全由 tiny 章节组成时生效 |
| `tiny_chapter_max_tokens` | 判定 tiny 章节的单章 token 上限，默认 `2000` |
| `max_files` | 一个 worker 的源文件数量上限，硬上限为 `8` |
| `polish_max_files` | polish 普通章节的文件数量上限，默认 `min(max_files, 4)`，硬上限为 `8`；特殊角色始终独立 worker |
| `max_source_tokens` | 一个 worker 的源 token 预算 |
| `max_packed_source_tokens` | 相邻完整章节合并 worker 的源 token 总预算；默认是 `max_source_tokens` 的两倍 |
| `single_file_max_bytes` | 单个文件超过该值时必须独立成批，默认 `30000` |
| `pack_tiny_special_units` | PDF chapter 模式下允许极短特殊单元彼此共用 worker；默认 `false`，特殊单元仍绝不与普通章节混排 |
| `max_concurrency` | 独立 hand-off 的并发提示上限；默认 `3`，硬上限为 `6`，仍受大文件降速规则约束 |

装箱具有以下硬边界：

1. 一个章节组如果自身需要多个批次，先结束当前短章节装箱，再按章节内部拆出的
   part 文件分别派发；这些 part 不得与其他章节组混合。
2. 一个章节组只要包含超过 `max_source_tokens` 或 `single_file_max_bytes` 的文件，
   即使运行时只生成一个 part，也视为 oversized，不能与相邻章节合并。
3. 普通单章节仍受 `max_source_tokens` 约束；多个相邻且各自未拆分的章节合并时，合计
   token 数可使用 `max_packed_source_tokens`，但文件数、单文件字节数和章节数即将超出
   对应预算时，先提交当前 worker，再从下一个章节组开始。装箱只允许连续相邻章节，不做
   跨章节重排或负载均衡重排。
4. `--resume` 时，已经完成而被跳过的章节组是相邻性屏障；不能把它前后的两个待处理章节
   重新拼成一个 worker。
5. 若当前批次和新增章节都属于 tiny，章节数可放宽到 `max_tiny_chapters_per_worker`；
   新增普通章节、超大章节或拆分章节时不适用该放宽。
6. `index`、`bibliography`、`notes`、`author_notes`、`toc`、`catalog`、`ad`、
   `copyright`、`frontmatter`、`metadata` 和 `cover` 是 isolated batch；PDF chapter
   模式和 polish 都按此隔离，普通 batch 不能与之合并。默认每个特殊单元独立 worker；
   显式启用 `pack_tiny_special_units` 时，只有彼此都低于 `tiny_chapter_max_tokens`
   的特殊单元可以合包，且仍不得混入普通章节。scoped prompt 只对当前 worker 命中的
   角色追加规则，不向其他 worker 广播。

父级 `translate_subagent_manifest.json` 保留完整的 `chapter_groups`、`pending_files`、
`batch_queue` 和审计信息。真正交给 Subagent 的 scoped manifest 只保留当前 worker 的
`assigned_files`、文件统计、上下文哈希和必要章节元数据。单章节 worker 保留兼容字段
`chapter_id`/`chapter_file_count`；合并 worker 使用：

```json
{
  "chapter_ids": ["toc_001", "toc_002"],
  "chapter_count": 2,
  "chapter_file_counts": {"toc_001": 1, "toc_002": 2},
  "assigned_files": ["chapter_1.md", "chapter_2.md", "chapter_3.md"]
}
```

`assigned_files` 是 worker 的唯一执行授权。父级 manifest 中其他文件的存在，不代表当前
Subagent 可以读取、修改或翻译它们。

### 术语上下文格式

worker handoff 生成的 `worker_contexts/` 依据任务范围选择格式：

| 场景 | `selection` | Subagent 的使用方式 |
| --- | --- | --- |
| 普通单章节 | `chapter_sparse_direct_context` | 使用一次 `entries`，作用于该章节的 assigned 文件 |
| 单个大章节的分片 | `chapter_shared_local_direct_context` | 所有分片一致使用 `shared_entries`；只对匹配分片使用 `local_entries` |
| 相邻多章节合并 | `adjacent_chapter_direct_file_contexts` | 从 `files` 映射读取当前文件的条目，不能把条目广播到其他文件 |
| 没有章节分组的普通 Markdown 任务 | `worker_sparse_direct_file_contexts` | 从 `files` 映射读取每个文件的直接条目 |

合并章节时，同一个 Subagent 可以通过同一任务上下文保持措辞和风格连续，但术语作用域仍
按文件隔离。完整领域术语表、实体表和审计快照不是 worker 的日常输入，不得用它们替换
handoff 指定的稀疏上下文。

### 维护时的验证重点

- 调整装箱逻辑时，同时覆盖“短章合并”“预算溢出封箱”“大章内部拆分”“resume 跳过章节
  作为屏障”和“术语不串章”五类测试。
- 不要把多个源文件物理合并后再交给 Subagent；输出仍必须与源文件保持一一对应，才能让
  `translate-validate --file` 和断点恢复按单元工作。
- 如果新增 worker context schema，必须更新 `AGENTS.md` 的读取规则、此处的 schema 表和
  `tests/workflow_optimizations_test.py` 的合同测试。

TeX 使用独立的 `tex_units/` 和 `translated_tex_units/` 文件。`source/` 恢复时要求旁置身份记录、输入身份/内容指纹及完整源树 SHA-256 匹配；旧的无记录快照仅在本地输入可用且树摘要相同的情况下接受，其他情况失败并保留旧快照。校验时本地程序检查每个单元都存在，再从这些单元重建 `project/` 并编译，因此不会把初始原文工程误判为“已经翻完”。TeX manifest schema 2 在编译成功后记录 `validated_units` 和各单元的 `validated_target_sha256`。`--resume` 只有在源指纹、布局指纹、源/目标语言、主文件、`unit_chars`、单元源哈希及目标文件哈希都与上次验证一致时才保留检查点；编译期间目标文件发生变化也不会被标记为已验证。旧 manifest 缺少目标哈希时保守地清空已验证检查点，需重新交给 Subagent 并运行 `translate-arxiv-validate`。项目编译使用 `latexmk -norc`，防止从不可信的项目目录加载 `.latexmkrc` 等 Perl 配置；主文件以绝对路径参数传入，避免以连字符开头的文件名被识别为选项。`-no-shell-escape` 仍单独控制 XeLaTeX 的 shell escape 功能。TeX 流程中的 XeLaTeX 只用于 `translate-arxiv-validate` 的项目编译门禁，不代表 EPUB 公式也会走 XeLaTeX。

## 元数据识别与补全 handoff

PDF/HTML EPUB 的书目元数据补全使用独立 `metadata_enrichment` 目录和 evidence-bound decision，不与原有翻译元数据 worker 混为一谈。运行 `metadata-prepare` 后，只把生成的 `metadata_subagent_prompt.md`、manifest 与 `evidence.json` 交给工作区 Subagent；decision 必须引用 evidence 项的精确 location 和 SHA-256。Subagent 判断 publication applicability、作品身份和底本关系，并只填写 requested fields。metadata worker 占用 `subagent.batching.max_concurrency` 全局额度，不与 extreme wave 重叠，也不得调度其他 worker。身份/适用性不确定时报告 `uncertain`；auto 跳过未核验补全继续，required 阻断等待复核；不以无 ISBN 或文件名作为非出版物证据。

当前决定通过 `metadata-validate` 后才可消费。可选 `metadata-fetch` 只在已有复核身份后查询候选；所有候选必须重新由 Subagent 核验。auto 模式允许字段部分成功，未完成时最终状态须简短提示；required 模式省略 `required_fields` 时按 `fields` 阻断，指定非空子集时只要求子集，disabled 跳过。源证据变化时重新 prepare 和复核，不通过手改哈希恢复。命令、schema 与完整例子见 [`metadata-enrichment.md`](metadata-enrichment.md)。

## EPUB 高保真翻译

```text
html-prepare → Subagent(entity extraction) → html-prepare → Subagent(book_translator) → html-validate → build-html-epub
```

首次执行 `html-prepare` 后，输出目录会包含：

- `compressed_units/*.md`：正文翻译单元，每行对应一个结构单元；
- 对应的 mapping 会记录 EPUB 内解码后的完整 `package_relative_path`，且翻译单元 ID 由完整路径确定；
  相同 basename 的页面因此保持不同 handoff 单元和 TOC 章节归属。
- `metadata_translation_source.json`：书名、目录、简介、版权说明等元数据输入；
- `metadata_translation_prompt.md`：元数据翻译说明。
- 默认还会生成 `entity_subagent_manifest.json` 和 `entity_subagent_prompt.md`，
  用于从整本 EPUB 提取 `translation_entities.json`，以便全书统一人名、专名和术语。
- 配置中的 `translation.glossaries` 可以按书选择零个、一个或多个外部 YAML/JSON
  领域术语表；程序会把只读规范化快照放到
  `output/<title>/translation_glossaries/`，并在翻译 manifest 中锁定 SHA-256。
  跨语言资料应配置在 `translation.reference_glossaries`；它们只作为只读概念参考，
  不参与正式术语优先级，也不能覆盖 `translation.glossaries`。

Subagent 需要：

1. 将每个正文单元写入 `translated_compressed/<同名>.md`；
2. 保持正文行数、HTML 标签、属性、实体和容器不变；源行没有 `<div>` 时不得添加，`<i>` 必须保持原有数量和嵌套关系；
3. 阅读 `metadata_translation_prompt.md`，在输出目录写入 `translated_metadata.json`。

构建时按完整 package path 恢复 XHTML 文件和替换源页面。旧的扁平译文只有在 basename 唯一对应
一个源页面时可兼容；多个页面同名时会在任何源页面被替换前阻断，不能根据顺序或目录猜测。

首次运行 `html-prepare` 后，先执行 manifest 中的实体提取任务，再次运行
`html-prepare`。第二次生成的正文和元数据提示词会同时挂载当前书实体表和所选
外部领域术语表，并生成 `translate-html_subagent_manifest.json`。确实不需要当前
书实体表时，才使用
`html-prepare --skip-entities`；外部领域术语表仍会继续生效。
确认实体表当前并重新运行 `html-prepare` 后，按父级 manifest 的 `dispatch_plan` 顺序派发；
完成当前波后再开始下一波。metadata 占用同一波的并发名额；该计划只是本地操作提示，不会启动
模型或强制 IDE 信号量。每个 handoff 仍只处理其 `assigned_files`。

写完单个文件后，可以立即运行：

```text
html-validate --file <同名文件>.md
```

正文 worker 只对 `assigned_files` 中的单元（包括 `.partN.md`）运行 `html-validate --file <同名文件>.md`；
单文件模式不检查元数据和全书完整性。主代理等全部正文单元/分片和 `translated_metadata.json` 完成后，
运行不带 `--file` 的全量校验，再打包。

元数据规则：书名、目录、简介和版权说明可以翻译；作者名和出版社必须原样复制。`html-validate` 会检查元数据结构、目录顺序、链接锚点以及作者/出版社是否被修改。校验不通过时，`build-html-epub` 默认拒绝打包。
打包阶段如果已有 NCX 或 nav 导航文档更新失败，也会默认拒绝生成 EPUB，并把导航文件、错误和阻断状态写入
`translation_report.json`；仅在人工检查后，才可显式使用
`build-html-epub --allow-navigation-warnings` 放行。EPUB 只提供其中一种导航格式时，另一种记录为
`not_found` 属于正常情况。最终构建测试还会通过 PyMuPDF 打开成品并检查页数、文本版心位置和像素稳定性。

### HTML handoff 的 freshness 和构建报告

实体表使用独立的已完成快照。`extract-entities` 每次准备都与最近一次成功校验的快照比较，
不会因重跑准备而推进基线。每个交接包含确定性的源快照身份、当前源文件哈希和待复核单元；
重复准备保持相同身份。只改变换行或普通段落空白时可复用已完成实体表。正文内容变化只把新增、
修改或移除的单元列为增量复核，并为修改单元提供长度受限的相邻摘录。Subagent 必须保留模板中
已有条目；如果复核后没有新实体，保持所有实体数组不变也是有效结果。输出须复制模板中的
`metadata.extraction_snapshot_id`，只有 `extract-entities-validate` 确认输出、准备快照和当前源
一致后才推进已完成快照。准备命令本身不能认证旧输出。旧格式实体表只有在已有成功校验报告的
输出哈希及源清单仍能证明时才标记为 `legacy_reuse`；其余情况以现有条目作为 bootstrap 提案，
不要求为样式而改写条目。PDF/EPUB 的准备、就绪、翻译校验和诊断共用同一当前性服务。

实体准备按 `subagent.batching.entity_max_files`（默认 16）与 `entity_max_tokens`（默认 48000）
对待复核文件和相邻摘录计费。超预算的单文件独占一片。仅产生一批时仍使用单份交接。
有多批时执行 `dispatch-plan --task extract-entities --json`。每个工作区 Subagent 只读取
`entity_worker_handoffs/<摘要>/` 下的提示、模板、清单及其授权的源文件和摘录，写本片 `proposal.json`。
保持 `metadata.source_files` 与 `metadata.assignment_sha256`，完整复核后设置 `extraction_complete`。
重新准备只派发缺失、过期或无效的提案。所有分片完成后执行 `extract-entities-aggregate`，
另开工作区 Reviewer 读取 `entity_aggregate_prompt.md` 和 `entity_aggregate_manifest.json`。
汇总所有提案、已有条目与移除项，复制 `aggregate_sha256` 到最终表的 `metadata.aggregate_sha256`。
在 `extract-entities-validate` 前更改任何提案，都须重新准备并复核汇总。

作品和概念同形时保留两项原拼写，分别用 `works[].match_context = "work"`、
`terms[].match_context = "concept"` 及非空 `disambiguation` 说明适用语境。两项同跨度命中时
一起交给正文或元数据 worker，先据语境选义。斜体不能单独定性。同语境冲突和别名冲突仍阻断。
受控索引无法判定适用语境时回退普通翻译。

经验证的脚注迁移可按窄条件机械复用：规范化版本链必须有效，OCR 源哈希/证据/结构身份不变，
同步记录必须逐操作成功且精确重建当前 polish 源，备份需与实体基线源哈希一致，脚注定义内容
在移动前后保持完全相同。缺少任一证明时仅复核受影响单元。正文 HTML 校验同样锁定源单元集合、
源哈希和准备阶段的 `input.epub` 快照。

第二套 OCR 的配置在配置加载阶段校验：`ocr.secondary.enabled: true` 时必须有
`ocr.secondary.backend`。关闭第二套 OCR 时，正常页面跳过 `ocr-correct`；若异常报告列出疑似
OCR 解说页，则仅对这些页面执行 `ocr-correct` 和 `ocr-correct-validate`。

PDF 不再有页面来源配置；所有新运行都使用视觉 OCR。`pdf_text_probe` 只把
`classification`/`detected_recommendation` 写入报告供审计，`recommendation` 始终是
`ocr_required`。probe schema 为 3，旧 schema 不会被复用。配置中残留 `pdf_text` 字段时，
配置加载和 `doctor` 会明确报错。旧版本生成的 `source_kind: native_text` sidecar 和
`use_text_layer` probe 只用于读取/恢复旧输出，新运行不再产生它们。

`translation_report.json` 会保留导航更新结果和打包阻断状态。导航格式缺失和导航更新异常
必须区分处理：前者在仅有 EPUB 2 或 EPUB 3 导航时属于正常记录，后者必须先人工检查再决定
是否使用 `--allow-navigation-warnings`。放行 warning 不会替代 `html-validate` 或
`epubcheck` 门禁。

HTML validation ledger 使用 schema 3；仅当无版本号的旧 translate-html ledger 通过有效性检查，
且源、目标与逐单元上下文均保持当前时，才可继续复用。安全检查不会因兼容复用而跳过。
完整校验报告按文件写入 `resume_contexts`，ledger 每条记录的 `resume_context` 记录校验时的源/目标
语言和单元术语、TOC 上下文；仅当缺少单元上下文时才回退全局上下文。恢复比较校验收据绑定的上下文，
不只比较最近准备 manifest。因上下文变化拒绝的旧版无绑定检查点，其 fingerprint 会留在父级 manifest
的 `html_invalidated_checkpoints` 中，防止重复 prepare 把陈旧收据重新认作完成；当前校验通过后清除该记录。
EPUBCheck 是外部 Java 工具，需安装官方 W3C EPUBCheck 发布版本，并通过 PATH 或
`html_translation.epubcheck_path` 提供可执行文件；warn 模式缺工具只记录跳过，不是校验成功，
strict 模式缺工具会失败。

项目测试还会构造一个固定 EPUB，经过真实的最终打包路径后交给 PyMuPDF 渲染，比较页数、
文本版心和像素签名，并验证重复渲染稳定。这是本地阅读器引擎级别的回归，不等同于所有
商业阅读器和硬件设备的兼容性认证。

### PDF 源类型分支

`ocr-pages` 先写 `pdf_text_probe.json`，然后始终进入视觉 OCR：

```text
ocr-pages
  → pdf_text_probe.json（只做分类审计；recommendation 始终为 ocr_required）
  → pages/*.md + OCR layout sidecars
```

即使 PDF 分类为 `native_text`，`detected_recommendation` 也只是审计信息；新运行不使用
原生文本输入。可搜索但实际内容来自整页图像的 PDF、隐藏 OCR 层和混合稿同样走视觉 OCR；
不能仅凭复制文字或目录中已有 Markdown 判断。

旧版本的原生运行会留下 `backend: native_text`、`source_kind: native_text`、
`coordinate_system: page_points` 的 sidecar，其中包含 `page_box`、`layout_mode`、
`reading_order`、`body_font_size` 和有序 `blocks[]`。这些文件只用于旧输出恢复；新运行绝不
生成它们。这里的坐标是 PDF page points，不能使用视觉 OCR 的 `0..1000` 坐标解释。

旧原生运行不运行视觉 OCR、`ocr-correct`、`ocr-correct-validate` 或
`ocr_consensus.json`。即使 `ocr.secondary.enabled: true` 残留在配置中，旧原生脚注仍走
native layout；候选报告中的 `ocr_evidence_mode: single_ocr` 只是下游兼容字段，不代表
调用了 OCR 或可以读取旧的双 OCR 检查点。

恢复时若旧 `pages/ocr_progress.json` 标记 `native_text`，而同目录新式 `pdf_text_probe.json`
又与之矛盾，不要仅凭 probe 或进度文件决定重跑 OCR。核对 PDF 哈希、运行时间/标识及逐页
sidecar 的 `source_kind`/`backend` 是否属于同一运行；元数据无法互相印证时先人工核对恢复来源。
确认完整旧原生运行后继续只读恢复，不重新 OCR。

## PDF 结构精修

```text
ocr-pages
→（双 OCR 或单 OCR 有必审页时执行 ocr-correct → ocr-correct-validate）
├─ refine-prepare → 按需复核目录和决定 → refine-validate --json
└─ illustration-prepare（只读 pages/ 与 sidecar，不等待 toc_tree.json）
     →（pending_review：Subagent 写 illustration_decisions.json）
     → illustration-validate → illustration-apply
→ refine-local（同时校验 TOC structure receipt 与 illustration binding receipt）
→ footnote-prepare（可在 refine-local 前用 --scan-only 预扫描候选）
→（有分片时按波复核 → footnote-merge）
→ footnote-validate → footnote-apply
→ polish → polish-validate
```

结构阶段的本地命令通常是：

```text
uv run pdf2epub -c config.yaml refine-prepare
# 待复核时，工作区 Subagent 按提示写入 toc_tree.json 和 toc_structure_decisions.json
uv run pdf2epub -c config.yaml refine-validate --json
# 可与上一条并行：
uv run pdf2epub -c config.yaml illustration-prepare
# 如果 manifest 为 pending_review：工作区 Subagent 写 illustration_decisions.json
uv run pdf2epub -c config.yaml illustration-validate
uv run pdf2epub -c config.yaml illustration-apply
uv run pdf2epub -c config.yaml refine-local --resume
uv run pdf2epub -c config.yaml footnote-prepare
# 以下两条仅在 worker_handoffs 非空时执行，按计划完成工作区复核后再合并
uv run pdf2epub -c config.yaml dispatch-plan --task footnote --json
uv run pdf2epub -c config.yaml footnote-merge
uv run pdf2epub -c config.yaml footnote-validate
uv run pdf2epub -c config.yaml footnote-apply
```

单、双 OCR 的 `footnote_marker_findings` 记录疑似退化上标和未配对定义。只有缺口时仅提示，
不自动补字。旧双 OCR 共识缺少此检查时，已有两套完整页面和侧车可用 `ocr-consensus-rebuild`
离线重算。按新清单完成 OCR 复核并校验后，重新准备目录和插图。

`toc_review_recovery.json`、`illustration_review_recovery.json` 分别报告变化页和原因。
对应 manifest 的 `review_recovery.status` 为 `reused` 时免去该阶段重复派发。
旧成功记录缺少依赖快照、决定变化、视觉证据缺失或相关范围变动时，按 `pending_review` 处理。
插图窗口包含候选页和相邻页。目录检查行数、标题与已检查范围、候选、版面和视觉证据。
两类决定各自整组复用，不能手动改写哈希。`refine-validate --json` 不改文件，
返回 `stages`、`error_count` 和完整 `errors`，尽可能定位字段、节点、候选和页行。
失败返回非零，下游未执行的检查显示 `skipped`。插图正式校验与应用以及 `refine-local` 仍须执行。

脚注分片按 `footnotes.review_batching.max_images`（默认 32）、`max_bytes` 和 `max_tokens` 装箱。
后两项默认取通用 `single_file_max_bytes` 和 `max_source_tokens`，按复核清单估算。跨页续注
不可拆，单组超限时独占一波。各片只写 `footnote_worker_handoffs/<worker-id>/decisions.json`，
复制 `assignment_sha256`，邻页只读。集中尾注歧义仍由独立决定文件处理。下文涉及总文件的
区域、续注和结果审计字段均由 `footnote-merge` 从各片汇集。失败时保留上次总文件，重新准备后
只派发未完成片。合并不替代 `footnote-validate` 和 `footnote-apply`。正式校验在结构证据完整时
用归一化预演结果检查跨文件引用，`boundary_preflight` 列出文件、键、序号和目标。
`footnote-review-summary --json` 的 `region_reason_replay` 按原因组合列出已确认脚注、
若自动接收会误收的正文和未决数，仅供评估。

索引粘连仅在启用语义复核的 polish 阶段可申请拆分。按已分配的
`polish_footnote_reviews/<stem>.json` 合同填写版本、文件和源、目标、上下文哈希，
并写 `status: clear`、`reviewed_all: true`、`issues: []`。原文第 2 行为
`Alpha 10 Beta 20` 时可写 `"reviewed_index_splits": [{"source_line":2,"split_offsets":[9],"reason":"两个独立词条"}]`。
行号从 1 起，偏移从 0 起，按原行 Unicode 码点指向后续条目首字符。只允许断行，保留文字、
缩进、页码、顺序和交叉引用。关闭复核后不能沿用拆分许可。参考文献仅在同一条目内有明确范围
证据时允许将跨行页码合行，不接受端点变化或跨条目拼接。

`refine-prepare` 与 `illustration-prepare` 是两条并行轨道：两者都只读 `pages/` 和版面
sidecar，`illustration-prepare` 不以 `toc_tree.json` 为前提（存在 TOC 时只启用封面确定性
快速通道，缺少 TOC 时所有候选都进入 Subagent）。`refine-local` 是合流点，会同时校验当前
TOC structure receipt 和 illustration binding receipt；`check-ready --stage structure`
可只检查两轨共同依赖的 OCR/纠错门禁。
`footnote-prepare --scan-only` 只提前做版面候选扫描并写 `footnote_candidates.json`，
不写决定或归一化源稿；正式 `footnote-prepare` 必须在 `refine-local` 后完成 unit scope
绑定，因为脚注归并范围取自实际生成的 `tree_progress.json` 单元，而不是抽象的顶层 TOC。

`refine-prepare` 同时生成 schema 2 的 `toc_heading_candidates.json` 和
`toc_structure_review_manifest.json`。前者按源哈希记录每页行数、候选清单及有限的版面事实；后者
固定 OCR/页面证据模式，并列出允许读取的 PDF 页或页图。候选行带 `atx_level` 时表示源 Markdown
本身标出了 ATX 标题，Reviewer 必须解释这一证据；`## I` 这类纯数字标题同时是独立数字候选，不能
因为“只是数字”就按正文放行。Subagent 为每个候选在
`toc_structure_decisions.json` 中作唯一处置，为所有源页写 `page_coverage`（
`reviewed: true` 和 `visual`/`page_text` 证据），并输出 schema 2 的 `toc_tree.json`。
每个 TOC 节点需要唯一 `node_id`、明确的 `visible`/`container_only` 绑定；可见节点必须对应
已接受的候选及其确切页/行，容器节点必须给出审阅理由。新增候选只能引用 allowlist 中精确的
页、行和原文摘录。已接受节点页码范围内的 ATX 标题候选必须成为 `toc_node`，或以非空 `reason`
说明为何不进入阅读目录。`unresolved`、候选漏审、未解释的 ATX 标题、任一页未覆盖或证据变更都会使
`refine-local` 失败；此时重新准备并完成整套审阅，不能复用旧树和旧决定。

OCR 完成不是“有几个 `page_*.md` 文件”就算通过。`ocr_progress.json` 会记录源 PDF
哈希、真实物理页数、已处理页、失败页、缺失页和空结果页；失败、缺页或未确认的空结果
会使 `ocr-pages` 返回非零，并阻断 `refine-prepare`、`refine-local` 和后续 readiness
检查。网络/服务失败可直接使用 `ocr-pages --resume` 重试；如果某页虽然已标记完成但
需要重新识别，可使用 `ocr-pages --resume --retry-pages 12,15`。确认某页确实是物理空白页
后，才可使用 `--allow-empty-pages` 显式放行，并保留该决定在 checkpoint 中。修复 OCR
后运行 `refine-local --resume`，页面指纹变化会使下游 polish/翻译 checkpoint 重新进入
待处理状态。

在 `refine-local` 之前运行 `illustration-prepare`。本地程序只用 layout sidecar、图片引用和
页面文字量筛选疑似整页彩页/插页，并只为候选页及其前后页生成审阅图；它不会自行断定普通图表
是整页插页。工作区 Subagent 只写 `illustration_decisions.json`，把候选页区分为
`full_page_insert`、`ordinary_illustration`、`blank_scan` 或 `body`。随后运行
`illustration-validate` 和 `illustration-apply`，生成带源页哈希及候选报告哈希的
`illustration_bindings.json`。`PageMerger` 只对其中的 `full_page_insert` 页面尝试把“前页未完句 →
整页插页 → 后页续句”恢复成一个连续段落，并把图片保留在恢复后的段落之后；普通插图和证据不足的
页面不会改变物理顺序。候选报告存在但未完成 apply 时，`refine-local` 会阻断，避免漏掉这道结构判断。

如果 `candidate_pages` 为空，manifest 状态为 `no_review_required`，不需要启动 Subagent
或创建 `illustration_decisions.json`。对于当前 TOC 明确标记为 `COVER`（或等价的
`cover` 类型）、且第 1 页同时满足全页视觉块、几乎没有可见文字和图像证据一致的窄场景，
manifest 状态为 `auto_resolved`，本地会生成带候选报告哈希的
`illustration_decisions.json`，无需启动 Subagent；这条规则不会自动处理普通插图或混合候选页。
两种无需 Subagent 的路径仍应运行 `illustration-validate` 和
`illustration-apply`；两者会验证当前候选报告并生成空的 `illustration_bindings.json`，
或生成已验证的封面绑定，使后续 `refine-local` 能明确消费检查点。零候选路径不能用来绕过
存在候选时的哈希和决定校验。

插图候选报告会记录 `ocr_evidence_mode`。`single_ocr` 只依据主 OCR；`two_ocr` 必须有当前
`ocr_consensus.json`，并比较主/次 OCR 是否都发现视觉候选。只有一套发现候选、候选标签或
几何证据不一致时，候选页才会带上差异原因交给 Subagent；本地程序不会把次 OCR 直接覆盖到
主 OCR Markdown。

双 OCR 开启时，`ocr-correct` 仅处理共识要求复核的页。单 OCR 也会扫描 OCR 页面是否包含
疑似模型解说（例如声称页面太淡而无法转录）；报告 `ocr_anomaly_report.json` 保存页哈希和原因。
有异常时，`ocr-correct` 只交接这些页，未标记页按未复核直通副本纳入完整校验。Subagent 必须
以页图为准恢复实际印刷内容，混合页保留可辨识正文；不确定输出不能通过。异常决策须绑定源稿、
目标稿和页图哈希。该启发式只发出复核信号，不自动删除或补写内容，且可能漏报或误报。

空白页召回只用于至少 80 词或 400 个非空白字符的长 OCR 页稿：正文区域中灰度值小于 200 的像素比例不高于 0.0005，才进入图像支持的复核；
全页墨迹比例至少 0.005 或页边墨迹比例至少 0.0001 时只记 advisory。相同文本重复页只记 advisory，缺少当前 PDF 页图时不作空白页判断。
此规则没有通用语言检测，也不自动清空页面。复核图像清单可以稀疏，并绑定当前 PDF、图像字节哈希；完整且当前的整页图可作为稀疏页请求的超集复用。
相同 PDF 下仅 OCR 文本变化时只重算变化页的异常判断；源 PDF 哈希改变则所有旧页图都不再当前。

本地程序按当前复核任务渲染所需页图，并生成 `ocr-correct_worker_handoffs/`；manifest 可只列
稀疏复核页，已绑定同一 PDF 且当前的完整整页图集合可作为超集复用。工作区 Subagent 只能处理
自己 manifest 的 `assigned_files`，对照同名页图修正有直接视觉证据的识别错误，结果写入
`ocr_corrected_pages/`，并为每页写入 `ocr_correction_reviews/page_NNN.json`。随后运行
`ocr-correct-validate` 会检查 UTF-8、输出完整性、逐页审阅记录、结构和哈希，并将通过结果
暂存到 `ocr_corrected_pages/validated/`。普通纠错仍保留结构非丢失要求；异常页允许经完整视觉
复核重建文本，但仍拒绝不确定输出或残留模型解说。原始 `pages/` 永不覆盖。异常纠错缺失、过期
或未通过校验时，`refine-prepare`、`refine-local` 和后续 polish/构建会阻断。无异常的单 OCR
运行直接使用主 OCR 的 `pages/`，不生成纠错检查点；旧原生文字运行同样不适用该阶段。

可选的双 OCR 配置可以在 `ocr-pages` 阶段启用一个不同于主 OCR 的已注册后端；同一个开关
同时决定 OCR 纠错、脚注候选和整页插图候选使用单 OCR 还是双 OCR 证据：

```yaml
ocr:
  backend: chandra
  secondary:
    enabled: true
    backend: deepseek
    performance:
      max_estimated_seconds: 3600

ocr_correction:
  review_dpi: 150
```

此外，`ocr-pages` 会在主 OCR worker 启动前写入 `ocr_secondary_preflight.json`，按页数、worker
数和配置的保守页速估算次 OCR 总耗时。超过 `max_estimated_seconds` 时先暂停，只有用户明确
使用 `ocr-pages --allow-slow-secondary` 才继续。需要退回单 OCR 时，必须明确关闭
`ocr.secondary.enabled` 后重新运行；旧的双 OCR 共识不得复用，也不会自动降级。

启用双 OCR 后，`ocr-pages` 会把主 OCR 和次 OCR 的结果按页做规范化比较，忽略纯粹的
Markdown 外层标记差异。行数、全局数字序列和脚注垂直范围差异只写入诊断/版面证据；实质字符差异、
空结果和共同漏检哨兵仍会进入复核。报告写入 `ocr_consensus.json`；
没有实质差异的页面直接自动接受，只有 `action: visual_review` 的页面才进入
`ocr-correct_worker_handoffs/`。双 OCR 只是筛查，不把任一 OCR 结果当作绝对真值；两个引擎
共同犯错由两层机制补充拦截：默认每 20 页抽查一页，并把内部文本密度显著低于相邻页的页面
标记为风险页。这些信号只扩大视觉复核范围，不自动修改文本；它们仍不能证明两个 OCR 没有
共同犯错。`ocr.secondary.enabled: false` 时不运行第二套 OCR；正常页直接进入结构整理，异常报告
列出的解说页必须先交给视觉 Subagent 复核。

次 OCR 提供与主 OCR 形状兼容的 layout sidecar；脚注候选存在性或 layout 证据不一致会进入
脚注 Subagent，不能仅凭次 OCR 文本或启发式标签自动改变页面结构。两套 OCR 一致仍只是通过
筛查，不是正确性证明。已有两套 OCR 产物而只需重算规则时，
可运行 `uv run pdf2epub -c config.yaml ocr-consensus-rebuild`；该命令离线复用文本和 sidecar，
不重新调用任何 OCR 后端。若使用 `ocr-pages --resume` 续跑，已落盘且后端与结构有效的 `ocr_secondary/page_*.md` 与 `.ocr.json` sidecar 也会直接复用，避免重算已完成的次 OCR 页面。

### 已有双 OCR 产物的恢复路径

这是修改共识规则后的标准续跑方式：

1. 确认 `pages/ocr_progress.json` 的源 PDF 哈希、页数和主 backend 当前，且
   `ocr_secondary/` 中每个 `page_NNN.md` 与 `page_NNN.ocr.json` 都存在。配置必须仍为
   `ocr.secondary.enabled: true`，并指定 `secondary.backend`。
2. 运行 `ocr-consensus-rebuild`。维护者检查 `ocr_consensus.json` 的
   `schema_version: 4`、`complete: true`、`failed_pages: []`，再按 record 的 `action` 读取
   `auto_accept`/`visual_review` 数量。`comparison.diagnostics` 中的行数/数字差异和
   `layout_review` 不是自动 OCR 纠错页；只有正文 `action: visual_review` 才进入下一步。
3. 运行 `ocr-correct` 生成页图、`ocr-correct_subagent_prompt.md`、总 manifest 和
   `ocr-correct_worker_handoffs/`。Subagent 只能读取自己 scoped manifest 的 `assigned_files`，
   对照同名审阅图，把结果写入 `ocr_corrected_pages/page_NNN.md` 和
   `ocr_correction_reviews/page_NNN.json`；不能改 `pages/` 或把次 OCR Markdown 当作正文答案。
4. 运行 `ocr-correct-validate`。它通过后才把 `ocr_corrected_pages/validated/` 作为视觉 PDF
   的结构阶段输入；失败时只用原命令 `--resume` 重派 pending/invalid 页。
5. 继续 `refine-prepare` → 目录 Subagent 写 `toc_tree.json` → `illustration-*` →
   `refine-local --resume`。没有 `toc_tree.json` 或 `tree_progress.json` 时不要运行
   `footnote-prepare`，因为脚注归并作用域尚未确定。

`ocr-consensus-rebuild` 的输出只替换共识检查点，不会生成 `ocr_corrected_pages/`；它不能被
当作已经完成视觉纠错的证明。

重复的 `ocr-correct --file PAGE.md` 会累积选择，源页变更后重传该文件会按当前完整 OCR 页清单重新确认。无 `--file` 的
`ocr-correct --resume` 恢复原请求。单文件 validate 只写该页检查点，全量 `ocr-correct-validate` 才生成允许 refine 使用
`ocr_corrected_pages/validated/` 的整书收据。合同绑定 PDF 哈希、数字排序的完整 raw-page inventory 与逐页 Markdown/sidecar
哈希。handoff 中非空 `manual_review_files` 或 `manual_review_selection_sha256` 即构成合同依赖，即使 receipt 缺失或合同损坏
也阻止 raw fallback。恢复时从 handoff/receipt 保留可恢复的安全页名并合并新选择，仅剩 selection hash 时，必须显式重选所有目标页。
重复选择幂等，视觉复核记录绑定当前 source、target 和 image 哈希。
脚注和整页插图阶段还会检查证据模式与 sidecar 哈希：单 OCR 模式忽略遗留的
`ocr_consensus.json`；双 OCR 模式若共识报告、主/次 sidecar 或配置已变化，会阻断旧的
候选决定，必须重新准备。

翻译模式在 polish 之后先构建并检查原语言 EPUB，再继续翻译：

```text
build-epub（原语言正式书名 EPUB）→ 检查目录/段落/脚注/插图排版
→ extract-entities → extract-entities-validate → translate-toc → translate-toc-validate
  → translate（worker_handoffs/）→ translate-validate → build-epub --only-translated
```

原稿 EPUB 和翻译都使用当前通过 `polish-validate` 的 `polished_markdown/validated/`；翻译不从 EPUB 提取。
检查发现源稿问题时，按原有 Subagent 流程修复，重新 polish-validate 并重建原稿，再准备或恢复翻译；
按当前哈希和校验结果重处理失效项。翻译校验通过后默认只构建译文 EPUB。
`scripts/build_all_epubs.sh` 是可选的翻译验收后两版本重建工具，不是默认流程最后一步。

纯转换模式使用 `pipeline: epub_conversion`（兼容 `mode: ocr_to_epub`），跳过所有
翻译专属步骤：

```text
check-ready --stage package → build-epub
```

它不要求语言配置，不生成实体表或翻译 TOC，但仍必须完成 polish 和
`polish-validate`。转换配置最小形式是：

```yaml
title: "Your Book Title"
input_pdf: "input/your_book.pdf"
pipeline: epub_conversion
```

`build-epub` 默认只生成原语言版；`--translated` 生成原语言和译文两版，
`--only-translated` 只生成译文版。`status` 的 package 阶段按 pipeline 目标逐项核对 receipt：
翻译要求译文版，转换要求原语言版。receiptless 历史 EPUB 保留兼容通过并标为 legacy，
不会按文件名推断语言。

`refine-prepare` 会在 `output/<title>/` 生成 `refine_subagent_prompt.md` 和 `refine_subagent_manifest.json`。视觉 OCR PDF 中，Subagent 阅读经过校验的 `ocr_corrected_pages/validated/page_*.md`；旧原生文字运行仍读取 `pages/page_*.md`。它只负责写入 `toc_tree.json`。随后 `refine-local`：

- 校验页码范围、层级、父子包含关系和兄弟节点重叠；
- 用本地 tokenizer 估算单元大小；
- 用 `PageMerger` 合并页面并生成 `ocr_markdown/`；
- 结构 review schema 2 逐项决定独立数字和 ATX 标题候选的语义；每个可见标题须显式绑定起始行和
  exclusive 结束行，布局侧车补充的标题须显式声明插入证据和局部 absence-check range；已接受节点
  范围内未建模的 ATX 标题必须带非空 `reason`。同一节点内只要有一个独立数字被接受为 TOC 节点，
  夹在已接受数字标题之间的纯文本数字若仍判为 `body_text`，也必须写 `reason`，避免 OCR 只把
  部分罗马数字标成标题时静默丢节。同一父节点下的兄弟必须使用同一逻辑 level；程序不会因数字值、
  `atx_level` 或页边位置自动定级/删行；页码投影按源页原始行号消费，当前决策哈希进入 refine progress；
- 每个源范围只编辑一次并返回源行、标题位置和章节边界映射；多行标题去除每行 ATX 标记后物化一次，
  保留 inline markup、脚注引用、作者 ID 和后续正文。页眉/页脚清理保护当前审阅的标题；漏掉的布局
  标题只能由 reviewer 显式插入，程序不再模糊查找或自动恢复；
- 从当前 `pages/` 生成 `pagination_map.json`；对于 TOC 标题末尾的阿拉伯数字，只有在
  节点物理起始页同时出现相同印刷页码和去掉该数字后的正文标题时才自动清洗。原始/规范化
  哈希、修改项、保留候选和证据写入 `toc_title_normalization.json`，证据不足不会改写标题；
- 处理页内章节边界：`toc_tree.json` 中的 `boundary_info.start_line` 使用对应
  `page_XXX.md` 的 1-based 行号，`end_line` 是不包含该行的结束位置。若新章节从
  下一页的中部开始，上一章节会自动拥有该页标题之前的前缀；若可见父章节标题和首个
  子章节同页，父标题/导语会保留在首个子章节单元中，不会被前一章节吞并或丢失；
- `refine.unit_granularity` 控制逻辑单元粒度：默认 `leaf` 为每个 TOC 叶子生成独立单元；
  `top_level` 或正整数 N 在指定树深度合并单元。子标题仍保留在 TOC 中，由 ownership
  projection 绑定到父单元的 part 并生成多级导航锚点，适合“章末尾注与正文同属一章”的书；
- 对超过 15,000 tokens 的 Notes、Bibliography 和 Index 单元按完整条目/段落
  自动生成 `chapter_N.partM.md` 分片，默认目标为 12,000 tokens；
- 不创建 LLM client、不发送 PDF、不消耗 API 配额。

`toc_tree.json` 顶层允许可选的 `footnote_mode`（`footnotes` / `endnotes_only` / `auto`），
它与 `chapters` 的页码范围、层级和边界校验相互独立。`validate_toc_tree_data()` 会拒绝
`disabled` 或其他非法值。Subagent 应按全书证据给出 `footnotes` 或 `endnotes_only`，不要
用 `auto` 代替判断；旧 TOC 没有该字段时仍可通过校验，并按安全默认 `footnotes` 处理。

结构 Subagent 必须区分“换页”和“页内换章”：不能因为章节标题出现在某页中部，
就把上一章节的 `end_page` 提前到上一页。若父章节与首个子章节共享起始页，首个子节点必须
提供 `boundary_info.start_line`。可见父标题必须提供更早的起始行。仅当版面证据与缺失检查均通过时，
父标题可用零宽 `insert` 在直接首子节点 `bind` 的起始行前插入，此时两者的起始行相同。
引号字形在复核、查重和物化时按同一规则比较，保留源文大小写、编号、标记和脚注。没有可见标题的
`container_only` 父节点可省略起始行，也可与首个子节点同一行开始，但不能晚于它。
这样 `polish` 收到的源稿仍保持完整句子和正确章节归属，polish 只负责换行、
段落和块级结构，不会通过删除半句来“修复”错误的章节切分。页面合并器只会在前后均为
普通正文、前页句子明显未结束且后页不是标题、列表、脚注、图片或表格时自动拼接跨页续句；
其他页面边界保留为空段落，交给 polish 复核。

`refine-local` 完成物理切分后会运行边界注脚扫描器，将安全匹配的跨文件 Markdown 脚注引用/定义记录
到 `footnote_boundary_bindings.json`；EPUB 构建时由 `FootnoteManager` 消费。原始 PDF 书签
草稿还会对明显的“大跨度目录/附录包装节点”执行保守的层级解构，Subagent 只需复核
结果。

<a id="pdf-footnote-and-endnote-contract"></a>
## PDF 脚注与尾注合同

EPUB 构建时，页面脚注候选模式与链接作用域分别处理：存在 Notes 单元就启用跨文件链接，即使
`footnote_mode` 为 `footnotes`。构建保留全部 Markdown 定义，优先在同一结构局部 scope 内匹配；
同一 scope 的单一定义可被重复引用共享。跨 scope 回退只针对真正集中的定义，不能借用其他局部
scope 的同号定义。任何 Markdown 脚注引用在 EPUB 中未链接都会阻断构建；图检查 API 仍会报告
未链接引用供审计。
链接验收把构建前每个源文件中识别出的引用 occurrence（源 XHTML、`reference_id`、key、occurrence）
绑定到明确的定义 XHTML 和 `target_id`，逐项核对最终链接目的地。即使渲染后引用全部消失、图为空，
或链接指向错误定义也会失败。另有保守的 legacy 复核：未链接的数字 `<sup>N</sup>` 位于同一文件的
水平分隔线之前，且分隔线后有编号匹配的 `N.`/`N)` 行时阻断构建并要求结构复核；不自动改写正文。
扫描排除代码/注释和已链接标记，并用启发式排除部分变量上标；不做通用公式解析。
结构父 scope 的跨分支归组逐 key 计算；一个 key 的引用/定义缺口不会把另一个 key 下自含的兄弟分支并入该 scope。

对于所有 PDF，在 `refine-local` 后、`polish` 前运行 `footnote-prepare`。扫描 PDF 使用
OCR layout sidecar；旧原生文字运行在旧版本的 `ocr-pages` 阶段生成带 PDF 坐标、文本块和字体
元数据的 native layout sidecar。两种来源在本地使用不同的候选筛选器，但都按页面内实际顺序
生成稀疏的 `footnote_contexts/`，并共享 Subagent 决策、校验和 `footnote-apply`。视觉 OCR 只
使用弱几何证据：block 的 `bbox[3]` 进入候选底部区域（默认召回下限
`bottom_ratio: 0.50`，相交比例 `bottom_intersection_ratio: 0.08`）。这两个值只是候选短名单的
召回地板，不能单独把 block 判为脚注；页面自身的内容尾部、正文流相对分离和独立的脚注语义证据
才允许本地接受。文本以短数字和分隔符开头时才形成数字候选，`Footnote` 标签不能单独绕过几何条件。
页眉、页脚、纯页码和引用标签会被排除。随后本地按页面内 block 分布、垂直间距、左右对齐、连续数字
和未编号邻块推断页面级脚注区域：证据不足、边界不清、续文、正文/脚注重叠、OCR 证据冲突、正文流
延伸到页尾和几何漏检都会形成区域级视觉审计任务。
`copyright`、`metadata`、`frontmatter`、`cover`、`author_notes` 等已由 TOC 标注的前置或附属单元，
会先按边界从脚注候选中排除；共享页面缺少可靠边界时采用整块保守排除。普通正文中紧跟句末/冒号的
编号列表若仍有明显页底余量，也会从视觉队列中排除，但真正贴近物理页尾的数字区仍保留原有复核路径。
连续数字开头块（例如 `18, 19, 20, 21`）默认会向上回溯相邻的同一区域；如果数字块中已经出现
明确的 `Footnote` 标签，则普通 `Text` 块默认不会再被机械回溯，只有同样带脚注标签的相邻块才可进入
该区域；但为覆盖“正文 → 上一脚注续文 → 新脚注”的跨页布局而保留的普通 `Text` 回溯块，若没有跨页证据
或只有低置信度且数字区已有 `Footnote` 标签，只写入 `suppressed_continuation_candidates` 作为上下文，
不触发视觉审核；明确标注的无编号脚注、中/高置信度连续性和真正的边界冲突仍会审核。明确标注的区域首块也不会仅因上方相邻正文而触发边界审核。回溯区间、`audit_candidates`
和 `footnote_visual_audit_manifest.json` 会交给 Antigravity 视觉 Subagent。准备阶段尽量附带
区域裁剪图，不能裁剪时附整页图。这个筛选器只把清晰区域留在本地，把异常压缩成区域任务。
`footnote_candidates.json` 同时记录跨页续文的置信度和分项证据（上一页最后一个物理脚注、当前页候选前的最近
正文块、bbox/字号/字体对齐、块间距以及句首句末连续性）。本地会在“延续上一页脚注”和“当前页正文”两个
假设之间做保守的词汇连续性比较；正文块中保留的 `<sup>…</sup>` 引用是强正文信号。只有普通 `Text` 块的
正文假设明显胜出时才写入 `suppressed_continuation_candidates` 作为上下文，不自动移动；脚注假设胜出或比较
不分明时仍交给视觉 Subagent。 对中置信度回溯候选，若同时有独立的列对齐几何证据和字号/字体匹配，即使当前文本没有明显续接句式也保留为视觉复核候选；该召回只要求人工看页图，不会自动补 key、归类或移动。候选报告另记生命周期 trace，trace 不进入 review packet 或 unit context 哈希。中/高置信度且最后一个物理脚注的文本未明显闭合时，本地可将该块归类为
`footnote_continuation`。最后一个脚注已闭合或证据不足时仍交给视觉 Subagent。上一页编号是否唯一不是判断依据：
单个脚注可能跨页，多个脚注时也只有物理上最后一个脚注有自然
续接位置。视觉审核任务要求
先打开整页 PNG 判断整体边界，再用区域裁剪图放大文字细节，不能只看裁剪图。
若行内上标出现在无编号 `Text` 块，通常仍按正文证据处理，但上一页最后一个脚注以断词连字符结束、当前文本从该词
剩余部分开始、块与脚注列左右边缘和宽度对齐，且字号/字体或共享词汇独立支持脚注假设时，保留为无 key 的低置信度精确
复核候选。该信号只召回视觉任务，不会自动赋予 `footnote_continuation`。正文更相似、列不齐、上页脚注闭合、页眉页脚或
引用标签等情况继续排除。

维护者可用 `uv run pdf2epub -c <配置> footnote-review-summary --json` 汇总现有候选报告、视觉区域任务、决定与验证报告的只读统计。该诊断区分实际区域页与包含跨页上下文的 review pages；相邻页是发现跨页脚注的证据，不应据此自动删除窗口。决定分布只是审阅记录，不是 ground truth；命令也不设置生产 `validated` 状态。

另有一个缺失续文审计：当页面最后一个明确标注的物理脚注候选（包括 review-all 模式下的 review 项）以断词连字符结束、下一张实际 PDF
页没有可追溯的续文候选时，报告将前页源注释和后页设为 `continuation_reviews` 任务，附两页图像及
哈希。Subagent 在分配的决定文件的同名字段中逐任务选择
`truncated_source_exception`（图像显示原文确实截断或连字符合法）、
`confirmed_not_a_footnote`（图像显示候选实际是普通正文）或
`recovered_continuation`（后页图像可读到续文，并提供精确文本和原注 key）。普通 block 决定
不会清除此任务；校验要求每个任务列出的页图当前且每个任务都有明确结果。恢复的内容只追加到唯一匹配的
源注释，且仅在断词连字符仍存在时应用；原 `ocr_markdown/` 不被改写。只检查页面物理顺序中的
最后一条带明确脚注标签的候选；PDF 末页只允许确认原文截断、合法连字符或候选不是脚注，并只需查看末页图。未检测到后页候选不等于自动认定文本缺失。

`footnotes.mode: disabled` 是显式覆盖项。如果 TOC 标记 `footnotes`，脚注候选报告、handoff
manifest、校验/应用结果和 CLI 会同时给出机器可读与双语警告，指出本次关闭页脚注的自动提取/链接创建；
既有 Markdown 脚注链接仍可能生成。
若 TOC 标记 `endnotes_only`，警告会指出页脚注处理关闭而 Markdown 集中尾注链接仍可能生成。
`auto` 或没有冲突的配置不产生这些警告；警告不会阻止用户有意关闭处理。
旧原生文字的
页底编号候选不会仅因底部位置自动判为脚注；默认只有同页对应上标引用、小字号双重匹配且区域
与页面相对内容尾部对齐的候选本地接受，其余候选交 Subagent 复核。扫描/OCR PDF 中只有明确标签、
数字开头、页面相对尾部证据和区域没有异常且启用 `auto_accept` 时才会本地接受；明确的无编号续文、连续区间中的
边界冲突、跨页中/高置信度续文或正文/脚注交错区域交给工作区
Subagent；双 OCR 模式下，主/次候选存在性或 layout 证据不同的页面会把主、次两套 sidecar
一起交给 Subagent；正文共识的行粒度差异不会单独禁用脚注本地规则。次 OCR 独有的连续物理
行会聚合成一个 `secondary_only_candidates` 窗口。Subagent 在分配的决定文件中写
`region_audits` 和每个 review block 的决定，分片任务先合并，随后用
`footnote-validate` 校验；兼容恢复仍接受 flat `decisions`。旧原生文字运行不运行视觉 OCR
共识，即使配置残留次 OCR 开关，也只使用原生版面证据。
候选/区域报告可附 `layout_scope`；bbox、粗略位置及附近结构标签只是几何提示，不证明语义归属。
不同 lane 不自动合并；可能跨 lane 的桥接项以及边栏/表格候选进入复核，不代表自动归属或完整布局
复原。明确 `Footnote` 标签可扩大候选召回，但标签本身不创建注释；表格邻接的显式 `<sup>a</sup>`
可进入复核，而 Table/Cell/Caption 标签自身不会成为注释。清晰的全宽单栏页底脚注仍可本地接受。

标记内部使用稳定 key；页脚数字/圈号显示保留印刷标签，例如数字 `1` 与圈号
`①` 都对应历史 key `1`；新建页脚圈号使用 `fnm-circle-1`，重复数字仍显示 `1` 但内部用
`fnm-number-1-o2`。星号、匕首号和字母使用 `fnm-star-1`、`fnm-dagger`、`fnm-letter-a` 等 key，
字母大小写有别；集中尾注去重时 key 形如 `fnc-u4c1-1` 或 `fnc-u4c1-fnm-dagger`。
普通遗留自定义 `custom1-2` 标签不改写。裸 `a)`、任意星号/字母及公式中的符号不会自动判为注释。
集中尾注路径仅当 typed Notes 中显式 `<sup>symbol/letter</sup>` 定义与正文显式上标引用配对时，
才处理这些特殊标记；公式排除是窄范围保护，不代表识别所有数学语境。将候选确认为注释定义时，
决定复制候选安全 `key` 和 `marker_label`；特殊标记的 `marker_label` 必填。
候选带 `requires_marker_context` 时，还须给出当前源 Markdown 中包含目标上标引用本身的精确短片段，
包括 `<sup>…</sup>`。
例如印刷标记 † 使用 `"key": "fnm-dagger"`、`"marker_label": "†"` 和包含 `<sup>†</sup>` 的
`marker_context`；仅描述附近文本或图片转录不能定位源标记。apply 只接受唯一命中，否则阻断。
其他歧义引用不因此一概阻断；EPUB 构建可保留明确但未链接的
上标作为审阅信号。

脚注和整页插图的证据选择由同一套本地边界负责：`refine/pdf_evidence.py` 统一判断
`native_text`、`single_ocr` 和 `two_ocr`，`refine/layout_evidence.py` 统一读取 sidecar、
清理 block 文本并归一化坐标。两个阶段可以拥有不同的候选器和 Subagent 角色，但不得各自
实现一套 OCR 模式判断或 bbox 归一化；这样旧原生运行不会在某个阶段意外读入旧的双 OCR 报告。
脚注配置的默认值、校验和 CLI 覆盖统一由 `resolve_footnote_options()` 处理；`auto` 模式
再由 `resolve_effective_footnote_mode()` 从当前 TOC 的 `footnote_mode` 解析 effective
mode，命令 handler 不再复制这些默认值或自行读取 TOC。
这里必须区分脚注和引用：正文中的作者—年份/编号引用、引文来源以及
`bibliography`/`reference` 条目使用 `citation` 或 `bibliography` 角色，脚本不会搬移它们。
如果 TOC 单元属于集中尾注、作者说明、出版社目录或广告，分别使用
`type: "notes"`、`type: "author_notes"`、
`type: "toc"`、`type: "catalog"` 或 `type: "ad"`；版权页/CIP 页使用
`type: "copyright"`，装饰性前置页（献词/题词/书名页）使用 `type: "frontmatter"`，
前言/导论属普通正文，不写 `type`；只有证据明确时才使用
`type: "cover"` 或 `type: "metadata"`。这些单元的页底数字不会被当作随页脚注；角色会经
`pdf_unit_roles.py` 投影到 translate/polish，版权页和前置页在 polish 中必须保持短行、
ISBN/CIP 等标识符的独立性，不得当作页边装饰删除。
脚注候选必须保留“正文 → 上一脚注续文 → 新脚注”的页内顺序，不能把跨页续文默认移动到
下一页开头。校验通过后运行 `footnote-apply`：本地脚本会把确认的脚注块从页面流中移除，
合并跨页续文，并按实际生成的 TOC 单元（完整 `unit_id`；其 `.partM` 分片共享作用域）追加为 `[^N]: ...` 章末注，生成独立的
`footnote_normalized/`；原始 `ocr_markdown/` 不会被覆盖。如果 `ocr-correct` 已经修正了块内字符，
脚本会用原始页与已验证页的字符对齐生成匹配变体，但最终仍要求在章稿中唯一命中；无法唯一定位时保持阻断并要求复核。
之后 `polish` 优先读取这个归一化源稿。Apply 会保留成功版本，并将失败 attempt 与 staged 文本/审计分开保存；显式 apply 或 `polish --resume` 可恢复已验证基线，失败 attempt 仍阻断当前 freshness gate。在 `footnote_normalization_attempt.json` 记录了 `attempt_evidence_dir` 时，随后的 `footnote-prepare` 结转与 `footnote-validate` 校验均从该保留快照读取目标哈希与上下文，从而支持对已回滚的目标审计 findings 完成复核与消解；`confirmed_footnote` 与已复核的无候选复位决定也会持久保留。Polish resume 用版本哈希链做逐文件 exact-block sync，保留旧 target 备份；唯一匹配的变更自动同步，其余以 source/target hashes、block 身份和 anchors 附加到 assigned-file manifest/prompt，继续走常规 polish review/validate。PDF `translate --resume` 可把文件级脚注变更摘要传给对应 worker 作建议；提示绑定当前源稿和已有译文哈希，不会自动改写译文。
验证通过的单元上下文会挂载到后续 `polish` handoff，避免每个 worker 读取整本脚注报告。

脚注和整页插图共用 `ocr.secondary.enabled` 作为证据模式开关：关闭时只使用主 OCR，且会
忽略旧的 `ocr_consensus.json`；开启时必须存在与当前主 OCR、次 OCR 配置和次 OCR 文件匹配的
最新共识检查点，主/次 OCR 对候选的差异会进入工作区 Subagent 复核。`footnote-validate`、
`footnote-apply`、`illustration-validate`、`illustration-apply` 和 `refine-local` 都会再次
检查这个模式及其哈希，因此切换开关后不能复用旧的脚注或插图绑定。

若 Subagent 选择次 OCR 独有脚注，决定必须包含最终可见的 `text`、目标 `source_file` 和
`primary_disposition`。`absent` 表示主 OCR 确实没有该脚注；`remove` 表示主 OCR 有重复块，
并必须列出 `primary_block`/`primary_blocks`。同一脚注编号有多个正文引用时，还必须提供唯一
`marker_context`；`footnote-apply` 对缺失或不唯一的定位直接阻断，不能追加重复脚注或选择最后
一个编号。

典型的 secondary-only 决定如下；`block` 是聚合窗口的首行，不是让 Subagent 逐行重复决定：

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

如果主 OCR 实际包含一段重复脚注，使用 `"primary_disposition": "remove"` 并填写
`"primary_blocks": [5]`；如果该编号在正文中有多个 marker，再加上一个能唯一命中的
`marker_context`。`footnote-validate` 会检查字段形式，`footnote-apply` 还会检查 sidecar、
refinement unit 和正文定位；任何一层失败都必须修正决定后重跑，不得手工改写归一化文件。

### 旧原生文字 PDF 的脚注 handoff

旧原生候选器的职责是缩小复核范围，不是替 Subagent 读懂脚注。默认采用保守的本地接受规则，
只放过版面证据同时满足的候选；其余候选仍进入 Subagent。它按以下顺序工作：

1. 读取 `pages/page_NNN.ocr.json`，按 `page_box` 将 PDF page points 的 block bbox 归一化到
   `0..1` 页面比例；不能把 Letter/A4 的 point 数值误当成 OCR 的 `0..1000` 坐标。
2. 先用宽松的候选召回地板（未配置时 `bottom_ratio: 0.50`、相交比例 `0.08`）收集页面下部的
   数字开头块；纯数字块
   排除为印刷页码候选。若连续出现两个以上递增数字开头块，候选器默认会向上回溯相邻的无编号块，
   形成一个 review 区域并生成视觉审计任务；连续数字本身只是结构证据，没有一致的 `Footnote` 标签、
   同页上标引用或原生文字字号/标记等独立证据时，不得本地接受。数字组中已有 `Footnote` 标签时，普通 `Text` 块
   默认不再回溯，以免把正文末行误报为脚注续文。若紧邻上一页已有脚注候选，则恢复该回溯并交给
   视觉审核，以保留跨页续文召回；若回溯块同时有当前页正文上下文和上一页末脚注上下文，本地会比较两者的
   内容连续性。正文假设明显胜出，或块内有正文 `<sup>…</sup>` 引用时，普通 `Text` 块只保留为上下文；
   脚注假设胜出或无法区分时仍进入视觉审核。区域首块已有 `Footnote` 标签时，也不会仅因上方相邻正文触发
   边界不确定审核。
   旧原生 PDF 没有可靠的 OCR 语义标签，因此只有
   同页更早位置存在对应 `<sup>N</sup>` 引用、且字号比例不超过默认 `0.88` 的候选标为
   `confidence: high`；同时还必须通过页面相对内容尾部的区域门禁，其余保留下来的候选标为
   `review_required`。
3. 旧原生提取器依据 PDF 文本 block 内的行顺序，在新的页底数字开头处拆分 layout block，
   因而同一页的多条脚注各自拥有稳定的 `page`/`block` 地址。`body_font_size`、block
   `font_size`、`font_names` 和上标 flag/位置只作为复核证据；只有当前书稿反复显示稳定的
   正文/脚注字号阶梯时，本地才启用 `native_font_profile`，把与主导正文同大或更大的页底数字
   block 排除为正文。对于已经形成阶梯的原生稿，注脚字号但没有同页上标/脚注标签的出版年份，
   以及明确处在正文流中的数字块，会记录为 `suppressed_native_citations` 并从视觉队列排除；
   其他小字号数字仍保留复核。没有形成阶梯时，字号不能单独排除候选。
4. Subagent 只读取 manifest 列出的 `footnote_contexts/*.json`、区域 manifest 和 sidecar/图片窗口，
   逐个异常区域写入分配的决定文件。本地已标记 `confidence: high` 的候选不需要重复决定；
   它必须区分 `footnote_start`、
   `footnote_continuation`、`footnote_definition`、`citation`、`bibliography`、`body` 和
    `review_required`；数字开头本身不是决定理由。跨页续文仍按视觉顺序处理，不能默认贴到
    下一页开头。如果 manifest 的 `endnote_ambiguity_count` 大于 0，还要读取
    `endnote_definition_ambiguities.json`，为每条歧义写
    `endnote_definition_decisions.json` 的 `definition`/`continuation` 决定；这一步独立于
    `footnotes.mode`，`endnotes_only` 下同样必须完成。

`footnote-prepare` 完成后维护者应按下表解释产物：

| 产物 | 作用 | 不能替代 |
|---|---|---|
| `footnote_candidates.json` | 候选窗口、来源类型、证据模式、sidecar 哈希和 review pages | Subagent 决定 |
| `footnote_visual_audit_manifest.json` | 异常区域、bbox、原因、页面图/裁剪图和 review block | 视觉区域审计 |
| `footnote_subagent_manifest.json` | 当前复核页、单位上下文、尾注歧义数量和 pending 状态 | 决定校验 |
| `footnote_decisions.json` | Subagent 对候选 block 的角色决定 | sidecar 或候选事实 |
| `endnote_definition_ambiguities.json` | 整行边界及定义行内上标边界候选（schema 2） | 本地自动删除或改写 |
| `endnote_definition_decisions.json` | 按 file/line/kind/column 定位的 `definition`/`continuation` 决定 | 候选事实 |
| `endnote_definition_validation.json` | 逐条覆盖、角色、文件、行号和列号校验 | apply 结果 |
| `footnote_decision_validation.json` | 决定地址、角色、键、覆盖率和哈希门禁（含 `endnote_definitions`） | apply 结果 |
| `footnote_normalization.json` | apply 后的定位、归并和输出检查点 | 上游候选报告 |

### 集中尾注归一化

`type: notes` 是集中尾注的结构合同，不要求对应 Markdown 文件保留 `# Notes` 标题。
`footnote-apply` 会在写入 `footnote_normalized/` 时识别尾注定义，并把普通正文中匹配的
`<sup>N</sup>` 或 Unicode 数字上标转换为 `[^N]`；尾注定义转换为 `[^N]: text`。已有
Markdown 脚注语法会被保留，页脚脚注仍按上一节的页面候选和 Subagent 决定处理。

当同一打印编号在多个章重新开始时，`refine/endnote_scopes.py` 从 `toc_tree.json`、
`ocr_markdown/tree_progress.json` 和当前 Markdown 构建只读 scope 目录：

- 顶层 unit 使用 `u<unit_order>`，后代使用 `u4c1`、`u4c1c2`；scope 保存源标题和保守的
  `title_variants`（剥离 `Chapter N:`、`Part N:`、前导 `N.` 和冒号后的副标题）。
- 后代 scope 的正文引用若在本 scope 没有对应定义，会向最近祖先 scope 查找同一 key；
  恰好一个祖先有定义时使用该祖先的 note pool，并写入
  `inherited_reference_scopes`。多个祖先都有定义时 fail closed，不猜测。这样嵌套 TOC
  与集中尾注可以共存，不需要把 TOC 拍平成一级。
- 正文只按 `^#{1,6}\s` 标题行切分 span；第一个 part 从 unit scope 开始，后续 part 继承
  上一个 part 的最后一个 scope。匹配多个 scope 的标题只记录 ambiguity，匹配不到的普通
  小节标题不改变当前 scope。
- Notes 文件按同一套标题变体匹配回正文 scope。标题既可以是 Markdown 标题，也可以是
  保守识别的独立纯文本标题：strip 后 1..120 字符、前后为空行或文件边界、不以 Markdown/
  HTML 标记或 `N.`/`N)`/`N、` 定义开头、不以句末标点结尾。唯一匹配才切换；多个匹配只记录
  ambiguity 并保持当前 scope；`Notes to Chapter N`、`Abbreviations` 等未匹配标题也保持
  当前 scope（未匹配的 Markdown 标题仍写入报告）。跨 part 继承上一个 Notes 标题的 scope，
  未切换 scope 的定义保留原 scope（文件开头为 `scope_key=None`）。
- 正文 span 内收集 `<sup>N</sup>`、Unicode 上标和已有 `[^N]` 引用；同文件存在
  `[^N]:` 定义时该引用按页脚注处理，不进入尾注证据。

触发 `per_chapter` 模式的条件是同一 marker key 在至少两个 scope 有定义，或同一
`(scope, key)` 有多个定义。去重时定义采用 `fnc-<scope>-<key>`，重复定义增加 `-oN`；数字例子
如 `fnc-u4c1-1`、`fnc-u4c1-1-o2`。特殊标记例子为 `fnc-u4c1-fnm-dagger`，重复项为
`...-o2`。定义与引用按文件/行顺序及阅读顺序配对。一个 scope/key 只有一个定义时，同一
scope 内多条引用都可指向它；存在多个定义时仍逐次配对，引用数超过定义数则阻断。非重复
key 保持原 key，未触发 scoping 的书籍沿用原有路径。

Notes 中可能出现“外层页计数器 + 内层真实注释号”（例如 `1. 16. ...`）。只有内层数字出现在
当前 scope 的正文引用集合中，且内层不小于外层时，才采用内层作为 key 并剥离内层编号；
`3. 2005 was...` 因 2005 不在引用集合中而保持 key `3`。该判定只在 scope 目录可用时启用。
尾注定义的后续段落和 Markdown 块以定义续行形式保留，并在下一个定义、明确标题或已知
scope 边界处停止。单一 scope/key 定义可供同一 scope 的多个引用共享；多个定义仍按
出现顺序逐次配对，超出定义数时归一化阻断，不按内容猜测目标。

以下情况必须 fail closed，并提示修复当前复核后的 `toc_tree.json`/章标题后重跑
`footnote-prepare → footnote-validate →
footnote-apply`：重复 key 落在 `scope_key=None`；定义所在 scope 没有正文 span；引用所在
scope 没有对应定义；有多个定义时引用数超过定义数。定义数多于引用数时，多出的定义仍写入
Notes，并作为 `orphan_scoped_definitions` 报告。scope 目录没有独立文件；相关事实写入
`output/<title>/footnote_normalization.json` 的 `endnotes` 报告字段（`scope_mode`、`scopes`、
`scoped_keys`、`double_numbered_definition_count`、`duplicate_definition_occurrences`、
`orphan_scoped_definitions`、`embedded_note_files`）。

对于同时存在页底脚注（已由 `footnote-apply` 转为 `[^fnm-...]:`）与章节内嵌 `## Notes`/`## Note` 区块的混合注释书稿，`normalize_endnotes()` 会一并归一化非 `notes` 章节内嵌 `Notes` 标题下的原始数字/`<sup>` 尾注及对应章节正文（跳过代码围栏与既有 `[^...]:` 定义）；当编号跨章重复或与既有页底脚注定义冲突时自动生成无冲突的 `fnc-ch<idx>-<key>` 并记录 `embedded_note_files`；全书既无 `notes` 单元也无章节内嵌 `Notes` 区块时保持 `not_applicable`。

OCR 把 Notes 定义识别成无序列表时，行首可选的 `-`/`*`/`+` 标记与 `N.`/`N)`/`N：`
等价；`footnote-apply` 的本地 normalization 会把 `- N. text`、`* N. text`、
`+ N. text` 直接改写为 `[^N]: text`，不交给 polish 或 translate Subagent。

集中尾注的定义边界采用混合识别。除整行编号边界外，还会扫描 numbered Notes 定义行中的
显式 `<sup>N</sup>` 内嵌标记；数学、代码和可识别的非脚注上标不进入该队列。文件开头、前一行
空行、前一行以句末标点结束，或前一行是 Markdown 标题的 `N.`/`N)`/`N：`（含可选
`-`/`*`/`+` 标记）行由本地直接接受；
`N text` 日期续行继续使用
`previous_line_blank` 规则，Markdown/HTML 定义和 scope 识别不进入该队列。前一行非空且
不是句末标点（例如以 `:`、`,`、`;`、`-` 或普通单词结尾）的 numbered punctuation 行写入
`endnote_definition_ambiguities.json`。整行边界候选使用 `kind: "line"`、`column: 1`；行内上标候选
使用 `kind: "inline"`，`column` 是原始 Notes 行中 `<sup>` 内容第一个数字的一基列号。两类候选都
记录 `file`、`line` 和 `key`；行内候选另记录 `marker` 与其后的 `content`。Subagent 必须对每个
精确身份写入 `endnote_definition_decisions.json` 的 `definition`/`continuation` 决定，不能把
一行中的一个决定套用到另一个列位置。决定形状：

```json
{
  "schema_version": 2,
  "decisions": [
    {
      "file": "notes.md",
      "line": 774,
      "kind": "inline",
      "column": 26,
      "key": "70",
      "role": "continuation"
    },
    {
      "file": "notes.md",
      "line": 775,
      "kind": "line",
      "column": 1,
      "key": "71",
      "role": "definition"
    }
  ]
}
```

`footnote-validate` 将 inline 决定的 `inline_text` 记录为原样上标标记（含 `<sup>` 标签）与后续
去除首尾空白的注释内容，中间使用一个规范空格。`footnote-apply` 把已审阅的 continuation 证据写入
`footnote_normalization.json` 的 `reviewed_inline_continuations`（`file`、`key`、`text`）。EPUB
构建门禁只接受当前决定校验、歧义清单、决定文件和归一化目标哈希所对应的 evidence receipt；并须在
派生 Notes 文本中找到同一 key 和精确 text。缺失、过期或文本不匹配均阻断构建。

`footnote_subagent_manifest.json` 记录 `endnote_ambiguity_count`、
`endnote_ambiguities`、`endnote_decision_file` 和 `endnote_definition_file`；页面复核或
尾注歧义任一存在时 `status` 为 `pending_review`。`footnote-validate` 要求每条歧义恰好
一个决定，缺失、多余、重复、未知角色或 `review_required` 都阻断，并把结果写入
`footnote_decision_validation.json` 的 `endnote_definitions` 字段和
`endnote_definition_validation.json`。`footnote-apply` 只有在该字段有效时才把 decisions
传给 `normalize_endnotes()`；歧义无决定时在错误中给出 `file:line` 并 fail closed。
两份 validation 都记录 `manifest_sha256`、`decisions_sha256`、`source_sha256`。validate 会先核对
当前源文件与 manifest 中的源哈希；apply_inputs 只读核对 manifest、decisions、source 仍与
validation 收据一致，任何一项变化都会阻断 apply，apply 不会静默重做验证。准备之后源文件改变时
重新运行 `footnote-prepare`；只有 decisions 改变时重新运行 `footnote-validate`，然后再 apply。
存在歧义时，`footnote_normalization.json` 记录
`endnote_definition_ambiguities_sha256` 和 `endnote_definition_decisions_sha256`；
`footnote_status` 对已记录的文件做 freshness 检查，缺失或变化时 stale，并提示重跑相应阶段。
没有歧义时不要求 ambiguity/decision 哈希。

脚注决定、视觉校验与 apply 后还会运行只读结果审计，报告写入
`footnote_result_audit.json`（version 4）。审计检查正文残留数字上标或疑似编号定义、明确多分片
scope 内的编号缺口、可能未闭合/截断的注释定义，以及 apply 后的边界和物化完整性。数字上标、编号样式
或标点只构成线索，审计不会替 Subagent 决定语义、移动注释或生成译文。Markdown 代码/注释、已识别的
脚注定义及其续行不会作为普通正文残留标记扫描。编号范围依据 TOC/refinement unit 与章节映射，单文件章节和多分片章节均按实际顺序检查。下降序列仅在精确页面边界分隔记录或 `section_id` 明确变化时作为编号重启；缺少边界证据时生成 `scoped_numbering_reset_uncertain` 视觉复核，不跨重启推断缺号。

首次准备时会额外把通用 OCR `Text` 块中行首数字 `<sup>…</sup>` 纳入视觉复核，即便常规页面候选
此前将它压制为普通编号上下文。这是上游候选召回改进，只判读图像中的块角色，不把原始上标视为
漏检注释。后续准备还会投影当前 apply 结果报告中的未决 findings，使其进入同一 scoped 视觉审阅流程。
每项绑定精确源文件/行或页/来源/block、证据哈希和当前完整页图；主 OCR、双 OCR
和 legacy native-text 仍使用各自当前的证据模式。`endnotes_only` 不扫描页脚注候选，但仍审计适用的
尾注定义、截断和物化完整性；`disabled` 的结果审计状态为 `not_applicable`。

Subagent 将结果放入分配的决定文件的 `result_audit_reviews`，校验其任务 ID、证据哈希、
指定页图和结果。可将条目标记为图像确认的合法非脚注、原文确实截断，或确认一个精确候选为脚注；
最后一种结果还要求同一页/来源/block 在普通决定中具有相符角色，apply 必须确认候选已写入归一化计划。
遗漏或未解决的发现会阻止有效 `footnote_normalization.json` checkpoint，因而不能通过 polish 和构建门禁。
校验要求再次复核时，重跑同一 `footnote-prepare` 生成按源地址和哈希绑定的补充视觉任务，再运行
`footnote-validate → footnote-apply`。相同任务第二次仍不确定时升级为 `human_review_required`，停止自动循环。
已通过的跨轮次例外会连同原任务证据快照保存；每次 `footnote-prepare` 都重新核对 sidecar、页面 Markdown、归一化目标和页图哈希，任一证据变化就撤销旧例外并重新生成待复核任务。审计 version 4 起要求该快照；旧审计收据需重新准备、校验和 apply。
不要以规则自动迁移上标、猜测注释归属或补译内容。

非脚注例外绑定到具体 marker occurrence 的 task/evidence identity，同一 key 或同一文本重复出现时，每个位置仍单独核查，不能用一个例外覆盖全部匹配。疑似尾注/脚注内标题只有当已复核 TOC 标题范围、实际 consumed source span 与其 page Markdown 的定位在同页唯一相交时才报告 `confirmed_toc_heading_in_note`，否则一律作为 `suspected_heading_in_note` 视觉线索，不据此自动移出注释。

### 混合 OCR 块的精确分段决定

当一条 OCR block 同时包含正文与脚注时，Reviewer 可用该 block 的一条显式 `body` override 替换整块角色，
再用 `segments` 指定其中需要移动的精确片段。下面的决定保留正文并移动编号注释。

```json
{
  "page": 125,
  "source": "primary",
  "block": 8,
  "role": "body",
  "override": true,
  "segments": [
    {"role": "body", "text": "This sentence remains in the paragraph."},
    {"role": "footnote_start", "key": "36", "marker_label": "36", "text": "36 Exact note text."}
  ]
}
```

`segments` 中的 `text` 必须是该候选 OCR block 中唯一出现的精确原文摘录；不同片段不能重叠。移动角色
（`footnote_start`、`footnote_definition`、`footnote_continuation`）还必须有对应脚注 key；起始定义保留
候选上的 printed marker label。validate 按源文位置规范化 segment 顺序，apply 只移走移动角色对应的精确片段，
其余正文片段留在原位置。该 override 会替代同地址候选原有的自动角色，不能同时再提交一条整块脚注决定。
摘录重复、重叠、marker 冲突或无法唯一映射到 refinement Markdown 时会失败关闭；对照页图缩小或修正摘录后，
重新执行 `footnote-validate → footnote-apply`。apply 会重新生成 `footnote_normalized/`，不得直接编辑该派生目录或
手工修改 checkpoint。

候选/决定报告在重流准备期间刷新时，polish 源选择可继续使用仍与 OCR、归一化稿及已记录结构输入匹配的成功基线；这仅用于准备修复，不表示脚注阶段当前有效。Readiness 与 EPUB 构建仍要求完整当前的脚注验证和 apply 收据。


### 页边界线索与精确物理页证据

脚注结果审计的标点提示只在脚注定义末尾为逗号、冒号或分号，且 apply 的 `expected_notes` 能通过精确
`candidate_refs` 找到该注释的来源页/block 时才考虑。只有该注释确实是来源物理页上的最后一条脚注、来源
refinement unit 的末页与紧邻下一 part 的首页物理连续时，才会建立跨页视觉任务；单元页范围或归一化后注释
被追加到的目标文件本身不能证明来源页。编号重启按不同 `output_key` 分开绑定，references 同时保留
`source_file`、页、OCR 来源和 block。普通正文逗号、尾注模式、非页末脚注或缺少精确映射都不会因标点单独
生成该视觉任务。明确关联的三页及以上续注链保留全链页和其中交错的新注候选，不按固定两页窗口截断；
所有关联页图都进入同一个视觉 handoff。

### Polish 语义问题回流

Polish sidecar 中的 `issues[]` 只报告疑点，不决定脚注归属。`footnote-prepare` 依据当前 Polish manifest 的
`source_dir`（通常为 `footnote_normalized/`）和 `target_dir` 校验 sidecar 的 source、target、context 哈希，再将
精确 `source_excerpt` 映射到原始 refinement Markdown 和 primary OCR sidecar。Polished target excerpt 只作问题定位
证据，不用来推断原文归属；secondary OCR 可以作为已有视觉证据，但不能代替 primary 来源映射。成功映射的任务
会携带当前 primary sidecar block 哈希、source file、block 地址和图像清单哈希，进入现有
`footnote-prepare → footnote-validate → footnote-apply` 决定链。需要改归属时按上一节给出精确 segments；apply
重建 `footnote_normalized/` 后，旧 Polish semantic sidecar 会因源哈希过期，先运行 `polish --resume` 刷新受影响
文件的 review，再运行正式 `polish-validate`。

当前回流要求 source excerpt 在 Polish 输入、raw refinement Markdown 和 primary OCR block 中都能唯一定位（在严格 `match_count == 1` 前提下支持空白/软换行归一化与同页相邻双块唯一匹配）。
摘录跨非相邻 block/跨页、重复出现或无法唯一回映时，不会猜测归属。`footnote-prepare` 将真实哈希/合同
过期记录为 `stale_contract`，提示先运行 `polish --resume` 刷新 review，再重跑 prepare。若合同哈希仍有效但当前 issue
无法唯一映射，则记录带有 issue id、失败映射阶段、匹配数和恢复步骤的 `current_issue_mapping_failure`；哈希有效但
sidecar shape/coverage 无效时记录 `invalid_review`。这两类均保留其他可映射任务继续准备，并将 result audit 置为 blocked；
`footnote-validate` 会明确拒绝通过，因此不能 apply 或进入后续阶段。
当上报的所有 issue 均已由当前有效的 `footnote_normalization.json` 及已应用结果审计裁决（`confirmed_not_a_footnote`、`legitimate_non_footnote`、`truncated_source_exception`、`deferred_to_polish`）按精确 `task_id` 正式关闭时，回到 `polish-validate` 将收敛通过（`resolved_by_upstream_audit: true`），不再无限退回脚注阶段。干净分片无需编写 `polish_footnote_reviews/<stem>.json`（缺失即隐式 `clear`），且只读 `footnote_contexts` 变更不再令 `source_sha256` 未变的 `polish` 产物级联失效；`polish-validate --file` 同步合并更新主 `polish_validation.json` 供 `polish --resume` 直接复用。此外，首轮 `footnote-prepare` 对自动接受候选执行纯内存 dry-run `result_audit`，提前合并暴露残余源标记；多片长章脚注总量超阈值（>40k 字符）时，`footnote-apply` 按引用分片就近放置定义以避免制造巨型尾片。
恢复时让原 Polish Reviewer 修正现有 semantic sidecar 中该 issue 的 `source_excerpt`：它必须是当前 Polish/raw source
共同存在且唯一、并完整落在一个 primary OCR block 内的连续摘录。Reviewer 更新 sidecar 后直接重跑
`footnote-prepare`，让正式哈希合同和映射重新校验；不需要先运行会被 footnote gate 挡住的 `polish --resume`，也不得
由操作员手改语义、伪造 OCR 地址或 checkpoint。如果原文确实跨 block，Reviewer 按每个确切 OCR block 分别报告可定位
的 issue；无法唯一映射时继续保持阻断并转人工核查。

`footnote_candidates.json`、`footnote_decisions.json` 和 `footnote_decision_validation.json`
使用 prepare/decision schema 4；`endnote_definition_ambiguities.json`、其 decisions 与 validation
使用独立 schema 2，`footnote_result_audit.json` 使用独立 version 4，`footnote_normalization.json` 使用 schema 10，TOC 使用 schema 2。脚注 effective decision version 为 1，版本号彼此独立。旧 normalization schema 1–9、结果审计 version 1–3 的 receipt 都需重新 prepare、validate、apply，不要求重新 OCR。
prepare manifest 另以 SHA-256 绑定 compact `footnote_review_packet.json`；Reviewer 使用 packet，完整
candidate report 留作审计/恢复。validation 写回决定不会重建 packet。packet 缺失或哈希不符时须重跑
`footnote-prepare`，旧 handoff 不得静默加载。
旧 normalization schema 1–8 checkpoint 升级后需要重新运行 `footnote-prepare → footnote-validate →
footnote-apply`，不需要重新 OCR。
旧 prepare checkpoint 不能复用；schema 1 的 endnote decisions 只兼容没有 inline 候选的旧式行边界
清单，当前 inline/line decisions 使用 schema 2。运行
`uv run pdf2epub -c <配置> footnote-prepare`；只把新 manifest 列出的 pending/review 项交给
工作区 Subagent。随后必须运行 `footnote-validate` 和 `footnote-apply`，即使没有待复核项也要执行。`footnote-validate` 会为适用的页脚注和集中尾注输入构造完整 normalization plan，检查续注恢复、引用绑定、编辑冲突与尾注转换；该预演也覆盖无 review 项的路径。`disabled` 模式不生成计划。缺少源稿或 refined mapping 时验证失败；修复输入后重跑 validate。
保留旧产物和 checkpoint，不手工改 schema 或哈希。该合同升级不要求重跑 OCR；恢复命令会更新准备
manifest/prompt，并由 apply 重建 `footnote_normalized/` 与成功 checkpoint。若需保留旧派生结果，
应在恢复前备份。归一化源变化可能
使 polish、翻译或 EPUB 构建 checkpoint 过期；先查看 `status` 与 pending/invalid 报告，按门禁
恢复，不要直接构建。仅合同升级本身不要求重跑 OCR；只有源页或证据实际过期时才回到 OCR。
结果审计 version 1–3 的 normalization receipt 不再 current。保留原始 OCR 与原稿，运行
`footnote-prepare`，处理新 manifest 的待复核任务，再运行 `footnote-validate` 和 `footnote-apply` 重建归一化派生稿。
随后运行 `polish --resume` 刷新受影响单元的 semantic review，再正式 `polish-validate`；不手工改 receipt 哈希。

PDF `translate` 使用 Markdown validation schema 5，`polish` 使用 schema 6，分别用于全量 receipt 和逐文件
ledger。polish schema 6 还绑定脚注语义 sidecar 和双向 halo freshness，因此升级前写入的 polish 记录失效。OCR correction 和 HTML 翻译仍使用
schema 3，不因这次规则变化失效。旧 PDF 报告不能支撑后续打包或 `--resume` 完成状态。若已有旧 polish 目标，
先运行 `polish --resume` 生成新 semantic review assignment，worker 复核现有目标后再正式运行 `polish-validate`；
translate 目标仍可直接运行 `translate-validate`。polish 只有通过当前 sidecar 验收后才写入 validated 副本，
旧逐文件 ledger 需要按文件重新校验。只有校验报告列出 pending/invalid 或源上下文确实变化时，才把对应 assignment 交回 Subagent。归一化重建后先完成 polish 校验，再检查受影响
的翻译 gate。规则升级本身不要求重新 OCR。

EPUB 构建时，`pdf2epub/epub/footnotes/keys.py` 的 `display_footnote_key()` 负责把
`fnc-<scope>-<key>` 和 `...-oN` 显示为对应的可见标记；集中尾注的数字/圈号别名可能规范化为数字，
去重后缀不会显示。页脚圈号显示保留其圈号标记；链接、ID 和扫描器仍使用真实 key。
因此读者看到 `[1]`，而锚点和跨章往返使用内部唯一 key。

`footnotes.mode` 默认是 `auto`。refine TOC Subagent 必须在 `toc_tree.json` 顶层写入
`footnote_mode`：集中 Notes/Endnotes 且每章重新编号或按章组织时用 `endnotes_only`；
注释主要印在页底时用 `footnotes`；两者都有或证据不清时也用 `footnotes`，因为它同时覆盖
页面脚注与集中尾注路径。Subagent 不得用 `disabled` 规避判断；`auto` 只表示未作决定，
本地会回退到 `footnotes`。`resolve_effective_footnote_mode()` 先读
`ocr_markdown/tree_progress.json` 的 `book_metadata.footnote_mode`，再读
`toc_tree.json`；显式配置始终覆盖 TOC。`footnote_candidates.json` 记录 effective
`footnote_mode`、`configured_footnote_mode` 和 `footnote_mode_source`；validate/apply/
status 都按当前 effective mode 比较，TOC 决定变化使 effective mode 改变时 checkpoint
视为 stale，必须重跑 `footnote-prepare → footnote-validate → footnote-apply`。

effective mode 为 `endnotes_only` 时只关闭页面脚注候选，不关闭这条 typed Notes 归一化路径；
只有 effective mode 为 `disabled` 才会原样保留；该模式同时跳过这条 Polish 尾注归一化校验和
构建门禁。其他模式下，`polish-validate` 会按 `file_roles` 检查 Notes 文件及所有普通单元的
对应标记，EPUB 构建前还会再次阻断残留的原始定义或未链接上标。
无法唯一配对的重复尾注编号、结构角色变化或归一化报告版本过期时，必须重新运行
`footnote-prepare → footnote-validate → footnote-apply`，不能手工修改派生产物。

`footnote_candidates.json` 的 `bottom_detection` 还会报告页底 block、页底数字 block、已进入
候选的数字 block、页眉/页脚与纯数字页码排除数，以及 `suspected_missed_count`。达到审计条件的
漏检还会进入 `audit_candidates` 和视觉 manifest，不再只是静态警告。异常区域会复用 OCR 校正
阶段的 freshness manifest，并尽量附 `region_visual_file` 裁剪图；若没有可用源 PDF，则报告明确
标记视觉证据不可用。新版决定可用 `region_audits` 表示区域结论，旧版 flat `decisions` 仍可恢复。

旧原生脚注的典型失败包括 `No page layout sidecars found`、`source_kind` 或
`coordinate_system` 不一致、sidecar hash 过期、决定引用不存在/重复的 page/block，及脚注
块在章稿中无法唯一命中。它们都应回到源阶段恢复，而不是手工改决定 JSON。新版本不再生成
native sidecar；旧运行若缺少 sidecar，只能使用旧版本恢复，或把该页集视为没有原生版面
证据。恢复顺序为：

```text
refine-local --resume
→ footnote-prepare
→ [分片复核后执行 footnote-merge]
→ footnote-validate
→ footnote-apply
```

如果源 PDF、TOC、页合并或插图绑定改变，必须重新生成受影响的 `tree_progress.json` 单元
和脚注上下文；只有当前 `sidecar_sha256`、候选报告和单元作用域都匹配时才可恢复旧的
Subagent 输出。

脚注本地接受规则可通过配置统一控制两种 PDF 来源：

```yaml
footnotes:
  # 默认 auto：TOC Subagent 在 toc_tree.json 写 footnote_mode。
  # 也可显式固定 footnotes/endnotes_only；无任何脚注/尾注处理时使用 disabled。
  mode: auto
  auto_accept: true
  # 仅为候选召回地板，不是自动接受阈值。
  bottom_ratio: 0.50
  bottom_intersection_ratio: 0.08
  native_max_font_ratio: 0.88
```

默认的 `auto_accept: true` 只让没有异常的清晰区域走本地路径；边界不清、漏检或 OCR 冲突区域
会自动进入视觉审计。需要把所有候选都交给视觉 Subagent 时，设置 `footnotes.auto_accept: false`
或使用 `footnote-prepare --review-all` 临时覆盖。无论是否本地接受，候选报告都会保留区域证据、
`same_page_superscript`、`font_size_ratio` 和哈希信息，便于审计。

### 公式和 EPUB 阅读器兼容性

`preprocess_markdown()` 处理公式时先保护代码和已有公式片段，再执行 Markdown 处理：

```text
简单行内 LaTeX → unicodeitplus → Unicode 文本
复杂行内/块级 LaTeX → latex2mathml → MathML
原始 <math>...</math> → latex2mathml → MathML
转换失败 → 可读的 LaTeX 退路并记录日志
```

MathML 是当前默认策略，因为它不增加系统级 TeX 依赖，已满足当前成品需求。维护者不要
为了“更像浏览器”直接把公式改成 SVG；若未来必须支持某个不支持 MathML 的阅读器，应先
做独立的可选渲染器设计，并把工具探测、SVG 白名单清洗、缓存、超时和跨平台测试纳入同一变更。

`refine` 是 `refine-prepare` 的别名，不再存在 provider/API 实现。

超大单元拆分支持按内容类型覆盖阈值。默认 `index` 使用 6,000 token 的拆分阈值和
4,500 token 的目标大小，仍按完整索引条目/子条目边界切分；可在
`refine.oversized_unit_split.threshold_tokens_by_type` 和
`target_tokens_by_type` 中调整。不要用固定字母范围或词典回填替代条目级校验。
排查 handoff 数量时应区分两类规则：拆分阈值根据单元 token 数决定是否在合法条目边界切成多个
物理 part；`index` 的特殊角色隔离则让完整单元独占 worker，与它是否超过拆分阈值无关。
因此，单元低于 token/行/字节拆分预算但仍单独派发，通常是角色隔离；它不表示发生了索引拆分。
增加普通 worker 数或更改并发额度不会取消特殊角色隔离，也不应用固定字母范围来减少 worker 数。
拆分后若尾片小于目标的 15%，仅当合并后仍满足该单元目标 token 上限和有效单文件字节
上限时才并入前片；否则尝试在合法块边界平衡最后两片，并继续保留脚注定义和索引续条约束。
找不到安全边界时保留原拆分。该策略、预算和版本号写入 refine split policy 指纹，以避免
旧拆分在 `--resume` 时复用。

## PDF 翻译的术语、注脚和目录

润色前后的 Markdown 标题标记是结构合同：Subagent 不得把普通粗体、罗马数字
或编号文字升级成 `#` 标题，只能删除确认重复的 running header。润色校验还会
安全检查 OCR 中 Notes/注释章节的 `<sup>N</sup>` 注脚迁移为 `[^N]` 和
`[^N]: ...`；数学、表格和序数上标，以及合法的普通上标文字、星号和匕首号都须保留。
明确的 Markdown 脚注引用与生成的 HTML 脚注引用不重复计入普通上标审计。四位年份邻接上标本身
不够证明是版次；仅同一行符合明确 citation-list/page-locator 证据的上标按版次保留，其余仍
进入引用迁移校验。

启用第二套 OCR 时，PDF 正文翻译前必须按以下顺序运行。原语言 EPUB 检查通过后先准备实体和翻译 TOC；
完整 `check-ready --stage translate` 在 `translate-toc-validate` 之后运行。若明确选择跳过实体，
只在 TOC 已校验后的 readiness 检查中使用 `--skip-entities`，不要在实体提取前运行该门禁：

```text
ocr-pages → ocr-correct → ocr-correct-validate → polish → polish-validate →
check-ready --stage translate-prep →
[build-epub（原语言正式书名 EPUB）→ 检查目录/段落/脚注/插图排版 ‖ extract-entities →
extract-entities-validate → translate-toc → translate-toc-validate] →
check-ready --stage translate → translate → translate-validate → build-epub --only-translated
```

`polish` 在启用第二套 OCR 时只处理前置 OCR 纠错之后的换行、段落边界和块级结构；已通过
`ocr-correct-validate` 的字符、词语和符号视为权威，不再进行 OCR 字符、拼写或措辞改写。
若仍疑似有 OCR 错误，应退回 `ocr-correct`。单 OCR 无异常时主 OCR 结果直接进入 polish；存在
解说异常时须先校验异常页。polish 仍只处理结构，不应静默改写 OCR 字符。对旧原生矢量文本运行，polish 用于识别视觉换行与真实
段落边界；旧原生文字稿也不得进行无依据的拼写或字形改写。`polish-validate` 还会对源稿和
润色稿做忽略换行、Markdown 外层标记及已确认页边装饰的内容保真比较；正文 token 或数字
标记大量丢失，或结构性空父标题下的子章节正文被重复复制时会阻断，而不是把不完整或
重复的润色稿交给后续翻译。普通正文段落内部不得为了视觉排版新增换行；EPUB 渲染默认把
单换行视为软换行，只有空行或显式 `<br />` 才形成段落/硬换行。父标题可以没有正文，但必须只
保留标题本身；子章节正文只出现一次并归属于最近的子标题。
短注释在编号与条目边界明确时可规整为有序列表；可能续接前条的作者名或续文不补号。已有
Markdown 脚注定义的缩进续段保留在同一条目下；结构审计复用共享定义解析器排除定义和续段，
但仍检查其后的未缩进普通正文。没有显式作用域映射时，不把多章重复注号改成同名脚注定义，
也不得为消除碎片警告凭空构造列表/脚注结构；边界证据不足时交由 review。
PDF 翻译、实体提取和打包都必须以当前且通过 `polish-validate` 的
`polished_markdown/validated/` 为源稿；如果润色稿缺失、校验失败或与当前源稿不匹配，
本地门禁会拒绝继续。

polish handoff 按 refined unit 的显式 part mapping 提供相邻边界正文作为双向只读 halo。每侧上限为 256 token，
前后合计上限为 512 token，并受当前文件剩余源文预算约束。优先投影完整 Markdown 块，超预算时回退到完整句或完整词片段并明确标为 context-only。裁剪片段不能决定段落边界或授权合并块。脚注定义与缩进续行会排除。
worker 只能读取 scoped manifest 中 assigned 文件的 halo 投影。当前边界上下文投影 version 为 2。unit context hash 表示该文件实际使用的 mapping、邻片身份与实际 halo 投影，全书 context/source hash 另作 provenance 与完整 inventory 审计，不扩大每个文件的实际依赖。重新 prepare 后，halo 外邻片变化不使未受影响文件的 sidecar/receipt 失效。完整 source provenance 仍必须核对。相关 halo 或 mapping 改变时，正式校验拒绝陈旧上下文，resume 只让受影响单元回到 pending。

脚注模式启用时，polish worker 为每个 assigned 文件写 schema 1 sidecar 到
`polish_footnote_reviews/<stem>.json`。Sidecar 记录 `source_sha256`、`target_sha256`、`context_sha256`、
`status`、`reviewed_all`、`reviewed_note_ids`、三类 coverage 和 issues。coverage 要求覆盖正文、脚注定义以及跨分片关系；
没有脚注定义的文件仍要完成正文扫描。正式 `polish-validate` 会校验 sidecar 与当前内容和 context 的绑定，并更新
receipt、文件 ledger 与 validated 副本。格式、缺失或 freshness 错误先刷新 polish handoff，不能手工改哈希。

`status: issues` 的 sidecar finding 会携带精确源文和目标摘录。主 Agent 应先核对脚注 unit 与分配状态，再刷新
`footnote-prepare` 的结果审计任务，交工作区 Subagent 进行视觉复核，随后运行 `footnote-validate` 和
`footnote-apply`。finding 本身不改变脚注归属。脚注模式为 `disabled` 时不要求 polish semantic sidecar。

polish handoff 会附带源语言 TOC 标签保护清单。唯一出现且匹配 TOC 的源行被删除时，
校验会生成 `polish_unique_toc_label_removed` 的 `review_required`；重复页眉只有在
版面和重复性证据充分时才可移除。已登记的 TOC Part/Chapter **Markdown 标题行**直接从
页边装饰候选中豁免，`# PART I` 等不会因尾部罗马数字被当成页码；TOC 带副标题时允许匹配
冒号前的短标签。纯文本 `PART I` 等重复页眉仍进入候选检测，不因匹配 TOC 标题而豁免。
`bilingual_warnings` 只在 translate 阶段运行，polish 不触发未翻译长英文段落警告。
续片只在文件开头删除其 TOC 所属顶层祖先标签时使用窄范围例外，并把例外记录在校验报告；
续片自己的标题以及其他分支的标题仍然阻断。
`bibliography`/`index` 单元中的短标题、页码和无标点条目只有在同类页眉信号重复出现时
才进入该页眉警告，避免把合法书目条目当作页边装饰。纯图片或无可见标题的单元使用
`binding_mode: container_only`，由 EPUB 构建阶段生成包装器标题，Markdown worker 不得
自行补写标题。
`toc` 与 `bibliography`、`index` 一样是受保护结构角色；目录中的点线引导页码不应被当作普通正文
页眉页脚。页眉候选还覆盖 `第一部分`、`第二章`、`第12卷` 等中文编号样式，以及通用的装饰符号页眉。
特殊角色的数字标记审计使用 `autojunk=False`，避免长书目或索引中的高频年份、页码被序列匹配器丢弃。

`notes`/尾注单元还保留一个窄范围的结构标题白名单：形如 `## Chapter 1`、`## 第2章`
或 `## Notes to Chapter 3` 的二至六级 Markdown 标题不会仅因末尾数字被识别为
`running_title_plus_page_label`。这只保护尾注的章节分组标题；普通的 `Notes 7`、重复短页眉
或其他页边装饰仍会进入 review gate，不能把整个 `notes` 单元视为自动豁免。

`extract-entities` 读取 `translation.source_stage` 实际选中的源稿，并生成
`translation_entities.template.json` 和 `translation_entities.json` 的交接契约。
默认情况下 `translate` 要求后者存在且合法，
随后把它作为只读上下文挂载到翻译 manifest，并记录 SHA-256；词表变化后校验会
拒绝继续打包。确实不需要术语表时，使用 `translate --skip-entities`，该选择
会记录在 manifest 中并由校验器识别。

外部领域术语表通过同一配置中的 `translation.glossaries` 按书选择。它们与当前书
实体表分开管理，可以不配置，也可以同时配置多个；可先运行 `glossary-candidates`
生成候选报告，程序不会仅凭文件名自动选择。每次明确选择会记录在
`glossary_selection.json` 中；术语表不再使用 `fixed`/`preferred` 策略字段，而是按条目类型区分：仅人名、地名、组织名、书名/作品名等固定专名（`entry_type`: `person`/`place`/`organization`/`work`/`proper_name`，投影为 `usage: fixed_name`）要求定死译名；所有概念术语（默认 `entry_type: term`，投影为 `usage: term_reference`）仅作为高权重参考，允许模型依据上下文调整译法。优先级为：外部领域固定专名 > 书内实体固定专名 > 外部领域术语 > 书内实体术语 / 动态记忆。不同外部表对同一源词
产生冲突时，准备阶段会拒绝继续。翻译任务会先为每个源单元生成精简术语上下文，再由
worker handoff 按 TOC 顺序装箱；普通单章节使用章节级 `entries`，相邻短章节使用按文件
分区的直接上下文，大章节拆分使用 `shared_entries`/`local_entries`，完整快照只保留作审计。
外部表使用 schema 2 多语言概念格式。顶层包含 `schema_version: 2` 及
`metadata.id/name/domain/version`；每个 entry 有稳定 `id`、可选条目级 `entry_type`
和 `terms`，其语言键可为 `en`、`de`、`fr`、`zh-Hans`，语言值按需包含
`preferred`、`variants`、`aliases` 和 `allow_short`。按当前配置的源语言与目标语言
直接选取对应两端；部分概念可不含某个语言，缺少直接词形时不作跨语言推断。法语或德语
只要配置的语言对有直接词形，即可作为权威表使用，无须降为 reference glossary。游戏术语
应保留具体子域（如电子游戏、桌游或博彩）以避免不同规则体系的概念混并。改名后的术语表
不提供旧路径别名；已有本地配置须更新到当前文件路径，程序不会猜测替代文件。
当前合并表路径对应关系如下：`marxist-political-economy-en-zh.yaml` 和
`marxist-theory-de-zh.yaml` → `marxism.yaml`；`lacanian-psychoanalysis-en-zh.yaml` →
`psychoanalysis.yaml`；`political-economy-of-communication.yaml` → `communication.yaml`；
`crpg-common-zh-cn.yaml` 和 `nintendo-common-zh-cn.yaml` → `games.yaml`。
`german-classical-philosophy.yaml` 保持原名。
PDF 正文 Prompt 还会读取已验证的
`toc_tree_translated.json`，生成一个方向性全书 TOC 轮廓。轮廓按实际 TOC 的深度、分支规模
和 `global_toc_tokens` 预算自适应压缩，不固定规定保留几级标题；它只帮助理解全书结构，
当前章节的精确 TOC heading contract 才能决定正文中的标题文字。
大章节拆分时，`toc_heading_contexts` 按物理 part 下发：每个 part 只包含其源文本中实际
可见的子标题，父标题也只在该 part 可见时标记 `visible`；子标题按阅读顺序第一次出现的
part 归属。源标题在所有 part 都缺失的子标题只挂到第一个 part 并标记 `container_only`，
对应 worker 不得新增该标题，校验也会跳过它。
`container_only` 节点不伪造 Markdown 标题锚点；它保留 TOC 层级并导航到所属文件或首个有内容的
后代。可见绑定必须在正确物理 part 中生成标题锚点，缺失或落在不同标题时构建失败。
当前 TOC 节点必须携带显式唯一 `node_id`。ownership projection 为每个节点记录
`source_candidate_kind`：`heading`、`paragraph` 或 `container_only`。同一逻辑单元中标题候选优先于
段落候选，即使标题只在后续 part 出现；源 Markdown 计数和 HTML 锚点匹配都按同一类别严格核对
occurrence/count。构建时用源 TOC、`tree_progress.json` 和源 Markdown 重建物理 ownership
projection；不完整或身份不一致时阻断并要求重新准备、审阅和校验 TOC。
投影为 `visible` 的标题会在其指定物理 part 中建立锚点，包含嵌在后代单元中的结构祖先；若
可见绑定未能落到实际标题，构建失败。容器节点保持逻辑层级并落到所属文件或首个内容后代。
HTML TOC 与 NCX 在正文渲染完成后共用同一个导航模型；打包前核对 XHTML heading、ID、文件和
fragment。NCX depth 使用逻辑 TOC 实际深度；构建不注入合成目录入口。TOC
`navigation_visibility` 可显式为 `auto`、`include` 或 `exclude`；`auto` 默认隐藏封面、版权、
元数据、目录册和广告角色，保留前置内容。先完整解析、物化并校验 heading，再投影 HTML TOC/NCX；
隐藏导航项仍须满足结构与锚点合同，隐藏父项不得改变子项 ownership。可选 `numbering_label` 和
`numbering_evidence` 将经复核的编号作为不可变 TOC 元数据传递；标题正文已含相同编号时不会重复显示，
正文只有裸标题时仅在其全局唯一时补入编号。该编号统一用于正文标题、HTML TOC 和 NCX。
TOC heading context 使用 `projection_version: 5`。旧版本 context 必须通过
`translate --resume` 重新准备并重新校验；检查新 manifest，只派发上下文哈希或源内容失效的文件，
不要因为版本升级就盲目重译整本书。连续空白、Markdown 外层标记及成对引号/书名号只在运行时
canonicalization 中容差，不写回标题，也不接受近义词或自行改译。
源 ownership 与译文标题绑定依据 Markdown renderer 的可见文本；已渲染 HTML 仅提取文本，不再解析为 Markdown。
legacy TOC 标题含强调标记时，必须有源 Markdown 中完全对应且唯一的标题语法证据。projection v4 也会让旧
heading context 失效，按上文先刷新、验证现有译文、再次 resume 的步骤只派发失效项。

跨语言的学派资料（例如德文术语表用于英文思想史书籍）必须单独配置在
`translation.reference_glossaries`。候选报告会把它们标记为
`reference_eligible`，但不会自动选择；用户明确选择后，Subagent 只能读取其
`reference_glossary_*` 快照只用于审计。正文和元数据 worker 收到的是按当前语言对筛选的
稀疏 reference 上下文，用于概念对照和既有目标语定名参考，不能覆盖正式术语表，也不能修改
原始 YAML 或快照。需要从英文正文命中德文概念时，在多语言条目的 `terms.en.aliases` 中明确
声明英文源文形式（如 `sublation`）；不根据德语或法语词形推断英文等价词。命中只作为
`kind: reference`（`usage: background_reference`）使用，不参与权威固定专名或术语优先级。

目录翻译保持独立的 JSON 合同，可使用：

```text
translate-toc → translate-toc-validate
```

`translate-toc` 会生成不可变源树的合同快照和扁平模板；Subagent 只读取
`toc_translation_source.json`/`toc_translation_template.json`，并写入
`toc_translation_result.json`。结果必须保持条目顺序、JSON 路径和 `original` 字段不变，
只填写译后书名和标题。`translate-toc-validate` 再从当前且哈希匹配的 `toc_tree.json`
合并生成 `toc_tree_translated.json`，因此 Subagent 不需要复制页码、层级、边界和 `type`
等非标题字段。`status`/`doctor` 只验证这份结果而不物化合并文件；显式的
`translate-toc-validate` 才会写入合并产物。当前源/译文树均使用 schema 2，翻译源合同使用
contract 3；旧树必须重新结构审阅，旧翻译任务必须重新执行 TOC 准备和校验。

翻译 Subagent 完成单个 PDF 单元后可以先做低成本闭环校验：

```text
translate-validate --file chapter_5.3.2.md
```

单文件模式会同时检查该文件绑定的可见 TOC 标题：结果写入
`report["toc_heading_bindings_local"]`，绑定失败时从 `valid_files` 移除该文件，但保留
`translated/validated/` 中的 last-good 副本，并写入 `retry_required`。单文件结果会写入
`translate_file_validation.json`，供 `--resume` 使用；它不等同于全书校验。
未完工时运行不带 `--file` 的校验会输出 `[完成/总数]` 和 pending 清单，并暂缓 TOC heading
binding；所有目标文件存在后才运行该门禁。需要显式提前做不完整终审时使用
`translate-validate --final`，打包前仍须完成不带 `--file` 的最终校验。

参考文献和索引单元会额外进行离线数字标记校验，覆盖年份、版次、DOI/ISBN 片段、页码、页码范围和索引交叉引用；数字标记发生丢失、改写或重排时，校验会拒绝该单元。明确卷册语境中的 `Volume II`、`Part IV` 会归一为相同数值后比较；裸罗马字母不参与数字审计，保留原文语义与位置。

受控参考文献/索引模式是显式可选路径：在 PDF `translation` 配置中写入
`special_units.bibliography: controlled` 和/或 `special_units.index: controlled`。普通
`translate` 仍先运行强制 polish、TOC 和实体表门禁；它仅把严格解析且角色明确的特殊文件从
普通 worker pending 列表中分离，并在 manifest `special_pending_files` 中记录。逐文件运行
`special-unit-prepare --kind <bibliography|index> --file <file.md>`，让工作区 Subagent 只填写
指定 result JSON，随后运行同参数 `special-unit-apply`。应用产物仍要经过普通单文件和全量
`translate-validate`。应用 receipt 与 result/manifest 进入打包 freshness 合同，策略或映射文件
变化会使旧全量 receipt 失效。混合正文、未识别的列表/页码结构、歧义交叉引用会留给普通
`translate`，本地程序不按年份或 DOI 猜书目边界。

Windows 下的批量替换、JSON 写入和正则处理应使用仓库已有的 UTF-8 脚本或可复用
脚本，不要拼接复杂的 PowerShell `python -c` 内联命令。若确需运行独立 Python 检查，
入口应设置 `PYTHONIOENCODING=utf-8`；仓库 CLI 会自动覆盖继承的 GBK 设置，并把该设置
传给子进程。

pipeline 的能力矩阵由 `pdf2epub/pipeline_policy.py` 维护。命令模块应使用该策略判断
实体、翻译 TOC、正文翻译和 polish 门禁，不要各自解析 `pipeline`/`mode`。

## 安全边界

仓库不硬编码内部项目 ID，不伪造 IDE 请求头，也不自动导出或冒用 ADC 凭证。任何需要账号授权的模型调用都应由用户在 Antigravity IDE 会话中完成。
# 动态术语记忆（可选）

默认关闭。需要将经 Reviewer 确认的新译名带入后续运行时，才配置：

```yaml
translation:
  dynamic_terminology:
    enabled: true
```

PDF `translate` 和 EPUB `translate-html` 会把动态术语作为稀疏、按单元命中的只读上下文交给正文 worker；
目录、元数据及 worker 的翻译权限不变。每个正文 worker 可选写一个 assignment-bound sidecar 提交术语候选，
候选在 Reviewer 批准并发布前不生效。默认 scope 是当前章节；worker 可明确提出 book scope，但只能依据自己
assigned 文件中的证据。Reviewer packet 会列出全书范围内命中该词的所有现存目标，逐一给出一致性决定；
只有 Reviewer 明确批准，book 词条才进入后续全书范围的上下文。启用时准备命令要求显式确认没有活动的
相关 Subagent 会话：

```text
uv run pdf2epub -c config.yaml translate --confirm-no-active-sessions
uv run pdf2epub -c config_epub.yaml html-prepare --confirm-no-active-sessions
```

`term-memory-publish --review <path>` 将相对路径按当前工作目录解析；最终路径必须位于对应书籍的
`output/<title>/` 工作区内。推荐使用仓库根目录起始的 `output/<title>/dynamic_terminology/review.json`。
动态记忆目录及其中的 packet、snapshot 和 operator attestation 也必须解析到书籍工作区之内；指向工作区外的
symlink/junction 会在写入前被拒绝。

完成当前波的正文 worker 并通过当前单文件校验后，按需只收集该波候选：

```text
uv run pdf2epub -c config.yaml term-memory-review-prepare --task translate --wave 1 --confirm-no-active-sessions
uv run pdf2epub -c config.yaml term-memory-publish --task translate --wave 1 --review output/<书名>/dynamic_terminology/review.json --confirm-no-active-sessions
```

省略 `--wave` 会收集所有当前有效候选。review prompt 指定 `dynamic_terminology/review.json` 的逐候选
决定和逐受影响目标的一致性决定；只有独立 Antigravity Reviewer 的决定经 publish 校验后，快照才成为后续运行的输入。
若某目标被决定为 `retranslate_required`，先修复译文；可运行普通单文件校验定位结构错误，但术语一致性门禁仍阻断时，
不要等待普通单文件校验通过，直接准备只读结构复核并交 Reviewer：

```text
uv run pdf2epub -c config.yaml term-memory-review-prepare --task translate --consistency-only-file chapter.md --confirm-no-active-sessions
```

`--consistency-only-file` 可重复指定。此模式对所选文件运行只读结构校验并核对冻结上下文，不写入
最终 validation checkpoint，也不要求先生成全书最终 validation receipt。独立 Antigravity Reviewer 完成一致性复核并 publish
后，运行 `translate --resume` 或 `html-prepare --resume` 刷新 scoped context；不要继续派发旧 handoff。源、目标和上下文哈希
未变化且已有当前校验的单元可复用。随后对待处理单元运行正式单文件校验，再运行全量校验。记忆快照不可原地编辑；后续批准会生成以父快照为基准的新快照。book entity 与 memory
同优先级，冲突会阻断；外部领域固定专名 > 书内实体固定专名 > 外部领域术语（高权重参考） > 书内实体术语 / 动态记忆。会话确认是操作者 attestation，
不能用过期 lease 文件推断会话已停止。
