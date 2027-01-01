// Every video waiting to be made, in order, the one being made now, and the ones that failed recently (a failed
// video never stops the line: the next one starts).
import { Link } from "react-router-dom";
import { useMutation, useQuery } from "@tanstack/react-query";
import { AlertTriangle, ArrowDown, ArrowUp, ChevronsDown, ChevronsUp, Clapperboard, Loader2, Pause, Play, RotateCcw, Square } from "lucide-react";
import { api } from "../api/client";
import { PlatformLogo } from "../components/PlatformLogo";
import { Alert, Badge, Button, Card, EmptyState, PageHeader, Spinner } from "../components/ui";
import { ListFooter } from "../components/ListFooter";

type Row = { job_id: string; post_id: string; title: string | null; platform: string; account: string | null; lang: string | null;
  kind: string; link: string; progress: string | null; queued_at: string; run_after: string | null; attempts: number;
  error: string | null; finished_at: string | null; position?: number; paused?: boolean };
type Queue = { making: Row[]; waiting: Row[]; failed: Row[]; note: string; paused_all: boolean; can_control: boolean };

const LANG: Record<string, string> = { en: "English", hi: "Hindi" };
const when = (s: string | null) => (s ? new Date(s).toLocaleString("en-IN", { dateStyle: "medium", timeStyle: "short" }) : "");

function Line({ r, children, tools }: { r: Row; children?: React.ReactNode; tools?: React.ReactNode }) {
  return (
    <li className={`flex flex-wrap items-start gap-3 py-2.5 ${r.paused ? "opacity-60" : ""}`}>
      {typeof r.position === "number" && <span className="w-8 shrink-0 text-right font-mono text-sm text-muted">{r.position}</span>}
      <PlatformLogo platform={r.platform} size={18} />
      <div className="min-w-0 flex-1">
        <Link to={r.link} className="font-medium hover:underline">{r.title || "Untitled video"}</Link>
        <div className="mt-0.5 flex flex-wrap items-center gap-1.5 text-xs text-muted">
          <Badge>{r.kind}</Badge>{r.lang && <Badge>{LANG[r.lang] ?? r.lang}</Badge>}
          {r.account && <span>{r.account}</span>}<span>· queued {when(r.queued_at)}</span>
          {r.attempts > 1 && <span>· try {r.attempts}</span>}
          {r.paused && <Badge tone="accent">Paused</Badge>}
        </div>
        {children}
      </div>
      {tools && <div className="flex shrink-0 flex-wrap gap-1">{tools}</div>}
    </li>
  );
}

