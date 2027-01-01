// My Offerings: the consultancy, services, custom solutions and AI solutions you provide, read from your website and
// marketed by the daily run. "Find on my website" lists them from your site's pages (your own entries are never
// overwritten); "Analyse" writes a profile (who it's for, problems, what's included, how it works, outcomes) and post
// ideas; a share of the posts the daily run plans then takes an offering idea. "Write posts now" drafts straight away.
import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Briefcase, Globe, Lightbulb, Pencil, Plus, RefreshCw, ScanSearch, Trash2, Wand2, X } from "lucide-react";
import { api } from "../api/client";
import { useAuth } from "../auth/AuthContext";
import { Alert, Badge, Button, Card, EmptyState, Field, Input, Modal, PageHeader, Spinner, Textarea, Toggle, formatDate } from "../components/ui";
import type { AccountBrief } from "./content/shared";
import { ListFooter } from "../components/ListFooter";

type Profile = {
  tagline: string; summary: string; audience: string[]; problems: string[]; deliverables: string[];
  approach: { step: string; what: string }[]; outcomes: string[]; industries: string[]; differentiators: string[];
  engagement: string[];
};
type Idea = { id: string; title: string; angle: string | null; status: string; format: string | null };
type Offering = {
  name: string; category: string; category_label: string; summary: string; notes: string; keywords: string[];
  urls: string[]; origin: "manual" | "website"; enabled: boolean; group: string;
  status: "new" | "queued" | "running" | "waiting" | "ready" | "error"; error: string | null; progress: string | null;
  retry_at: string | null; analysed_at: string | null; pages_read: number; profile: Profile | null; ideas: Idea[];
};
/** A card in the grid (GET /offerings?limit=…): the full profile and ideas come from GET /offerings/{name}. */
type Lite = Omit<Offering, "profile" | "ideas"> & { tagline: string; has_profile: boolean; ideas_planned: number; ideas_used: number };
type Page = {
  share: number; products_share: number; categories: { id: string; label: string }[];
  discovery: List["discovery"]; total: number; matched: number; analysed: number; busy: boolean;
  counts: Record<string, number>; groups: { name: string; count: number }[]; items: Lite[]; next_offset: number | null;
};
type List = {
  share: number; products_share: number; categories: { id: string; label: string }[];
  discovery: { at?: string; found?: number; added?: number; pages?: number; batches?: number; skipped?: number; error?: string | null; running?: boolean; progress?: string | null };
  offerings: Offering[];
};

const KEY = ["offerings"];
const PAGE = 24;
const busy = (o: { status: string }) => o.status === "queued" || o.status === "running" || o.status === "waiting";
const enc = (s: string) => encodeURIComponent(s);

