// Kids Social: animated stories, rhymes, songs, lullabies and learning videos for children under 12, made with the
// computer's GPU and local AI models and published on the kids channels (YouTube "made for kids", Instagram,
// Facebook). Series → episodes (planned by AI or your own idea) → a script per language, checked for children →
// videos. Kids videos only ever go to the kids channels connected here.
import { useState } from "react";
import { Link, Route, Routes, useNavigate, useParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, Baby, CheckCircle2, ExternalLink, Pencil, Play, Plus, RefreshCw, ShieldAlert, Sparkles, Trash2, Users, Volume2, Wand2, X } from "lucide-react";
import { api, apiFile } from "../api/client";
import { useJob } from "../api/hooks";
import { useAuth } from "../auth/AuthContext";
import { PlatformLogo } from "../components/PlatformLogo";
import { Alert, Badge, Button, Card, EmptyState, Field, Input, Modal, PageHeader, Select, Spinner, StatusBadge, Tabs, Textarea, Toggle } from "../components/ui";
import { ListFooter, STATUS_TONES } from "../components/ListFooter";
import { Model3DViewer } from "../components/Model3DViewer";

type Kind = { id: string; label: string; sung: boolean; brief: string };
type Catalog = { kinds: Kind[]; age_bands: { id: string; label: string }[]; languages: { id: string; name: string }[] };
type Account = { id: string; platform: string; name: string; handle: string | null; status: string; profile_url: string | null };
type Channels = { accounts: Account[]; voices: { id: string; name: string }[] };
type Character = { id?: string; name: string; kind?: string; look: string; personality: string; voice_type?: string; pitch?: number;
  voice_profile?: string | null; ref_asset_id?: string | null; picture?: Media | null; voice_label?: string | null; status?: string; series?: string[];
  pack?: PackSummary | null };
type PackSummary = { state: string; done: number; total: number; failed: number; cut_out?: number; version?: number };
type PackItem = { key: string; label: string; group: string; kind: "stage" | "view" | "move" | "talk" | "model3d"; status: string; error: string | null;
  seconds: number | null; line?: string | null; stage?: string | null; camera?: string | null; media: Media | null; plain?: Media | null; transparent?: boolean };
type Pack = PackSummary & { items: PackItem[]; outdated: boolean; old_version?: boolean; job_id?: string };
type Readiness = { reachable: boolean; note: string; abilities: { key: string; label: string; ok: boolean; model: string | null; fallback: string }[];
  missing: { ability: string; label: string; folder: string; file: string; url: string; optional?: boolean }[] };
type Series = {
  id: string; title: string; kind: string; age_band: string; description: string; languages: string[];
  formats: Record<string, boolean>; account_ids: Record<string, string[]>; characters: { id?: string; name: string }[]; cast?: Character[]; status: string;
  auto_publish: boolean; motion: string; voice_profile: string | null; channel_name: string | null; hindi_singing: boolean;
  music: string; episodes?: Record<string, number> | EpisodeRow[];
};
type Safety = { ok: boolean; problems: string[]; note?: string; score?: number };
type EpisodeRow = { id: string; n: number; title: string; idea: string; status: string; langs: string[];
  safety: Record<string, Safety>; posts: Record<string, number>; made_at: string | null };
type Scene = { visual: string; text: string; mood: string; speaker?: string; characters?: string[]; action?: string; camera?: string };
type Script = { title: string; description: string; hashtags: string[]; moral: string; scenes: Scene[]; short_scenes: Scene[];
  song?: { lyrics: string[]; tags: string } };
