// My Products: each of your products, learned from its demo and marketed by the daily run.
// Add the demo's sign-in page, a DEMO account and (if the sign-in page asks) the organisation / workspace code; the
// password and code are stored encrypted and never shown again. "Analyse" signs in, reads every screen, and writes a
// profile (modules, features, who it's for) and post ideas. The daily run then turns a share of planned posts into
// posts about your products, with real screenshots. "Write posts now" drafts posts from an idea straight away.
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Boxes, DownloadCloud, KeyRound, Lightbulb, Pencil, Play, Plus, RefreshCw, ScanSearch, Trash2, Wand2, X } from "lucide-react";
import { api } from "../api/client";
import { useAuth } from "../auth/AuthContext";
import { Alert, Badge, Button, Card, EmptyState, Field, Input, Modal, PageHeader, Spinner, Textarea, Toggle, formatDate } from "../components/ui";
import type { AccountBrief } from "./content/shared";
import { ListFooter } from "../components/ListFooter";

type Module = { name: string; what_it_does: string; features: string[] };
type Profile = {
  tagline: string; summary: string; audience: string[]; problems: string[]; modules: Module[];
  differentiators: string[]; integrations: string[];
};
type Idea = { id: string; title: string; angle: string | null; status: string; module: string | null; format: string | null };
type Product = {
  product: string; notes: string; keywords: string[]; urls: string[]; login_url: string; username: string;
  has_password: boolean; has_workspace: boolean; has_demo_link?: boolean; explore: boolean;
  status: "new" | "queued" | "running" | "waiting" | "ready" | "error"; error: string | null; analysed_at: string | null;
  progress?: string | null; retry_at?: string | null;
  screens_read: number; pages: { url: string; title: string }[]; profile: Profile | null; ideas: Idea[];
  screenshots: number; recordings: number;
};
type List = { share: number; products: Product[] };

const KEY = ["products"];
const busy = (p: Product) => p.status === "queued" || p.status === "running" || p.status === "waiting";

