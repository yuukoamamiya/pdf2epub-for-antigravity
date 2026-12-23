# PDF 页面识别与复核

从 [PDF 流程](../workflows/pdf.md)进入。先检查 `doctor`、书名、源 PDF、`pages/ocr_progress.json`
和 `pdf_text_probe.json`，再决定新运行或恢复。`status` 的 `ocr_evidence` 标明证据等级。

## 选择证据

| 模式 | 判据 | 进入结构阶段前 |
|---|---|---|
| `single_ocr` | `ocr.secondary.enabled: false` | 忽略历史共识。异常页和人工选页须复核，其余正常页未经第二套验证 |
| `two_ocr` | `enabled: true` 且主次后端不同 | 要求两套完整页稿、当前共识、纠错全量校验 |
| `legacy_native` | 旧进度和逐页 sidecar 均为 `native_text` | 只读恢复旧证据，跳过视觉识别、共识和纠错 |

所有新 PDF 均使用视觉 OCR，包括可复制文字的扫描件。`pdf_text` 配置已删除，残留即报错。
probe schema 3 中 `classification` 和 `detected_recommendation` 仅作审计，
`recommendation` 固定为 `ocr_required`。不复用旧 probe 选择页面来源。

主 OCR 推荐 Chandra，也可按 [DeepSeek-OCR](../deepseek-ocr.md) 配成主用或次用。
只用当前注册后端，检查所选依赖。未知或退役的后端不能靠禁用开关绕过诊断。
次 OCR 只提供复核证据。OCR 服务接收页图，不用于结构判断或翻译。

## 识别与复用

```text
uv run pdf2epub -c <配置> ocr-pages --resume
```

- `title` 决定输出目录，`-i` 只替换输入。检查 PDF 后缀、`%PDF-` 和进度、probe、
  `input_original.pdf` 记录的身份。异书用独立目录。`--allow-source-change` 会使已有
  OCR、结构、脚注、润色和翻译证据失效，仅限明确要更换底本时使用。
- 双 OCR 在主 worker 启动前生成 `ocr_secondary_preflight.json`。按页数和
  `ocr.secondary.performance` 估算耗时，超过 `max_estimated_seconds` 时暂停，
  仅用户明确同意后使用 `--allow-slow-secondary`。恢复复用有效且后端匹配的次页稿和侧车。
- 对照 `pages/page_*.md`、`ocr_secondary/`、相应 `.ocr.json` 和 `ocr_consensus.json`。
  要求 `complete: true`、`failed_pages: []`。区分转录差异与版面切块粒度差异。
  只有共识规则改变且两套产物齐全时，离线重算，不调用识别服务。

```text
uv run pdf2epub -c <配置> ocr-consensus-rebuild
```

缺页、侧车缺失、源哈希或后端配置不符时回到识别阶段。旧双 OCR 报告缺少退化上标检查也要重算。

## 哪些页需要复核

- 双 OCR 按 `visual_review` 派发。实质差异、共同漏检抽查（默认每 20 页）、
  相对邻页密度异常等会触发复核。`auto_accept` 不另派。次 OCR 连续物理行可组成一个窗口。
- 单 OCR 按异常报告派发，包括把页面写成解说的情况。长稿疑似空白页只筛查至少 80 词
  或 400 个非空白字符的页稿。正文灰度低于 200 的像素比例须不高于 0.0005，
  全页墨迹至少 0.005 或边缘至少 0.0001 时仅提示。重复文本、无当前图像也只提示。
  不自动清空或依据语言猜错页。
- 两种模式均检查退化上标。有同页未配对定义支持时视觉复核，只有编号缺口时仅提示。
  不据此补引用、删行或改写公式。已有同源可信整页图可复用，PDF 改变须刷新。

```text
uv run pdf2epub -c <配置> ocr-correct --resume
```

手动指定页用以下准备命令。可重复添加，选择幂等。无 `--file` 的恢复保留原请求。

```text
uv run pdf2epub -c <配置> ocr-correct --file page_001.md
```

请求绑定 PDF、按数字排序的完整页清单和每页文本、侧车哈希。源变化后按当前清单重新指定。
存在 `manual_review_files` 或 `manual_review_selection_sha256` 时，即使收据损坏也不得退回原始页。
恢复保留可确认的页名，只有选择哈希却找不到页名时显式重选全部目标。

## 写入与验收

按 [派发规则](dispatch.md) 分发 `ocr-correct_worker_handoffs/`。只对照分配页图，
同名写 `ocr_corrected_pages/` 和 `ocr_correction_reviews/page_NNN.json`，
记录图像支持的转录或确证的原文例外，绑定源、目标与图像哈希。
不得覆盖 `pages/`、直接用次 OCR 替换主稿或擅自减少行数。不确定、缺审阅记录均阻断。

```text
uv run pdf2epub -c <配置> ocr-correct-validate --file page_001.md
uv run pdf2epub -c <配置> ocr-correct-validate
```

单页只写页检查点。需要纠错的运行必须全量通过，之后结构阶段才可读
`ocr_corrected_pages/validated/`。其余使用 `pages/`。切换来源或模式后重查插图、结构和脚注。

## 旧原生稿

旧 `use_text_layer` probe 仅是线索。确认进度 mode、backend、运行身份和逐页
`source_kind: native_text`、`coordinate_system: page_points` 一致。
即便当前启用双 OCR，也不读取旧共识。部分报告沿用 `single_ocr` 标签。
证据冲突先核对时间和源哈希，无法确定则人工核对。缺失 native 侧车时保留现场，
用旧版恢复或明确视为无原生证据，禁止用视觉 OCR 补齐并沿用旧决定。
