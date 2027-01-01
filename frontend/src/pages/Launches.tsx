import { useMemo, useState, type FormEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CalendarDays, Check, Copy, ExternalLink, Mail, RefreshCw, Rocket, Star, Trash2 } from "lucide-react";
import { api } from "../api/client";
import { useAuth } from "../auth/AuthContext";
import {
  Alert, Badge, Button, Card, EmptyState, Field, Input, Modal, PageHeader, Select, Spinner, Tabs, Textarea, formatDate,
} from "../components/ui";
import { ListFooter } from "../components/ListFooter";

type PlatformInfo = {
  id: string; name: string; kind: string; kind_label: string; url: string; submit_url: string; timing: string;
  per: string; ai_only: boolean; color: string; fields: { key: string; label: string; max: number }[]; guide: string; tips: string[];
};
type Subject = { kind: "product" | "offering"; name: string; url: string | null; ai: boolean; group: string };
type LaunchItem = {
  id: string; platform: string; platform_name: string; kind: string; color: string; subject_kind: string; subject: string;
  status: "planned" | "writing" | "ready" | "submitted" | "skipped"; planned_for: string | null; due: boolean;
  copy: Record<string, string>; link: string | null; listing_url: string | null; submitted_at: string | null;
  metrics: { score?: number; comments?: number; checked_at?: string; by_hand?: boolean }; notes: string | null; error: string | null;
  submit_url: string; timing: string; tips: string[];
};
type Reviews = { g2_url?: string; trustpilot_url?: string; domain?: string; g2_link: string | null; trustpilot_link: string | null };
type Data = { platforms: PlatformInfo[]; kinds: Record<string, string>; subjects: Subject[]; launches: LaunchItem[]; reviews: Reviews };
type Invite = { id: string; platform: string; name: string | null; email: string; subject: string | null; status: string; sent_at: string | null; error: string | null };

const KEY = ["launches"];
const STATUS: Record<string, [string, "brand" | "danger" | undefined]> = {
  planned: ["Planned", undefined], writing: ["Writing…", "brand"], ready: ["Ready to submit", "brand"],
  submitted: ["Submitted", undefined], skipped: ["Skipped", undefined],
};

function Mark({ name, color }: { name: string; color: string }) {
  const letters = name.replace(/[^A-Za-z0-9 ]/g, "").split(" ").filter(Boolean).slice(0, 2).map((w) => w[0]).join("").toUpperCase();
  return <span className="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-lg text-xs font-bold text-white" style={{ background: `#${color}` }}>{letters}</span>;
}

export default function Launches() {
  const { can } = useAuth();
  const canEdit = can("content.create");
  const [tab, setTab] = useState<"plan" | "reviews" | "sites">("plan");
  const q = useQuery({
    queryKey: KEY, queryFn: () => api<Data>("/launches"),
    refetchInterval: (query) => ((query.state.data as Data | undefined)?.launches.some((l) => l.status === "writing") ? 5000 : false),
  });
  const d = q.data;
  return (
    <div className="space-y-6">
      <PageHeader title="Launches"
        description="List your products and offerings on launch sites, communities, directories and review sites. The studio writes each listing to the site's rules, plans the dates, reminds you on the day and tracks the result. You press submit: these sites don't allow posting by apps or bots." />
      {q.error && <Alert>{(q.error as Error).message}</Alert>}
      {!d ? <Spinner /> : (
        <>
          <Tabs value={tab} onChange={setTab} items={[
            { id: "plan", label: "Launch plan", count: d.launches.filter((l) => l.due).length || undefined },
            { id: "reviews", label: "Reviews" }, { id: "sites", label: "Sites and rules" },
          ]} />
          {tab === "plan" && <PlanTab d={d} canEdit={canEdit} />}
          {tab === "reviews" && <ReviewsTab d={d} canEdit={canEdit} />}
          {tab === "sites" && <SitesTab d={d} />}
        </>
      )}
    </div>
  );
}

