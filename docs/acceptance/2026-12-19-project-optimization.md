# RAG Desktop 全面优化验收

审计始于 2026-12-19，最终复核于 2026-12-20。本文记录基于 `d6ad5ea` 的工作区增量。配套材料包括[改动前审计与实施路线](2026-12-19-project-optimization-audit.md)、[逐数据集检索对照](2026-12-19-project-optimization-metrics.json)和[性能采样](2026-12-19-project-optimization-performance.json)。既有验收文件保留。

## 一、项目整体状态

本轮保留原生桌面结构。Python 3.11、PySide6 及 Typer 共用 ApplicationRuntime 和应用服务，SQLite 存储来源、活动版本、FTS5、会话与任务，Chroma 管理向量命名空间。长操作通过 Qt 线程池执行。详细依赖、启动、导入及问答调用图见实施前审计第 1 节。

在 Windows x64 隔离环境完成了工作台和 CLI 启动、配置保存、创建集合、导入、检索、引用核对、取消重试、版本替换、备份恢复及重启回读。全量 **898 通过、0 失败、0 跳过**，一个有意构造损坏 ZIP 的警告。BGE 与 Ollama 真实嵌入均在合成集通过检索门槛。问答使用本机 HTTP 替身验证协议和持久化，真实邮箱、问答模型和云端仍待验证。

**现有用户先备份。** 源码版本号仍为 0.3.0，工作区包含尚未发布的 SQLite 结构第 8 版。首次打开旧库将迁移，先用旧版本备份并核验，保留升级前副本。此次只对合成库操作。未修改已有用户配置、账号或库，本次验收期间未升级依赖、安装或发布。下文文件统计以验收完成时为准，后续 README 配图单独提交。

## 二、本轮问题统计

按实施前台账逐条归类。修复指台账对应的本地验收条件已通过，线上服务兼容性、实际屏幕和发版条件另列第十一节。实施期间发现的中断补偿、配置重试、构建缓存和测试隔离问题并入同一根因或交付环节，避免重复计数。

|优先级|已确认问题|已修复|待验证|尚未解决|
|---|---:|---:|---:|---:|
|P0|5|5|0|0|
|P1|25|25|0|0|
|P2|4|4|0|0|
|合计|34|34|0|0|

## 三、已完成优化清单

路径默认相对 `src/ragdb/`，本表给出主要实现入口。第十节列完整文件清单。原表现、定位行号、风险、规模和验收条件见[原问题台账](2026-12-19-project-optimization-audit.md)。

|模块与编号|原有问题|实施方案|修改文件|验证结果|
|---|---|---|---|---|
|会话 SEC-01、04|慢回答退出后仍能操作，异常栈带敏感值，日志占用目录|先锁定内容，请求停止，等任务结束后关闭。复核身份再恢复，过滤异常和堆栈，释放自有句柄|desktop/app.py、window.py、logging.py|Qt 过期、切换、注销失败与日志标记测试通过|
|模型凭据 SEC-02、03|清密钥后仍命中旧实例，换地址或失败时沿用错误凭据|按配置和凭据复核适配器，释放旧实例，限定凭据目标，写入失败时补偿，避免启动时覆盖手工修改|runtime.py、application/model_settings.py、embedding_rebuild.py|清除、回滚、换端点、重启及手改配置回归通过|
|外部导入 SEC-05、IMP-02|URL 异常泄露，仓库临时路径引起重复，移动事件漏同步|限制跨源跳转和发现队列，错误只保留安全主机信息，仓库文件校验边界，按仓库和相对路径定位，监听补移入|infrastructure/web、github、watcher、runtime.py、cli.py|临时仓库、HTTP 替身、重复导入和移动事件通过|
|账号和恢复 DB-01、02|恢复显示成功但登录后无库，配置可越过账号目录|到当前已验证账号子目录恢复，生成独立配置，约束库内路径并检查解析后的边界|auth.py、config.py、backup_cli.py、desktop/backup_widget.py|两身份回读、同机路径、恢复冲突通过|
|归档与迁移 DB-03、04|漏向量仍可通过，首次并发迁移冲突|检查清单、结构、正文与活动 ID，事务内重读版本，按批恢复，在副本修正 FTS|application/backup.py、infrastructure/database/schema.py|缺项、错项、重复、并发、回滚、v7→v8 通过|
|索引 IDX-01、02|漏写仍发布，删除中途可能伤及活动向量|发布和清旧前核对 ID，租约保护写入与删除，先变更权威目录，故障时复核提交状态|application/ingestion.py、index_maintenance.py、sources.py、collections.py、operation_guard.py|向量漏写、等量错 ID、删除冲突和提交中断通过|
|原文 DOC-01、02|字面 %20 二次解码，短 PDF 正文丢失，OCR 残图|单次 URI 解码，稀疏页保留有效文字，OCR 使用独立临时目录|infrastructure/parsers/_common.py、pdf.py、ocr.py|特殊名正文、短页、真实本机 Tesseract 及异常清理通过|
|定位 DOC-03、04|代码注释误判为标题，表格类型与行号丢失，长段反复复制|标题栈和围栏识别，携带行偏移和类型，定长窗口切分|infrastructure/parsers、chunking|页、行、标题、代码、表格回归通过，耗时见第八节|
|导入 IMP-01、JOB-01|重建跳过未变文件，失败退出 0，进度不可见|显式重切，解析后复查文件，批量校验维度和有限值，逐项通知并支持取消与重试|application/ingestion.py、import_tracking.py、vectors.py、desktop/pages.py、cli.py|批次、部分失败、Ctrl+C 和再次导入通过|
|排序 RAG-01、02|重排覆盖融合分，旧版本混入，过滤不一致|融合和重排分拆，排序后复查活动代次，空范围短路，统一双路过滤|application/search.py、metadata.py、infrastructure/database/fts.py|空集合无模型请求，替身重排、更新与范围测试通过|
|召回 RAG-03|含术语的短问在关键词阶段无候选|保留 strict 和精确短语，分层处理短问和标识符|infrastructure/database/fts.py|混合集关键词阶段 50% → 87.5%，负例关键词候选仍为 1/6|
|问答 QA-01|截断或停止仍入库，删除的会话可能复活|检查完成原因、存储前取消状态及会话存在性，整轮和引用同事务提交|application/chat.py、infrastructure/chat、database/repository.py|HTTP 503、断流、非流式截断、重试和历史回读通过|
|学习 QA-02、UI-04|引用越界或脱离原文，无证据误报成功，类型转换错误|共享证据选择和编号验证，限制可见预算，保存摘录，区分空结果与错误，恢复交互|application/evidence.py、generation.py、desktop/study_pages.py、chat_page.py|五类产物、错误 JSON、旧引用、会话删除回归通过|
|认证与配置 UI-01、CFG-01|小窗链接裁切，认证忙时邮箱变化，坏配置或偏好阻断|自适应表单、请求绑定邮箱、重试提示、回退主题、失败关闭运行时|desktop/auth_page.py、app.py、startup.py、theme.py、diagnostics.py|表单与错误恢复、快速诊断通过|
|工作台 UI-02、03、05|无直接引导、详情打不开、标签和选中项难读|分状态首页、自选新集合、分页预览、分页面详情、窄窗弹窗、改进主题与图标|desktop/pages.py、source_preview.py、window.py、components.py、navigation.py、theme.py|相同字体与缩放前后复测，见第五节|
|后台 JOB-02|诊断依附集合，切换后一直忙|独立任务上下文，跳到诊断页，显示修复建议和对应任务状态|desktop/operations_page.py、workers.py、window.py|切集合、异常返回、任务释放通过|
|性能 PERF-01、02|重复加载，异常漏关，概览轮询读取整篇产物|互斥首次加载，按所有权关闭，SQL 统计替代加载正文，保留最近 20 项定义|runtime.py、application/resources.py、infrastructure/database/repository.py、desktop/pages.py|并发加载、取消、清理及千条数据复测通过|
|评估 EVAL-01|缺精确率、命中率、中位延迟及定位标注|兼容报告字段，加入负例、分段计时、切片级和提示词原文覆盖|application/evaluation.py、evaluation_chunks.py、evaluation_cli.py、evaluation_data|五集三环境前后对照，原标注不变|
|交付 DEV-01|入门覆盖配置，认证前置缺失，锚点过期|独立配置、双语指南、启动参数和资源检查、演示另存、测试隔离|README 两种语言、docs、packaging/launcher.py、packaging_check.py、scripts/record_demo.py|65 条 CLI 示例解析及本地链接检查，冻结包自检通过|

