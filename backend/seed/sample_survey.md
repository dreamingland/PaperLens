# PaperLens 示例调研数据（Demo Survey）

> 这是随仓库分发的**精简示例**：只包含少量公开论文元数据，用于演示导入格式和首次运行体验。
> 完整调研文档不随仓库分发。运行 `python -m app.seed` 时如果没有找到默认调研文件，会自动回退到本文件。
>
> 使用自己的调研文档：
>
> ```powershell
> cd backend
> $env:PYTHONUTF8 = "1"
> python -m app.seed --survey "D:\path\to\your-survey.md"
> ```
>
> 解析器约定：
>
> - 会议标题：`## <序号>. <会议名> <年份>`（如 `## 1. OSDI 2026`）
> - 分节标题：`### x.1 核心论文`、`### x.2 边界/相关`、`### x.3 Demo`
> - 核心/Demo 用表格：至少包含「论文」列；可含「作者」「轨道/会话」「核心 agent 内容」「依据」「链接」
> - 边界可用表格或 `- **标题**：说明` 形式的列表
> - 推荐阅读标记按标题关键词识别（如 Agentix、Cortex、AIMS）

## 1. OSDI 2026

### 1.1 核心论文（1 篇）

| # | 论文 | 作者 | 轨道/会话 | 核心 agent 内容 | 依据 | 链接 |
| ---: | --- | --- | --- | --- | --- | --- |
| 1 | **Murakkab: Resource-Efficient Agentic Workflow Orchestration in Cloud Platforms** | Gohar Irfan Chaudhry, Esha Choukse, Haoran Qiu, et al. | Track 1 / Agentic AI and LLM Operations | 面向多模型、多工具 agentic workflow 的 serving/编排系统：声明式解耦工作流与执行配置，profile 指导的优化器与自适应运行时联合编排组件、映射模型/硬件并动态重配置以满足 SLO。 | 摘要 | [USENIX](https://www.usenix.org/conference/osdi26/presentation/chaudhry) |

### 1.2 边界/相关（1 篇）

- **RollArt: Disaggregated Multi-Task Agentic RL Training at Scale**：面向多任务 agentic RL 的解耦训练系统；agent 工作流是核心负载，但贡献在训练基础设施。

---

## 2. NSDI 2026

### 2.1 核心论文（2 篇）

| # | 论文 | 作者 | 轨道/会话 | 核心 agent 内容 | 依据 | 链接 |
| ---: | --- | --- | --- | --- | --- | --- |
| 1 | **Agentix: An Efficient Serving Engine for LLM Agents as General Programs** | Michael Luo, Xiaoxiang Shi, Colin Cai, et al. | 主会 / Virtualization Revisited | 将 agent 程序作为一等调度对象，利用程序内已完成的 LLM 调用预判并抢占后续请求，降低 agent 端到端时延。 | 摘要 | [USENIX](https://www.usenix.org/conference/nsdi26/presentation/luo) |
| 2 | **Cortex: Achieving Low-Latency, Cost-Efficient Remote Data Access For LLM via Semantic-Aware Knowledge Caching** | Chaoyi Ruan, Chao Bi, Kaiwen Zheng, et al. | 主会 / Hot Data, Cold Data | 面向 LLM agent 的跨区域语义知识缓存：拦截 agent 的 tool/MCP 调用并按语义复用结果，降低多步 think-act-observe 工作流的时延与成本。 | 摘要 | [USENIX](https://www.usenix.org/conference/nsdi26/presentation/ruan-cortex) |

### 2.2 边界/相关（2 篇）

- **DroidSpeak**、**SYMPHONY**：核心是 KV cache 共享/优化，agentic 只是动机或负载之一。

---

## 3. EuroSys 2026

### 3.1 核心论文（2 篇）

| # | 论文 | 作者 | 轨道/会话 | 核心 agent 内容 | 依据 | 链接 |
| ---: | --- | --- | --- | --- | --- | --- |
| 1 | **AIMS: Cost-Efficient LLM-Based Agent Deployment in Hybrid Cloud-Edge Environments** | Shiyi Liu, Haiying Shen, Shuai Che, et al. | Track A / On-Device & Federated Learning | 按 agent 的子任务/迭代粒度把请求路由到本地 SLM 或云端 LLM，在保持准确率的同时降低 agent 运行成本。 | 摘要 | [DOI](https://dl.acm.org/doi/10.1145/3767295.3803622) |
| 2 | **From Imperative to Declarative: Towards LLM-friendly OS Interfaces for Boosted Computer-Use Agents** | Yuan Wang, Mingyu Li, Haibo Chen | Track A / LLM Serving & Agents | 为 computer-use agent 设计声明式 OS 接口，分离 LLM 高层规划与底层 GUI 操作，提升任务成功率并减少交互步数。 | 摘要 | [DOI](https://dl.acm.org/doi/10.1145/3767295.3803576) |

### 3.2 边界/相关（2 篇）

- **Laminar**：异步 RL 后训练框架，核心是训练吞吐与参数同步，不以 agent 工作流为核心。
- **PRISM**：on-device semantic selection/reranker 加速，"agent memory" 只是应用场景之一。

---

> 说明：以上仅为格式示例，标题、作者与链接来自公开会议信息；摘要性质的内容为简短转述，不代表原作者表述。