type Media = { id: string; kind: string; url: string; thumb_url?: string | null };
type KPost = { id: string; platform: string; status: string; title: string | null; error: string | null; external_url: string | null;
  kids_format: string; lang: string; media: Media[]; account?: { name: string } | null; scheduled_at: string | null;
  being_made?: boolean; videos_ahead?: number | null; queue_job_id?: string | null };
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
  const connect = useMutation({ mutationFn: (provider: string) => api<{ authorize_url: string }>("/kids/channels/connect", { method: "POST", json: { provider } }),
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
  const create = useMutation({ mutationFn: () => api<Series>("/kids/series", { method: "POST", json: v }),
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
        action={<div className="flex gap-2"><Link to="/kids/characters"><Button variant="secondary"><Users size={15} /> Characters</Button></Link><Link to="/video-queue"><Button variant="secondary">Video queue</Button></Link>
          {can("kids.create") && <Button onClick={() => setOpen(true)}><Plus size={16} /> New series</Button>}</div>} />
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
      <ListFooter rows={q.data ?? []} noun={["series", "series"]} groups={[
        { label: "Kind", of: (s) => cat.data?.kinds.find((k) => k.id === s.kind)?.label ?? s.kind },
        { label: "Status", of: (s) => s.status, tones: STATUS_TONES },
      ]} sums={[{ label: "Episodes", value: (q.data ?? []).reduce((a, s) => a + Object.values((s.episodes ?? {}) as Record<string, number>).reduce((x, y) => x + y, 0), 0) }]} />
      {open && <NewSeries onClose={() => setOpen(false)} />}
    </div>
  );
}

// ------------------------------------------------------------------ series view
function SettingsCard({ s, onSaved }: { s: Series; onSaved: () => void }) {
  const { can } = useAuth();
  const ch = useChannels();
  const save = useMutation({ mutationFn: (b: object) => api(`/kids/series/${s.id}`, { method: "PATCH", json: b }), onSuccess: onSaved });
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
        <Field label="Animation" hint="Animated: characters talk and sing with lip-sync in their own voices, and the 3D scenes move (ComfyUI on your computer; slower). See what your computer can do below.">
          <Select disabled={!edit} value={s.motion} onChange={(e) => save.mutate({ motion: e.target.value })}>
            <option value="animated">Animated: lip-sync and moving 3D scenes (your GPU)</option>
            <option value="stills">3D pictures with a gentle camera move (fast)</option>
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

const useVoices = () => useQuery({ queryKey: ["kids", "voices"], queryFn: () => api<{ id: string; label: string }[]>("/kids/voices"), staleTime: 300_000 });

function Avatar({ c, size = 56 }: { c: Character; size?: number }) {
  const src = c.picture?.thumb_url || c.picture?.url;
  return src ? <img src={src} alt={c.name} style={{ width: size, height: size }} className="shrink-0 rounded-xl bg-slate-100 object-cover" />
    : <div style={{ width: size, height: size }} className="flex shrink-0 items-center justify-center rounded-xl bg-amber-50 text-lg font-bold text-amber-600">{c.name.slice(0, 1)}</div>;
}

function HearVoice({ c, draft }: { c: Character; draft?: { voice_type?: string; pitch?: number } }) {
  const [busy, setBusy] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  if (!c.id) return null;
  const play = async (lang: string) => {
    setBusy(lang); setErr(null);
    try {
      const { blob } = await apiFile(`/kids/characters/${c.id}/voice`, { lang, ...(draft ?? {}) });
      const a = new Audio(URL.createObjectURL(blob));
      await a.play();
    } catch (e) { setErr((e as Error).message); } finally { setBusy(null); }
  };
  return (
    <span className="inline-flex items-center gap-1">
      {["en", "hi"].map((l) => (
        <button key={l} type="button" disabled={!!busy} onClick={() => play(l)} className="inline-flex items-center gap-1 rounded-md border border-line px-2 py-0.5 text-xs hover:bg-slate-50 disabled:opacity-50">
          {busy === l ? <Spinner /> : <Volume2 size={12} />} {LANG[l]}</button>
      ))}
      {err && <span className="text-xs text-red-700">{err}</span>}
    </span>
  );
}

function CharacterEditor({ c, onClose, onSaved }: { c: Character | null; onClose: () => void; onSaved: (c: Character & { job_id?: string }) => void }) {
  const voices = useVoices();
  const ch = useChannels();
  const [v, setV] = useState<Character>(c ?? { name: "", kind: "animal", look: "", personality: "", voice_type: "", pitch: 0, voice_profile: null });
  const save = useMutation({
    mutationFn: () => {
      const body = { name: v.name, kind: v.kind, look: v.look, personality: v.personality, voice_type: v.voice_type ?? "", pitch: v.pitch ?? 0, voice_profile: v.voice_profile ?? "" };
      return c?.id ? api<Character & { job_id?: string }>(`/kids/characters/${c.id}`, { method: "PATCH", json: body })
        : api<Character & { job_id?: string }>("/kids/characters", { method: "POST", json: body });
    },
    onSuccess: onSaved,
  });
  return (
    <Modal title={c?.id ? `Edit ${c.name}` : "New character"} onClose={onClose} wide>
      <form className="space-y-3" onSubmit={(e) => { e.preventDefault(); save.mutate(); }}>
        <div className="grid gap-3 md:grid-cols-[1fr_160px]">
          <Field label="Name" hint="Works in English and Hindi."><Input required value={v.name} onChange={(e) => setV({ ...v, name: e.target.value })} /></Field>
          <Field label="Kind"><Select value={v.kind} onChange={(e) => setV({ ...v, kind: e.target.value })}>
            <option value="animal">Animal</option><option value="human">Person</option><option value="toy">Toy</option><option value="creature">Creature</option></Select></Field>
        </div>
        <Field label="How it looks (English)" hint="Species, body shape and size, colours, clothes, one memorable detail. Its picture is drawn from this and every scene draws it the same way. Changing it draws a new picture.">
          <Textarea rows={3} value={v.look} onChange={(e) => setV({ ...v, look: e.target.value })} /></Field>
        <Field label="Personality" hint="How it behaves and talks in the stories."><Input value={v.personality} onChange={(e) => setV({ ...v, personality: e.target.value })} /></Field>
        <div className="grid gap-3 md:grid-cols-2">
          <Field label="Its own voice" hint="Free standard voices shaped for this character. In one video, two characters never sound the same.">
            <Select value={v.voice_type ?? ""} onChange={(e) => setV({ ...v, voice_type: e.target.value })}>
              <option value="">Choose for me</option>
              {(voices.data ?? []).map((x) => <option key={x.id} value={x.id}>{x.label}</option>)}
            </Select></Field>
          <Field label={`Pitch ${(v.pitch ?? 0) > 0 ? "+" : ""}${v.pitch ?? 0}`} hint="Higher or deeper than its voice type.">
            <input type="range" min={-40} max={40} step={2} value={v.pitch ?? 0} className="w-full" onChange={(e) => setV({ ...v, pitch: Number(e.target.value) })} /></Field>
        </div>
        <Field label="Or a recorded voice" hint="A custom voice from Settings → Voice (recorded with consent), used for this character's lines instead.">
          <Select value={v.voice_profile ?? ""} onChange={(e) => setV({ ...v, voice_profile: e.target.value || null })}>
            <option value="">No, use its own voice above</option>
            {(ch.data?.voices ?? []).map((x) => <option key={x.id} value={x.id}>{x.name}</option>)}
          </Select></Field>
        {c?.id && <div className="text-sm">Hear it: <HearVoice c={c} draft={{ voice_type: v.voice_type || undefined, pitch: v.pitch }} /></div>}
        {save.error && <Alert>{(save.error as Error).message}</Alert>}
        <div className="flex justify-end gap-2"><Button type="button" variant="ghost" onClick={onClose}>Cancel</Button><Button type="submit" disabled={save.isPending}>Save</Button></div>
      </form>
    </Modal>
  );
}

function CharacterRow({ c, onEdit, onRemove, extra }: { c: Character; onEdit?: () => void; onRemove?: () => void; extra?: React.ReactNode }) {
  return (
    <div className="flex items-start gap-3 rounded-lg border border-line p-2">
      <Avatar c={c} />
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-center gap-2"><span className="font-medium">{c.name}</span>
          {c.voice_label && <Badge tone="brand">{c.voice_label}{c.pitch ? ` ${c.pitch > 0 ? "+" : ""}${c.pitch}` : ""}</Badge>}
          {c.status === "retired" && <Badge>Retired</Badge>}</div>
        <p className="line-clamp-2 text-xs text-muted">{c.look}</p>
        <div className="mt-1 flex flex-wrap items-center gap-2"><HearVoice c={c} />{extra}</div>
      </div>
      {onEdit && <button title="Edit" className="text-muted hover:text-slate-900" onClick={onEdit}><Pencil size={14} /></button>}
      {onRemove && <button title="Take out of this series" className="text-muted hover:text-red-600" onClick={onRemove}><X size={15} /></button>}
    </div>
  );
}

function CharactersCard({ s, onSaved }: { s: Series; onSaved: () => void }) {
  const { can } = useAuth();
  const qc = useQueryClient();
  const cast = s.cast ?? [];
  const lib = useQuery({ queryKey: ["kids", "characters"], queryFn: () => api<Character[]>("/kids/characters") });
  const [editing, setEditing] = useState<Character | null | "new">(null);
  const [pick, setPick] = useState("");
  const [jobs, setJobs] = useState<string[]>([]);
  const refresh = () => { qc.invalidateQueries({ queryKey: ["kids"] }); onSaved(); };
  const setCast = useMutation({ mutationFn: (rows: object[]) => api(`/kids/series/${s.id}`, { method: "PATCH", json: { characters: rows } }), onSuccess: refresh });
  const ids = cast.map((c) => ({ id: c.id }));
  const suggest = useMutation({ mutationFn: () => api<{ characters: Character[] }>(`/kids/series/${s.id}/characters`, { method: "POST" }),
    onSuccess: (r) => setCast.mutate([...ids, ...r.characters]) });
  const edit = can("kids.create");
  const others = (lib.data ?? []).filter((c) => c.status !== "retired" && !cast.some((x) => x.id === c.id));
  return (
    <Card className="space-y-3 p-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div><div className="font-semibold">Characters</div>
          <p className="text-xs text-muted">Each has its own look (drawn from its picture in every scene) and its own voice. Characters are shared across series: reuse them anywhere.</p></div>
        {edit && <div className="flex gap-2">
          <Button variant="ghost" className="h-8 px-2 text-sm" disabled={suggest.isPending || setCast.isPending} onClick={() => suggest.mutate()}><Sparkles size={14} /> Suggest new</Button>
          <Button variant="ghost" className="h-8 px-2 text-sm" onClick={() => setEditing("new")}><Plus size={14} /> New</Button>
        </div>}
      </div>
      {cast.length === 0 && <p className="text-sm text-muted">They're created with the first episodes, or add them here.</p>}
      <div className="grid gap-2 md:grid-cols-2">
        {cast.map((c) => <CharacterRow key={c.id} c={c} onEdit={edit ? () => setEditing(c) : undefined}
          onRemove={edit ? () => setCast.mutate(ids.filter((x) => x.id !== c.id)) : undefined}
          extra={!c.picture && <span className="text-xs text-muted">Picture is drawn on your computer…</span>} />)}
      </div>
      {edit && others.length > 0 && (
        <div className="flex flex-wrap items-center gap-2">
          <Select value={pick} onChange={(e) => setPick(e.target.value)} className="max-w-xs">
            <option value="">Add a character from the library…</option>
            {others.map((c) => <option key={c.id} value={c.id}>{c.name}{c.series?.length ? ` (in ${c.series.join(", ")})` : ""}</option>)}
          </Select>
          <Button variant="secondary" className="h-9 px-3 text-sm" disabled={!pick || setCast.isPending} onClick={() => { setCast.mutate([...ids, { id: pick }]); setPick(""); }}>Add</Button>
        </div>
      )}
      {jobs.map((j) => <JobNote key={j} jobId={j} label="Drawing the character…" onDone={() => { setJobs((x) => x.filter((y) => y !== j)); refresh(); }} />)}
      {(setCast.error || suggest.error) && <Alert>{((setCast.error || suggest.error) as Error).message}</Alert>}
      {editing && <CharacterEditor c={editing === "new" ? null : editing} onClose={() => setEditing(null)}
        onSaved={(c) => { setEditing(null); if (c.job_id) setJobs((x) => [...x, c.job_id!]); if (editing === "new" && c.id) setCast.mutate([...ids, { id: c.id }]); else refresh(); }} />}
    </Card>
  );
}

// ------------------------------------------------------------------ action packs
function packLine(p?: PackSummary | null): string {
  if (!p || p.state === "none" || !p.total) return "No action pack yet";
  if (p.state === "making") return `Action pack: ${p.done} of ${p.total} made…`;
  return `Action pack: ${p.done} of ${p.total} made${p.failed ? ` · ${p.failed} didn't work` : ""}`;
}

const CHECKER = { backgroundColor: "#fff", backgroundImage: "linear-gradient(45deg,#e5e7eb 25%,transparent 25%),linear-gradient(-45deg,#e5e7eb 25%,transparent 25%),linear-gradient(45deg,transparent 75%,#e5e7eb 75%),linear-gradient(-45deg,transparent 75%,#e5e7eb 75%)", backgroundSize: "16px 16px", backgroundPosition: "0 0,0 8px,8px -8px,-8px 0" };
const ANGLE: Record<string, string> = { front: "front", face: "close-up", face34: "close-up ¾", q_left: "¾ left", q_right: "¾ right",
  side_left: "side (left)", side_right: "side (right)", back: "back", high: "from above", low: "from below" };

function PackClip({ it }: { it: PackItem }) {
  const m = it.media;
  if (!m) return <div className="flex aspect-[3/4] items-center justify-center rounded-lg bg-slate-100 text-xs text-muted">
    {it.status === "making" ? <span className="flex items-center gap-1"><Spinner /> Making…</span> : it.status === "failed" ? "Didn't work" : "Waiting"}</div>;
  const bg = it.transparent ? CHECKER : { background: "#0f172a" };
  if (m.kind === "video")
    return <video src={m.url} style={bg} className="aspect-[3/4] w-full rounded-lg object-contain" playsInline loop preload="metadata"
      muted={it.kind !== "talk"} controls={it.kind === "talk"}
      onMouseEnter={(e) => { if (it.kind !== "talk") void e.currentTarget.play().catch(() => undefined); }}
      onMouseLeave={(e) => { if (it.kind !== "talk") e.currentTarget.pause(); }} />;
  return <img src={m.url} alt={it.label} style={it.transparent ? CHECKER : undefined} className="aspect-[3/4] w-full rounded-lg bg-slate-100 object-contain" />;
}

function PackView({ c, onClose }: { c: Character; onClose: () => void }) {
  const { can } = useAuth();
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["kids", "pack", c.id], queryFn: () => api<Pack>(`/kids/characters/${c.id}/pack`),
    refetchInterval: (query) => (query.state.data?.state === "making" ? 20_000 : false) });
  const make = useMutation({ mutationFn: (body: { keys?: string[]; replan?: boolean }) => api<Pack>(`/kids/characters/${c.id}/pack`, { method: "POST", json: body }),
    onSuccess: (d) => { qc.setQueryData(["kids", "pack", c.id], d); qc.invalidateQueries({ queryKey: ["kids", "characters"] }); } });
  const p = q.data;
  const edit = can("kids.create");
  const groups: string[] = [];
  for (const it of p?.items ?? []) if (it.kind !== "model3d" && !groups.includes(it.group)) groups.push(it.group);
  const [group, setGroup] = useState<string | null>(null);
  const shown = group && groups.includes(group) ? group : groups[0];
  const model = p?.items.find((it) => it.kind === "model3d");
  const count = (g: string) => { const xs = (p?.items ?? []).filter((it) => it.group === g); return `${xs.filter((it) => it.status === "done").length}/${xs.length}`; };
  return (
    <Modal title={`${c.name} in action`} onClose={onClose} wide>
      <div className="space-y-4">
        <p className="text-sm text-muted">Made once on your computer's GPU and reused in every episode. Every picture and clip is cut out of its
          background (shown on a checkerboard), so it can be laid over any scene. Hover a clip to play it; talking clips have sound.</p>
        {q.isLoading ? <Spinner /> : !p?.items.length ? (
          <EmptyState title="No action pack yet" body={`Make ${c.name}'s pack: 10 camera angles, a 3D model you can turn, and 15 kinds of clips with 15 clips each (about 240, one night of GPU time).`}
            action={edit && <Button disabled={make.isPending} onClick={() => make.mutate({})}><Wand2 size={15} /> Make action pack</Button>} />
        ) : (<>
          <div className="flex flex-wrap items-center gap-2 text-sm">
            <span className="font-medium">{packLine(p)}</span>
            {!!p.cut_out && <Badge>{p.cut_out} cut out</Badge>}
            {p.state === "making" && <Spinner />}
            {edit && p.failed > 0 && p.state !== "making" && <Button variant="secondary" className="h-8" disabled={make.isPending} onClick={() => make.mutate({})}><RefreshCw size={13} /> Try the failed ones again</Button>}
            {edit && <Button variant={p.old_version ? "primary" : "ghost"} className="h-8" disabled={make.isPending || (p.state === "making" && !p.old_version)}
              onClick={() => { if (confirm(`Make a whole new pack for ${c.name}${p.old_version ? " (the bigger version: 15 kinds × 15 clips, cut out, with a 3D model)" : ""}? It takes about a night on your GPU.`)) make.mutate({ replan: true }); }}>
              {p.old_version ? "Make the new, bigger pack" : "New pack"}</Button>}
          </div>
          {p.old_version && <Alert>This is the first, small pack. The new one has 10 camera angles, a 3D model you can turn, 15 kinds of clips with 15 each, and every clip cut out of its background.</Alert>}
          {!p.old_version && p.outdated && <Alert>{c.name}'s look has changed since this pack was made. Press “New pack” to make it again with the new look.</Alert>}
          {make.error && <Alert>{(make.error as Error).message}</Alert>}
          {model && (
            <div>
              <div className="mb-2 text-sm font-semibold">360° model</div>
              {model.media ? <Model3DViewer url={model.media.url} /> : <div className="rounded-lg bg-slate-50 p-4 text-sm text-muted">
                {model.status === "failed" ? `The 3D model didn't work: ${model.error}` : "The 3D model is made after the angle pictures."}</div>}
            </div>)}
          <div className="flex flex-wrap gap-1.5">
            {groups.map((g) => (
              <button key={g} type="button" onClick={() => setGroup(g)}
                className={`rounded-full border px-3 py-1 text-xs ${g === shown ? "border-primary-600 bg-primary-50 font-medium text-primary-800" : "border-line hover:bg-slate-50"}`}>
                {g} <span className="text-muted">{count(g)}</span></button>))}
          </div>
          {shown && (
            <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-5">
              {p.items.filter((it) => it.group === shown).map((it) => (
                <div key={it.key} className="space-y-1">
                  <PackClip it={it} />
                  <div className="flex items-center justify-between gap-1">
                    <span className="truncate text-xs font-medium" title={it.line || it.label}>{it.label}</span>
                    {edit && it.status !== "making" && it.status !== "todo" && (
                      <button type="button" className="text-xs text-muted hover:text-slate-900" disabled={make.isPending}
                        title={it.kind === "stage" ? "Draw again (the clips made from it are made again too)" : "Make again"}
                        onClick={() => make.mutate({ keys: [it.key] })}><RefreshCw size={12} /></button>)}
                  </div>
                  <div className="text-[11px] leading-tight text-muted">
                    {it.kind === "stage" ? "angle picture" : [it.stage && ANGLE[it.stage], it.camera && it.camera !== "the camera stays still" ? it.camera.replace("the camera ", "camera ") : null].filter(Boolean).join(" · ")}
                    {it.status === "done" && it.seconds ? ` · ${Math.round(it.seconds / 60) || "<1"} min` : ""}
                    {it.status === "done" && !it.transparent && it.kind !== "model3d" ? " · cutting out…" : ""}</div>
                  {it.status === "failed" && it.error && <div className="text-[11px] leading-tight text-red-700">{it.error}</div>}
                </div>
              ))}
            </div>)}
        </>)}
      </div>
    </Modal>
  );
}

function CharacterLibrary() {
  const { can } = useAuth();
  const qc = useQueryClient();
  const lib = useQuery({ queryKey: ["kids", "characters"], queryFn: () => api<Character[]>("/kids/characters") });
  const [editing, setEditing] = useState<Character | null | "new">(null);
  const [packOf, setPackOf] = useState<Character | null>(null);
  const [jobs, setJobs] = useState<string[]>([]);
  const refresh = () => qc.invalidateQueries({ queryKey: ["kids"] });
  const redraw = useMutation({ mutationFn: (id: string) => api<{ job_id: string }>(`/kids/characters/${id}/picture`, { method: "POST" }),
    onSuccess: (r) => setJobs((x) => [...x, r.job_id]) });
  const retire = useMutation({ mutationFn: (c: Character) => api(`/kids/characters/${c.id}`, { method: "PATCH", json: { status: c.status === "retired" ? "active" : "retired" } }), onSuccess: refresh });
  const del = useMutation({ mutationFn: (id: string) => api(`/kids/characters/${id}`, { method: "DELETE" }), onSuccess: refresh });
  const edit = can("kids.create");
  return (
    <div className="space-y-4">
      <Link to="/kids" className="inline-flex items-center gap-1 text-sm text-muted hover:text-slate-900"><ArrowLeft size={14} /> Kids Social</Link>
      <PageHeader title="Characters" description="Your recurring characters, each with its own look and its own voice. Use them in any series."
        action={edit && <Button onClick={() => setEditing("new")}><Plus size={15} /> New character</Button>} />
      {jobs.map((j) => <JobNote key={j} jobId={j} label="Drawing the character…" onDone={() => { setJobs((x) => x.filter((y) => y !== j)); refresh(); }} />)}
      {(redraw.error || del.error || retire.error) && <Alert>{((redraw.error || del.error || retire.error) as Error).message}</Alert>}
      {lib.isLoading ? <Spinner /> : (lib.data ?? []).length === 0 ? <EmptyState title="No characters yet" body="They're created with a series' first episodes, or make one now." /> : (
        <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
          {(lib.data ?? []).map((c) => (
            <Card key={c.id} className="space-y-2 p-3">
              <div className="flex gap-3"><Avatar c={c} size={96} />
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-2"><span className="font-semibold">{c.name}</span>{c.status === "retired" && <Badge>Retired</Badge>}</div>
                  <div className="text-xs text-muted">{c.voice_label}{c.pitch ? ` · pitch ${c.pitch > 0 ? "+" : ""}${c.pitch}` : ""}</div>
                  <p className="mt-1 line-clamp-3 text-xs text-muted">{c.look}</p>
                </div></div>
              <div className="text-xs text-muted">{c.series?.length ? `In: ${c.series.join(", ")}` : "Not in a series yet"}</div>
              <button type="button" onClick={() => setPackOf(c)} className="flex w-full items-center justify-between rounded-lg border border-line px-2 py-1.5 text-left text-xs hover:bg-slate-50">
                <span className="flex items-center gap-1.5">{c.pack?.state === "making" ? <Spinner /> : <Play size={12} />} {packLine(c.pack)}</span>
                <span className="font-medium text-primary-700">{c.pack?.total ? "See it in action" : "Make it"}</span></button>
              <div className="flex flex-wrap items-center gap-2"><HearVoice c={c} />
                {edit && <>
                  <Button variant="ghost" className="h-7 px-2 text-xs" onClick={() => setEditing(c)}><Pencil size={12} /> Edit</Button>
                  <Button variant="ghost" className="h-7 px-2 text-xs" disabled={redraw.isPending} onClick={() => redraw.mutate(c.id!)}><RefreshCw size={12} /> Draw again</Button>
                  <Button variant="ghost" className="h-7 px-2 text-xs" onClick={() => retire.mutate(c)}>{c.status === "retired" ? "Bring back" : "Retire"}</Button>
                  {can("kids.manage") && !c.series?.length && <Button variant="ghost" className="h-7 px-2 text-xs" onClick={() => { if (confirm(`Delete ${c.name}?`)) del.mutate(c.id!); }}><Trash2 size={12} /></Button>}
                </>}
              </div>
            </Card>
          ))}
        </div>
      )}
      <ListFooter rows={lib.data ?? []} noun={["character", "characters"]} groups={[
        { label: "Kind", of: (c) => c.kind },
        { label: "State", of: (c) => (c.status === "retired" ? "retired" : c.series?.length ? "in a series" : "not used yet") },
        { label: "Voice", of: (c) => c.voice_label },
      ]} />
      {packOf && <PackView c={packOf} onClose={() => { setPackOf(null); refresh(); }} />}
      {editing && <CharacterEditor c={editing === "new" ? null : editing} onClose={() => setEditing(null)}
        onSaved={(c) => { setEditing(null); if (c.job_id) setJobs((x) => [...x, c.job_id!]); refresh(); }} />}
    </div>
  );
}

function AnimationCard() {
  const q = useQuery({ queryKey: ["kids", "animation"], queryFn: () => api<Readiness>("/kids/animation"), staleTime: 60_000 });
  const r = q.data;
  return (
    <Card className="space-y-3 p-4">
      <div className="flex items-center justify-between"><div className="font-semibold">Animation on your computer</div>
        <Button variant="ghost" className="h-8 px-2 text-sm" disabled={q.isFetching} onClick={() => q.refetch()}><RefreshCw size={14} /> Check again</Button></div>
      {q.isLoading ? <Spinner /> : !r ? null : !r.reachable ? <Alert tone="warn">{r.note}</Alert> : (
        <>
          <ul className="space-y-1.5 text-sm">
            {r.abilities.map((a) => (
              <li key={a.key} className="flex items-start gap-2">
                {a.ok ? <CheckCircle2 size={16} className="mt-0.5 shrink-0 text-green-600" /> : <ShieldAlert size={16} className="mt-0.5 shrink-0 text-amber-600" />}
                <span><b>{a.label}</b>{a.ok ? <span className="text-muted"> — {a.model}</span> : <span className="text-muted"> — not yet: {a.fallback}</span>}</span>
              </li>
            ))}
          </ul>
          {r.missing.length > 0 && (
            <div className="rounded-lg bg-slate-50 p-3 text-sm">
              <div className="mb-1 font-medium">Free model files to add</div>
              <ul className="space-y-1">
                {r.missing.map((m) => (
                  <li key={m.file}><a href={m.url} target="_blank" rel="noreferrer" className="text-primary-700 hover:underline">{m.file}</a>
                    <span className="text-muted"> → ComfyUI/{m.folder} · {m.label}{m.optional ? " (optional)" : ""}</span></li>
                ))}
              </ul>
              <p className="mt-2 text-xs text-muted">{r.note}</p>
            </div>
          )}
        </>
      )}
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
  const plan = useMutation({ mutationFn: () => api<{ job_id: string }>(`/kids/series/${sid}/plan`, { method: "POST", json: { count: 6 } }),
    onSuccess: (r) => setPlanJob(r.job_id) });
  const write = useMutation({ mutationFn: (b: { eid: string; make: boolean }) => api<{ job_id: string }>(`/kids/series/${sid}/episodes/${b.eid}/write`, { method: "POST", json: { make: b.make } }),
    onSuccess: (r, b) => { setWriteJobs((x) => ({ ...x, [b.eid]: r.job_id })); refresh(); } });
  const make = useMutation({ mutationFn: (eid: string) => api<{ created: number; skipped: string[]; message?: string }>(`/kids/series/${sid}/episodes/${eid}/make`, { method: "POST" }), onSuccess: refresh });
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
        {make.data && <div className="mt-2"><Alert tone="info">{make.data.message ?? `${make.data.created} videos are being made on your computer.`}{!make.data.message && make.data.skipped.length ? ` Skipped: ${make.data.skipped.join("; ")}` : ""}</Alert></div>}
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
                        onClick={() => { if (e.status !== "made" || confirm("Make this episode's videos again? Videos already published with their sound and picture in order are kept and not made again; unfinished ones are replaced.")) make.mutate(e.id); }}>
                        <RefreshCw size={14} /> {e.status === "made" ? "Make again" : "Make videos"}</Button>}
                    </div>
                  )}
                </li>
              );
            })}
          </ul>
        )}
        <ListFooter rows={s.episodes} noun={["episode", "episodes"]} groups={[
          { label: "Status", of: (e) => e.status, names: EP_STATUS, tones: STATUS_TONES, order: ["blocked", "idea", "writing", "scripted", "made"] },
        ]} sums={[{ label: "Videos", value: s.episodes.reduce((a, e) => a + Object.values(e.posts).reduce((x, y) => x + y, 0), 0) }]} />
      </Card>
      <CharactersCard s={s} onSaved={refresh} />
      <SettingsCard s={s} onSaved={refresh} />
      {s.motion === "animated" && <AnimationCard />}
      {own && <OwnIdea sid={s.id} onClose={() => { setOwn(false); refresh(); }} />}
    </div>
  );
}