// ------------------------------------------------------------------ plan
function PlanTab({ d, canEdit }: { d: Data; canEdit: boolean }) {
  const [planning, setPlanning] = useState(false);
  const [open, setOpen] = useState<string | null>(null);
  const [show, setShow] = useState<"upcoming" | "submitted" | "all">("upcoming");
  const items = d.launches.filter((l) => show === "all" ? true : show === "submitted" ? l.status === "submitted" : l.status !== "submitted" && l.status !== "skipped");
  const byDate = useMemo(() => {
    const m = new Map<string, LaunchItem[]>();
    for (const l of items) { const k = l.planned_for ?? "Not scheduled"; m.set(k, [...(m.get(k) ?? []), l]); }
    return [...m.entries()];
  }, [items]);
  const current = d.launches.find((l) => l.id === open) ?? null;
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex gap-1.5">
          {(["upcoming", "submitted", "all"] as const).map((s) => (
            <button key={s} onClick={() => setShow(s)} className={`rounded-full border px-3 py-1 text-xs ${show === s ? "border-primary-500 bg-primary-50 font-semibold text-primary-800" : "border-line text-muted hover:text-ink"}`}>
              {s === "upcoming" ? "To do" : s === "submitted" ? "Submitted" : "All"} · {d.launches.filter((l) => s === "all" ? true : s === "submitted" ? l.status === "submitted" : l.status !== "submitted" && l.status !== "skipped").length}
            </button>
          ))}
        </div>
        {canEdit && <Button onClick={() => setPlanning(true)} disabled={!d.subjects.length}><Rocket size={16} /> Plan a launch</Button>}
      </div>
      {!d.subjects.length && <Alert tone="info">Add a product in My Products or find your offerings in My Offerings first: launches are planned for them.</Alert>}
      {items.length === 0 ? (
        <EmptyState title={show === "submitted" ? "Nothing submitted yet" : "No launches planned"}
          body="Plan a launch: choose a product or offering and the sites, and the studio writes every listing and spreads the dates."
          action={canEdit && d.subjects.length > 0 && <Button onClick={() => setPlanning(true)}><Rocket size={16} /> Plan a launch</Button>} />
      ) : byDate.map(([day, list]) => (
        <div key={day}>
          <h3 className="mb-2 flex items-center gap-2 text-sm font-semibold text-muted"><CalendarDays size={15} />
            {day === "Not scheduled" ? day : new Date(day + "T00:00:00").toLocaleDateString(undefined, { weekday: "long", day: "numeric", month: "short", year: "numeric" })}
          </h3>
          <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
            {list.map((l) => (
              <button key={l.id} onClick={() => setOpen(l.id)} className="flex flex-col rounded-xl border border-line bg-surface p-4 text-left shadow-sm transition hover:-translate-y-0.5 hover:border-primary-300 hover:shadow-md">
                <div className="flex items-center gap-2.5">
                  <Mark name={l.platform_name} color={l.color} />
                  <div className="min-w-0 flex-1"><div className="truncate font-semibold">{l.platform_name}</div><div className="truncate text-xs text-muted">{l.subject}</div></div>
                </div>
                <div className="mt-3 flex flex-wrap items-center gap-1.5">
                  <Badge tone={STATUS[l.status]?.[1]}>{STATUS[l.status]?.[0] ?? l.status}</Badge>
                  {l.due && <Badge tone="danger">Due</Badge>}
                  {l.status === "submitted" && l.metrics.score != null && <span className="text-xs text-muted">{l.metrics.score} points · {l.metrics.comments ?? 0} comments</span>}
                </div>
                {l.error && <p className="mt-2 line-clamp-2 text-xs text-danger">{l.error}</p>}
              </button>
            ))}
          </div>
        </div>
      ))}
      <ListFooter rows={items} total={show === "all" ? undefined : d.launches.length} noun={["launch", "launches"]} groups={[
        { label: "Status", of: (l) => STATUS[l.status]?.[0] ?? l.status },
        { label: "Due", of: (l) => (l.due ? "due now" : null), tones: { "due now": "danger" } },
        { label: "Site", of: (l) => l.platform_name },
      ]} />
      {planning && <PlanModal d={d} onClose={() => setPlanning(false)} />}
      {current && <LaunchModal l={current} canEdit={canEdit} onClose={() => setOpen(null)} />}
    </div>
  );
}

