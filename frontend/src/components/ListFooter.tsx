// The summary row under a list or table: how many rows, and how they break down (by status, platform, type…).
// Every list page in the app ends with one, so a long list can be read at a glance without scrolling or counting.
import type { ReactNode } from "react";

export type Group<T> = {
  /** e.g. "Status", "Type", "Platform". */
  label: string;
  /** The value of this row for the group (null / "" = not counted). */
  of?: (row: T) => string | null | undefined;
  /** Counts worked out elsewhere (e.g. by the server, over all rows, not just the shown page). */
  counts?: Record<string, number>;
  /** Display names for the values (e.g. { queued: "Waiting" }); otherwise the value, tidied. */
  names?: Record<string, string>;
  /** Order of the values; others follow by count. */
  order?: string[];
  /** Colour per value: "danger" | "good" | "warn". */
  tones?: Record<string, "danger" | "good" | "warn">;
};

type Props<T> = {
  rows: T[];
  /** Singular and plural nouns: ["task", "tasks"]. */
  noun: [string, string];
  /** The total on the server when the list shows only part of it (pages, a limit). */
  total?: number | null;
  groups?: Group<T>[];
  /** Sums of a number column, e.g. [{ label: "Cost", value: "$1.20" }]. */
  sums?: { label: string; value: ReactNode }[];
  /** Inside a table: render as a <tfoot> row spanning `colSpan` columns. */
  colSpan?: number;
  className?: string;
};

const TONE = { danger: "bg-red-50 text-danger", good: "bg-emerald-50 text-emerald-700", warn: "bg-amber-50 text-amber-800" };

function tidy(v: string) {
  const s = v.replace(/[_-]+/g, " ").trim();
  return s.charAt(0).toUpperCase() + s.slice(1);
}

export function counts<T>(rows: T[], g: Group<T>): [string, number][] {
  const m = new Map<string, number>(Object.entries(g.counts ?? {}).filter(([, k]) => k > 0));
  for (const r of g.counts || !g.of ? [] : rows) {
    const v = g.of!(r);
    if (v === null || v === undefined || v === "") continue;
    m.set(String(v), (m.get(String(v)) ?? 0) + 1);
  }
  const order = g.order ?? [];
  return [...m.entries()].sort((a, b) => {
    const ia = order.indexOf(a[0]), ib = order.indexOf(b[0]);
    if (ia !== -1 || ib !== -1) return (ia === -1 ? 999 : ia) - (ib === -1 ? 999 : ib);
    return b[1] - a[1] || a[0].localeCompare(b[0]);
  });
}

export function ListFooter<T>({ rows, noun, total, groups = [], sums = [], colSpan, className = "" }: Props<T>) {
  const n = rows.length;
  const word = (k: number) => (k === 1 ? noun[0] : noun[1]);
  const head = total != null && total > n ? `Showing ${n.toLocaleString()} of ${total.toLocaleString()} ${word(total)}`
    : `${n.toLocaleString()} ${word(n)}`;
  const parts = groups.map((g) => ({ g, c: counts(rows, g) })).filter((x) => x.c.length > 1 || (x.c.length === 1 && groups.length === 1));
  const body = (
    <div className={`flex flex-wrap items-center gap-x-4 gap-y-1.5 text-xs text-muted ${className}`} role="status" aria-label="List summary">
      <span className="font-semibold text-ink">{head}</span>
      {parts.map(({ g, c }) => (
        <span key={g.label} className="inline-flex flex-wrap items-center gap-1">
          <span>{g.label}:</span>
          {c.map(([v, k]) => (
            <span key={v} className={`rounded-full px-1.5 py-0.5 tabular-nums ${g.tones?.[v] ? TONE[g.tones[v]] : "bg-slate-100 text-slate-700"}`}>
              {g.names?.[v] ?? tidy(v)} {k.toLocaleString()}
            </span>
          ))}
        </span>
      ))}
      {sums.map((s) => <span key={s.label}>{s.label}: <b className="tabular-nums text-ink">{s.value}</b></span>)}
    </div>
  );
  if (n === 0 && !total) return null;
  if (colSpan) return <tfoot><tr className="border-t border-line bg-slate-50/60"><td colSpan={colSpan} className="px-3 py-2">{body}</td></tr></tfoot>;
  return <div className="mt-2 rounded-lg border border-line bg-slate-50/60 px-3 py-2">{body}</div>;
}

/** The usual colours for status values across the app. */
export const STATUS_TONES: Record<string, "danger" | "good" | "warn"> = {
  failed: "danger", error: "danger", expired: "danger", rejected: "danger", blocked: "danger", overdue: "danger", cancelled: "danger",
  published: "good", done: "good", ok: "good", active: "good", reviewed: "good", made: "good", connected: "good", scripted: "good",
  generating: "warn", running: "warn", in_review: "warn", missed: "warn", writing: "warn", paused: "warn", pending: "warn",
};
