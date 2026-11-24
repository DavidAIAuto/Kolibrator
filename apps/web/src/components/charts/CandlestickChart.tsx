"use client";

import { CandlestickSeries, ColorType, createChart, LineStyle, type IChartApi, type UTCTimestamp } from "lightweight-charts";
import { useEffect, useRef } from "react";
import type { Candle } from "@/lib/api-types";

export interface PriceLevel {
  price: number;
  label: string;
  kind: "support" | "resistance" | "band1" | "band2" | "pivot" | "invalidation";
}

const LEVEL_STYLE: Record<PriceLevel["kind"], { color: string; style: LineStyle; width: 1 | 2 }> = {
  support: { color: "#10B981", style: LineStyle.Solid, width: 1 },
  resistance: { color: "#EF4444", style: LineStyle.Solid, width: 1 },
  band1: { color: "#F97316", style: LineStyle.Dashed, width: 1 },
  band2: { color: "#F9731688", style: LineStyle.Dotted, width: 1 },
  pivot: { color: "#8B93A7", style: LineStyle.SparseDotted, width: 1 },
  invalidation: { color: "#F59E0B", style: LineStyle.LargeDashed, width: 2 },
};

/** Spec §12.2: OHLCV + horizontal S/R lines + 1σ/2σ target range. */
export function CandlestickChart({ bars, levels = [], height = 380 }: { bars: Candle[]; levels?: PriceLevel[]; height?: number }) {
  const ref = useRef<HTMLDivElement>(null);
  const chartRef = useRef<IChartApi | null>(null);

  useEffect(() => {
    if (!ref.current) return;
    const chart = createChart(ref.current, {
      height,
      autoSize: true,
      layout: { background: { type: ColorType.Solid, color: "transparent" }, textColor: "#8B93A7", fontFamily: "var(--font-mono)" },
      grid: { vertLines: { color: "#1b1f2a" }, horzLines: { color: "#1b1f2a" } },
      rightPriceScale: { borderColor: "#242936" },
      timeScale: { borderColor: "#242936", timeVisible: true },
      crosshair: { mode: 0 },
    });
    chartRef.current = chart;
    const series = chart.addSeries(CandlestickSeries, {
      upColor: "#10B981", downColor: "#EF4444", borderVisible: false,
      wickUpColor: "#10B981", wickDownColor: "#EF4444",
      priceFormat: { type: "price", precision: bars[0] && bars[0].close < 20 ? 5 : 2, minMove: bars[0] && bars[0].close < 20 ? 0.00001 : 0.01 },
    });
    series.setData(bars.map((b) => ({ ...b, time: b.time as UTCTimestamp })));
    for (const lv of levels) {
      const st = LEVEL_STYLE[lv.kind];
      series.createPriceLine({ price: lv.price, color: st.color, lineStyle: st.style, lineWidth: st.width, axisLabelVisible: true, title: lv.label });
    }
    chart.timeScale().fitContent();
    return () => {
      chart.remove();
      chartRef.current = null;
    };
  }, [bars, levels, height]);

  return <div ref={ref} className="w-full" style={{ height }} />;
}
