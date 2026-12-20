# RAG Desktop 审计与实施计划 · 2026-12-19

本文固定修改前证据。用函数名和起点行号定位，后续行号可能变化。最终验收另记，历史报告保留。

## 0. 工作区和验证边界

- 审计开始时为 `main...origin/main`，`d6ad5ea`，远端 `https://github.com/Qorq-byte/RAG-desktop.git`。最近提交依次为 d6ad5ea、4213e09、a311ea1、b355283、3231cb7、049b778、3e40bfe。已暂存与未暂存的跟踪文件均为 0。原有的一份未跟踪本地记录保持不变。仓库内未检出 AGENTS.md 或 .github 工作流。
- 读取双语 README、使用指南、贡献及安全说明、计划和验收历史。历史 `task_plan.md` 顶部仍提 v0.2.0，源码、锁文件及 11 月 28 日发布记录已为 v0.3.0。历史 553 项通过属于旧环境。已有 `config.toml` 受 Git 跟踪，不能直接拷贝覆盖。没有使用用户的 .env、知识库或凭据。
- 扫描 293 份文本文件（不含本机配置正文），对 Python 做 AST 清点并追踪实际热路径，核对 74 份 Markdown 的目录和本地路径、JSON、TOML、锁文件、PyInstaller、Inno 和账号 Edge Function。基线共 283 个 Qt 连接或控件构建点，42 处命令装饰器，包含循环注册，不能等同于按钮数或命令数。源目录含数据约 15939 行，测试约 9693 行。较大对象有 MainWindow 395 行、AuthPage 346 行、ChatPage 322 行、LocalIngestionService 306 行。cli ↔ evaluation_cli 有延迟导入环，当前帮助可启动。没有发现需要技术栈迁移的依据。
- Windows x64，项目 .venv Python 3.11.15，Qt/PySide6 6.11.2，SQLite 3.53.1（FTS5），Chroma 1.5.9，Sentence Transformers 6.1.0，PyTorch 2.14.0，PyMuPDF 1.28.2，pytest 9.1.1，PyInstaller 6.22.3，uv 0.12.1 离线锁校验 162 包。真实 Tesseract 有 chi_sim/eng。依赖不升级。
- 测试进程用 `.test-temp/audit-1219` 及相邻各专项隔离目录，合成文档、临时配置、禁用密钥库或注入内存凭据。Qt offscreen 的默认字体列表为空，截图进程额外注册系统微软雅黑、Segoe UI。覆盖登录页和 7 个工作页，720×520、800×600、1024×768、1280×720、1366×768、1440×900、1920×1080 逻辑像素，独立进程倍率 1/1.25/1.5/1.75/2。含双主题截图，未模拟真实显示器热插拔。
- 状态“实跑”指隔离程序或控件实际执行，“自动”指测试覆盖，“注入”指故障或服务替身，“静态”指代码核对，“待验”指条件不足，“可选”指无现成实现或非产品承诺。真实在线账号、真实问答模型、真实 CrossEncoder、付费云 API 均不在已验证范围。测试使用的已登录身份不改变产品认证策略。

## 1. 架构和三条调用链

```mermaid
flowchart LR
  GUI["ragdb-gui / desktop.app"] --> QT["WelcomeWindow · AuthPage · MainWindow"]
  QT --> BG["Qt signals / BackgroundTask / QThreadPool"]
  CLI["ragdb / python -m ragdb / Typer"] --> RT["ApplicationRuntime"]
  BG --> RT
  RT --> AS["application 服务"]
  AS --> DM["domain 模型和协议"]
  AS --> DB["SQLite 目录、FTS5、会话、任务"]
  AS --> VS["Chroma 活动命名空间"]
  AS --> AD["解析、切分、OCR、嵌入、排序、问答适配器"]
  AD --> NET["本机或用户选择的远程服务"]
  QT --> AU["AuthService / Supabase / 系统凭据库"]
  CLI --> AU
```

