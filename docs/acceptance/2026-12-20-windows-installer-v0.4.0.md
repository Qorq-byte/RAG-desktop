# RAGDB v0.4.0 · Windows x64 安装与运行验收

本版基于 `f2a6c69`，版本和打包提交为 `8281544`。相对 v0.3.0 的变化见[中文更新日志](../../CHANGELOG.md)，检索与性能对照见[项目优化验收](2026-12-19-project-optimization.md)。下文只记录 v0.4.0 的发布验证。

## 环境与构建

- Windows x64，Python 3.11.15，PySide6 6.11.2，PyInstaller 6.22.3，Inno Setup 6.7.3。
- `uv lock --check --offline` 解析 162 个包。`uv sync --frozen --inexact --offline` 仅更新项目自身的可编辑安装，保留已有第三方包。模块版本、发行元数据、CLI、pyproject.toml、uv.lock 和安装脚本都指向 0.4.0。
- 复用 [Windows 构建配置](../../packaging/windows.spec)，为保留以往版本，单独指定新 `--workpath` 和 `--distpath`。在隔离目录编译与仓库一致的 [Inno Setup 脚本](../../packaging/installer.iss)。GUI 和 CLI 都嵌入 Windows 文件及产品版本。
- PyInstaller 记录了可选的 Chroma FastAPI 服务端、TensorBoard、tiktoken 数据收集、`_cffi_backend`、`importlib_resources.trees`、`scipy.special._cdflib`、非 Windows 的 libgomp 路径和第三方弃用提示。本次以桌面和 CLI 实际运行验证所用路径，未验证所有可选扩展。
- 全量 `python -m pytest -q` 在临时工作区、Qt offscreen 和禁用系统凭据的测试配置中运行，**899 项通过，0 失败，0 跳过**，400.36 秒。唯一警告来自无效备份用例刻意构造的重复 `manifest.json`。Ruff、PowerShell 解析、Git 空白检查均通过。

## 安装测试范围

本机已登记早期的 v0.1.0。为避免替换正式卸载项，安装验收使用同一份发布程序的 `/RAGDBInstallCheck=1` 参数、全新的中文含空格路径和隔离的测试配置。该开关为 AppId 添加固定的 `-InstallCheck` 后缀，不读取上次安装目录，不创建快捷方式或自动启动应用。**普通用户安装时不需要此开关。** 测试模式只隔离安装标识和快捷方式，测试进程另行设置本地资料目录。

|检查|结果|
|---|---|
|安装前|GUI、CLI 的文件版本与产品版本均为 0.4.0。逐一比对两个 EXE 的 112 个应用模块、各自启动器，以及 39 份应用资源和评估集。校验通过。冻结 CLI 的五项自检通过。|
|安装程序|Inno Setup 编译成功，产品版本 0.4.0，文件版本 0.4.0.0。实际安装返回 0，无需重启。隔离安装登记版本为 0.4.0。|
|安装目录|排除 Inno 自身生成的卸载器与日志后，8,253 个应用文件、1,064,663,364 字节。每个相对路径、文件长度和 SHA256 均与构建目录相符。未发现个人配置、工作目录记录或本机数据库。|
|用户界面|实际启动 Windows 原生窗口，识别到「RAG · 欢迎」，在该进程自己的窗口触发 End，确认进入「RAG DB · 登录 / 注册」，程序定时退出，返回 0。另做默认配置和中文含空格显式配置的 Qt 离屏启动，两次均返回 0。|
|配置与诊断|首次启动生成包含公开认证配置的独立默认配置，显式配置启动不改写原文件或创建默认库。CLI 帮助、`version`、`doctor --quick` 和 `doctor` 成功。快速检查在精简 PATH 下提示缺少 Git，恢复 Git 路径后完整诊断 11 项通过，1 条新资料目录尚未创建的提示。|
|安装后自检|`RAGDB-CLI.exe --self-test` 通过依赖导入、离线资源、固定检索评估、隔离读取及备份恢复五项。隔离读取用例主动模拟读取器失效，随后通过独立进程恢复。|
|离线定位|安装版使用包内 evidence_locations.json，共 19 题，Recall@3 为 1，MRR@3 为 0.964286，未定位标注为 0。|
|本机模型|安装版用已有 `BAAI/bge-small-zh-v1.5` 模型缓存评测 mixed_retrieval.json，15 份资料、22 题。Recall@3 和 MRR@3 均为 1。数据集指纹、嵌入与检索配置、各 K 指标、阶段召回、无答案统计及导入结果与源码同一数据集的验收记录一致。|
|卸载|仅运行测试登记指向的卸载程序，返回 0。独立安装目录和登记项均已移除。合成配置、评估报告的哈希不变。原有 v0.1.0 登记内容不变，其登记目录下在测试前后均未找到 RAGDB.exe。|

## 文件与校验

|文件|字节|SHA256|
|---|---:|---|
|`RAGDB-0.4.0-windows-x64-setup.exe`|409899198|`675fdcc9c501278eb48308d975b91c3b19a856fe9ded067bfe167110d2f357bb`|
|`SHA256SUMS.txt`|101|`76a3841e34a6ccc77f35eb685d65f9c8063eee7a23f715630b638759d0859b7f`|
|`CHANGELOG.zh-CN.md`|5647|`f1e25a9efc8ffea7f4e6f0ceaa665e736eddcf01a5fbe2908ed7820b57d87d58`|

安装包未签名，`SHA256SUMS.txt` 校验安装程序。Inno Setup 对文本版本字段补空格，首轮生成校验文件前的版本比较因此终止。提交 `b3bbafb` 修正 PowerShell 比较逻辑后，用原安装包重新执行版本和校验步骤，PowerShell 与 Python 分别计算出的结果一致。两次验证使用同一安装文件。请通过[使用指南中的命令](../user-guide.md#windows-安装版)核验[发布页](https://github.com/Qorq-byte/RAG-desktop/releases/tag/v0.4.0)下载的文件。

## 适用范围

- 未覆盖正式安装的原位升级和全新 Windows 虚拟机环境，未实际改写用户库。测试模式与正常安装共用打包内容，快捷方式、正式卸载项及原目录复用未实测。
- 使用真实本地嵌入，未使用真实邮箱和在线账号，未在安装版中测量外部问答或重排模型效果。安装包不含 Ollama、模型权重、Tesseract 或模型服务密钥。
- 首次打开旧库前，请用原版本[创建并校验备份](../user-guide.md#全库备份与恢复)。SQLite 数据结构会迁移至第 8 版。回退应搭配原版本与升级前副本。