function OwnIdea({ sid, onClose }: { sid: string; onClose: () => void }) {
  const [t, setT] = useState(""); const [i, setI] = useState("");
  const add = useMutation({ mutationFn: () => api(`/kids/series/${sid}/episodes`, { method: "POST", json: { title: t, idea: i } }), onSuccess: onClose });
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
function ScriptEditor({ sid, eid, lang, script, onSaved, cast = [] }: { sid: string; eid: string; lang: string; script: Script; onSaved: () => void; cast?: { name: string }[] }) {
  const { can } = useAuth();
  const [v, setV] = useState<Script>(script);
  const [which, setWhich] = useState<"scenes" | "short_scenes">("scenes");
  const save = useMutation({ mutationFn: () => api(`/kids/series/${sid}/episodes/${eid}/script`, { method: "PUT", json: { lang, script: v } }), onSuccess: onSaved });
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
            <div className="space-y-1">
              <Select disabled={!edit} value={s.speaker ?? "narrator"} className="h-8 text-sm" onChange={(e) => setScene(i, { speaker: e.target.value })}>
                <option value="narrator">Narrator</option>
                {cast.map((c) => <option key={c.name} value={c.name}>{c.name} (own voice, lip-synced)</option>)}
              </Select>
              <Textarea disabled={!edit} rows={2} value={s.text} onChange={(e) => setScene(i, { text: e.target.value })} />
            </div>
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
  const act = useMutation({ mutationFn: (action: string) => api<{ message: string | null }>(`/kids/posts/${p.id}`, { method: "POST", json: { action } }), onSuccess: onDone });
  const now = useMutation({ mutationFn: () => api<{ message?: string }>("/jobs/video-queue/action", { method: "POST", json: { action: "now", job_id: p.queue_job_id } }), onSuccess: onDone });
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
        : ["planned", "generating"].includes(p.status) ? (
          <div className="flex items-center gap-2 text-sm text-muted"><Spinner />
            {p.being_made || p.status === "generating" ? "Being made on your computer now…"
              : typeof p.videos_ahead === "number" ? `Waiting in line: ${p.videos_ahead} video${p.videos_ahead === 1 ? "" : "s"} ahead (one is made at a time)`
              : "Waiting to be made…"}
          </div>) : null}
      {!vid && p.queue_job_id && !p.being_made && (can("kids.publish") || can("content.approve")) && (
        <Button variant="secondary" className="h-8 px-3 text-sm" disabled={now.isPending} onClick={() => now.mutate()}>
          <Play size={13} /> Make it now</Button>)}
      {now.error && <Alert>{(now.error as Error).message}</Alert>}
      {now.data?.message && <p className="text-xs text-muted">{now.data.message}</p>}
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
  const ser = useQuery({ queryKey: ["kids", "series", sid], queryFn: () => api<Series & { episodes: EpisodeRow[] }>(`/kids/series/${sid}`) });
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
          <ListFooter rows={posts} noun={["video", "videos"]} groups={[
            { label: "Status", of: (p) => p.status, tones: STATUS_TONES },
            { label: "Format", of: (p) => p.kids_format, names: { video: "Full episode", short: "Short" } },
            { label: "Language", of: (p) => LANG[p.lang] ?? p.lang },
          ]} />
        </div>
      )}
      {langs.length > 0 && (
        <Card className="space-y-3 p-4">
          <div className="flex items-center justify-between">
            <div className="font-semibold">Script</div>
            <Tabs value={cur} onChange={(l) => setLang(l)} items={langs.map((l) => ({ id: l, label: LANG[l] ?? l }))} />
          </div>
          <ScriptEditor key={cur} sid={sid} eid={eid} lang={cur} script={e.scripts[cur]} onSaved={refresh} cast={ser.data?.cast ?? []} />
        </Card>
      )}
    </div>
  );
}

export default function Kids() {
  return (
    <Routes>
      <Route index element={<SeriesList />} />
      <Route path="characters" element={<CharacterLibrary />} />
      <Route path=":sid" element={<SeriesView />} />
      <Route path=":sid/:eid" element={<EpisodeView />} />
      <Route path="*" element={<EmptyState title="Not found" body="That Kids Social page doesn't exist." action={<Link to="/kids"><Baby size={16} /> Kids Social</Link>} />} />
    </Routes>
  );
}