// ------------------------------------------------------------------ add / edit
function OfferingForm({ initial, categories, onClose }: { initial?: Lite | Offering; categories: List["categories"]; onClose: () => void }) {
  const qc = useQueryClient();
  const [f, setF] = useState({
    name: initial?.name ?? "", category: initial?.category ?? "service", summary: initial?.summary ?? "",
    notes: initial?.notes ?? "", keywords: (initial?.keywords ?? []).join(", "), urls: (initial?.urls ?? []).join("\n"),
    enabled: initial?.enabled ?? true, group: initial?.group ?? "",
  });
  const set = (k: keyof typeof f) => (e: { target: { value: string } }) => setF({ ...f, [k]: e.target.value });
  const save = useMutation({
    mutationFn: () => api(initial ? `/offerings/${enc(initial.name)}` : "/offerings", {
      method: initial ? "PUT" : "POST",
      json: {
        name: f.name.trim(), category: f.category, summary: f.summary, notes: f.notes, enabled: f.enabled, group: f.group.trim(),
        keywords: f.keywords.split(",").map((x) => x.trim()).filter(Boolean),
        urls: f.urls.split(/\s+/).map((x) => x.trim()).filter(Boolean),
      },
    }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: KEY }); onClose(); },
  });
  return (
    <Modal title={initial ? `Edit ${initial.name}` : "Add an offering"} onClose={onClose} wide>
      <form className="space-y-4" onSubmit={(e) => { e.preventDefault(); save.mutate(); }}>
        {save.error && <Alert>{(save.error as Error).message}</Alert>}
        <div className="grid gap-4 sm:grid-cols-2">
          <Field label="Name"><Input required maxLength={100} value={f.name} onChange={set("name")} placeholder="AI readiness consulting" /></Field>
          <Field label="Kind">
            <select value={f.category} onChange={set("category")} className="h-10 w-full rounded-lg border border-line bg-surface px-2 text-sm">
              {categories.map((c) => <option key={c.id} value={c.id}>{c.label}</option>)}
            </select>
          </Field>
        </div>
        <Field label="Section or industry (optional)" hint="Groups offerings on this page, e.g. AI Studio · Banking.">
          <Input maxLength={80} value={f.group} onChange={set("group")} />
        </Field>
        <Field label="In one line (optional)"><Input maxLength={300} value={f.summary} onChange={set("summary")} placeholder="What the client gets" /></Field>
        <Field label="What it is, in your words (optional)" hint="Who it's for, how you work, what makes it different. Guides the analysis.">
          <Textarea rows={3} maxLength={2000} value={f.notes} onChange={set("notes")} />
        </Field>
        <div className="grid gap-4 sm:grid-cols-2">
          <Field label="Its pages on your website" hint="One per line. The first one may be linked in posts.">
            <Textarea rows={3} value={f.urls} onChange={set("urls")} placeholder="https://hrpai.in/services/ai-consulting" />
          </Field>
          <Field label="Words that identify it" hint="Comma-separated. Used to spot comments and posts about it.">
            <Textarea rows={3} value={f.keywords} onChange={set("keywords")} placeholder="AI consulting, AI strategy" />
          </Field>
        </div>
        <Toggle checked={f.enabled} onChange={(v) => setF({ ...f, enabled: v })} label="Market it (off: kept, but no posts about it)" />
        <div className="flex justify-end gap-2">
          <Button type="button" variant="ghost" onClick={onClose}>Cancel</Button>
          <Button type="submit" disabled={save.isPending}>{save.isPending ? "Saving…" : initial ? "Save" : "Add and analyse"}</Button>
        </div>
      </form>
    </Modal>
  );
}

// ------------------------------------------------------------------ write posts now
function WriteNow({ o, idea, onClose }: { o: Offering; idea: Idea; onClose: () => void }) {
  const accounts = useQuery({ queryKey: ["social-accounts"], queryFn: () => api<AccountBrief[]>("/social/accounts") });
  const [ids, setIds] = useState<string[]>([]);
  const [done, setDone] = useState<number | null>(null);
  const live = (accounts.data ?? []).filter((a) => a.status === "connected");
  const p = o.profile;
  const brief = [idea.title, idea.angle && `Angle: ${idea.angle}`, p && `About ${o.name}: ${p.summary}`,
    p?.deliverables.length && `What the client gets: ${p.deliverables.join("; ")}`,
    p?.outcomes.length && `Outcomes: ${p.outcomes.join("; ")}`, o.urls[0] && `Page: ${o.urls[0]}`]
    .filter(Boolean).join("\n").slice(0, 3900);
  const go = useMutation({
    mutationFn: () => api<{ posts: unknown[] }>("/content/posts/compose", {
      method: "POST", json: { account_ids: ids, brief, then: "review", link_url: o.urls[0] || null },
    }),
    onSuccess: (r) => setDone(r.posts.length),
  });
  return (
    <Modal title="Write posts now" onClose={onClose}>
      <div className="space-y-3">
        <p className="text-sm"><b>{idea.title}</b>{idea.angle && <span className="text-muted">: {idea.angle}</span>}</p>
        {done !== null ? (
          <Alert tone="info">{done} post{done === 1 ? " is" : "s are"} being written. They wait for your approval in <Link className="underline" to="/approvals">Approvals</Link>.</Alert>
        ) : (
          <>
            {go.error && <Alert>{(go.error as Error).message}</Alert>}
            {accounts.isLoading ? <Spinner /> : live.length === 0 ? (
              <Alert tone="warn">Connect a social account first (Settings → Social accounts).</Alert>
            ) : (
              <div className="space-y-1">
                {live.map((a) => (
                  <label key={a.id} className="flex items-center gap-2 text-sm">
                    <input type="checkbox" checked={ids.includes(a.id)}
                      onChange={(e) => setIds(e.target.checked ? [...ids, a.id] : ids.filter((x) => x !== a.id))} />
                    {a.name} <span className="text-muted">({a.platform_label ?? a.platform})</span>
                  </label>
                ))}
              </div>
            )}
            <div className="flex justify-end gap-2">
              <Button variant="ghost" onClick={onClose}>Cancel</Button>
              <Button disabled={!ids.length || go.isPending} onClick={() => go.mutate()}><Wand2 size={16} /> Write {ids.length || ""} post{ids.length === 1 ? "" : "s"}</Button>
            </div>
          </>
        )}
      </div>
    </Modal>
  );
}

