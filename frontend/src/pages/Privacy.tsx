import { useEffect, useState, type FormEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, CheckCircle2, Download, ShieldCheck, Trash2 } from "lucide-react";
import { api, apiFile } from "../api/client";
import {
  Alert, Badge, Button, Card, EmptyState, Field, Input, Modal, PageHeader, Select, Spinner, Tabs, Textarea, Toggle, formatDate,
} from "../components/ui";
import { ListFooter } from "../components/ListFooter";

type Check = { key: string; ok: boolean; title: string; detail: string; rule: string };
type Retention = { private_messages_days: number; public_items_days: number; listening_days: number; notifications_days: number };
type Settings = { grievance: { name: string; email: string; phone: string }; notice: string; retention: Retention; sweep: boolean; mask_ai: boolean };
type Overview = {
  settings: Settings; last_sweep: { at: string; deleted: Record<string, number> } | null; default_notice: string; notice: string;
  checklist: Check[]; counts: { requests_open: number; requests_overdue: number; breaches_open: number; breaches_overdue: number };
  due_for_erasure: Record<string, number>; min_retention_days: number; kinds: Record<string, string>; data_types: string[];
  data_map: { what: string; data: string; protection: string; basis: string }[];
};
type Req = {
  id: string; kind: string; kind_label: string; status: string; subject: string; contact: string | null; details: string | null;
  outcome: string | null; received_at: string; due_at: string; closed_at: string | null; overdue: boolean; days_left: number | null;
  result: { erased?: Record<string, number>; erased_at?: string; exported_at?: string };
};
type Breach = {
  id: string; title: string; description: string; aware_at: string; status: string; people_affected: number | null;
  data_types: string[]; actions: string | null; steps: Record<string, string>; board_report_due: string; cert_in_due: string;
  board_report_overdue: boolean; cert_in_overdue: boolean; people_pending: boolean;
};
type Found = { names: string[]; private_messages: number; comments: number; our_replies: number; mentions: number; platforms: string[] };

const RETENTION_LABELS: [keyof Retention, string][] = [
  ["private_messages_days", "Private messages and replies"], ["public_items_days", "Public comments and mentions in the inbox"],
  ["listening_days", "Listening mentions"], ["notifications_days", "Notifications"],
];
const DUE_LABELS: Record<string, string> = {
  private_messages: "private messages", public_items: "comments", listening: "listening mentions", notifications: "notifications",
};

export default function Privacy() {
  const [tab, setTab] = useState<"overview" | "settings" | "requests" | "breaches">("overview");
  const q = useQuery({ queryKey: ["privacy"], queryFn: () => api<Overview>("/privacy") });
  const d = q.data;
  return (
    <div className="mx-auto max-w-5xl">
      <PageHeader title="Privacy (DPDP)" description="How the studio protects personal data under India's Digital Personal Data Protection Act, 2023 and Rules, 2025: encryption, masking, retention, people's requests and breaches." />
      {q.error && <Alert>{(q.error as Error).message}</Alert>}
      {!d ? <Spinner /> : (
        <>
          <div className="mb-5">
            <Tabs value={tab} onChange={setTab} items={[
              { id: "overview", label: "Overview" }, { id: "settings", label: "Settings" },
              { id: "requests", label: "Requests", count: d.counts.requests_open || undefined },
              { id: "breaches", label: "Breaches", count: d.counts.breaches_open || undefined },
            ]} />
          </div>
          {tab === "overview" && <OverviewTab d={d} />}
          {tab === "settings" && <SettingsTab d={d} />}
          {tab === "requests" && <RequestsTab kinds={d.kinds} />}
          {tab === "breaches" && <BreachesTab dataTypes={d.data_types} />}
        </>
      )}
    </div>
  );
}