## 四、功能可用性矩阵

“实跑”表示本机实际执行。“控件”表示 Qt 事件与控件断言。“替身”表示依赖已替换，数据库等未替换的部分仍运行真实实现。更细的入口、依赖和持久化矩阵见改动前审计第 2、3 节。

|功能模块|优化前状态|优化后状态|验证方式|剩余限制|
|---|---|---|---|---|
|启动、欢迎、配置修正|坏配置抛栈|提示字段或位置，可修正并重试|源码、冻结版实跑及注入|未在无开发环境的干净系统安装|
|注册、登录、重发、找回|认证按钮裁切，忙时状态可变|请求绑定邮箱，切换清除验证码和密码|控件、替身|未投递真实邮件|
|个人资料、退出与注销|退出等待不足|先遮蔽旧窗，拒绝时复核原身份|控件、临时账号目录|未执行真实永久注销|
|集合、统计与资料|新建后还需再次选择|创建后选中，概览分步引导，状态可读|控件、SQLite|大库资料列表仍需更多实测|
|文件、目录与文本|错读路径，部分失败反馈不完整|核对来源、逐项进度、重建和重试|合成文件、真实解析、控件|原文件外部变更须重索引或监听|
|PDF、DOCX、PPTX、Markdown、代码|部分标题、表格、短页和行号不可靠|保留结构和位置，短页可回退|文件回读、OCR 实跑和异常测试|非通用 XLSX 与复杂版面识别器|
|网页、GitHub 与 watch|来源不稳定，移动遗漏|同源请求、稳定仓库地址、前台监听|HTTP 替身、临时目录和事件|未访问真实站点，非系统守护服务|
|语义、关键词、过滤、重排|混合短问漏候选，快速更新可能混入旧代|候选范围一致，分别显示语义、关键词、融合和可选重排|真实嵌入、排序替身|未运行真实 CrossEncoder|
|问答、停止、重试、历史与引用|未完成轮次可能落库|完整轮次原子保存，历史保留引文，错误可重试|真实回环 HTTP，脚本响应，控件重开|未打分真实答案|
|摘要、提纲、笔记、习题、卡片|类型和反馈错误|按类型校验并保存有效摘录|五类控件与格式替身|不保证模型事实正确|
|嵌入、问答、密钥与重建|换配置或清密钥后缓存不可靠|独立测试连接，失败保留旧库，切换后回读|本地真实嵌入、模拟凭据与 HTTP|云端及 Windows 实际密钥库未联调|
|后台任务与诊断|切集合后状态可能停滞|状态按任务和集合更新，快速与完整诊断分离|控件、CLI、异常注入|协作停止需要等待当前调用结束|
|备份、恢复、清理|恢复路径错误，校验仅检查部分条件|核验活动 ID，按账号发布新目录，旧代清理须确认|真实 ZIP、SQLite、Chroma、故障注入|原始外部文件、服务凭据和模型需另备|
|评估与打包|固定集、统计不全|新标注、覆盖统计、双入口打包、可复现演示|30 份模型报告、冻结自检、Inno|未签名、安装、卸载、覆盖升级、发布|

## 五、前端 UI/UX

- 概览根据是否有集合、是否有可检索资料提供下一步。资料页显示索引数与异常数，可分页看已索引片段或重新索引本地文件。导入期间报告当前文件、阶段、成功与失败数。总数未知时保留不定进度。
- 选中项使用可读的前景和背景。图标独立绘制，补齐下拉和步进箭头。深色与浅色都保留用户的导航、减少动效和详情偏好。
- 窄窗将集合改为下拉选择，侧栏按钮或 Ctrl+B 打开页面菜单。Ctrl+7 打开模型设置。检索结果先展示匹配文字，详情标出查询、位置和评分。小窗详情通过弹窗显示，切页不带出其他页面的内容。
- 问答可停止、重试、查看引用、回看历史。模型表单区分必填、可选和被外部配置接管的字段。任务与诊断显示进行中、等待中、已完成、部分失败、失败和取消等状态。并非所有状态都有独立排队机制。

**原生截图对照。** Windows Qt offscreen，显式注册微软雅黑与 Segoe UI，合成资料，主对照为 100% 缩放。点击下表中的链接打开原图。

|界面|优化前|优化后|可直接复核|
|---|---|---|---|
|登录 640×480|[之前](2026-12-19-ui/before-auth-640.png)|[之后](2026-12-19-ui/after-auth-640.png)|验证码重置链接可见|
|概览 1280×720|[之前](2026-12-19-ui/before-0-1280.png)|[之后](2026-12-19-ui/after-0-1280.png)|可以从概览提问、检索或配置模型|
|资料 800×600|[之前](2026-12-19-ui/before-1-800.png)|[之后](2026-12-19-ui/after-1-800.png)|选中项、资料数量、原文、重建、索引状态|
|检索 1280×720|[之前](2026-12-19-ui/before-2-1280.png)|[之后](2026-12-19-ui/after-2-1280.png)|选中行、实际原文和分项评分|
|模型 800×600|[之前](2026-12-19-ui/before-6-800.png)|[之后](2026-12-19-ui/after-6-800.png)|连接测试、保存以及必填标记|
|深色检索|[之前](2026-12-19-ui/before-dark-2.png)|[之后](2026-12-19-ui/after-dark-2.png)|选中对比度与原文匹配|

![优化后的资料页](2026-12-19-ui/after-1-800.png)

另有[新版操作演示](2026-12-19-ui/ragdb-tour.mp4)和[流式问答画面](2026-12-19-ui/after-chat.png)，录制 75 秒，1280×880，H.264，12 帧/秒，900 帧，无音轨。脚本仅抓取应用控件，画面含模拟认证、合成资料、离线向量、预设回答标识。历史演示文件保留。

尺寸复测每版共 260 项。每个缩放进程测试认证页 640×480、800×600、1280×720，加上 7 页各 7 种尺寸（720×520、800×600、1024×768、1280×720、1366×768、1440×900、1920×1080）。倍率分别为 100%、125%、150%、175%、200%。登录页裁切由 5/15 降到 0/15，800 宽检索详情能打开的次数由 0/5 变为 5/5。优化后 245 组工作页没有窗口尺寸偏差、滚动区域外按钮裁切或可见横向滚动条。几何检查无法覆盖每个文本像素，已另行目视抽查。未用物理显示器跨屏拖动。

## 六、前后端联通

