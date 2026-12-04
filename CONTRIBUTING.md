# 贡献指南

感谢你关注 PaperLens。本文说明开发环境、代码约定、测试方式与提交要求。

## 行为准则

请保持友善、就事论事。技术分歧用基准、复现步骤和代码说话；不要人身攻击、骚扰或泄露他人隐私数据。

## 开始之前

- 先搜索已有 Issue，避免重复；
- 较大的功能或架构改动，请先开 Issue 讨论方案；
- 安全问题不要公开提交 Issue，按 [SECURITY.md](SECURITY.md) 私下报告。

## 项目结构

```
paperlens/
├─ backend/
│  ├─ app/api/          # FastAPI 路由（venues/papers/pdf_*/discovery/guides/chat/notes/jobs/assets）
│  ├─ app/services/     # PDF、图表、导读、问答、笔记、任务、发现等业务逻辑
│  ├─ app/llm/client.py # DeepSeek/Qwen 路由、流式与 JSON 视觉调用
│  ├─ app/seed/         # 确定性 seed（示例调研 + SIGMOD 元数据）
│  ├─ app/schema.sql    # SQLite 表结构
│  └─ tests/            # pytest（使用临时数据目录）
├─ frontend/src/        # React 19 + Ant Design 5 + Vite
├─ config/              # api_models.example.json；真实密钥文件不提交
├─ docs/                # 架构、配置、数据与隐私、使用指南
└─ scripts/             # PowerShell 便捷脚本
```

## 开发环境

### 后端

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1        # Linux/macOS: source .venv/bin/activate
pip install -e ".[dev]"
$env:PYTHONUTF8 = "1"               # Windows 中文路径/输出建议
```

### 前端

```powershell
cd frontend
npm install
```

### 初始化示例库

```powershell
cd backend
$env:PYTHONUTF8 = "1"
python -m app.seed                   # 无调研文档时自动使用 backend/seed/sample_survey.md
# 或指向自己的调研文件：
python -m app.seed --survey path\to\survey.md
# 不触碰真实数据目录：
$env:PAPERLENS_DATA_DIR = "D:\temp\paperlens-dev"
```

### 启动

```powershell
# 终端 A
cd backend
$env:PYTHONUTF8 = "1"
python -m uvicorn app.main:app --reload --port 8765

# 终端 B
cd frontend
npm run dev
```

Windows 下也可以运行 `.\scripts\dev.ps1`。生产构建见 [README](README.md)。

## 测试

```powershell
cd backend
python -m pytest -q                 # 不访问网络、不需要 API key
cd ..\frontend
npm run build                       # TypeScript 检查 + 生产构建
```

- 所有后端测试共享 `tests/conftest.py` 指定的临时 `PAPERLENS_DATA_DIR`，不会触碰 `paperlens/data/`；
- 个别测试依赖 `SIGMOD2026/` 下的 PDF 样本，文件不存在时会自动跳过；
- 涉及真实网络或真实数据库的临时验证请用独立数据目录，不要写进自动化测试；
- 新增功能请附带测试，尤其是解析、去重、provenance、SSRF、乐观锁等边界逻辑。

## 代码约定

### 通用

- 交流语言中文优先，代码标识符与注释使用英文；论文术语可保留英文；
- 不提交 `data/`、`config/api_models.json`、日志、构建产物或任何论文 PDF；
- 不要在代码、测试、日志、文档中写入真实 API key；
- 提交前运行 `git status` 与 `git diff --check`。

### 后端

- 使用**原生 `sqlite3` + 手写 SQL**，不引入 ORM；
- 修改表结构时同步更新 `app/schema.sql`，并考虑既有数据库的兼容迁移（`CREATE TABLE IF NOT EXISTS` / `ALTER TABLE`）；
- 后台线程中的数据库操作使用独立 `db_session`；创建后台任务的端点必须是 `async def`（需要运行中的事件循环）；
- 任务进度统一走 `jobs` + SSE；修改事件协议时同步修改前端 `ChatPanel.tsx` / 轮询组件；
- LLM 只负责解析、摘要、重排与写作；**文献召回必须来自真实检索源**，不允许让模型凭记忆生成论文列表；
- 外部抓取遵守项目边界：仅公开页面/开放 API、限制大小与重定向、SSRF 校验；不绕过付费墙、不驱动无头浏览器、不做后台批量抓取；
- 新增模型提供方时使用 `config/api_models.example.json` 的字段风格，并确保 `/api/health` 只返回脱敏信息。

### 前端

- React 19 + Ant Design 5 + TypeScript；API 类型保持后端 `snake_case`；
- 新组件样式优先复用 `styles.css` / `guide.css` / `notes.css` 的既有变量与类名；
- 笔记编辑器以 Markdown 为唯一真源：不要把 WYSIWYG 内部状态当作存储格式；
- 图片上传失败必须抛错，不要插入坏链接；
- 交互变更请覆盖空态、加载态、错误态与长文本场景。

## 数据库与数据安全

- `notes` 保存必须携带 `expected_updated_at` 乐观锁；不得绕过；
- 快照语义是「覆盖前的旧内容」；导入/恢复/手动快照必须强制生成；
- seed 必须幂等、确定性、不调用 LLM，且保留用户已挂载 PDF、阅读状态、笔记、导读与 provenance（`pdf_fetch`、`discovery`）；
- PDF 挂载/替换/解绑请走既有 `attach_pdf` 与 `provenance` 合并逻辑，不要直接改 `papers` 表；
- 新导入路径必须复用标题/DOI/arXiv 三重去重；
- 开放获取候选必须通过标题/DOI 校验，不匹配时保留候选等待用户确认。

## 提交 Pull Request

1. 从 `main` 切出分支，保持改动聚焦；
2. 附上变更说明、测试方式与影响范围（界面截图更佳）；
3. 通过 `pytest` 与 `npm run build`；
4. 确认没有提交密钥、数据或大文件；
5. 在 PR 描述中关联相关 Issue。

提交信息建议使用 Conventional Commits 风格（`feat:`、`fix:`、`docs:`、`refactor:`、`test:`、`chore:`），不强制。

## 文档

- 用户可见行为变化请同步更新 `README.md` 与 `docs/USAGE.md`；
- 架构、数据模型、外部依赖变化请更新 `docs/ARCHITECTURE.md`；
- 新增环境变量或配置字段请更新 `docs/CONFIGURATION.md`；
- 涉及数据外发、抓取边界或隐私的变更请更新 `docs/DATA_AND_PRIVACY.md` 与 `SECURITY.md`。

## 许可证

你提交的贡献将按 [AGPL-3.0-or-later](LICENSE) 授权。提交 PR 即表示你同意该条款，并确认你有权提交相关代码与内容。