function OverviewTab({ d }: { d: Overview }) {
  const done = d.checklist.filter((c) => c.ok).length;
  const due = Object.entries(d.due_for_erasure).filter(([, n]) => n > 0);
  return (
    <div className="space-y-5">
      <Card>
        <div className="mb-3 flex items-center justify-between">
          <h2 className="flex items-center gap-2 font-semibold"><ShieldCheck size={18} className="text-primary-600" /> Checklist</h2>
          <span className="text-sm text-muted">{done} of {d.checklist.length} in place</span>
        </div>
        <ul className="divide-y divide-line">
          {d.checklist.map((c) => (
            <li key={c.key} className="flex gap-3 py-3">
              {c.ok ? <CheckCircle2 size={18} className="mt-0.5 shrink-0 text-emerald-600" />
                : <AlertTriangle size={18} className="mt-0.5 shrink-0 text-amber-600" />}
              <div className="min-w-0">
                <div className="flex flex-wrap items-center gap-2"><span className="font-medium">{c.title}</span>
                  <span className="text-xs text-muted">{c.rule}</span></div>
                <p className="text-sm text-muted">{c.detail}</p>
              </div>
            </li>
          ))}
        </ul>
      </Card>
      <Card>
        <h2 className="mb-3 font-semibold">What the studio holds</h2>
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead><tr className="text-left text-xs text-muted"><th className="py-2 pr-3">Whose</th><th className="pr-3">What</th><th className="pr-3">Protection</th><th>Basis</th></tr></thead>
            <tbody className="divide-y divide-line">
              {d.data_map.map((r) => (
                <tr key={r.what}><td className="py-2 pr-3 font-medium">{r.what}</td><td className="pr-3">{r.data}</td><td className="pr-3">{r.protection}</td><td className="text-muted">{r.basis}</td></tr>
              ))}
            </tbody>
          </table>
        </div>
        <p className="mt-3 text-xs text-muted">The database (Neon) and file storage (Cloudflare R2) also encrypt everything on disk, and all traffic uses TLS.</p>
      </Card>
      <Card>
        <h2 className="mb-1 font-semibold">Retention</h2>
        {d.settings.sweep ? (
          <p className="text-sm text-muted">The daily sweep deletes personal data past its retention period.
            {d.last_sweep ? ` Last run ${formatDate(d.last_sweep.at)}: ${Object.entries(d.last_sweep.deleted).map(([k, n]) => `${n} ${DUE_LABELS[k] ?? k}`).join(", ")} deleted.` : " It hasn't run yet."}</p>
        ) : (
          <p className="text-sm text-muted">The sweep is off. {due.length ? `Switching it on would delete ${due.map(([k, n]) => `${n} ${DUE_LABELS[k] ?? k}`).join(", ")} past their retention period.` : "Nothing is past its retention period yet."} Turn it on in Settings.</p>
        )}
      </Card>
    </div>
  );
}

function SettingsTab({ d }: { d: Overview }) {
  const qc = useQueryClient();
  const [s, setS] = useState<Settings>(d.settings);
  useEffect(() => setS(d.settings), [d.settings]);
  const save = useMutation({
    mutationFn: () => api<Overview>("/privacy/settings", { method: "PUT", json: s }),
    onSuccess: (r) => qc.setQueryData(["privacy"], r),
  });
  const ret = (k: keyof Retention) => (e: { target: { value: string } }) => setS({ ...s, retention: { ...s.retention, [k]: Number(e.target.value) } });
  return (
    <form className="space-y-5" onSubmit={(e: FormEvent) => { e.preventDefault(); save.mutate(); }}>
      {save.error && <Alert>{(save.error as Error).message}</Alert>}
      {save.isSuccess && !save.isPending && <Alert tone="info">Saved.</Alert>}
      <Card>
        <h2 className="mb-1 font-semibold">Grievance officer</h2>
        <p className="mb-3 text-sm text-muted">The person who answers privacy questions and complaints. Shown with the privacy notice.</p>
        <div className="grid gap-4 sm:grid-cols-3">
          <Field label="Name"><Input maxLength={200} value={s.grievance.name} onChange={(e) => setS({ ...s, grievance: { ...s.grievance, name: e.target.value } })} /></Field>
          <Field label="E-mail"><Input type="email" maxLength={254} value={s.grievance.email} onChange={(e) => setS({ ...s, grievance: { ...s.grievance, email: e.target.value } })} /></Field>
          <Field label="Phone (optional)"><Input maxLength={40} value={s.grievance.phone} onChange={(e) => setS({ ...s, grievance: { ...s.grievance, phone: e.target.value } })} /></Field>
        </div>
      </Card>
      <Card>
        <h2 className="mb-1 font-semibold">Privacy notice</h2>
        <p className="mb-3 text-sm text-muted">Shown to everyone in the organization (and linked from your website if you like). Leave empty to use the standard text.</p>
        <Textarea rows={10} maxLength={8000} value={s.notice} placeholder={d.default_notice} onChange={(e) => setS({ ...s, notice: e.target.value })} />
      </Card>
      <Card>
        <h2 className="mb-1 font-semibold">Retention</h2>
        <p className="mb-3 text-sm text-muted">How long personal data is kept. The DPDP Rules require at least {d.min_retention_days} days. The activity log is never deleted.</p>
        <div className="grid gap-4 sm:grid-cols-2">
          {RETENTION_LABELS.map(([k, label]) => (
            <Field key={k} label={`${label} (days)`}><Input type="number" min={d.min_retention_days} max={3650} value={s.retention[k]} onChange={ret(k)} /></Field>
          ))}
        </div>
        <div className="mt-4"><Toggle checked={s.sweep} onChange={(v) => setS({ ...s, sweep: v })} label="Delete data past its retention period every day" /></div>
        {!d.settings.sweep && s.sweep && Object.values(d.due_for_erasure).some((n) => n > 0) && (
          <div className="mt-3"><Alert tone="warn">The first sweep deletes {Object.entries(d.due_for_erasure).filter(([, n]) => n > 0).map(([k, n]) => `${n} ${DUE_LABELS[k] ?? k}`).join(", ")}. This can't be undone.</Alert></div>
        )}
      </Card>
      <Card>
        <h2 className="mb-1 font-semibold">AI providers</h2>
        <div className="mt-2"><Toggle checked={s.mask_ai} onChange={(v) => setS({ ...s, mask_ai: v })} label="Mask e-mail addresses, phone numbers and ID numbers before text goes to an AI provider" /></div>
        <p className="mt-2 text-xs text-muted">Recommended. AI providers are data processors, mostly outside India; they don't need these to suggest a reply.</p>
      </Card>
      <div className="flex justify-end"><Button type="submit" disabled={save.isPending}>{save.isPending ? "Saving…" : "Save privacy settings"}</Button></div>
    </form>
  );
}

