// Background tasks: what the studio did on its own (writing, publishing, syncing…), with failed ones first in mind.
// The dashboard warning links here with ?status=failed&since=…; a failure notification adds &job=<id> to open it.
import { useEffect, useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, CheckCircle2, ChevronDown, ChevronRight, ExternalLink, Loader2, RotateCcw, Sparkles } from "lucide-react";
import { api } from "../api/client";
import { useAuth } from "../auth/AuthContext";
import { Alert, Button, EmptyState, PageHeader } from "../components/ui";
import { ListFooter } from "../components/ListFooter";

type Attempt = { n: number; started: string; ended: string; seconds: number; outcome: string; note: string;
  steps?: Record<string, { seconds: number; count: number }> };
type Job = {
  id: string; kind: string; label: string; link: string | null; status: string; error: string | null;
  attempts: number; created_at: string; finished_at: string | null; run_after: string | null; progress?: string | null;
  started_at: string | null; elapsed_seconds: number | null; total_seconds: number | null; last_ran: string | null;
  estimate_seconds: number | null; remaining_seconds: number | null; starts_in_seconds: number | null;
  history: Attempt[]; max_attempts: number;
};

/** 75 → "1m 15s", 3900 → "1h 5m". */
function dur(s: number | null | undefined): string {
  if (s === null || s === undefined) return "—";
  const t = Math.max(0, Math.round(s));
  if (t < 60) return `${t}s`;
  if (t < 3600) return `${Math.floor(t / 60)}m ${t % 60}s`;
  return `${Math.floor(t / 3600)}h ${Math.floor((t % 3600) / 60)}m`;
}

/** Seconds since this data was loaded (`since`, ms), ticking every second (running tasks count up live). */
function useTick(active: boolean, since: number): number {
  const t0 = since || Date.now();
  const [now, setNow] = useState(Date.now());
  useEffect(() => {
    if (!active) return;
    const id = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(id);
  }, [active]);
  return Math.max(0, (now - t0) / 1000);
}

const OUTCOME_TONE: Record<string, string> = {
  worked: "text-emerald-700", failed: "text-danger", "failed, tried again later": "text-danger", interrupted: "text-amber-800",
  waited: "text-slate-600", "continues in the next run": "text-blue-700",
};

function Timing({ j, tick, tz }: { j: Job; tick: number; tz?: string }) {
  const running = j.status === "running";
  const elapsed = running && j.elapsed_seconds !== null ? j.elapsed_seconds + tick : j.elapsed_seconds;
  const total = running && j.total_seconds !== null ? j.total_seconds + tick : j.total_seconds;
  const remaining = running && j.remaining_seconds !== null ? Math.max(0, j.remaining_seconds - tick) : j.remaining_seconds;
  const cell = (label: string, value: string, title?: string) => (
    <span className="whitespace-nowrap" title={title}><span className="text-muted">{label} </span><span className="tabular-nums text-ink">{value}</span></span>
  );
  return (
    <span className="mt-1 flex flex-wrap gap-x-4 gap-y-0.5 text-xs">
      {cell("Attempts", `${j.attempts}/${j.max_attempts}`)}
      {cell(running ? "This attempt" : "Last attempt", dur(elapsed), "How long the current (or last) attempt ran")}
      {cell("Total running", dur(total), "All attempts together")}
      {cell("Last ran", j.last_ran ? fmt(j.last_ran, tz) : "not yet")}
      {(running || j.status === "queued" || j.status === "paused") && cell(running ? "Remaining (est.)" : "Takes about",
        remaining !== null ? (remaining === 0 && running ? "any moment" : dur(remaining)) : "—",
        j.estimate_seconds ? `This kind of task usually takes about ${dur(j.estimate_seconds)}` : "Not enough finished runs to estimate yet")}
      {j.status === "queued" && j.starts_in_seconds ? cell("Starts in", dur(Math.max(0, j.starts_in_seconds - tick))) : null}
    </span>
  );
}

const STATUSES: { id: string; label: string }[] = [
  { id: "failed", label: "Failed" }, { id: "running", label: "Running" }, { id: "queued", label: "Waiting" },
  { id: "done", label: "Done" }, { id: "", label: "All" },
];

