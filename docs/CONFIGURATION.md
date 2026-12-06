# 配置说明

PaperLens 的配置分两类：**模型配置**（本地 JSON 文件）与**环境变量**（路径、联系邮箱、可选 API key）。

## 1. 模型配置

### 1.1 创建

```powershell
cd paperlens
Copy-Item config\api_models.example.json config\api_models.json
# Linux/macOS: cp config/api_models.example.json config/api_models.json
```

`config/api_models.json` 含真实密钥，已被 `.gitignore` 忽略。**不要提交、不要打包、不要粘贴到公开 Issue**。

### 1.2 结构

```json
{
  "models": {
    "deepseek": {
      "display_name": "DeepSeek",
      "api_key": "<your-key>",
      "api_base": "https://api.deepseek.com/v1",
      "model": "deepseek-v4-pro",
      "vision": false,
      "max_tokens": 16384,
      "provider": "deepseek"
    },
    "qwen": {
      "display_name": "Qwen",
      "api_key": "<your-key>",
      "api_base": "https://dashscope.aliyuncs.com/compatible-mode/v1",
      "model": "qwen3.7-plus",
      "vision": true,
      "max_tokens": 65536,
      "provider": "alibaba",
      "extra_params": { "enable_thinking": false }
    }
  }
}
```

| 字段 | 说明 |
| --- | --- |
| `display_name` | 前端/健康检查展示名 |
| `api_key` | 服务商密钥；只在后端读取 |
| `api_base` | OpenAI 兼容的 API 基址 |
| `model` | 模型 ID |
| `vision` | 是否支持图片输入 |
| `max_tokens` | 单次输出上限 |
| `provider` | 提供方标识（信息字段，当前不参与路由） |
| `extra_params` | 透传给请求的额外参数（如关闭 thinking） |

> **Provider 选择是固定的**：当前代码使用 `backend/app/llm/client.py` 中的 `TEXT_PROVIDER = "deepseek"` 与 `VISION_PROVIDER = "qwen"`，不会读取配置里的 `routing` 字段，也没有自动 fallback。模型键名必须是 `deepseek` 与 `qwen`；如需增加/替换提供方或实现兜底，需要修改代码。配置文件中保留其他 provider（如智谱 GLM）不会生效。

### 1.3 能力与模型依赖

| 功能 | 是否需要模型 | 说明 |
| --- | --- | --- |
| 文献库浏览/搜索/筛选 | 否 | 纯 SQLite |
| PDF 导入、挂载、预览 | 否 | PyMuPDF 本地处理 |
| 阅读笔记（编辑/图片/历史/导入导出） | 否 | 本地文件 + SQLite |
| 开放获取 PDF 获取 | 否 | 只调用公开 OA 接口 |
| 导读生成 | 是 | 文本模型 + 视觉模型（图表校验/读图） |
| 论文问答 | 是 | 文本模型 |
| 文献发现 | 是 | 文本模型（意图解析 + 重排） |

未配置模型时，前五项功能不受影响；`/api/health` 会显示 `models.configured=false`。

### 1.4 成本与调用记录

- 每次 LLM 调用都会写入 `llm_calls`（provider、model、purpose、tokens、延迟、状态）；
- 单篇导读通常产生数万输入 token 与数千输出 token，取决于论文长度与图表数量；
- 已抽取的图会复用，重新生成导读主要重跑文本模型；
- 不要无意义地重复触发生成任务。

## 2. 环境变量

| 变量 | 默认值 | 作用 |
| --- | --- | --- |
| `PAPERLENS_DATA_DIR` | `paperlens/data` | SQLite、PDF、图表、笔记图片、缓存、备份的根目录 |
| `PAPERLENS_SURVEY` | `paperlens/../2026年六大会议LLM-Agent论文调研.md`（克隆环境通常不存在） | seed 使用的调研 Markdown；默认路径缺失时自动回退到 `backend/seed/sample_survey.md`；显式设置却不存在则报错 |
| `PAPERLENS_SIGMOD_DIR` | `paperlens/../SIGMOD2026` | seed 复制 SIGMOD PDF 的源目录；缺失时只导入元数据并给出警告 |
| `PAPERLENS_MODEL_CONFIG` | `paperlens/config/api_models.json` | 模型配置文件路径 |
| `PYTHONUTF8` | 空 | Windows 中文路径/输出建议设为 `1`（非应用配置） |