function RequestsTab({ kinds }: { kinds: Record<string, string> }) {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["privacy-requests"], queryFn: () => api<{ items: Req[] }>("/privacy/requests") });
  const [adding, setAdding] = useState(false);
  const [open, setOpen] = useState<Req | null>(null);
  const items = q.data?.items ?? [];
  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between">
        <p className="text-sm text-muted">Requests from people whose data you hold: a copy, a correction, erasure, a nominee or a grievance. Answer within 90 days.</p>
        <Button onClick={() => setAdding(true)}>Record a request</Button>
      </div>
      {q.isLoading ? <Spinner /> : items.length === 0 ? <EmptyState title="No requests yet" body="When someone asks about their data, record it here: the 90-day clock starts from when you received it." /> : (<>
        <Card className="p-0">
          <ul className="divide-y divide-line">
            {items.map((r) => (
              <li key={r.id}>
                <button className="flex w-full items-center gap-3 px-4 py-3 text-left hover:bg-slate-50" onClick={() => setOpen(r)}>
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-2"><span className="font-medium">{r.subject}</span><Badge>{r.kind_label}</Badge></div>
                    <div className="text-xs text-muted">Received {formatDate(r.received_at)}{r.status === "open" ? ` · due ${formatDate(r.due_at)}` : r.closed_at ? ` · closed ${formatDate(r.closed_at)}` : ""}</div>
                  </div>
                  {r.status === "open" ? (r.overdue ? <Badge tone="danger">Overdue</Badge> : <Badge tone="brand">{r.days_left} days left</Badge>)
                    : <Badge>{r.status === "done" ? "Done" : "Rejected"}</Badge>}
                </button>
              </li>
            ))}
          </ul>
        </Card>
        <ListFooter rows={items} noun={["request", "requests"]} groups={[
          { label: "Status", of: (r) => (r.status === "open" ? (r.overdue ? "overdue" : "open") : r.status), tones: { overdue: "danger", done: "good" } },
          { label: "Kind", of: (r) => r.kind_label },
        ]} /></>
      )}
      {adding && <NewRequest kinds={kinds} onClose={() => setAdding(false)} onDone={(r) => { setAdding(false); setOpen(r); qc.invalidateQueries({ queryKey: ["privacy-requests"] }); qc.invalidateQueries({ queryKey: ["privacy"] }); }} />}
      {open && <HandleRequest req={open} onClose={() => setOpen(null)} />}
    </div>
  );
}

