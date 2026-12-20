# RAGDB

**English** · [简体中文](README.zh-CN.md)　|　[Quick start](#quick-start) · [User guide in Chinese](docs/user-guide.md) · [75-second tour](docs/acceptance/2026-12-19-ui/ragdb-tour.mp4) · [Releases](https://github.com/Qorq-byte/RAG-desktop/releases)

[![Python 3.11](https://img.shields.io/badge/python-3.11-3776AB?logo=python&logoColor=white)](https://www.python.org/downloads/release/python-3110/) [![PySide6](https://img.shields.io/badge/UI-PySide6-41CD52?logo=qt&logoColor=white)](https://doc.qt.io/qtforpython/) [![License: MIT](https://img.shields.io/badge/license-MIT-yellow.svg)](LICENSE) [![Latest release](https://img.shields.io/github/v/release/Qorq-byte/RAG-desktop?display_name=tag)](https://github.com/Qorq-byte/RAG-desktop/releases) [![Windows](https://img.shields.io/badge/platform-Windows%20x64-0078D6?logo=windows&logoColor=white)](https://github.com/Qorq-byte/RAG-desktop/releases)

**Search your documents, ask follow-up questions and check the original passage beside the answer.** RAGDB is a desktop knowledge base that combines vector and keyword search. It selects passages from the current collection before asking a chat model to cite them. You can also search and read the passages without a chat model.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/media/citations-dark.png">
  <img src="docs/media/citations-light.png" alt="RAGDB shows an answer about a stargazing trip beside citation [1], the original guide with the meeting time, location and packing list." width="1280">
</picture>

*Open a citation to check the meeting time and location against the source. This native Qt screenshot shows the Chinese interface in v0.4.0 with fictional notes and a scripted answer. [Light](docs/media/citations-light.png) · [Dark](docs/media/citations-dark.png)*

## Quick start

| Goal | Start here | What you need |
| --- | --- | --- |
| Install the desktop app | [Windows x64 installer](#windows-x64-installer) | Online sign-in and a model provider |
| Run a development checkout | [Run from source](#run-from-source) | Python 3.11, [uv](https://docs.astral.sh/uv/), Git and a Supabase project |
| Test retrieval first | [Offline trial](#offline-trial) | Source dependencies only. No account or model weights required. |

> **Back up existing libraries first.** RAGDB v0.4.0 upgrades older databases to SQLite schema 8 on first open. Use the original version to [create and verify a backup](docs/user-guide.md#全库备份与恢复). Keep the pre-upgrade copy for rollback. Avoid opening a migrated library with an older build.

### Windows x64 installer

Download the [v0.4.0 installer](https://github.com/Qorq-byte/RAG-desktop/releases/download/v0.4.0/RAGDB-0.4.0-windows-x64-setup.exe) and [SHA256 checksums](https://github.com/Qorq-byte/RAG-desktop/releases/download/v0.4.0/SHA256SUMS.txt). Compare the installer hash with the checksum file before running it. Close RAGDB, install into the existing application directory if upgrading, then open RAGDB from the Start menu. The installer includes Python and public authentication settings. It is unsigned. See the [release notes in Chinese](CHANGELOG.md) and [Windows verification report](docs/acceptance/2026-12-20-windows-installer-v0.4.0.md).

The installer's initial configuration uses Ollama with `embeddinggemma:latest` for embeddings and `qwen2.5:7b` for chat. Start Ollama with those models installed or choose other providers in **个人账号 → 模型**. Model weights, Ollama, Tesseract and API keys are separate.

### Run from source

Run these commands in PowerShell. Keep using the repository root as your working directory. Relative data paths and `.env` depend on it. The setup preserves any existing `config.local.toml`.

```powershell
git clone https://github.com/Qorq-byte/RAG-desktop.git
cd RAG-desktop
uv sync --frozen --inexact
if (-not (Test-Path -LiteralPath config.local.toml)) {
    Copy-Item -LiteralPath config.example.toml -Destination config.local.toml
}
uv run --frozen --no-sync ragdb --config config.local.toml doctor --quick
```

### Offline trial

From the project root, run a 16-query retrieval test on synthetic documents in a temporary library. The `--offline` option uses deterministic character hashes and skips reranking. This test does not generate answers. The report goes into a Git-ignored directory. Use a fresh filename each time.

```powershell
uv run --frozen --no-sync ragdb --config config.example.toml evaluate run .audit-work/first-run.json --offline
```

### Sign in and open the workbench

1. In the `[auth]` section of `config.local.toml`, set your Supabase project `url` and public `publishable_key`. Enable email confirmation and include `{{ .Token }}` in the Magic Link email template. Keep `service_role` and secret keys out of the client. [Account setup](docs/user-guide.md#快速开始)
2. Run the following commands. Press `End` or `Esc` on the welcome screen to go straight to sign-in. New users enter their email, verification code and password in that order. The workbench and library commands verify accounts online.

```powershell
uv run --frozen --no-sync ragdb --config config.local.toml doctor
uv run --frozen --no-sync ragdb-gui --config config.local.toml
```

After signing in, press `Ctrl+7` to test embeddings and chat separately. The source example uses Sentence Transformers with `BAAI/bge-small-zh-v1.5`, which may download weights on first use. Local chat defaults to `qwen2.5:7b` at `http://127.0.0.1:11434`. Both roles can also use Ollama or an OpenAI-compatible service.

## From documents to citations

| Collections and sources | Model settings |
| --- | --- |
| [![Three indexed documents with preview and reindex controls in a narrow window](docs/acceptance/2026-12-19-ui/after-1-800.png)](docs/acceptance/2026-12-19-ui/after-1-800.png) | [![Independent chat provider, model and connection test controls](docs/acceptance/2026-12-19-ui/after-6-800.png)](docs/acceptance/2026-12-19-ui/after-6-800.png) |

1. **Import.** Create a collection from **概览**. Add files, a directory or pasted text. RAGDB reads TXT, Markdown, PDF, DOCX, PPTX and selected source code formats. Tesseract OCR is optional for scans. You can also [import web pages, pull a public GitHub repository or watch a directory](docs/user-guide.md#网页仓库与目录同步).
2. **Search.** Once the source shows **已索引**, try a phrase or a question in **检索**. Filter by tag, course or date. Select a result to inspect the matching text, location and scores. Reranking is optional.
3. **Ask.** Check the collection above the input in **问答** and press `Enter`. If no passage passes the evidence checks, the app reports insufficient evidence. Stop or retry a response and revisit saved excerpts later. Switching collections changes the search scope. Choose **新会话** as well to exclude earlier chat history.
4. **Review.** Open **学习产物** to generate summaries, outlines, notes, quizzes or flashcards and check their sources. [Study tools](docs/user-guide.md#学习内容生成)

![Hybrid search with three results, a highlighted phrase, scores and a source in the details pane](docs/acceptance/2026-12-19-ui/after-2-1280.png)

In a narrow window, `Ctrl+B` opens navigation and **详情** opens the source details. [More screenshots](docs/acceptance/2026-12-19-ui/) · [How the demo was recorded](docs/media/README.md)

## CLI example

Sign in and configure embeddings first. Run the commands from the same directory with the same configuration. Only the last command needs a chat model.

```powershell
uv run --frozen --no-sync ragdb --config config.local.toml auth status
uv run --frozen --no-sync ragdb --config config.local.toml collection create astronomy
uv run --frozen --no-sync ragdb --config config.local.toml ingest text "Saturday stargazing starts at 18:30 at the south gate of the planetarium." --collection astronomy --title "Stargazing guide"
uv run --frozen --no-sync ragdb --config config.local.toml search "stargazing" --collection astronomy
uv run --frozen --no-sync ragdb --config config.local.toml task list --collection astronomy
uv run --frozen --no-sync ragdb --config config.local.toml chat ask "Where does Saturday stargazing start?" --collection astronomy
```

Use `uv run --frozen --no-sync ragdb --help` for the command tree. Place the global `--config` option before the subcommand. See the [user guide](docs/user-guide.md) for more examples.

## Models, data and troubleshooting

| Problem | What to check |
| --- | --- |
| Startup or sign-in failed | Run `doctor --quick` for a first check, then `doctor` to import dependencies. Test actual model connections in the settings page. |
| A document or model changed | For an edited local file, choose **重新索引**. For a new embedding model, use [重建并切换](docs/user-guide.md#模型设置). The new index takes over after validation. |
| A library looks empty | Check your account, working directory and `storage.data_dir`. Each account uses its own `accounts/<UUID>/` directory. The installer stores settings and data under `%LOCALAPPDATA%/RAGDB` by default. |
| You need to move data or reclaim space | Use **任务与诊断** to [back up and restore to a new directory](docs/user-guide.md#全库备份与恢复) or [preview stale indexes](docs/user-guide.md#旧向量索引维护). Backups contain readable text. Store them privately. |

The database, vectors, history and logs stay on your machine. Cloud embedding providers receive text to embed. A cloud rebuild sends current passages from **all collections**. External chat providers may receive questions, history and evidence. Verify the endpoint and data scope first. Store API keys in the OS credential store, environment variables or a private `.env`. [Data handling](docs/user-guide.md#数据与隐私) · [Report a security issue privately](SECURITY.md)

## Retrieval evaluation

[Five synthetic datasets](src/ragdb/evaluation_data/) contain 68 answerable and 16 unanswerable queries. The table compares `d6ad5ea` with the December 2026 evaluation build. The first two rows measure answerable queries.

| Metric | Before | After |
| --- | ---: | ---: |
| Recall at the keyword stage | 69.85% | 78.68% |
| BGE source Recall@1 | 91.91% | 93.38% |
| Unanswerable queries that passed evidence checks with BGE (lower is better) | 3/16 | 2/16 |

Source Recall@3 was 100% in both versions with local BGE and Ollama embeddings. This benchmark covers retrieval and evidence selection on fixed inputs. Answer accuracy needs separate evaluation. Check that each cited passage supports the claim.

[Methodology](docs/user-guide.md#检索质量评估) · [Per-dataset results](docs/acceptance/2026-12-19-project-optimization-metrics.json) · [Acceptance report](docs/acceptance/2026-12-19-project-optimization.md) · [Earlier baseline](docs/acceptance/2026-11-25-recall-and-scale.md)

## Development

The [PySide6 desktop](src/ragdb/desktop/) and [Typer CLI](src/ragdb/cli.py) share [application services](src/ragdb/application/) through [ApplicationRuntime](src/ragdb/runtime.py). SQLite and FTS5 hold sources, conversations and the keyword index. Chroma stores vectors. Retrieval combines both rankings before optional reranking and evidence selection.

```powershell
uv run --frozen --no-sync pytest -q
uv run --frozen --no-sync python -m compileall -q src tests packaging scripts
```

[Contributing](CONTRIBUTING.md) · [Code of conduct](CODE_OF_CONDUCT.md) · [Project status](task_plan.md) · [MIT license](LICENSE)