发现源 API key 与联系邮箱不使用环境变量：复制 `config/api_keys.example.json` 为 `config/api_keys.json`（已 gitignore），按平台填入：

```json
{
  "openalex": "你的 OpenAlex key",
  "semantic_scholar": "",
  "contact_email": "you@example.com"
}
```

缺文件、缺条目或空串一律以匿名方式访问该平台。`contact_email` 用于 polite pool（OpenAlex/Crossref 附 `mailto`，请求更稳），也是 Unpaywall 的必填项——未配置时跳过 Unpaywall。OpenAlex 建议配置 key：匿名请求与同 IP 共享每日小额预算，免费 key 独享更大额度（https://openalex.org/users/me ）。

### 2.1 PowerShell 示例

```powershell
$env:PYTHONUTF8 = "1"
$env:PAPERLENS_DATA_DIR = "D:\paperlens-data"
$env:PAPERLENS_SURVEY = "D:\research\survey.md"
$env:PAPERLENS_SIGMOD_DIR = "D:\papers\sigmod2026"
```

### 2.2 Bash 示例

```bash
export PYTHONUTF8=1
export PAPERLENS_DATA_DIR="$HOME/paperlens-data"
```

环境变量只影响当前进程；如需持久化，请写入 shell 配置或系统环境变量。

## 3. 数据目录

默认结构：

```
data/
├─ paperlens.db          # SQLite 主库
├─ papers/<paper_id>/source.pdf
├─ figures/<paper_id>/*.png
├─ note_assets/<paper_id>/*
├─ cache/paper_content/  # 按 PDF SHA 缓存的分页文本
├─ tmp/                  # PDF 导入临时文件（24h 清理）
├─ exports/
└─ backups/
```

- 备份：停止服务后复制整个 `data/` 目录即可；
- 重置：删除 `data/paperlens.db` 与 `data/papers/` 后重新 seed（会丢失已挂载 PDF 的索引、导读与笔记；原始 PDF 请自行保留）；
- 测试：`backend/tests/conftest.py` 自动使用临时目录，不会污染真实数据。

## 4. 外部 API 配额与降级

| 服务 | 配置 | 失败表现 |
| --- | --- | --- |
| OpenAlex | 可选 `config/api_keys.json` 的 `openalex` | 匿名池有每日预算；耗尽时检索减少或失败 |
| Semantic Scholar | 可选 `config/api_keys.json` 的 `semantic_scholar` | 无 key 走匿名共享池（限流频繁，常整体失败）；keyed 429 自动重试一次后降级 |
| Unpaywall | 必须 `config/api_keys.json` 的 `contact_email` | 未配置时跳过 |
| arXiv | 无 | 限速时任务记录失败，不影响其他源 |
| ACM DL / OpenReview | 无 | 机器请求常 403，回落到手动链接 |
| DeepSeek / DashScope（Qwen） | `config/api_models.json` | 鉴权失败/额度不足时任务报错，可从 `llm_calls` 与任务错误中排查 |

## 5. 常见问题

- **`/api/health` 显示 `configured: false`**：`config/api_models.json` 不存在或格式错误；先复制示例文件。
- **导读生成失败、问答不可用**：确认文本模型可用；导读还需要视觉模型。
- **配置了智谱/GLM 但没有被调用**：当前版本固定使用 DeepSeek（文本）与 Qwen（视觉），GLM 配置只是预留；需要修改代码才能启用。
- **开放获取找不到 PDF**：多为目标站点 403 或无开放版本；使用返回的手动搜索链接。
- **文献发现候选只有标题**：会议官网候选补全达到 12 次上限，或 OpenAlex 未匹配到相似标题；可收窄查询或配置 OpenAlex key。
- **中文乱码/路径问题（Windows）**：设置 `$env:PYTHONUTF8 = "1"`，并使用 UTF-8 终端。
