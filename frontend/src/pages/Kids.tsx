// Kids Social: animated stories, rhymes, songs, lullabies and learning videos for children under 12, made with the
// computer's GPU and local AI models and published on the kids channels (YouTube "made for kids", Instagram,
// Facebook). Series → episodes (planned by AI or your own idea) → a script per language, checked for children →
// videos. Kids videos only ever go to the kids channels connected here.
import { useState } from "react";
import { Link, Route, Routes, useNavigate, useParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, Baby, CheckCircle2, ExternalLink, Plus, RefreshCw, ShieldAlert, Sparkles, Trash2, Wand2 } from "lucide-react";
import { api } from "../api/client";
import { useJob } from "../api/hooks";
import { useAuth } from "../auth/AuthContext";
import { PlatformLogo } from "../components/PlatformLogo";
import { Alert, Badge, Button, Card, EmptyState, Field, Input, Modal, PageHeader, Select, Spinner, StatusBadge, Tabs, Textarea, Toggle } from "../components/ui";

type Kind = { id: string; label: string; sung: boolean; brief: string };
type Catalog = { kinds: Kind[]; age_bands: { id: string; label: string }[]; languages: { id: string; name: string }[] };
type Account = { id: string; platform: string; name: string; handle: string | null; status: string; profile_url: string | null };
type Channels = { accounts: Account[]; voices: { id: string; name: string }[] };
type Character = { name: string; look: string; personality: string };
type Series = {
  id: string; title: string; kind: string; age_band: string; description: string; languages: string[];
  formats: Record<string, boolean>; account_ids: Record<string, string[]>; characters: Character[]; status: string;
  auto_publish: boolean; motion: string; voice_profile: string | null; channel_name: string | null; hindi_singing: boolean;
  music: string; episodes?: Record<string, number> | EpisodeRow[];
};
type Safety = { ok: boolean; problems: string[]; note?: string; score?: number };
type EpisodeRow = { id: string; n: number; title: string; idea: string; status: string; langs: string[];
  safety: Record<string, Safety>; posts: Record<string, number>; made_at: string | null };
type Scene = { visual: string; text: string; mood: string };
type Script = { title: string; description: string; hashtags: string[]; moral: string; scenes: Scene[]; short_scenes: Scene[];
  song?: { lyrics: string[]; tags: string } };
type Media = { id: string; kind: string; url: string; thumb_url?: string | null };
type KPost = { id: string; platform: string; status: string; title: string | null; error: string | null; external_url: string | null;
  kids_format: string; lang: string; media: Media[]; account?: { name: string } | null; scheduled_at: string | null };
type Episode = EpisodeRow & { scripts: Record<string, Script>; posts: KPost[] & Record<string, number> };

const LANG: Record<string, string> = { en: "English", hi: "Hindi" };
const FORMAT: Record<string, string> = { video: "Full episode (16:9, 2-4 min) — YouTube, Facebook", short: "Short (9:16, under a minute) — YouTube Shorts, Instagram & Facebook Reels" };
const EP_STATUS: Record<string, string> = { idea: "Idea", writing: "Writing…", scripted: "Checked ✓", blocked: "Needs a fix", made: "Videos made" };

const useCatalog = () => useQuery({ queryKey: ["kids", "catalog"], queryFn: () => api<Catalog>("/kids/catalog"), staleTime: 300_000 });
const useChannels = () => useQuery({ queryKey: ["kids", "channels"], queryFn: () => api<Channels>("/kids/channels") });

function JobNote({ jobId, label, onDone }: { jobId: string | null; label: string; onDone: () => void }) {
  const job = useJob(jobId, onDone);
  if (!jobId || !job || job.status === "done") return null;
  if (job.status === "failed") return <Alert>{job.error || "That didn't work."}</Alert>;
  return <div className="flex items-center gap-2 text-sm text-muted"><Spinner /> {job.progress || label}</div>;
}

