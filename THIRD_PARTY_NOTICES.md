# 第三方软件与数据来源声明

PaperLens 本体以 **AGPL-3.0-or-later** 发布（见 [LICENSE](LICENSE)）。本文件汇总主要第三方依赖与服务，供分发与合规审查参考；**以各上游项目的许可证原文为准**，本文件不构成法律意见。

## 特别提示：PyMuPDF

后端依赖 **PyMuPDF**（Python 包名 `pymupdf`，导入名 `fitz`），其许可证为：

> Dual Licensed - GNU Affero General Public License 3.0 (AGPL-3.0) or Artifex Commercial License

这意味着：

- 如果你分发基于本项目的衍生作品，需遵守 **AGPL-3.0** 的源码开放义务；或
- 自行向 Artifex 购买商业许可，以获得其他分发条款。

上游：<https://pymupdf.readthedocs.io/> · <https://github.com/pymupdf/PyMuPDF> · <https://artifex.com/licensing/>

## 后端运行时依赖

| 组件 | 许可证 | 上游 |
| --- | --- | --- |
| FastAPI | MIT | <https://github.com/fastapi/fastapi> |
| Uvicorn | BSD-3-Clause | <https://github.com/encode/uvicorn> |
| Pydantic | MIT | <https://github.com/pydantic/pydantic> |
| python-multipart | Apache-2.0 | <https://github.com/Kludex/python-multipart> |
| HTTPX | BSD-3-Clause | <https://github.com/encode/httpx> |
| OpenAI Python SDK | Apache-2.0 | <https://github.com/openai/openai-python> |
| PyMuPDF | AGPL-3.0 / Artifex Commercial | <https://github.com/pymupdf/PyMuPDF> |

开发依赖：pytest（MIT）、pytest-asyncio（Apache-2.0）。Python 标准库按 PSF 许可证使用。

## 前端/构建依赖

| 组件 | 许可证 | 上游 |
| --- | --- | --- |
| React / React DOM | MIT | <https://github.com/facebook/react> |
| React Router | MIT | <https://github.com/remix-run/react-router> |
| Ant Design / @ant-design/icons | MIT | <https://github.com/ant-design/ant-design> |
| Milkdown（kit/crepe） | MIT | <https://github.com/Milkdown/milkdown> |
| CodeMirror（经 Crepe 引入） | MIT | <https://github.com/codemirror/dev> |
| KaTeX / rehype-katex | MIT | <https://github.com/KaTeX/KaTeX> |
| react-markdown | MIT | <https://github.com/remarkjs/react-markdown> |
| remark-gfm / remark-math | MIT | <https://github.com/remarkjs> |
| Vite / @vitejs/plugin-react | MIT | <https://github.com/vitejs/vite> |
| TypeScript | Apache-2.0 | <https://github.com/microsoft/TypeScript> |
| @types/react / @types/react-dom | MIT | <https://github.com/DefinitelyTyped/DefinitelyTyped> |

上述包还会引入各自的传递依赖（如 ProseMirror、rc-*、dayjs、rollup、esbuild 等），多数为 MIT；完整清单可在安装后通过 `npm ls` 或 `pip show` 查看。分发生成的前端构建产物时，建议随包保留相关许可证文本。

## 外部服务与 API

PaperLens 仅在用户显式操作时调用以下服务。它们不随本项目分发，使用须遵守各自条款与配额：

| 服务 | 用途 | 条款/说明 |
| --- | --- | --- |
| DeepSeek API | 意图解析、相关性重排、导读与问答生成 | 见服务商官网条款 |
| 阿里云百炼 / DashScope（Qwen-VL） | 图表校验、读图 | 见服务商官网条款 |
| 智谱开放平台（GLM） | 预留配置；当前代码未调用 | 见服务商官网条款 |
| OpenAlex | 文献检索与元数据补全 | <https://openalex.org/>；数据以 CC0 提供，API 有使用条款与配额 |
| Semantic Scholar API | 文献检索 | <https://www.semanticscholar.org/product/api>；有速率限制 |
| arXiv | 预印本检索与 PDF | <https://arxiv.org/>；遵守 arXiv 使用条款 |
| Unpaywall | 开放获取版本定位 | <https://unpaywall.org/>；需配置联系邮箱 |
| 会议官网程序页 | 公开论文标题抽取 | 仅抓取公开页面，遵守站点 robots 与访问限制；失败时降级 |

## 数据与内容

- 本仓库**不包含论文 PDF**。论文全文、图表与排版版权归原作者及出版方所有；请通过会议官网、出版社、arXiv 或机构订阅等合法渠道获取。
- `backend/seed/sample_survey.md` 仅包含少量公开论文的标题、作者、链接与简短转述，用于演示导入格式；`backend/seed/sigmod2026.json` 为人工整理的会议论文元数据。
- 导入的文献元数据、用户笔记与生成内容保存在用户本机；本项目不收集、不上传这些数据。
- 开放获取助手与文献发现遵循「只查询公开/开放接口、不绕过付费墙、不驱动无头浏览器、不后台批量抓取」的边界；详见 [docs/DATA_AND_PRIVACY.md](docs/DATA_AND_PRIVACY.md)。
- `backend/seed/ccf2026.json` 依据中国计算机学会（CCF）发布的《中国计算机学会推荐国际学术会议和期刊目录（2026年，第七版）》整理，仅摘录会议/期刊的简称、全称、领域与分级等事实信息，用于本地浏览与排序；目录版权归 CCF 所有，完整内容以 [CCF 官方发布](https://www.ccf.org.cn/Academic_Evaluation/By_category/) 为准，本项目不将其用于学术评价。生成脚本见 `scripts/build_ccf_catalog.py`；生成所需的目录 PDF 不随仓库分发。