|用户动作|调用和状态流向|关键回读与失败行为|
|---|---|---|
|进入、切账号|AuthPage → WelcomeWindow → AuthService.restore → account_settings → ApplicationRuntime|验证后初始化账号目录，过期和退出先锁窗，再排空非 GUI 线程，最后关闭资源|
|导入与取消|CollectionsPage → BackgroundTask → Runtime.run_import → ImportRecorder → parser / chunker → 向量暂存 → SQLite 发布|进度和完成信号携带集合上下文，切换后不污染新集合。失败保留旧版，取消保留已完成项|
|检索和查看原文|SearchPage → SearchService → 活动片段 ID、向量及 FTS → RRF → 可选重排|仅显示匹配本次查询和集合的结果，显示各分项并核验代次。原文预览一次取 20 条|
|问答和学习|ChatPage / 学习页 → 证据筛选 → 模型适配器 → 编号和完成状态检查 → SQLite|证据包含预算内正文，结构分隔符转义。资料不足时跳过模型。截断或错误编号不会作为完成结果保存|
|配置与索引|ModelSettingsPage → ModelSettingsService → 重建并检查暂存命名空间 → 切换活动配置|模型和凭据按目标处理，显式重建成功后才同步配置，文件发生手改时保留手工内容|
|维护与恢复|OperationsPage → 诊断、备份、索引维护服务 → 原生状态信号|账号身份由调用端传入。目标存在时拒绝覆盖，验证通过才发布。诊断任务不随切换集合丢失|

**跨集合语义。** 延续旧会话时，归档仍在原集合，新一轮只检索当前集合，之前的历史仍可能进入模型上下文。要隔开历史请选“新会话”。联通用例验证了新会话的 HTTP 请求没有前一集合的正文。为避免历史引用错指新版，新数据保存引用快照，旧数据只在可核对原来源和版本时回读。


## 七、RAG 检索效果对比

### 数据、环境和计分方式

- 基准为 `d6ad5ea`，对照为本轮工作区。原有三集保留。混合集在修改检索前固定，定位集后补并用旧版快照重跑。每种嵌入均使用相同 68 道正例和 16 道负例，三种环境的题目重合。每个版本各 252 次检索，共 504 次。未将重复题视为独立扩容。
- 30 份对照报告逐组核对数据集 SHA256、问题顺序与 ID、题目、相关性、过滤、模型、阈值、检索和证据参数，检查所有资料导入状态。模型切换、旧版本和跟随会话的问题另用集成用例测试。定位集旧版从保留的临时数据库只读匹配原始切片 ID 和可见字数，不改变检索结果。
- 离线组为 256 维字符二元哈希，只测管线。BGE 使用本地缓存的 `BAAI/bge-small-zh-v1.5`，CPU、512 维，OMP/MKL 各 4 线程。Ollama 0.24.0 仅通过 127.0.0.1 使用 `embeddinggemma:latest`，768 维，摘要 `85462619ee721b466c5927d109d4cb765861907d5417b9109caebc4e614679f1`。两组均实际生成向量。未启用重排或回答模型。
- 双路各 20 个候选，layered 关键词策略，RRF 参数 60，最终 10 个切片。guarded 最多 6 段正文、12000 字符。BGE 非关键词候选的默认分数下限为 0.54，其他两组没有此下限。前后参数不变，主门槛为 Recall@3 ≥ 0.8 且 MRR@3 ≥ 0.75。所有正式对照报告通过门槛。
- 每题按返回顺序去重来源，在前 K 个来源计分。Recall 为命中相关来源数除以标注相关来源数，Precision 分母固定为 K，Hit Rate 为有命中的题占比。MRR 取 K 内首个命中名次的倒数，未命中记零。nDCG 按相关性增益和名次折损归一化。均按正例逐题等权，阶段召回按该阶段实际候选统计。旧版缺失的指标从其原始结果同口径重算，并回验其已有指标。

|数据集|正例 / 负例|覆盖范围|关键词阶段前 → 后|优化后 Recall@3（哈希 / BGE / Ollama）|
|---|---:|---|---|---|
|[benchmark](../../src/ragdb/evaluation_data/benchmark.json)|16 / 0|学习资料、跨文档与分级相关性|0.8125 → 0.8125|0.96875 / 1 / 1|
|[chinese_keyword](../../src/ragdb/evaluation_data/chinese_keyword.json)|14 / 5|中文关键词、语义变化、干扰和负例|1 → 1|1 / 1 / 1|
|[complex_documents](../../src/ragdb/evaluation_data/complex_documents.json)|8 / 0|实际 Markdown、DOCX 表格和文本层 PDF|0.75 → 0.75|1 / 1 / 1|
|[mixed_retrieval](../../src/ragdb/evaluation_data/mixed_retrieval.json)|16 / 6|短问、英文、术语、相似型号、日期、重复正文、范围|0.5 → 0.875|0.9375 / 1 / 1|
|[evidence_locations](../../src/ragdb/evaluation_data/evidence_locations.json)|14 / 5|跨片段、表格、编号、日期、中英文、无答案、课程限定|0.46429 → 0.46429|1 / 1 / 1|

### 来源级结果

|指标|优化前|优化后|变化|测试环境|样本数量|可信范围|
|---|---|---|---|---|---:|---|
|关键词阶段召回|0.6985|0.7868|+8.82 个百分点|三组一致|68|合成正例，双路融合前|
|Recall@1/3/5/10|0.9191 / 1 / 1 / 1|0.9338 / 1 / 1 / 1|+0.0147 / 0 / 0 / 0|BGE|68|本地模型，合成集|
|Precision@3|0.3676|0.3676|0|BGE|68|本地模型，合成集|
|Hit Rate@3|1|1|0|BGE|68|本地模型，合成集|
|MRR@3|0.9853|0.9926|+0.0074|BGE|68|本地模型，合成集|
|nDCG@3|0.988|0.9934|+0.0054|BGE|68|本地模型，合成集|
|入模来源召回|0.9853|0.9853|0|BGE|68|本地模型，合成集|
|Recall@1/3/5/10|0.9485 / 1 / 1 / 1|0.9485 / 1 / 1 / 1|0 / 0 / 0 / 0|Ollama|68|本地模型，合成集|
|Precision@3|0.3676|0.3676|0|Ollama|68|本地模型，合成集|
|Hit Rate@3|1|1|0|Ollama|68|本地模型，合成集|
|MRR@3|1|1|0|Ollama|68|本地模型，合成集|
|nDCG@3|0.9965|0.9965|0|Ollama|68|本地模型，合成集|
|入模来源召回|1|1|0|Ollama|68|本地模型，合成集|
|Recall@1/3/5/10|0.9191 / 0.9779 / 0.9779 / 1|0.9191 / 0.9779 / 0.9779 / 1|0 / 0 / 0 / 0|哈希|68|仅管线|
|Precision@3|0.3578|0.3578|0|哈希|68|仅管线|
|Hit Rate@3|0.9853|0.9853|0|哈希|68|仅管线|
|MRR@3|0.9779|0.9779|0|哈希|68|仅管线|
|nDCG@3|0.9761|0.9761|0|哈希|68|仅管线|
|入模来源召回|0.9779|0.9779|0|哈希|68|仅管线|

表内增量由未展示的高精度值计算。各 K 的精确率、命中率、MRR、nDCG、各阶段耗时、变化题目及负例决策见[机器可读结果](2026-12-19-project-optimization-metrics.json)。

- 混合集有 6 道正例补到关键词候选。BGE 的 `short_mixed` 正确来源由第 2 位升至第 1 位，混合集 MRR@3 从 0.96875 升至 1。两种真实嵌入的总体 Recall@3 原本即为 1，提升主要出现在关键词阶段和 BGE 首位排序。
- 离线组 `paraphrase` 的标注来源由第 9 位降至第 10 位。总体 MRR@10 从 0.979575 降至 0.979412，nDCG@10 从 0.981835 降至 0.981659，Recall@10 仍为 1。保留原题及这个回退。
- BGE 在“仪器意外失去供电后怎么找回工作状态？”上找到了正确来源，但纯向量分约 0.53784，低于 0.54，未入模。没有根据单题降低门槛。另一道关于支付宝支付停车费的负例有停车费关键词，仍进入提示词。候选相关性与可回答性需要分别看待。

