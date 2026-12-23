# PDF 转换与翻译

先按 [AGENTS.md](../../AGENTS.md) 检查输入。扫描件、可搜索 PDF 和混合稿走同一路径。
按[配置模板](../../config.yaml.example)设置书名、输入与 OCR。翻译还需源语言和目标语言。
只转换设 `pipeline: epub_conversion`，无需伪造相同语言。按配置安排[书目补全](../metadata-enrichment.md)。

## 1. OCR 与结构准备

按 [OCR 专题](../reference/ocr.md)识别。双 OCR、单 OCR 异常页或人工选页须先完成纠错和全量校验。
通过以下门禁后，目录和整页插图可并行准备，不必等目录树生成。两轨分别检查
`review_recovery.status`，只有 `reused` 可沿用对应语义决定。无候选仍要完成本地步骤。

```text
uv run pdf2epub -c <配置> check-ready --stage structure
uv run pdf2epub -c <配置> refine-prepare
uv run pdf2epub -c <配置> illustration-prepare
```

### 目录与标题

目录 worker 读取 `refine_subagent_prompt.md`、`toc_heading_candidates.json` 和
`toc_structure_review_manifest.json`。仅按授权证据逐页复核，写 `toc_tree.json` 和
`toc_structure_decisions.json`。每页有覆盖记录，每个候选有唯一处置。

- schema 2 每节点使用稳定唯一的 `node_id`，数组路径只表示位置。同父兄弟逻辑层级一致，
  不照抄 OCR 的井号深度。核对页码范围、父子关系、兄弟重叠和节点起始位置。
- 书名页与版权页提供作者和出版社。按内容标注 `notes`、`author_notes`、`bibliography`、
  `index`。版权或 CIP 用 `copyright`，题名、献辞和题词用 `frontmatter`。
  明确证据才用 `cover`、`metadata`。前言、导论与普通正文不写 type，保留页脚注处理。
  树顶层记录 `footnote_mode`，见[脚注规则](../reference/footnotes.md)。
- `boundary_info` 使用页稿一基行号，`start_line` 包含，`end_line` 和 `heading_end_line`
  不包含。可见标题用 `heading_action: bind` 指明开始与标题结束。保留行内标记、
  脚注和作者 ID。行内标题用精确 Markdown `heading_prefix`，不得按句号或长度猜。
- 只有布局确证漏题才用 `insert`，附 `heading_evidence_id` 和覆盖锚点的非空
  `heading_checked_range`。两处 bind 不能占同一源行。页中起章时前缀留给上一单元。
  父子同页起始时首子须标起始行，可见父题应更早，确证缺题的父 insert 可在首子 bind
  同行之前插入。仅分组的父节点可省略起始行，若有则不晚于首子。
- 复核所有 ATX 候选，包括 `## I`。已接受范围内未纳入 `toc_node` 的 ATX 须写原因。
  独立阿拉伯、罗马、中文数字逐项判为节点、正文、页码或页边装饰。
  夹在已接受数字标题间的数字判正文须说明理由。`numbering_label` 须附页、行和原文证据。
  仅当前精确 `page_number` 行决定可删除数字页码。位置或数值单独不足以删除。
- `navigation_visibility` 控制阅读目录。`auto` 仅隐藏明确的封面、版权、元数据、
  商品目录（`catalog`）、广告和原目录角色。按证据 `include` 或 `exclude`，不整类隐藏前置页。
  隐藏父项保留其后代与 spine。`container_only` 不新增正文标题。

### 整页插图

`pending_review` 时，插图 worker 按 `illustration_subagent_prompt.md`
仅核对候选及指定邻页，写 `illustration_decisions.json`。双 OCR 的候选存在性或版面冲突须复核。
仅 `full_page_insert` 可改变物理页序，`ordinary_illustration`、`blank_scan` 和 `body` 留在原位。

## 2. 结构合流与脚注

```text
uv run pdf2epub -c <配置> refine-validate --json
uv run pdf2epub -c <配置> illustration-validate
uv run pdf2epub -c <配置> illustration-apply
uv run pdf2epub -c <配置> refine-local --resume
```

第一条为只读预检。即使没有插图也生成空绑定。合流时核对目录和插图证据，
生成 `ocr_markdown/`、`tree_progress.json`、`pagination_map.json` 和标题规范化报告。
题末页码须有分页证据和起始页正文标题支持。保护已绑定标题和唯一 DOI。
`refine.unit_granularity` 默认 `leaf`，`top_level` 或正整数按深度合并，子标题仍参与导航。

现在按[脚注专题](../reference/footnotes.md)完成正式准备、分片复核与合并、校验、应用和结果审计。
预扫描不能代替单元绑定。零候选仍执行校验和应用。遇到问题先修上游，不能关掉脚注跳过。

## 3. 结构润色

所有 PDF 都须过这一关，包括纯转换和恢复的旧原生稿。

```text
uv run pdf2epub -c <配置> polish --resume
```

按[派发规则](../reference/dispatch.md)交付 `polish_worker_handoffs/`，
同名写入 `polished_markdown/`。核对 `refine_boundary_preview.json` 提示的分配边界。

- 只处理视觉换行、段落和块级结构。保留原字词、符号、数字、标题文字、顺序和每次出现。
  OCR 疑误退回纠错。单换行是软换行，空行分段，显式 `<br />` 才硬换行。
  不将后续正文拼入标题，不为排版给普通段落增加换行。
- 只读分配的前后投影，每侧最多 256 token。裁剪片段不能证明段落边界，不能复制到结果。
  可拼接未完正文，保留完整句、标题、列表、表格、图和脚注边界。