// ------------------------------------------------------------------ add / edit
function ProductForm({ initial, onClose }: { initial?: Product; onClose: () => void }) {
  const qc = useQueryClient();
  const [f, setF] = useState({
    product: initial?.product ?? "", notes: initial?.notes ?? "", keywords: (initial?.keywords ?? []).join(", "),
    login_url: initial?.login_url ?? "", username: initial?.username ?? "", password: "", workspace: "",
    clear_workspace: false, urls: (initial?.urls ?? []).join("\n"), explore: initial?.explore ?? true,
    demo_link: "", clear_demo_link: false,
  });
  const set = (k: keyof typeof f) => (e: { target: { value: string } }) => setF({ ...f, [k]: e.target.value });
  const save = useMutation({
    mutationFn: () => api<Product>(initial ? `/products/${encodeURIComponent(initial.product)}` : "/products", {
      method: initial ? "PUT" : "POST",
      json: {
        product: f.product.trim(), notes: f.notes, explore: f.explore,
        keywords: f.keywords.split(",").map((x) => x.trim()).filter(Boolean),
        urls: f.urls.split(/\s+/).map((x) => x.trim()).filter(Boolean),
        login_url: f.login_url.trim() || null, username: f.username.trim() || null,
        password: f.password || null, workspace: f.workspace.trim() || null, clear_workspace: f.clear_workspace,
        demo_link: f.demo_link.trim() || null, clear_demo_link: f.clear_demo_link,
      },
    }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: KEY }); onClose(); },
  });
  return (
    <Modal title={initial ? `Edit ${initial.product}` : "Add a product"} onClose={onClose} wide>
      <form className="space-y-4" onSubmit={(e) => { e.preventDefault(); save.mutate(); }}>
        {save.error && <Alert>{(save.error as Error).message}</Alert>}
        <div className="grid gap-4 sm:grid-cols-2">
          <Field label="Product name"><Input required maxLength={80} value={f.product} onChange={set("product")} placeholder="HRP HRMS" /></Field>
          <Field label="Words that identify it in a post" hint="Comma-separated, e.g. HRMS, payroll, attendance">
            <Input value={f.keywords} onChange={set("keywords")} />
          </Field>
        </div>
        <Field label="What it is, in your words (optional)" hint="Helps the analysis: who it's for, what makes it different.">
          <Textarea rows={2} maxLength={2000} value={f.notes} onChange={set("notes")} />
        </Field>
        <div className="rounded-lg border border-slate-200 p-4 dark:border-slate-700">
          <div className="mb-3 flex items-center gap-2 font-medium"><KeyRound size={16} /> Demo sign-in</div>
          <Alert tone="info">Use a <b>demo account with sample data only</b>: screenshots of it appear in public posts.
            The password and workspace code are encrypted and never shown again. The studio only opens links in the app:
            it never presses buttons or changes anything (except "sign in"), and never opens sign-out, delete, billing,
            password or export pages. Sign-ins that send a code to a phone or email, or show a CAPTCHA, can't be automated.</Alert>
          <div className="mt-3 grid gap-4 sm:grid-cols-2">
            <Field label="Demo sign-in page"><Input type="url" value={f.login_url} onChange={set("login_url")} placeholder="https://demo.yourproduct.com/login" /></Field>
            <Field label="Organisation / workspace code" hint={initial?.has_workspace ? "Saved. Leave empty to keep it." : "Only if the sign-in page asks for one."}>
              <Input value={f.workspace} onChange={set("workspace")} autoComplete="off" placeholder={initial?.has_workspace ? "••••••" : ""} disabled={f.clear_workspace} />
            </Field>
            <Field label="Username or email"><Input value={f.username} onChange={set("username")} autoComplete="off" /></Field>
            <Field label="Password" hint={initial?.has_password ? "Saved. Leave empty to keep it." : undefined}>
              <Input type="password" value={f.password} onChange={set("password")} autoComplete="new-password" placeholder={initial?.has_password ? "••••••" : ""} />
            </Field>
          </div>
          {initial?.has_workspace && (
            <label className="mt-2 flex items-center gap-2 text-sm">
              <input type="checkbox" checked={f.clear_workspace} onChange={(e) => setF({ ...f, clear_workspace: e.target.checked })} />
              Remove the saved workspace code
            </label>
          )}
          <div className="mt-4 border-t border-line pt-3">
            <Field label="Or a demo link (signs in when opened)"
              hint={initial?.has_demo_link ? "Saved. Leave empty to keep it." : "Use this when the sign-in page has a CAPTCHA or two-step sign-in: a pre-signed link to the demo (e.g. from your demo-link tool). Kept encrypted and never put in posts."}>
              <Input type="url" value={f.demo_link} onChange={(e) => setF({ ...f, demo_link: e.target.value })} autoComplete="off"
                placeholder={initial?.has_demo_link ? "••••••" : "https://demo.yourproduct.com/c/…"} disabled={f.clear_demo_link} />
            </Field>
            {initial?.has_demo_link && (
              <label className="mt-2 flex items-center gap-2 text-sm">
                <input type="checkbox" checked={f.clear_demo_link} onChange={(e) => setF({ ...f, clear_demo_link: e.target.checked })} />
                Remove the saved demo link
              </label>
            )}
          </div>
          <div className="mt-3"><Toggle checked={f.explore} onChange={(v) => setF({ ...f, explore: v })} label="Also capture the main menu pages as screenshots and recordings for posts" /></div>
        </div>
        <Field label="Public pages about it (optional)" hint="Product page, features, pricing: one per line. Posts may link to the first one.">
          <Textarea rows={2} value={f.urls} onChange={set("urls")} placeholder="https://hrpai.in/products/hrms" />
        </Field>
        <div className="flex justify-end gap-2">
          <Button type="button" variant="ghost" onClick={onClose}>Cancel</Button>
          <Button type="submit" disabled={save.isPending}>{save.isPending ? "Saving…" : initial ? "Save and analyse again" : "Add and analyse"}</Button>
        </div>
      </form>
    </Modal>
  );
}