function NewRequest({ kinds, onClose, onDone }: { kinds: Record<string, string>; onClose: () => void; onDone: (r: Req) => void }) {
  const [f, setF] = useState({ kind: "access", subject: "", contact: "", details: "", received_at: "" });
  const add = useMutation({
    mutationFn: () => api<Req>("/privacy/requests", { method: "POST", json: { ...f, received_at: f.received_at ? new Date(f.received_at).toISOString() : null } }),
    onSuccess: onDone,
  });
  return (
    <Modal title="Record a privacy request" onClose={onClose}>
      <form className="space-y-4" onSubmit={(e: FormEvent) => { e.preventDefault(); add.mutate(); }}>
        {add.error && <Alert>{(add.error as Error).message}</Alert>}
        <Field label="What they ask"><Select value={f.kind} onChange={(e) => setF({ ...f, kind: e.target.value })}>
          {Object.entries(kinds).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</Select></Field>
        <Field label="Who (name, handle or profile link)"><Input required maxLength={300} value={f.subject} onChange={(e) => setF({ ...f, subject: e.target.value })} /></Field>
        <Field label="How to reach them"><Input maxLength={300} value={f.contact} onChange={(e) => setF({ ...f, contact: e.target.value })} placeholder="E-mail or phone" /></Field>
        <Field label="Details"><Textarea rows={3} maxLength={8000} value={f.details} onChange={(e) => setF({ ...f, details: e.target.value })} /></Field>
        <Field label="Received (optional, default now)"><Input type="datetime-local" value={f.received_at} onChange={(e) => setF({ ...f, received_at: e.target.value })} /></Field>
        <p className="text-xs text-muted">Stored encrypted.</p>
        <div className="flex justify-end gap-2"><Button type="button" variant="secondary" onClick={onClose}>Cancel</Button>
          <Button type="submit" disabled={add.isPending || !f.subject.trim()}>Record</Button></div>
      </form>
    </Modal>
  );
}

function HandleRequest({ req, onClose }: { req: Req; onClose: () => void }) {
  const qc = useQueryClient();
  const [r, setR] = useState(req);
  const [query, setQuery] = useState(req.subject);
  const [found, setFound] = useState<Found | null>(null);
  const [outcome, setOutcome] = useState(req.outcome ?? "");
  const [confirm, setConfirm] = useState(false);
  const refresh = () => { qc.invalidateQueries({ queryKey: ["privacy-requests"] }); qc.invalidateQueries({ queryKey: ["privacy"] }); };
  const find = useMutation({ mutationFn: () => api<Found>(`/privacy/requests/${r.id}/find`, { method: "POST", json: { query } }), onSuccess: setFound });
  const exp = useMutation({
    mutationFn: () => apiFile(`/privacy/requests/${r.id}/export`, { query }),
    onSuccess: ({ blob, filename }) => {
      const url = URL.createObjectURL(blob); const a = document.createElement("a"); a.href = url; a.download = filename || "personal-data.json"; a.click(); URL.revokeObjectURL(url);
      refresh();
    },
  });
  const erase = useMutation({
    mutationFn: () => api<{ erased: Record<string, number>; request: Req }>(`/privacy/requests/${r.id}/erase`, { method: "POST", json: { query, confirm: true } }),
    onSuccess: (x) => { setR(x.request); setConfirm(false); find.mutate(); refresh(); },
  });
  const close = useMutation({
    mutationFn: (status: string) => api<Req>(`/privacy/requests/${r.id}`, { method: "PUT", json: { status, outcome } }),
    onSuccess: (x) => { setR(x); refresh(); },
  });
  const err = find.error || exp.error || erase.error || close.error;
  const total = found ? found.private_messages + found.comments + found.our_replies + found.mentions : 0;
  return (
    <Modal title={`${r.kind_label}: ${r.subject}`} onClose={onClose} wide>
      <div className="space-y-4">
        {err && <Alert>{(err as Error).message}</Alert>}
        <div className="text-sm text-muted">Received {formatDate(r.received_at)} · {r.status === "open" ? (r.overdue ? "overdue" : `due ${formatDate(r.due_at)}`) : `closed ${formatDate(r.closed_at)}`}
          {r.contact ? ` · ${r.contact}` : ""}</div>
        {r.details && <p className="whitespace-pre-wrap rounded-lg bg-slate-50 p-3 text-sm">{r.details}</p>}
        <Card>
          <h3 className="mb-2 font-medium">Their data</h3>
          <form className="flex gap-2" onSubmit={(e: FormEvent) => { e.preventDefault(); find.mutate(); }}>
            <Input value={query} minLength={3} maxLength={300} onChange={(e) => { setQuery(e.target.value); setFound(null); }} placeholder="Name, handle or profile link" />
            <Button type="submit" variant="secondary" disabled={find.isPending || query.trim().length < 3}>Find</Button>
          </form>
          {found && (
            <div className="mt-3 space-y-3 text-sm">
              <p>{total ? <>Found <b>{found.private_messages}</b> private messages, <b>{found.comments}</b> comments, <b>{found.our_replies}</b> of our replies and <b>{found.mentions}</b> mentions{found.platforms.length ? ` on ${found.platforms.join(", ")}` : ""}{found.names.length ? `, as ${found.names.join(", ")}` : ""}.</> : "Nothing found for that search."}</p>
              {total > 0 && (
                <div className="flex flex-wrap gap-2">
                  <Button variant="secondary" onClick={() => exp.mutate()} disabled={exp.isPending}><Download size={15} /> Download a copy</Button>
                  {!confirm ? <Button variant="danger" onClick={() => setConfirm(true)}><Trash2 size={15} /> Erase all of it</Button> : (
                    <div className="flex items-center gap-2 rounded-lg bg-red-50 px-3 py-2">
                      <span>Delete these {total} items for good? They won't be collected again.</span>
                      <Button variant="danger" onClick={() => erase.mutate()} disabled={erase.isPending}>{erase.isPending ? "Erasing…" : "Yes, erase"}</Button>
                      <Button variant="secondary" onClick={() => setConfirm(false)}>Cancel</Button>
                    </div>
                  )}
                </div>
              )}
              <p className="text-xs text-muted">Check the names before erasing: the search matches part of a name, handle or link.</p>
            </div>
          )}
          {r.result.erased && <p className="mt-3 text-sm text-emerald-700">Erased {formatDate(r.result.erased_at ?? null)}: {Object.entries(r.result.erased).map(([k, n]) => `${n} ${k.replace("_", " ")}`).join(", ")}.</p>}
        </Card>
        <Field label="What you did / your answer"><Textarea rows={3} value={outcome} maxLength={8000} onChange={(e) => setOutcome(e.target.value)} /></Field>
        <div className="flex flex-wrap justify-end gap-2">
          {r.status === "open" ? (
            <>
              <Button variant="secondary" onClick={() => close.mutate("rejected")} disabled={close.isPending}>Reject</Button>
              <Button onClick={() => close.mutate("done")} disabled={close.isPending}>Mark done</Button>
            </>
          ) : <Button variant="secondary" onClick={() => close.mutate("open")} disabled={close.isPending}>Reopen</Button>}
        </div>
      </div>
    </Modal>
  );
}

const STEPS: [string, string][] = [
  ["cert_in", "Reported to CERT-In (within 6 hours)"], ["board_initial", "Told the Data Protection Board (without delay)"],
  ["people", "Told the people affected (without delay)"], ["board_report", "Detailed report to the Board (within 72 hours)"],
];

function BreachesTab({ dataTypes }: { dataTypes: string[] }) {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["privacy-breaches"], queryFn: () => api<{ items: Breach[] }>("/privacy/breaches") });
  const [adding, setAdding] = useState(false);
  const step = useMutation({
    mutationFn: ({ id, step, done, status }: { id: string; step?: string; done?: boolean; status?: string }) =>
      api<Breach>(`/privacy/breaches/${id}`, { method: "PUT", json: { step, step_done: done ?? true, status } }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["privacy-breaches"] }); qc.invalidateQueries({ queryKey: ["privacy"] }); },
  });
  const items = q.data?.items ?? [];
  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between">
        <p className="text-sm text-muted">Record any personal data breach as soon as you know of it: the clock for the reports starts then.</p>
        <Button variant="danger" onClick={() => setAdding(true)}><AlertTriangle size={15} /> Record a breach</Button>
      </div>
      {step.error && <Alert>{(step.error as Error).message}</Alert>}
      {q.isLoading ? <Spinner /> : items.length === 0 ? <EmptyState title="No breaches recorded" body="Good. If one happens, record it here straight away." /> : items.map((b) => (
        <Card key={b.id}>
          <div className="flex flex-wrap items-start justify-between gap-2">
            <div>
              <h3 className="font-semibold">{b.title}</h3>
              <p className="text-xs text-muted">Known since {formatDate(b.aware_at)} · report due {formatDate(b.board_report_due)}{b.people_affected != null ? ` · ${b.people_affected} people` : ""}</p>
            </div>
            <div className="flex items-center gap-2">
              {b.board_report_overdue && <Badge tone="danger">72-hour report overdue</Badge>}
              <Select value={b.status} onChange={(e) => step.mutate({ id: b.id, status: e.target.value })}>
                <option value="open">Open</option><option value="reported">Reported</option><option value="closed">Closed</option>
              </Select>
            </div>
          </div>
          {b.description && <p className="mt-2 whitespace-pre-wrap text-sm">{b.description}</p>}
          {b.data_types.length > 0 && <div className="mt-2 flex flex-wrap gap-1">{b.data_types.map((t) => <Badge key={t}>{t}</Badge>)}</div>}
          <ul className="mt-3 space-y-1.5">
            {STEPS.map(([k, label]) => (
              <li key={k} className="flex items-center gap-2 text-sm">
                <input type="checkbox" checked={!!b.steps[k]} onChange={(e) => step.mutate({ id: b.id, step: k, done: e.target.checked })} />
                <span>{label}</span>{b.steps[k] && <span className="text-xs text-muted">{formatDate(b.steps[k])}</span>}
                {k === "cert_in" && b.cert_in_overdue && <span className="text-xs text-red-700">overdue</span>}
              </li>
            ))}
          </ul>
          {b.actions && <p className="mt-2 text-sm text-muted">Actions: {b.actions}</p>}
        </Card>
      ))}
      {adding && <NewBreach dataTypes={dataTypes} onClose={() => setAdding(false)} onDone={() => { setAdding(false); qc.invalidateQueries({ queryKey: ["privacy-breaches"] }); qc.invalidateQueries({ queryKey: ["privacy"] }); }} />}
    </div>
  );
}

