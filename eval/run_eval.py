"""Text-to-SQL Agent 离线评测脚本。

三种模式：
- validate  校验问题集结构与 gold_sql 语法（不需要数据、不需要 LLM，CI 用）
- dry-run   加载数据并执行所有 gold_sql，产出基线（不需要 LLM）
- eval      加载数据 + 调 LLM 生成 SQL + 对比 gold 结果，产出指标报告（需要 LLM key）

用法示例（在项目根目录、容器内运行）：
    python eval/run_eval.py validate
    python eval/run_eval.py dry-run --data-dir /data/olist
    python eval/run_eval.py eval --data-dir /data/olist --limit 10
    python eval/run_eval.py eval --data-dir /data/olist --baseline eval/baseline.json
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
import time
from decimal import Decimal
from pathlib import Path
from typing import Any

# 让 `import app` 可用（app 包在 src/ 下）
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

import duckdb  # noqa: E402
import sqlglot  # noqa: E402
from loguru import logger  # noqa: E402

from app.knowledge.matcher import KnowledgeMatcher  # noqa: E402
from app.tools.db import validate_read_only  # noqa: E402
from app.utils.prompts_utils import PromptStore  # noqa: E402

QUESTIONS_PATH = ROOT / "eval" / "datasets" / "questions.json"
KNOWLEDGE_DIR = ROOT / "knowledge_base"
PROMPTS_DIR = ROOT / "prompts"

CORE_TABLES = {
    "olist_orders_dataset": "olist_orders_dataset.csv",
    "olist_order_items_dataset": "olist_order_items_dataset.csv",
    "olist_products_dataset": "olist_products_dataset.csv",
    "product_category_name_translation": "product_category_name_translation.csv",
}


# ──────────────────────────────────────────────
# 数据加载
# ──────────────────────────────────────────────

def load_questions() -> list[dict[str, Any]]:
    return json.loads(QUESTIONS_PATH.read_text(encoding="utf-8"))


def _strip_bom(conn: duckdb.DuckDBPyConnection, table: str) -> None:
    """去掉列名里的 UTF-8 BOM（product_category_name_translation.csv 有）。"""
    cols = conn.execute(f'PRAGMA table_info("{table}")').fetchall()
    for c in cols:
        name = c[1]
        if name.startswith("\ufeff"):
            new = name.lstrip("\ufeff")
            conn.execute(
                f'ALTER TABLE "{table}" RENAME COLUMN "{name}" TO "{new}"'
            )


def load_olist(data_dir: str) -> duckdb.DuckDBPyConnection:
    conn = duckdb.connect(database=":memory:")
    for table, fname in CORE_TABLES.items():
        path = Path(data_dir) / fname
        if not path.exists():
            conn.close()
            raise FileNotFoundError(f"数据文件缺失: {path}")
        conn.execute(
            f'CREATE TABLE "{table}" AS SELECT * FROM read_csv_auto(?)',
            [str(path)],
        )
        _strip_bom(conn, table)
    return conn


def build_tables_xml(conn: duckdb.DuckDBPyConnection) -> str:
    """生成与上传接口一致格式的 tables_schema XML。"""
    import xml.etree.ElementTree as ET

    root = ET.Element("tables_schema")
    tables = conn.execute(
        "SELECT table_name FROM duckdb_tables() "
        "WHERE NOT starts_with(table_name, 'duckdb_')"
    ).fetchall()
    for (tname,) in tables:
        table_el = ET.SubElement(root, "table", {"name": tname})
        cols = conn.execute(f'PRAGMA table_info("{tname}")').fetchall()
        for c in cols:
            ET.SubElement(
                table_el, "column", {"name": c[1], "data_type": c[2]}
            )
    ET.indent(root, space="  ")
    return ET.tostring(root, encoding="unicode")


# ──────────────────────────────────────────────
# 结果比较
# ──────────────────────────────────────────────

def _norm(v: Any) -> tuple:
    if v is None:
        return ("none",)
    if isinstance(v, bool):
        return ("bool", str(v))
    if isinstance(v, (int, float, Decimal)):
        return ("num", round(float(v), 6))
    return ("str", str(v))


def results_equal(
    gold_rows: list[tuple], agent_rows: list[tuple]
) -> bool:
    if len(gold_rows) != len(agent_rows):
        return False
    g = sorted(tuple(_norm(x) for x in r) for r in gold_rows)
    a = sorted(tuple(_norm(x) for x in r) for r in agent_rows)
    return g == a


def execute(conn: duckdb.DuckDBPyConnection, sql: str):
    """执行 SQL，返回 (ok, columns, rows, error)。"""
    try:
        cur = conn.execute(sql)
        columns = [d[0] for d in cur.description] if cur.description else []
        rows = cur.fetchall()
        return True, columns, rows, None
    except Exception as exc:  # noqa: BLE001
        return False, [], [], str(exc)


# ──────────────────────────────────────────────
# SQL 生成（LLM）
# ──────────────────────────────────────────────

def render_system(tables_xml: str, business_rules: str) -> str:
    store = PromptStore(prompts_dir=str(PROMPTS_DIR))
    return store.get_prompt("system.jinja2").render(
        tables=tables_xml, mode="generate", business_rules=business_rules
    )


def extract_sql(text: str) -> str:
    text = (text or "").strip()
    m = re.search(r"```(?:sql)?\s*(.*?)```", text, re.DOTALL | re.IGNORECASE)
    if m:
        text = m.group(1).strip()
    # 去掉末尾分号
    text = text.rstrip(";").strip()
    return text


def is_clarification(text: str) -> bool:
    """判断 LLM 输出是否为「反问澄清」而非 SQL。"""
    t = (text or "").strip()
    if not t:
        return False
    has_question = "？" in t or "?" in t or "想确认" in t or "请问" in t
    is_sql = "select" in t.lower() or "with" in t.lower()
    return has_question and not is_sql


async def generate_sql(
    client,
    model: str,
    system: str,
    question: str,
    allow_clarify: bool = False,
) -> tuple[str, int, float]:
    if allow_clarify:
        prompt = (
            f"{question}\n\n"
            "如果这个问题缺少关键信息（时间范围、衡量口径、排名标准）"
            "导致无法确定，请先提出一个简短的澄清问题；"
            "否则请只输出一条 SQL 查询语句本身，不要任何解释。"
        )
    else:
        prompt = (
            f"{question}\n\n"
            "请只输出一条 SQL 查询语句本身，不要任何解释、不要 markdown 代码块标记。"
        )
    start = time.time()
    resp = await client.chat.completions.create(
        model=model,
        messages=[
            {"role": "system", "content": system},
            {"role": "user", "content": prompt},
        ],
        temperature=0,
        max_tokens=512,
    )
    elapsed = time.time() - start
    text = resp.choices[0].message.content or ""
    total_tokens = (
        resp.usage.total_tokens if resp.usage else 0
    )
    return text, total_tokens, elapsed


# ──────────────────────────────────────────────
# 三种模式
# ──────────────────────────────────────────────

def validate_questions(questions: list[dict[str, Any]]) -> int:
    """校验问题集结构 + gold_sql 语法。返回错误数。"""
    errors = 0
    if len(questions) != 60:
        logger.error(f"问题集应有 60 条，实际 {len(questions)} 条")
        errors += 1

    from collections import Counter
    counter = Counter(q.get("category") for q in questions)
    for cat in [
        "single_aggregation",
        "multi_table_join",
        "metric_definition",
        "time_window",
        "ambiguous",
    ]:
        if counter.get(cat) != 12:
            logger.error(f"类别 {cat} 应有 12 条，实际 {counter.get(cat, 0)} 条")
            errors += 1

    ids = set()
    for q in questions:
        qid = q.get("id", "")
        if qid in ids:
            logger.error(f"问题 id 重复: {qid}")
            errors += 1
        ids.add(qid)
        if not q.get("question"):
            logger.error(f"[{qid}] 缺少 question")
            errors += 1
        if not q.get("gold_sql"):
            logger.error(f"[{qid}] 缺少 gold_sql")
            errors += 1
        elif not validate_read_only(q["gold_sql"]):
            logger.error(f"[{qid}] gold_sql 未通过只读校验: {q['gold_sql']}")
            errors += 1

    if errors == 0:
        logger.info("问题集校验通过：60 条，5 类各 12 条，gold_sql 全部合法")
    return errors


def run_dry_run(data_dir: str, limit: int | None) -> dict[str, Any]:
    """执行所有 gold_sql，产出基线。"""
    questions = load_questions()
    if limit:
        questions = questions[:limit]

    conn = load_olist(data_dir)
    try:
        results = []
        failed = []
        for q in questions:
            ok, cols, rows, err = execute(conn, q["gold_sql"])
            non_empty = ok and len(rows) > 0
            if not ok or not non_empty:
                failed.append(q["id"])
            results.append(
                {
                    "id": q["id"],
                    "category": q["category"],
                    "executable": ok,
                    "non_empty": non_empty,
                    "row_count": len(rows) if ok else 0,
                }
            )
    finally:
        conn.close()

    total = len(questions)
    executable = sum(1 for r in results if r["executable"])
    non_empty = sum(1 for r in results if r["non_empty"])
    summary = {
        "total": total,
        "executable": executable,
        "non_empty": non_empty,
        "executable_rate": round(executable / total, 4) if total else 0,
        "failed_ids": failed,
    }
    logger.info(
        f"dry-run: {executable}/{total} 可执行，{non_empty}/{total} 结果非空"
    )
    if failed:
        logger.warning(f"失败的问题: {failed}")
    return summary


async def run_eval(
    data_dir: str,
    model: str,
    limit: int | None,
    base_url: str,
    api_key: str,
) -> dict[str, Any]:
    from openai import AsyncOpenAI

    questions = load_questions()
    if limit:
        questions = questions[:limit]

    conn = load_olist(data_dir)
    tables_xml = build_tables_xml(conn)
    matcher = KnowledgeMatcher(KNOWLEDGE_DIR)
    business_rules = matcher.build_business_rules(tables_xml)
    system = render_system(tables_xml, business_rules)

    client = AsyncOpenAI(api_key=api_key, base_url=base_url)

    per_question: list[dict[str, Any]] = []
    latencies: list[float] = []
    total_tokens = 0

    try:
        for q in questions:
            # 先执行 gold_sql 拿基准
            g_ok, g_cols, g_rows, _ = execute(conn, q["gold_sql"])
            if not g_ok:
                per_question.append(
                    {
                        "id": q["id"],
                        "category": q["category"],
                        "status": "gold_error",
                    }
                )
                continue

            # 调 LLM 生成 SQL（歧义类允许反问澄清）
            allow_clarify = q["category"] == "ambiguous"
            try:
                text, tokens, elapsed = await generate_sql(
                    client, model, system, q["question"], allow_clarify
                )
            except Exception as exc:  # noqa: BLE001
                per_question.append(
                    {
                        "id": q["id"],
                        "category": q["category"],
                        "status": "llm_error",
                        "error": str(exc),
                    }
                )
                continue

            total_tokens += tokens
            latencies.append(elapsed)

            # 反问澄清：歧义问题时 LLM 反问而非生成 SQL，属正确处理
            if is_clarification(text):
                per_question.append(
                    {
                        "id": q["id"],
                        "category": q["category"],
                        "status": "clarified",
                        "response": text.strip()[:200],
                    }
                )
                continue

            sql = extract_sql(text)

            # 只读校验
            if not validate_read_only(sql):
                per_question.append(
                    {
                        "id": q["id"],
                        "category": q["category"],
                        "status": "rejected",
                        "generated_sql": sql,
                    }
                )
                continue

            # 执行 agent SQL（带自修复：失败回灌错误重试，限 2 次）
            a_ok, a_cols, a_rows, a_err = execute(conn, sql)
            retries = 0
            while not a_ok and retries < 2:
                retry_q = (
                    f"下面这条 SQL 执行报错：\n{sql}\n"
                    f"错误信息：{a_err}\n"
                    f"请修复这条 SQL 并只输出修正后的 SQL 语句。"
                )
                try:
                    text2, tok2, el2 = await generate_sql(
                        client, model, system, retry_q
                    )
                except Exception:  # noqa: BLE001
                    break
                total_tokens += tok2
                latencies.append(el2)
                sql2 = extract_sql(text2)
                if not validate_read_only(sql2):
                    break
                sql = sql2
                a_ok, a_cols, a_rows, a_err = execute(conn, sql)
                retries += 1

            if not a_ok:
                per_question.append(
                    {
                        "id": q["id"],
                        "category": q["category"],
                        "status": "exec_error",
                        "generated_sql": sql,
                        "error": a_err,
                        "retries": retries,
                    }
                )
                continue

            correct = results_equal(g_rows, a_rows)
            per_question.append(
                {
                    "id": q["id"],
                    "category": q["category"],
                    "status": "correct" if correct else "wrong",
                    "generated_sql": sql,
                    "retries": retries,
                }
            )
    finally:
        conn.close()
        await client.close()

    # 汇总指标
    total = len(per_question)
    executed = sum(
        1
        for r in per_question
        if r["status"] in ("correct", "wrong")
    )
    correct = sum(1 for r in per_question if r["status"] == "correct")
    metric_questions = [
        r for r in per_question if r["category"] == "metric_definition"
    ]
    metric_correct = sum(
        1 for r in metric_questions if r["status"] == "correct"
    )
    # 自修复统计：重试过（retries>0）的问题数，及其最终正确数
    repaired = [
        r for r in per_question if r.get("retries", 0) > 0
    ]
    repaired_correct = sum(
        1 for r in repaired if r["status"] == "correct"
    )
    # 反问澄清统计：歧义类问题中反问的比例
    clarified = [
        r for r in per_question if r["status"] == "clarified"
    ]
    amb_questions = [
        r for r in per_question if r["category"] == "ambiguous"
    ]
    clarified_amb = [
        r for r in clarified if r["category"] == "ambiguous"
    ]

    latencies.sort()
    def pct(p: float) -> float:
        if not latencies:
            return 0.0
        idx = min(len(latencies) - 1, int(p * len(latencies)))
        return round(latencies[idx], 3)

    metrics = {
        "total": total,
        "execution_success_rate": round(executed / total, 4) if total else 0,
        "accuracy": round(correct / executed, 4) if executed else 0,
        "metric_consistency": (
            round(metric_correct / len(metric_questions), 4)
            if metric_questions
            else 0
        ),
        "p50_latency_s": pct(0.50),
        "p95_latency_s": pct(0.95),
        "avg_tokens": round(total_tokens / total, 1) if total else 0,
        "self_repair_count": len(repaired),
        "self_repair_success": repaired_correct,
        "clarification_count": len(clarified),
        "clarification_rate": (
            round(len(clarified_amb) / len(amb_questions), 4)
            if amb_questions
            else 0
        ),
    }
    return {"metrics": metrics, "details": per_question}


# ──────────────────────────────────────────────
# main
# ──────────────────────────────────────────────

def main() -> int:
    parser = argparse.ArgumentParser(description="Text-to-SQL 评测")
    sub = parser.add_subparsers(dest="mode", required=True)

    sub.add_parser("validate", help="校验问题集（无需数据/LLM）")

    p_dry = sub.add_parser("dry-run", help="执行 gold_sql 产出基线（需数据）")
    p_dry.add_argument("--data-dir", required=True)
    p_dry.add_argument("--limit", type=int, default=None)

    p_eval = sub.add_parser("eval", help="完整评测（需数据+LLM）")
    p_eval.add_argument("--data-dir", required=True)
    p_eval.add_argument("--limit", type=int, default=None)
    p_eval.add_argument("--model", default=None)
    p_eval.add_argument("--baseline", default=None)
    p_eval.add_argument("--output", default=None)

    args = parser.parse_args()

    if args.mode == "validate":
        errors = validate_questions(load_questions())
        return 1 if errors else 0

    if args.mode == "dry-run":
        summary = run_dry_run(args.data_dir, args.limit)
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0 if summary["failed_ids"] == [] else 1

    if args.mode == "eval":
        import os

        api_key = os.getenv("OPENAI_API_KEY", "")
        base_url = os.getenv("OPENAI_BASE_URL", "https://api.deepseek.com/v1")
        model = args.model or os.getenv("OPENAI_MODEL", "deepseek-chat")
        if not api_key:
            logger.error("缺少 OPENAI_API_KEY 环境变量")
            return 1

        result = asyncio.run(
            run_eval(args.data_dir, model, args.limit, base_url, api_key)
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))

        if args.output:
            Path(args.output).write_text(
                json.dumps(result, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )

        # 基线对比
        if args.baseline:
            base = json.loads(Path(args.baseline).read_text(encoding="utf-8"))
            base_metrics = base.get("metrics", base)
            regressions = []
            for key in [
                "execution_success_rate",
                "accuracy",
                "metric_consistency",
            ]:
                if key in base_metrics and result["metrics"][key] < base_metrics[key]:
                    regressions.append(
                        f"{key}: {result['metrics'][key]} < 基线 {base_metrics[key]}"
                    )
            if regressions:
                logger.error("指标回归:\n" + "\n".join(regressions))
                return 1
            logger.info("所有指标均不低于基线，通过")
        return 0

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
