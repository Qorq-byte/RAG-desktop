# RAGDB

[English](README.md) · **简体中文**　|　[快速开始](#快速开始) · [使用指南](docs/user-guide.md) · [75 秒演示](docs/acceptance/2026-12-19-ui/ragdb-tour.mp4) · [发布版本](https://github.com/Qorq-byte/RAG-desktop/releases)

[![Python 3.11](https://img.shields.io/badge/python-3.11-3776AB?logo=python&logoColor=white)](https://www.python.org/downloads/release/python-3110/) [![PySide6](https://img.shields.io/badge/UI-PySide6-41CD52?logo=qt&logoColor=white)](https://doc.qt.io/qtforpython/) [![License: MIT](https://img.shields.io/badge/license-MIT-yellow.svg)](LICENSE) [![Latest release](https://img.shields.io/github/v/release/Qorq-byte/RAG-desktop?display_name=tag)](https://github.com/Qorq-byte/RAG-desktop/releases) [![Windows](https://img.shields.io/badge/platform-Windows%20x64-0078D6?logo=windows&logoColor=white)](https://github.com/Qorq-byte/RAG-desktop/releases)

**把一组资料变成可检索、能追问、可回看原文的桌面知识库。** RAGDB 结合向量检索和关键词检索，从当前集合选取相关片段，再交给问答模型生成带编号的回答。你也可以直接搜索原文，跳过生成环节。

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/media/citations-dark.png">
  <img src="docs/media/citations-light.png" alt="RAGDB 问答工作台。中间是周六观星的集合时间和物品清单，右侧打开了引用 [1] 的活动指南原文。" width="1280">
</picture>

*点击回答下方的「查看 1 条引用」，就能核对集合时间和地点。上图为v0.4.0 的原生 Qt 截图，使用虚构资料和预设回答。[浅色](docs/media/citations-light.png) · [深色](docs/media/citations-dark.png)*

## 快速开始

| 想做什么 | 从哪里开始 | 需要准备 |
| --- | --- | --- |
| 安装桌面应用 | [Windows x64 安装版](#windows-x64-安装版) | 联网注册或登录，准备模型 |
| 在开发环境使用工作台 | [从源码运行](#从源码运行) | Python 3.11、[uv](https://docs.astral.sh/uv/)、Git 和 Supabase 项目 |
| 先跑一次检索 | [离线体验](#离线体验) | 安装源码依赖后即可运行，无需账号或模型权重 |

> **已有知识库请先备份。** v0.4.0 首次打开旧库时会将 SQLite 结构升级至第 8 版。先用原版本[创建并校验备份](docs/user-guide.md#全库备份与恢复)，保留升级前副本。回退时使用该副本，避免用旧版写入升级后的库。

### Windows x64 安装版

下载 [v0.4.0 安装程序](https://github.com/Qorq-byte/RAG-desktop/releases/download/v0.4.0/RAGDB-0.4.0-windows-x64-setup.exe) 和 [SHA256 校验文件](https://github.com/Qorq-byte/RAG-desktop/releases/download/v0.4.0/SHA256SUMS.txt)。安装包未签名，请先[核对文件哈希](docs/user-guide.md#windows-安装版)。关闭 RAGDB，升级时选择原程序目录，安装后从开始菜单打开。安装版自带 Python 运行环境和公开的认证客户端配置。详见[中文更新日志](CHANGELOG.md)和[安装验收](docs/acceptance/2026-12-20-windows-installer-v0.4.0.md)。

默认安装版通过本机 Ollama 使用 `embeddinggemma:latest` 做嵌入、`qwen2.5:7b` 做问答。请先启动 Ollama 并准备相应模型，或在「个人账号 → 模型」选择其他服务。模型权重、Ollama、Tesseract 和 API 密钥需另行准备。

### 从源码运行

在 PowerShell 执行以下命令。示例从仓库根目录启动，已有的 `config.local.toml` 会保留。相对数据路径和 `.env` 以启动目录为准。

```powershell
git clone https://github.com/Qorq-byte/RAG-desktop.git
cd RAG-desktop
uv sync --frozen --inexact
if (-not (Test-Path -LiteralPath config.local.toml)) {
    Copy-Item -LiteralPath config.example.toml -Destination config.local.toml
}
uv run --frozen --no-sync ragdb --config config.local.toml doctor --quick
```

### 离线体验

在项目根目录执行下面的命令。它会在临时库导入合成资料、建立索引并运行 16 道检索题。`--offline` 使用确定性字符哈希，跳过重排和回答生成。报告写入 Git 忽略的目录，再次运行请换一个新文件名。

```powershell
uv run --frozen --no-sync ragdb --config config.example.toml evaluate run .audit-work/first-run.json --offline
```

### 登录并打开工作台

1. 编辑 `config.local.toml` 的 `[auth]`，填写 Supabase 项目的 `url` 和公开的 `publishable_key`。启用邮箱确认，并在 Magic Link 模板中加入 `{{ .Token }}`。请勿填入 `service_role` 或其他服务端密钥。[账号配置](docs/user-guide.md#快速开始)
2. 执行以下命令。在欢迎页按 `End` 或 `Esc` 可直接进入认证页。首次注册依次填写邮箱、验证码和密码。工作台和知识库命令需要联网验证账号。

```powershell
uv run --frozen --no-sync ragdb --config config.local.toml doctor
uv run --frozen --no-sync ragdb-gui --config config.local.toml
```

登录后按 `Ctrl+7`，分别测试嵌入和问答连接。源码示例用 Sentence Transformers 加载 `BAAI/bge-small-zh-v1.5`，首次使用可能下载权重。本地问答默认连接 `http://127.0.0.1:11434` 的 `qwen2.5:7b`。也可以分别选择 Ollama 或 OpenAI 兼容服务。

## 从资料到引用

| 集合与资料 | 模型设置 |
| --- | --- |
| [![窄窗口中已索引三份资料，可查看原文和重新索引](docs/acceptance/2026-12-19-ui/after-1-800.png)](docs/acceptance/2026-12-19-ui/after-1-800.png) | [![模型设置中单独选择问答服务并测试连接](docs/acceptance/2026-12-19-ui/after-6-800.png)](docs/acceptance/2026-12-19-ui/after-6-800.png) |

1. **导入。** 从「概览」新建集合，导入文件、目录或粘贴文字。支持 TXT、Markdown、PDF、DOCX、PPTX 和部分源代码。扫描件可选用 Tesseract OCR。还可[导入网页、公开 GitHub 仓库或监听目录](docs/user-guide.md#网页仓库与目录同步)。
2. **检索。** 等资料显示「已索引」，搜索一句话或精确术语。按标签、课程、日期缩小范围，选中结果查看原文位置和匹配分数。可选重排模型。
3. **提问。** 核对输入框上方的集合，再按 `Enter` 发送。没有片段通过证据筛选时会提示依据不足。回答可停止或重试，历史引用保留当时的摘录。切换集合只改变后续检索范围，想同时排除旧对话请点「新会话」。
4. **复习。** 在「学习产物」生成摘要、提纲、笔记、练习题或知识卡片，回到引用核对原文。[学习功能](docs/user-guide.md#学习内容生成)

![混合检索返回三段原文，详情栏展示关键词高亮、分数和来源](docs/acceptance/2026-12-19-ui/after-2-1280.png)

在窄窗口中按 `Ctrl+B` 打开导航，点「详情」查看原文。[更多界面](docs/acceptance/2026-12-19-ui/) · [演示录制说明](docs/media/README.md)

## 命令行示例

已登录、嵌入模型可用后，在同一目录使用同一配置运行。最后的问答命令还需要可用的聊天模型。

```powershell
uv run --frozen --no-sync ragdb --config config.local.toml auth status
uv run --frozen --no-sync ragdb --config config.local.toml collection create astronomy
uv run --frozen --no-sync ragdb --config config.local.toml ingest text "周六观星活动在天文馆南门集合，时间是 18:30。" --collection astronomy --title "观星活动指南"
uv run --frozen --no-sync ragdb --config config.local.toml search "观星活动" --collection astronomy
uv run --frozen --no-sync ragdb --config config.local.toml task list --collection astronomy
uv run --frozen --no-sync ragdb --config config.local.toml chat ask "周六观星活动在哪里集合？" --collection astronomy
```

用 `uv run --frozen --no-sync ragdb --help` 查看命令树。全局选项 `--config` 放在子命令前。更多示例见[CLI 与工作台指南](docs/user-guide.md)。

## 数据、模型与故障排查

| 遇到的情况 | 建议操作 |
| --- | --- |
| 登录或配置失败 | 先运行 `doctor --quick`，再用 `doctor` 检查依赖能否导入。模型连通性需在模型页单独测试。 |
| 换了模型或资料有更新 | 修改本地原文后选「重新索引」。更换嵌入模型时用[重建并切换](docs/user-guide.md#模型设置)，新索引通过验证才生效。 |
| 找不到原来的库 | 检查当前账号、启动目录和 `storage.data_dir`。不同账号的库位于各自的 `accounts/<UUID>/`。安装版的配置与资料默认在 `%LOCALAPPDATA%/RAGDB`。 |
| 想迁移或释放空间 | 在「任务与诊断」[备份并恢复到新目录](docs/user-guide.md#全库备份与恢复)，或先[预览旧索引](docs/user-guide.md#旧向量索引维护)。备份含可读正文，请妥善保管。 |

数据库、向量、历史和日志保存在本机。云端嵌入会收到待处理文本，云端重建会发送所有集合的当前片段。外部问答服务可收到问题、历史和证据。请先核对服务地址与资料范围。API 密钥请存入系统凭据库、环境变量或私有 `.env`。[数据与隐私](docs/user-guide.md#数据与隐私) · [私下报告安全问题](SECURITY.md)

## 检索评估

[五组合成数据集](src/ragdb/evaluation_data/)包含 68 道有答案题和 16 道无答案题。下表比较 `d6ad5ea` 与 2026 年 12 月验收版本，前两项按正例统计。

| 指标 | 优化前 | 优化后 |
| --- | ---: | ---: |
| 关键词阶段召回率 | 69.85% | 78.68% |
| BGE 来源 Recall@1 | 91.91% | 93.38% |
| BGE 无答案题仍有片段进入提示词（越少越好） | 3/16 | 2/16 |

本机 BGE 和 Ollama 嵌入的来源 Recall@3 在两版均为 100%。这些结果只衡量固定语料上的检索与证据筛选，不能据此推断回答准确率。请核对引用是否支持结论。

[评估方法](docs/user-guide.md#检索质量评估) · [逐集指标](docs/acceptance/2026-12-19-project-optimization-metrics.json) · [完整验收](docs/acceptance/2026-12-19-project-optimization.md) · [历史基线](docs/acceptance/2026-11-25-recall-and-scale.md)

## 开发与贡献

[PySide6 工作台](src/ragdb/desktop/)和 [Typer CLI](src/ragdb/cli.py) 通过 [ApplicationRuntime](src/ragdb/runtime.py) 共用[应用服务](src/ragdb/application/)。SQLite 与 FTS5 管理资料、会话和关键词索引，Chroma 存储向量。两路检索按排名融合，再按配置重排并挑选证据。

```powershell
uv run --frozen --no-sync pytest -q
uv run --frozen --no-sync python -m compileall -q src tests packaging scripts
```

[贡献指南](CONTRIBUTING.md) · [行为准则](CODE_OF_CONDUCT.md) · [项目进度](task_plan.md) · [MIT 许可证](LICENSE)