### 无答案题和具体原文

|指标|优化前|优化后|变化|测试环境|样本数量|可信范围|
|---|---:|---:|---:|---|---:|---|
|负例返回任意结果|14/16|14/16|0|三组一致|16|向量近邻往往有结果|
|负例有关键词候选|1/16|1/16|0|三组一致|16|关键词分支|
|负例有入模证据|3/16|2/16|−6.25 个百分点|BGE|16|误入提示词|
|负例有入模证据|9/16|8/16|−6.25 个百分点|Ollama|16|误入提示词|
|负例有入模证据|9/16|8/16|−6.25 个百分点|哈希|16|仅管线|
|切片 Recall@1/3/5/10|0.7857 / 1 / 1 / 1|0.7857 / 1 / 1 / 1|0|BGE|14|16 处标注|
|切片 Recall@1/3/5/10|0.9286 / 1 / 1 / 1|0.9286 / 1 / 1 / 1|0|Ollama|14|16 处标注|
|切片 Recall@1/3/5/10|0.8929 / 0.8929 / 0.9643 / 1|0.8929 / 0.8929 / 0.9643 / 1|0|哈希|14|仅管线|
|提示词内原文覆盖 / 全覆盖题占比|1 / 1|1 / 1|0|BGE、Ollama 各自|各 14|仅定位集|
|提示词内原文覆盖 / 全覆盖题占比|0.9643 / 0.9286|0.9643 / 0.9286|0|哈希|14|仅定位集|

具体切片按原始切片排名计算，按题平均。原文要能在该来源唯一定位，且标注结尾在实际可见字符范围内才记作覆盖。本次未定位标注为零。三组均拦住了 `missing-product`，只有相似编号的文档不能证明题中型号存在。该改进由产品标识规则触发，未写死题目。由于样本小且开发和验收集有交集，结果只对上述固定输入成立。

**无法据此报告真实引用准确率、回答依据覆盖率或真实拒答率。** 现有用例验证了编号合法、引文来源和可见范围。真实测量还需要可用问答模型、逐条事实与引用支持标注、独立负例和盲评。真实重排增益同样需要可用的重排权重和独立对照。

## 八、性能与稳定性

### 固定负载复测

原版采用独立快照，当前版使用工作区代码，同一 .venv，工作目录均为合成测试目录。按旧、新、新、旧顺序分别启动新进程。表内为两次进程中所有同项样本的中位数。模型可用系统文件缓存，未清空操作系统缓存。原始样本和补测见[性能 JSON](2026-12-19-project-optimization-performance.json)。除标明内存外，单位为毫秒。

|指标|优化前|优化后|变化|测试环境|样本数量|可信范围|
|---|---:|---:|---:|---|---:|---|
|切分 25 万字|3.48|1.50|-57.0%|单段中文|每版 10|1200 字，重叠 200|
|切分 50 万字|12.12|2.94|-75.7%|单段中文|每版 10|同上|
|切分 100 万字|49.96|5.94|-88.1%|单段中文|每版 10|同上|
|切分 200 万字|306.87|13.50|-95.6%|单段中文|每版 10|2000 片，核对覆盖长度|
|切分峰值 KiB|7811.68|4847.98|-37.9%|tracemalloc|每版 2|只计 200 万字分片过程的 Python 分配|
|导航，0 条产物|1.60|2.64|+64.7%|Qt、SQLite|每版 30|单集合|
|概览，0 条产物|5.11|6.16|+20.6%|Qt、SQLite|每版 30|单集合|
|导航，1000 条产物|45.13|2.41|-94.7%|Qt、SQLite|每版 30|每条 4000 汉字|
|概览，1000 条产物|47.90|6.29|-86.9%|Qt、SQLite|每版 30|每条 4000 汉字|
|进程峰值 MiB|254.54|229.25|-9.9%|Windows 工作集|每版 2|切分和窗口复测进程，未加载真实模型|
|GUI 启动至退出|1983.31|2179.62|+9.9%|独立 Python 进程|每版 10|欢迎页 + 1 ms 定时退出，含退出销毁|
|完整 doctor|33527.94|24023.90|-28.3%|独立 Python 进程|每版 3|依赖实际导入，受文件缓存影响|
|恢复 600 条向量|26761.18|1012.89|-96.2%|4 维合成库|每版 3|同一份 v7 ZIP，计时仅含 restore 调用|
|窗口 show 返回|1696.62|1579.65|-6.9%|独立配置补测|每版 4|脚本开始至欢迎窗口 show 返回|
|进程启动至退出补测|2014.42|1849.88|-8.2%|独立配置补测|每版 4|交错运行，包含解释器和退出|
|BGE 首次编码|12435.96|9856.00|-20.7%|CPU，不下载|每版 2|含依赖导入和权重加载|
|BGE 热编码|9.75|9.94|+2.0%|同一适配器|每版 40|重复单条合成短句，不含检索|
|切页 P50|5.57|12.16|+118.2%|编译中|每版 140|同字体，1280/800 宽，空集合，预热后|
|切页 P95|10.64|23.04|+116.5%|编译中|每版 140|同字体，1280/800 宽，空集合，预热后|
|切页 P50|8.56|10.19|+19.0%|编译后|每版 140|同字体，1280/800 宽，空集合，预热后|
|切页 P95|18.18|17.88|-1.6%|编译后|每版 140|同字体，1280/800 宽，空集合，预热后|

- 初次审计测得 200 万字 875.99 ms，导航/概览 44.57/51.44 ms。机器负载与内存复制成本波动明显，上表只比较交替采样的同批数据。切分仅复制当前窗口。千条产物的刷新改为 SQL 计数，空库反而多约 1 ms。进程工作集包含 Qt 和运行库，不能直接解释为单项优化的节省量。
- 备份 A/B 以旧新版交替顺序 AB、BA、AB 运行，Chroma.add 从每次 600 次降至 2 次。对同一份合成 ZIP 在计时外核对活动 ID、FTS、搜索和数据库版本。新版本还原时在副本上完成 v7→v8。不能据此估算大尺寸向量的生产恢复时间。
- 新增 `doctor --quick` 的 3 次中位数为 4350.14 ms。该模式检查模块能否定位，完整诊断还执行真实导入。两种模式都没有向问答或认证服务发请求。
- 启动测量两轮方向不同，未证明冷启动稳定提速。两轮都不包括真实登录。第二轮采用临时 INI 和全新子进程，GUI 模块导入中位数 1481.34 → 1378.99 ms，导入结束到 show 前为 210.91 → 231.39 ms。首屏交互延迟仍需物理设备测量。
- 矩阵中 245 次页面切换的中位数为 9.41 → 13.28 ms。单独无并行构建复测增加 1.63 ms，P95 变化很小。进一步分段计时中，新版导航计数中位 1.27 ms，详情更新 0.07 ms，事件处理 4.39 ms，旧版事件处理 2.76 ms。各段中位数不可直接相加。新控件与绘制成本需持续跟踪。保留清晰度和操作入口，避免用跳过刷新来改善跑分。
- 单页连续 20 个任务完成后，仍持有的任务对象从 20 降至 0。测试夹具改为独立偏好文件，并排空本次创建的 Qt 顶层窗口的延迟删除事件。重复 18 个场景后，夹具遗留顶层窗口由 40 降至 0。夹具数据不等于用户进程内存，也未代替长时压力测试。