function fmt(iso: string | null, tz?: string) {
  if (!iso) return "";
  try {
    return new Intl.DateTimeFormat("en-IN", { dateStyle: "medium", timeStyle: "short", timeZone: tz }).format(new Date(iso));
  } catch { return iso; }
}

/** The useful part of an error: drop the exception class and the generic advice tail. */
function summary(err: string | null): string {
  if (!err) return "";
  const first = err.replace(/^[A-Za-z]+Error:\s*/, "").split("\n")[0];
  return first.length > 220 ? first.slice(0, 220) + "…" : first;
}

function StatusChip({ s }: { s: string }) {
  const map: Record<string, string> = {
    failed: "bg-danger-tint text-danger", done: "bg-emerald-50 text-emerald-700", running: "bg-blue-50 text-blue-700",
    queued: "bg-slate-100 text-slate-700", cancelled: "bg-slate-100 text-slate-500",
  };
  const label = STATUSES.find((x) => x.id === s)?.label || s;
  return <span className={`inline-flex rounded-full px-2 py-0.5 text-xs font-medium ${map[s] || map.queued}`}>{label}</span>;
}

export default function Tasks() {
  const { session, can } = useAuth();
  const tz = session?.organization?.timezone;
  const [params, setParams] = useSearchParams();
  const status = params.get("status") ?? "failed";
  const since = params.get("since");
  const focus = params.get("job");
  const [open, setOpen] = useState<Record<string, boolean>>(focus ? { [focus]: true } : {});
  const qc = useQueryClient();

  const qs = useMemo(() => {
    const p = new URLSearchParams({ limit: "200" });
    if (status) p.set("status", status);
    if (since) p.set("since", since);
    return p.toString();
  }, [status, since]);
  const q = useQuery({ queryKey: ["jobs", qs], queryFn: () => api<Job[]>(`/jobs?${qs}`), refetchInterval: 60_000 });
  const countQs = qs.replace(/(^|&)limit=\d+/, "");
  const cq = useQuery({ queryKey: ["jobs", "counts", countQs], refetchInterval: 60_000,
    queryFn: () => api<{ by_status: Record<string, number>; by_kind: Record<string, number>; shown_total: number }>(`/jobs/counts?${countQs}`) });

  const retry = useMutation({
    mutationFn: (id: string) => api<Job>(`/jobs/${id}/retry`, { method: "POST" }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["jobs"] }),
  });
  const [sel, setSel] = useState<Set<string>>(new Set());
  type BulkOut = { done: number; skipped: number; messages: string[] };
  const bulk = useMutation({
    mutationFn: (b: { action: string; job_ids?: string[]; all_failed?: boolean }) => api<BulkOut>("/jobs/bulk", { method: "POST", json: b }),
    onSuccess: () => { setSel(new Set()); qc.invalidateQueries({ queryKey: ["jobs"] }); },
  });
  type Tidy = { removed: number; duplicate_waiting: number; nothing_to_do: number; repeated_failures: number; failed_then_worked: number; failed_post_is_live: number };
  const tidy = useMutation({
    mutationFn: () => api<Tidy>("/jobs/tidy", { method: "POST" }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["jobs"] }),
  });

  useEffect(() => {
    if (focus && q.data?.some((j) => j.id === focus)) {
      document.getElementById(`job-${focus}`)?.scrollIntoView({ block: "center", behavior: "smooth" });
    }
  }, [focus, q.data]);

  const setStatus = (s: string) => {
    const p = new URLSearchParams(params);
    if (s) p.set("status", s); else p.set("status", "");
    p.delete("job");
    setParams(p, { replace: true });
  };
  const clearSince = () => { const p = new URLSearchParams(params); p.delete("since"); setParams(p, { replace: true }); };

  const rows = q.data || [];
  const failedRows = rows.filter((j) => j.status === "failed" || j.status === "cancelled");
  const tick = useTick(rows.some((j) => j.status === "running" || j.status === "queued"), q.dataUpdatedAt);
  return (
    <div className="max-w-5xl">
      <PageHeader title="Background tasks"
        description="What the studio does on its own: writing and publishing posts, fetching comments, research and more. Open a failed task to see what went wrong and retry it." />

      <div className="mb-4 flex flex-wrap items-center gap-2">
        <div className="inline-flex rounded-lg border border-line bg-surface p-0.5">
          {STATUSES.map((s) => (
            <button key={s.id || "all"} type="button" onClick={() => setStatus(s.id)}
              className={`rounded-md px-3 py-1.5 text-sm ${status === s.id ? "bg-brand/10 font-semibold text-ink" : "text-muted hover:text-ink"}`}>
              {s.label}
              {cq.data && <span className="ml-1.5 text-xs tabular-nums text-muted">{(s.id ? cq.data.by_status[s.id] ?? 0 : Object.values(cq.data.by_status).reduce((a, b) => a + b, 0)).toLocaleString()}</span>}
            </button>
          ))}
        </div>
        {can("content.approve") && (
          <Button variant="secondary" className="ml-auto" disabled={tidy.isPending} onClick={() => tidy.mutate()}
            title="Remove duplicate tasks and failures that no longer matter. Also runs on its own every 30 minutes.">
            <Sparkles size={14} /> {tidy.isPending ? "Tidying…" : "Tidy up now"}
          </Button>
        )}
        {since && (
          <span className="inline-flex items-center gap-2 rounded-full bg-ink/5 px-3 py-1 text-xs text-muted">
            Since {fmt(since, tz)}
            <button type="button" onClick={clearSince} className="font-semibold text-ink hover:underline">Show older too</button>
          </span>
        )}
      </div>

      {tidy.data && (
        <div className="mb-3"><Alert tone="info">{tidy.data.removed === 0 ? "Nothing to tidy: no duplicate or stale tasks." : <>
          Removed {tidy.data.removed} task{tidy.data.removed === 1 ? "" : "s"}:{" "}
          {[[tidy.data.duplicate_waiting, "duplicates waiting in the queue"], [tidy.data.nothing_to_do, "waiting with nothing left to do (post already published or set aside)"],
            [tidy.data.repeated_failures, "repeated failures of the same task (the latest is kept)"], [tidy.data.failed_then_worked, "failures that worked on a later try"],
            [tidy.data.failed_post_is_live, "failures of posts that are live now"]].filter(([n]) => (n as number) > 0).map(([n, t]) => `${n} ${t}`).join(" · ")}.
        </>}</Alert></div>
      )}
      {tidy.error && <Alert>{(tidy.error as Error).message}</Alert>}
      {q.error && <Alert>{(q.error as Error).message}</Alert>}
      {q.isLoading && <p className="text-sm text-muted">Loading…</p>}
      {!q.isLoading && rows.length === 0 && (
        <EmptyState title={status === "failed" ? "No failed tasks" : "Nothing here"}
          body={status === "failed" ? "Everything the studio ran in this period worked." : "No tasks match this filter."} />
      )}

      {failedRows.length > 0 && (
        <div className="mb-2 flex flex-wrap items-center gap-2 rounded-xl border border-line bg-surface px-3 py-2 text-sm">
          <label className="flex items-center gap-2">
            <input type="checkbox" className="h-4 w-4" checked={failedRows.every((j) => sel.has(j.id))}
              onChange={(e) => setSel(e.target.checked ? new Set(failedRows.map((j) => j.id)) : new Set())} />
            {sel.size ? `${sel.size} selected` : `Select all ${failedRows.length} failed`}
          </label>
          <span className="flex-1" />
          <Button disabled={bulk.isPending || !sel.size} onClick={() => bulk.mutate({ action: "recreate_publish", job_ids: [...sel] })}
            title="Make the posts again and publish them on their own once they pass the checks. Already-published ones are skipped; a used-up daily limit moves them to the next day.">
            <RotateCcw size={14} /> Re-create &amp; publish
          </Button>
          <Button variant="secondary" disabled={bulk.isPending || !sel.size} onClick={() => bulk.mutate({ action: "retry", job_ids: [...sel] })}>Retry as they were</Button>
          <Button variant="ghost" disabled={bulk.isPending || !sel.size}
            onClick={() => { if (confirm(`Remove ${sel.size} failed task(s) from the list?`)) bulk.mutate({ action: "delete", job_ids: [...sel] }); }}>Remove</Button>
        </div>
      )}
      {bulk.data && <div className="mb-3"><Alert tone="info">
        {bulk.data.done} task{bulk.data.done === 1 ? "" : "s"} handled{bulk.data.skipped ? `, ${bulk.data.skipped} skipped` : ""}.
        {bulk.data.messages.length > 0 && <ul className="mt-1 list-disc pl-5">{bulk.data.messages.map((m) => <li key={m}>{m}</li>)}</ul>}
      </Alert></div>}
      {bulk.error && <Alert>{(bulk.error as Error).message}</Alert>}

      {rows.length > 0 && (
        <ul className="divide-y divide-line overflow-hidden rounded-xl border border-line bg-surface">
          {rows.map((j) => {
            const isOpen = !!open[j.id];
            return (
              <li key={j.id} id={`job-${j.id}`} className={focus === j.id ? "bg-brand/5" : ""}>
                <div className="flex items-start">
                {(j.status === "failed" || j.status === "cancelled") && (
                  <input type="checkbox" aria-label={`Select ${j.label}`} className="ml-4 mt-4 h-4 w-4 shrink-0"
                    checked={sel.has(j.id)} onChange={(e) => { const n = new Set(sel); if (e.target.checked) n.add(j.id); else n.delete(j.id); setSel(n); }} />
                )}
                <button type="button" onClick={() => setOpen((o) => ({ ...o, [j.id]: !isOpen }))}
                  className="flex w-full items-start gap-3 px-4 py-3 text-left hover:bg-ink/[0.03]">
                  <span className="mt-0.5 text-muted">{isOpen ? <ChevronDown size={16} /> : <ChevronRight size={16} />}</span>
                  <span className="mt-0.5">
                    {j.status === "failed" ? <AlertTriangle size={16} className="text-danger" />
                      : j.status === "done" ? <CheckCircle2 size={16} className="text-emerald-600" />
                      : <Loader2 size={16} className={j.status === "running" ? "animate-spin text-blue-600" : "text-muted"} />}
                  </span>
                  <span className="min-w-0 flex-1">
                    <span className="flex flex-wrap items-center gap-2">
                      <span className="font-medium text-ink">{j.label}</span>
                      <StatusChip s={j.status} />
                    </span>
                    {j.status === "failed" && j.error && <span className="mt-1 block text-sm text-danger">{summary(j.error)}</span>}
                    {j.progress && j.status !== "done" && <span className="mt-0.5 block text-xs text-muted">{j.progress}</span>}
                    <Timing j={j} tick={tick} tz={tz} />
                  </span>
                  <span className="shrink-0 text-right text-xs text-muted">{fmt(j.finished_at || j.created_at, tz)}</span>
                </button>
                </div>
                {isOpen && (
                  <div className="space-y-3 border-t border-line bg-ink/[0.02] px-4 py-3 pl-14 text-sm">
                    <dl className="grid grid-cols-[140px_1fr] gap-x-3 gap-y-1">
                      <dt className="text-muted">Task</dt><dd><code className="text-xs">{j.kind}</code></dd>
                      <dt className="text-muted">Status</dt><dd><StatusChip s={j.status} /></dd>
                      <dt className="text-muted">Queued</dt><dd>{fmt(j.created_at, tz)}</dd>
                      {j.started_at && <><dt className="text-muted">{j.status === "running" ? "Running since" : "Last started"}</dt><dd>{fmt(j.started_at, tz)}</dd></>}
                      {j.finished_at && <><dt className="text-muted">Finished</dt><dd>{fmt(j.finished_at, tz)}</dd></>}
                      <dt className="text-muted">Attempts</dt><dd>{j.attempts} of {j.max_attempts} (waiting for the computer, a rate limit or the next run doesn't use one up)</dd>
                      <dt className="text-muted">Total running time</dt><dd>{dur(j.total_seconds !== null && j.status === "running" ? j.total_seconds + tick : j.total_seconds)}</dd>
                      {j.estimate_seconds && <><dt className="text-muted">Usually takes</dt><dd>{dur(j.estimate_seconds)} (the middle of this task's successful runs, last 2 weeks)</dd></>}
                    </dl>
                    {j.history.length > 0 && (
                      <div className="overflow-x-auto">
                        <p className="mb-1 text-muted">Every attempt</p>
                        <table className="w-full min-w-[640px] text-xs">
                          <thead className="text-left text-muted"><tr className="border-b border-line">
                            <th className="py-1 pr-3 font-medium">#</th><th className="py-1 pr-3 font-medium">Started</th><th className="py-1 pr-3 font-medium">Ended</th>
                            <th className="py-1 pr-3 text-right font-medium">Ran for</th><th className="py-1 pr-3 font-medium">How it ended</th><th className="py-1 font-medium">Details</th></tr></thead>
                          <tbody>
                            {j.history.map((h, i) => (
                              <tr key={i} className="border-b border-line/60 align-top">
                                <td className="py-1 pr-3 tabular-nums">{i + 1}</td>
                                <td className="whitespace-nowrap py-1 pr-3">{fmt(h.started, tz)}</td>
                                <td className="whitespace-nowrap py-1 pr-3">{fmt(h.ended, tz)}</td>
                                <td className="py-1 pr-3 text-right tabular-nums">{dur(h.seconds)}</td>
                                <td className={`whitespace-nowrap py-1 pr-3 font-medium ${OUTCOME_TONE[h.outcome] ?? ""}`}>{h.outcome}</td>
                                <td className="py-1 text-muted [overflow-wrap:anywhere]">{h.note ? summary(h.note) : ""}
                                  {h.steps && Object.keys(h.steps).length > 0 && (
                                    <div className="mt-0.5 flex flex-wrap gap-x-3 text-xs" title="Time spent on each kind of step in this attempt">
                                      {Object.entries(h.steps).map(([k, v]) => <span key={k}>{k}: <span className="tabular-nums text-ink">{dur(v.seconds)}</span>{v.count > 1 ? ` (${v.count}×)` : ""}</span>)}
                                    </div>)}</td>
                              </tr>
                            ))}
                            {j.status === "running" && (
                              <tr className="align-top"><td className="py-1 pr-3 tabular-nums">{j.history.length + 1}</td>
                                <td className="whitespace-nowrap py-1 pr-3">{fmt(j.started_at, tz)}</td><td className="py-1 pr-3 text-muted">running</td>
                                <td className="py-1 pr-3 text-right tabular-nums">{dur((j.elapsed_seconds ?? 0) + tick)}</td>
                                <td className="py-1 pr-3 font-medium text-blue-700">running now</td><td className="py-1 text-muted">{j.progress ?? ""}</td></tr>
                            )}
                          </tbody>
                          <tfoot><tr><td colSpan={3} className="pt-1 text-muted">Total</td>
                            <td className="pt-1 pr-3 text-right font-semibold tabular-nums">{dur(j.history.reduce((a, h) => a + h.seconds, 0) + (j.status === "running" ? (j.elapsed_seconds ?? 0) + tick : 0))}</td>
                            <td colSpan={2} className="pt-1 text-muted">{j.history.filter((h) => h.outcome === "worked").length} worked · {j.history.filter((h) => h.outcome.startsWith("failed")).length} failed · {j.history.filter((h) => h.outcome === "waited" || h.outcome === "continues in the next run").length} waited or carried on</td></tr></tfoot>
                        </table>
                      </div>
                    )}
                    {j.error && (
                      <div>
                        <p className="mb-1 text-muted">What went wrong</p>
                        <pre className="max-h-64 overflow-auto whitespace-pre-wrap rounded-lg border border-line bg-surface p-3 text-xs">{j.error}</pre>
                      </div>
                    )}
                    <div className="flex flex-wrap gap-2">
                      {j.link && (
                        <Link to={j.link}><Button variant="secondary"><ExternalLink size={14} /> Open what it was about</Button></Link>
                      )}
                      {(j.status === "failed" || j.status === "cancelled") && (
                        <Button variant="secondary" disabled={retry.isPending} onClick={() => retry.mutate(j.id)}>
                          <RotateCcw size={14} /> Retry
                        </Button>
                      )}
                    </div>
                    {retry.error && retry.variables === j.id && <Alert>{(retry.error as Error).message}</Alert>}
                  </div>
                )}
              </li>
            );
          })}
        </ul>
      )}
      {rows.length > 0 && (
        <ListFooter rows={rows} noun={["task", "tasks"]} total={cq.data?.shown_total}
          groups={[
            { label: "Status", counts: cq.data?.by_status, of: cq.data ? undefined : (j: Job) => j.status,
              names: Object.fromEntries(STATUSES.filter((x) => x.id).map((x) => [x.id, x.label])),
              order: ["failed", "running", "queued", "done", "cancelled"], tones: { failed: "danger", done: "good", running: "warn" } },
            { label: "Type", counts: cq.data?.by_kind, of: cq.data ? undefined : (j: Job) => j.label },
          ]} />
      )}
    </div>
  );
}