- 清除已确认的页眉页脚、印刷页码和人工 OCR 页码标记。唯一 TOC 同名行、已绑定标题、
  日期和正文编号不能仅凭位置删除。残留疑似装饰按[复核规则](../reference/recovery.md)处理。
- 连续长编号论述确认为普通段落后转义为 `17\.` 等，保留编号和顺序。真实列表保留列表。
  注释一号一条才可整理为列表，不给续文补号。定义和缩进续段不可拆开。
  普通上标、星号和匕首号保留，年份旁上标不自动判为版次。只有确证的脚注才改为引用。
- 脚注污染按[润色退回](../reference/footnotes.md#润色退回)处理。语义复核开启时，
  拆分粘连索引须显式 `clear` 侧车，含文件、版本、源/目标/上下文哈希、
  `reviewed_all: true`、`issues: []`、`reviewed_index_splits`。逐项给一基 `source_line`、
  递增的零基 Unicode 码点 `split_offsets` 和理由。不得改变缩进、页码或交叉引用。

worker 先只读自检。格式错误修后重试，语义问题保留目标与侧车报告主 Agent。
后两条由主 Agent 正式验收，单文件按实际文件名重复执行。

```text
uv run pdf2epub -c <配置> polish-validate --file <文件.md> --check-only
uv run pdf2epub -c <配置> polish-validate --file <文件.md>
uv run pdf2epub -c <配置> polish-validate
```

## 4. 原语言 EPUB

**纯转换**先检查 package，再构建原语言 EPUB，检查目录、段落、脚注和插图后结束。
不提取实体、翻译目录、校对或使用译文构建参数。

```text
uv run pdf2epub -c <配置> check-ready --stage package
uv run pdf2epub -c <配置> build-epub
```

**翻译模式**此时只运行上面的 `build-epub`，译文 package 检查留到最后。
原稿构建与翻译准备共同依赖已验润色稿，可用 `check-ready --stage translate-prep` 查看。
原稿检查发现问题时，回源阶段修复并重新验收、重建，再按当前哈希恢复翻译。
翻译直接使用 `polished_markdown/validated/`，不从 EPUB 再提取。

## 5. 实体、译名和正文

先按[术语专题](../reference/terminology.md)完成实体提取、必要的汇总和校验。
运行目录准备后，独立工作区 Subagent 写 `toc_translation_result.json`，再运行校验。
本地从不可变的 `toc_tree.json` 合并生成 `toc_tree_translated.json`。
正文 worker 不得修改目录。完整门禁通过后才能准备正文。

```text
uv run pdf2epub -c <配置> translate-toc
uv run pdf2epub -c <配置> translate-toc-validate
uv run pdf2epub -c <配置> check-ready --stage translate
uv run pdf2epub -c <配置> translate --resume
```

检查父 manifest 的待办、装箱与波次。按 `worker_handoffs/` 将同名译文写入 `translated/`。

- 全书轮廓只作方向参考。按本文件 `toc_heading_contexts` 逐字使用已验译名，
  第一个匹配标题无需是物理首行。不得另译、添加“续”标题或为 `container_only` 造标题。
  后续 part 的 `preceding_context` 只帮助衔接指代和语气，不翻译、不复制。
- 保留标题层级、公式、表格、图片链接、脚注、转义编号和短行。人名地名首次出现附原文，
  古希腊语附原文与拉丁化拼写，拉丁语附原文。首次以授权单元和已有上下文为据。
- 参考文献保留作者、书名、年份、版次、页码、标识符和标点。索引保留条目数、缩进层级、
  续排、页码范围和交叉引用。不把末尾普通标签升级为标题。仅高置信单一末尾误标可用
  `--fix-reference-heading`。数字丢失、改写或重排一律返修。
- 普通中文正文须通过目标语言审计，长段未译、中文密度不足、敷衍或拒答均阻断。
  书目和索引免密度检查，仍检查数字和拒答。不能因尾注较多改角色逃避校验。

### 可选的受控书目和索引

仅显式配置 `translation.special_units.bibliography` 或 `index` 为 `controlled` 时适用。
检查 `special_pending_files`。逐件准备，交 worker 填 JSON，再应用。索引将两处类型换成 `index`。

```text
uv run pdf2epub -c <配置> special-unit-prepare --kind bibliography --file <文件.md>
uv run pdf2epub -c <配置> special-unit-apply --kind bibliography --file <文件.md>
```

书目只译标题，索引按条目 ID 映射术语。混合正文、边界或交叉引用不清走普通流程，
不得按 DOI、年份猜边界或用词表回填。应用后仍要完成下列验收。

## 6. 验收与交付

```text
uv run pdf2epub -c <配置> translate-validate --file <文件.md> --check-only
uv run pdf2epub -c <配置> translate-validate --file <文件.md>
uv run pdf2epub -c <配置> translate-validate
```

第一条用于 worker 自检。主 Agent 核对单文件标题绑定和正式 checkpoint，再跑全量。
未完文件保留 pending，`--final` 可强制检查全书清单。通过后按配置完成[译后校对](../proofreading.md)。

```text
uv run pdf2epub -c <配置> check-ready --stage package
uv run pdf2epub -c <配置> build-epub --only-translated
```

核对译名、导航层级和锚点、脚注往返、图表和实际成品。原语言收据不能证明译本已交付。
`--translated` 同时构建带语言标记的原稿和译稿。需要依次重建两个正式版本时可用
`bash scripts/build_all_epubs.sh config.yaml`，仅限翻译模式。

生产中仅清理已有译文页边装饰时，用 `repair-page-furniture` 快照后分配局部候选窗口，
worker 只删确证装饰，保留疑项和无候选文件。通过 `repair-page-furniture-validate` 后重查
当前校对和构建要求。用户另行授权的旧 EPUB 格式修复见[维护指南](../maintenance.md#既有产物格式修复)。
