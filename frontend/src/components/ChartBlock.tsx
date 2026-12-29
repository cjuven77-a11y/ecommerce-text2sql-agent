"use client";

import { useEffect, useRef, useState } from "react";
import * as echarts from "echarts";
import { ChartSpec } from "@/lib/types";

const PALETTE = [
  "#60a5fa",
  "#34d399",
  "#fbbf24",
  "#f87171",
  "#a78bfa",
  "#22d3ee",
  "#f472b6",
  "#a1a1aa",
];

function buildOption(spec: ChartSpec): echarts.EChartsCoreOption {
  const base: echarts.EChartsCoreOption = {
    color: PALETTE,
    backgroundColor: "transparent",
    tooltip: { trigger: "item" },
    grid: { left: 40, right: 16, top: 24, bottom: 28 },
  };

  const axisLabel = { color: "#a1a1aa", fontSize: 10 };
  const splitLine = { lineStyle: { color: "rgba(255,255,255,0.06)" } };

  if (spec.chart_type === "pie") {
    const values = spec.series[0]?.data ?? [];
    return {
      ...base,
      legend: { bottom: 0, textStyle: { color: "#a1a1aa", fontSize: 10 } },
      series: [
        {
          type: "pie",
          radius: ["38%", "62%"],
          center: ["50%", "44%"],
          itemStyle: { borderRadius: 4, borderWidth: 1, borderColor: "transparent" },
          data: spec.categories.map((name, i) => ({
            name,
            value: values[i],
          })),
        },
      ],
    };
  }

  if (spec.chart_type === "scatter") {
    const values = spec.series[0]?.data ?? [];
    const points = spec.categories
      .map((c, i) => [Number(c), values[i]] as [number, number | null])
      .filter((p): p is [number, number] => p[1] !== null && !Number.isNaN(p[0]));
    return {
      ...base,
      tooltip: { trigger: "item" },
      xAxis: { type: "value", axisLabel, splitLine },
      yAxis: { type: "value", axisLabel, splitLine },
      series: [
        {
          type: "scatter",
          symbolSize: 9,
          data: points,
        },
      ],
    };
  }

  // bar / line / area
  const lineLike = spec.chart_type === "line" || spec.chart_type === "area";
  return {
    ...base,
    tooltip: { trigger: "axis" },
    legend:
      spec.series.length > 1
        ? { top: 0, textStyle: { color: "#a1a1aa", fontSize: 10 } }
        : undefined,
    xAxis: {
      type: "category",
      data: spec.categories,
      axisLabel: { ...axisLabel, interval: "auto" },
    },
    yAxis: { type: "value", axisLabel, splitLine },
    series: spec.series.map((s) => ({
      name: s.name,
      type: "line" as const,
      smooth: true,
      symbol: lineLike ? "circle" : undefined,
      symbolSize: 5,
      showSymbol: spec.categories.length <= 30,
      areaStyle:
        spec.chart_type === "area" ? { opacity: 0.25 } : undefined,
      data: s.data,
      ...(spec.chart_type === "bar"
        ? { type: "bar" as const, barMaxWidth: 28, itemStyle: { borderRadius: [3, 3, 0, 0] } }
        : {}),
    })),
  };
}

export default function ChartBlock({ spec }: { spec: ChartSpec }) {
  const containerRef = useRef<HTMLDivElement>(null);
  const chartRef = useRef<echarts.ECharts | null>(null);
  const [renderError, setRenderError] = useState(false);

  useEffect(() => {
    if (!containerRef.current) return;
    const chart = echarts.init(containerRef.current);
    chartRef.current = chart;
    const onResize = () => chart.resize();
    window.addEventListener("resize", onResize);
    return () => {
      window.removeEventListener("resize", onResize);
      chart.dispose();
      chartRef.current = null;
    };
  }, []);

  useEffect(() => {
    const chart = chartRef.current;
    if (!chart) return;
    try {
      chart.setOption(buildOption(spec), true);
      setRenderError(false);
    } catch {
      setRenderError(true);
    }
  }, [spec]);

  const hasData = spec.series.some((s) =>
    (s.data ?? []).some((v) => v !== null)
  );

  return (
    <div className="my-2 rounded-lg border border-border bg-zinc-900/40 p-3">
      <p className="text-xs font-medium text-zinc-300 mb-1">{spec.title}</p>
      {renderError || !hasData ? (
        <p className="text-xs text-muted italic py-6 text-center">
          Unable to render chart — data is shown in the table above
        </p>
      ) : (
        <div ref={containerRef} style={{ width: "100%", height: 260 }} />
      )}
      {spec.truncated && (
        <p className="text-[10px] text-muted mt-1">
          Result set was truncated to fit the chart
        </p>
      )}
    </div>
  );
}
