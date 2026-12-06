# 架构设计

本文描述 PaperLens `v0.1.0` 的总体架构、数据模型与核心流水线，面向贡献者与二次开发者。产品使用说明见 [USAGE.md](USAGE.md)。

## 1. 目标与约束

- **本地优先、单用户**：FastAPI 只绑定 `127.0.0.1`，数据存本机 SQLite 与文件系统；
- **可控成本**：文本/视觉模型分工，调用可追踪（`llm_calls`），避免无意义重复生成；
- **可解释与可回退**：导读以 Markdown 为唯一真源、保留原文页码；所有生成有版本记录；外部来源写入 provenance；
- **边界明确**：只查询合法开放接口，不绕过付费墙、不后台批量抓取、不用模型幻觉代替真实检索。

## 2. 总览

```mermaid
flowchart LR
  subgraph Browser
    UI[React 19 + Ant Design + Milkdown]
  end

  subgraph Backend[FastAPI]
    API[API Routers]
    SVC[Services]
    JOBS[Jobs + SSE]
    LLM[LLM Router]
    SEED[Deterministic Seed]
  end

  UI -->|/api| API
  API --> SVC
  SVC --> JOBS
  SVC --> LLM
  SVC --> DB[(SQLite)]
  SVC --> FS[data/ 文件]
  LLM --> DS[DeepSeek]
  LLM --> QW[Qwen-VL]
  SVC --> SRC[OpenAlex / arXiv / S2 / Unpaywall / 会议官网]
  SEED --> DB
  SEED --> FS
```

- 前端开发时由 Vite 代理 `/api` 到 `127.0.0.1:8765`；生产时 FastAPI 托管 `frontend/dist` 并处理 SPA 路由；
- 后台任务统一写入 `jobs`，前端通过 `GET /api/jobs/{id}/events`（SSE）获取进度；
- 所有 LLM 调用经由 `app/llm/client.py`，统一处理路由、流式、视觉 JSON 与 token 记录。

## 3. 代码结构

| 层 | 路径 | 职责 |
| --- | --- | --- |
| API | `backend/app/api/` | venues、papers、pdf_import、pdf_fetch、discovery、guides、chat、notes、jobs、assets |
| 服务 | `backend/app/services/` | `pdf`（标题/挂载/候选）、`pdf_fetch`（OA 获取）、`paper_content`（分页解析/缓存/参考文献段）、`figures`（图表裁剪）、`guide_service`、`chat_service`、`notes_service`、`discovery_service`、`citations`（参考文献模式）、`openalex`（OpenAlex 共用工具）、`ccf`（CCF 领域/分级分类）、`jobs`、`llm_log` |
| LLM | `backend/app/llm/client.py` | 配置加载、文本/视觉路由、流式、JSON 输出、重试与账本 |
| 数据 | `backend/app/db.py`、`schema.sql` | 连接管理、建表、迁移辅助 |
| Seed | `backend/app/seed/` | 调研 Markdown 解析、SIGMOD 元数据导入、venue 定义 |
| 前端 | `frontend/src/` | `pages/`、`components/`、`api/client.ts`、`types.ts`、样式文件 |

数据库使用**原生 `sqlite3` + 手写 SQL**，不引入 ORM。所有表在 `schema.sql` 中定义，启动时 `init_db()` 幂等建表，并对旧库执行轻量迁移（如 `venues.field/ccf_rank`）。

## 4. 数据模型

### 4.1 主要表

| 表 | 说明 |
| --- | --- |
| `venues` | 会议/期刊（名称、年份、展示顺序、颜色、CCF `field`/`ccf_rank`），`(name, year)` 唯一 |
| `papers` | 文献主表：标题、作者、摘要、相关度、阅读状态、优先级、标签、PDF 元数据、`provenance_json`、`needs_review` |
| `guides` | 导读版本：Markdown、模型、输入哈希、token、版本号、`is_current` |
| `figures` | 图表：页码、bbox、图片路径、caption、类型、描述、重要性、`selected` |
| `notes` | 每篇论文一份 Markdown 笔记（主键 `paper_id`）与字数、`updated_at` |
| `note_assets` | 笔记粘贴图片：路径、MIME、宽高 |
| `note_revisions` | 笔记历史快照（覆盖前内容） |
| `chat_threads` / `chat_messages` | 每篇论文一个问答线程与消息、引用、状态、token |
| `jobs` | 后台任务：kind、stage、progress、message、result_json、error |
| `llm_calls` | LLM 调用账本：provider、model、purpose、tokens、延迟、状态 |
| `settings` | 应用级键值设置 |
| `search_cache` | 预留的检索结果缓存（当前未启用） |
| `papers_fts` | FTS5 trigram 索引（当前列表搜索主要用 `instr(lower(...))`，笔记正文另行匹配） |