export default function VideoQueue() {
  const q = useQuery({ queryKey: ["video-queue"], queryFn: () => api<Queue>("/jobs/video-queue"), refetchInterval: 15000 });
  const act = useMutation({ mutationFn: (b: { action: string; job_id: string }) => api<{ message?: string }>("/jobs/video-queue/action", { method: "POST", json: b }),
    onSuccess: () => q.refetch() });
  const pauseAll = useMutation({ mutationFn: (paused: boolean) => api("/jobs/video-queue/pause", { method: "POST", json: { paused } }),
    onSuccess: () => q.refetch() });
  const T = ({ r, a, title, icon }: { r: Row; a: string; title: string; icon: React.ReactNode }) => (
    <Button variant="ghost" className="h-7 px-1.5" title={title} disabled={act.isPending}
      onClick={() => { if (a !== "stop" || confirm(`Stop “${r.title}”? It's taken out of the line; you can make it later with Re-create.`)) act.mutate({ action: a, job_id: r.job_id }); }}>{icon}</Button>);
  if (q.isLoading) return <Spinner />;
  const d = q.data;
  if (!d) return <EmptyState title="Couldn't load the video queue" body={(q.error as Error)?.message ?? ""} />;
  return (
    <div className="space-y-4">
      <PageHeader title="Video queue" description={d.note}
        action={d.can_control && (
          <Button variant={d.paused_all ? "primary" : "secondary"} disabled={pauseAll.isPending} onClick={() => pauseAll.mutate(!d.paused_all)}>
            {d.paused_all ? <><Play size={15} /> Resume the queue</> : <><Pause size={15} /> Pause the queue</>}
          </Button>)} />
      {d.paused_all && <Alert tone="warn">The queue is paused: no new video starts until you resume it (the one being made now finishes).</Alert>}
      {(act.error || pauseAll.error) && <Alert>{((act.error || pauseAll.error) as Error).message}</Alert>}
      {act.data?.message && <Alert tone="info">{act.data.message}</Alert>}
      <Card className="p-4">
        <div className="flex items-center gap-2 font-semibold"><Loader2 size={16} className={d.making.length ? "animate-spin" : ""} /> Being made now</div>
        {d.making.length === 0 ? <p className="mt-2 text-sm text-muted">Nothing right now{d.waiting.length ? ": the next one starts on the next run." : "."}</p> : (
          <ul className="divide-y divide-line">{d.making.map((r) => <Line key={r.job_id} r={r}>{r.progress && <p className="mt-1 text-xs text-primary-700">{r.progress}</p>}</Line>)}</ul>
        )}
      </Card>
      <Card className="p-4">
        <div className="flex items-center gap-2 font-semibold"><Clapperboard size={16} /> Waiting in line ({d.waiting.length})</div>
        {d.waiting.length === 0 ? <p className="mt-2 text-sm text-muted">No videos waiting.</p> : (
          <ul className="divide-y divide-line">{d.waiting.map((r) => (
            <Line key={r.job_id} r={r} tools={d.can_control && <>
              <Button variant="secondary" className="h-7 px-2 text-xs" title="Start making this video now" disabled={act.isPending}
                onClick={() => act.mutate({ action: "now", job_id: r.job_id })}><Play size={13} /> Make now</Button>
              <T r={r} a="top" title="Move to the front of the line" icon={<ChevronsUp size={15} />} />
              <T r={r} a="up" title="Move up" icon={<ArrowUp size={15} />} />
              <T r={r} a="down" title="Move down" icon={<ArrowDown size={15} />} />
              <T r={r} a="bottom" title="Move to the end" icon={<ChevronsDown size={15} />} />
              {r.paused ? <T r={r} a="resume" title="Resume" icon={<Play size={15} />} /> : <T r={r} a="pause" title="Pause (keeps its place, skipped until resumed)" icon={<Pause size={15} />} />}
              <T r={r} a="stop" title="Stop (take it out of the line)" icon={<Square size={15} />} />
            </>}>{r.progress && <p className="mt-1 text-xs text-muted">{r.progress}</p>}</Line>))}</ul>
        )}
      </Card>
      {d.failed.length > 0 && (
        <Card className="p-4">
          <div className="flex items-center gap-2 font-semibold text-red-700"><AlertTriangle size={16} /> Failed in the last 24 hours ({d.failed.length})</div>
          <p className="mt-1 text-xs text-muted">A failed video doesn't stop the line: the next one starts. Open it to see why and make it again.</p>
          <ul className="divide-y divide-line">{d.failed.map((r) => <Line key={r.job_id} r={r}
            tools={d.can_control && <Button variant="secondary" className="h-7 px-2 text-xs" disabled={act.isPending} onClick={() => act.mutate({ action: "retry", job_id: r.job_id })}><RotateCcw size={13} /> Make again</Button>}>{r.error && <p className="mt-1 text-xs text-red-700">{r.error.slice(0, 300)}</p>}<p className="text-xs text-muted">failed {when(r.finished_at)}</p></Line>)}</ul>
        </Card>
      )}
      <ListFooter rows={[...d.making.map((r) => ({ ...r, state: "being made" })), ...d.waiting.map((r) => ({ ...r, state: r.paused ? "paused" : "waiting" })),
        ...d.failed.map((r) => ({ ...r, state: "failed (24 h)" }))]} noun={["video", "videos"]} groups={[
        { label: "State", of: (r) => r.state, order: ["being made", "waiting", "paused", "failed (24 h)"], tones: { "being made": "warn", "failed (24 h)": "danger", paused: "warn" } },
        { label: "Kind", of: (r) => r.kind },
        { label: "Platform", of: (r) => r.platform },
      ]} />
    </div>
  );
}
