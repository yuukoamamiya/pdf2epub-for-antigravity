# 用 Codex CLI 校对 Antigravity 译稿

适用于 PDF 翻译和高保真 HTML 流程的正文单元，包含拆分的 `.partN.md`。独立的元数据与目录翻译、
轻小说、TeX 和仅转换流程不在本阶段处理。默认关闭，无需安装 Codex。

## 交给 agy 的操作指令

在启用校对的书籍工作区，可以这样交代 agy 主代理：

> 按 AGENTS.md 处理本书。全量翻译校验通过后，按第 0.4 节运行外部校对。只把有问题的文件
> 交给工作区 Subagent 核实修订。保留原有验证步骤，出现需要人工决定的报告时暂停。所有校验通过再打包。

agy 调用仓库命令，命令通过 [Codex CLI 非交互模式](https://developers.openai.com/codex/noninteractive/)
按单元发起独立审阅。无需给 agy 注册新模型或常驻 MCP 服务。Codex 输出 JSON 意见，
不能直接修改译稿。脚本不会自动打开 Antigravity 会话，也不会代替主代理选择修订人。

## 配置

确认可以向所用 Codex 服务发送书稿。运行时会发送文件名、单元原文、译文、语言、角色、
标题和本单元命中的术语。会消耗 Codex 账号额度。报告中含有摘录，应和书稿一起保存在本地。

1. 在 agy 使用的终端中检查 `codex --version` 和 `codex login status`。需要时运行 `codex login`。
   Windows 版本需在 PATH 上提供 `codex.exe`。客户端须支持下文的非交互参数。
2. 在书籍 YAML 中加入以下配置。只写 `proofreading: {enabled: true}` 也会采用以下默认值。
3. 运行 `uv run pdf2epub -c config.yaml doctor`。它仅离线检查配置和可执行文件位置，
   不测试登录、模型可用性或额度。已有 PDF 工程若更改配置文件，按原有流程刷新受影响的校验收据。

```yaml
proofreading:
  enabled: true
  backend: codex_cli
  mode: review_only
  model: auto
  reasoning_effort: high
  max_concurrency: 2
  max_revision_rounds: 2
  timeout_seconds: 900
```

`model: auto` 省略模型参数，由 Codex CLI 选择默认模型。需要固定模型时填账号可用的模型 ID。
推理强度支持 `low`、`medium`、`high`、`xhigh`，须与所选模型兼容。并发范围为 1–6，
超时为每单元 1–7200 秒。修订轮数为 0–10，设成 0 会将所有有问题的报告直接交给人类。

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
| `validation_required` | 运行 `proofread-validate --json` 生成全量校对收据 |
| `revision_required` | 从校验输出中提取每个文件的 `handoff` 交给独立的 Antigravity 工作区 Subagent |
| `human_review_required` | 已达到修订上限，暂停自动修订，请人类决定 |
| `blocked` | 核对原翻译清单、校验收据及文件哈希，先修复上游问题 |
| `passed` | 当前全量校对通过，继续其余检查与打包 |

运行命令成功只代表该批次执行完毕。校验命令在还有缺失报告、修订项或人工决定时返回非零。
工作区 Subagent 依据原翻译规则和当前单文件交接，检查原文、引文与建议，原子替换指定译稿，
不得改 `validated/`。先跑翻译的 `--file` 校验，再由主代理全量校验，重复以上四步。
默认允许两轮修订，第三次仍有问题即转人工。同一输入反复校验不增加轮数。

若人类确认某份当前报告的全部意见均无需改稿，使用该报告的完整 SHA-256 和真实决定编号。
只接受其中一部分时，应先修订其余问题再重审。不得由模型自行生成决定编号放行。

```bash
uv run pdf2epub -c config.yaml proofread-validate --file chapter_1.md \
  --report-sha256 "<当前报告的 report_sha256>" --human-decision-id "<人工决定编号>" --json
```

## 审计与恢复

所有校对产物位于 `output/<书名>/proofreading/`。准备阶段写 `manifest.json`，不复制整书正文。
执行阶段在临时工作目录调用 `codex exec`，通过标准输入传入单元数据，指定只读沙箱、
`--ephemeral`、`--ignore-user-config`、`--no-subagents`、禁用 shell 工具与搜索，并以
`--output-schema` 约束结果。不会把原始 CLI 诊断输出写入书籍日志。这些设置不等于离线运行。

每份 `reports/<任务哈希>.json` 必须匹配任务 ID、完成标志和问题格式。每条意见必须有原文和译文
中实际存在的连续引文，仅漏译可省略译文引文，仅增译可省略原文引文。程序验证引文和结构，
语义判断由复核者负责。每完成一个单元即原子更新 `checkpoints.json`，同一书目互斥执行。
任务绑定源和目标字节、语言、标题、角色、单元术语、审核协议、模型和推理强度。并发或超时调整
不触发重审。自动模型背后的服务端版本变化无法从配置检测，需固定模型时请显式指定。

校验阶段在 `revisions/` 生成单文件修订交接。只有全部单元通过或得到明确的人类接受后才签发
`validation.json`。每次打包重查当前证据，旧收据或残留报告无法代替校验。启用时连
`build-html-epub --allow-partial` 也必须通过校对。原语言 EPUB 保持原有流程。
