# RAGDB 进阶使用指南

本文适用于 v0.4.0。初次使用请看[中文快速开始](../README.zh-CN.md#快速开始)，老用户升级前请看[备份与恢复](#全库备份与恢复)和[中文更新日志](../CHANGELOG.md)。

## 要求与安装

- Python 3.11（项目不支持 3.12+）
- [uv](https://docs.astral.sh/uv/)
- Git（仅导入公开 GitHub 仓库时需要）

克隆项目后安装依赖：

```powershell
uv sync --frozen --inexact
```

安装后从项目根目录执行示例。`--inexact` 保留虚拟环境中的额外包。`--no-sync` 使用已同步的环境。命令里的尖括号表示需替换的 ID 或路径。

## 配置

源码默认读取当前目录的 `config.toml`。下面使用独立的 `config.local.toml`，避免覆盖已有配置。相对路径和 `.env` 以启动目录为准。需要从多处启动时，请为 `storage.data_dir` 使用绝对路径。

```powershell
if (-not (Test-Path -LiteralPath config.local.toml)) {
    Copy-Item -LiteralPath config.example.toml -Destination config.local.toml
}
```

在 `config.local.toml` 中可配置以下区域。

- `storage`：数据目录、SQLite 文件名和 Chroma 数据目录。
- `auth`：Supabase Project URL 和公开客户端 Key；当前源码必须配置，邮箱确认后才可使用工作台与知识库 CLI。
- `embedding`：本地或云端嵌入模型、批大小和云端 Base URL。
- `chunking`：文本切分大小与重叠字符数。
- `retrieval`：向量、关键词和最终结果的数量，以及 RRF 参数。
- `crawl`：网页抓取深度、页数、速率、超时和 User-Agent。
- `rerank`：是否启用重排序、模型与批大小。
- `ocr`：可选本机 Tesseract OCR 的开关、路径、语言与渲染 DPI。
- `chat`：本地 Ollama 或 OpenAI 兼容云端问答模型及其上下文预算。

程序的内置默认嵌入模型是 `BAAI/bge-small-zh-v1.5`；安装版初始配置使用 Ollama `embeddinggemma:latest`；实际以配置文件和数据库活动 profile 为准。选择 Sentence Transformers 模型后，首次实际导入或检索时可能下载该模型；`ragdb doctor` 不会下载模型。

如使用 OpenAI 兼容的云端嵌入，修改 `config.local.toml` 中已有的嵌入段。

```toml
[embedding]
provider = "cloud"
cloud_model = "text-embedding-3-small"
cloud_base_url = "https://api.openai.com/v1"
```

将密钥放在系统环境变量或项目目录下的 `.env`（不提交到仓库），而不是 TOML 文件；也可以在桌面设置页录入，由系统凭据库保管：

```text
RAGDB_EMBEDDING__CLOUD_API_KEY=your-secret-key
RAGDB_CHAT__CLOUD_API_KEY=your-secret-key
```

可通过全局选项选择另一份配置：

```powershell
uv run --frozen --no-sync ragdb --config .\my-config.toml doctor
```

## 快速开始

在 Supabase 中启用邮箱确认，并在 `config.local.toml` 的 `[auth]` 填写 `url` 和 `publishable_key`。仅使用公开的 publishable 或 anon 客户端密钥，切勿使用 service_role 或 secret。首次注册需要验证码和设置密码。已有账号可直接登录。无认证配置时可使用诊断、帮助及临时合成库评估。

```powershell
uv run --frozen --no-sync ragdb --config config.local.toml auth register you@example.com
uv run --frozen --no-sync ragdb --config config.local.toml auth verify you@example.com
uv run --frozen --no-sync ragdb --config config.local.toml auth login you@example.com
uv run --frozen --no-sync ragdb --config config.local.toml auth status
```

`auth register` 只需邮箱并发送验证码；`auth verify` 隐蔽读取邮件中的完整数字验证码，验证成功后才提示设置密码。位数由 Supabase 项目设置决定；过期或未收到时可执行 `auth resend you@example.com`。密码也在终端隐藏输入。Supabase 的 **Magic Link** 邮件模板须包含 `{{ .Token }}`。每条知识库命令都在线检查账号；`auth logout` 清除本机登录状态。不同账号的数据库分别位于 `<storage.data_dir>/accounts/<账号 UUID>/`；没有账号归属的旧资料不会自动移入账号目录。首次打开旧库前，请先看[备份与恢复](#全库备份与恢复)。

创建集合：

```powershell
uv run --frozen --no-sync ragdb --config config.local.toml collection create ai-notes --description "AI 学习资料"
```

导入一个文件、整个目录或手工文本：

```powershell
uv run --frozen --no-sync ragdb --config config.local.toml ingest file .\notes\attention.md --collection ai-notes --tag transformer --course NLP
uv run --frozen --no-sync ragdb --config config.local.toml ingest directory .\papers --collection ai-notes
uv run --frozen --no-sync ragdb --config config.local.toml ingest text "RAG 将检索结果注入生成提示词。" --collection ai-notes --title "学习笔记"
```

检索并按元数据过滤：

```powershell
uv run --frozen --no-sync ragdb --config config.local.toml search "注意力机制如何工作？" --collection ai-notes --tag transformer
uv run --frozen --no-sync ragdb --config config.local.toml search "向量检索" --collection ai-notes --date-from 2026-01-01
```

关键词检索优先返回精确短语命中，再为中文长问检查 BM25 排在前列的候选。补召回要求多个不同的相邻双字片段重合，并保留查询中的英文术语、错误码和代码标识要求。中英混合短问可回退到保留术语和关键信息的分层匹配。各层都应用同一组集合与元数据条件。已有全文索引可直接使用。

## 检索增强问答

问答将当前集合的检索证据提供给模型，并要求按来源编号引用；仍应核对引用，不能保证模型始终正确。默认调用本机 Ollama；也可将 `chat.provider` 改为 `cloud`，并通过环境变量配置 `RAGDB_CHAT__CLOUD_API_KEY`。

```powershell
uv run --frozen --no-sync ragdb --config config.local.toml chat ask "RAG 的检索与生成如何协作？" --collection ai-notes
uv run --frozen --no-sync ragdb --config config.local.toml chat ask "请再举一个例子" --collection ai-notes --session <SESSION_ID>
uv run --frozen --no-sync ragdb --config config.local.toml chat session list --collection ai-notes
uv run --frozen --no-sync ragdb --config config.local.toml chat session show <SESSION_ID> --collection ai-notes
uv run --frozen --no-sync ragdb --config config.local.toml chat session delete <SESSION_ID> --collection ai-notes
```

会话历史按最初创建时的集合归档，同一会话可以切换集合继续提问；每次提问只检索当时所选集合。归档位置不随切换移动，删除归档集合仍会同时删除其会话。没有检索到足够证据时，系统不会调用模型，而会明确说明无法依据知识库回答。

## 学习内容生成

可依据集合内检索证据生成摘要、提纲、学习笔记、练习题或知识卡片；使用 `--source-id` 可限定单一资料。生成结果会连同引用片段和位置保存。新产物优先展示生成时的片段，旧产物在无法核对原版本时会提示不可用。证据不足、生成被截断或引用编号无效时不会写入残缺产物。

```powershell
uv run --frozen --no-sync ragdb --config config.local.toml generate summary "Transformer 核心思想" --collection ai-notes
uv run --frozen --no-sync ragdb --config config.local.toml generate outline "课程复习提纲" --collection ai-notes
uv run --frozen --no-sync ragdb --config config.local.toml generate notes "注意力机制" --collection ai-notes --source-id <SOURCE_ID>
uv run --frozen --no-sync ragdb --config config.local.toml generate quiz "RAG 基础" --collection ai-notes
uv run --frozen --no-sync ragdb --config config.local.toml generate cards "关键术语" --collection ai-notes
uv run --frozen --no-sync ragdb --config config.local.toml artifact list --collection ai-notes
uv run --frozen --no-sync ragdb --config config.local.toml artifact show <ARTIFACT_ID> --collection ai-notes
uv run --frozen --no-sync ragdb --config config.local.toml artifact delete <ARTIFACT_ID> --collection ai-notes
```

管理集合和资料来源：

```powershell
uv run --frozen --no-sync ragdb --config config.local.toml collection list
uv run --frozen --no-sync ragdb --config config.local.toml collection info ai-notes
uv run --frozen --no-sync ragdb --config config.local.toml source list --collection ai-notes
uv run --frozen --no-sync ragdb --config config.local.toml source show <SOURCE_ID>
```

删除集合或来源会删除其索引；不使用 `--yes` 时会要求确认：

```powershell
uv run --frozen --no-sync ragdb --config config.local.toml source delete <SOURCE_ID>
uv run --frozen --no-sync ragdb --config config.local.toml collection delete ai-notes
```

## 网页、仓库与目录同步

抓取网页并导入指定集合：

```powershell
uv run --frozen --no-sync ragdb --config config.local.toml crawl https://example.com/article --collection ai-notes
```

导入公开 GitHub 仓库：

```powershell
uv run --frozen --no-sync ragdb --config config.local.toml repo https://github.com/owner/repository --collection ai-notes
```

监听本地目录。监听在当前终端前台运行，按 `Ctrl+C` 停止：

```powershell
uv run --frozen --no-sync ragdb --config config.local.toml watch start .\notes --collection ai-notes
```

查看说明或重建某个集合的本地资料索引：

```powershell
uv run --frozen --no-sync ragdb --config config.local.toml watch status
uv run --frozen --no-sync ragdb --config config.local.toml reindex --collection ai-notes
```

重建会按当前切分参数重新解析本地文件，即使内容没有变化。失败文件逐项报告，最终返回非零退出码。监听可识别原子替换和移入事件。重复导入相同 GitHub 仓库时按仓库与相对路径识别来源。

## 环境诊断

快速检查只探测 Python 依赖能否定位，完整诊断还会实际导入依赖。桌面端的“任务与诊断”提供对应的两个按钮。

```powershell
uv run --frozen --no-sync ragdb --config config.local.toml doctor --quick
uv run --frozen --no-sync ragdb --config config.local.toml doctor
```

该命令按检查项输出“通过”、“警告”或“失败”，并在警告或失败时给出修复建议。它会检查 Python 版本、配置解析、数据目录权限、SQLite FTS5、ChromaDB、Git、本地嵌入依赖，以及启用云端嵌入时的模型、Base URL 和密钥配置。

诊断不会下载模型、调用云端 API、创建知识库索引或修改已有资料。仅出现“失败”时命令以非零状态退出；只有“警告”时仍以 0 退出。

扫描 PDF 可启用本机 Tesseract；将下面的示例路径替换为自己的安装位置：

```toml
[ocr]
enabled = true
executable_path = "C:/Program Files/Tesseract-OCR/tesseract.exe"
languages = "chi_sim+eng"
```

更换嵌入供应商或模型时，请使用桌面端“左上角个人菜单 → 模型 → 重建并切换”重建所有集合。`ragdb reindex` 只重新处理指定集合中可访问的本地文件，不能完成全局嵌入模型切换。

桌面选择集合后，在“任务与诊断”查看“最近任务”和“操作日志”。文件、目录、文本、网页、GitHub 仓库导入都会记录开始与结束状态；最近任务显示新增、更新、跳过和失败数量。导入结束立即刷新，页面打开时每 2 秒刷新；也可点击“刷新记录”。记录随知识库保存，重启后仍可查看。

也可通过 CLI 查看历史任务和操作日志：

```powershell
uv run --frozen --no-sync ragdb --config config.local.toml task list --collection ai-notes
uv run --frozen --no-sync ragdb --config config.local.toml task show <TASK_ID>
uv run --frozen --no-sync ragdb --config config.local.toml log list --collection ai-notes
```

旧版没有写入的导入记录不会自动补齐。本项修复已包含在 v0.1.1 安装包中。见[导入记录修复验收](acceptance/2026-09-27-import-records.md)。

### 检索诊断与运行时缓存

运行时会在同一桌面会话内复用当前嵌入适配器和已启用的重排器，避免每次打开检索或问答页面都重新构造模型；窗口关闭时释放这些适配器。更换嵌入模型、地址或凭据后，对应缓存会失效，重建完成后使用新的活动配置。

CLI 的单条命令也会在命令结束时复用并关闭同一个运行时；即使命令因资料不存在或存储错误提前退出，也会执行适配器清理。

将 `log_level` 临时设为 `DEBUG`，即可在控制台和 `<storage.data_dir>/accounts/<账号 UUID>/logs/ragdb.log` 查看不含问题正文的检索诊断：嵌入、向量检索、关键词检索、融合和重排各阶段耗时，以及各阶段候选数量。日志不会记录 API Key 或查询文本；恢复为 `INFO` 可减少诊断噪声。

## 数据与隐私

默认数据保存在 `.data/`，其中包含 SQLite、Chroma 索引、历史会话和学习产物；该目录已被 Git 忽略。使用云端嵌入时，待嵌入的文本会发送至你配置的服务。请勿将 `.env`、API Key 或本地知识库数据提交到版本控制。

## 桌面工作台

完成安装和账号配置后，从项目目录启动。若当前终端在其他目录，先用 `Set-Location -LiteralPath <项目目录>` 切换到项目根目录。

```powershell
uv run --frozen --no-sync ragdb-gui --config config.local.toml
# 同一入口也可以用模块启动
uv run --frozen --no-sync python -m ragdb.desktop.app --config config.local.toml
```

工作台采用可折叠的分组导航，并支持跟随系统、浅色和深色主题。它包含概览、集合与资料导入、可追溯检索、持久化问答、学习产物、任务日志、环境诊断和模型设置；检索结果与回答引用可在右侧详情栏核验。耗时导入、检索及模型调用在后台执行。

左上角个人资料卡片显示当前账号的名称、邮箱和头像。点击后可打开“个人资料”查看只读账号邮箱并修改本机头像、显示名称与兴趣爱好；“模型”进入原有模型配置页；“设置”可切换主题、减少动效、通过邮箱验证码重设密码、退出登录或永久注销账号。个人资料存放在当前账号的知识库目录下，不会与同机其他账号共享。重设密码完成后会退出当前登录，请用新密码重新登录。永久注销需要新的邮箱验证码并输入“永久删除”；服务端删除成功后仅清理当前账号的本机知识库、会话和个人资料。其他账号的资料及未归属账号的旧资料不会删除。

首次进入“概览”，根据引导新建集合或选择已有集合。新建集合后会自动选中。导入时可查看当前文件、阶段和数量，取消将在当前解析或请求返回后生效，已发布的文件保留。打开“集合与资料”，选择一条已索引资料，点击“查看原文”分页查看当前索引中的文字。需要核对旧版本时，请查看历史引用快照。

“概览”在打开时立即刷新，显示期间每 2 秒更新当前集合的资料、归档会话、学习产物总数和最近任务数量。会话总数包含较早历史记录；跨集合续聊仍按原归档集合计数。“最近任务”最多统计最近 20 条，与任务页一致。读取失败时显示 `—` 并自动重试。

启动时先显示原生欢迎页：20 张本地图片卡片从散落聚成横列，再展开圆环。**向下滚动**使圆环变为底部弧带，继续滚动让图片沿弧线依次移出；移动鼠标会带动弧带横向视差，悬停图片可翻转，上滚可返回。图片全部移出后，再向下滚动一下，直接显示登录 / 注册页面；认证成功后进入导航工作台。注册顺序是邮箱、邮件验证码、密码。支持触控板、触摸滑动，以及方向键 / PageUp / PageDown；`Home` 返回开头，`End` 或 `Esc` 直接到认证页。“减少动效”偏好直接显示认证页。

欢迎页图片随程序打包，离线可用；点击进入前不会初始化知识库或调用模型。进入时后台初始化，失败则留在欢迎页并允许检查配置后重试。窗口大小和最大化状态会传递到工作台，内部页面切换不会重播开场。

顶部图标切换浅色、深色或跟随系统。侧栏使用图形图标和选中底色标识当前页面。

标题操作按钮保留悬停动效。开启“减少动效”可关闭这些效果。

侧边栏底部提供**扇形图片轮播**：七张卡片错峰入场，悬停时抬升并让相邻卡片让位；将鼠标放在图片区域，向下滚动查看下一张、向上滚动查看上一张；支持触控板及聚焦卡片区域后的左右方向键，循环浏览十张本地图片。连续滚动会立即更新切换目标，中途反向也能平滑衔接，无需等待上一张动画结束。点击底部 **“移除底部卡片”** 隐藏整个组件，点击 **“添加底部卡片”** 恢复，重启后保留选择。折叠导航会暂时隐藏卡片；窗口高度不足时显示调整窗口的提示，空间足够后自动恢复。支持深浅主题与减少动效，运行时无需联网。

侧栏可拖拽调整宽度，宽度、折叠状态和详情栏开合偏好在重启时恢复。窗口宽度低于 1100 像素时，侧栏临时收起，检索、问答、学习页面的详情可通过弹窗查看。低于 900 像素时可用下拉框切换集合，任务标签移至侧边。工作台支持宽度至少 720 像素。`Ctrl+1` 至 `Ctrl+7` 切换页面，`Ctrl+7` 打开模型设置，`Ctrl+B` 在宽窗折叠或展开导航，在窄窗打开菜单。编辑多行文本或阅读对话时部分快捷键让给文本控件。

### 实时问答

输入框上方会明确显示“当前提问集合：XXX”。点击旁边的“切换集合”即可选择其他知识集合，顶部、侧栏和资料列表会同步更新。切换集合只改变后续问题的检索范围，当前会话、历史消息、引用和未发送草稿保持不变；只有主动选择会话或点击“新会话”才切换会话。若需将上一集合的对话历史也排除在模型上下文之外，请同时点击“新会话”。失败后的重试使用当前显示的集合。回答生成期间暂时禁用集合切换。尚未选择集合时显示“选择集合”，没有集合时引导创建。

删除会话：点击会话下拉框旁的“管理会话”，勾选要删除的一条或多条记录，点击“删除所选”并确认。可全选、取消全选，也能管理最近20条之外的历史会话。删除会话会一并删除其消息与引用，知识库资料保留；删除当前会话后切回新会话，未发送草稿保留。回答生成期间暂不可删除。此功能已包含在 v0.1.1 安装包。

在“问答”选择集合后，输入问题按Enter发送，Shift+Enter换行。问题靠右立即显示，回答靠左逐步出现；检索、连接模型、生成阶段和耗时实时更新。生成过程中可点“停止生成”；失败或停止后可重试，已显示的部分回答会留在当前页面并标记未保存。

回答支持Markdown、代码块、复制和引用详情；上滚查看历史时不会强制滚回底部，可点“回到最新回答”。历史会话中的引用也能重新查看。完整成功的问答才会保存；部分回答不进入后续模型上下文。服务明确不支持流式时，可手动选择“非流式重试”。停止须等待当前检索或网络操作返回，不会强制终止后台线程。

桌面和 CLI 问答默认使用 `[chat]` 中的 `evidence_policy = "guarded"`。证据先经过候选筛选和字数预算。若问题包含明确的代码标识、命令参数、可识别的产品编号或 HTTP 状态码，本轮实际入模的证据须覆盖这些标识。资料不足时，应用直接显示提示并保存无引用的会话轮次。

本地 `BAAI/bge-small-zh-v1.5` 的纯向量候选使用 `0.54` 分数门槛，关键词命中仍可入选。这个值对应当前 Chroma 距离转换后的分数。其他嵌入模型默认使用标识校验，可在同一节设置 `evidence_min_semantic_score`，按自己的标注数据校准。`evidence_policy = "unfiltered"` 可用于与原有入模逻辑对照。

此交互已随 v0.1.1 发布；详见[问答验收](acceptance/2026-09-27-chat-conversation.md)。

### 模型设置

打开左上角个人资料菜单中的“模型”。“问答/生成”用于检索增强问答和学习内容生成；“嵌入”用于将资料与查询转换成检索向量。两者可分别选择本地服务或 OpenAI 兼容云端服务。

1. 问答/生成：选择“本地 Ollama”时，先启动 Ollama，在页面刷新已安装模型列表，填写模型名和服务地址（默认 `http://127.0.0.1:11434`）；选择“云端 / OpenAI 兼容”时，填写模型名、Base URL 和 API Key。按“测试连接”，确认成功后按“保存并应用”。保存后，后续问答与学习生成请求使用新设置；重启后仍会读取保存的设置。
2. 嵌入：可选择“本地 Sentence Transformers”并填写模型名，也可先在 Ollama 安装嵌入模型（如 `ollama pull embeddinggemma`），选择“本地 Ollama”，填写模型名和服务地址（默认 `http://127.0.0.1:11434`），或选择“云端 / OpenAI 兼容”并填写模型名、Base URL 和 API Key。先“测试连接”，再按“重建并切换”。确认对话框会显示需重建的集合数。所有集合重建并验证成功后才启用新模型；单独修改 `config.toml` 不能替换已有索引的活动模型。

云端嵌入必须选择支持 OpenAI 兼容 `/embeddings` 接口的**嵌入模型**，不能直接填写聊天模型。地址可填写 API 基础地址或完整 `/embeddings` 地址。例如，按[硅基流动官方嵌入文档](https://docs.siliconflow.cn/docs/api/embeddings-post)，可填写 `https://api.siliconflow.cn/v1`，模型填写服务商提供的嵌入模型名称（如 `BAAI/bge-m3`）；实际可用性、权限和额度以你的账号为准。

已生效的云端嵌入模型只更换 API Key 时，按钮会显示“保存密钥”：用固定短文本验证成功后保存，无需重建索引；验证失败时保留原密钥。更换服务地址或模型仍需“重建并切换”。连接错误会提示密钥、接口/模型、权限或额度问题，不显示服务商原始错误正文。

本地嵌入模型首次加载可能需要下载；请预留磁盘空间和时间。重建会处理所有集合当前资料切片，期间导入和删除暂停。取消后会等待当前模型请求结束并清理暂存向量；失败或取消时继续使用旧索引，可修复原因后重试。旧向量命名空间会保留，因此重建完成后的磁盘占用可能增加。

写入完成后会显示“验证新索引可查询性”：程序释放自己的写入客户端，再对每个非空集合查询并核对当前资料代次，全部通过后才切换模型。校验复用已有向量，不额外请求嵌入模型；切片进度达到总数时仍可能正在校验。校验失败或取消会保留旧活动模型、旧索引和关键词索引，修复原因后可重新执行。

Chroma 1.5.9 的微型索引曾出现 `Nothing found on disk`。遇到这一特定错误时，程序使用一个独立读取进程重建读取环境（最多一次，30秒超时），不关闭其他使用者、不修改索引、不循环睡眠。固定96轮384次查询全部成功，其中6次通过隔离读取恢复。上游精确根因尚未证明解决；独立读取仍失败时保留原错误并拒绝发布/清理。只有经过校验的新索引才会发布，旧索引清理仍需单独预览和确认。

云端“测试连接”仅发送固定短文本；云端嵌入的“重建并切换”会向所选服务发送**所有集合的当前资料切片**，可能产生费用。执行前核对服务地址和数据使用范围。测试连接不会修改知识库索引。

页面中的 API Key 输入框留空表示沿用该服务地址已保存的密钥；“清除已保存密钥”会从系统凭据库删除所选目标的密钥。更换云端服务地址时需要重新提供密钥。系统凭据库不可用时，无法安全保存或清除密钥；请修复系统凭据服务，或使用环境变量／`.env` 提供密钥，程序不会将其退回写入明文 TOML。

环境变量和 `.env` 中的字段优先于 `config.toml` 与页面设置，页面会标明来源并锁定被接管的字段。例如 `RAGDB_CHAT__CLOUD_API_KEY` 和 `RAGDB_EMBEDDING__CLOUD_API_KEY` 分别设置两类云端密钥。修改这些外部值后重启应用；不要将 `.env`、密钥或实际知识库数据提交到 Git。

问答模型名称与 Base URL 应从服务商控制台获取，并与所选接口匹配。不要把聊天模型填写到嵌入配置中。已有资料库更换嵌入模型时，应在模型设置页执行“重建并切换”。如果索引已切换但配置文件同步失败，数据库活动配置优先。下次启动仅尝试补写原路径中未被手动修改的配置。

### 旧向量索引维护

模型重建后，可以在“任务与诊断 → 索引维护”点击“预览旧索引”。页面会列出活动索引、可清理的旧索引和需人工核查的对象；预览本身不删除数据，向量条数也不等于可以释放的磁盘字节数。

确认清单后点击“清理预览中的旧索引”，在确认框中核对目标。清理只作用于已确认归属且已停用的索引；当前活动索引始终保护。清理后的旧模型需要重新生成向量才能再次使用。

CLI 支持相同流程：

```powershell
uv run --frozen --no-sync ragdb --config config.local.toml index list-stale
uv run --frozen --no-sync ragdb --config config.local.toml index clean-stale --preview-id "<上一步输出的预览标识>" --confirm
```

执行前会重新核对预览、活动模型和集合身份。期间发生索引或集合变化时，旧预览失效，需要重新预览并确认。已有导入或重建任务时清理会被拒绝；清理执行期间导入、删除和重建暂时互斥，当前索引继续用于检索。

如果当前资料的活动索引缺失、向量条数不足或暂时无法检索，程序会保留旧索引并拒绝清理。归属元数据缺失、名称不符合规则或所属知识集合已经删除的对象仅提示人工核查，不支持强制清理。清理不会调用嵌入或聊天服务，也不需要云端 API Key。

部分清理失败时，界面和 CLI 会显示已清理与未清理的目标；修复问题后重新预览即可重试。操作日志可通过 `ragdb log list` 查看；日志保存开始/结束清单，不包含资料正文或密钥。Chroma 何时实际回收磁盘空间取决于其存储机制。

### 全库备份与恢复

桌面打开“任务与诊断 → 备份与恢复”，可创建 ZIP、校验或恢复。恢复目录必须不存在，原库不会被覆盖。

```powershell
uv run --frozen --no-sync ragdb --config config.local.toml backup create D:/backups/library.zip
uv run --frozen --no-sync ragdb --config config.local.toml backup verify D:/backups/library.zip
uv run --frozen --no-sync ragdb --config config.local.toml backup restore D:/backups/library.zip D:/restored-library
uv run --frozen --no-sync ragdb-gui --config D:/restored-library/config.toml
```

备份包含所有已入库正文、向量及旧命名空间、对话、学习产物、业务日志和不含密钥的配置。库外原文件与模型缓存不复制，原始路径/URL仍作为来源引用；换机器后需重新配置密钥和模型服务。创建时暂停资料写入；恢复时逐文件校验SHA256与SQLite完整性，失败不发布新目录。备份文件含资料正文，请保存在你信任的位置。

v0.4.0 将 SQLite 结构升级到第 8 版，新增学习引用摘录。首次升级前，用原版本创建并校验备份，关闭其他写入程序。恢复时请先确认当前登录账号，程序会将副本放入 `<目标>/accounts/<当前账号 UUID>/`，根目录生成使用当前认证配置的 `config.toml`。恢复时核对活动向量、资料版本和数量，必要时在副本修复全文索引。归档原件保持不变。需要回到老版本时，请用匹配版本和升级前的副本，避免让老程序写入第 8 版数据库。

### 检索质量评估

```powershell
# 临时合成库，使用示例配置中的本地嵌入模型
uv run --frozen --no-sync ragdb --config config.example.toml evaluate run report.json
# 无需模型服务的离线管线冒烟
uv run --frozen --no-sync ragdb --config config.example.toml evaluate run offline-report.json --offline
# 含定位标注与无答案题的检索和证据评估
uv run --frozen --no-sync ragdb --config config.example.toml evaluate run locations.json --offline --dataset src/ragdb/evaluation_data/evidence_locations.json
# 对已有集合使用自己的标注
uv run --frozen --no-sync ragdb --config config.local.toml evaluate run my-report.json --dataset labels.json --collection 我的集合 --k 5
```

临时基准无需账号，`--offline` 使用字符双字哈希嵌入并跳过模型重排。`--collection` 需要已验证账号及标注文件，使用该账号现有集合的活动嵌入配置。为方便比较，请在评估期间暂停导入、删除和重建，并使用相同的标注文件与模型配置。使用云端嵌入时，查询会发送给所选服务，临时基准还会发送合成资料。

可用以下 JSON 结构标注已有集合。相关性分值须为正数，`filters` 为可选字段。资料默认使用完整来源 URI 标识，带 `evaluation_id` 的评估资料使用该值。无答案题设为 `expect_no_answer: true` 并保留空 `relevant`，数据集至少包含一道有相关资料的题。

```json
{
  "name": "my-eval",
  "queries": [
    {"id": "q1", "query": "问题", "relevant": {"完整资料URI": 1}},
    {"id": "q2", "query": "资料中没有答案的问题", "expect_no_answer": true, "relevant": {}}
  ]
}
```

- `metrics_at_k` 提供来源级 Recall、Precision、Hit Rate、截断 MRR 和 nDCG，涵盖 K 为 1、3、5、10 和自定义值。`--k` 决定阈值使用的 K。默认门槛为 Recall≥0.8、MRR≥0.75，未达标时保留报告并退出 1。已有报告会保留原内容。
- 先按来源去重，Precision 的分母固定为 K，Hit Rate 是前 K 条至少命中一个相关来源的正例比例。平均、P50、P95 耗时包含负例。
- 可用 `relevant_chunks` 指定 `source` 与 `quote`，例见[定位数据集](../src/ragdb/evaluation_data/evidence_locations.json)。原文在同一来源内需唯一定位到一个活动片段，缺失计零，跨片段歧义会报错。`chunk_metrics` 按原始片段顺序计算召回，并检查标注原文是否进入提示词预算。
- `ranked_chunks` 保留逐题的向量、关键词、融合、可选重排和最终切片。`stage_recall` 按各阶段实际候选数统计相关来源覆盖。`diagnosis` 结合活动索引记录区分未入索引、未进候选、排名截断和证据预算截断。
- `evidence` 使用工作台的证据选取逻辑，记录入模的切片 ID 和字符数。无答案题单独统计关键词候选、取回结果与入模证据。报告衡量检索和证据覆盖，回答正确性需要单独评估。
- `evidence_decision` 逐题记录入模、无检索结果、低于分数门槛或缺少明确标识等结果。报告同时保存生效的 `retrieval.evidence_policy` 和 `retrieval.evidence_min_semantic_score`，可用同一份标注比较策略启用前后的入模覆盖。

可在两份临时配置中将 `[retrieval]` 的 `keyword_match` 分别设为 `strict` 和 `layered`，用同一份[中文关键词基准](../src/ragdb/evaluation_data/chinese_keyword.json)作为 `--dataset` 运行对照。`strict` 使用原有精确规则，`layered` 增加有限的中文补召回。策略会写入报告的 `retrieval.keyword_match`。比较时可查看 `stage_recall.keyword`、`stage_latency_ms.keyword.p95` 和 `no_answer_queries.with_keyword_candidates`。

前后对照和适用范围见[五组评估](acceptance/2026-12-19-project-optimization.md)。另保留[11 月历史基线](acceptance/2026-11-25-recall-baseline-offline.json)。

### Windows 安装版

从 [GitHub Release v0.4.0](https://github.com/Qorq-byte/RAG-desktop/releases/tag/v0.4.0) 下载 [Windows x64 安装包](https://github.com/Qorq-byte/RAG-desktop/releases/download/v0.4.0/RAGDB-0.4.0-windows-x64-setup.exe)和 [SHA256SUMS.txt](https://github.com/Qorq-byte/RAG-desktop/releases/download/v0.4.0/SHA256SUMS.txt)。安装程序未签名。把两个文件放在同一目录，在该目录打开 PowerShell 运行以下检查。哈希不同请停止安装，重新核对发布来源、文件名和版本。

```powershell
$file = 'RAGDB-0.4.0-windows-x64-setup.exe'
$actual = (Get-FileHash -Algorithm SHA256 -LiteralPath $file).Hash.ToLowerInvariant()
$expected = Get-Content -LiteralPath .\SHA256SUMS.txt -Encoding ASCII -Raw
if ($expected.Trim() -cne "$actual  $file") { throw 'SHA256 mismatch' }
"SHA256 OK  $actual"
```

升级前用旧版创建并校验备份，关闭所有 RAGDB 窗口与正在运行的命令。原位升级沿用正式应用标识，安装前核对目标是原程序目录。无需先卸载。首次打开旧库会迁移至第 8 版，未归属账号的资料不会自动分配。安装后从开始菜单打开 RAGDB，安装目录内还提供 `RAGDB-CLI.exe`，无需另装 Python。安装验证、版本与校验值详见[本版验收](acceptance/2026-12-20-windows-installer-v0.4.0.md)。

程序默认安装到 `%LOCALAPPDATA%/Programs/RAGDB`，配置和资料存放在 `%LOCALAPPDATA%/RAGDB`。卸载保留资料目录。安装版提供公开的注册认证客户端配置；旧配置的认证两项均为空时，运行期间自动补用内置公开配置而不写回文件。初始嵌入配置为 Ollama `embeddinggemma:latest`；需要本机 Ollama 服务及已安装模型，也可在个人菜单 → 模型中选择其他本地模型或云端服务。模型权重、OCR 程序和模型 API 密钥不随安装包分发。恢复库可用 `RAGDB.exe --config D:/restored-library/config.toml` 打开。

复现构建：安装Inno Setup后执行 `./scripts/build_windows.ps1 -InnoCompiler "完整ISCC.exe路径"`。开发环境正在使用时，可加 `-EnvironmentPath "独立构建环境目录"`。生成安装程序及 `SHA256SUMS.txt`；细节和安装/卸载证据见验收记录。