// ------------------------------------------------------------------ channels
function ChannelsCard() {
  const { can } = useAuth();
  const ch = useChannels();
  const qc = useQueryClient();
  const connect = useMutation({ mutationFn: (provider: string) => api<{ authorize_url: string }>("/kids/channels/connect", { method: "POST", body: JSON.stringify({ provider }) }),
    onSuccess: (r) => { window.location.href = r.authorize_url; } });
  const remove = useMutation({ mutationFn: (id: string) => api(`/kids/channels/${id}`, { method: "DELETE" }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["kids"] }) });
  const accs = ch.data?.accounts ?? [];
  return (
    <Card className="p-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="max-w-2xl">
          <div className="font-semibold">Kids channels</div>
          <p className="mt-1 text-sm text-muted">The YouTube channel, Instagram and Facebook page for children. Sign in with the
            kids Google account (it's added next to the studio's own, never replacing it). Kids videos only go to these channels,
            and nothing else is posted on them. YouTube videos are marked “made for kids”, as the law requires.</p>
        </div>
        {can("kids.manage") && (
          <div className="flex flex-wrap gap-2">
            <Button variant="secondary" className="h-8 px-3 text-sm" disabled={connect.isPending} onClick={() => connect.mutate("google")}>
              <PlatformLogo platform="youtube" size={16} /> Connect YouTube</Button>
            <Button variant="secondary" className="h-8 px-3 text-sm" disabled={connect.isPending} onClick={() => connect.mutate("meta")}>
              <PlatformLogo platform="instagram" size={16} /> Connect Instagram & Facebook</Button>
          </div>
        )}
      </div>
      {connect.error && <div className="mt-2"><Alert>{(connect.error as Error).message}</Alert></div>}
      {ch.isLoading ? <Spinner /> : accs.length === 0 ? (
        <p className="mt-3 text-sm text-amber-700">No kids channel yet. Connect one to publish.</p>
      ) : (
        <ul className="mt-3 flex flex-wrap gap-2">
          {accs.map((a) => (
            <li key={a.id} className="flex items-center gap-2 rounded-lg border border-line px-3 py-1.5 text-sm">
              <PlatformLogo platform={a.platform} size={16} />
              {a.profile_url ? <a href={a.profile_url} target="_blank" rel="noreferrer" className="hover:underline">{a.name}</a> : a.name}
              {a.status !== "connected" && <Badge tone="danger">{a.status}</Badge>}
              {can("kids.manage") && <button className="text-muted hover:text-red-600" title="Remove"
                onClick={() => { if (confirm(`Remove ${a.name} from Kids Social?`)) remove.mutate(a.id); }}><Trash2 size={14} /></button>}
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}

// ------------------------------------------------------------------ series form
function AccountPicker({ value, onChange }: { value: Record<string, string[]>; onChange: (v: Record<string, string[]>) => void }) {
  const ch = useChannels();
  const accs = ch.data?.accounts ?? [];
  const ok = (f: string, a: Account) => f === "short" || a.platform === "youtube" || a.platform === "facebook_page";
  return (
    <div className="space-y-2">
      {(["video", "short"] as const).map((f) => (
        <div key={f}>
          <div className="text-xs font-medium text-slate-700">{FORMAT[f]}</div>
          <div className="mt-1 flex flex-wrap gap-2">
            {accs.filter((a) => ok(f, a)).map((a) => {
              const on = (value[f] ?? []).includes(a.id);
              return (
                <label key={a.id} className={`flex cursor-pointer items-center gap-1.5 rounded-md border px-2 py-1 text-sm ${on ? "border-primary-500 bg-primary-50" : "border-line"}`}>
                  <input type="checkbox" checked={on} onChange={() => onChange({ ...value, [f]: on ? (value[f] ?? []).filter((x) => x !== a.id) : [...(value[f] ?? []), a.id] })} />
                  <PlatformLogo platform={a.platform} size={14} /> {a.name}
                </label>
              );
            })}
            {accs.filter((a) => ok(f, a)).length === 0 && <span className="text-xs text-muted">Connect a kids channel first.</span>}
          </div>
        </div>
      ))}
    </div>
  );
}

function NewSeries({ onClose }: { onClose: () => void }) {
  const cat = useCatalog();
  const nav = useNavigate();
  const [v, setV] = useState({ title: "", kind: "story", age_band: "4-7", description: "", languages: ["en", "hi"],
    formats: { video: true, short: true } as Record<string, boolean>, account_ids: {} as Record<string, string[]> });
  const create = useMutation({ mutationFn: () => api<Series>("/kids/series", { method: "POST", body: JSON.stringify(v) }),
    onSuccess: (s) => nav(`/kids/${s.id}`) });
  if (!cat.data) return <Modal title="New kids series" onClose={onClose}><Spinner /></Modal>;
  return (
    <Modal title="New kids series" onClose={onClose} wide>
      <form className="space-y-4" onSubmit={(e) => { e.preventDefault(); create.mutate(); }}>
        <Field label="Series name"><Input required minLength={2} value={v.title} placeholder="e.g. Golu's little lessons" onChange={(e) => setV({ ...v, title: e.target.value })} /></Field>
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label="Kind">
            <Select value={v.kind} onChange={(e) => setV({ ...v, kind: e.target.value })}>
              {cat.data.kinds.map((k) => <option key={k.id} value={k.id}>{k.label}</option>)}
            </Select>
          </Field>
          <Field label="Age">
            <Select value={v.age_band} onChange={(e) => setV({ ...v, age_band: e.target.value })}>
              {cat.data.age_bands.map((a) => <option key={a.id} value={a.id}>{a.id} years</option>)}
            </Select>
          </Field>
        </div>
        <Field label="What is it about?" hint="Setting, mood, what children learn. Characters are created for you (original ones, never borrowed).">
          <Textarea rows={3} value={v.description} onChange={(e) => setV({ ...v, description: e.target.value })}
            placeholder="Gentle moral stories in an Indian village with a little elephant and his friends." />
        </Field>
        <Field label="Languages">
          <div className="flex gap-3 text-sm">{cat.data.languages.map((l) => (
            <label key={l.id} className="flex items-center gap-1.5"><input type="checkbox" checked={v.languages.includes(l.id)}
              onChange={() => setV({ ...v, languages: v.languages.includes(l.id) ? v.languages.filter((x) => x !== l.id) : [...v.languages, l.id] })} /> {l.name}</label>
          ))}</div>
        </Field>
        <Field label="Formats and channels">
          <div className="mb-2 flex gap-3 text-sm">{(["video", "short"] as const).map((f) => (
            <label key={f} className="flex items-center gap-1.5"><input type="checkbox" checked={!!v.formats[f]}
              onChange={() => setV({ ...v, formats: { ...v.formats, [f]: !v.formats[f] } })} /> {f === "video" ? "Full episodes" : "Shorts / Reels"}</label>
          ))}</div>
          <AccountPicker value={v.account_ids} onChange={(a) => setV({ ...v, account_ids: a })} />
        </Field>
        {create.error && <Alert>{(create.error as Error).message}</Alert>}
        <div className="flex justify-end gap-2">
          <Button type="button" variant="ghost" onClick={onClose}>Cancel</Button>
          <Button type="submit" disabled={create.isPending || !v.title.trim()}><Plus size={15} /> Create and plan episodes</Button>
        </div>
      </form>
    </Modal>
  );
}

function SeriesList() {
  const { can } = useAuth();
  const [open, setOpen] = useState(false);
  const q = useQuery({ queryKey: ["kids", "series"], queryFn: () => api<Series[]>("/kids/series") });
  const cat = useCatalog();
  return (
    <div className="space-y-4">
      <PageHeader title="Kids Social" description="Animated stories, rhymes, songs and learning videos for children under 12, made on your computer's GPU with local AI models."
        action={can("kids.create") && <Button onClick={() => setOpen(true)}><Plus size={16} /> New series</Button>} />
      <ChannelsCard />
      {q.isLoading ? <Spinner /> : (q.data ?? []).length === 0 ? (
        <EmptyState title="No series yet" body="Start with a series: stories, rhymes, songs, lullabies or learning. Episodes are planned for you."
          action={can("kids.create") && <Button onClick={() => setOpen(true)}><Plus size={16} /> New series</Button>} />
      ) : (
        <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
          {(q.data ?? []).map((s) => {
            const counts = (s.episodes ?? {}) as Record<string, number>;
            return (
              <Link key={s.id} to={`/kids/${s.id}`}>
                <Card className="h-full p-4 transition hover:border-primary-400">
                  <div className="flex items-start justify-between gap-2">
                    <div className="font-semibold">{s.title}</div>
                    {s.status === "paused" && <Badge>Paused</Badge>}
                  </div>
                  <div className="mt-1 flex flex-wrap gap-1.5 text-xs">
                    <Badge tone="brand">{cat.data?.kinds.find((k) => k.id === s.kind)?.label ?? s.kind}</Badge>
                    <Badge>{s.age_band} yrs</Badge>
                    {s.languages.map((l) => <Badge key={l}>{LANG[l] ?? l}</Badge>)}
                    {s.auto_publish && <Badge tone="accent">Publishes automatically</Badge>}
                  </div>
                  <p className="mt-2 line-clamp-2 text-sm text-muted">{s.description}</p>
                  <div className="mt-2 text-xs text-muted">
                    {Object.entries(counts).map(([k, n]) => `${n} ${EP_STATUS[k]?.toLowerCase() ?? k}`).join(" · ") || "Planning episodes…"}
                  </div>
                </Card>
              </Link>
            );
          })}
        </div>
      )}
      {open && <NewSeries onClose={() => setOpen(false)} />}
    </div>
  );
}

// ------------------------------------------------------------------ series view
function SettingsCard({ s, onSaved }: { s: Series; onSaved: () => void }) {
  const { can } = useAuth();
  const ch = useChannels();
  const save = useMutation({ mutationFn: (b: object) => api(`/kids/series/${s.id}`, { method: "PATCH", body: JSON.stringify(b) }), onSuccess: onSaved });
  const edit = can("kids.create");
  return (
    <Card className="space-y-4 p-4">
      <div className="font-semibold">Settings</div>
      <div className="grid gap-4 md:grid-cols-2">
        <Field label="Who speaks" hint="A voice from Settings → Voice (yours, or anyone who recorded and agreed), or the standard child-friendly voices.">
          <Select disabled={!edit} value={s.voice_profile ?? ""} onChange={(e) => save.mutate({ voice_profile: e.target.value })}>
            <option value="">Account / default voice</option>
            <option value="standard">Standard voices (child-friendly)</option>
            {(ch.data?.voices ?? []).map((v) => <option key={v.id} value={v.id}>{v.name}</option>)}
          </Select>
        </Field>
        <Field label="Animation" hint="AI clips use the video model in ComfyUI on your computer (Wan): much slower, more movement.">
          <Select disabled={!edit} value={s.motion} onChange={(e) => save.mutate({ motion: e.target.value })}>
            <option value="stills">3D pictures with a gentle camera move (fast)</option>
            <option value="ai_clips">AI-animated clips (local video model, slow)</option>
          </Select>
        </Field>
        <Field label="Channel name on the end card"><Input disabled={!edit} defaultValue={s.channel_name ?? ""} placeholder={s.title}
          onBlur={(e) => e.target.value !== (s.channel_name ?? "") && save.mutate({ channel_name: e.target.value })} /></Field>
        <Field label="Music under the narration">
          <Select disabled={!edit} value={s.music} onChange={(e) => save.mutate({ music: e.target.value })}>
            <option value="on">Soft music</option><option value="none">No music</option>
          </Select>
        </Field>
      </div>
      {["rhyme", "song", "lullaby"].includes(s.kind) && (
        <Toggle checked={s.hindi_singing} disabled={!edit} onChange={(v) => save.mutate({ hindi_singing: v })}
          label="Sing the Hindi versions too (the song model is strongest in English; otherwise Hindi is chanted in rhythm)" />
      )}
      <Toggle checked={s.auto_publish} disabled={!can("kids.publish")} onChange={(v) => save.mutate({ auto_publish: v })}
        label="Publish automatically once a video is made and passes the checks (otherwise you approve each one)" />
      <Field label="Channels for each format"><AccountPicker value={s.account_ids} onChange={(a) => save.mutate({ account_ids: a })} /></Field>
      <div className="flex flex-wrap gap-3 text-sm">
        {(["video", "short"] as const).map((f) => (
          <label key={f} className="flex items-center gap-1.5"><input type="checkbox" disabled={!edit} checked={!!s.formats[f]}
            onChange={() => save.mutate({ formats: { ...s.formats, [f]: !s.formats[f] } })} /> {f === "video" ? "Make full episodes" : "Make shorts / reels"}</label>
        ))}
        {["en", "hi"].map((l) => (
          <label key={l} className="flex items-center gap-1.5"><input type="checkbox" disabled={!edit} checked={s.languages.includes(l)}
            onChange={() => save.mutate({ languages: s.languages.includes(l) ? s.languages.filter((x) => x !== l) : [...s.languages, l] })} /> {LANG[l]}</label>
        ))}
        <label className="flex items-center gap-1.5"><input type="checkbox" disabled={!edit} checked={s.status === "paused"}
          onChange={() => save.mutate({ status: s.status === "paused" ? "active" : "paused" })} /> Paused</label>
      </div>
      {save.error && <Alert>{(save.error as Error).message}</Alert>}
    </Card>
  );
}

function CharactersCard({ s, onSaved }: { s: Series; onSaved: () => void }) {
  const { can } = useAuth();
  const [rows, setRows] = useState<Character[] | null>(null);
  const cur = rows ?? s.characters;
  const save = useMutation({ mutationFn: (c: Character[]) => api(`/kids/series/${s.id}`, { method: "PATCH", body: JSON.stringify({ characters: c }) }),
    onSuccess: () => { setRows(null); onSaved(); } });
  const suggest = useMutation({ mutationFn: () => api<{ characters: Character[] }>(`/kids/series/${s.id}/characters`, { method: "POST" }),
    onSuccess: (r) => setRows(r.characters) });
  const edit = can("kids.create");
  return (
    <Card className="space-y-3 p-4">
      <div className="flex items-center justify-between">
        <div><div className="font-semibold">Characters</div>
          <p className="text-xs text-muted">Original recurring characters. “Looks” is added to every picture so they stay the same.</p></div>
        {edit && <Button variant="ghost" className="h-8 px-2 text-sm" disabled={suggest.isPending} onClick={() => suggest.mutate()}><Sparkles size={14} /> Suggest</Button>}
      </div>
      {cur.length === 0 && <p className="text-sm text-muted">They're created with the first episodes.</p>}
      {cur.map((c, i) => (
        <div key={i} className="grid gap-2 rounded-lg border border-line p-2 md:grid-cols-[140px_1fr_1fr_auto]">
          <Input disabled={!edit} value={c.name} onChange={(e) => setRows(cur.map((x, j) => j === i ? { ...x, name: e.target.value } : x))} />
          <Input disabled={!edit} value={c.look} placeholder="Looks (English)" onChange={(e) => setRows(cur.map((x, j) => j === i ? { ...x, look: e.target.value } : x))} />
          <Input disabled={!edit} value={c.personality} placeholder="Personality" onChange={(e) => setRows(cur.map((x, j) => j === i ? { ...x, personality: e.target.value } : x))} />
          {edit && <button className="text-muted hover:text-red-600" onClick={() => setRows(cur.filter((_, j) => j !== i))}><Trash2 size={14} /></button>}
        </div>
      ))}
      {edit && (
        <div className="flex gap-2">
          <Button variant="ghost" className="h-8 px-2 text-sm" onClick={() => setRows([...cur, { name: "", look: "", personality: "" }])}><Plus size={14} /> Add</Button>
          {rows && <Button className="h-8 px-3 text-sm" disabled={save.isPending} onClick={() => save.mutate(cur.filter((c) => c.name.trim()))}>Save characters</Button>}
        </div>
      )}
      {(save.error || suggest.error) && <Alert>{((save.error || suggest.error) as Error).message}</Alert>}
    </Card>
  );
}

function SeriesView() {
  const { sid } = useParams();
  const { can } = useAuth();
  const nav = useNavigate();
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["kids", "series", sid], queryFn: () => api<Series & { episodes: EpisodeRow[] }>(`/kids/series/${sid}`),
    refetchInterval: (qq) => ((qq.state.data?.episodes ?? []).some((e) => e.status === "writing") ? 5000 : false) });
  const refresh = () => qc.invalidateQueries({ queryKey: ["kids"] });
  const [planJob, setPlanJob] = useState<string | null>(null);
  const [writeJobs, setWriteJobs] = useState<Record<string, string>>({});
  const [own, setOwn] = useState(false);
  const plan = useMutation({ mutationFn: () => api<{ job_id: string }>(`/kids/series/${sid}/plan`, { method: "POST", body: JSON.stringify({ count: 6 }) }),
    onSuccess: (r) => setPlanJob(r.job_id) });
  const write = useMutation({ mutationFn: (b: { eid: string; make: boolean }) => api<{ job_id: string }>(`/kids/series/${sid}/episodes/${b.eid}/write`, { method: "POST", body: JSON.stringify({ make: b.make }) }),
    onSuccess: (r, b) => { setWriteJobs((x) => ({ ...x, [b.eid]: r.job_id })); refresh(); } });
  const make = useMutation({ mutationFn: (eid: string) => api<{ created: number; skipped: string[] }>(`/kids/series/${sid}/episodes/${eid}/make`, { method: "POST" }), onSuccess: refresh });
  const del = useMutation({ mutationFn: () => api(`/kids/series/${sid}`, { method: "DELETE" }), onSuccess: () => { refresh(); nav("/kids"); } });
  if (q.isLoading || !q.data) return <Spinner />;
  const s = q.data;
  return (
    <div className="space-y-4">
      <Link to="/kids" className="inline-flex items-center gap-1 text-sm text-muted hover:text-slate-900"><ArrowLeft size={14} /> All series</Link>
      <PageHeader title={s.title} description={s.description}
        action={can("kids.manage") && <Button variant="ghost" onClick={() => { if (confirm("Delete this series and its unpublished videos?")) del.mutate(); }}><Trash2 size={15} /> Delete</Button>} />
      <Card className="p-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="font-semibold">Episodes</div>
          {can("kids.create") && (
            <div className="flex gap-2">
              <Button variant="ghost" className="h-8 px-2 text-sm" onClick={() => setOwn(true)}><Plus size={14} /> My own idea</Button>
              <Button variant="secondary" className="h-8 px-3 text-sm" disabled={plan.isPending || !!planJob} onClick={() => plan.mutate()}><Sparkles size={14} /> Plan more episodes</Button>
            </div>
          )}
        </div>
        <div className="mt-2"><JobNote jobId={planJob} label="Planning episodes…" onDone={() => { setPlanJob(null); refresh(); }} /></div>
        {(make.error || write.error || plan.error) && <div className="mt-2"><Alert>{((make.error || write.error || plan.error) as Error).message}</Alert></div>}
        {make.data && <div className="mt-2"><Alert tone="info">{make.data.created} videos are being made on your computer.{make.data.skipped.length ? ` Skipped: ${make.data.skipped.join("; ")}` : ""}</Alert></div>}
        {s.episodes.length === 0 ? <p className="mt-3 text-sm text-muted">Episodes are being planned…</p> : (
          <ul className="mt-3 divide-y divide-line">
            {s.episodes.map((e) => {
              const blocked = e.status === "blocked";
              const posts = Object.entries(e.posts).map(([k, n]) => `${n} ${k.replace("_", " ")}`).join(" · ");
              return (
                <li key={e.id} className="flex flex-wrap items-start justify-between gap-3 py-3">
                  <div className="min-w-0 flex-1">
                    <Link to={`/kids/${s.id}/${e.id}`} className="font-medium hover:underline">{e.n}. {e.title}</Link>
                    <span className="ml-2 align-middle">
                      <Badge tone={blocked ? "danger" : e.status === "made" ? "accent" : e.status === "scripted" ? "brand" : "neutral"}>{EP_STATUS[e.status] ?? e.status}</Badge>
                    </span>
                    <p className="mt-0.5 line-clamp-2 text-sm text-muted">{e.idea}</p>
                    {blocked && <p className="mt-1 text-xs text-red-700"><ShieldAlert size={12} className="inline" /> {Object.values(e.safety).flatMap((v) => v.problems).slice(0, 2).join("; ")}</p>}
                    {posts && <p className="mt-1 text-xs text-muted">Videos: {posts}</p>}
                    <JobNote jobId={writeJobs[e.id] ?? null} label="Writing and checking…" onDone={() => { setWriteJobs((x) => { const y = { ...x }; delete y[e.id]; return y; }); refresh(); }} />
                  </div>
                  {can("kids.create") && (
                    <div className="flex flex-wrap gap-2">
                      {(e.status === "idea" || blocked) && <Button variant="secondary" className="h-8 px-3 text-sm" disabled={!!writeJobs[e.id]}
                        onClick={() => write.mutate({ eid: e.id, make: false })}><Wand2 size={14} /> {blocked ? "Write again" : "Write"}</Button>}
                      {e.status === "idea" && <Button className="h-8 px-3 text-sm" disabled={!!writeJobs[e.id]}
                        onClick={() => write.mutate({ eid: e.id, make: true })}>Write & make videos</Button>}
                      {(e.status === "scripted" || e.status === "made") && <Button className="h-8 px-3 text-sm" disabled={make.isPending}
                        onClick={() => { if (e.status !== "made" || confirm("Make this episode's videos again? Unpublished ones are replaced.")) make.mutate(e.id); }}>
                        <RefreshCw size={14} /> {e.status === "made" ? "Make again" : "Make videos"}</Button>}
                    </div>
                  )}
                </li>
              );
            })}
          </ul>
        )}
      </Card>
      <SettingsCard s={s} onSaved={refresh} />
      <CharactersCard s={s} onSaved={refresh} />
      {own && <OwnIdea sid={s.id} onClose={() => { setOwn(false); refresh(); }} />}
    </div>
  );
}

function OwnIdea({ sid, onClose }: { sid: string; onClose: () => void }) {
  const [t, setT] = useState(""); const [i, setI] = useState("");
  const add = useMutation({ mutationFn: () => api(`/kids/series/${sid}/episodes`, { method: "POST", body: JSON.stringify({ title: t, idea: i }) }), onSuccess: onClose });
  return (
    <Modal title="Your own episode idea" onClose={onClose}>
      <form className="space-y-3" onSubmit={(e) => { e.preventDefault(); add.mutate(); }}>
        <Field label="Title"><Input required minLength={2} value={t} onChange={(e) => setT(e.target.value)} /></Field>
        <Field label="Idea" hint="What happens and what children learn. For a classic rhyme, name it (old public-domain rhymes only)."><Textarea rows={3} value={i} onChange={(e) => setI(e.target.value)} /></Field>
        {add.error && <Alert>{(add.error as Error).message}</Alert>}
        <div className="flex justify-end gap-2"><Button type="button" variant="ghost" onClick={onClose}>Cancel</Button><Button type="submit" disabled={add.isPending}>Add</Button></div>
      </form>
    </Modal>
  );
}

// ------------------------------------------------------------------ episode view: scripts, safety, videos
function ScriptEditor({ sid, eid, lang, script, onSaved }: { sid: string; eid: string; lang: string; script: Script; onSaved: () => void }) {
  const { can } = useAuth();
  const [v, setV] = useState<Script>(script);
  const [which, setWhich] = useState<"scenes" | "short_scenes">("scenes");
  const save = useMutation({ mutationFn: () => api(`/kids/series/${sid}/episodes/${eid}/script`, { method: "PUT", body: JSON.stringify({ lang, script: v }) }), onSuccess: onSaved });
  const edit = can("kids.create");
  const scenes = v[which] ?? [];
  const setScene = (i: number, p: Partial<Scene>) => setV({ ...v, [which]: scenes.map((x, j) => j === i ? { ...x, ...p } : x) });
  return (
    <div className="space-y-3">
      <Field label="Title"><Input disabled={!edit} value={v.title} onChange={(e) => setV({ ...v, title: e.target.value })} /></Field>
      <Field label="Description (for parents)"><Textarea disabled={!edit} rows={2} value={v.description} onChange={(e) => setV({ ...v, description: e.target.value })} /></Field>
      <div className="text-sm text-muted">Value: {v.moral} · {v.hashtags.join(" ")}</div>
      {v.song && <div className="rounded-lg bg-slate-50 p-2 text-sm"><b>Song:</b> {v.song.tags}<div className="mt-1 whitespace-pre-line text-muted">{v.song.lyrics.join("\n")}</div></div>}
      <Tabs value={which} onChange={setWhich} items={[{ id: "scenes", label: "Full episode", count: v.scenes.length }, { id: "short_scenes", label: "Short", count: v.short_scenes.length }]} />
      <ol className="space-y-2">
        {scenes.map((s, i) => (
          <li key={i} className="grid gap-2 rounded-lg border border-line p-2 md:grid-cols-2">
            <Textarea disabled={!edit} rows={2} value={s.text} onChange={(e) => setScene(i, { text: e.target.value })} />
            <Textarea disabled={!edit} rows={2} value={s.visual} className="text-xs" onChange={(e) => setScene(i, { visual: e.target.value })} />
          </li>
        ))}
      </ol>
      {edit && <Button disabled={save.isPending} onClick={() => save.mutate()}><CheckCircle2 size={15} /> Save and check again</Button>}
      {save.error && <Alert>{(save.error as Error).message}</Alert>}
    </div>
  );
}

function VideoCard({ p, onDone }: { p: KPost; onDone: () => void }) {
  const { can } = useAuth();
  const act = useMutation({ mutationFn: (action: string) => api<{ message: string | null }>(`/kids/posts/${p.id}`, { method: "POST", body: JSON.stringify({ action }) }), onSuccess: onDone });
  const vid = p.media.find((m) => m.kind === "video");
  const waiting = ["in_review", "draft", "missed", "rejected"].includes(p.status);
  return (
    <Card className="space-y-2 p-3">
      <div className="flex flex-wrap items-center gap-2 text-sm">
        <PlatformLogo platform={p.platform} size={16} /> <span className="font-medium">{p.account?.name ?? p.platform}</span>
        <Badge>{p.kids_format === "video" ? "Full episode" : "Short"}</Badge><Badge>{LANG[p.lang] ?? p.lang}</Badge>
        <StatusBadge status={p.status} />
      </div>
      {vid ? <video src={vid.url} poster={vid.thumb_url ?? undefined} controls preload="none" className={`w-full rounded-lg bg-black ${p.kids_format === "short" ? "max-h-96 object-contain" : ""}`} />
        : ["planned", "generating"].includes(p.status) ? <div className="flex items-center gap-2 text-sm text-muted"><Spinner /> Being made on your computer…</div> : null}
      {p.error && <Alert>{p.error}</Alert>}
      {p.external_url && <a href={p.external_url} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 text-sm text-primary-700 hover:underline"><ExternalLink size={13} /> See it live</a>}
      <div className="flex flex-wrap gap-2">
        {waiting && can("kids.publish") && <Button className="h-8 px-3 text-sm" disabled={act.isPending} onClick={() => act.mutate("approve")}>Approve</Button>}
        {waiting && can("kids.publish") && <Button variant="secondary" className="h-8 px-3 text-sm" disabled={act.isPending} onClick={() => act.mutate("publish_now")}>Publish now</Button>}
        {waiting && can("kids.publish") && <Button variant="ghost" className="h-8 px-3 text-sm" disabled={act.isPending} onClick={() => act.mutate("reject")}>Reject</Button>}
        {!["planned", "generating", "published", "publishing"].includes(p.status) && can("kids.create") &&
          <Button variant="ghost" className="h-8 px-3 text-sm" disabled={act.isPending} onClick={() => act.mutate("remake")}><RefreshCw size={13} /> Make the video again</Button>}
      </div>
      {act.error && <Alert>{(act.error as Error).message}</Alert>}
      {act.data?.message && <p className="text-xs text-muted">{act.data.message}</p>}
    </Card>
  );
}

function EpisodeView() {
  const { sid = "", eid = "" } = useParams();
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["kids", "episode", eid], queryFn: () => api<Episode>(`/kids/series/${sid}/episodes/${eid}`),
    refetchInterval: (qq) => ((qq.state.data?.posts as unknown as KPost[] ?? []).some((p) => ["planned", "generating", "scheduled", "publishing"].includes(p.status)) ? 10000 : false) });
  const [lang, setLang] = useState<string | null>(null);
  if (q.isLoading || !q.data) return <Spinner />;
  const e = q.data;
  const langs = Object.keys(e.scripts);
  const cur = lang && e.scripts[lang] ? lang : langs[0];
  const posts = (e.posts as unknown as KPost[]) ?? [];
  const refresh = () => qc.invalidateQueries({ queryKey: ["kids"] });
  return (
    <div className="space-y-4">
      <Link to={`/kids/${sid}`} className="inline-flex items-center gap-1 text-sm text-muted hover:text-slate-900"><ArrowLeft size={14} /> Back to the series</Link>
      <PageHeader title={`${e.n}. ${e.title}`} description={e.idea} />
      <Card className="p-4">
        <div className="font-semibold">Child-safety check</div>
        {langs.length === 0 ? <p className="mt-1 text-sm text-muted">Not written yet. Press “Write” on the series page.</p> : (
          <ul className="mt-2 space-y-1 text-sm">
            {Object.entries(e.safety).map(([l, v]) => (
              <li key={l} className={v.ok ? "text-emerald-700" : "text-red-700"}>
                {v.ok ? <CheckCircle2 size={14} className="inline" /> : <ShieldAlert size={14} className="inline" />} {LANG[l] ?? l}:{" "}
                {v.ok ? `suitable for children${typeof v.score === "number" ? ` (${v.score}/10)` : ""}${v.note ? ` — ${v.note}` : ""}` : v.problems.join("; ")}
              </li>
            ))}
          </ul>
        )}
      </Card>
      {posts.length > 0 && (
        <div className="space-y-2">
          <div className="font-semibold">Videos</div>
          <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">{posts.map((p) => <VideoCard key={p.id} p={p} onDone={refresh} />)}</div>
        </div>
      )}
      {langs.length > 0 && (
        <Card className="space-y-3 p-4">
          <div className="flex items-center justify-between">
            <div className="font-semibold">Script</div>
            <Tabs value={cur} onChange={(l) => setLang(l)} items={langs.map((l) => ({ id: l, label: LANG[l] ?? l }))} />
          </div>
          <ScriptEditor key={cur} sid={sid} eid={eid} lang={cur} script={e.scripts[cur]} onSaved={refresh} />
        </Card>
      )}
    </div>
  );
}

export default function Kids() {
  return (
    <Routes>
      <Route index element={<SeriesList />} />
      <Route path=":sid" element={<SeriesView />} />
      <Route path=":sid/:eid" element={<EpisodeView />} />
      <Route path="*" element={<EmptyState title="Not found" body="That Kids Social page doesn't exist." action={<Link to="/kids"><Baby size={16} /> Kids Social</Link>} />} />
    </Routes>
  );
}