### 检索延迟

每组包含 84 道题，单位毫秒。统计从发起单条搜索到证据筛选完成，包含查询嵌入和范围核对，不包括建库、回答生成或界面渲染。P95 取升序第 80 个值，P50 取中位数。

|指标|优化前|优化后|变化|测试环境|样本数量|可信范围|
|---|---:|---:|---:|---|---:|---|
|平均|85.04|85.78|+0.74|BGE|各 84|同配置，跨批次观测|
|P50|80.52|82.98|+2.46|BGE|各 84|同配置，跨批次观测|
|P95|122.24|121.32|-0.91|BGE|各 84|同配置，跨批次观测|
|平均|471.34|385.38|-85.96|Ollama|各 84|同配置，跨批次观测|
|P50|442.39|355.29|-87.09|Ollama|各 84|同配置，跨批次观测|
|P95|753.43|611.01|-142.41|Ollama|各 84|同配置，跨批次观测|
|平均|74.20|82.04|+7.83|哈希|各 84|同配置，跨批次观测|
|P50|68.57|71.77|+3.20|哈希|各 84|同配置，跨批次观测|
|P95|121.54|148.85|+27.32|哈希|各 84|同配置，跨批次观测|

离线组向量阶段均值从 68.28 增至 76.35 ms，P95 也变差。BGE 平均耗时接近。Ollama 的查询嵌入从 399.09 变为 312.10 ms，解释了大部分均值差异。不同批次的并行负载、模型驻留和文件缓存没有严格控制，这些差值不适合作为算法加速承诺。


## 九、测试结果

### 环境与实际入口

Windows x64，CPython 3.11.15，PySide6 6.11.2，SQLite 3.53.1，Chroma 1.5.9，Sentence Transformers 6.1.0，PyTorch 2.14.0，PyMuPDF 1.28.2，pytest 9.1.1，PyInstaller 6.22.3，uv 0.12.1。源码回归使用现有 .venv，工作目录 `.audit-work/main`。执行进程清除 RAGDB_ 前缀变量，使用空凭据库、离线模型、独立临时目录并禁止 Chroma 匿名遥测。除 Ollama 本机服务、合成 HTTP 和故障注入外不需要联网。

下面的 PowerShell 片段归纳实际命令。为可读性使用变量表示绝对路径。测试和评估从隔离目录启动。最终回归使用当时新建的 `regression-2-tmp`，复跑示例每次生成唯一目录名，避免 pytest 清空已有目录。

```powershell
# 从仓库根目录开始，新建独立目录
$root = (Get-Location).Path
$work = Join-Path $root ('.audit-work/run-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $work | Out-Null
$py = "$root\.venv\Scripts\python.exe"
$cli = "$root\.venv\Scripts\ragdb.exe"
Set-Location -LiteralPath $work
uv lock --check --offline --project "$root"
uv sync --frozen --offline --dry-run --inexact --project "$root"
& $cli --help
& $py -m ragdb --help
uv run --offline --frozen --no-sync --project "$root" ragdb --help
uv run --offline --frozen --no-sync --project "$root" ragdb --config config.local.toml auth --help
uv run --offline --frozen --no-sync --project "$root" ragdb --config config.local.toml evaluate run --help
& $py -m ragdb --config "$root\config.example.toml" doctor
& $py -m ragdb --config "$root\config.example.toml" doctor --quick
$runId = [guid]::NewGuid().ToString("N")
& $py -u -m pytest -q "$root\tests\." --basetemp="$work\pytest-$runId" -o "cache_dir=$work\pytest-cache" --durations=10
```

上述两个带 `config.local.toml` 的帮助命令、uv GUI 和模块启动在 `$work\entrychecks` 下使用独立示例副本。GUI 以 `QT_QPA_PLATFORM=offscreen` 和 `RAGDB_GUI_TEST_EXIT_MS=250` 自动退出。新库未配置认证时，`collection list` 返回 2 并提示配置 HTTPS 项目地址。完整和快速诊断各复测 3 次均返回 0，配置未完成时仍给出账号与数据目录提示。锁校验解析 162 个包。同步试运行发现精确模式会移除现有 hf-xet 1.6.0，改用 `--inexact` 复核 135 包，无需变更。

|轮次|通过|失败|跳过|警告|原因与处理|
|---|---:|---:|---:|---:|---|
|原版全量|552|1|0|1|1190.60 秒。沙箱本机 SSE 超时，保留测试，隔离复跑 1 通过，4.88 秒|
|本轮首次全量|897|1|0|1|502.49 秒。冻结启动测试把默认认证变量带入快速诊断。仅组合这两项即可重现 1 失败|
|修复差异|27|0|0|0|恢复环境、隔离测试工作目录、增加变量恢复断言，认证、启动与配置组合通过|
|最终全量|898|0|0|1|484.53 秒。唯一警告来自 `test_invalid_archive_never_publishes_destination[duplicate]` 构造重复 manifest.json|

- 最终运行未跳过失败测试，未修改原评估门槛。测试集和运行权限不同，不能用两个全量总耗时推断产品性能。
- Ollama 初次补测时本地服务未运行，基准库 12 份导入失败，诊断确认连接被拒绝。首次临时服务没有找到模型，调整为只使用已有本机模型缓存并核对摘要，随后按相同设置完整复测 5 集。仅关闭自行启动的临时进程。故障报告保留在忽略的测试目录，没有当作有效模型对照。
- 早期 Qt 交互回归发现，恢复会话时还未处理完可见性事件就操作引用。保留“必须可见且启用”的断言，等待事件完成后通过。首次构建期间仍在修正两个导入模块。比对 EXE 内嵌代码发现不一致，另起全新目录构建并逐文件复核通过。

### 六个用户场景

|场景|实际操作与判定|边界|
|---|---|---|
|首次使用|在概览进入设置，保存模型，创建甲班，导入含字面 %20 的文件，搜索并提问，查看引文和原文，关闭后重新创建窗口与 Runtime，校验配置、两集合和历史|使用临时已验证身份，文件选择器返回测试路径，真实控件点击、SQLite、FTS 和 Chroma|
|更新|把东门改为南门，点击重新索引，片段 ID 改变、代次增 1，重新检索和预览只见南门。旧会话仍可查东门原始引用|实际更新文件，原始文档无变化时也可强制重切|
|异常恢复|本机 HTTP 先返回 503，气泡显示未保存，数据库无半轮。服务恢复后同页重试，校验 POST 路径、模型名、流式选项和消息内容|回环响应由脚本控制，未使用真实推理|
|取消|生成中停止，历史消息数不变，重试后增加完整一轮。导入取消保留已完成条目。提交前后分别中断并再次导入|QThreadPool、真实事件循环，向量故障由测试注入|
|多集合|乙班资料为西门。新会话只检索乙班，请求不含东门、南门，切回甲班重新读取原会话和引文|显式保留会话时有意延续上下文|
|窄窗和高 DPI|五倍率认证和工作台矩阵，800×600 真实点击检索、详情、模型、原文与历史引用|离屏控件验证，暂未做物理显示器验证|

主要用例见[原生工作台旅程](../../tests/integration/test_desktop_journey.py)、[多文件与取消](../../tests/integration/test_collection_workflow.py)、[发布边界](../../tests/integration/ingestion/test_index_lifecycle.py)、[账号窗口生命周期](../../tests/unit/test_desktop_session_lifecycle.py)、[备份一致性](../../tests/integration/test_backup_integrity.py)。实际 Tesseract 5.5.3.20260724 使用 chi_sim + eng 处理合成样例，另覆盖超时和临时图片释放，未报告通用字符准确率。

