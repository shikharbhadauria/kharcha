"use client";

import React, { useState } from "react";
import { formatINR, formatLakh } from "@/lib/api";

/**
 * Spend buckets use the first three validated categorical slots (blue, orange, aqua).
 * Orange and aqua sit below 3:1 on white, so every chart here also shows its values as text.
 */
export const BUCKET_COLORS = {
  needs: "#257de0",
  avoidable: "#f47230",
  wants: "#00b894",
} as const;

export const BUCKET_LABELS = {
  needs: "Needs",
  wants: "Wants",
  avoidable: "Avoidable",
} as const;

type SpendBucket = keyof typeof BUCKET_COLORS;
const STACK_ORDER: SpendBucket[] = ["needs", "wants", "avoidable"];

export interface MonthPoint {
  month: string;
  needs: number;
  wants: number;
  avoidable: number;
  income: number;
}

export function monthLabel(month: string, style: "short" | "long" = "short"): string {
  const [y, m] = month.split("-").map(Number);
  if (!y || !m) return month;
  const d = new Date(y, m - 1, 1);
  return style === "long"
    ? d.toLocaleDateString("en-IN", { month: "long", year: "numeric" })
    : d.toLocaleDateString("en-IN", { month: "short" });
}

function niceMax(value: number): number {
  if (value <= 0) return 1000;
  const exp = Math.pow(10, Math.floor(Math.log10(value)));
  const steps = [1, 2, 2.5, 5, 10];
  for (const s of steps) {
    if (s * exp >= value) return s * exp;
  }
  return 10 * exp;
}

function compactINR(v: number): string {
  if (v >= 100_000) return `₹${(v / 100_000).toFixed(v % 100_000 === 0 ? 0 : 1)}L`;
  if (v >= 1000) return `₹${Math.round(v / 1000)}k`;
  return `₹${Math.round(v)}`;
}

/** Stacked monthly spend (needs / wants / avoidable). Click a month to select it. */
export function SpendTrendChart({
  points,
  selected,
  onSelect,
}: {
  points: MonthPoint[];
  selected: string;
  onSelect: (month: string) => void;
}) {
  const [hover, setHover] = useState<string | null>(null);
  const totals = points.map((p) => p.needs + p.wants + p.avoidable);
  const max = niceMax(Math.max(...totals, 1));
  const ticks = [0, 0.25, 0.5, 0.75, 1].map((f) => f * max);

  return (
    <div className="relative">
      <div className="relative h-52 pl-11">
        {/* grid + axis labels */}
        {ticks.map((t) => (
          <div
            key={t}
            className="pointer-events-none absolute left-11 right-0 border-t border-dashed border-zinc-200/80"
            style={{ bottom: `${(t / max) * 100}%` }}
          >
            <span className="absolute -left-11 -translate-y-1/2 text-[10px] tabular-nums text-zinc-400">
              {compactINR(t)}
            </span>
          </div>
        ))}

        <div className="relative flex h-full items-end gap-3 sm:gap-5">
          {points.map((p, i) => {
            const total = totals[i];
            const isSel = p.month === selected;
            const isHover = hover === p.month;
            const dim = !isSel && !isHover;
            return (
              <button
                key={p.month}
                type="button"
                onClick={() => onSelect(p.month)}
                onMouseEnter={() => setHover(p.month)}
                onMouseLeave={() => setHover(null)}
                onFocus={() => setHover(p.month)}
                onBlur={() => setHover(null)}
                aria-label={`${monthLabel(p.month, "long")}: spent ${formatINR(total)}`}
                className="group relative flex h-full flex-1 flex-col justify-end outline-none"
              >
                <div
                  className={`mx-auto flex w-full max-w-[56px] flex-col-reverse gap-[2px] transition-opacity ${
                    dim ? "opacity-45" : "opacity-100"
                  }`}
                  style={{ height: `${(total / max) * 100}%` }}
                >
                  {STACK_ORDER.map((b, idx) => {
                    const v = p[b];
                    if (v <= 0 || total <= 0) return null;
                    const isTop = STACK_ORDER.slice(idx + 1).every((nb) => p[nb] <= 0);
                    return (
                      <div
                        key={b}
                        style={{ height: `${(v / total) * 100}%`, background: BUCKET_COLORS[b] }}
                        className={`min-h-[2px] w-full ${isTop ? "rounded-t-[4px]" : ""}`}
                      />
                    );
                  })}
                </div>
                {isSel && (
                  <span className="absolute -top-6 left-1/2 -translate-x-1/2 whitespace-nowrap text-[11px] font-semibold tabular-nums text-zinc-700">
                    {compactINR(total)}
                  </span>
                )}
                {isHover && (
                  <div
                    className="pointer-events-none absolute left-1/2 z-10 w-48 -translate-x-1/2 rounded-xl border border-zinc-200 bg-white p-3 text-left shadow-lg"
                    style={{ bottom: `calc(${Math.min((total / max) * 100, 100)}% + 28px)` }}
                  >
                    <p className="text-xs font-semibold text-zinc-900">{monthLabel(p.month, "long")}</p>
                    <div className="mt-2 space-y-1">
                      {[...STACK_ORDER].reverse().map((b) => (
                        <div key={b} className="flex items-center justify-between text-[11px]">
                          <span className="flex items-center gap-1.5 text-zinc-600">
                            <span className="h-2 w-2 rounded-sm" style={{ background: BUCKET_COLORS[b] }} />
                            {BUCKET_LABELS[b]}
                          </span>
                          <span className="tabular-nums text-zinc-900">{formatINR(p[b])}</span>
                        </div>
                      ))}
                      <div className="mt-1 flex items-center justify-between border-t border-zinc-100 pt-1 text-[11px] font-semibold">
                        <span className="text-zinc-700">Total spend</span>
                        <span className="tabular-nums text-zinc-900">{formatINR(total)}</span>
                      </div>
                    </div>
                  </div>
                )}
              </button>
            );
          })}
        </div>
      </div>
      <div className="mt-2 flex gap-3 pl-11 sm:gap-5">
        {points.map((p) => (
          <span
            key={p.month}
            className={`flex-1 text-center text-xs ${
              p.month === selected ? "font-semibold text-zinc-900" : "text-zinc-400"
            }`}
          >
            {monthLabel(p.month)}
          </span>
        ))}
      </div>
    </div>
  );
}