// ------------------------------------------------------------------ one offering
function ListBlock({ title, items }: { title: string; items: string[] }) {
  if (!items.length) return null;
  return <div><div className="font-medium">{title}</div><ul className="list-disc pl-5 text-muted">{items.map((x) => <li key={x}>{x}</li>)}</ul></div>;
}

function OfferingCard({ o, canEdit, onEdit, onRemoved }: { o: Offering; canEdit: boolean; onEdit: () => void; onRemoved?: () => void }) {
  const qc = useQueryClient();
  const [open, setOpen] = useState(true);
  const [writing, setWriting] = useState<Idea | null>(null);
  const [showIdeas, setShowIdeas] = useState(true);
  const refresh = () => qc.invalidateQueries({ queryKey: KEY });
  const analyse = useMutation({ mutationFn: () => api(`/offerings/${enc(o.name)}/analyse`, { method: "POST" }), onSuccess: refresh });
  const more = useMutation({ mutationFn: () => api(`/offerings/${enc(o.name)}/ideas`, { method: "POST" }), onSuccess: () => setTimeout(refresh, 8000) });
  const remove = useMutation({ mutationFn: () => api(`/offerings/${enc(o.name)}`, { method: "DELETE" }), onSuccess: () => { refresh(); onRemoved?.(); } });
  const drop = useMutation({ mutationFn: (id: string) => api(`/offerings/ideas/${id}`, { method: "DELETE" }), onSuccess: refresh });
  const p = o.profile;
  const planned = o.ideas.filter((i) => i.status === "new");
  const used = o.ideas.filter((i) => i.status === "used");
  const err = analyse.error || more.error || remove.error;
  return (
    <div>
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2">
            <h3 className="text-lg font-semibold">{o.name}</h3>
            <Badge tone="accent">{o.category_label}</Badge>
            {o.status === "waiting" ? <Badge>Waiting to retry</Badge> : o.status === "queued" ? <Badge tone="brand">Starting…</Badge>
              : busy(o) ? <Badge tone="brand">Analysing…</Badge> : o.status === "ready" ? <Badge tone="brand">Analysed</Badge>
              : o.status === "error" ? <Badge tone="danger">Couldn't analyse</Badge> : <Badge>Not analysed yet</Badge>}
            {!o.enabled && <Badge>Not marketed</Badge>}
            {o.group && <Badge>{o.group}</Badge>}
            {o.origin === "website" && <span className="flex items-center gap-1 text-xs text-muted"><Globe size={12} /> from your website</span>}
          </div>
          {(p?.tagline || o.summary) && <p className="text-sm text-muted">{p?.tagline || o.summary}</p>}
          <p className="mt-1 text-xs text-muted">
            {o.urls[0] ? <a className="underline" href={o.urls[0]} target="_blank" rel="noreferrer">{o.urls[0]}</a> : "No page on your website yet"}
            {o.analysed_at && <> · analysed {formatDate(o.analysed_at)} from {o.pages_read} pages</>}
          </p>
        </div>
        {canEdit && (
          <div className="flex flex-wrap gap-2">
            <Button variant="secondary" disabled={(busy(o) && o.status !== "waiting") || analyse.isPending} onClick={() => analyse.mutate()}>
              <ScanSearch size={16} /> {o.status === "waiting" ? "Try now" : o.analysed_at ? "Analyse again" : "Analyse"}</Button>
            <Button variant="ghost" onClick={onEdit}><Pencil size={16} /> Edit</Button>
            <Button variant="ghost" onClick={() => { if (confirm(`Remove ${o.name}? Its planned post ideas and its profile go too; published posts stay. "Find on my website" won't add it back.`)) remove.mutate(); }}><Trash2 size={16} /></Button>
          </div>
        )}
      </div>
      {err && <div className="mt-3"><Alert>{(err as Error).message}</Alert></div>}
      {o.status === "error" && o.error && <div className="mt-3"><Alert>{o.error}</Alert></div>}
      {busy(o) && (
        <p className="mt-3 text-sm text-muted">
          {o.status === "waiting"
            ? <>{o.progress || o.error || "The last try didn't finish."} {o.retry_at && <>It tries again at {new Date(o.retry_at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}, or press Try now.</>}</>
            : o.status === "queued" ? "Waiting for the background worker to start…" : o.progress || "Reading its pages and writing the profile…"}
        </p>
      )}

      {p && (
        <div className="mt-4 space-y-3">
          <p className="text-sm">{p.summary}</p>
          <div className="flex flex-wrap gap-1.5">{[...p.audience, ...p.industries].slice(0, 12).map((a) => <Badge key={a}>{a}</Badge>)}</div>
          <button className="text-sm font-medium text-brand hover:underline" onClick={() => setOpen(!open)}>
            {open ? "Hide" : "Show"} what's included, how it works and outcomes
          </button>
          {open && (
            <div className="grid gap-3 text-sm sm:grid-cols-2">
              <ListBlock title="Problems it solves" items={p.problems} />
              <ListBlock title="What the client gets" items={p.deliverables} />
              {p.approach.length > 0 && (
                <div><div className="font-medium">How it works</div>
                  <ol className="list-decimal pl-5 text-muted">{p.approach.map((s) => <li key={s.step}><span className="text-ink">{s.step}</span>{s.what && `: ${s.what}`}</li>)}</ol></div>
              )}
              <ListBlock title="Outcomes" items={p.outcomes} />
              <ListBlock title="What sets it apart" items={p.differentiators} />
              <ListBlock title="How clients engage" items={p.engagement} />
            </div>
          )}
        </div>
      )}

      {o.ideas.length > 0 && (
        <div className="mt-4">
          <div className="mb-2 flex items-center justify-between gap-2">
            <button type="button" onClick={() => setShowIdeas(!showIdeas)} className="flex items-center gap-2 font-medium hover:text-brand">
              <Lightbulb size={16} /> Post ideas
              <span className="text-sm font-normal text-muted">{planned.length} waiting for the daily run · {used.length} used · {showIdeas ? "hide" : "show"}</span></button>
            {canEdit && <Button variant="ghost" disabled={more.isPending} onClick={() => more.mutate()}><RefreshCw size={16} /> More ideas</Button>}
          </div>
          {showIdeas && <ul className="divide-y divide-line">
            {[...planned, ...used].slice(0, 30).map((i) => (
              <li key={i.id} className="flex items-start justify-between gap-3 py-2 text-sm">
                <div className={i.status === "used" ? "text-muted opacity-70" : ""}>
                  <div>{i.title}{i.status === "used" && " (used)"}</div>
                  {(i.angle || i.format) && <div className="text-xs text-muted">{[i.format, i.angle].filter(Boolean).join(" · ")}</div>}
                </div>
                {canEdit && i.status === "new" && (
                  <div className="flex shrink-0 gap-1">
                    <Button variant="ghost" onClick={() => setWriting(i)} title="Write posts from this idea now"><Wand2 size={15} /></Button>
                    <Button variant="ghost" onClick={() => drop.mutate(i.id)} title="Drop this idea"><X size={15} /></Button>
                  </div>
                )}
              </li>
            ))}
          </ul>}
        </div>
      )}
      {writing && <WriteNow o={o} idea={writing} onClose={() => setWriting(null)} />}
    </div>
  );
}

// ------------------------------------------------------------------ the grid: compact cards, the detail pops out
function StatusBadge({ o }: { o: { status: string } }) {
  return o.status === "waiting" ? <Badge>Waiting to retry</Badge> : o.status === "queued" ? <Badge tone="brand">Starting…</Badge>
    : busy(o) ? <Badge tone="brand">Analysing…</Badge> : o.status === "ready" ? <Badge tone="brand">Analysed</Badge>
    : o.status === "error" ? <Badge tone="danger">Couldn't analyse</Badge> : <Badge>Not analysed yet</Badge>;
}

function OfferingTile({ o, canEdit, onOpen, onEdit }: { o: Lite; canEdit: boolean; onOpen: () => void; onEdit: () => void }) {
  const qc = useQueryClient();
  const refresh = () => qc.invalidateQueries({ queryKey: KEY });
  const analyse = useMutation({ mutationFn: () => api(`/offerings/${enc(o.name)}/analyse`, { method: "POST" }), onSuccess: refresh });
  const remove = useMutation({ mutationFn: () => api(`/offerings/${enc(o.name)}`, { method: "DELETE" }), onSuccess: refresh });
  const err = analyse.error || remove.error;
  const stop = (fn: () => void) => (e: React.MouseEvent) => { e.stopPropagation(); fn(); };
  return (
    <div role="button" tabIndex={0} onClick={onOpen} onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); onOpen(); } }}
      className="flex h-full cursor-pointer flex-col rounded-xl border border-line bg-surface p-4 text-left shadow-sm transition hover:-translate-y-0.5 hover:border-primary-300 hover:shadow-md focus:outline-none focus:ring-2 focus:ring-primary-400">
      <div className="mb-2 flex flex-wrap items-center gap-1.5">
        <Badge tone="accent">{o.category_label}</Badge>
        <StatusBadge o={o} />
        {!o.enabled && <Badge>Not marketed</Badge>}
      </div>
      <h3 className="line-clamp-2 font-semibold leading-snug">{o.name}</h3>
      {o.group && <p className="mt-0.5 truncate text-xs text-muted">{o.group}</p>}
      <p className="mt-2 line-clamp-3 flex-1 text-sm text-muted">{o.tagline || o.summary || "No summary yet."}</p>
      {o.status === "error" && o.error && <p className="mt-2 line-clamp-2 text-xs text-danger">{o.error}</p>}
      {busy(o) && <p className="mt-2 line-clamp-2 text-xs text-muted">{o.progress || (o.status === "queued" ? "Waiting for the background worker…" : "Reading its pages…")}</p>}
      {err && <p className="mt-2 text-xs text-danger">{(err as Error).message}</p>}
      <div className="mt-3 flex items-center justify-between gap-2 border-t border-line pt-3">
        <span className="flex items-center gap-1 text-xs text-muted" title="Post ideas waiting for the daily run · used">
          <Lightbulb size={13} /> {o.ideas_planned} · {o.ideas_used} used
          {o.origin === "website" && <Globe size={12} className="ml-1" aria-label="From your website" />}
        </span>
        {canEdit && (
          <div className="flex gap-0.5">
            <Button variant="ghost" className="px-2" title={o.status === "waiting" ? "Try now" : o.analysed_at ? "Analyse again" : "Analyse"}
              disabled={(busy(o) && o.status !== "waiting") || analyse.isPending} onClick={stop(() => analyse.mutate())}><ScanSearch size={16} /></Button>
            <Button variant="ghost" className="px-2" title="Edit" onClick={stop(onEdit)}><Pencil size={16} /></Button>
            <Button variant="ghost" className="px-2" title="Remove" onClick={stop(() => {
              if (confirm(`Remove ${o.name}? Its planned post ideas and its profile go too; published posts stay. "Find on my website" won't add it back.`)) remove.mutate();
            })}><Trash2 size={16} /></Button>
          </div>
        )}
      </div>
    </div>
  );
}

