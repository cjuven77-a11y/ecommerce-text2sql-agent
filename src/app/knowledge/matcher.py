"""知识库数据集匹配器。

职责（当前未接入 Agent，仅作为独立模块提供）：
1. 从 tables_schema_xml 提取列名全集（表名随机前缀，不参与匹配）
2. 与各数据集 manifest.yaml 的 schema 指纹比对，判定数据源归属
3. 提供 global / L1 的 prompt 文本加载，供后续接入 system prompt 使用

设计原则：
- 任何异常（XML 解析失败、yaml 缺失）只降级不抛错——
  最坏结果是"不注入业务知识"，绝不阻断对话链路
"""

import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml  # type: ignore[import-untyped]
from loguru import logger

OPTIONAL_WEIGHT = 0.1  # optional_columns 命中作为并列打分的权重


@dataclass(slots=True)
class DatasetManifest:
    key: str
    display_name: str
    required_columns: list[str]
    optional_columns: list[str]
    min_coverage: float
    l1_metric_files: list[str]
    l2_faq_files: list[str]
    dir: Path
    raw: dict[str, Any] = field(default_factory=dict, repr=False)


@dataclass(slots=True)
class DatasetMatch:
    manifest: DatasetManifest
    coverage: float  # required_columns 命中率 [0,1]


class KnowledgeMatcher:
    def __init__(self, knowledge_dir: Path | str) -> None:
        self._root = Path(knowledge_dir)
        self._manifests: list[DatasetManifest] = self._load_manifests()
        self._global_text: str = self._read_text(
            self._root / "global" / "sql_dialect.yaml"
        )
        self._l1_cache: dict[str, str] = {}
        logger.info(
            "KnowledgeMatcher ready: {} dataset(s) from {}",
            len(self._manifests),
            self._root,
        )

    # ── 加载 ────────────────────────────────────────────

    @staticmethod
    def _read_text(path: Path) -> str:
        try:
            return path.read_text(encoding="utf-8")
        except OSError:
            logger.warning("Knowledge file missing: {}", path)
            return ""

    def _load_manifests(self) -> list[DatasetManifest]:
        manifests: list[DatasetManifest] = []
        datasets_dir = self._root / "datasets"
        if not datasets_dir.is_dir():
            logger.warning(
                "Knowledge datasets dir missing: {}", datasets_dir
            )
            return manifests

        for sub in sorted(datasets_dir.iterdir()):
            manifest_path = sub / "manifest.yaml"
            if not sub.is_dir() or not manifest_path.is_file():
                continue
            try:
                data = yaml.safe_load(
                    manifest_path.read_text(encoding="utf-8")
                )
                signature = data.get("schema_signature", {})
                manifests.append(
                    DatasetManifest(
                        key=data["dataset_key"],
                        display_name=data.get(
                            "display_name", data["dataset_key"]
                        ),
                        required_columns=list(
                            signature.get("required_columns", [])
                        ),
                        optional_columns=list(
                            signature.get("optional_columns", [])
                        ),
                        min_coverage=float(
                            signature.get("min_coverage", 0.8)
                        ),
                        l1_metric_files=list(
                            data.get("l1_metrics", [])
                        ),
                        l2_faq_files=list(data.get("l2_faq", [])),
                        dir=sub,
                        raw=data,
                    )
                )
            except Exception as exc:  # noqa: BLE001
                logger.exception(
                    "Skip broken manifest {}: {}",
                    manifest_path,
                    exc,
                )
        return manifests

    # ── 解析 ────────────────────────────────────────────

    @staticmethod
    def extract_columns(tables_schema_xml: str) -> set[str]:
        """从 <tables_schema><table><column name=.../> 提取列名全集。"""
        try:
            root = ET.fromstring(tables_schema_xml)
        except ET.ParseError:
            logger.warning("Failed to parse tables_schema_xml")
            return set()
        return {
            col.get("name", "")
            for col in root.iter("column")
            if col.get("name")
        }

    # ── 匹配 ────────────────────────────────────────────

    def match(
        self, tables_schema_xml: str | None
    ) -> DatasetMatch | None:
        """返回最匹配的数据集；无/空/解析失败/未达阈值 → None。"""
        if not tables_schema_xml or not self._manifests:
            return None

        columns = self.extract_columns(tables_schema_xml)
        if not columns:
            return None

        best: DatasetMatch | None = None
        best_score = -1.0
        for m in self._manifests:
            required = m.required_columns
            if not required:
                continue
            hit_required = [c for c in required if c in columns]
            coverage = len(hit_required) / len(required)
            if coverage < m.min_coverage:
                continue
            optional = m.optional_columns
            opt_ratio = (
                sum(1 for c in optional if c in columns)
                / len(optional)
                if optional
                else 0.0
            )
            score = coverage + OPTIONAL_WEIGHT * opt_ratio
            if score > best_score:
                best_score = score
                best = DatasetMatch(manifest=m, coverage=coverage)

        if best:
            logger.info(
                "Schema matched dataset '{}' (coverage={:.2f})",
                best.manifest.key,
                best.coverage,
            )
        return best

    # ── prompt 文本加载 ────────────────────────────────

    def global_prompt_text(self) -> str:
        return self._global_text

    def l1_prompt_text(self, match: DatasetMatch) -> str:
        key = match.manifest.key
        cached = self._l1_cache.get(key)
        if cached is None:
            parts: list[str] = []
            for rel in match.manifest.l1_metric_files:
                text = self._read_text(match.manifest.dir / rel)
                if text:
                    parts.append(text)
            cached = "\n\n".join(parts)
            self._l1_cache[key] = cached
        return cached

    def build_business_rules(
        self, tables_schema_xml: str | None
    ) -> str:
        """组装注入 system prompt 的业务知识文本。

        规则：global 层无条件注入；数据集 L1 仅在 schema 指纹
        命中时注入——未命中的数据源绝不吃到其他业务的口径。
        """
        parts = [self._global_text] if self._global_text else []
        match = self.match(tables_schema_xml)
        if match:
            l1 = self.l1_prompt_text(match)
            if l1:
                parts.append(l1)
        return "\n\n".join(p for p in parts if p.strip())

    def faq_files(self, match: DatasetMatch) -> list[Path]:
        """L2 FAQ 文件路径（为后续向量化索引预留，当前不消费）。"""
        return [
            match.manifest.dir / rel
            for rel in match.manifest.l2_faq_files
        ]