### 构建与检查

|检查|结果|
|---|---|
|代码与格式|`ruff check --no-cache src tests scripts packaging`、`python -m compileall -q src tests packaging scripts`、`git diff --check` 通过。Git 提示部分 LF 在下次操作时会转为 CRLF，未执行整仓换行转换|
|文档|Typer 命令树解析 README 与指南中 65 条命令，未执行示例删除、登录和联网操作。本地相对链接、锚点和新增文件纳入情况另行核对。按第十二节脚本另起隔离目录复跑 5 个离线集，数据集指纹、嵌入与检索配置、各 K 指标、分阶段召回与导入结果均与验收记录一致|
|Python 包|`uv build --wheel --offline --out-dir <独立目录> <根目录>` 成功。虽提示缓存位于项目目录内，归档仅含与源码一致的 151 个应用文件和 5 个元数据文件。用 `uv pip install --offline --no-deps --target <新目录> <wheel>` 展开，确认包来自新路径。CLI、GUI、16 题离线基准通过，Recall@3 0.96875|
|Windows 冻结|`python -m PyInstaller --distpath <新目录>/dist --workpath <新目录>/build packaging/windows.spec`。源码预检和 `RAGDB-CLI.exe --self-test` 均通过依赖、离线资源、检索评估、隔离读和恢复。最终 GUI、CLI 的内嵌模块各 112 个与源码比对一致，素材和评估集一致|
|独立运行|冻结 CLI 版本 0.3.0，帮助、快速诊断、含中文空格路径的独立配置、19 题定位离线集均通过。默认和显式配置两次 GUI 限时启动均退出 0。显式配置没创建默认账号目录。另用冻结版实际 BGE 跑混合集 15 文档、22 题，配置、来源指标、阶段召回和负例计数均与源码一致|
|Inno Setup|只在隔离目录复制 installer.iss 并用已有 ISCC.exe 编译。未安装、签名、发布。编译用时 161.438 秒|

PyInstaller 报告 Chroma 的可选 FastAPI 服务、TensorBoard、tiktoken 数据收集、_cffi_backend、importlib_resources.trees、scipy.special._cdflib 和 Linux libgomp 等警告，另有第三方弃用提示。实际测试范围见表，不能由自检推断所有第三方扩展均可用。冻结测试限定 PATH 后 Git 不可见，快速诊断给出仓库导入依赖提示。

**本地试验产物。** 版本号沿用仓库值，和此前正式发布包同名，请用路径和哈希区分。两者均在 `.audit-work/main/`，未写入原 dist。Windows 安装程序会使用既有 AppId，未在当前机器执行安装。

|文件（相对本地试验目录）|字节|SHA256|
|---|---:|---|
|`pack2/dist/RAGDB-0.3.0-windows-x64-setup.exe`|409896509|`40d4c489726539ac687e2ac19f4a6d0cc192c5b4f772fff19f3afc5dbbff5126`|
|`wheel-candidate/rag_db_test-0.3.0-py3-none-any.whl`|1328726|`dd75ed9173e3c01dac4090818111c72eed2518534f4f9527e1a63f035501d895`|

## 十、修改文件汇总

开始和结束时均为 `main...origin/main`，HEAD 为 `d6ad5ea`。远端记录为 `https://github.com/Qorq-byte/RAG-desktop.git`。起点无已暂存、未暂存的跟踪文件变动。唯一已有的未跟踪项为本地记录，本轮未触碰。下表按目录列出本轮 **108 个已跟踪文件修改、46 个新增文件、0 删除**。验收时的新增项包含测试、证据、评估数据、SVG 与源码，未被忽略。计划与历史记录仅补充本轮结果或标明历史区间。

|目录|修改|新增|
|---|---|---|
|根目录|`.env.example`、`.gitignore`、`CONTRIBUTING.md`、`README.md`、`README.zh-CN.md`、`config.example.toml`、`findings.md`、`progress.md`、`task_plan.md`|—|
|`docs/`|`user-guide.md`|—|
|`docs/acceptance/`|—|`2026-12-19-project-optimization-audit.md`、`2026-12-19-project-optimization-metrics.json`、`2026-12-19-project-optimization-performance.json`、`2026-12-19-project-optimization.md`|
|`docs/acceptance/2026-12-19-ui/`|—|`after-0-1280.png`、`after-1-800.png`、`after-2-1280.png`、`after-6-800.png`、`after-auth-640.png`、`after-chat.png`、`after-dark-2.png`、`before-0-1280.png`、`before-1-800.png`、`before-2-1280.png`、`before-6-800.png`、`before-auth-640.png`、`before-dark-2.png`、`ragdb-tour.mp4`|
|`docs/media/`|`README.md`|—|
|`packaging/`|`launcher.py`|—|
|`scripts/`|`record_demo.py`|—|
|`src/ragdb/`|`auth.py`、`backup_cli.py`、`cli.py`、`config.py`、`diagnostics.py`、`evaluation_cli.py`、`logging.py`、`packaging_check.py`、`presentation.py`、`runtime.py`|—|
|`src/ragdb/application/`|`backup.py`、`chat.py`、`collections.py`、`embedding_rebuild.py`、`evaluation.py`、`evidence.py`、`generation.py`、`import_tracking.py`、`index_maintenance.py`、`ingestion.py`、`metadata.py`、`model_settings.py`、`operation_guard.py`、`search.py`、`sources.py`|`evaluation_chunks.py`、`resources.py`、`vectors.py`|
|`src/ragdb/desktop/`|`app.py`、`auth_page.py`、`backup_widget.py`、`chat_page.py`、`chat_widgets.py`、`components.py`、`import_feedback.py`、`model_settings_page.py`、`navigation.py`、`operations_page.py`、`pages.py`、`startup.py`、`study_pages.py`、`theme.py`、`window.py`、`workers.py`|`source_preview.py`|
|`src/ragdb/desktop/assets/`|—|`chevron-down.svg`、`chevron-up.svg`|
|`src/ragdb/domain/`|`errors.py`、`models.py`、`ports.py`|—|
|`src/ragdb/evaluation_data/`|—|`evidence_locations.json`、`mixed_retrieval.json`|
|`src/ragdb/infrastructure/chat/`|`ollama.py`、`openai_compatible.py`、`streaming.py`|—|
|`src/ragdb/infrastructure/chunking/`|`_common.py`、`code.py`、`text.py`|—|
|`src/ragdb/infrastructure/database/`|`fts.py`、`repository.py`、`schema.py`|—|
|`src/ragdb/infrastructure/embeddings/`|`local.py`、`ollama.py`、`openai_compatible.py`|—|
|`src/ragdb/infrastructure/github/`|`filters.py`、`importer.py`|—|
|`src/ragdb/infrastructure/parsers/`|`_common.py`、`code.py`、`markdown.py`、`ocr.py`、`pdf.py`、`powerpoint.py`、`text.py`、`word.py`|—|
|`src/ragdb/infrastructure/retrieval/`|`reranker.py`|—|
|`src/ragdb/infrastructure/vectorstore/`|`catalog.py`|—|
|`src/ragdb/infrastructure/watcher/`|`service.py`|—|
|`src/ragdb/infrastructure/web/`|`crawler.py`、`robots.py`|—|
|`tests/`|`conftest.py`|—|
|`tests/integration/`|`test_backup.py`、`test_embedding_rebuild.py`|`test_backup_integrity.py`、`test_collection_workflow.py`、`test_desktop_journey.py`、`test_desktop_workflows.py`、`test_mixed_retrieval.py`|
|`tests/integration/database/`|`test_conversations.py`、`test_fts.py`|`test_artifact_snapshots.py`、`test_hybrid_filters.py`、`test_storage_safety.py`|
|`tests/integration/ingestion/`|`test_import_records.py`、`test_index_lifecycle.py`|—|
|`tests/unit/`|`test_chat_service.py`、`test_desktop.py`、`test_desktop_theme.py`、`test_evidence.py`、`test_generation_service.py`、`test_github_importer.py`、`test_model_settings_page.py`、`test_overview_page.py`、`test_packaged_auth_defaults.py`、`test_packaging_launcher.py`、`test_sidebar_fan.py`、`test_source_deletion.py`、`test_welcome.py`、`test_wet_paint.py`|`test_credential_lifecycle.py`、`test_desktop_session_lifecycle.py`、`test_embedding_failures.py`、`test_evaluation_reporting.py`、`test_evidence_locations.py`、`test_external_imports.py`、`test_startup_diagnostics.py`、`test_workbench_legibility.py`|
|`tests/unit/chat/`|`test_chat_models.py`|—|
|`tests/unit/embeddings/`|`test_openai_compatible.py`|—|
|`tests/unit/parsers/`|—|`test_chunk_locations.py`、`test_source_fidelity.py`|
|`tests/unit/retrieval/`|—|`test_lazy_model_loading.py`、`test_search_snapshot.py`|
|`tests/unit/web/`|`test_crawler.py`|—|