function PlanModal({ d, onClose }: { d: Data; onClose: () => void }) {
  const qc = useQueryClient();
  const [subject, setSubject] = useState(`${d.subjects[0]?.kind}|${d.subjects[0]?.name}`);
  const [kind, name] = subject.split(/\|(.*)/s) as [Subject["kind"], string];
  const sub = d.subjects.find((s) => s.kind === kind && s.name === name);
  const usable = d.platforms.filter((p) => !p.ai_only || sub?.ai || kind === "product");
  const [picked, setPicked] = useState<string[]>(["producthunt", "hackernews", "reddit", "indiehackers", "peerlist", "betalist", "uneed", "fazier", "microlaunch"]);
  const [start, setStart] = useState(new Date().toISOString().slice(0, 10));
  const toggle = (id: string) => setPicked(picked.includes(id) ? picked.filter((x) => x !== id) : [...picked, id]);
  const plan = useMutation({
    mutationFn: () => api<{ created: LaunchItem[]; message: string | null }>("/launches/plan", { method: "POST", json: {
      subject_kind: kind, subject: name, platforms: picked.filter((p) => usable.some((u) => u.id === p)), start } }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: KEY }); onClose(); },
  });
  const groups = Object.entries(d.kinds).map(([k, label]) => [label, usable.filter((p) => p.kind === k)] as const).filter(([, ps]) => ps.length);
  return (
    <Modal title="Plan a launch" onClose={onClose} wide>
      <form className="space-y-4" onSubmit={(e: FormEvent) => { e.preventDefault(); plan.mutate(); }}>
        {plan.error && <Alert>{(plan.error as Error).message}</Alert>}
        <div className="grid gap-4 sm:grid-cols-2">
          <Field label="What to launch">
            <Select value={subject} onChange={(e) => setSubject(e.target.value)}>
              {["My Products", ...new Set(d.subjects.filter((s) => s.kind === "offering").map((s) => s.group))].map((g) => (
                <optgroup key={g} label={g}>
                  {d.subjects.filter((s) => (g === "My Products" ? s.kind === "product" : s.kind === "offering" && s.group === g)).map((s) => (
                    <option key={`${s.kind}|${s.name}`} value={`${s.kind}|${s.name}`}>{s.name}</option>
                  ))}
                </optgroup>
              ))}
            </Select>
          </Field>
          <Field label="Start" hint="Product Hunt goes at least a week later, on a Tuesday–Thursday; Show HN two days after."><Input type="date" value={start} onChange={(e) => setStart(e.target.value)} /></Field>
        </div>
        {groups.map(([label, ps]) => (
          <div key={label}>
            <div className="mb-1.5 text-sm font-medium">{label}</div>
            <div className="grid gap-1.5 sm:grid-cols-2">
              {ps.map((p) => (
                <label key={p.id} className="flex cursor-pointer items-start gap-2 rounded-lg border border-line p-2 text-sm hover:bg-slate-50">
                  <input type="checkbox" className="mt-1" checked={picked.includes(p.id)} onChange={() => toggle(p.id)} />
                  <span><span className="font-medium">{p.name}</span>{p.per === "company" && <span className="text-xs text-muted"> · company profile</span>}<br /><span className="text-xs text-muted">{p.timing}</span></span>
                </label>
              ))}
            </div>
          </div>
        ))}
        <p className="text-xs text-muted">The AI writes each listing in the background from what the studio knows about it. You review, copy and submit on each site.</p>
        <div className="flex justify-end gap-2"><Button type="button" variant="secondary" onClick={onClose}>Cancel</Button>
          <Button type="submit" disabled={plan.isPending || !picked.length}>{plan.isPending ? "Planning…" : `Plan ${picked.filter((p) => usable.some((u) => u.id === p)).length} listings`}</Button></div>
      </form>
    </Modal>
  );
}

function CopyField({ label, value, max, onChange, disabled }: { label: string; value: string; max: number; onChange: (v: string) => void; disabled: boolean }) {
  const [copied, setCopied] = useState(false);
  const long = max > 160;
  return (
    <div>
      <div className="mb-1 flex items-center justify-between gap-2 text-sm font-medium">
        <span>{label}</span>
        <span className="flex items-center gap-2 text-xs font-normal text-muted">{value.length}/{max}
          <button type="button" className="inline-flex items-center gap-1 text-primary-700 hover:underline" onClick={async () => { try { await navigator.clipboard.writeText(value); setCopied(true); setTimeout(() => setCopied(false), 2000); } catch { /* blocked */ } }}>
            {copied ? <Check size={13} /> : <Copy size={13} />}{copied ? "Copied" : "Copy"}</button></span>
      </div>
      {long ? <Textarea rows={Math.min(10, Math.max(3, Math.ceil(value.length / 90)))} maxLength={max} value={value} disabled={disabled} onChange={(e) => onChange(e.target.value)} />
        : <Input maxLength={max} value={value} disabled={disabled} onChange={(e) => onChange(e.target.value)} />}
    </div>
  );
}

