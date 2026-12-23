# 仓库维护指南

适用于源码、测试、CI、文档、工具和配置模板。不同编码代理的委派与提交约定见
[Codex](../codex.md) 和 [OpenCode](../opencode.md)。书稿生产遵循 [AGENTS.md](../AGENTS.md)。
维护可直接用本地工具，不需要 Antigravity 工作区 Subagent。

## 开工与边界

1. 先运行 `git status --short` 和 `git branch --show-current`，确认在 `main`。
   不建临时分支，不清理、覆盖或夹带既有改动。需要了解演进时看 `git log --oneline -8`。
2. 读目标模块、直接调用方、对应测试和相关文档。参见[架构与测试映射](architecture.md)。
   用最小合成样例复现，明确可观察的失败、影响范围和验收方式。
3. 默认不改 `config*.yaml`、`input/`、`output/`、`.secrets/` 或归档。
   只读诊断按需看报告。混合任务区分维护和内容生产，具体修复授权只覆盖请求的范围。
4. 测试使用 `tmp_path`、合成 fixture、mock 或隔离副本。不要为验证代码对真实书目运行
   OCR、重排、翻译、校对、打包或远程查询。未经允许不向外发送书稿、凭据或报告。
5. 无法确定权限或需要不可逆操作，先只读核实，仍不明确才向用户确认。

## 实施原则

- 沿现有模块边界修改。新增能力先检查 `pipeline_policy.py`，CLI 检查 `commands/registry.py`、
  handler 与帮助。涉及 PDF 阶段顺序，改 `workflow_stages.py` 并检查诊断。
- 改产物字段要同时核对写入者、读取者、schema、哈希、失效范围、错误报告与恢复行为。
  不要求保留旧 API、配置或 checkpoint 兼容层。优先正确性和可维护性，保留用户数据。
- 新增第三方依赖须用户同意，同时更新 `pyproject.toml` 和 `uv.lock`。不为修测试削弱门禁。
- 以当前源和最后成功的已验证快照为基线。prepare 只生成计划，不推进成功状态。
  失败时保留旧结果与失败证据。只按实际依赖变化使受影响单元失效。
- 区分机械刷新、精确移动与语义变化。相同证据重复处理应稳定。
  涉及跨阶段恢复时，测试准备、验证、应用、同步、恢复、再验证的实际组合。
  覆盖失败重入、篡改、无关编辑和写入中断，避免只测模拟收据。
- 复核者要检查工作区真实会话与 lease，不能依据旧模型名称或任务文件自行释放活跃租约。
  按目标产物分别验证 readiness 和构建，不能凭目录里已有一本 EPUB 判断完成。

## 文档放在哪里

一条详细规则只放在直接负责它的页面。变更后检查受影响的入口和链接，
不向每份手册追加同一段说明。历史批次、扫描数字和一次性排障经过留在 Git 或任务交接中。

| 内容 | 维护位置 |
|---|---|
| 面向新用户的能力、初始化和第一本书 | [README](../README.md) |
| 任务权限、跨流程约束和停止条件 | [AGENTS](../AGENTS.md) |
| 单种输入的执行顺序、分支和交付 | [工作流索引](antigravity-workflow.md)指向的 `workflows/` |
| 阶段决定、疑难案例、恢复命令 | `reference/` 或现有校对、书目、OCR 配置专题 |
| 模块依赖、数据合同、测试定位 | [架构](architecture.md) |
| 提交权限和工具差异 | [Codex](../codex.md)、[OpenCode](../opencode.md) |
| 通用维护规则、验收和交接 | 本页 |

使用相对 Markdown 链接和稳定的标题锚点。完整命令示例放在行内代码或独立代码块中，
按 `uv run pdf2epub -c config.yaml doctor` 的形式写出真实子命令、选项和值域。路径等自由参数可用尖括号占位。
示例涉及多个有条件的步骤时写清停点，不能让用户误以为可以连续执行。

`scripts/check_workflow_contract.py` 检查根入口与 `docs/` 的本地链接、常规标题片段、
必需页面可达性和完整 CLI 示例。新增必读手册时加入 `GUIDES` 并从现有入口链接。
脚本只解析命令，不执行示例，不验证外部网址、书稿语义或实际运行结果。

## 既有产物格式修复

用户明确要求修复现有 EPUB、旧译稿排版，或复用旧译文重建时，按本节直接处理。
不受新书稿 Subagent 开工清单限制。不调用 OCR 或翻译服务，不重译或作语义润色。
可读定位和验收所需的正文、TOC、页图和上下文，直接判断局部页眉、段落和脚注归属。

1. 保留原件。在 `.work/<任务>/` 暂存副本、证据和脚本。定位故障 XHTML、DOM、链接及源稿，
   检查全书同类问题和反例。仅改显示时限定在相关 XHTML，涉及旧稿时只改隔离副本。