`.audit-work/` 是本地忽略目录，含合成库、旧版快照、分组日志、测试包和对照中间结果，不纳入本表。原 `build/`、`dist/`、`config.toml`、`.env`、用户资料、锁文件与 Git 索引均未改动。仅收集已跟踪文件的 diff 不会包括新增源码和资源。交付源码时需一并保留上表中的新增文件，排除原有个人未跟踪项。

## 十一、剩余问题与限制

1. **无答案和证据不足。** BGE、Ollama 仍分别有 2/16、8/16 道负例进入提示词，BGE 也拦下一道有答案的低分改写题。不能对任意模型套用同一相似度阈值。回答引用检查可以防止错误编号，无法单凭编号证明内容正确。
2. **外部验证。** 没有使用真实 Supabase 账号、验证码邮件、找回密码、注销 Edge Function、付费 API 或真实系统密钥。Ollama 可用的是嵌入模型。没有可用于本次验收的真实聊天和重排权重。网页和 GitHub 功能使用本地受控响应与仓库，不代表公网速率、代理、登录、站点规则或供应商兼容性已验证。
3. **升级与交付。** 未在全新 Windows 机器安装、覆盖升级、卸载或多显示器跨屏拖动。新环境依赖同步试算需要补齐大量包，因此测试复用了现有依赖。历史安装包未更换。试验包未签名且版本号相同，需决定下一发布版本及升级策略。真实资料迁移、清理及回退均未执行。
4. **负载和可用性。** 空库切页中位时间增加，离线组尾延迟上升，启动时间受文件缓存和其他进程影响。增量停止属于协作取消，不能立即中断外部阻塞。上游 Chroma 偶发读取器失效仍依赖一次隔离进程恢复，未证明上游根因消失。未进行数日运行或百万片段压力测试。
5. **隐私和用法。** 备份包含可读正文、会话与历史来源路径，应按敏感资料保护。自定义问答或云端嵌入服务可收到问题、证据、历史或待嵌入内容。请核对地址和环境变量。外部问答、重建和历史跨集合续聊前应明确资料范围。旧版无目标标识的凭据仍有兼容读取逻辑，在配置文件外手动更换云端地址前应先清除旧凭据。
6. **产品范围。** 当前以前台 watch、单集合检索、现有文件格式与五类学习产物为主。跨库联合搜索、后台监听守护、任意表格文件和学习计划编辑等没有新增。它们涉及功能范围和数据语义选择，未计为本轮既有故障。技术债包括较大的 CollectionsPage 和 MainWindow，以及 CLI 与评估入口的延迟互引。

## 十二、运行指南

### 源码与桌面

