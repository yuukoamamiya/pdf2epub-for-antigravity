# 用 Codex CLI 校对 Antigravity 译稿

如果已有原书和译本，想逐章对照、直接修订旧译并另存新版，请看[既有 EPUB 译本的对照校订](reference/epub-revision.md)。其中有可复制的单书任务指令。

适用于 PDF 翻译和高保真 HTML 流程的正文单元，包含拆分的 `.partN.md`。独立的元数据与目录翻译、
轻小说、TeX 和仅转换流程不在本阶段处理。PDF 翻译及 HTML/EPUB 新书模板默认开启论证简报和
外部校对。校对会向 Codex 服务发送书稿并消耗额度。若不希望发送，在单书配置顶层设置
`proofreading: {enabled: false}`，此时无需安装 Codex CLI。

## 交给 agy 的操作指令

在启用校对的书籍工作区，可以这样交代 agy 主代理：

> 按 [AGENTS.md](../AGENTS.md#译后校对) 处理本书。全量翻译校验通过后，按下文运行外部校对。只把有问题的文件
> 交给工作区 Subagent 核实修订。保留原有验证步骤，出现需要人工决定的报告时暂停。所有校验通过再打包。

agy 调用仓库命令，命令通过 [Codex CLI 非交互模式](https://developers.openai.com/codex/noninteractive/)
按单元发起独立审阅。无需给 agy 注册新模型或常驻 MCP 服务。Codex 输出 JSON 意见，
不能直接修改译稿。脚本不会自动打开 Antigravity 会话，也不会代替主代理选择修订人。

## 在实体提取时梳理论证脉络

单书 YAML 的 `translation.argument_map` 与 Codex 校对独立。新模板继承公共基配置的
`true`，可改为 `false` 关闭。适用于 PDF 翻译和高保真 HTML/EPUB，启用时需保留实体提取，
不能同时用 `--skip-entities` 或 `require_entities: false`。

按原流程运行 PDF 的 `extract-entities` 或 EPUB 的 `html-prepare`。工作区 Subagent 在读原文时
一并填写模板里的 `argument_map.units`。每个章节文件或分片各有一条，记录核心命题或材料用途
（`thesis`）、观点归属（`voices`）、概念定义及对举（`concepts`）、论证衔接（`links`）。
各项最多 400 字符，除命题外无依据可留空。非论证材料只需说明用途。

有多个提案时，运行 `extract-entities-aggregate`，交独立汇总员结合提案和已有简报梳理全书关系。
单批任务由原实体 Subagent 直接汇总。全书概述写入 `argument_map.overview`，最多 1200 字符。
运行 `extract-entities-validate`，通过后再准备正文翻译。已有工程首次启用需补齐简报，
以后增量更新只允许修改分配的单元和全书概述。每位译者和校对员只收到对应单元的简报。

## 配置 Codex 校对

确认可以向所用 Codex 服务发送书稿。运行时会发送文件名、单元原文、译文、语言、角色、
标题和本单元命中的术语。若有论证简报，还会发送本单元的简报。连续的 `.partN.md` 分片会附带
同一文件前后分片各最多 600 字符的原文。退修核对请求另附上轮未解决的问题及引文。
会消耗 Codex 账号额度。报告中含有摘录，应和书稿一起保存在本地。

1. 在 agy 使用的终端中检查 `codex --version` 和 `codex login status`。需要时运行 `codex login`。
   Windows 版本需在 PATH 上提供 `codex.exe`。客户端须支持下文的非交互参数。
2. 使用新模板时无须添加校对配置。需要自定义模型或轮次时，可在单书 YAML 中覆盖以下设置。
   不继承公共基配置时，写 `proofreading: {enabled: true}` 也会采用以下默认值。
3. 运行 `uv run pdf2epub -c config.yaml doctor`。它仅离线检查配置和可执行文件位置，
   不测试登录、模型可用性或额度。已有 PDF 工程若更改配置文件，按原有流程刷新受影响的校验收据。

```yaml
proofreading:
  enabled: true
  backend: codex_cli
  mode: review_only
  model: auto
  ignore_user_config: true
  reasoning_effort: high
  max_concurrency: 2
  max_revision_rounds: 2
  timeout_seconds: 900
```

默认 `ignore_user_config: true`，Codex CLI 跳过用户配置。设为 `false` 时，CLI 会读取
`~/.codex/config.toml` 中的服务提供方（provider）、代理（proxy）和模型（model）设置。
单书指定的模型优先于 CLI 默认模型。此开关不计入 `Options.policy()` 缓存键，
单独切换它不会使已有校对报告失效。

`model: auto` 省略模型参数，由 Codex CLI 选择默认模型。需要固定模型时填账号可用的模型 ID。
推理强度支持 `low`、`medium`、`high`、`xhigh`，须与所选模型兼容。并发范围为 1–6，
超时为每次请求 1–7200 秒。修订轮数为 0–10，设成 0 会将实质性问题直接交给人类。

## 运行与修订

先运行全量 `translate-validate` 或 `html-validate`。以下命令均从仓库根目录执行，
使用 EPUB 时将 `config.yaml` 换为对应书籍的配置。

```bash
uv run pdf2epub -c config.yaml proofread-prepare --resume
uv run pdf2epub -c config.yaml proofread-run --resume
uv run pdf2epub -c config.yaml proofread-validate --json
uv run pdf2epub -c config.yaml proofread-status --json
```

只有 `proofread-run` 启动外部 CLI。首次试跑可以在该命令加 `--file chapter_1.md`，使用
`pending_files` 中的真实文件名。其余文件仍须完成校对。重复准备与运行默认复用当前报告。
检查状态时不会派发任务、创建文件或刷新收据。

| 状态 | 主代理的操作 |
| --- | --- |
| `not_prepared` | 运行 `proofread-prepare --resume`，核对计划中的单元 |
| `pending` | 检查失败原因，恢复登录、额度或连接后运行 `proofread-run --resume` |
| `validation_required` | 运行 `proofread-validate --json` 生成全量校对收据（并在存在参考意见时写出 `proofreading/editorial-notes.md`） |
| `revision_required` | 从校验输出中提取每个文件的 `handoff` 交给独立的 Antigravity 工作区 Subagent |
| `blocked` | 核对原翻译清单、校验收据及文件哈希，先修复上游问题 |
| `passed` | 当前全量校对通过（如有 `advisory`/`minor`/未核验引文则记录在 `proofreading/editorial-notes.md`），继续其余检查与打包 |

运行命令成功只代表该批次执行完毕。校验命令在还有缺失报告或未处理的 `revision_required` 时返回非零。
工作区 Subagent 依据原翻译规则和当前单文件交接，检查原文、引文与建议，原子替换指定译稿，
不得改 `validated/`。先跑翻译的 `--file` 校验，再由主代理全量校验，重复以上四步。
默认允许两轮修订；超出修订上限仍未决的意见转为非阻断审校备忘写入 `proofreading/editorial-notes.md`。
同一输入反复校验不增加轮数。

## 退修和复核

校对员先区分作者主张、引述、反驳与让步，再检查否定、条件、量词和情态范围，核对概念对举、
指代和段间衔接。原文有意保留的歧义应保留，忠实等价的措辞差异不报错。

| 结果 | 处理 |
| --- | --- |
| `critical`、`major` | 改变原义或作者立场、漏译关键限定、妨碍理解等问题在修订上限内按编号定向退修；超出上限则转为审校备忘 |
| `minor` | 标点、空格等小错写入 `proofreading/editorial-notes.md`，不扣轮次，不阻断打包 |
| `needs_context` | 记录缺少的材料并写入 `proofreading/editorial-notes.md`，不阻断打包。OCR 疑误和版本异文分别标为 `ocr` 和 `variant` |

修订稿通过翻译校验后，原命令自动执行两次独立审查。整片盲审不接收旧意见。另一会话
逐项复核上一版未解决的编号，返回当前译文证据、理由和 `fixed`、`unresolved` 或
`needs_context`。两次请求不共享会话。核对失败时，重试可复用同一任务已完成的盲审。
复核遗漏编号或证据无效时保持待处理。两路分歧或无法唯一对应旧问题时转为审校备忘并记录在
`proofreading/editorial-notes.md`，新发现的实质性问题仍按轮次退修。只有轻微问题的文件不会触发第二次请求。

如需快速跳过某个当前仍处于 `revision_required`（或待补证/分歧）的单元，可在获得明确授权后使用以下命令。
`--report-sha256` 为可选项：省略时自动绑定当前报告哈希，显式传入时仍校验是否匹配当前报告。
仅接受个别问题时，追加可重复的 `--issue-id "<问题编号>"`。
严禁模型在未获明确人工授权的情况下自行跳过。

```bash
uv run pdf2epub -c config.yaml proofread-validate --file chapter_1.md \
  --accept-human-review --json
```

## 审计与恢复

所有校对产物位于 `output/<书名>/proofreading/`。准备阶段写 `manifest.json`，不复制整书正文。
执行阶段在临时工作目录调用 `codex exec`，通过标准输入传入单元数据，指定只读沙箱、
`--ephemeral` 和 `--no-subagents`，禁用 shell 工具与搜索，并以 `--output-schema` 约束结果。
仅当 `ignore_user_config: true` 时添加 `--ignore-user-config`，设为 `false` 只移除此参数。
不会把原始 CLI 诊断输出写入书籍日志。这些设置不等于离线运行。

每份 `reports/<任务哈希>.json` 必须匹配任务 ID、完成标志和问题格式。引文核验采用精确子串优先、
归一化模糊匹配兜底（折叠弯引号与 Unicode 破折号、合并空白、忽略首尾省略号并支持段内省略号顺序匹配）。
仅漏译可省略译文引文，仅增译可省略原文引文。结构合法但引文未核验的意见不会丢弃，而是在条目中标记
`quote_verified: false` 并汇总到 `proofreading/editorial-notes.md`。`blind` 和 `verification` 保存两路结果，
`open_issues` 记录问题编号、引文匹配行号（从 1 开始，最多列出十处）、`quote_verified` 和通过条件。
人工决定按问题编号绑定当前报告哈希，以最新状态和退修单为准。每完成一个单元即原子更新
`checkpoints.v2.json`，同一书目互斥执行。旧版校对报告保留，但无法证明逐项复核。升级后从
`proofread-prepare --resume` 重新校对。任务绑定源和目标字节、语言、标题、角色、单元术语、审核协议版本
与 JSON schema、模型和推理强度。调整提示词措辞、并发或超时不会触发重审。自动模型背后的服务端版本
变化无法从配置检测，需固定模型时请显式指定。

校验阶段在 `revisions/` 生成单文件修订交接；若存在 `advisory`、`minor` 或 `quote_verified: false`
条目，则在签发 `validation.json` 前原子写出 `proofreading/editorial-notes.md`。所有单元完成且无待修订的
`revision_required` 项时签发 `validation.json`。完整打包会重查当前证据，旧收据或残留报告无法代替校验。
`build-html-epub --allow-partial` 用于局部预览构建，跳过校对门禁。原语言 EPUB 保持原有流程。
