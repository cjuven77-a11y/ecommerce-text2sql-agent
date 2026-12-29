# 企业电商数据分析 Agent / E-Commerce Data Analytics Agent

[English](#english) | [中文](#中文)

---

## 中文

面向企业电商场景的 **Text-to-SQL 数据分析 Agent**：业务人员用自然语言向数据提问，系统生成只读 SQL、在真实数据库执行，并流式返回分析结论与可视化图表。

### 核心特性

- 🔁 **Agent 编排**：基于 LangGraph 的 LLM⇄Tool 循环状态机，PostgreSQL checkpointer 实现会话持久化与中断恢复，主备模型自动降级
- 🗣️ **Text-to-SQL**：Schema 内省序列化为 XML 注入 Jinja2 System Prompt，LLM Function Calling 生成 SQL，流式解析 tool_calls 增量分片
- 🛡️ **SQL 安全**：sqlglot AST 白名单校验，仅放行 SELECT；Prompt 软约束 + 代码硬约束双层防御
- ✅ **人工审批（HITL）**：never/final/always 三级策略，SQL 强制附执行理由，`interrupt/resume` 支持人工修改后二次校验恢复执行
- 📊 **图表可视化**：chart_generator 工具——LLM 只传意图、工具重执行 SQL 取真实数据生成声明式 spec，前端 ECharts 渲染，杜绝数据转手幻觉
- 📚 **分层知识库（RAG）**：全局方言层 + 数据集 Schema 指纹绑定，指标口径确定性注入、跨业务零泄漏；50 题金标准评测集 A/B 验证
- 📥 **企业数据接入**：Excel 多 sheet 独立建表、CSV/TSV/JSON/Parquet、GBK/GB18030/UTF-8 编码自动归一；MySQL / PostgreSQL 外部库直连（Fernet 加密凭证）
- ⚡ **流式输出**：SSE 事件流驱动打字机效果、工具状态与图表实时渲染

### 技术栈

`LangGraph` `FastAPI` `DuckDB` `PostgreSQL` `AsyncOpenAI (兼容接口)` `sqlglot` `pydantic v2` `Next.js` `React` `ECharts`

### 架构

```
用户提问 → FastAPI(/stream SSE)
  → LangGraph: LLM节点(渲染Prompt+Function Calling) ⇄ Tool节点
       ├─ query_executor:  sqlglot只读校验 → HITL审批 → DuckDB/外部库执行
       └─ chart_generator: 重执行SQL → 列校验 → chart_spec → 前端渲染
  → 知识库: Schema指纹匹配 → 业务口径注入Prompt
```

### 快速开始

```bash
# 1. 后端（要求 Python 3.12+，PostgreSQL 已就绪）
uv sync
cp .env.example .env        # 填入数据库、LLM API Key 等配置
uv run python server.py     # 默认 http://localhost:8000

# 2. 前端
cd frontend
npm install
npm run dev                 # 默认 http://localhost:3000
```

### 项目结构

```
├── server.py               # FastAPI 入口
├── src/app/
│   ├── api/                # 路由 / 依赖注入 / 限流 / lifespan
│   ├── graphs/chat/        # LangGraph 图、LLM/Tool 节点、状态
│   ├── tools/              # ToolHandler、query_executor、chart_generator
│   ├── connectors/         # MySQL/Postgres/DuckDB 连接器与 ConnectionService
│   ├── knowledge/          # 知识库 Schema 指纹匹配器
│   └── config/             # pydantic-settings
├── prompts/                # Jinja2 模板
├── queries/                # SQL DDL 外置
└── frontend/               # Next.js 应用（对话、审批、图表、历史）
```

### 致谢

本项目基于开源项目 [shreyabaid007/text-to-sql-agent](https://github.com/shreyabaid007/text-to-sql-agent) 二次开发，保留了原始 LICENSE；在其基础上重新设计了工具体系、HITL 审批、知识库匹配、图表生成与企业数据接入等能力。

---

## English

A **Text-to-SQL data analytics agent** for business operations: ask questions in natural language, the system generates read-only SQL, executes it against real databases, and streams back analysis with interactive charts.

### Key Features

- 🔁 **Agent orchestration**: LangGraph LLM⇄Tool loop with PostgreSQL checkpointer for durable threads, interrupt/resume, and primary/secondary model fallback
- 🗣️ **Text-to-SQL**: schema introspection serialized as XML into a Jinja2 system prompt; function calling with streaming tool-call reassembly
- 🛡️ **SQL safety**: sqlglot AST whitelist (SELECT-only) — soft prompt constraints backed by hard code-level enforcement
- ✅ **Human-in-the-loop**: never/final/always approval policies; every SQL must carry a model-written rationale; human-edited queries are re-validated
- 📊 **Visualization**: `chart_generator` tool — the LLM passes intent only, the tool re-executes SQL against real data and emits a declarative spec rendered by ECharts (zero data-transcription hallucination)
- 📚 **Layered knowledge base (RAG)**: global dialect rules + per-dataset L1 metric definitions bound by schema fingerprint matching; validated with a 50-question gold-standard A/B evaluation
- 📥 **Enterprise data ingestion**: multi-sheet Excel, CSV/TSV/JSON/Parquet, automatic GBK/GB18030/UTF-8 normalization; direct MySQL/PostgreSQL connections with Fernet-encrypted credentials
- ⚡ **Streaming**: SSE event stream drives typewriter text, tool status, and live chart rendering

### Tech Stack

`LangGraph` `FastAPI` `DuckDB` `PostgreSQL` `AsyncOpenAI-compatible` `sqlglot` `pydantic v2` `Next.js` `React` `ECharts`

### Quick Start

```bash
uv sync
cp .env.example .env        # configure DB & LLM keys
uv run python server.py     # backend at :8000
cd frontend && npm install && npm run dev   # UI at :3000
```

### Credits

Derived from the open-source [shreyabaid007/text-to-sql-agent](https://github.com/shreyabaid007/text-to-sql-agent) (original LICENSE retained), with a redesigned tool layer, HITL approval, fingerprint-bound knowledge base, chart generation, and enterprise ingestion.
