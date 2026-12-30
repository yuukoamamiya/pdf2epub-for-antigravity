# Codex 维护指南

在仓库根目录先运行 `git status --short` 和 `git branch --show-current`。
只在 `main` 工作，保留已有改动和未跟踪文件。

## 维护仓库代码

1. **定位问题。** 按[架构与测试映射](docs/architecture.md)找到目标模块、调用方和测试。
   用最小合成样例复现缺陷，不拿真实书稿试跑，不改个人配置。
2. **修改与验证。** 修复缺陷时补回归测试，先跑受影响的测试。全量检查用
   `uv run python scripts/check_maintenance.py`，代码改动另按[本地验收](docs/maintenance.md#本地验收)
   做 DeepSec 扫描。只改文档时，运行 `uv run python scripts/check_workflow_contract.py`
   检查链接和命令示例，再核对 diff 和 `git diff --check`。
3. **提交。** 主代理独立验收后，默认只暂存并提交本次维护改动，用户要求不提交时除外。
   与已有改动重叠时逐块核对，保留其他暂存内容。禁止 `git add .`。
   子代理仅在主代理明确指定提交范围并授权后才可提交，不得自行推送。
   [推送](docs/maintenance.md#提交与推送)须另获用户明确授权。

## 修复指定书籍

校对已有 EPUB 译本时，参考[既有 EPUB 译本的对照校订](docs/reference/epub-revision.md)。

用户明确要求修复某本书时，可在本地[修复既有 EPUB 或旧译稿的格式](docs/maintenance.md#既有产物格式修复)，
也可复用旧译文重建。涉及补译、改译、语义润色或全书结构判断时，按 [AGENTS.md](AGENTS.md)
交给 Antigravity IDE 工作区 Subagent。

1. **定位。** 确认书名和待修版本，在 `.work/<任务>/` 处理副本。保留原稿、原 EPUB 和 checkpoint。
2. **修复。** 从问题页定位到 XHTML 或旧稿，对照页图、目录和上下文核实页眉、断段或脚注归属。
   检查全书同类问题和反例。清理页眉时，不能仅凭文字相同就删掉全书所有匹配项。
3. **验收。** 对比修复前后的正文，确认没有误删误改。检查 ZIP、XML/XHTML、锚点和脚注回链，
   用 EPUB 阅读器复查问题页和代表页，保留截图。
4. **交付。** 将验收版用新文件名另存到 `output/<title>/`，给出文件链接、修复数量、检查结果和未核验项。
   复用旧译文时说明重建方式。书稿、临时脚本和截图不提交到 Git。
