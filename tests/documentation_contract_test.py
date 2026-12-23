from scripts.check_workflow_contract import _command_parser, _document_errors


def check(root, content, guide="# 中文 标题\n"):
    (root / "AGENTS.md").write_text(content, encoding="utf-8")
    (root / "docs").mkdir()
    (root / "docs/guide.md").write_text(guide, encoding="utf-8")
    parser, _ = _command_parser()
    return _document_errors(root, parser, ["docs/guide.md"])


def test_guide_links_and_command_examples(tmp_path):
    errors = check(
        tmp_path,
        """[入口](docs/guide.md#中文-标题)
[external](https://example.com/test#example)
`[not a link](missing.md)`

```bash
uv run pdf2epub -c "book one.yaml" check-ready \\
    --stage package
uv run pdf2epub -c <配置> translate-arxiv <source>
uv run pdf2epub --help
```
""",
        "# 中文 标题\n[返回](../AGENTS.md)\n## 重复\n## 重复\n[同页](#重复-1)",
    )
    assert errors == []


def test_bad_links_and_disconnected_guide(tmp_path):
    errors = check(
        tmp_path,
        "[bad](docs/guide.md#missing) [absent](docs/gone.md) ![image](../outside.png)",
    )
    for expected in ("missing heading", "gone.md", "outside.png", "unreachable"):
        assert any(expected in error for error in errors)


def test_stale_cli_examples_are_rejected(tmp_path):
    errors = check(
        tmp_path,
        """[Workflow](docs/guide.md)
`uv run pdf2epub -c config.yaml removed-command`

```text
uv run pdf2epub -c <配置> doctor --js
uv run pdf2epub -c <配置> check-ready --stage wrong
uv run pdf2epub -c <配置> translate-arxiv-validate
```
""",
    )
    assert len(errors) == 4
    for command in ("removed-command", "doctor", "check-ready", "translate-arxiv-validate"):
        assert any(command in error for error in errors)