function NewBreach({ dataTypes, onClose, onDone }: { dataTypes: string[]; onClose: () => void; onDone: () => void }) {
  const [f, setF] = useState({ title: "", description: "", aware_at: "", people_affected: "", data_types: [] as string[], actions: "" });
  const add = useMutation({
    mutationFn: () => api<Breach>("/privacy/breaches", { method: "POST", json: {
      ...f, aware_at: f.aware_at ? new Date(f.aware_at).toISOString() : null,
      people_affected: f.people_affected === "" ? null : Number(f.people_affected),
    } }),
    onSuccess: onDone,
  });
  const toggle = (t: string) => setF({ ...f, data_types: f.data_types.includes(t) ? f.data_types.filter((x) => x !== t) : [...f.data_types, t] });
  return (
    <Modal title="Record a personal data breach" onClose={onClose} wide>
      <form className="space-y-4" onSubmit={(e: FormEvent) => { e.preventDefault(); add.mutate(); }}>
        {add.error && <Alert>{(add.error as Error).message}</Alert>}
        <Field label="What happened (short)"><Input required maxLength={300} value={f.title} onChange={(e) => setF({ ...f, title: e.target.value })} /></Field>
        <Field label="Details: nature, extent, timing and location"><Textarea rows={4} maxLength={8000} value={f.description} onChange={(e) => setF({ ...f, description: e.target.value })} /></Field>
        <div className="grid gap-4 sm:grid-cols-2">
          <Field label="When you became aware (default now)"><Input type="datetime-local" value={f.aware_at} onChange={(e) => setF({ ...f, aware_at: e.target.value })} /></Field>
          <Field label="People affected (if known)"><Input type="number" min={0} value={f.people_affected} onChange={(e) => setF({ ...f, people_affected: e.target.value })} /></Field>
        </div>
        <Field label="Data involved">
          <div className="flex flex-wrap gap-2">{dataTypes.map((t) => (
            <label key={t} className="flex items-center gap-1.5 text-sm"><input type="checkbox" checked={f.data_types.includes(t)} onChange={() => toggle(t)} />{t}</label>
          ))}</div>
        </Field>
        <Field label="Containment and next steps"><Textarea rows={3} maxLength={8000} value={f.actions} onChange={(e) => setF({ ...f, actions: e.target.value })} /></Field>
        <div className="flex justify-end gap-2"><Button type="button" variant="secondary" onClick={onClose}>Cancel</Button>
          <Button type="submit" variant="danger" disabled={add.isPending || !f.title.trim()}>Record</Button></div>
      </form>
    </Modal>
  );
}
