# PDF 脚注与尾注

在 [PDF 结构合流](../workflows/pdf.md) 后执行。准备读取实际 `tree_progress.json` 和页面证据。
可提前用 `footnote-prepare --scan-only` 扫描版面，之后仍须正式准备以绑定单元。
不根据旧决定、引用数量或正文外观跳过本阶段。

## 模式与准备

新配置显式保留 `footnotes.mode: auto`，TOC worker 在树顶层写 `footnote_mode`。
`footnotes` 处理页底注和内嵌 Notes，`endnotes_only` 跳过页底扫描但仍归一化并审计尾注。
显式配置覆盖 TOC。仅确认纯尾注且用户明确不需要处理时可选 `disabled`，
它同时停用两类归一化。检查冲突警告，已有 Markdown 链接仍须验收。

```text
uv run pdf2epub -c <配置> footnote-prepare
uv run pdf2epub -c <配置> footnote-review-summary --json
```

第二条只估计复核工作量。默认 `auto_accept: true`，只派异常区域。需要全部复核时用
`--review-all` 或配置 `auto_accept: false`。核对下列文件。

| 文件 | 核对内容 |
|---|---|
| `footnote_candidates.json` | 页面来源、证据模式、侧车哈希、区域、漏检候选和页数 |
| `footnote_visual_audit_manifest.json` | 待审区域、bbox、原因、块、页图与裁剪图 |
| `footnote_subagent_manifest.json` | 状态、候选、任务、分片、单元上下文、尾注歧义数 |
| `footnote_review_packet.json` | 必须匹配 manifest 哈希。保留邻页窗口、两套适用侧车、整页与缺口图 |

完整候选报告用于审计，Reviewer 读取指定 packet 和证据。有 `worker_handoffs` 时，
按[派发规则](dispatch.md)分波。每片把 `assignment_sha256` 原样写入自己的 `decisions.json`，
不得写总文件。所有片完成后才合并。无分片时按父清单写入，跳过合并。

```text
uv run pdf2epub -c <配置> dispatch-plan --task footnote --json
uv run pdf2epub -c <配置> footnote-merge
```

## 视觉决定

1. 检查每个区域和其中每个待审块。角色区分脚注起始、续文、定义、引文、书目与正文。
   `review_required` 仍阻断。已有高置信接受项要改变角色、key 或标记时须显式 `override: true`，
   写明证据，不能把普通待审角色确认当成推翻已有决定。
2. 目录、注释、书目、索引、作者注、广告、版权及装饰性前置页等特殊单元不抽页脚注。
   与正文共页按 `boundary_info` 行界过滤，边界不明保守排除整页。前言和导论按正文。
3. 结合编号、块间距、左右对齐、上下文、字体字号与页底带相交范围。原生稿也不能单凭
   数字开头或位置判脚注。窄栏、邻表、边界冲突、无编号续文、重叠、双 OCR 分歧、
   `audit_candidates` 和 Text 行首数字上标按清单逐项核图。
4. 清晰连续区域可本地接受。`suppressed_continuation_candidates` 仅提供上下文。
   上一页只看最后一个物理脚注作为续文来源。对比正文与脚注两种解释，核对列宽、字体、
   间距、句尾和词义。行内上标通常支持正文，不能排除有独立证据支持的断词续注。
   不凭编号唯一或语义接近搬动文本。允许“正文 → 上一注续文 → 新注”。
5. 上一注断词连字符或开放括号触发的页首召回仅供复核。`continuation_reviews` 要核对
   指定的相邻页图，明确恢复续文和所属 key，或以图像确认 `truncated_source_exception`、
   `confirmed_not_a_footnote`。普通 `footnote_start` 不能代替结论。
   末页只可确认底本截断或合法连字符。缺图、键或结论时停下。

逗号、冒号或分号结尾只提供线索。用 `expected_notes` 的 `candidate_refs` 核实来源物理页
最后一条脚注及相邻 part 的页界，不能按定义最后被放置的文件推断来源。
跨三页及以上且关联明确时复核整条链及交错新注，不截为固定两页。

### 同一 OCR 块混有正文和脚注

按精确地址提交一条 `role: body`、`override: true` 的决定，在 `segments` 中逐段列出
角色和原文 `text`。每段须在该块中唯一且互不重叠。移动段附所属 key，起始定义保留
`marker_label`。校验按源位置排序，只移确认的片段，其他正文留在原处。
同地址不可再交整块脚注决定。摘录重复、标记冲突或无法唯一映射时对照页图修正再验，
不得直接编辑派生稿。

### 标记及次 OCR 独有候选

数字、全角数字、上标数字和 ① 至 ㊿ 映射为数字 key，原始显示标记单独保留。
星号、匕首号和显式上标字母各有独立 key，字母区分大小写。不从裸 `a)`、乘号、
强调或普通首字母推断脚注。只在确认定义后转换上标。跨栏或同号多处时须提供包含
目标标记、能唯一定位的 `marker_context`，不得取最后一个匹配。