/** Single horizontal stacked bar for the current month's split, with a value legend. */
export function SplitBar({
  needs,
  wants,
  avoidable,
}: {
  needs: number;
  wants: number;
  avoidable: number;
}) {
  const total = needs + wants + avoidable || 1;
  const values: Record<SpendBucket, number> = { needs, wants, avoidable };
  return (
    <div>
      <div className="flex h-2.5 w-full gap-[2px] overflow-hidden rounded-full bg-zinc-100">
        {STACK_ORDER.map((b) =>
          values[b] > 0 ? (
            <div
              key={b}
              title={`${BUCKET_LABELS[b]}: ${formatINR(values[b])}`}
              style={{ width: `${(values[b] / total) * 100}%`, background: BUCKET_COLORS[b] }}
              className="h-full first:rounded-l-full last:rounded-r-full"
            />
          ) : null
        )}
      </div>
      <div className="mt-3 grid grid-cols-3 gap-2">
        {STACK_ORDER.map((b) => (
          <div key={b}>
            <p className="flex items-center gap-1.5 text-[11px] font-medium text-zinc-500">
              <span className="h-2 w-2 rounded-sm" style={{ background: BUCKET_COLORS[b] }} />
              {BUCKET_LABELS[b]}
            </p>
            <p className="mt-0.5 text-sm font-semibold tabular-nums text-zinc-900">
              {formatINR(values[b])}
              <span className="ml-1 text-xs font-normal text-zinc-400">
                {Math.round((values[b] / total) * 100)}%
              </span>
            </p>
          </div>
        ))}
      </div>
    </div>
  );
}

/** Ring meter for a single percentage (savings rate). */
export function RingMeter({ pct, size = 112 }: { pct: number; size?: number }) {
  const clamped = Math.max(0, Math.min(100, pct));
  const stroke = 10;
  const r = (size - stroke) / 2;
  const c = 2 * Math.PI * r;
  return (
    <div className="relative" style={{ width: size, height: size }}>
      <svg width={size} height={size} className="-rotate-90">
        <circle cx={size / 2} cy={size / 2} r={r} fill="none" stroke="rgba(255,255,255,0.15)" strokeWidth={stroke} />
        <circle
          cx={size / 2}
          cy={size / 2}
          r={r}
          fill="none"
          stroke="#6ee7b7"
          strokeWidth={stroke}
          strokeLinecap="round"
          strokeDasharray={`${(clamped / 100) * c} ${c}`}
          className="transition-all duration-700"
        />
      </svg>
      <div className="absolute inset-0 flex flex-col items-center justify-center">
        <span className="text-2xl font-semibold tabular-nums text-white">{Math.round(pct)}%</span>
        <span className="text-[10px] uppercase tracking-wider text-emerald-100/70">saved</span>
      </div>
    </div>
  );
}

export { formatLakh };