// ------------------------------------------------------------------ write posts now
function WriteNow({ product, idea, onClose }: { product: Product; idea: Idea; onClose: () => void }) {
  const accounts = useQuery({ queryKey: ["social-accounts"], queryFn: () => api<AccountBrief[]>("/social/accounts") });
  const [ids, setIds] = useState<string[]>([]);
  const [done, setDone] = useState<number | null>(null);
  const live = (accounts.data ?? []).filter((a) => a.status === "connected");
  const brief = [idea.title, idea.angle && `Angle: ${idea.angle}`, product.profile && `About ${product.product}: ${product.profile.summary}`,
    ...(product.profile?.modules ?? []).filter((m) => !idea.module || m.name === idea.module).slice(0, 3)
      .map((m) => `${m.name}: ${m.what_it_does}${m.features.length ? ` (${m.features.join(", ")})` : ""}`),
    product.urls[0] && `Product page: ${product.urls[0]}`].filter(Boolean).join("\n").slice(0, 3900);
  const go = useMutation({
    mutationFn: () => api<{ posts: unknown[] }>("/content/posts/compose", {
      method: "POST", json: { account_ids: ids, brief, then: "review", link_url: product.urls[0] || null },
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

// ------------------------------------------------------------------ one product
function ProductCard({ p, canEdit, onEdit }: { p: Product; canEdit: boolean; onEdit: () => void }) {
  const qc = useQueryClient();
  const [open, setOpen] = useState(false);
  const [writing, setWriting] = useState<Idea | null>(null);
  const refresh = () => qc.invalidateQueries({ queryKey: KEY });
  const name = encodeURIComponent(p.product);
  const analyse = useMutation({ mutationFn: () => api(`/products/${name}/analyse`, { method: "POST" }), onSuccess: refresh });
  const more = useMutation({ mutationFn: () => api(`/products/${name}/ideas`, { method: "POST" }), onSuccess: () => setTimeout(refresh, 8000) });
  const remove = useMutation({ mutationFn: () => api(`/products/${name}`, { method: "DELETE" }), onSuccess: refresh });
  const drop = useMutation({ mutationFn: (id: string) => api(`/products/ideas/${id}`, { method: "DELETE" }), onSuccess: refresh });
  const prof = p.profile;
  const planned = p.ideas.filter((i) => i.status === "new");
  const used = p.ideas.filter((i) => i.status === "used");
  const err = analyse.error || more.error || remove.error;
  return (
    <Card>
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="flex items-center gap-2">
            <h3 className="text-lg font-semibold">{p.product}</h3>
            {p.status === "waiting" ? <Badge>Waiting to retry</Badge> : p.status === "queued" ? <Badge tone="brand">Starting…</Badge>
              : busy(p) ? <Badge tone="brand">Analysing…</Badge> : p.status === "ready" ? <Badge tone="accent">Analysed</Badge>
              : p.status === "error" ? <Badge tone="danger">Couldn't analyse</Badge> : <Badge>Not analysed yet</Badge>}
          </div>
          {prof?.tagline && <p className="text-sm text-muted">{prof.tagline}</p>}
          <p className="mt-1 text-xs text-muted">
            {p.login_url ? <>Demo: {p.login_url} · {p.username}{p.has_workspace ? " · workspace code saved" : ""}{p.has_demo_link ? " · demo link saved" : ""}</> : p.has_demo_link ? "Demo link saved" : p.urls[0]}
            {p.analysed_at && <> · analysed {formatDate(p.analysed_at)} · {p.screens_read} screens read</>}
            {(p.screenshots > 0 || p.recordings > 0) && <> · {p.screenshots} screenshots, {p.recordings} recordings</>}
          </p>
        </div>
        {canEdit && (
          <div className="flex flex-wrap gap-2">
            <Button variant="secondary" disabled={(busy(p) && p.status !== "waiting") || analyse.isPending} onClick={() => analyse.mutate()}><ScanSearch size={16} /> {p.status === "waiting" ? "Try now" : p.analysed_at ? "Analyse again" : "Analyse"}</Button>
            <Button variant="ghost" onClick={onEdit}><Pencil size={16} /> Edit</Button>
            <Button variant="ghost" onClick={() => { if (confirm(`Remove ${p.product}? Its planned post ideas and its profile go too; published posts stay.`)) remove.mutate(); }}><Trash2 size={16} /></Button>
          </div>
        )}
      </div>
      {err && <div className="mt-3"><Alert>{(err as Error).message}</Alert></div>}
      {p.status === "error" && p.error && <div className="mt-3"><Alert>{p.error}</Alert></div>}
      {busy(p) && (
        <p className="mt-3 text-sm text-muted">
          {p.status === "waiting"
            ? <>{p.progress || "The last try didn't finish."} {p.retry_at && <>It tries again at {new Date(p.retry_at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}, or press Try now.</>}</>
            : p.status === "queued" ? "Waiting for the background worker to start the analysis…"
            : <>{p.progress || "Signing in to the demo and reading every screen."} This takes a few minutes; you can leave this page.</>}
        </p>
      )}

      {prof && (
        <div className="mt-4 space-y-3">
          <p className="text-sm">{prof.summary}</p>
          <div className="flex flex-wrap gap-1.5">{prof.audience.map((a) => <Badge key={a}>{a}</Badge>)}</div>
          <button className="text-sm font-medium text-brand hover:underline" onClick={() => setOpen(!open)}>
            {open ? "Hide" : "Show"} {prof.modules.length} modules and what sets it apart
          </button>
          {open && (
            <div className="grid gap-3 sm:grid-cols-2">
              {prof.modules.map((m) => (
                <div key={m.name} className="rounded-lg border border-slate-200 p-3 text-sm dark:border-slate-700">
                  <div className="font-medium">{m.name}</div>
                  <div className="text-muted">{m.what_it_does}</div>
                  {m.features.length > 0 && <ul className="mt-1 list-disc pl-5 text-muted">{m.features.map((x) => <li key={x}>{x}</li>)}</ul>}
                </div>
              ))}
              {(prof.problems.length > 0 || prof.differentiators.length > 0) && (
                <div className="rounded-lg border border-slate-200 p-3 text-sm sm:col-span-2 dark:border-slate-700">
                  {prof.problems.length > 0 && <><div className="font-medium">Problems it solves</div><ul className="mb-2 list-disc pl-5">{prof.problems.map((x) => <li key={x}>{x}</li>)}</ul></>}
                  {prof.differentiators.length > 0 && <><div className="font-medium">What sets it apart</div><ul className="list-disc pl-5">{prof.differentiators.map((x) => <li key={x}>{x}</li>)}</ul></>}
                </div>
              )}
            </div>
          )}
        </div>
      )}

      {p.ideas.length > 0 && (
        <div className="mt-4">
          <div className="mb-2 flex items-center justify-between gap-2">
            <div className="flex items-center gap-2 font-medium"><Lightbulb size={16} /> Post ideas
              <span className="text-sm font-normal text-muted">{planned.length} waiting for the daily run · {used.length} used</span></div>
            {canEdit && <Button variant="ghost" disabled={more.isPending} onClick={() => more.mutate()}><RefreshCw size={16} /> More ideas</Button>}
          </div>
          <ul className="divide-y divide-line">
            {[...planned, ...used].slice(0, 30).map((i) => (
              <li key={i.id} className="flex items-start justify-between gap-3 py-2 text-sm">
                <div className={i.status === "used" ? "text-muted opacity-70" : ""}>
                  <div>{i.title}{i.status === "used" && " (used)"}</div>
                  {(i.angle || i.module || i.format) && <div className="text-xs text-muted">{[i.module, i.format, i.angle].filter(Boolean).join(" · ")}</div>}
                </div>
                {canEdit && i.status === "new" && (
                  <div className="flex shrink-0 gap-1">
                    <Button variant="ghost" onClick={() => setWriting(i)} title="Write posts from this idea now"><Wand2 size={15} /></Button>
                    <Button variant="ghost" onClick={() => drop.mutate(i.id)} title="Drop this idea"><X size={15} /></Button>
                  </div>
                )}
              </li>
            ))}
          </ul>
        </div>
      )}
      {writing && <WriteNow product={p} idea={writing} onClose={() => setWriting(null)} />}
    </Card>
  );
}

// ------------------------------------------------------------------ page
const SANCHALAN_SLUG_KEY = "dm.sanchalan.workspace";

function ImportModal({ onClose }: { onClose: () => void }) {
  const qc = useQueryClient();
  const [workspace, setWorkspace] = useState(() => {
    try { return localStorage.getItem(SANCHALAN_SLUG_KEY) || ""; } catch { return ""; }
  });
  const [result, setResult] = useState<{ imported: number; updated: number; found: number } | null>(null);
  const run = useMutation({
    mutationFn: () => api<{ imported: number; updated: number; found: number }>(
      "/products/import/sanchalan", { method: "POST", json: { workspace: workspace.trim() } }),
    onSuccess: (r) => { try { localStorage.setItem(SANCHALAN_SLUG_KEY, workspace.trim()); } catch { /* ignore */ }
      setResult(r); qc.invalidateQueries({ queryKey: KEY }); },
  });
  return (
    <Modal title="Import from SanchalanOS" onClose={onClose}>
      <div className="space-y-4">
        <p className="text-sm text-muted">
          Pull products from your SanchalanOS Showcase into My Products, so you don't re-enter them. Only products
          you've <strong>published and made public</strong> in the Showcase are imported. Each one is queued for the
          usual analysis automatically.
        </p>
        <Field label="SanchalanOS workspace" hint="Your workspace slug on SanchalanOS (e.g. the part shown in Settings).">
          <Input value={workspace} onChange={(e) => setWorkspace(e.target.value)} placeholder="hrp-ai-llp" autoFocus />
        </Field>
        {run.error && <Alert>{(run.error as Error).message}</Alert>}
        {result && (
          <Alert tone="info">
            {result.found === 0
              ? "No published, public products found in that workspace's Showcase."
              : `Imported ${result.imported} and updated ${result.updated} product${result.imported + result.updated === 1 ? "" : "s"}. Analysis has been queued.`}
          </Alert>
        )}
        <div className="flex justify-end gap-2">
          <Button type="button" variant="ghost" onClick={onClose}>{result ? "Done" : "Cancel"}</Button>
          <Button type="button" disabled={!workspace.trim() || run.isPending} onClick={() => run.mutate()}>
            <DownloadCloud size={16} /> {run.isPending ? "Importing…" : "Import"}
          </Button>
        </div>
      </div>
    </Modal>
  );
}

export default function Products() {
  const { can } = useAuth();
  const canEdit = can("content.create");
  const qc = useQueryClient();
  const q = useQuery({
    queryKey: KEY, queryFn: () => api<List>("/products"),
    refetchInterval: (query) => ((query.state.data as List | undefined)?.products.some(busy) ? 5000 : false),
  });
  const [editing, setEditing] = useState<Product | "new" | null>(null);
  const [importing, setImporting] = useState(false);
  const isAdmin = can("org.settings.manage");
  const [runMsg, setRunMsg] = useState<string | null>(null);
  const runNow = useMutation({
    mutationFn: () => api<{ message: string }>("/jobs/run-now", { method: "POST" }),
    onSuccess: (r) => { setRunMsg(r.message); setTimeout(() => qc.invalidateQueries({ queryKey: KEY }), 5000); },
    onError: (e) => setRunMsg((e as Error).message),
  });
  const [share, setShare] = useState(40);
  useEffect(() => { if (q.data) setShare(q.data.share); }, [q.data]);
  const saveShare = useMutation({
    mutationFn: (v: number) => api("/products/settings", { method: "PUT", json: { share: v } }),
    onSuccess: () => qc.invalidateQueries({ queryKey: KEY }),
  });
  const list = q.data?.products ?? [];
  const anyBusy = list.some(busy);
  return (
    <div className="space-y-6">
      <PageHeader title="My Products"
        description="Your products, learned from their demos. The studio signs in to each demo, reads every screen, and plans, writes and publishes posts and blogs about them at your daily time, with real screenshots, to bring in clients."
        action={canEdit && (
          <div className="flex flex-wrap gap-2">
            {isAdmin && anyBusy && (
              <Button variant="secondary" disabled={runNow.isPending} onClick={() => runNow.mutate()} title="Run queued background tasks now instead of waiting for the scheduled run">
                <Play size={16} /> {runNow.isPending ? "Starting…" : "Run tasks now"}
              </Button>
            )}
            <Button variant="secondary" onClick={() => setImporting(true)}><DownloadCloud size={16} /> Import from SanchalanOS</Button>
            <Button onClick={() => setEditing("new")}><Plus size={16} /> Add a product</Button>
          </div>
        )} />
      {runMsg && <Alert tone="info">{runMsg}</Alert>}
      {q.isLoading ? <Spinner /> : q.error ? <Alert>{(q.error as Error).message}</Alert> : (
        <>
          {list.length > 0 && (
            <Card>
              <div className="flex flex-wrap items-center gap-4">
                <div className="min-w-0 flex-1">
                  <div className="font-medium">How many posts are about your products</div>
                  <div className="text-sm text-muted">Of the posts the daily run plans, about {share}% take a product idea (your products take turns). The rest stay on your other topics and news.</div>
                </div>
                <input type="range" min={0} max={100} step={5} value={share} disabled={!canEdit}
                  onChange={(e) => setShare(Number(e.target.value))} onMouseUp={() => saveShare.mutate(share)}
                  onTouchEnd={() => saveShare.mutate(share)} onKeyUp={() => saveShare.mutate(share)} className="w-48" />
                <span className="w-12 text-right font-semibold">{share}%</span>
              </div>
            </Card>
          )}
          {list.length === 0 ? (
            <EmptyState title="Add your first product"
              body="Give its demo sign-in page and a demo account (and the organisation or workspace code, if it has one). The studio reads the whole product and starts planning posts that win clients."
              action={canEdit && <Button onClick={() => setEditing("new")}><Boxes size={16} /> Add a product</Button>} />
          ) : <>{list.map((p) => <ProductCard key={p.product} p={p} canEdit={canEdit} onEdit={() => setEditing(p)} />)}
            <ListFooter rows={list} noun={["product", "products"]} groups={[{ label: "Status", of: (p) => p.status, tones: { ready: "good", error: "danger", running: "warn" } }]}
              sums={[{ label: "Screens read", value: list.reduce((a, p) => a + p.screens_read, 0) }, { label: "Post ideas", value: list.reduce((a, p) => a + p.ideas.length, 0) }]} /></>}
        </>
      )}
      {editing && <ProductForm initial={editing === "new" ? undefined : editing} onClose={() => setEditing(null)} />}
      {importing && <ImportModal onClose={() => setImporting(false)} />}
    </div>
  );
}
