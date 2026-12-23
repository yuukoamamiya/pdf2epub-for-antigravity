# arXiv 与本地 TeX

先按 [AGENTS.md](../../AGENTS.md) 核对来源和语言。此流程使用独立运行目录，
不执行 PDF 版面整理、论证简报、译后校对或 EPUB 构建。

## 准备

```text
uv run pdf2epub -c <配置> translate-arxiv <来源> --output-dir <运行目录>
```

需要指定入口时用 `--main-tex`。记录主文件、语言、`--unit-chars` 和实际运行目录。
按 `.pdf2epub/tex_subagent_prompt.md` 和 manifest [派发](../reference/dispatch.md)
`pending_units`。工作区 Subagent 仅写 `translated_tex_units/`，
保持 TeX 命令、环境、引用、公式和占位符，不修改 `source/`。

## 编译与恢复

```text
uv run pdf2epub -c <配置> translate-arxiv-validate --output-dir <运行目录>
```

编译通过后核对产物和 `validated_units`、`validated_target_sha256` 再交付。
失败保留现场，先查校验结果，恢复时给原准备命令加 `--resume`。

- 源快照须同时匹配旁置身份记录、规范化输入身份或内容指纹及源树 SHA-256。
  旧无记录快照仅当本地输入可用且文件树完全一致时可复用。
  来源已换或无法证明身份时用新运行目录，保留旧快照。
- schema 2 还要匹配源、布局、语言、主文件与分片参数，以及每单元源和已验目标哈希。
  连续恢复保留有效检查点。缺少目标哈希的旧记录重新派发和校验。