### 4.2 关键字段与约束

- `papers.source_key` 唯一，用于 seed 幂等：`survey:<venue_id>:<title_norm>`、`sigmod2026:<filename>`、`discovery:<title_norm>`；
- `venues.field`/`venues.ccf_rank` 依据 `backend/seed/ccf2026.json`（CCF 2026 目录的领域/分级事实数据）分类；启动时自动迁移旧库并回填，新 venue 在 seed/discovery 创建时即时分类，无法确定的一律 `other`/`NULL`；
- `papers.provenance_json` 记录来源。seed 更新时保留 `pdf_fetch` 与 `discovery` 键；手工上传 PDF 会清理旧的自动来源；
- `papers.needs_review=1` 表示缺作者/链接等元信息（历史边界条目与标题-only 候选）；
- `guides.is_current` 标记当前导读版本，历史版本保留；
- `notes.updated_at` 用作乐观锁版本号，客户端 PUT 必须携带 `expected_updated_at`。

## 5. 任务与 SSE

1. 创建任务的 API 端点必须是 `async def`（`asyncio.create_task` 需要运行中的事件循环）；
2. `create_job(conn, paper_id, kind)` 写入 `jobs`，kind 取值：`generate_guide`、`fetch_pdf`、`discovery_search`（`paper_id` 可为 `NULL`）；
3. 后台线程使用独立 `db_session()`，通过 `update_job()` 更新 stage/progress/message；
4. 前端用 `EventSource` 订阅 `GET /api/jobs/{id}/events`，任务结束后返回最终结果；
5. 服务重启时 `mark_interrupted_jobs()` 将未完成任务标记为失败，避免悬挂。

## 6. 核心流水线

### 6.1 PDF 导入与挂载

1. 上传临时 PDF：校验 `%PDF-`、大小 ≤100MB、是否加密；
2. 用 PyMuPDF 抽取首页/全文标题，计算 `title_similarity`（阈值 `0.45`）；
3. 返回库内候选；用户确认后 `attach_pdf` 复制到 `data/papers/<paper_id>/source.pdf`，记录 SHA256、页数、文件名；
4. 替换保留 `source.prev.pdf`；解绑保留文件；手工上传会清理旧的 `pdf_fetch` provenance；
5. 预览通过 `GET /api/papers/{id}/pdf` 以 inline 方式返回。

### 6.2 开放获取获取（显式触发）

1. 解析器顺序：arXiv → OpenAlex → Semantic Scholar → Unpaywall（需 `config/api_keys.json` 的 `contact_email`）；
2. HTTP 仅允许 `http/https`，拒绝私网/回环地址，限制重定向次数；下载校验 `%PDF-` 与大小；
3. 标题相似度达标自动挂载；不达标保留候选等待用户确认；DOI 冲突强制确认；
4. 成功写入 `provenance_json.pdf_fetch`（resolver、source_label、version、license、URL、fetched_at）；
5. ACM DL/OpenReview 常 403：记录失败原因并返回手动搜索链接，不尝试绕过。

### 6.3 导读生成

```mermaid
sequenceDiagram
  participant FE as 前端
  participant API as FastAPI
  participant JOB as 后台任务
  participant PDF as PyMuPDF
  participant QW as Qwen-VL
  participant DS as DeepSeek

  FE->>API: POST /api/papers/{id}/guide
  API->>JOB: create_job(generate_guide)
  JOB->>PDF: 分页文本 + caption 定位
  JOB->>PDF: 区域渲染裁剪图表
  JOB->>QW: 校验/描述/读图（JSON）
  Note over JOB: 长文先分节摘要（>90k 字符）
  JOB->>DS: 撰写中文 Markdown 导读
  JOB->>JOB: 替换 [[FIG:Fx]] 占位符、回填页码
  JOB->>API: 写入 guides（版本）
  API-->>FE: SSE 进度与结果
```

- 最多保留 6 张关键图；图表可复用，重新生成主要重跑文本模型；
- 导读**不包含**“研究主线/个人研究关系”章节，生成后由程序清洗；
- 导读必须带原文页码引用。

### 6.4 论文问答

- 上下文由论文相关页（词面检索）、导读与图表说明组成；
- DeepSeek 流式输出，前端用 `fetch` 解析 SSE（非 EventSource）；
- 回答保留 `[p. N]` 页码引用；历史写入 `chat_threads/chat_messages`；
- 未生成导读也可用（有 PDF 即可）。

### 6.5 阅读笔记

