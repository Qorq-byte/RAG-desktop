# Windows 安装包 v0.3.0 验收

本版把 2026-11-24/25 的源码增量带入 Windows x64 安装版：回答证据筛选与引用定位、分层关键词匹配、检索诊断日志、运行时嵌入与重排复用、CLI 运行时生命周期收尾、窄窗口与 Qt 150% 缩放布局适配，以及公开的检索质量基线。沿用 v0.2.0 的正式 AppId 供原位升级；用户本机已有的配置、知识库和账号资料目录不受影响。

## 配置与隐私

安装版 `packaging/launcher.py` 仍只内置项目的 Supabase **公开** URL 和 publishable key。新增的 `[retrieval] keyword_match` 与 `[chat] evidence_policy` / `evidence_min_semantic_score` 都有安全默认值，旧配置无需改写即可运行。`service_role`、`sb_secret_`、SMTP 凭据、模型 API Key 均未放入客户端。

本轮未创建真实账号，也未重复验证注册邮件投递、在线登录和永久注销；这些结论沿用 v0.2.0 的单账号源码端验收，不因版本号变化而扩展。

## 构建与验证

- `uv lock --check --offline` 通过；使用 Python 3.11.15、PyInstaller 6.22.3 和 Inno Setup 6.7.3，从固定锁文件构建。
- 完整 `uv run pytest -q`：**553 passed**，耗时 2344.87 秒；1 条预期警告来自备份测试刻意创建重复 `manifest.json`。与 2026-11-25 记录一致。
- `dist/RAGDB/RAGDB-CLI.exe --self-test` 通过：`imports`、`offline assets`、`retrieval evaluation`、`isolated reader`、`backup restore` 五项。
- 冻结 CLI `version` 输出 `0.3.0`；安装程序 `ProductVersion` 为 `0.3.0`。
- **本轮未做隔离 AppId 的安装 / 卸载冒烟**。v0.1.1 和 v0.2.0 已用独立 AppId 验证过同一套 Inno Setup 流程；本次 `packaging/installer.iss` 除版本号外无改动，用户本机原安装未被替换或覆盖，需要时可由用户关闭旧版后自行覆盖安装。

构建过程中修正了 `scripts/build_windows.ps1`：PowerShell 5.1 会把 `uv sync`、PyInstaller 写到 stderr 的进度信息提升为终止错误，现在原生命令段改用 `Continue` 并按退出码判断，纯 PowerShell 步骤仍保持 `Stop`。

## 发布文件

| 文件 | 大小（字节） | SHA256 |
| --- | ---: | --- |
| `RAGDB-0.3.0-windows-x64-setup.exe` | 409718419 | `c150a26521f67c890f6e3ea0697bf0c00877082a54a9358787b18a98669888d0` |
| `SHA256SUMS.txt` | 101 | `50448e23a43f7dbe622596a7136abd59c79cb8e8cceef92c46c64c2e9028a51a` |

安装程序未签名，不包含 Ollama、模型权重、Tesseract OCR 或模型 API Key。

## GitHub 发布核对

[GitHub Release v0.3.0](https://github.com/Qorq-byte/RAG-desktop/releases/tag/v0.3.0) 已公开发布并设为 **Latest**，非草稿、非预发布；标签指向构建提交 `4213e095d032b32d0a16e24a3c8584120ac30e77`。安装程序与校验文件的远端状态均为 `uploaded`，GitHub 返回的大小与 `sha256:` 摘要逐项等于上表本地结果：

| 资产 | 远端大小 | 远端 `sha256:` |
| --- | ---: | --- |
| `RAGDB-0.3.0-windows-x64-setup.exe` | 409718419 | `c150a26521f67c890f6e3ea0697bf0c00877082a54a9358787b18a98669888d0` |
| `SHA256SUMS.txt` | 101 | `50448e23a43f7dbe622596a7136abd59c79cb8e8cceef92c46c64c2e9028a51a` |

v0.2.0、v0.1.1 和 v0.1.0 的发布记录与资产均保留。
