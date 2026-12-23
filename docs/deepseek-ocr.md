# DeepSeek-OCR 配置指南

只使用 DeepSeek-OCR 时，准备一个支持图像输入的 OCR 服务，按下面的单引擎示例配置即可。
已有 Chandra 服务且希望比较两个引擎的结果时，使用双 OCR 示例。公共模板默认只运行 Chandra。

## 准备服务

项目的 `uv sync` 安装客户端。模型权重和 vLLM 由服务端管理，使用托管服务的读者无需安装它们。
服务须支持 OpenAI 兼容的 `POST /v1/chat/completions`、PNG data URL 和所选 OCR 模型。
普通 DeepSeek 对话服务的密钥本身不能提供这些能力。远程服务会收到整页图像，请确认有权发送，
使用可信的 HTTPS 地址，并在运行前检查主、次引擎各自的地址。

本机部署可在独立的、支持 vLLM 的 GPU 环境中按
[vLLM 官方 DeepSeek-OCR 指南](https://github.com/vllm-project/recipes/blob/main/DeepSeek/DeepSeek-OCR.md)
安装服务端，再启动第一代模型。下面的命令只监听本机。

```bash
vllm serve deepseek-ai/DeepSeek-OCR \
  --host 127.0.0.1 --port 8000 \
  --logits_processors vllm.model_executor.models.deepseek_ocr:NGramPerReqLogitsProcessor \
  --no-enable-prefix-caching --mm-processor-cache-gb 0
```

使用上述处理器时可在 `deepseek` 下加 `vllm_ngram: true`，按官方示例抑制重复输出。
其他兼容服务默认不发送这个 vLLM 扩展。模型名必须匹配服务端公布的名称。
若服务已部署 [DeepSeek-OCR-2](https://github.com/deepseek-ai/DeepSeek-OCR-2)，可使用它公布的模型名，
例如 `deepseek-ai/DeepSeek-OCR-2`，先用单页确认返回格式。

## 只用 DeepSeek

从 [config.yaml.example](../config.yaml.example) 创建自己的配置，填写书名、输入路径和语言，
再加入以下段落。单书配置按顶层键合并，写出 `ocr` 会替换 [config.base.yaml](../config.base.yaml)
中的整个 `ocr` 段。已有 `ocr` 时直接编辑该段，避免重复声明。

```yaml
ocr:
  backend: deepseek
  secondary:
    enabled: false
  backends:
    deepseek:
      base_url: http://127.0.0.1:8000/v1
      model: deepseek-ai/DeepSeek-OCR
      output_mode: grounded
      max_workers: 1
      # api_key_env: DEEPSEEK_OCR_API_KEY
```

`base_url` 填 API 根地址，客户端会追加 `/chat/completions`。无需鉴权时省略 `api_key_env`，
客户端发送占位值 `EMPTY`，不会使用全局 `OPENAI_API_KEY`。需要鉴权时，在运行命令的环境中
设置 `DEEPSEEK_OCR_API_KEY`，再取消示例里 `api_key_env` 的注释。YAML 只填变量名，
不要把密钥写进配置或 URL。旧 `vllm` 适配器的 DeepSeek 分支也已取消预设远程地址，
继续使用旧入口时必须在对应的模型配置里显式填写 `base_url`。

## 用 DeepSeek 复核 Chandra

已有 Chandra 配置时，保留自己的主引擎地址与参数，补上 `backends.deepseek` 和
`secondary`。以下示例假设两个服务都在本机，分别监听 8100 和 8000 端口。

```yaml
ocr:
  backend: chandra
  secondary:
    enabled: true
    backend: deepseek
    performance:
      estimated_seconds_per_page: 5
      max_estimated_seconds: 3600
  backends:
    chandra:
      base_url: http://127.0.0.1:8100/v1
      model: chandra
    deepseek:
      base_url: http://127.0.0.1:8000/v1
      model: deepseek-ai/DeepSeek-OCR
      max_workers: 1
```

双 OCR 要求两个不同的后端。两套服务都会处理页面，按页比较结果，增加耗时和可能的费用。
次引擎将证据写入 `ocr_secondary/`，差异记录见 `ocr_consensus.json`。主引擎失败时流程会报告失败，
不会用次引擎的页稿顶替。根据实测页速调整预估参数，超过时间预算会在开工前暂停。

## 验证与恢复

先用一份独立的单页测试 PDF 验证配置，避免为测试覆盖已有书稿。以下命令从仓库根目录运行。

```bash
uv run pdf2epub -c config.yaml doctor
uv run pdf2epub -c config.yaml ocr-pages --resume
uv run pdf2epub -c config.yaml status
```

`doctor` 只检查配置、输入、依赖和指定的环境变量。实际连通性和响应格式由 `ocr-pages` 验证。
检查 `output/<书名>/pages/page_001.md` 和同目录的 `page_001.ocr.json`，确认文字、版面和插图符合预期。

- 默认 `grounded` 使用 [DeepSeek-OCR 的版面提示](https://github.com/deepseek-ai/DeepSeek-OCR)，
  要求服务保留 `<|ref|>` 与 `<|det|>`。缺失标签时先检查服务是否过滤了特殊 token。
  服务只支持纯 Markdown 时显式设 `output_mode: markdown`，无坐标文本无法提供脚注位置或自动裁图依据。
- 默认渲染分辨率为 `dpi: 144`，最长边限制为 4096 像素。默认 `max_tokens: 4096` 为图片和提示预留上下文。
  输出被截断时页面校验失败。按服务端上下文限制调整输出上限。单次请求默认超时 `request_timeout: 300` 秒，
  可重试的网络或服务错误默认额外重试两次，设 `max_retries: 0` 可关闭重试。
- 修正错误后重跑 `ocr-pages --resume`。服务地址、模型、DPI 或输出设置变更会使对应 DeepSeek 结果失效。
  仅调整并发、超时或密钥不会触发重识别。若服务端替换了权重但保留同一模型名，客户端无法自动识别该变化，
  请使用不同的模型别名或显式指定 `--retry-pages` 重跑受影响的主 OCR 页。
