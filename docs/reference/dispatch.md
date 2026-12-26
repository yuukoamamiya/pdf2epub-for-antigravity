# 工作区 Subagent 派发

适用 [AGENTS.md](../../AGENTS.md) 的书稿任务。先查当前准备命令的父 manifest，
有 pending 或 review 才开工作区会话。没有分片计划的阶段按其专用 prompt 和清单执行。

## 每一波怎么开

以 PDF 正文为例。HTML 正文用 `translate-html`，其他任务按当前 manifest 替换 `--task`。

```text
uv run pdf2epub -c <配置> dispatch-plan --task translate --json
uv run pdf2epub -c <配置> dispatch-status --task translate --json
```

1. `dispatch-plan` 只读列出 `worker_ids`、波次、上限、原因和对应文件。
   查真实 IDE 活动会话、lease、当前校验和 `dispatch-status`。每波前和恢复后重查。
   按实际值传 `--wave-reason`、`--available-cap` 和 `--active-workers`。
   后者统计运行中的正文，另核对元数据和全局余量。
2. `assigned`、`claimed`、`running`、`active_same_assignment` 先接回或等待，
   冲突先核实。`completed` 和 `superseded` 不派发。工具不会启动模型或锁定 IDE 槽位。
3. 新开数不得超过 `new_worker_slots`、实际空槽、波次剩余额度和服务商临时上限。
   `subagent.batching.max_concurrency` 全局最多 6。普通波按配置，大单元最多 2，
   `extreme_unit` 独占 1。元数据最多一个，计入全局额度，不与极大单元重叠。
4. 每个不同 assignment 开独立新会话。同波按可用容量同时启动，资源不足分组并记录实际峰值。
   不得用旧会话串行代替可用并发。只有同一 assignment 的返修可续用原会话。
   等整波结果和主 Agent 验收才开下一波。完成后保留审计，确认会话终止再释放对应 lease。

## 如何看清单

- 父 manifest 的 `pending_files`、`batch_queue`、`chapter_groups` 用于调度、审计和恢复。
  `chapter_groups` 表示语义分组。实际会话数看 worker 清单，波数看 `dispatch_plan`。
- 只发送该 worker 的 prompt、manifest 与授权路径。`assigned_files` 界定读写范围。
  单章节用 `chapter_id`，多章节用 `chapter_ids` 和 `chapter_file_counts`。
  不附整书统计、其他批次、完整章节清单和审计快照。
- 按[术语规则](terminology.md)读取当前文件的稀疏上下文。正文、润色、脚注及实体分片
  使用各自清单。不得将父 prompt 当作跨任务授权，worker 也不能代为开下一批。

## 装箱与模型

按本地计划执行，不手调文件绕过预算。下表用于定位异常分组。

| 条件 | 边界 |
|---|---|
| 普通章节 | `max_files` 默认 5、上限 8。润色独立 `polish_max_files` 默认取 4 和文件上限的较小值 |
| 单元过大 | 单文件字节预算默认 30000，超过须独立。文件、token、字节和行数均须满足各自限制 |
| 相邻短章 | 按 TOC 连续合并，默认最多 3 章，均极短可到 6。合并 token 预算默认普通预算两倍 |
| 章内拆分 | 每章须先满足普通预算才可合并。不能跨过大章、已完成章或混合其他章的分片 |
| 特殊角色 | 书目、索引、注释、目录、广告、版权、封面等与普通正文隔离，默认彼此独立 |
| 极短特殊单元 | 仅 PDF chapter 模式显式启用 `pack_tiny_special_units` 时可在预算内彼此合包 |

HTML 在极大单元之间分别稳定收集普通波和大单元波，PDF 翻译与润色保持原顺序。
模型推荐先看 `task_models[task]`、`models[task]`，翻译再看 `models.translation`，
最后看 `models.default`。未配置时翻译推荐 `gemini-4-neon`，结构、脚注、润色、
实体和插图推荐 `gemini-4-helium`，其余继承。失效模型或旧会话按[恢复指南](recovery.md)处理。

## 限额与 429

`dispatch-record-failure` 用当前 worker、assignment 哈希、实际峰值和错误类型记录。
下面是单个 worker 遇到短时限速的示例，替换为实际参数。

```text
uv run pdf2epub -c <配置> dispatch-record-failure --task translate --worker-id <ID> --assignment-sha256 <哈希> --kind rate_limit --actual-peak-concurrency 1
```

`rate_limit` 和 `unknown_429` 有界退避，有服务端提示时记录 `--retry-after`。
`quota_exhausted` 记录 `--reset-at`，未知时保持人工阻断。可记录 `--temporary-cap`，
降低并发仍可能耗尽小时额度。

实际核对会话、lease、验证结果和可用额度后才记录恢复。`--reason`（默认 `operator_resume`）、
`--confirm-sessions-reconciled` 和 `--confirm-quota-available` 均为可选向后兼容标记，
传入结果会如实写入审计记录。

```text
uv run pdf2epub -c <配置> dispatch-resume --task translate --reason "<核实依据>"
```

此命令只记审计，不释放 lease、不重试网络请求、不验证稿件。仅派发当前待办。
