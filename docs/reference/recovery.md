# 中断、失效与人工复核

适用于 [AGENTS.md](../../AGENTS.md) 所列书稿任务。先保留已写文件、上次成功副本、
失败证据和会话状态。恢复目标是让当前输入与实际结果重新通过验收。

## 先查再派

1. 运行 `status --json`，检查最早阻断、`review_gates` 和当前阶段报告。
   `current` 与 `reachable` 都要核对。`doctor` 用来排查配置和环境。
2. 核对真实会话、lease 和已写目标。超时、服务端错误、输出截断、旧模型不可用时，
   先做对应单文件和适用的全量校验。429 另按[派发规则](dispatch.md#限额与-429)记录。
3. 对支持恢复的准备命令加 `--resume`，其他阶段按专用流程重新准备。
   核对新 manifest 的 `pending_reasons` 和实际待办。只给未完成任务开新会话，
   使用当前可用的继承或默认模型。不要反复重试失效的旧会话标识。
4. 重做受影响的正式校验、apply 和构建。校验未通过的现有文件可作复核依据，
   不能凭文件非空、旧成功报告或准备成功判断完成。

PDF 润色和翻译可先只读预览，翻译预览也会列出就绪门禁。不写新交接。

```text
uv run pdf2epub -c <配置> polish --resume --dry-run
uv run pdf2epub -c <配置> translate --resume --dry-run
```

## 怎么解读 pending

| 原因 | 处理 |
|---|---|
| `version_only` | 投影内容相同，仅版本变化。正常恢复自动前滚，不重译 |
| `receipt_missing`、`checkpoint_invalid` | 先验证已有文件和当前输入，缺收据本身不要求重译 |
| `target_missing`、`fresh_run` | 核对真实输出和活动会话，按最新任务补齐 |
| `projection_bytes_changed`、`context_changed` | 读取受影响的精确单元投影，按新交接复核 |
| `source_changed`、`review_reopened` | 对改变的源或重开的复核任务重新派发 |

`--refresh-checkpoints` 只能用于内容不变的版本前滚。投影字节变化时走正常准备和校验。
旧 manifest 缺少单元哈希，无法证明局部可复用时按程序要求扩大复核。
不得手算哈希盖章或编辑验证 JSON。

## 从哪个阶段恢复

- **页源与结构**。缺 sidecar、来源或哈希冲突、地址不唯一先查[OCR 证据](ocr.md)。
  更换 PDF、OCR 模式、目录或插图后重查受影响的结构决定、插图 validate/apply、
  `refine-local --resume` 和[脚注](footnotes.md)。不要套用旧决定。
- **脚注和润色**。旧语义侧车或边界投影过期，先 `polish --resume` 刷新并复核，
  再正式验证。只同步版本链可证明的唯一精确块，其他项交 scoped worker。
  文件级脚注变化摘要只供参考，须匹配源和已有译稿，不自动改译文。
- **实体、目录与正文**。重查受影响的实体、译名与投影。先验证旧目标再恢复。
  局部标题绑定失败只返修相应单元。
- **HTML 与轻小说**。旧 HTML 清单缺少 `mapping_sha256` 时，用原语言选项运行
  `uv run pdf2epub -c <配置> html-prepare --resume`，核对新清单和待办，再运行
  `uv run pdf2epub -c <配置> html-validate`。若仅缺全量收据，先做全量校验。
  轻小说续做时若连续注音的底字提取发生变化，按[小说流程](../workflows/novel.md)
  重新准备并复核失效单元。已交付的书不自动补跑。
- **校对**。旧报告不直接授权交付。按[退修流程](../proofreading.md#退修和复核)
  重新验稿和复核。意见接受必须绑定当前报告哈希与真实人工决定。
- **打包**。按 `package.targets` 查看每个目标的种类、路径与收据。译本缺失不能由原稿抵消。
  历史无收据 EPUB 可能标为 legacy 或 `no build receipt`，不可据文件名断言语言或最新构建。

## 复核与人工决定

| 状态 | 谁处理 |
|---|---|
| `retry_required` | 工作区 Subagent 按清单修明确错误（缺件、`invalid` 结构/内容/语法错误等） |
| `review_required` | 非阻断启发式提示（`bilingual_output`、`polish_page_furniture`、`polish_paragraph_fragmentation`、`polish_unique_toc_label_removed`）；仍写入报告并供复核，但不阻断 `validated/` 与 `all_passed`，也不阻断 `--resume` |
| `human_review_required` | 适用于非启发式流程的升级项（如脚注/尾注人工裁定）；停止自动重试并向人类说明证据和待选行动 |
| `safety_blocked`、拒答、结构损坏 | 隔离并修复，禁止作为可接受警告放行 |

`review_escalation.json` 独立记录信号、证据、次数、状态和人工决定。重建 manifest 不重置次数。
同证据的单文件校验紧接全量汇总不重复扣次，持续未决按对应阶段预算升级。
信号解决后标记 `resolved`。不要用反复运行校验替代复核。

上述四类 Markdown 启发式提示以及已耗尽轮次的 `polish->footnote` 回流均按非阻断提示处理：
`polish --resume` 与 `translate --resume` 会打印警告并继续执行，无需添加
`--retry-after-human-review` 或 `--allow-review-warnings`。

以下两种命令仅用于仍需要显式人工授权的场景（例如在已耗尽轮次的 `polish->footnote` 回流后
明确授权再重开一轮计数，或针对非启发式复核项做人工放行）。以 PDF 润色为例，翻译对应
`translate` 和 `translate-validate`。这两个选项不能互相替代，严禁模型在未获明确人工授权时自行添加。

```text
uv run pdf2epub -c <配置> polish --resume --retry-after-human-review
```

授权再试只重开一次复核机会（对 `polish` 也会重置回流轮次计数）。明确接受合法例外后才可用下列
校验标记解决。不得用于缺件、哈希冲突、拒答、`target_language_blocked` 或其他硬错误。

```text
uv run pdf2epub -c <配置> polish-validate --allow-review-warnings
```

## 保护成功版本

`--check-only` 不写回规范化结果、报告、checkpoint 或 `validated/`。
正式单文件成功可以保留复用证据，不能把失败的全量验收变为通过。
检查 CLI 报告的 `scratch/<task>/invalid_outputs/` 隔离路径。旧成功字节在
`previous_validated/`，全量通过后退出清单的副本移入 `retired_validated/`。
保留这些恢复资料，按最新证据重新签发全量结果。