```mermaid
flowchart TD
  A["A · CollectionsPage._run_import 或 ingest"] --> I["Runtime.ingestion_service → ImportRecorder → ingest_file"]
  I --> V["类型、大小、URI、哈希、来源租约、去重与索引检查"]
  V --> P["ParserRegistry → DocumentUnit → StructuredChunker → 带来源、位置、代次的 Chunk"]
  P --> E["embed_texts → Chroma.upsert 暂存"]
  E --> S["SQLiteGenerationRepository.activate · 片段、FTS 与来源同事务发布"]
  S --> R["清旧向量 → task/operation_logs → 刷新列表与计数"]
  E -->|失败| F["补偿暂存写，保留可用旧代或标记失败"]
  B["B · ChatPage.ask / chat ask"] --> Q["AnswerService.ask → 当前集合 → SearchService.search"]
  Q --> H["查询向量 + FTS5，路内过滤与代次校验 → RRF → 可选 CrossEncoder"]
  H --> C["select_evidence · 去重、阈值、标识符、字符预算"]
  C -->|不足| N["明确无答案，跳过模型"]
  C -->|有证据| M["历史预算 → 模型适配器 → SSE / NDJSON 或完整响应"]
  M --> T["编号验证 → record_turn → 引用快照与消息展示"]
  N --> T
  M -->|停止或断流| X["界面保留局部文字，未完成轮次不入库"]
  D["C · desktop.app.main"] --> L["加载 TOML 和环境覆盖 → 欢迎、登录或恢复会话"]
  L --> U["AuthService.restore 二次确认 → account_settings → 账号目录与日志"]
  U --> G["ApplicationRuntime.from_config → SQLite 迁移 → 活动模型及命名空间"]
  G --> W["主线程创建工作台，模型按需加载，定期复核账号"]
```

入口定义在 pyproject.toml。CLI 的 auth、version、doctor 和隔离 evaluate 不走通用登录门禁，已有集合评估单独验证。桌面从登录页显式恢复本机账号。配置顺序为显式覆盖、进程环境、工作目录 .env、TOML、默认值。云密钥忽略 TOML 并可从系统凭据库取得。已建库的嵌入配置由 SQLite 活动 profile 决定。退出时 CLI 使用 call_on_close，工作台经 closeEvent 释放。检索时 BM25 越小排位越前，向量距离转换为 1/(1+非负距离)，RRF 用排名，不能把三者直接相加。历史跨集合继续提问是既有约定，归档保持不变，新一轮只检索当前集合。各异常断点见下表。

## 2. 功能、入口与状态矩阵

|功能模块|操作入口|核心调用|正常流程|异常流程|持久化|验证方式|修改前状态|问题|
|---|---|---|---|---|---|---|---|---|
|启动和欢迎|GUI、Esc/End、减少动效|WelcomeWindow、AuthPage|欢迎到认证|坏 TOML 抛异常|QSettings|实跑、自动|部分|CFG-01|
|邮箱账号|登录、注册、验证码、重发、忘记密码、auth register/verify/resend/login/status|AuthService|验证后保存会话|拒绝未确认或过期身份|系统凭据|自动、HTTP 替身|外部待验|UI-01|
|退出、切账号和永久删除|底栏、头像设置、auth logout|sign_out、delete_account、Edge Function|校验身份后清理本机账号|忙时旧窗口留存|账号目录|注入、静态|异常|SEC-01、SEC-04|
|个人资料、主题和快捷键|头像、日/月/系统、Ctrl+1…7、Ctrl+B、Esc|ProfileStore、ThemeManager、MainWindow|保存偏好与头像|无效主题值抛错|账号文件、QSettings|自动、实跑|部分|CFG-01、UI-05|
|概览|首页和定时器|OverviewPage.refresh|四项统计|部分失败显示破折号|SQLite|实跑、性能|可用|PERF-02、UI-02|
|集合|集合与资料、collection create/list/info/delete|CollectionService|建、查、切换、确认删除|导入冲突|SQLite、Chroma|自动、注入|部分|IDX-02、UI-02|
|文件、文本、目录|导入菜单、ingest file/text/directory|LocalIngestionService|去重、更新、元数据、批量统计|损坏、过大、部分失败|SQLite、FTS、向量|自动、实跑|部分|DOC-01…04、JOB-01|
|网页和仓库|导入菜单、crawl、repo|WebCrawler、PublicGitHubImporter|robots、同源、浅克隆、过滤|拒绝无效来源|缓存和双索引|HTTP/克隆替身|外网待验|IMP-02、SEC-05|
|增量监听|watch start/status/stop|Watchdog、DebouncedPathEvents|前台同步，Ctrl+C 停止|改名无事件|来源和任务|自动、注入|部分|IMP-02|
|资料删除与原文|删除资料、source list/show/delete|SourceService|按来源管理|清向量后 SQL 失败|双索引|注入|异常|IDX-02、UI-02|
|重建|reindex、模型设置|本地文件重建和模型重建为两条路径|切换嵌入命名空间|配置改变仍跳过文件|活动 profile|实跑|异常|IMP-01、SEC-03|
|混合检索|检索、筛选、Enter、search|SearchService、FTS、Chroma|按集合、来源、课程、作者、标签、日期|空库依旧请求嵌入|只读|实跑、注入|部分|RAG-01…03、UI-03|
|问答|新会话、发送、停止、复制、非流式重试、chat ask|AnswerService、stream_chat|流式增量和快照|取消、超时、空响应、截断|会话、消息、引用|HTTP 替身、自动|部分|QA-01、UI-04|
|会话|切集合、管理会话、chat session list/show/delete|ConversationRepository|选择、恢复、批删|删除后继续写旧 ID|SQLite|注入|异常|QA-01、UI-04|
|学习|摘要、提纲、笔记、习题、卡片、generate 五类|GenerationService|按主题生成|习题错分支、无依据报成功|SQLite|Qt 点击、模型替身|异常|QA-02、UI-04|
|学习历史|预览、删除、artifact list/show/delete|ArtifactRepository|回读 Markdown|切集合残留其他来源|SQLite|实跑|部分|UI-03|
|模型和参数|模型、重载、刷新、连接、应用、清密钥|ModelSettingsService、Runtime|本地/云、重建切换|密钥和缓存状态不一致|TOML、凭据、SQLite|自动、替身|异常|SEC-02、03、PERF-01|
|任务和诊断|任务页、task list/show、log list、doctor|任务仓库、run_diagnostics|刷新、日志、检查依赖|切集合丢结果|任务、日志|自动、实跑|部分|JOB-01、02|
|旧索引|预览与确认清理、index list-stale/clean-stale|IndexMaintenanceService|核对预览和可查询性|等量错误 ID 未拦截|Chroma、日志|故障注入|异常|IDX-01|
|备份恢复|任务页、backup create/verify/restore|BackupService|新 ZIP、清单、独立恢复|登录后为空库|ZIP、新库|实跑、注入|异常|DB-01、02|
|评估|evaluate run|benchmark、evaluate_existing|隔离库或已有集合|已有报告禁止覆盖|JSON|实跑|可用|EVAL-01|
|交付|init、version、--help、冻结包|packaging/launcher.py、windows.spec|用户目录和自测|外部组件缺失需配置|本机安装目录|静态、自动|安装待验|DEV-01|