- 编辑器 Milkdown Crepe，WYSIWYG 仅负责编辑体验；`notes.content_md` 是唯一存储格式；
- 1.5s 防抖自动保存 + Ctrl+S；保存带 `expected_updated_at` 乐观锁，冲突返回 409；
- 历史快照记录覆盖前内容：自动快照 10 分钟内合并、保留 20 个；导入/恢复/手动快照强制生成；
- 粘贴图片上传到 `data/note_assets/<paper_id>/`，正文插入站内 URL；
- 导出无图片时返回 `.md`，有图片时返回 zip（`note.md` + `assets/`，链接重写为相对路径）；
- 文献库搜索会匹配笔记正文，命中结果附带 `note_match`。

### 6.6 文献发现

```mermaid
flowchart LR
  Q[自然语言需求] --> P[LLM 意图解析]
  P --> OA[OpenAlex]
  P --> CONF[会议官网程序页]
  P --> S2[Semantic Scholar]
  P --> AX[arXiv]
  OA --> M[合并去重]
  CONF --> EN[标题元数据补全<br/>最多 12 次]
  S2 --> M
  AX --> M
  EN --> M
  M --> R[LLM 相关性重排<br/>失败回退启发式]
  R --> C[候选勾选]
  C --> I[批量导入<br/>标题/DOI/arXiv 三重去重]
```

- 召回全部来自真实检索源；LLM 只做意图解析与重排，**不生成论文列表**；
- 会议官网抽取三级策略：`paper-title` 类名 → USENIX presentation 锚点 → 信息类 `<strong>`/锚点/列表回退；
- 会议官网候选只有标题，用 OpenAlex `title.search` 补全（相似度 ≥0.85），每次任务最多 12 次查询，其余保留标题-only；
- 重排失败时使用启发式评分并标记 `ranking_fallback`；S2 429、官网 403 等失败按源隔离，不致命；
- **参考文献模式**：查询带明确引用意图且命中本地论文时，普通检索源全部跳过，只走 `services/citations.py`：先用 DOI/标题定位 OpenAlex work 并批量取 `referenced_works`（≤200）；不可用时解析本地 PDF 的 References 文本，DeepSeek 只做结构化，每条标题必须能在原文中逐字核对，否则丢弃。候选仍复用主题重排与导入；`plan.mode="references"`，来源标签「本地论文引文」；
- 导入自动创建未收录会议（`display_order=99`），来源/查询/分数写入 `provenance_json.discovery`；参考文献模式额外写入 `reference_of`。

## 7. LLM 集成

- 配置：`config/api_models.json`（从 `config/api_models.example.json` 创建），字段与路由见 [CONFIGURATION.md](CONFIGURATION.md)；
- provider 选择：当前固定为文本 DeepSeek、视觉 Qwen（`app/llm/client.py` 的 `TEXT_PROVIDER` / `VISION_PROVIDER` 常量），没有自动 fallback；配置中的 `routing` 字段为预留，尚未被读取。新增模型提供方需要改代码；
- 视觉模型输出 JSON（校验/描述/重要性），文本模型负责长文写作、重排与对话；
- 所有调用记录到 `llm_calls`；`/api/health` 只返回脱敏的配置状态；
- 无模型配置时：浏览、PDF、笔记可用；导读、问答、发现不可用。

## 8. 关键设计决策

| 决策 | 原因 |
| --- | --- |
| SQLite + 手写 SQL | 本地单用户、零外部依赖、便于审计与迁移 |
| Markdown 为导读/笔记唯一真源 | 可导出、可版本化、可程序校验、可互相引用 |
| 图表用区域裁剪而非 `get_images()` | 论文大量矢量图，`get_images()` 会漏图 |
| seed 确定性、免费、幂等 | 可重复初始化，不覆盖用户数据，不调用 LLM |
| provenance 白名单合并 | 重跑 seed 保留开放获取/文献发现来源 |
| 后台任务 + SSE | 长任务可视化，避免 HTTP 超时 |
| 前端单仓库构建、FastAPI 托管 | 单端口部署，适合本地应用 |

## 9. 扩展点

- **新增检索源**：在 `services/discovery_service.py` 的 `SEARCH_SOURCES` 注册表加入解析器，输出统一候选结构，并沿用源隔离与失败降级；
- **新增模型提供方**：在 `config/api_models.example.json` 增加模型项与路由键，前端无需改动；
- **搜索升级**：`papers_fts` 已建好，可切换为 FTS 查询；`search_cache` 可用于检索结果缓存；
- **图表人工取舍**：`figures.selected` 字段已预留；
- **问答检索升级**：可将 `paper_content` 的词面选页替换为嵌入/混合检索，接口保持不变。

## 10. 部署与安全

- 开发：Vite `:5173` + Uvicorn `:8765`；生产：构建前端后由 FastAPI 单端口托管；
- 默认只绑定 `127.0.0.1`，无鉴权；不要暴露公网；
- 安全控制与威胁模型见 [SECURITY.md](../SECURITY.md)；数据外发与版权边界见 [DATA_AND_PRIVACY.md](DATA_AND_PRIVACY.md)。
