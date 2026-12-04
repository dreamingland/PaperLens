# Changelog

本项目遵循 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/) 与语义化版本。

## [Unreleased]

### Added

- **文献发现 · 参考文献模式**：查询中明确要求筛选某篇本地论文的引用文献时，自动定位该论文，优先读取 OpenAlex `referenced_works` 引文图谱；OpenAlex 不可用时解析本地 PDF 的 References 段，由 DeepSeek 结构化并逐条回查原文防止臆造。候选复用现有 LLM 主题重排与批量导入，`provenance_json.discovery` 记录 `reference_of`。
- **文献库 · CCF 领域导航**：左侧按 CCF 2026 推荐目录的 10 个研究领域分组（未收录的会议/期刊进入「其他」），不再逐条罗列会议；年份筛选（近一年/近三年/全部）、CCF 等级（A/B/C/其他）、PDF 状态与搜索可组合；卡片与详情展示分级。内置 `backend/seed/ccf2026.json`（681 条，仅名称/领域/分级），启动时自动迁移 `venues.field/ccf_rank` 并回填旧库。

### Planned

- 导读/笔记联动：图表卡片「插入笔记」、页码跳转
- 导读版本切换 UI、图表人工取舍
- 批量开放 PDF 获取、检索结果缓存
- 成本看板、备份与资产 GC
- 更稳的问答检索（嵌入/混合检索）

## [0.1.0] - 2026-12-04

首个开源版本。仅包含源码、文档与示例元数据；不附带论文 PDF、用户数据或完整调研库。

### Added

- **文献库**：会议浏览、标题/作者/简介/笔记正文搜索、筛选、排序、阅读状态与优先级。
- **PDF 导入与挂载**：上传后抽取标题并推荐候选；低相似度二次确认；替换备份、解绑与浏览器预览。
- **开放获取 PDF 获取**：显式触发后依次查询 arXiv → OpenAlex → Semantic Scholar → Unpaywall；下载校验、标题/DOI 匹配、来源与 license 记录；失败回落手动链接。
- **文献发现**：自然语言意图解析；OpenAlex、会议官网、Semantic Scholar、arXiv 多源检索；合并去重；LLM 逐篇打分与中文理由；候选勾选批量导入；标题/DOI/arXiv 三重去重与在库标记。
- **LLM 导读**：PyMuPDF 解析、关键图表定位与裁剪、Qwen-VL 校验与读图、DeepSeek 生成带页码的中文 Markdown；后台任务 + SSE 进度；版本记录与 token 账本。
- **论文问答**：基于论文分页上下文、导读与图表说明的流式回答，保留 `[p. N]` 引用；历史按论文保存。
- **阅读笔记**：Milkdown Crepe 编辑器、Markdown 存储、粘贴图片上传、防抖自动保存、`updated_at` 乐观锁、历史快照、导入/导出、独立笔记窗口。
- **示例 seed**：`backend/seed/sample_survey.md`（10 条公开元数据）与 SIGMOD 2026 元数据（8 条，无 PDF）；缺失默认调研文档时自动回退到示例。
- **文档**：README、架构、配置、数据与隐私、使用指南、贡献指南、安全策略、第三方许可证声明。

### Security

- API key 仅存于本地 `config/api_models.json`，接口与日志不回显；
- 开放获取与会议官网抓取具备 SSRF 防护、大小限制与重定向上限；
- 默认仅绑定 `127.0.0.1`，无遥测、无后台自动抓取。

### Known limitations

- 本地单用户，无鉴权与多用户；
- 图表裁剪为启发式，异常版式可能错裁；
- Semantic Scholar 匿名限流、OpenAlex 匿名预算、ACM DL/OpenReview 403 等情况会降级；
- 会议官网候选元数据补全每次任务最多 12 次查询；
- 笔记/图表资产暂无 GC。