function LaunchModal({ l, canEdit, onClose }: { l: LaunchItem; canEdit: boolean; onClose: () => void }) {
  const qc = useQueryClient();
  const d = qc.getQueryData<Data>(KEY);
  const p = d?.platforms.find((x) => x.id === l.platform);
  const [copy, setCopy] = useState<Record<string, string>>(l.copy);
  const [listing, setListing] = useState(l.listing_url ?? "");
  const [submitUrl, setSubmitUrl] = useState(l.submit_url ?? "");
  const [when, setWhen] = useState(l.planned_for ?? "");
  const [score, setScore] = useState(String(l.metrics.score ?? ""));
  const [comments, setComments] = useState(String(l.metrics.comments ?? ""));
  const refresh = () => qc.invalidateQueries({ queryKey: KEY });
  const save = useMutation({ mutationFn: (body: Record<string, unknown>) => api<LaunchItem>(`/launches/${l.id}`, { method: "PUT", json: body }), onSuccess: refresh });
  const write = useMutation({ mutationFn: () => api<LaunchItem>(`/launches/${l.id}/write`, { method: "POST" }), onSuccess: refresh });
  const check = useMutation({ mutationFn: () => api<LaunchItem>(`/launches/${l.id}/refresh`, { method: "POST" }), onSuccess: refresh });
  const remove = useMutation({ mutationFn: () => api(`/launches/${l.id}`, { method: "DELETE" }), onSuccess: () => { refresh(); onClose(); } });
  const err = save.error || write.error || check.error || remove.error;
  const changed = JSON.stringify(copy) !== JSON.stringify(l.copy);
  const target = submitUrl || p?.submit_url || p?.url;
  return (
    <Modal title={`${l.platform_name}: ${l.subject}`} onClose={onClose} wide>
      <div className="space-y-4">
        {err && <Alert>{(err as Error).message}</Alert>}
        {l.error && <Alert>{l.error}</Alert>}
        <div className="flex flex-wrap items-center gap-2 text-sm">
          <Badge tone={STATUS[l.status]?.[1]}>{STATUS[l.status]?.[0]}</Badge>
          <span className="text-muted">{l.timing}</span>
        </div>
        {p && <p className="rounded-lg bg-slate-50 p-3 text-xs text-slate-700">{p.guide}{l.tips.length > 0 && <> <b>Tips:</b> {l.tips.join(" ")}</>}</p>}
        {l.status === "writing" ? <div className="flex items-center gap-2 text-sm text-muted"><Spinner /> The AI is writing this listing…</div>
          : p && Object.keys(l.copy).length === 0 ? (
            <div className="text-sm text-muted">Not written yet. {canEdit && <Button variant="secondary" onClick={() => write.mutate()} disabled={write.isPending}>Write it now</Button>}</div>
          ) : p && (
            <div className="space-y-3">
              {p.fields.map((f) => <CopyField key={f.key} label={f.label} max={f.max} value={copy[f.key] ?? ""} disabled={!canEdit} onChange={(v) => setCopy({ ...copy, [f.key]: v })} />)}
              {canEdit && (
                <div className="flex flex-wrap justify-end gap-2">
                  <Button variant="secondary" onClick={() => write.mutate()} disabled={write.isPending}><RefreshCw size={15} /> Write again</Button>
                  <Button onClick={() => save.mutate({ copy })} disabled={!changed || save.isPending}>Save text</Button>
                </div>
              )}
            </div>
          )}
        {l.link && <p className="text-xs text-muted">Link with tracking: <span className="break-all">{l.link}</span></p>}
        {canEdit && (
          <Card>
            <h3 className="mb-2 font-medium">Submit</h3>
            <div className="flex flex-wrap items-end gap-2">
              {target ? <a href={target} target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1.5 rounded-lg bg-primary-600 px-3 py-2 text-sm font-medium text-white hover:bg-primary-700"><ExternalLink size={15} /> Open {l.platform_name}</a>
                : <span className="text-sm text-muted">Add the site's submit link:</span>}
              {(!p?.submit_url || submitUrl) && <Input className="max-w-sm" placeholder="https://… (the site's submit page)" value={submitUrl} onChange={(e) => setSubmitUrl(e.target.value)} onBlur={() => submitUrl !== (l.submit_url ?? "") && save.mutate({ submit_url: submitUrl })} />}
              <Field label="Date"><Input type="date" value={when} onChange={(e) => setWhen(e.target.value)} onBlur={() => when && when !== l.planned_for && save.mutate({ planned_for: when })} /></Field>
            </div>
            <div className="mt-3 flex flex-wrap items-end gap-2">
              <Field label="Its link once live"><Input className="w-80" placeholder="https://…" value={listing} onChange={(e) => setListing(e.target.value)} /></Field>
              <Button onClick={() => save.mutate({ status: "submitted", listing_url: listing })} disabled={save.isPending}><Check size={15} /> {l.status === "submitted" ? "Save link" : "Mark as submitted"}</Button>
              {l.status !== "skipped" && l.status !== "submitted" && <Button variant="secondary" onClick={() => save.mutate({ status: "skipped" })}>Skip</Button>}
            </div>
          </Card>
        )}
        {l.status === "submitted" && (
          <Card>
            <h3 className="mb-2 font-medium">Results</h3>
            <div className="flex flex-wrap items-end gap-2 text-sm">
              <Field label="Points / upvotes"><Input type="number" min={0} className="w-28" value={score} onChange={(e) => setScore(e.target.value)} disabled={!canEdit} /></Field>
              <Field label="Comments"><Input type="number" min={0} className="w-28" value={comments} onChange={(e) => setComments(e.target.value)} disabled={!canEdit} /></Field>
              {canEdit && <Button variant="secondary" onClick={() => save.mutate({ score: score === "" ? null : Number(score), comments: comments === "" ? null : Number(comments) })}>Save numbers</Button>}
              {l.listing_url && <Button variant="secondary" onClick={() => check.mutate()} disabled={check.isPending}><RefreshCw size={15} /> Check now</Button>}
            </div>
            {l.metrics.checked_at && <p className="mt-2 text-xs text-muted">Last checked {formatDate(l.metrics.checked_at)}{l.metrics.by_hand ? " (entered by hand)" : ""}. Hacker News is checked by itself every day for 30 days.</p>}
          </Card>
        )}
        {canEdit && <div className="flex justify-end"><Button variant="ghost" onClick={() => { if (confirm("Remove this launch?")) remove.mutate(); }}><Trash2 size={15} /> Remove</Button></div>}
      </div>
    </Modal>
  );
}

// ------------------------------------------------------------------ reviews
function ReviewsTab({ d, canEdit }: { d: Data; canEdit: boolean }) {
  const qc = useQueryClient();
  const [links, setLinks] = useState({ g2_url: d.reviews.g2_url ?? "", trustpilot_url: d.reviews.trustpilot_url ?? "", domain: d.reviews.domain ?? "" });
  const saveLinks = useMutation({ mutationFn: () => api("/launches/reviews/settings", { method: "PUT", json: links }), onSuccess: () => qc.invalidateQueries({ queryKey: KEY }) });
  const inv = useQuery({ queryKey: [...KEY, "invites"], queryFn: () => api<{ items: Invite[]; counts: Record<string, number> }>("/launches/reviews/invites") });
  const [asking, setAsking] = useState<"g2" | "trustpilot" | null>(null);
  const mark = useMutation({ mutationFn: (id: string) => api(`/launches/reviews/invites/${id}`, { method: "PUT", json: { status: "reviewed" } }), onSuccess: () => inv.refetch() });
  return (
    <div className="space-y-5">
      <Alert tone="info">Reviews must come from real customers. The studio sends them a short, honest request with your review link. It never writes reviews, offers rewards, or suggests a rating: G2 and Trustpilot forbid all three.</Alert>
      <Card>
        <h2 className="mb-1 font-semibold">Review links</h2>
        <p className="mb-3 text-sm text-muted">Claim your profiles first (G2: sell.g2.com; Trustpilot: business.trustpilot.com), then paste the links customers use to write a review.</p>
        {saveLinks.error && <div className="mb-2"><Alert>{(saveLinks.error as Error).message}</Alert></div>}
        <div className="grid gap-4 sm:grid-cols-3">
          <Field label="G2 review link"><Input placeholder="https://www.g2.com/products/…/take_survey" value={links.g2_url} disabled={!canEdit} onChange={(e) => setLinks({ ...links, g2_url: e.target.value })} /></Field>
          <Field label="Trustpilot review link" hint="Or just your domain below."><Input placeholder="https://www.trustpilot.com/evaluate/…" value={links.trustpilot_url} disabled={!canEdit} onChange={(e) => setLinks({ ...links, trustpilot_url: e.target.value })} /></Field>
          <Field label="Your domain (for Trustpilot)"><Input placeholder="hrpai.in" value={links.domain} disabled={!canEdit} onChange={(e) => setLinks({ ...links, domain: e.target.value })} /></Field>
        </div>
        {canEdit && <div className="mt-3 flex flex-wrap justify-end gap-2">
          <Button variant="secondary" onClick={() => saveLinks.mutate()} disabled={saveLinks.isPending}>Save links</Button>
          <Button onClick={() => setAsking("g2")} disabled={!d.reviews.g2_link}><Mail size={15} /> Ask for G2 reviews</Button>
          <Button onClick={() => setAsking("trustpilot")} disabled={!d.reviews.trustpilot_link}><Mail size={15} /> Ask for Trustpilot reviews</Button>
        </div>}
      </Card>
      <Card>
        <div className="mb-2 flex items-center justify-between"><h2 className="font-semibold">Requests sent</h2>
          <span className="text-xs text-muted">{inv.data?.counts.sent ?? 0} waiting · {inv.data?.counts.reviewed ?? 0} reviewed · {inv.data?.counts.failed ?? 0} failed</span></div>
        {!inv.data ? <Spinner /> : inv.data.items.length === 0 ? <p className="text-sm text-muted">No requests yet.</p> : (
          <ul className="divide-y divide-line text-sm">
            {inv.data.items.map((i) => (
              <li key={i.id} className="flex flex-wrap items-center gap-2 py-2">
                <Star size={14} className={i.status === "reviewed" ? "text-amber-500" : "text-muted"} />
                <span className="font-medium">{i.name || i.email}</span><span className="text-muted">{i.name ? i.email : ""}</span>
                <Badge>{i.platform === "g2" ? "G2" : "Trustpilot"}</Badge>
                <span className="text-xs text-muted">{i.status === "failed" ? i.error : i.sent_at ? `asked ${formatDate(i.sent_at)}` : ""}</span>
                {canEdit && i.status === "sent" && <button className="ml-auto text-xs text-primary-700 hover:underline" onClick={() => mark.mutate(i.id)}>They reviewed</button>}
                {i.status === "reviewed" && <span className="ml-auto text-xs text-emerald-700">Reviewed</span>}
              </li>
            ))}
          </ul>
        )}
        {inv.data && <ListFooter rows={inv.data.items} noun={["request", "requests"]} groups={[
          { label: "Status", of: (i) => i.status, names: { sent: "Waiting" }, tones: { reviewed: "good", failed: "danger" } },
          { label: "Site", of: (i) => (i.platform === "g2" ? "G2" : "Trustpilot") },
        ]} />}
      </Card>
      {asking && <InviteModal platform={asking} subjects={d.subjects} onClose={() => { setAsking(null); inv.refetch(); }} />}
    </div>
  );
}

function InviteModal({ platform, subjects, onClose }: { platform: "g2" | "trustpilot"; subjects: Subject[]; onClose: () => void }) {
  const site = platform === "g2" ? "G2" : "Trustpilot";
  const [about, setAbout] = useState("");
  const [people, setPeople] = useState("");
  const [subject, setSubject] = useState(`Would you share your experience on ${site}?`);
  const [message, setMessage] = useState(`Hi {name},\n\nThank you for working with us. If you have two minutes, would you share your honest experience on ${site}? Good and critical feedback both help us improve and help others decide.\n\n{link}\n\nThank you!`);
  const draft = useMutation({
    mutationFn: () => api<{ subject: string; message: string }>(`/launches/reviews/draft?platform=${platform}&subject=${encodeURIComponent(about)}`, { method: "POST" }),
    onSuccess: (r) => { setSubject(r.subject); if (r.message) setMessage(r.message); },
  });
  const recipients = people.split(/\n|;/).map((line) => line.trim()).filter(Boolean).map((line) => {
    const m = line.match(/^(.*?)[\s,<]*([^\s<>,]+@[^\s<>,]+)>?$/);
    return m ? { name: m[1].replace(/[",]/g, "").trim(), email: m[2] } : null;
  }).filter(Boolean) as { name: string; email: string }[];
  const send = useMutation({
    mutationFn: () => api<{ sent: number; failed: number; skipped: number }>("/launches/reviews/invite", { method: "POST", json: { platform, recipients, subject: about, message, email_subject: subject } }),
  });
  return (
    <Modal title={`Ask customers for ${site} reviews`} onClose={onClose} wide>
      <div className="space-y-4">
        {(send.error || draft.error) && <Alert>{((send.error || draft.error) as Error).message}</Alert>}
        {send.data && <Alert tone="info">Sent {send.data.sent}{send.data.failed ? `, ${send.data.failed} failed` : ""}{send.data.skipped ? `, ${send.data.skipped} skipped (asked in the last 90 days)` : ""}.</Alert>}
        <Field label="About (optional)"><Select value={about} onChange={(e) => setAbout(e.target.value)}>
          <option value="">The company</option>{subjects.map((s) => <option key={`${s.kind}|${s.name}`} value={s.name}>{s.name}</option>)}</Select></Field>
        <Field label="Customers (one per line: Name email@company.com)" hint={`${recipients.length} recognised. Only people who actually used it. Up to 50 at a time.`}>
          <Textarea rows={5} value={people} onChange={(e) => setPeople(e.target.value)} placeholder={"Asha Verma asha@acme.in\nRohit Kumar <rohit@corp.in>"} />
        </Field>
        <Field label="E-mail subject"><Input maxLength={200} value={subject} onChange={(e) => setSubject(e.target.value)} /></Field>
        <Field label="Message" hint="{name} becomes their first name and {link} your review link."><Textarea rows={8} maxLength={3000} value={message} onChange={(e) => setMessage(e.target.value)} /></Field>
        <div className="flex flex-wrap justify-end gap-2">
          <Button variant="secondary" onClick={() => draft.mutate()} disabled={draft.isPending}>{draft.isPending ? "Writing…" : "Let the AI write it"}</Button>
          <Button onClick={() => send.mutate()} disabled={send.isPending || !recipients.length}><Mail size={15} /> {send.isPending ? "Sending…" : `Send to ${recipients.length}`}</Button>
        </div>
      </div>
    </Modal>
  );
}

// ------------------------------------------------------------------ sites
function SitesTab({ d }: { d: Data }) {
  return (
    <div className="space-y-5">
      {Object.entries(d.kinds).map(([k, label]) => {
        const ps = d.platforms.filter((p) => p.kind === k);
        if (!ps.length) return null;
        return (
          <div key={k}>
            <h2 className="mb-2 font-semibold">{label}</h2>
            <div className="grid gap-3 md:grid-cols-2">
              {ps.map((p) => (
                <Card key={p.id}>
                  <div className="flex items-center gap-2.5"><Mark name={p.name} color={p.color} />
                    <div className="min-w-0"><div className="font-semibold">{p.name}</div>{p.url && <a href={p.url} target="_blank" rel="noopener noreferrer" className="text-xs text-primary-700 hover:underline">{p.url.replace("https://", "")}</a>}</div></div>
                  <p className="mt-2 text-sm text-muted">{p.guide}</p>
                  <p className="mt-1 text-xs text-muted"><b>When:</b> {p.timing}{p.ai_only ? " · AI tools only" : ""}{p.per === "company" ? " · one company profile" : ""}</p>
                </Card>
              ))}
            </div>
          </div>
        );
      })}
    </div>
  );
}