function OfferingDetail({ name, canEdit, onClose, onEdit }: { name: string; canEdit: boolean; onClose: () => void; onEdit: (o: Offering) => void }) {
  const q = useQuery({
    queryKey: [...KEY, "one", name], queryFn: () => api<Offering>(`/offerings/${enc(name)}`),
    refetchInterval: (query) => ((query.state.data as Offering | undefined) && busy(query.state.data as Offering) ? 5000 : false),
  });
  return (
    <Modal title={name} onClose={onClose} wide>
      {q.isLoading ? <Spinner /> : q.error ? <Alert>{(q.error as Error).message}</Alert>
        : q.data && <OfferingCard o={q.data} canEdit={canEdit} onEdit={() => onEdit(q.data!)} onRemoved={onClose} />}
    </Modal>
  );
}

/** Calls onVisible when the element scrolls into view (loads the next page of cards). */
function LoadMore({ onVisible, loading }: { onVisible: () => void; loading: boolean }) {
  const ref = useRef<HTMLDivElement | null>(null);
  const cb = useRef(onVisible);
  cb.current = onVisible;
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const io = new IntersectionObserver((entries) => { if (entries.some((e) => e.isIntersecting)) cb.current(); }, { rootMargin: "600px 0px" });
    io.observe(el);
    return () => io.disconnect();
  }, []);
  return <div ref={ref} className="py-6 text-center text-sm text-muted">{loading ? "Loading more…" : ""}</div>;
}