可选或未接入的能力包括集合重命名、一次检索多个集合、通用表格文件、专用搜索模式开关、学习计划和在线编辑、后台监听守护进程、通用任务调度及自动重试。当前 watch status/stop 仅给前台操作说明。HTML 文件走代码解析器，网页正文另走提取器。页面和 CLI 没有独立 HTTP 前端。不要把尚未承诺的功能算作已确认缺陷。

## 3. 核心联通检查

|用户操作|界面入口|Worker|应用服务|底层依赖|返回结果|异常处理|联通状态|修复方向|
|---|---|---|---|---|---|---|---|---|
|进入|AuthPage.authenticated|startup|restore、from_config|Auth/SQLite|MainWindow|统一启动错误|部分|释放失败的 Runtime|
|切集合|currentItemChanged|主线程|CollectionContext.changed|仓库|七页共享 id、generation|聊天忙时锁定|部分|恢复选择、清旧详情|
|导入|菜单 → _run_import|BackgroundTask|run_import、ingestion_service|解析、向量、SQL|IngestionResult|失败信号|部分|任务状态与取消传到底层|
|搜索|clicked/returnPressed|AsyncPage.run_task|search_service|双路、RRF|SearchHit|失败清空|部分|输入和代次绑定|
|问答|ask_button、Enter|BackgroundTask、75 ms 缓冲|answer_service|模型流、SQLite|ChatAnswer|中断可重试|部分|截断、取消与会话检查|
|学习|generate_button|AsyncPage|generation_service|模型、产物库|LearningArtifact 或空|成功消息覆盖空结果|异常|转换枚举并分流|
|模型|测试或重建|ModelSettingsPage._run|prepare、rebuild_embeddings|凭据、向量|进度和新配置|重建可取消|部分|一致性、关闭客户端|
|维护|任务子页|独立 BackgroundTask|backup、clean、doctor|ZIP、SQLite、Chroma|清单和日志|禁用重复提交|部分|修复账号目录、活动 ID 校验|
|退出|logout_requested、定时复核|verify/logout|AuthService、close|凭据和模型|登录页|忽略拒关|异常|先锁定再排空任务|

