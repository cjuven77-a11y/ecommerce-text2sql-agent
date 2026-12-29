"""图表生成与校验（ChartGeneratorTool._build_chart）的单元测试。

覆盖：空结果、列校验、pie 合并小切片、正常 spec。
"""

import duckdb

from app.tools.chart import ChartGeneratorTool, ChartGeneratorInput


def _make_tool() -> ChartGeneratorTool:
    return ChartGeneratorTool(conn=duckdb.connect(":memory:"))


def _input(**overrides) -> ChartGeneratorInput:
    base = dict(
        sql="SELECT * FROM t",
        chart_type="bar",
        title="test",
        label_column="cat",
        value_columns=["val"],
    )
    base.update(overrides)
    return ChartGeneratorInput(**base)


def test_empty_dataset_returns_hint():
    tool = _make_tool()
    result = tool._build_chart(_input(), [])
    assert result["message"] == "empty_dataset"
    assert result["chart_spec"] is None


def test_empty_value_columns_is_invalid():
    tool = _make_tool()
    rows = [{"cat": "a", "val": 1}]
    result = tool._build_chart(_input(value_columns=[]), rows)
    assert result["error"] == "INVALID_CHART_CONFIG"


def test_missing_column_is_invalid():
    tool = _make_tool()
    rows = [{"cat": "a", "val": 1}]
    result = tool._build_chart(
        _input(label_column="missing"), rows
    )
    assert result["error"] == "INVALID_CHART_CONFIG"
    assert "missing" in result["message"]


def test_normal_chart_spec():
    tool = _make_tool()
    rows = [{"cat": "a", "val": 10}, {"cat": "b", "val": 20}]
    result = tool._build_chart(_input(), rows)
    spec = result["chart_spec"]
    assert spec["chart_type"] == "bar"
    assert spec["categories"] == ["a", "b"]
    assert spec["series"][0]["name"] == "val"
    assert spec["series"][0]["data"] == [10.0, 20.0]


def test_pie_merges_small_slices():
    tool = _make_tool()
    rows = [{"cat": f"c{i}", "val": i} for i in range(15)]
    result = tool._build_chart(
        _input(chart_type="pie"), rows
    )
    spec = result["chart_spec"]
    # pie 最多 10 个切片（9 个 + 1 个 "Other"）
    assert len(spec["categories"]) <= 10