在项目根目录使用 Python 3.11 和 uv。全新工作区可执行同步，本机验证使用同一锁的离线检查和试运行。保留账号目录的旧用户先按[使用指南](../user-guide.md#全库备份与恢复)备份。仅为新配置复制示例，不把本机设置覆盖到受跟踪文件。

```powershell
uv sync --frozen --inexact
if (-not (Test-Path -LiteralPath config.local.toml)) {
    Copy-Item -LiteralPath config.example.toml -Destination config.local.toml
}
uv run --frozen --no-sync ragdb --config config.local.toml doctor --quick
uv run --frozen --no-sync ragdb --config config.local.toml doctor
uv run --frozen --no-sync ragdb-gui --config config.local.toml
```

在源码工作台登录前，需要在 `[auth]` 填写自己的 Supabase 项目 URL 和公开客户端密钥，启用邮箱确认并在 Magic Link 模板配置数字验证码。禁止使用服务端密钥。工作台和知识库命令会在线复核账号。临时合成库评估无需账号。配置优先级依次为显式覆盖、进程环境、工作目录 .env、所选 TOML、内置默认。相对数据路径以启动目录为准。使用与原库相同的路径会访问该账号的已有数据，另建试用库应设置独立路径。

登录后用个人菜单的“模型”或 Ctrl+7 测试嵌入和问答服务。示例嵌入为 BGE，需已有模型缓存或允许首次下载。默认本地问答为 Ollama 的 qwen2.5:7b，需本地服务和相应权重。通过概览创建集合、导入测试文档、检索、提问，再点引用核对原文。变更已有集合使用的嵌入模型需执行“重建并切换”。单独改 TOML 或运行 reindex 不替代整体切换。

### 本地回归与评估

```powershell
.\.venv\Scripts\ragdb.exe --help
.\.venv\Scripts\python.exe -m ragdb --help
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m ragdb --config config.example.toml evaluate run --help
git diff --check
```

下面的示例在独立工作目录运行当前源码的五个数据集，输出使用随机目录名。命令仅在子进程内清除外部 RAGDB_ 配置，避免测试继承云端服务设置。默认选择确定性离线测试。若本地已有 BGE 缓存，使用参数 `bge`。已运行本地 Ollama 并安装 embeddinggemma:latest 后，可用 `ollama`。示例不会启动新服务或拉取模型。

```powershell
$mode = "offline"
@'
from pathlib import Path
import os, subprocess, sys, uuid
mode = sys.argv[1]
assert mode in ("offline", "bge", "ollama")
root = Path.cwd()
work = root / ".audit-work" / ("eval-" + uuid.uuid4().hex)
work.mkdir(parents=True)
env = {k:v for k,v in os.environ.items() if not k.upper().startswith("RAGDB_")}
env.update(PYTHONPATH=str(root / "src"), HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1",
           ANONYMIZED_TELEMETRY="False", PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring",
           PYTHONUTF8="1", OMP_NUM_THREADS="4", MKL_NUM_THREADS="4", RAYON_NUM_THREADS="2",
           TOKENIZERS_PARALLELISM="false", NO_PROXY="localhost,127.0.0.1",
           TEMP=str(work), TMP=str(work))
if mode == "ollama":
    env.update(RAGDB_EMBEDDING__PROVIDER="ollama",
               RAGDB_EMBEDDING__OLLAMA_BASE_URL="http://127.0.0.1:11434")
print(work, flush=True)
for name in ("benchmark","chinese_keyword","complex_documents","mixed_retrieval","evidence_locations"):
    args = [sys.executable, "-m", "ragdb", "--config", str(root/"config.example.toml"),
            "evaluate", "run", str(work/(mode+"-"+name+".json")),
            "--dataset", str(root/"src"/"ragdb"/"evaluation_data"/(name+".json"))]
    if mode == "offline":
        args.append("--offline")
    subprocess.run(args, env=env, cwd=work, check=True)
'@ | .\.venv\Scripts\python.exe - $mode
```

要复核改动前检索，可在独立目录提取 `d6ad5ea` 的 src 和示例配置，把上述 PYTHONPATH 与 --config 指向该快照，同时保持 --dataset 指向当前五个固定文件。无需切换现有分支。旧版不直接输出切片指标，定位复算需保留 `application.evaluation.benchmark` 创建的临时库，用当前 `score_chunk_labels` 对原始报告和只读数据库评分。每条报告的正例按题合并，耗时用每条查询的原始观测，不能直接平均各集的 P95。

## 十三、下一轮优先事项

1. 用单独测试租户和新建 Windows 测试账号完成注册、邮件、找回、密钥库、注销及双账号恢复。验证旧版备份和回退后，再决定升级说明、签名和发版编号。
2. 选独立留出资料，扩充相似实体、缺属性、例外条款、跨版本和多轮追问。为真实问答逐条标注事实、引用支持和拒答预期。分别测试有无重排及每个模型的证据阈值，兼顾负例误入和正例遗漏。
3. 在真实多屏下采样主题切换、窄窗任务页和长会话的事件延迟。用大库和持续更新复测 Chroma 读取、取消、资源释放、失败重试，按测量再决定局部绘制与分页策略。
4. 现有模块保持单一桌面架构。后续分离资料页的导入状态和预览控制，减少 CLI 入口互引，并把冻结程序自检与数据集指纹比对加入可复现的发布检查。

## 附录 · 合并前复核

2026-12-20 更新两版 README，另增[浅色](../media/citations-light.png)与[深色](../media/citations-dark.png)工作台截图。示例使用虚构的观星资料、离线检索和预设回答。加上这两张配图，合并范围为 108 个已有文件和 48 个新增文件。未包含个人记录、配置、知识库、模型、测试临时目录、安装程序或 wheel。

复跑完整测试，898 项通过，0 失败，0 跳过，457.34 秒。仍只有故意构造重复归档成员的 1 条警告。两个 README 和使用指南的 67 条 CLI 示例通过参数解析。使用现有锁定环境，从独立工作目录验证快速诊断、完整诊断、限时离屏启动和首页 16 题离线检索，Recall@3 为 0.96875。诊断按预期提示尚未配置登录及尚未创建数据目录。

## 附录 · 分阶段实施记录

|阶段|改动和定位|阶段验证与后续|
|---|---|---|
|0 基线|只读审计、四套合成集、三种嵌入、原生 Qt 尺寸与耗时、隔离 CLI|原版全量 552 通过、1 失败、1 警告，1190.60 秒。本机流式 HTTP 测试在沙箱内超时，沙箱外隔离复跑 1 通过，4.88 秒。最终全量仍保留此用例。|
|1 账号与凭据|runtime、model_settings、logging、embedding_rebuild、模型设置页与资源释放|凭据、模型测试和重建分组 99 通过。覆盖密钥轮换、端点变更、保存失败与取消。后续复核界面及日志。|
|1 启动与诊断|cli、diagnostics、evaluation_cli、theme、desktop 启动和账号生命周期|7 个新启动用例先失败，修复后连同诊断、认证、模型页和评估分组共 71 通过，140.39 秒。完整 doctor 仍实际导入依赖，快速方式只定位。|
|1 恢复与迁移|backup、backup_cli、backup_widget、auth、config、schema 和索引维护|并发迁移、存储边界及删除等首批 126 通过。补充归档身份、批量恢复与索引损坏验证后，备份、存储、维护分组 97 通过，1 个构造重复 ZIP 条目的警告。|
|2 桌面联通|登录与退出、控制器、学习、检索和详情页|启动和账号专项 21 通过。后续检查会话删除、信号恢复和诊断切集合。|
|3 文档和发布|parsers、chunking、ingestion、import_tracking、vectors、cli.reindex|文档解析与定位分组 50 通过。发布与取消新增用例在起点 12 失败，23 通过。正在验证补偿、重切、逐项进度。|
|4 检索|search、reranker、local、fts 和筛选|重排分数、活动代次、并发加载等分组 40 通过。四集 65 题，前后保持标签和模型配置不变。|
|1 验证补充|账号目录恢复、v8 快照列、活动向量与 FTS 恢复副本核验|存储、备份、认证、维护与任务页 240 通过，1 个故意构造的重复 ZIP 警告。学习快照回读加强后备份完整性 35 通过。|
|2 验证补充|Qt 会话生命周期、异步任务释放与控件操作|旧清理方式下 100 通过，后续组合 54、29 项分别通过。单页连续 20 个请求，结束后保留的任务从 20 降至 0。|
|3 导入与外部来源|按批检查向量、发布前校验、真实重切、进度和协作取消、仓库稳定地址与监听|导入分组 91 通过，外部来源分组 73 通过。网页、GitHub 使用受控响应或临时仓库。|
|3、4 解析与召回|Markdown、DOCX、PDF、OCR、切分和查询过滤|解析到检索组合 199 通过。补充集单独回归在原版与当前版的关键词阶段分别为 0.50 和 0.875，改后用例通过。|
|4 评估工具|Precision@K、Hit Rate@K、P50、重名正文、输入验证和资源释放|新增用例修复前 8 失败，联合导入与评估 70 通过，59.85 秒。|
|5 问答与学习|完成标志、整轮原子写入、取消、共享证据策略、可见片段快照|更新前 24 项失败，更新后 108 通过，31.39 秒。覆盖本机 HTTP 流式端点、断流、非法 JSON、编号与证据预算。|
|6 界面|首页引导、原文分页、窄窗动作、主题及控件状态、Qt 测试销毁|集合等组合 57 通过，色板等 68 通过。18 项重复检查清理后没有遗留顶层窗口。|
|6 模型|隐藏草稿隔离、空模型名可读取列表、提示必填可选、显示后台任务|新增 5 项先失败，模型设置及凭据分组 55 通过，32.97 秒。|
|7 计数与资源|SQL 计数、懒加载互斥、适配器释放、配置同步与故障回滚|手动编辑配置后不覆盖、同端点与换端点凭据、异常与取消等组合 143 通过。|
|8 边界复核|暂存后和事务提交后中断、提交结果未知、CLI 与 GUI 状态|新增三项先失败，修正后导入与集合 52 通过。回读发布代次，保护已生效向量。|
|9 实际联通|新建、导入、更新、搜索、问答、查看引用、停止和重试、切换集合、重开|原生 Qt 控件、SQLite、FTS 和 Chroma 使用真实实现，账号、选文件和问答服务隔离。端到端用例通过，另录制 900 帧演示。|
|9 检索补测|定位标注、实际原文预算、相似编号、负例|5 组合成集各 84 题，旧版和当前版各测 3 种嵌入。30 份报告通过配置、标注和逐题指标复核。|
|10 首轮回归|完整回归、最小复现、修复测试隔离|897 通过、1 失败。安装版测试遗留环境变量影响快速诊断。两项组合重现，修复后配置和诊断 27 项通过。|
|10 全部复跑|每个测试会话隔离默认路径和系统凭据，保留诊断断言|898 通过、0 失败、0 跳过，1 个预期 ZIP 警告，484.53 秒。|
|10 构建复核|重建冻结程序并检查字节码和静态资源|首轮构建早于最后两个导入模块的修正。再次构建，两份程序各 112 个模块与源码一致。冻结 CLI 五项自检、含空格的中文配置、19 题离线评估及两种 GUI 启动均通过。|