// ------------------------------------------------------------------ page
export default function Offerings() {
  const { can } = useAuth();
  const canEdit = can("content.create");
  const qc = useQueryClient();
  const [editing, setEditing] = useState<Lite | Offering | "new" | null>(null);
  const [opened, setOpened] = useState<string | null>(null);
  const [share, setShare] = useState(30);
  const [filter, setFilter] = useState("all");
  const [group, setGroup] = useState("");
  const [search, setSearch] = useState("");
  const [words, setWords] = useState("");
  useEffect(() => { const t = setTimeout(() => setWords(search.trim()), 300); return () => clearTimeout(t); }, [search]);
  const q = useInfiniteQuery({
    queryKey: [...KEY, "grid", filter, group, words],
    initialPageParam: 0,
    queryFn: ({ pageParam }) => {
      const p = new URLSearchParams({ limit: String(PAGE), offset: String(pageParam) });
      if (filter !== "all") p.set("category", filter);
      if (group) p.set("group", group);
      if (words) p.set("q", words);
      return api<Page>(`/offerings?${p}`);
    },
    getNextPageParam: (last) => last.next_offset ?? undefined,
    refetchInterval: (query) => {
      const pages = (query.state.data?.pages ?? []) as Page[];
      return pages.some((pg) => pg.discovery.running || pg.busy) ? 5000 : false;
    },
  });
  const first = q.data?.pages[0];
  const cards = (q.data?.pages ?? []).flatMap((pg) => pg.items);
  useEffect(() => { if (first) setShare(first.share); }, [first?.share]); // eslint-disable-line react-hooks/exhaustive-deps
  const room = 100 - (first?.products_share ?? 0);
  const saveShare = useMutation({
    mutationFn: (v: number) => api("/offerings/settings", { method: "PUT", json: { share: v } }),
    onSuccess: () => qc.invalidateQueries({ queryKey: KEY }),
  });
  const discover = useMutation({ mutationFn: () => api("/offerings/discover", { method: "POST" }), onSuccess: () => qc.invalidateQueries({ queryKey: KEY }) });
  const d = first;
  const filtered = filter !== "all" || !!group || !!words;
  return (
    <div className="space-y-6">
      <PageHeader title="My Offerings"
        description="Your consultancy, services, custom solutions and AI solutions, read from your website. The studio learns each one and plans, writes and publishes posts and blogs about them at your daily time, to bring in clients."
        action={canEdit && (
          <div className="flex flex-wrap gap-2">
            <Button variant="secondary" disabled={discover.isPending || d?.discovery.running} onClick={() => discover.mutate()}>
              <Globe size={16} /> {d?.discovery.running ? "Reading your website…" : "Find on my website"}</Button>
            <Button onClick={() => setEditing("new")}><Plus size={16} /> Add an offering</Button>
          </div>
        )} />
      {q.isLoading ? <Spinner /> : q.error ? <Alert>{(q.error as Error).message}</Alert> : d && (
        <>
          {discover.error && <Alert>{(discover.error as Error).message}</Alert>}
          {d.discovery.running && <Alert tone="info">{d.discovery.progress || "Reading your website for offerings…"} New ones appear here and are analysed one by one.</Alert>}
          {!d.discovery.running && d.discovery.error && <Alert>{d.discovery.error}</Alert>}
          {!d.discovery.running && !d.discovery.error && d.discovery.at && (
            <p className="text-xs text-muted">Last read your website {formatDate(d.discovery.at)}: {d.discovery.pages ?? 0} pages, {d.discovery.found ?? 0} offerings found, {d.discovery.added ?? 0} new.{d.discovery.skipped ? ` ${d.discovery.skipped} small part${d.discovery.skipped === 1 ? "" : "s"} of the site couldn't be read by the AI; press Find on my website again to retry ${d.discovery.skipped === 1 ? "it" : "them"}.` : ""}</p>
          )}
          {d.total > 0 && (
            <Card>
              <div className="flex flex-wrap items-center gap-4">
                <div className="min-w-0 flex-1">
                  <div className="font-medium">How many posts are about your offerings</div>
                  <div className="text-sm text-muted">About {share}% of the posts the daily run plans take an offering idea (your offerings take turns).
                    My Products takes {d.products_share}%, so up to {room}% is left for offerings.</div>
                </div>
                <input type="range" min={0} max={Math.max(0, room)} step={5} value={Math.min(share, room)} disabled={!canEdit}
                  onChange={(e) => setShare(Number(e.target.value))} onMouseUp={() => saveShare.mutate(share)}
                  onTouchEnd={() => saveShare.mutate(share)} onKeyUp={() => saveShare.mutate(share)} className="w-48" />
                <span className="w-12 text-right font-semibold">{Math.min(share, room)}%</span>
              </div>
            </Card>
          )}
          {d.total > 1 && (
            <div className="flex flex-wrap gap-1.5">
              {[{ id: "all", label: "All" }, ...d.categories.filter((c) => d.counts[c.id])].map((c) => (
                <button key={c.id} type="button" onClick={() => setFilter(c.id)}
                  className={`rounded-full border px-3 py-1 text-xs ${filter === c.id ? "border-primary-500 bg-primary-50 font-semibold text-primary-800" : "border-line text-muted hover:text-ink"}`}>
                  {c.label}{c.id !== "all" && ` · ${d.counts[c.id]}`}
                </button>
              ))}
            </div>
          )}
          {d.total > 8 && (
            <div className="flex flex-wrap items-center gap-2">
              <Input className="max-w-xs" placeholder="Search offerings" value={search} onChange={(e) => setSearch(e.target.value)} />
              {d.groups.length > 0 && (
                <select value={group} onChange={(e) => setGroup(e.target.value)} className="h-10 rounded-lg border border-line bg-surface px-2 text-sm">
                  <option value="">Every section ({d.groups.length})</option>
                  {d.groups.map((g) => <option key={g.name} value={g.name}>{g.name} · {g.count}</option>)}
                </select>
              )}
              <span className="text-xs text-muted">{d.matched} of {d.total} · {d.analysed} analysed</span>
            </div>
          )}
          {d.total === 0 ? (
            <EmptyState title="Find your offerings"
              body="Press Find on my website: the studio reads your website and lists your consultancy, services, custom solutions and AI solutions, then learns each one. Or add one by hand."
              action={canEdit && <Button onClick={() => discover.mutate()} disabled={discover.isPending}><Briefcase size={16} /> Find on my website</Button>} />
          ) : cards.length === 0 && filtered ? (
            <EmptyState title="No offerings match" body="Try another word, section or category." />
          ) : (
            <>
              <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
                {cards.map((o) => <OfferingTile key={o.name} o={o} canEdit={canEdit} onOpen={() => setOpened(o.name)} onEdit={() => setEditing(o)} />)}
              </div>
              <ListFooter rows={cards} total={d.matched ?? d.total} noun={["offering", "offerings"]} groups={[
                { label: "Status", of: (o) => o.status, tones: { ready: "good", error: "danger", running: "warn" } },
                { label: "Category", of: (o) => o.category_label },
                { label: "Added", of: (o) => (o.origin === "website" ? "from the website" : "by hand") },
              ]} />
              {q.hasNextPage && <LoadMore loading={q.isFetchingNextPage} onVisible={() => { if (!q.isFetchingNextPage) q.fetchNextPage(); }} />}
            </>
          )}
        </>
      )}
      {opened && <OfferingDetail name={opened} canEdit={canEdit} onClose={() => setOpened(null)} onEdit={(o) => setEditing(o)} />}
      {editing && d && <OfferingForm initial={editing === "new" ? undefined : editing} categories={d.categories}
        onClose={() => { if (editing !== "new" && opened === editing.name) setOpened(null); setEditing(null); }} />}
    </div>
  );
}