## 4. 基线问题台账

下表路径相对 src/ragdb，行号以 d6ad5ea 为准。S 为局部，M 为跨函数，L 为跨层回归。注入仅证明给定故障下的行为，不能推断真实用户已发生事故。

|编号|模块|现象|证据位置|根因|影响范围|验证状态|优先级|建议方案|工作量|验收标准|
|---|---|---|---|---|---|---|---|---|---|---|
|SEC-01|退出|慢问答退出后旧窗口仍可用|desktop/app.py:86、window.py:424|忽略 close 拒绝及线程等待结果|账号切换、在途写|Qt 注入|P0|先锁定，排空再切换|L|旧窗不可交互，不提前释放|
|SEC-02|凭据|清密钥后仍用原适配器|runtime.py:105、desktop/model_settings_page.py:444|缓存键无密钥失效|云嵌入|Qt 注入|P0|失效并关闭旧实例|M|后续请求无旧密钥|
|DB-01|恢复|恢复后重新登录集合为空|application/backup.py:172、backup_cli.py、desktop/backup_widget.py|写根目录，读取账号子目录|全库恢复|实跑|P0|传验证身份，分层恢复|L|原账号完整可查，其他账号不可查|
|DB-02|存储边界|配置可让两账号指向同一库|config.py:21、auth.py:42|子路径允许上级或绝对路径|账号隔离|实跑|P0|限制相对路径与解析后边界|M|两账号始终分开或拒绝配置|
|DOC-01|文件|字面 %20 文件索引了空格文件|infrastructure/parsers/_common.py:17|URI 解码两次|导入、重建|实跑|P0|统一单次解码|S|哈希、内容、来源对应|
|SEC-03|配置|保存失败或取消仍写新 Key，换端点沿用外部 Key|application/model_settings.py:60、runtime.py:188|写入顺序和目标校验|模型配置|注入|P1|限制跨端点复用、失败回滚|L|旧凭据可用，外部密钥不落库|
|SEC-04|日志|异常栈明文，Windows 删除账号时日志占用|logging.py:18、desktop/app.py|只过滤 msg，未释放句柄|日志和注销|注入|P1|脱敏堆栈并关闭自有处理器|M|文件无敏感值且可清理|
|SEC-05|外部来源|URL 错误回显凭据、仓库文件未限制链接|infrastructure/web/crawler.py、github/filters.py|直接拼接异常或跟随链接|外部导入|静态|P1|仅显示安全信息、限制目录|M|合成敏感标记不外显，越界不读|
|DB-03|备份验证|数量错误或缺整组向量仍通过|application/backup.py:_unpack|仅检查文件校验和|备份和恢复|注入|P1|校验全部活动 ID、记录结构和数量|L|损坏时不发布目标|
|DB-04|迁移|6 并发首启有 5 次建表冲突|infrastructure/database/schema.py:initialize_schema|先读版本再加锁，脚本中途提交|新库和升级|实跑|P1|整次事务加锁并复读|M|并发成功，故障回滚|
|IDX-01|发布和维护|漏写新向量仍激活，等量错误 ID 可清旧库|application/ingestion.py:323、index_maintenance.py:73|缺精确 ID 复核|更新、清理|注入|P1|发布和清理前核对集合|L|缺项保留旧代、阻断清理|
|IDX-02|删除|SQL 失败已删向量，导入时删除集合冲突|application/sources.py:35、collections.py:35|先删向量或共享租约|数据一致性|注入|P1|主目录优先，删除独占|M|失败不破坏活动资料|
|DOC-02|PDF 和 OCR|短文本丢失、临时 PNG 残留|infrastructure/parsers/pdf.py:35、ocr.py:19|稀疏页判定与文件生命周期|PDF|实跑、注入|P1|保留有效层、单独临时目录|M|可读层可索引，异常后无临时图|
|DOC-03|结构和定位|围栏注释变标题、表格丢类型、行号重复|parsers/markdown.py:47、chunking/_common.py|标题栈与分组未保留片段范围|引用|实跑|P1|按结构分组和行偏移切片|L|并列标题、表格与行范围准确|
|DOC-04|长文本|200 万字单次切分中位 875.99 ms|chunking/_common.py:140|循环复制整个尾串|长段落|实跑|P2|只扫描窗口|M|保持内容完整，复测中位耗时|
|IMP-01|重建|切片配置变了仍跳过，失败返回 0|cli.py:997、application/ingestion.py:210|误用允许换模型代替重新解析|文件更新|实跑|P1|显式强制重切，刷新真实属性|M|未变文件可重切，失败退出非零|
|IMP-02|增量|仓库重复、原子移动遗漏|runtime.py:282、watcher/service.py|临时路径当来源，缺 moved|GitHub 和监听|替身、实跑|P1|稳定来源、同步改名、单项容错|L|重复导入不增加，变更只查新版本|
|RAG-01|排序|重排 100 写进 fusion，更新中返回旧代|application/search.py:82–119|覆盖 RRF，重排后未复核|排序和引用|注入|P1|拆分分数、复核快照|M|原始融合与重排并存，无旧结果|
|RAG-02|范围|空库请求模型，非标准过滤 FTS 失效|search.py:67、database/fts.py:131|无短路、过滤规则不全|范围和诊断|实跑|P1|空 trace，双路一致|M|空库无请求，范围外命中为 0|
|RAG-03|召回|短中文问句含英文术语无 FTS|database/fts.py:_relaxed_match|整句太严，少于两组无法退回|短问、标识符|实跑|P1|保留严格模式，分层去问句词|M|同标注集提升，复核负例|
|QA-01|回答|非流式截断落库，已删会话复活，取消仍写入|application/chat.py:153、infrastructure/chat|终止原因、写前检查缺失|历史|注入|P1|统一完整性判定，保存前复查|M|无半轮，不恢复已删会话|
|QA-02|学习证据|预算外引用、错误编号、无效 JSON 字段入库|application/generation.py:30|绕过问答取证，字符串化空值|五类产物|注入|P1|共享证据策略和校验，角色隔离|L|引用限于可见证据，空结果不保存|
|UI-01|认证|640×480 忘记密码和提示裁切，忙时邮箱可变|desktop/auth_page.py:83、351|固定最小高，状态先写后判忙|登录注册|Qt 实跑|P1|自适应表单、锁定请求|M|底部可达，验证码目标一致|
|UI-02|首次使用|新建后未选，首页无直接操作，资料是英文状态|desktop/pages.py:95、244|未传新 ID、缺导航|首次导入|Qt 实跑|P2|引导、选中新建、可读详情|M|从首页完成创建和导入|
|UI-03|来源|窄窗按钮打不开，换页残留，旧检索覆盖|desktop/window.py:252、study_pages.py:149|详情可见性多处写，查询上下文失效不全|检索和引用|Qt 实跑|P1|按页面管理、窄窗可重开|L|800 宽可用，过期结果不展示|
|UI-04|学习与对话|习题按卡片解析，无证据报成功，失效会话卡住|desktop/study_pages.py:63、267、chat_page.py:122|Qt 转 str、成功回调覆盖、信号未恢复|问答与学习|Qt 注入|P1|转换枚举，分支反馈，安全恢复|M|五类点击可用，故障后重试|
|UI-05|可读性|列表选中白字浅底，窄窗标签竖排被裁|desktop/theme.py、operations_page.py|选中前景和布局未协调|明暗和缩放|截图|P2|统一色板、按钮和布局|M|选中可读，关键控件可达|
|JOB-01|导入反馈|只有“正在导入”，切集合后误报，缺失败原因和取消|desktop/pages.py:312、import_tracking.py|未接进度和取消|批量导入|Qt 实跑|P1|接入逐项反馈和协作取消|L|取消可再导，保留已完成项|
|JOB-02|诊断|切集合后永久处理中，未定位诊断页|operations_page.py:105|全局任务绑定集合，遗漏 remedy|维护|Qt 注入|P1|独立诊断上下文、自动定位|M|切集合仍可读诊断和建议|
|CFG-01|启动|坏配置抛栈、主题损坏阻断、创建失败漏关|desktop/app.py:28、startup.py:120、theme.py:58|初始化未捕获|CLI 和 GUI|实跑、注入|P1|安全提示和恢复|M|不改坏配置，可修正后启动|
|PERF-01|资源|并发首次重复加载，测试、重建、生成和评估漏释放|runtime.py、model_settings.py、evaluation.py|首次创建无锁、缺 finally|模型和连接|注入|P1|互斥创建及按所有权释放|L|并发只创建一次，异常取消也关闭|
|PERF-02|统计|千条产物导航 44.57、概览 51.44 ms|desktop/pages.py:101、window.py:274|轮询读取全部正文|主线程|实跑|P1|SQL 计数，保留最近 20 项语义|M|数值不变，千条刷新显著下降|
|EVAL-01|评估|缺 P50、Precision 和 Hit，主集无负例|application/evaluation.py|报告范围有限|回归|静态、实跑|P2|保留原口径并加合成边界集|M|逐问可追溯并同口径对照|
|DEV-01|交付|说明覆盖配置、漏认证，指南引用不存在锚点|README 两种语言、docs/user-guide.md|版本不同步|源码首次使用|静态、实跑|P1|独立配置和可验证命令|M|不覆盖本机文件，双语一致|

