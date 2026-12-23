# 轻小说 EPUB

先按 [AGENTS.md](../../AGENTS.md) 核对配置和输入。确认用户选择小说流程。
需要保留原 XHTML 排版的普通电子书走[高保真流程](epub.md)。
按配置安排[书目补全](../metadata-enrichment.md)。本流程不启用 PDF 润色、论证简报和 Codex 校对。

## 准备与翻译

```text
uv run pdf2epub -c <配置> translate-novel -i <输入.epub>
```

检查 `novel_units/`、prompt、manifest 和 `pending_files`。
按[派发规则](../reference/dispatch.md)将任务交给工作区 Subagent。
按清单把正文写入 `translated_novel/`，元数据写入 `translated_metadata.json`。
保持作者、出版社、插图标记、段落边界和顺序，不重新编号或合并单元。

## 验收与交付

```text
uv run pdf2epub -c <配置> translate-novel-validate
uv run pdf2epub -c <配置> build-novel-epub
```

校验失败停在第一条。保留现有目标，按[恢复规则](../reference/recovery.md)核对报告后
使用原准备命令加 `--resume`。只修待办，再全量校验。成功后核对成品路径、正文顺序和插图。