`secondary_only_candidates` 连续物理行组成一个窗口，`block_indices` 和 `block_span`
记录范围。只引用首行 `block` 一次。视觉确认后给出 `page`、`source: secondary`、
`block`、`role`、`key`、最终可见 `text`、目标 `source_file`、置信度及 `primary_disposition`。

- `absent` 表示主 OCR 确实遗漏。
- `remove` 表示主稿有重复内容，须同时指定 `primary_block` 或 `primary_blocks`。
- 缺少证据或目标不唯一时返修，不能静默追加或放行警告。

## 尾注作用域与歧义

- 按 TOC 与实际单元匹配章标题。显式 `## Notes` / `## Note` 跨 part 时按逻辑章合并证据。
  纯文本标题须独立成段、1 至 120 字符、无标记或定义前缀和句末标点，
  与标题变体精确匹配。页眉和多义标题不切换作用域。
- 先匹配本章。无本地定义时只允许唯一有同键定义的祖先，禁止借用其他章节。
  章内单定义可供多次引用，多定义按出现顺序配对。重复键缺章界、引用多于多个定义、
  祖先不唯一、定义缺正文范围或引用无定义时停下修正结构，重新准备、校验和应用。
- 重复键使用 `fnc-<scope>-<key>` 和必要的 `-oN` 后缀，不显示内部编号。
  双编号仅在内层不小于外层且正文确有该引用时取内层，避免把年份当注号。
  符号或字母尾注仅接受明确 Notes 中显式上标定义与正文显式上标配对。
- 定义可有无序列表前缀。文件开头、空行、标题或完整句子后的 `N.`、`N)`、`N：`
  等由本地处理。前行未闭合时按清单判定，不能把日期、页码或多行引文直接拆成新注。
  保持续段、列表、引文、表格与公式的块边界。
- `endnote_ambiguity_count` 非零时逐项读取 `endnote_definition_ambiguities.json`。
  按任务范围填写 `endnote_definition_decisions.json`，schema 2 精确绑定
  `file / line / kind / column / key`。`line` 列号为 1，`inline` 为上标首数字的一基位置。
  只能选 `definition` 或 `continuation`，不共享不同位置的决定。

## 校验、应用和结果审计

```text
uv run pdf2epub -c <配置> footnote-validate
uv run pdf2epub -c <配置> footnote-apply
```

1. 即使无候选也执行两条。合法空阶段核对 `not_applicable` 短路收据和候选报告哈希。
   有决定时核对 `footnote_decision_validation.json` 有效且为 `validated` 或明确无需人工复核。
   有尾注歧义还须查 `endnote_definitions.valid` 和 `endnote_definition_validation.json`。
2. apply 重新比对来源、候选、有效决定集和证据，不代替 validate。仅移动确认的
   `footnote_start`、`footnote_continuation`、`footnote_definition`。
   按完整 `unit_id` 归并，按物理页序接续。引文、书目和正文保持原位。
3. 检查 `footnote_result_audit.json` 的残留上标、编号缺口、疑似遗漏或截断、
   误吞标题和物化结果。两种适用模式都须无未决项。需要补证就重跑 prepare，
   按 `result_audit_reviews` 的 `task_id`、`evidence_sha256` 和指定页图逐项复核，
   再校验和应用。确认是脚注时还须在普通 `decisions` 中提供同页、来源和块的决定，
   并确认该候选实际进入应用计划。非脚注例外只覆盖指定 occurrence。同文或同号不得共用。
   有精确页界或 section 变化才将降序编号视为重启。边界不明须复核。
   疑似吞入的标题须与同页已复核标题范围唯一相交才算确证，否则核图，不能自动移出。
4. 只有 `footnote_normalization.json` 有效、状态通过且所有依赖仍匹配，才能消费
   `footnote_normalized/`。失败保留最后成功版本。旧基线可辅助准备修复，不能据此打包。
   决定变化从 validate 重做，源、映射、侧车或上下文变化先 prepare，保留旧决定作证据。
   packet 缺失或哈希不符也须重新准备。合同升级本身无需重新 OCR。
5. EPUB 按每个源引用的 occurrence 核对目标、回链与作用域。引用消失、未链接、
   跳错定义，或分隔线上方裸数字上标与下方同号定义疑似漏链时阻断，回查结构。

## 润色退回

干净分片通常免写 `polish_footnote_reviews/` 侧车。发现粘连或跨页污染则按当前清单写
`status: issues`，回到视觉任务。精确任务已有当前有效的非脚注、合法截断或转交润色裁定时，
按正式审计收敛。`polish_semantic_unmapped` 先修无法唯一定位的摘录，其他已定位项可继续。
侧车格式或覆盖失败仍全局阻断。由原 Reviewer 提供在润色输入、原始结构稿和主 OCR 块
中都能唯一定位的 `source_excerpt`。目标摘录仅辅助定位，次 OCR 不替代主稿来源。
摘录修正后直接重跑准备。真实哈希过期则先用 `polish --resume` 刷新复核。

同一证据重复校验不计新轮。最多两轮脚注准备、校验、应用和 `polish --resume`。
超过后遵循[人工恢复](recovery.md)，不可删除 manifest 重置计数。
