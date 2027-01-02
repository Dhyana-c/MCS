# Contributing Guide

Thank you for contributing to MCS!

## Development Setup

```bash
git clone https://github.com/Dhyana-c/MCS.git
cd MCS

python -m venv .venv
.venv\Scripts\activate          # Windows
# source .venv/bin/activate     # macOS / Linux

python -m pip install -e ".[dev,agent,yaml,mcp,vector,bench]"
```

## Verify Locally

```bash
ruff check mcs mcs_agent mcs_mcp tests bench/tests mcs_cli.py
pytest -q                       # Core library tests
pytest bench/tests -q           # Benchmark scaffold tests
mcs demo                        # Offline sample story
python examples/quickstart.py   # Offline Python quickstart
```

## Architecture & Coding Rules

- Keep package dependencies strictly unidirectional: `mcs_mcp -> mcs_agent -> mcs`. Do not import `mcs_agent`, `mcs_mcp`, or `bench` inside `mcs/`.
- Place all imports at the top of each Python file (grouped: stdlib, third-party, local).
- Keep public documentation synchronized with behavior changes; see [docs/INDEX.md](docs/INDEX.md) and [CLAUDE.md](CLAUDE.md).
- Keep PRs focused, include regression tests for bug fixes, and never commit API keys, `.env`, or local databases.

## Commit Style

```text
<type>: <short summary>
```

Types: `feat`, `fix`, `docs`, `refactor`, `test`, `chore`.

## 中文速查

1. **克隆并安装开发环境**：`git clone https://github.com/Dhyana-c/MCS.git && cd MCS`，创建 `.venv` 后执行 `python -m pip install -e ".[dev,agent,yaml,mcp,vector,bench]"`。
2. **最小离线自测**（无需 API Key 或向量服务）：
   - `mcs demo --lang zh`
   - `pytest tests/test_mcp_hooks.py tests/test_retrieval_helpers.py tests/test_vector_optional.py -q`
   - 提交 PR 前请运行 `ruff check mcs mcs_agent mcs_mcp tests bench/tests mcs_cli.py` 与 `pytest -q`。
3. **规则提醒**：保持 `mcs_mcp -> mcs_agent -> mcs` 单向依赖；不要提交 `.env`、API Key 或本地数据库文件；修 Bug 请附回归测试，行为变动请同步文档。
4. **从哪入手**：先看 [ROADMAP.md](ROADMAP.md) 和 [`good first issue`](https://github.com/Dhyana-c/MCS/labels/good%20first%20issue)，也欢迎提交 Claude Code / Codex 真机验收反馈。
