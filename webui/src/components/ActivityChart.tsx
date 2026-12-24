// SPDX-License-Identifier: BSD-3-Clause
// Copyright (c) 2025 Alberto Basso

import { useEffect, useRef, useState } from "react";
import type { KeyboardEvent, PointerEvent } from "react";

// A single-series area over a fixed time window, drawn in real pixels (the SVG
// is sized to its box) and styled through presentation attributes and classes
// only: the console CSP allows no inline style.

export interface Point {
  at: number;
  value: number | null;
}

const HEIGHT = 96;
const PAD_TOP = 22; // room for the readout
const PAD_BOTTOM = 4;
const DEFAULT_WIDTH = 320;

/** The smallest 1, 2 or 5 × 10ⁿ at or above *value* (at least 1). */
export function niceCeiling(value: number): number {
  if (!(value > 0)) return 1;
  const magnitude = 10 ** Math.floor(Math.log10(value));
  for (const step of [1, 2, 5, 10]) {
    if (value <= step * magnitude) return step * magnitude;
  }
  return 10 * magnitude;
}

/** A nice ceiling in the binary unit formatBytes shows: 40 GiB -> 50 GB, not 46.6 GB. */
export function niceBytesCeiling(value: number): number {
  if (!(value > 0)) return 1;
  const unit = 1024 ** Math.min(5, Math.max(0, Math.floor(Math.log(value) / Math.log(1024))));
  return niceCeiling(value / unit) * unit;
}

/** Runs of consecutive known values: a null breaks the line. */
export function segments(points: Point[]): Point[][] {
  const runs: Point[][] = [];
  let run: Point[] = [];
  for (const point of points) {
    if (point.value === null) {
      if (run.length) runs.push(run);
      run = [];
    } else {
      run.push(point);
    }
  }
  if (run.length) runs.push(run);
  return runs;
}

function useWidth() {
  const ref = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(DEFAULT_WIDTH);
  useEffect(() => {
    const element = ref.current;
    if (!element || typeof ResizeObserver === "undefined") return undefined;
    const observer = new ResizeObserver(([entry]) => {
      if (entry) setWidth(Math.max(120, Math.round(entry.contentRect.width)));
    });
    observer.observe(element);
    return () => observer.disconnect();
  }, []);
  return [ref, width] as const;
}

interface ActivityChartProps {
  /** Accessible name: what is plotted. */
  label: string;
  points: Point[];
  /** The window ends at the last point and spans this many seconds. */
  windowSeconds: number;
  formatValue: (value: number) => string;
  formatTime: (unixSeconds: number) => string;
  /** The top of the scale for the largest value; decimal by default. */
  ceiling?: (value: number) => number;
}

export function ActivityChart({
  label,
  points,
  windowSeconds,
  formatValue,
  formatTime,
  ceiling = niceCeiling,
}: ActivityChartProps) {
  const [ref, width] = useWidth();
  const [active, setActive] = useState<number | null>(null);

  const last = points.at(-1);
  if (!last) return null;
  const end = last.at;
  const start = end - windowSeconds;
  const known = points.filter((p): p is { at: number; value: number } => p.value !== null);
  const top = ceiling(Math.max(0, ...known.map((p) => p.value)));
  const plotHeight = HEIGHT - PAD_TOP - PAD_BOTTOM;
  const x = (at: number) => ((at - start) / windowSeconds) * (width - 1);
  const y = (value: number) => PAD_TOP + plotHeight - (value / top) * plotHeight;
  const baseline = PAD_TOP + plotHeight;

  const runs = segments(points);
  const line = (run: Point[]) =>
    run.map((p, i) => `${i ? "L" : "M"}${x(p.at).toFixed(1)},${y(p.value ?? 0).toFixed(1)}`).join("");
  const area = (run: Point[]) =>
    `${line(run)}L${x(run.at(-1)!.at).toFixed(1)},${baseline}L${x(run[0]!.at).toFixed(1)},${baseline}Z`;

  const nearest = (pointerX: number) => {
    let best = 0;
    points.forEach((p, i) => {
      if (Math.abs(x(p.at) - pointerX) < Math.abs(x(points[best]!.at) - pointerX)) best = i;
    });
    return best;
  };
  const onPointer = (event: PointerEvent<SVGSVGElement>) => {
    const box = event.currentTarget.getBoundingClientRect();
    setActive(nearest(event.clientX - box.left));
  };
  const onKey = (event: KeyboardEvent<SVGSVGElement>) => {
    const current = active ?? points.length - 1;
    if (event.key === "ArrowLeft") setActive(Math.max(0, current - 1));
    else if (event.key === "ArrowRight") setActive(Math.min(points.length - 1, current + 1));
    else if (event.key === "Home") setActive(0);
    else if (event.key === "End") setActive(points.length - 1);
    else if (event.key === "Escape") setActive(null);
    else return;
    event.preventDefault();
  };

  const focus = active === null ? null : points[active];
  const readout = focus
    ? `${focus.value === null ? "—" : formatValue(focus.value)} · ${formatTime(focus.at)}`
    : null;
  const readoutX = focus ? x(focus.at) : 0;
  const anchorEnd = readoutX > width / 2;

  return (
    <div ref={ref} className="relative">
      <svg
        role="img"
        aria-label={readout ? `${label}: ${readout}` : label}
        tabIndex={0}
        width={width}
        height={HEIGHT}
        viewBox={`0 0 ${width} ${HEIGHT}`}
        className="block overflow-visible text-brand-600 outline-none focus-visible:ring-2 focus-visible:ring-brand-600"
        onPointerMove={onPointer}
        onPointerLeave={() => setActive(null)}
        onBlur={() => setActive(null)}
        onKeyDown={onKey}
      >
        {/* Recessive scale: the top tick and the baseline. */}
        <line x1={0} x2={width} y1={baseline + 0.5} y2={baseline + 0.5} strokeWidth={1} className="stroke-zinc-200 dark:stroke-zinc-800" />
        <line x1={0} x2={width} y1={PAD_TOP + 0.5} y2={PAD_TOP + 0.5} strokeWidth={1} className="stroke-zinc-100 dark:stroke-zinc-800/60" />
        {/* The readout takes this row while it shows. */}
        {focus ? null : (
          <text x={0} y={PAD_TOP - 4} className="fill-zinc-500 text-[10px] tabular-nums">
            {formatValue(top)}
          </text>
        )}
        {runs.map((run) => (
          <g key={run[0]!.at}>
            <path d={area(run)} fill="currentColor" fillOpacity={0.1} />
            <path d={line(run)} fill="none" stroke="currentColor" strokeWidth={2} strokeLinejoin="round" strokeLinecap="round" />
          </g>
        ))}
        {focus ? (
          <g>
            <line x1={readoutX} x2={readoutX} y1={PAD_TOP} y2={baseline} strokeWidth={1} className="stroke-zinc-400 dark:stroke-zinc-500" />
            {focus.value !== null ? (
              <circle cx={readoutX} cy={y(focus.value)} r={4} fill="currentColor" strokeWidth={2} className="stroke-white dark:stroke-zinc-900" />
            ) : null}
            <text
              x={readoutX + (anchorEnd ? -6 : 6)}
              y={PAD_TOP - 4}
              textAnchor={anchorEnd ? "end" : "start"}
              className="fill-zinc-900 text-[11px] font-semibold tabular-nums dark:fill-zinc-100"
            >
              {readout}
            </text>
          </g>
        ) : null}
        {/* The whole plot is the hit target: the crosshair finds the time. */}
        <rect x={0} y={0} width={width} height={HEIGHT} fill="transparent" />
      </svg>
    </div>
  );
}
