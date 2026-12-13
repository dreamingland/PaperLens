# PaperLens · 本地优先的文献调研工作台

[![License: AGPL v3](https://img.shields.io/badge/license-AGPL--3.0-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776AB.svg)](https://www.python.org/)
[![Node 20+](https://img.shields.io/badge/node-20%2B-339933.svg)](https://nodejs.org/)

PaperLens 是一个**本地单用户**的文献调研 Web 应用，面向需要精读大量论文的研究者。它把「文献库 → PDF 挂载 → LLM 导读 → 论文问答 → 阅读笔记 → 文献发现」串成一条完整工作流，数据与 PDF 全部保存在本机，只在你显式操作时调用外部 API。

> 当前为 `v0.1.0` 早期版本，接口与数据库结构仍可能变化。本项目**不附带论文 PDF、用户数据和完整调研库**，只提供源码、文档与少量示例元数据。

## 功能

- **文献库**：按 CCF 研究领域浏览（网络、数据库、人工智能等 + 其他），标题/作者/简介/笔记正文搜索，按年份/CCF 等级（A/B/C/其他）/PDF 状态/推荐筛选；阅读状态与优先级。领域与分级依据 CCF 2026 推荐目录，内置分类数据。主题标签在导入后自动生成（导读完成时更新，卡片最多展示 3 个 +「+N」）；**话题词云**按当前领域统计标签并归并近义主题，多选确认后在左侧生成筛选分组（可累积多轮、可续选、刷新后保留）；支持删除文献及其本地 PDF / 导读 / 笔记资产。
- **PDF 导入与挂载**：上传本地 PDF，自动抽取标题并推荐库内最匹配文献；低相似度二次确认；替换保留备份、支持解绑与浏览器内预览。
- **开放获取 PDF 获取（手动触发）**：详情页点击后依次查询 arXiv → OpenAlex → Semantic Scholar → Unpaywall；下载后校验文件头、大小、标题相似度与 DOI 冲突；来源、版本、license 写入 provenance。**不绕过付费墙、不后台批量抓取**。
- **文献发现**（独立工作区，与文献阅读台一键切换）：自然语言描述需求（如「从 INFOCOM 2026 找到以 agent 为核心的工作」），LLM 解析为结构化计划（会议 / CCF 等级或领域 / 年份区间 / 关键词 / 硬性条件）；关键词按「必须（AND）+ 并列可选（OR）」两桶语义检索 OpenAlex、DBLP 本地索引、会议官网程序页、Semantic Scholar、arXiv，合并去重后标注 CCF 等级并按相关度与年份综合排序，再由 LLM 逐篇打分、给出中文理由，勾选批量导入（标题/DOI/arXiv 三重去重）。三种模式：快速 / 均衡 / 深度（默认深度，召回上限 200 条）。会话与消息持久化到 SQLite，支持历史会话管理、SSE 进度重挂、追问与「会话内结果分析」（在结果池内按条件或主题继续筛选），有用 / 不相关反馈参与后续重排。**参考文献模式**：查询中要求筛选某篇本地论文的引用文献时，读取该论文在 OpenAlex 的引文图谱（不可用时解析本地 PDF 参考文献并逐条回查原文），再按主题打分筛选。
- **LLM 精读导读**：PyMuPDF 解析全文，定位并裁剪关键图表，Qwen-VL 校验与读图，DeepSeek 生成带原文页码的中文 Markdown 导读；后台任务 + SSE 进度；版本保留与 token 账本。
- **论文问答**：基于论文相关页、导读与图表说明，流式回答并保留 `[p. N]` 页码引用；历史按论文保存。
- **阅读笔记**：Milkdown Crepe 所见即所得编辑器，底层为 Markdown；粘贴图片自动上传；1.5s 防抖自动保存 + `updated_at` 乐观锁；历史快照（自动 10 分钟合并、保留 20 个）；导入/导出 Markdown（含图片时打包 zip）；支持独立笔记窗口。
- **模型分工**：`config/api_models.json` 按任务槽位配置模型——`main`（主模型）负责文献发现的检索规划与相关性筛选、会话内追问分析、阅读台对话、参考文献解析和导读撰写；`subquery`（轻量模型）负责爬虫子查询 / 追问补漏与导入后主题打标；`vision`（视觉模型）负责导读中的图表识别。槽位到提供方的路由由代码常量固定，密钥不出后端。
- **模型与用量**：齿轮弹窗只读展示各任务（检索规划 / 相关性筛选 / 追问分析 / 导读撰写 / 阅读台对话 / 子查询 / 图表识别 / 预分桶等）当前使用的模型与提供方；「模型与用量」页签查看今日 / 累计的调用次数与 token 统计。

## 快速开始

### 环境要求

- Python 3.11+（开发时在 3.14 上验证）
- Node.js 20+（开发时在 24 上验证）
- Windows / Linux / macOS 均可运行；仓库内的 `scripts/*.ps1` 是 PowerShell 便捷脚本，其他平台请按下方手动命令执行

### 1. 克隆与安装

```powershell
git clone git@github.com:dreamingland/paperlens.git paperlens
cd paperlens

# 后端
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1        # Linux/macOS: source .venv/bin/activate
pip install -e ".[dev]"

# 前端
cd ..\frontend
npm install
```

### 2. 配置模型与检索源 key（可选）

不配置模型也能浏览文献库、导入/预览 PDF、编辑笔记；**生成导读、论文问答、文献发现需要对应的模型**。

```powershell
cd ..   # 回到仓库根目录
Copy-Item config\api_models.example.json config\api_models.json
# 编辑 config\api_models.json，填入 DeepSeek / DashScope(Qwen) 的 API key
```

- `config/api_models.json` 已被 `.gitignore` 忽略，不会被前端读取，也不会写入数据库或日志；
- 完整字段、路由规则与环境变量见 [docs/CONFIGURATION.md](docs/CONFIGURATION.md)。

文献发现用到的检索源 key 与联系邮箱放在**另一个文件** `config/api_keys.json`，从示例复制后填写：

```powershell
Copy-Item config\api_keys.example.json config\api_keys.json
```

```json
{
  "openalex": "",
  "semantic_scholar": "",
  "contact_email": ""
}
```

| 字段 | 作用 | 不填时 |
| --- | --- | --- |
| `openalex` | OpenAlex 免费 key，独立每日额度（<https://openalex.org/users/me> 申请） | 走匿名池，与同 IP 共享小额每日预算，深度模式更容易耗尽 |
| `semantic_scholar` | Semantic Scholar key | 走匿名共享池，限流频繁（常 429，整体降级） |
| `contact_email` | 联系邮箱：OpenAlex / Crossref 请求附 `mailto`（polite pool），也是 Unpaywall 的必填项 | 不加 `mailto`；跳过 Unpaywall 的 PDF 获取 |

- 该文件同样被 `.gitignore` 忽略；**检索源 key 只从 `config/api_keys.json` 读取，不使用环境变量**；
- 缺文件、缺条目或空串一律按匿名方式访问对应平台，不影响其他功能；密钥只在后端使用，不进前端、不写数据库、不进日志。

### 3. 初始化文献库

```powershell
cd backend
$env:PYTHONUTF8 = "1"
python -m app.seed
```

仓库**不包含调研文档和论文 PDF**。默认行为：

- 找不到完整调研文档时，自动使用 `backend/seed/sample_survey.md`（10 条公开元数据示例）；
- 同时导入 `backend/seed/sigmod2026.json` 中的 8 条 SIGMOD 2026 元数据（没有 PDF，仅可浏览）；
- 预期库内 **18 条**记录，重复执行幂等，不会覆盖已挂载 PDF 或笔记。

使用自己的调研文档或 PDF 目录：

```powershell
python -m app.seed --survey "D:\path\to\survey.md"
python -m app.seed --sigmod-dir "D:\path\to\sigmod-pdfs"
# 或设置环境变量：PAPERLENS_SURVEY / PAPERLENS_SIGMOD_DIR
# 跳过示例数据：--skip-survey；跳过 SIGMOD 元数据：--skip-sigmod
```

调研文档格式说明见 [backend/seed/sample_survey.md](backend/seed/sample_survey.md)。

### 4. 开发模式

```powershell
# 终端 A：后端
cd paperlens\backend
$env:PYTHONUTF8 = "1"
python -m uvicorn app.main:app --reload --port 8765

# 终端 B：前端
cd paperlens\frontend
npm run dev
```

访问 <http://127.0.0.1:5173>。Vite 会把 `/api` 代理到 `127.0.0.1:8765`。

也可以使用 `.\scripts\dev.ps1` 一次启动两个窗口（仅 Windows PowerShell）。

### 5. 生产/单端口模式

```powershell
cd paperlens\frontend
npm run build

cd ..\backend
$env:PYTHONUTF8 = "1"
python -m uvicorn app.main:app --host 127.0.0.1 --port 8765
```

访问 <http://127.0.0.1:8765>。FastAPI 会托管 `frontend/dist` 并处理 SPA 路由；API 文档在 `/docs`。

## 数据与隐私

- **本仓库不含论文 PDF、用户笔记或完整调研库**。示例 seed 只有 10 条公开论文元数据与 8 条 SIGMOD 元数据；论文全文需你自行通过合法渠道获取后用「导入 PDF」挂载。
- 模型与检索源密钥分别保存在本机 `config/api_models.json` 与 `config/api_keys.json`（均被 `.gitignore` 忽略，仅后端读取，不进前端、数据库或日志）；运行时数据默认在 `paperlens/data/`（SQLite、PDF、图表、笔记图片、缓存、备份），已被 `.gitignore` 忽略，可用 `PAPERLENS_DATA_DIR` 指向其他目录。
- 生成导读与论文问答时，**论文文本（导读还包括图表图片）会发送给所配置的第三方 LLM 服务**（DeepSeek / 阿里云百炼）；文献发现会把查询与候选标题/摘要发送给 LLM 与公开检索源；参考文献模式还会发送所匹配本地论文的标题，PDF 兜底解析时发送参考文献原文片段。请勿对不允许外发的材料使用这些功能。
- 开放获取助手只查询合法的开放接口，遵守目标站点限制；不绕过付费墙、不驱动无头浏览器、不做后台批量抓取。
- 服务默认只监听 `127.0.0.1`，无账号与鉴权，请勿直接暴露到公网。细节见 [docs/DATA_AND_PRIVACY.md](docs/DATA_AND_PRIVACY.md) 与 [SECURITY.md](SECURITY.md)。

## 测试

```powershell
cd backend
python -m pytest -q
```

测试会把 `PAPERLENS_DATA_DIR` 指向临时目录，不需要 API key，也不访问真实数据。前端构建检查：

```powershell
cd frontend
npm run build
```

## 架构速览

```mermaid
flowchart LR
  UI[React + Ant Design + Milkdown] -->|/api| API[FastAPI]
  API --> DB[(SQLite)]
  API --> FS[data/ 本地文件]
  API --> DS[DeepSeek 文本模型]
  API --> QW[Qwen-VL 视觉模型]
  API --> SRC[OpenAlex / DBLP 本地索引 / arXiv / S2 / Unpaywall / 会议官网]
  JOBS[后台任务 + SSE 进度] --- API
```

- 后端：FastAPI + 原生 `sqlite3`（手写 SQL），任务进度通过 jobs + SSE 推送；
- 前端：React 19 + Ant Design 5 + Vite，笔记编辑器为 Milkdown Crepe；
- 导读以 Markdown 为唯一真源，图表占位符替换为站内 URL，并保留原文页码；
- 文献发现的召回全部来自真实检索源（OpenAlex、本地 DBLP 索引等），LLM 只做意图解析与相关性重排，避免凭空生成论文。

模块划分、数据模型与三条核心流水线见 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)。

## 已知限制

- 仅面向本地单用户，不做多用户、权限与公网部署；
- 图表裁剪基于 caption 与绘图区域启发式，异常版式可能错裁；人工取舍尚未实现；
- Semantic Scholar 匿名池经常 429，OpenAlex 匿名池有每日预算，ACM DL/OpenReview 常返回 403——这些情况会降级或提示手动下载，不影响其他功能；
- 文献发现对会议官网候选的元数据补全每次任务最多 12 次查询，其余候选仅保留标题；
- 深度模式召回上限 200 条，且会更快消耗 OpenAlex 每日预算；本地 DBLP 索引按需刷新，尚未收录的最新录用可能只能由 OpenAlex / 会议官网补到；
- 论文问答使用词面检索选页，过于抽象的问题可能漏页；
- 删除文献会一并清理其本地 PDF / 导读 / 笔记文件；但清空笔记正文不会立即清理磁盘上的图片资产（暂无 GC）；
- 前端因 Milkdown/Crepe 主包较大（约 2.9MB，gzip 约 0.9MB），本地应用可接受。

## 路线图

- 导读/笔记联动（图表卡片插入笔记、页码跳转）
- 导读版本切换 UI、图表人工取舍
- 批量开放 PDF 获取、检索结果缓存
- 词云主题归纳表维护（模型归纳 + 人工复核，替代手工别名表）
- 成本看板、备份与资产 GC
- 更稳的问答检索（嵌入/混合检索）

## 参与贡献

欢迎提交 Issue 与 Pull Request。开始前请阅读 [CONTRIBUTING.md](CONTRIBUTING.md)。安全问题请按 [SECURITY.md](SECURITY.md) 私下报告，不要公开提交 Issue。

## 许可证

本项目以 [GNU Affero General Public License v3.0 or later](LICENSE)（AGPL-3.0-or-later）发布。注意后端依赖 **PyMuPDF**，其许可为 AGPL-3.0 或 Artifex 商业许可；分发衍生作品时请遵守 AGPL。其余依赖许可见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

Copyright (C) 2026 PaperLens contributors.

---

## English Quick Start

PaperLens is a local-first, single-user literature workspace for reading and organizing papers. It ships **source code and documentation only** — no papers, PDFs, or user data.

```bash
git clone git@github.com:dreamingland/paperlens.git paperlens && cd paperlens

# Backend
cd backend
python -m venv .venv && . .venv/bin/activate   # Windows: .\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
PYTHONUTF8=1 python -m app.seed

# Frontend (dev)
cd ../frontend
npm install
npm run dev
```

- Models are optional for browsing/PDF/notes. Copy `config/api_models.example.json` to `config/api_models.json` and add a DeepSeek key (text) and a DashScope/Qwen key (vision) for guides, chat, and discovery.
- Search-source keys live in `config/api_keys.json` (copy from `config/api_keys.example.json`): optional `openalex` / `semantic_scholar` keys and a `contact_email` (polite pools; required for Unpaywall). Keys are read by the backend only and are ignored by git.
- The default seed uses `backend/seed/sample_survey.md` plus 8 SIGMOD metadata records when no external survey is found; no PDFs are bundled.
- Run tests with `cd backend && python -m pytest -q`. Tests use a temporary data directory and need no API keys.
- Privacy: paper text (and figure images for guides) is sent to the configured LLM provider only when you explicitly trigger these features. The server binds to `127.0.0.1` by default; there is no authentication.
- The library supports topic tags (auto-generated after import) and a topic word cloud that turns multi-selected themes into saved filter groups; the discovery workspace (文献发现) keeps sessions in SQLite, supports deep mode and in-session result analysis.
- License: AGPL-3.0-or-later. See [LICENSE](LICENSE) and [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

More: [Architecture](docs/ARCHITECTURE.md) · [Configuration](docs/CONFIGURATION.md) · [Data & Privacy](docs/DATA_AND_PRIVACY.md) · [Usage](docs/USAGE.md).