## 5. 实施次序和验收

前三项为账号及凭据隔离（退出后仍能操作或使用旧密钥），恢复与索引一致性（成功提示可能掩盖资料不可用），文件解析和真实重建（错误正文会进入全部下游）。以下工作共享只读基线，可独立并行的部分按文件隔离。每批先运行缺陷测试，再改实现、验证成功和失败路径，最后检查差异。回退仅指撤回本轮对应代码，保留旧数据和历史记录，禁止重置工作区。

|阶段和目标|编号|文件与步骤|前置|风险与回退|验证及完成条件|
|---|---|---|---|---|---|
|0 基线|全表|临时配置、控制树、测试、四集三环境、性能|原始树|用独立目录，不改工作文件|保留原始报告和条件|
|1 账号、恢复、存储|DB-01…04、SEC-01…04、CFG-01|auth/config、backup / backup_cli / backup_widget、schema、runtime、app、logging、model_settings；先约束边界再接身份、释放|0|旧库路径和事务，保留 v1 读取及原库|双身份回读、迁移并发、退出和取消均通过|
|2 联通|UI-04、JOB-02|study_pages、chat_page、operations_page；修正枚举、事件和状态|0|保留既有会话语义，分页面回退|真实控件点击及恢复|
|3 导入|DOC-01…04、IDX-01…02、IMP-01…02、JOB-01|parsers、chunking、ingestion、sources、collections、index_maintenance、watcher、cli、pages；修路径、发布、取消、重建|1|旧代优先，失败清暂存|更新、并发、原文、批次可验证|
|4 检索|RAG-01…03、EVAL-01|search、fts、evaluation、evaluation_data；复核 ID、过滤、融合和短问|0、3|过召回，保留 strict 对照|四套原标注，对照三种嵌入|
|5 回答与引用|QA-01…02|chat、generation、evidence、两种适配器、runtime、cli；共用预算、协议和写入检查|2、4|无标志服务兼容，保留旧引用|断流不落库、编号一致、五类生成|
|6 页面|UI-01…03、05|desktop 窗口、页面、组件、导航、主题；修复小窗和反馈|2、5|保留偏好、快捷键与主题，可分组件回退|相同字体、尺寸、倍率截图比对|
|7 性能|PERF-01…02|runtime、模型、repository、概览；串行首次创建、计数代替全读|1、3|计数需保留业务范围，回退查询即可|同样负载测量、生命周期测试|
|8 隐私复核|SEC-01…05|凭据、日志、网页和仓库入口；验证边界和脱敏|1、7|保留合法公开来源|合成标记、故障注入和操作回读|
|9 交付|DEV-01|双语 README、指南、脚本、隔离构建|1…8|不覆盖现有 dist、安装或发布|本机入口、锁、打包自测和文档核对|
|10 回归|全表|tests、docs/acceptance；合并证据、复查 diff|各独立批次|保留失败记录，不降低阈值|全量、场景、测量和范围核对|

## 6. 量化起点

|合成集|正例 / 负例|离线 Recall@3|BGE Recall@3|Ollama embeddinggemma Recall@3|
|---|---:|---:|---:|---:|
|benchmark|16 / 0|0.96875|1|1|
|chinese_keyword|14 / 5|1|1|1|
|complex_documents|8 / 0|1|1|1|
|mixed_retrieval（本轮新增，先在隔离目录定稿）|16 / 6|0.9375|1|1|

默认配置，离线为字符二元哈希 256 维，仅验证管线。真实 BGE 使用本地缓存，Ollama 仅请求 127.0.0.1，仅装有 embeddinggemma，未调用云端。主集 16 题的高分无法说明无答案、引用和复杂文档表现。补充集 15 份合成文档，含同文不同来源、短问、相似型号、日期、表格、跨文档、术语和干扰。离线关键词阶段召回 0.5，6 条负例中 5 条有任意检索结果，其中 1 条有关键词候选，2 条进入证据。开发与验收集有重合，结果不外推到个人资料。