2. 删除页眉要有位置、重复或标题等可靠证据。孤立疑项保留。具体误标经页图和上下文确证
   可定点修复。不得按纯文本标题全局删除。保留真实标题、正文、编号、脚注和索引。
3. 仅用户要求时去掉指定普通段落开头编号，保持段落边界、顺序与正文字符。
   不改真实列表、附录编号、引用或脚注定义。多段注释、表格、公式、引文留在原容器内。
4. 核对 ZIP、严格 XML/XHTML、锚点、脚注引用与回链、未授权文本差异。
   用实际 EPUB 渲染器复查故障页和代表页，记录页码、截图和分页限制。
5. 可用底层构建器复用旧译文，说明构建方式、是否绕过 CLI、是否刷新 checkpoint 及原因。
   禁止伪造验证或静默跳过门禁。不修改原稿、原 EPUB 或原检查点。
6. 验收版用清楚的修复版文件名另存到对应 `output/<title>/`，交付链接指向该正式文件。
   此项写入授权仅限该修复。报告文件名、变更数量、检查结果、渲染证据与保留的原件。

## Windows 与本地文件

- 普通命令使用 Git Bash，路径 `C:\Users\AmamiyaYuuko\scoop\apps\git\current\bin\bash.exe`。
  只在 Windows 专属操作或 Bash 与 Python 不适用时用 PowerShell。不要跨 shell 拼接语法。
- 结构化处理使用 Python 和 `pathlib.Path`，显式 UTF-8。相对路径写入时统一 `/`。
  CLI 的 UTF-8 设置只影响本进程和子进程。独立 Python 继承 GBK 时先覆盖
  `PYTHONIOENCODING=UTF-8`，该变量优先于 `-X utf8`。
- 一次性脚本、输出、对照资料放 `.work/<任务>/`。流程 scratch 留在对应书籍工作区。
  `scripts/` 只收可复用工具，`tests/` 只收可重复测试。正式词表不移入工作台。
  历史临时文件先核实用途，再可恢复地归档，不批量删除未知文件。
- 遇到 LF/CRLF 噪声先核对实际 diff，不把 `git add --renormalize .` 混入功能改动。

### 脱敏副本

按请求用 `scripts/sanitize_output.sh [source_dir [destination_dir]]` 创建独立副本。
默认来源 `output/`，目标在其旁的 `.work/sanitized-exports/` 下唯一命名。
显式目标须不存在，且不能与源相同或互为祖先。源树含 symlink 或 junction 时拒绝导出。
工具排除已知配置和原书文件，脱敏指定文本、JSON 和 YAML 中的凭据、代理及本地路径。
其他二进制原样复制。分享前检查实际内容和授权，原始目录保持不变。

## 本地验收

纯文档不跑测试，核对链接、命令和 diff。代码先测受影响范围，再按任务要求运行相关或全量检查。
可用 `uv run python scripts/check_maintenance.py` 依次执行下列命令，失败即停。

```text
uv run pytest -q
uv run python scripts/check_workflow_contract.py
uv run ruff check pdf2epub tests
git diff --check
```

[CI](../.github/workflows/tests.yml) 在 main 推送与 PR 时使用 Python 3.12，
Windows 和 Ubuntu 跑 pytest，Ubuntu 另跑 Ruff 与工作流检查。
核对测试数量变化及跳过原因。可设置 `PDF2EPUB_VISUAL_QA_DIR` 保存合成视觉回归证据。

代码改动按 DeepSec 技能扫描本次范围。CLI 一次接收一个路径，可将已核实的变更副本放在
独立工作台目录，使用 `deepsec shield scan <路径> --format json`。默认离线扫描，
读 `deepsec-report.json` 的 findings 并处理后复扫。报告实际扫描范围和无法验证的部分。

## 提交与推送

- 只在 `main`。Codex 主代理验收后默认选择性提交，OpenCode 默认不提交。用户另有指示时照办。
  提交前检查 `git status --short`、实际 diff、`git diff --cached --check` 和暂存区内容。
- 一个可独立验收的改动一个提交，说明目的。按明确路径或 hunk 暂存。禁止 `git add .`。
  不提交书稿、个人配置、凭据、日志、归档、工作台、临时脚本和报告。
- **推送必须另获人类明确授权**。禁止强推或改写已推送历史。推送前核对状态和空白，
  运行全量测试、工作流检查与 DeepSec，处理发现并复扫，确认 `git check-ignore -v .secrets config.yaml`
  均命中。只发布可公开的项目文件。
- 默认推 `fork main`，只有用户指定才推上游 `origin`。本机单次设置 HTTP 代理，不改全局 Git 配置。

```text
git -c http.proxy=http://127.0.0.1:10809 -c https.proxy=http://127.0.0.1:10809 push fork main
```

## 交接

说明改动和原因、实际验收结果、未运行的检查、影响的 schema 或重跑阶段、
既有改动是否保留、提交状态和剩余风险。未完成时指出具体阻断与恢复入口。
