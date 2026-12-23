# pdf2epub

pdf2epub 配合 Antigravity 翻译电子书，也能把扫描版 PDF 整理成可重排的 EPUB。Antigravity 工作区子代理负责翻译，本地工具负责拆分、校验和打包。

## 有哪些功能

- 将 **PDF** 转成原语言或译文 EPUB。通过 OCR 识别页面，整理目录、段落、脚注和插图。
- 翻译 **EPUB、MOBI、AZW3** 的正文、目录和书目信息，尽量保留原书的排版、图片和链接。
- 用术语表统一译名，中断后可接着翻译。PDF 和 EPUB 翻译模板默认开启[全书论证简报和 Codex CLI 校对](docs/proofreading.md)。
- 另有轻小说 EPUB 和 arXiv / 本地 TeX 的翻译流程。

## 初始化配置

安装 Python 3.11 或更高版本和 [uv](https://docs.astral.sh/uv/getting-started/installation/)。用 Antigravity 打开项目根目录，确认可以使用工作区子代理（Subagent），然后在项目终端安装依赖。

```bash
uv sync
```

**第一本书建议选 EPUB**，可以省去 OCR 服务配置。下面以英文 EPUB 翻译成中文为例。

1. 在项目根目录创建 `input/` 文件夹，把书放进去，例如 `input/Alice.epub`。
2. 将 [config_epub.yaml.example](config_epub.yaml.example) 复制为 `config_epub.yaml`，与 [config.base.yaml](config.base.yaml) 放在同一目录。
3. 按实际书名、文件路径和语言修改以下字段。其他设置保留默认值。

```yaml
base: config.base.yaml
pipeline: html
title: "Alice"
input_epub: "input/Alice.epub"
translation:
  source_language: English
  target_language: Chinese
```

**校对会把原文、译文和相关上下文发给 Codex 服务。** 请先安装 Codex CLI 并运行 `codex login`。不需要外部校对时，在单书配置顶层加上 `proofreading: {enabled: false}`，即可省去安装和登录。论证简报可在 `translation` 下用 `argument_map: false` 单独关闭。

如果使用 **PDF**，请将 [config.yaml.example](config.yaml.example) 复制为 `config.yaml`，填写 `title`、`author`、`input_pdf` 和翻译语言。运行前确认 Chandra 服务地址，或按 [DeepSeek-OCR 配置指南](docs/deepseek-ocr.md) 接入自己的服务。OCR 会向所选服务发送页图。

## 翻译第一本书

先在项目根目录检查配置和输入文件。

```bash
uv run pdf2epub -c config_epub.yaml doctor
```

检查通过后，把下面这段话发给 Antigravity 工作区里的 Agent。

> 请先阅读 AGENTS.md，按 config_epub.yaml 的配置把这本书翻译成中文。完成术语提取、正文和目录翻译，按配置完成论证简报和校对，校验通过后生成 EPUB，并告诉我成品路径。

翻译完成后，在 `output/Alice/` 中找到译文 EPUB。文件夹名称取自配置中的 `title`。

如果翻译中断，保留 `output/` 里的文件，在同一工作区发送下面的续译请求。

> 请按 AGENTS.md 检查 config_epub.yaml 对应书籍的进度，复用已通过校验的译文，继续完成剩余工作。

使用 PDF 时，将上面命令和提示中的 `config_epub.yaml` 换成 `config.yaml`。
