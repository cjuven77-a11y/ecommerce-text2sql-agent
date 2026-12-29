# 评测体系（Text-to-SQL Agent Evaluation）

对「企业电商数据分析 Agent」的 SQL 生成能力做离线评测，产出可量化的质量指标。

## 问题集

`eval/datasets/questions.json` 包含 60 条分层问题，5 类各 12 条：

| 类别 | 测什么 |
|---|---|
| `single_aggregation` | 单表聚合（COUNT/SUM/AVG/MAX/MIN） |
| `multi_table_join` | 多表关联（JOIN + 聚合） |
| `metric_definition` | 口径类（GMV/客单价/运费率，验证知识库公式） |
| `time_window` | 时间窗（按年/月/周归组、时间过滤） |
| `ambiguous` | 歧义问题（考察对模糊问法的默认理解） |

每条标注 `gold_sql`（金标准 SQL），评测时以 gold_sql 的执行结果为基准。

## 三种模式

### 1. validate（CI 门禁，无需数据/LLM）
校验问题集结构与 gold_sql 语法，保证评测体系不回归：

```bash
python eval/run_eval.py validate
```

### 2. dry-run（校验问题集可执行，需数据）
执行所有 gold_sql，验证每条都能执行且结果非空，产出基线：

```bash
python eval/run_eval.py dry-run --data-dir /path/to/olist
```

### 3. eval（完整评测，需数据 + LLM key）
加载数据 → 调 LLM 生成 SQL → 执行并对比 gold 结果，产出指标报告：

```bash
python eval/run_eval.py eval --data-dir /path/to/olist --limit 10
python eval/run_eval.py eval --data-dir /path/to/olist --baseline eval/baseline.json
```

## 指标说明

| 指标 | 含义 |
|---|---|
| `execution_success_rate` | 执行成功率（SQL 能执行不报错的比例） |
| `accuracy` | 结果正确率（执行成功的 SQL 中，结果与 gold 一致的比例） |
| `metric_consistency` | 口径一致率（口径类问题结果正确的比例） |
| `p50_latency_s` / `p95_latency_s` | 生成 SQL 的延迟分位数 |
| `avg_tokens` | 平均每次调用消耗的 token 数 |

## 数据准备

评测需要 Olist 巴西电商数据集（`olist_orders_dataset.csv`、`olist_order_items_dataset.csv`、`olist_products_dataset.csv`、`product_category_name_translation.csv`）。

在容器内运行（推荐，依赖已就绪）：

```bash
# 挂载数据目录到容器并跑评测
docker compose -f docker-compose.prod.yml run --rm --no-deps \
  -v /path/to/olist:/data backend \
  python eval/run_eval.py eval --data-dir /data --limit 10
```

## 基线

跑完整评测后，把结果保存为基线，后续对比回归：

```bash
python eval/run_eval.py eval --data-dir /data --output eval/baseline.json
# 之后每次评测用 --baseline 对比，指标低于基线即退出码 1
python eval/run_eval.py eval --data-dir /data --baseline eval/baseline.json
```
