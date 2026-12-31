import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CheckCircle2, Mic, Pause, Play, Square, Trash2, Upload, Volume2 } from "lucide-react";
import { api, apiBlob } from "../api/client";
import { useAuth } from "../auth/AuthContext";
import { Alert, Badge, Button, Card, Field, Input, PageHeader, Select, Spinner, Textarea } from "../components/ui";

type Analysis = { seconds: number; speech_seconds: number; mean_db: number | null; peak_db: number | null; noise_db: number | null;
  source_rate: number | null; score: number; tips: string[] };
type Sample = { id: string; name: string; seconds: number; speech_seconds: number; analysis: Analysis; added_at: string;
  has_before?: boolean; cleaned?: boolean };
type Engine = { id: "chatterbox" | "indicf5" | "elevenlabs"; label: string; note: string; where: string; available: boolean; status: string };
type Voice = { id: string; name: string; speaker_name: string; status: "recording" | "ready" | "disabled"; is_default: boolean;
  engine: Engine["id"]; engine_settings: Record<string, number | string>;
  when_offline: "wait" | "standard"; consent_at: string | null; samples: Sample[]; ready: boolean;
  analysis: { speech_seconds?: number; quality?: number; recordings?: number; tips?: string[] } };
type Section = { title: string; text: string; consent?: boolean };
type Data = { voices: Voice[]; script: Section[]; tips: string[]; server: { connected: boolean; name: string | null };
  min_seconds: number; good_seconds: number; engines: Engine[]; accounts: { id: string; platform: string; name: string; voice: string }[] };

const KEY = ["voices"];

export default function VoiceSettings() {
  const { can } = useAuth();
  const canEdit = can("integration.manage");
  const [speaker, setSpeaker] = useState("");
  const [selected, setSelected] = useState<string | null>(null);  // a voice id, or "new"
  const q = useQuery({ queryKey: KEY, queryFn: () => api<Data>("/voices") });
  const d = q.data;
  const voices = d?.voices ?? [];
  const current = selected === "new" ? null : (voices.find((v) => v.id === selected) ?? voices[voices.length - 1] ?? null);
  const name = current?.speaker_name || speaker.trim();
  return (
    <div className="mx-auto max-w-4xl space-y-6">
      <PageHeader title="Voice"
        description="Give videos and voice-overs a real person's voice. Add as many voices as you like, pick the default, and choose a voice for each course or social account. The voice server on your computer speaks them (open-source Chatterbox, English and Hindi, free)." />
      {q.error && <Alert>{(q.error as Error).message}</Alert>}
      {!d ? <Spinner /> : (
        <>
          {!d.server.connected && (
            <Alert tone="warn">
              The voice server isn't connected yet. On your computer, run <b>voice-server/start.bat</b> from the project, publish it
              through your Cloudflare Tunnel like ComfyUI, then add it in <Link className="underline" to="/settings/integrations">Integrations → Your computer's helper</Link>.
              You can record and upload now; the voice is used once the server is connected.
            </Alert>
          )}
          {voices.length > 0 && (
            <div className="flex flex-wrap items-center gap-2">
              {voices.map((v) => (
                <button key={v.id} type="button" onClick={() => setSelected(v.id)}
                  className={`rounded-full border px-3 py-1.5 text-sm ${current?.id === v.id ? "border-brand bg-brand/10 font-medium text-brand" : "border-line bg-white hover:bg-slate-50"}`}>
                  {v.name}{v.is_default ? " · default" : ""}{v.status !== "ready" ? (v.status === "disabled" ? " · off" : " · recording") : ""}
                </button>
              ))}
              {canEdit && (
                <button type="button" onClick={() => { setSelected("new"); setSpeaker(""); }}
                  className={`rounded-full border border-dashed px-3 py-1.5 text-sm ${selected === "new" ? "border-brand text-brand" : "border-line text-muted hover:bg-slate-50"}`}>
                  + Add a voice
                </button>
              )}
            </div>
          )}
          {current ? <VoiceCard key={current.id} v={current} d={d} canEdit={canEdit} />
            : <NewVoice canEdit={canEdit} speaker={speaker} setSpeaker={setSpeaker} onCreated={(id) => { setSelected(id); setSpeaker(""); }} />}
          {voices.some((v) => v.ready) && <WhoSpeaks d={d} canEdit={canEdit} />}
          <ScriptCard d={d} speaker={name} />
        </>
      )}
    </div>
  );
}

function WhoSpeaks({ d, canEdit }: { d: Data; canEdit: boolean }) {
  const qc = useQueryClient();
  const [map, setMap] = useState<Record<string, string>>(() => Object.fromEntries(d.accounts.map((a) => [a.id, a.voice])));
  const save = useMutation({ mutationFn: () => api("/voices/assignments", { method: "POST", json: { accounts: map } }),
    onSuccess: () => qc.invalidateQueries({ queryKey: KEY }) });
  const ready = d.voices.filter((v) => v.ready);
  const def = d.voices.find((v) => v.is_default);
  const dirty = d.accounts.some((a) => (map[a.id] ?? "default") !== a.voice);
  return (
    <Card>
      <h2 className="mb-1 font-semibold">Who speaks what</h2>
      <p className="mb-3 text-sm text-muted">
        A course's own voice (chosen on its page in Academy) comes first, then the account's voice below, then the default
        voice{def ? ` (${def.name})` : " (none set: the standard voice)"}.
      </p>
      {save.error && <div className="mb-2"><Alert>{(save.error as Error).message}</Alert></div>}
      {d.accounts.length === 0 ? <p className="text-sm text-muted">No social accounts connected yet.</p> : (
        <div className="divide-y divide-line">
          {d.accounts.map((a) => (
            <div key={a.id} className="flex flex-wrap items-center justify-between gap-2 py-2">
              <div className="text-sm"><span className="font-medium">{a.name}</span> <span className="text-muted">· {a.platform}</span></div>
              <Select className="w-64" value={map[a.id] ?? "default"} disabled={!canEdit}
                onChange={(e) => setMap({ ...map, [a.id]: e.target.value })}>
                <option value="default">Default voice{def ? ` (${def.name})` : ""}</option>
                {ready.map((v) => <option key={v.id} value={v.id}>{v.name}</option>)}
                <option value="standard">Standard voice (no custom voice)</option>
              </Select>
            </div>
          ))}
        </div>
      )}
      {canEdit && d.accounts.length > 0 && (
        <div className="mt-3 flex justify-end"><Button onClick={() => save.mutate()} disabled={!dirty || save.isPending}>{save.isPending ? "Saving…" : "Save"}</Button></div>
      )}
    </Card>
  );
}

function NewVoice({ canEdit, speaker, setSpeaker, onCreated }: { canEdit: boolean; speaker: string; setSpeaker: (s: string) => void;
  onCreated: (id: string) => void }) {
  const qc = useQueryClient();
  const [consent, setConsent] = useState(false);
  const create = useMutation({
    mutationFn: () => api<Voice>("/voices", { method: "POST", json: { speaker_name: speaker.trim(), consent } }),
    onSuccess: async (v) => { await qc.invalidateQueries({ queryKey: KEY }); setConsent(false); onCreated(v.id); },
  });
  return (
    <Card>
      <h2 className="mb-1 font-semibold">1. Whose voice?</h2>
      <p className="mb-3 text-sm text-muted">A voice is personal data. Only copy the voice of someone who has agreed to it. She will also say so in her own words at the start of the recording.</p>
      {create.error && <div className="mb-2"><Alert>{(create.error as Error).message}</Alert></div>}
      <div className="flex flex-wrap items-end gap-3">
        <Field label="Speaker's name"><Input className="w-64" value={speaker} onChange={(e) => setSpeaker(e.target.value)} placeholder="e.g. Priya Sharma" disabled={!canEdit} /></Field>
      </div>
      <label className="mt-3 flex items-start gap-2 text-sm">
        <input type="checkbox" className="mt-1" checked={consent} onChange={(e) => setConsent(e.target.checked)} disabled={!canEdit} />
        <span>{speaker || "The speaker"} has agreed that the studio may copy her voice and use it for our videos and posts, and knows she can withdraw this at any time (the voice and recordings are then deleted).</span>
      </label>
      {canEdit && <div className="mt-3 flex justify-end"><Button onClick={() => create.mutate()} disabled={!speaker.trim() || !consent || create.isPending}>Start</Button></div>}
    </Card>
  );
}

function ScriptCard({ d, speaker }: { d: Data; speaker: string }) {
  return (
    <Card>
      <h2 className="mb-1 font-semibold">The script{speaker ? ` for ${speaker}` : ""}</h2>
      <p className="mb-3 text-sm text-muted">About 3 minutes. Read it from the screen (or print this page). The more of it she reads, the more the voice sounds like her.</p>
      <ul className="mb-4 list-disc space-y-1 pl-5 text-sm text-slate-700">{d.tips.map((t) => <li key={t}>{t}</li>)}</ul>
      <div className="space-y-4">
        {d.script.map((s) => (
          <div key={s.title} className={`rounded-xl border p-4 ${s.consent ? "border-amber-300 bg-amber-50" : "border-line bg-white"}`}>
            <div className="mb-1 text-xs font-semibold uppercase tracking-wide text-muted">{s.title}</div>
            <p className="whitespace-pre-line text-lg leading-relaxed">{s.text.split("{speaker}").join(speaker || "(your name)")}</p>
          </div>
        ))}
      </div>
    </Card>
  );
}

function VoiceCard({ v, d, canEdit }: { v: Voice; d: Data; canEdit: boolean }) {
  const qc = useQueryClient();
  const refresh = () => qc.invalidateQueries({ queryKey: KEY });
  const [file, setFile] = useState<File | null>(null);
  const upload = useMutation({
    mutationFn: (f: Blob & { name?: string }) => {
      const fd = new FormData();
      fd.append("file", f, f.name || "recording.webm");
      return api<{ voice: Voice }>(`/voices/${v.id}/recordings`, { method: "POST", body: fd });
    },
    onSuccess: () => { setFile(null); refresh(); },
  });
  const save = useMutation({ mutationFn: (json: Record<string, unknown>) => api<Voice>(`/voices/${v.id}`, { method: "PUT", json }), onSuccess: refresh });
  const delRec = useMutation({ mutationFn: (sid: string) => api(`/voices/${v.id}/recordings/${sid}`, { method: "DELETE" }), onSuccess: refresh });
  const delVoice = useMutation({ mutationFn: () => api(`/voices/${v.id}`, { method: "DELETE" }), onSuccess: refresh });
  const speech = v.analysis.speech_seconds ?? 0;
  const pct = Math.min(100, Math.round((speech / d.good_seconds) * 100));
  const err = upload.error || save.error || delRec.error || delVoice.error;
  return (
    <div className="space-y-4">
      <Card>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h2 className="font-semibold">{v.name}</h2>
            <p className="text-xs text-muted">Consent confirmed {v.consent_at ? new Date(v.consent_at).toLocaleDateString() : ""}</p>
          </div>
          <div className="flex items-center gap-2">
            {v.is_default && <Badge tone="brand"><CheckCircle2 size={12} className="mr-1 inline" />Default voice</Badge>}
            <Badge tone={v.status === "ready" ? "brand" : v.status === "disabled" ? "neutral" : "danger"}>
              {v.status === "ready" ? "Ready" : v.status === "disabled" ? "Switched off" : "Needs more recording"}
            </Badge>
          </div>
        </div>
        {err && <div className="mt-3"><Alert>{(err as Error).message}</Alert></div>}
        <div className="mt-4">
          <div className="mb-1 flex justify-between text-xs text-muted"><span>{Math.round(speech)} s of speech</span><span>{d.min_seconds} s to make the voice · {d.good_seconds} s recommended</span></div>
          <div className="h-2 overflow-hidden rounded-full bg-slate-100">
            <div className={`h-full ${speech >= d.min_seconds ? "bg-emerald-500" : "bg-amber-500"}`} style={{ width: `${pct}%` }} />
          </div>
        </div>
        {(v.analysis.tips ?? []).length > 0 && (
          <ul className="mt-3 space-y-1 text-sm">{v.analysis.tips!.map((t) => <li key={t} className="rounded-md bg-amber-50 px-2.5 py-1.5 text-amber-900">{t}</li>)}</ul>
        )}
      </Card>

      {canEdit && (
        <Card>
          <h2 className="mb-1 font-semibold">2. Record or upload</h2>
          <p className="mb-3 text-sm text-muted">She reads the script below, starting with the consent paragraph. Record here with the microphone, or upload a file from a voice-recorder app (MP3, M4A, WAV, OGG, WebM).
            Her voice is recorded untouched (any clean-up in the browser would be copied into the voice and make it sound artificial). Record in a quiet room with soft furnishings, about a hand's width from the microphone, speaking naturally as if explaining to a friend. A phone's voice-recorder app, uploaded here, works well too. Noise is removed only from the copy you listen to.</p>
          <Recorder onDone={(b) => upload.mutate(b)} busy={upload.isPending} />
          <div className="mt-4 flex flex-wrap items-end gap-2">
            <Field label="Or upload a recording"><input type="file" accept="audio/*,video/webm" onChange={(e) => setFile(e.target.files?.[0] ?? null)} className="text-sm" /></Field>
            <Button variant="secondary" onClick={() => file && upload.mutate(file)} disabled={!file || upload.isPending}><Upload size={15} /> {upload.isPending ? "Analysing…" : "Upload"}</Button>
          </div>
        </Card>
      )}

      {v.samples.length > 0 && (
        <Card>
          <h2 className="mb-2 font-semibold">Recordings</h2>
          <ul className="divide-y divide-line">
            {v.samples.map((s) => <SampleRow key={s.id} vid={v.id} s={s} canEdit={canEdit} onDelete={() => delRec.mutate(s.id)} />)}
          </ul>
        </Card>
      )}

      {v.ready && (
        <Card>
          <h2 className="mb-1 font-semibold">3. Choose the voice model, try it and switch it on</h2>
          <ModelPicker v={v} engines={d.engines} canEdit={canEdit} onSave={(json) => save.mutate(json)} />
          <TryIt v={v} engines={d.engines} />
          {canEdit && (
            <div className="mt-4 flex flex-wrap items-end gap-3 border-t border-line pt-4">
              {v.is_default
                ? <Button variant="secondary" onClick={() => save.mutate({ is_default: false })}>Stop it being the default</Button>
                : <Button onClick={() => save.mutate({ is_default: true })}><Volume2 size={15} /> Make it the default voice</Button>}
              <Field label="When the computer is off">
                <Select value={v.when_offline} onChange={(e) => save.mutate({ when_offline: e.target.value })}>
                  <option value="wait">Wait for it (posts with a voice-over are made later)</option>
                  <option value="standard">Use the standard voice for now</option>
                </Select>
              </Field>
            </div>
          )}
        </Card>
      )}

      {canEdit && (
        <div className="flex justify-end">
          <Button variant="ghost" onClick={() => { if (confirm(`Delete ${v.name} and all its recordings? Do this if ${v.speaker_name} withdraws her consent.`)) delVoice.mutate(); }}>
            <Trash2 size={15} /> Delete voice and recordings
          </Button>
        </div>
      )}
    </div>
  );
}

function Recorder({ onDone, busy }: { onDone: (b: Blob & { name?: string }) => void; busy: boolean }) {
  const [rec, setRec] = useState<MediaRecorder | null>(null);
  const [secs, setSecs] = useState(0);
  const [err, setErr] = useState("");
  const chunks = useRef<Blob[]>([]);
  useEffect(() => {
    if (!rec) return;
    const t = setInterval(() => setSecs((s) => s + 1), 1000);
    return () => clearInterval(t);
  }, [rec]);
  const start = async () => {
    setErr("");
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: false, noiseSuppression: false, autoGainControl: false, channelCount: 1, sampleRate: 48000 } });
      const mime = ["audio/webm;codecs=opus", "audio/webm", "audio/mp4"].find((m) => MediaRecorder.isTypeSupported(m)) || "";
      const r = new MediaRecorder(stream, mime ? { mimeType: mime, audioBitsPerSecond: 256000 } : undefined);
      chunks.current = [];
      r.ondataavailable = (e) => e.data.size && chunks.current.push(e.data);
      r.onstop = () => {
        stream.getTracks().forEach((t) => t.stop());
        const type = r.mimeType || "audio/webm";
        const blob = new Blob(chunks.current, { type }) as Blob & { name?: string };
        blob.name = `recording-${new Date().toISOString().slice(0, 19).replace(/[:T]/g, "-")}.${type.includes("mp4") ? "m4a" : "webm"}`;
        onDone(blob);
      };
      r.start(1000);
      setSecs(0);
      setRec(r);
    } catch (e) {
      setErr(`Couldn't use the microphone: ${(e as Error).message}. Allow microphone access for this site, or upload a file.`);
    }
  };
  const stop = () => { rec?.stop(); setRec(null); };
  return (
    <div>
      {err && <div className="mb-2"><Alert>{err}</Alert></div>}
      {!rec
        ? <Button onClick={start} disabled={busy}><Mic size={15} /> {busy ? "Analysing…" : "Record"}</Button>
        : <div className="flex items-center gap-3">
            <span className="inline-flex items-center gap-2 text-sm font-medium text-danger"><span className="h-2.5 w-2.5 animate-pulse rounded-full bg-danger" />Recording {Math.floor(secs / 60)}:{String(secs % 60).padStart(2, "0")}</span>
            <Button variant="secondary" onClick={stop}><Square size={14} /> Stop and upload</Button>
          </div>}
    </div>
  );
}

function SampleRow({ vid, s, canEdit, onDelete }: { vid: string; s: Sample; canEdit: boolean; onDelete: () => void }) {
  const a = s.analysis;
  return (
    <li className="py-3 text-sm">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-medium">{s.name}</span>
        <span className="text-muted">{Math.round(s.speech_seconds)} s of speech</span>
        <Badge tone={a.score >= 75 ? "brand" : a.score >= 50 ? "neutral" : "danger"}>Quality {a.score}/100</Badge>
        {s.cleaned && <Badge tone="neutral">Noise removed</Badge>}
        {canEdit && <button type="button" onClick={onDelete} className="ml-auto text-xs text-muted hover:text-danger">Remove</button>}
      </div>
      <div className="mt-2 flex flex-wrap items-center gap-2">
        {s.has_before && <PlayButton label="Before (as recorded)" path={`/voices/${vid}/recordings/${s.id}/audio?version=before`} />}
        <PlayButton label={s.has_before ? "After (noise removed)" : "Play"} path={`/voices/${vid}/recordings/${s.id}/audio`} />
      </div>
      <div className="mt-1 text-xs text-muted">
        Loudness {a.mean_db ?? "–"} dB · peak {a.peak_db ?? "–"} dB · background {a.noise_db ?? "–"} dB{a.source_rate ? ` · ${Math.round(a.source_rate / 1000)} kHz` : ""}
      </div>
      {a.tips.length > 0 && <ul className="mt-1 list-disc pl-5 text-xs text-amber-800">{a.tips.map((t) => <li key={t}>{t}</li>)}</ul>}
    </li>
  );
}

function PlayButton({ label, path }: { label: string; path: string }) {
  const [url, setUrl] = useState<string | null>(null);
  const audio = useRef<HTMLAudioElement | null>(null);
  const [playing, setPlaying] = useState(false);
  const [err, setErr] = useState("");
  useEffect(() => () => { audio.current?.pause(); if (url) URL.revokeObjectURL(url); }, [url]);
  const play = async () => {
    try {
      let u = url;
      if (!u) { u = URL.createObjectURL(await apiBlob(path)); setUrl(u); }
      if (!audio.current) { audio.current = new Audio(u); audio.current.onended = () => setPlaying(false); }
      if (playing) { audio.current.pause(); setPlaying(false); } else { await audio.current.play(); setPlaying(true); }
    } catch (e) { setErr((e as Error).message); }
  };
  return (
    <button type="button" onClick={play} title={err || undefined}
      className="inline-flex items-center gap-1.5 rounded-full border border-line px-3 py-1 text-xs hover:bg-slate-50">
      {playing ? <Pause size={12} /> : <Play size={12} />} {label}
    </button>
  );
}

function ModelPicker({ v, engines, canEdit, onSave }: { v: Voice; engines: Engine[]; canEdit: boolean; onSave: (j: Record<string, unknown>) => void }) {
  const cur = engines.find((e) => e.id === v.engine) ?? engines[0];
  const es = v.engine_settings ?? {};
  const slider = (key: string, label: string, hint: string, def: number, min = 0, max = 1) => (
    <label className="block text-sm">
      <span className="flex justify-between"><span>{label}</span><span className="text-muted">{Number(es[key] ?? def).toFixed(2)}</span></span>
      <input type="range" min={min} max={max} step={0.05} defaultValue={Number(es[key] ?? def)} disabled={!canEdit} className="w-full"
        onMouseUp={(e) => onSave({ [key]: Number((e.target as HTMLInputElement).value) })}
        onTouchEnd={(e) => onSave({ [key]: Number((e.target as HTMLInputElement).value) })}
        onKeyUp={(e) => onSave({ [key]: Number((e.target as HTMLInputElement).value) })} />
      <span className="text-xs text-muted">{hint}</span>
    </label>
  );
  return (
    <div className="mb-4 space-y-3 rounded-xl border border-line p-3">
      <Field label="Voice model">
        <Select className="w-full" value={v.engine} disabled={!canEdit} onChange={(e) => onSave({ engine: e.target.value })}>
          {engines.map((e) => <option key={e.id} value={e.id}>{e.label}{e.available ? "" : ` (${e.status})`}</option>)}
        </Select>
      </Field>
      {cur && <p className="text-xs text-muted">{cur.note}{!cur.available && <> <b>{cur.status}.</b></>}</p>}
      {!v.engine_settings?.engine_chosen && <p className="text-xs text-muted">Not chosen here yet: this voice follows Settings → Integrations → Task routing → Voice-over (its first custom-voice step and model name). Choosing a model above fixes it for this voice.</p>}
      {cur?.id === "indicf5" && !cur.available && (
        <p className="text-xs text-muted">Set-up steps: voice-server/indicf5/README.md in the project (Hugging Face account, then setup.bat).</p>
      )}
      <div className="grid gap-3 md:grid-cols-2">
        {v.engine === "elevenlabs" ? (
          <>
            {slider("similarity", "Similarity to her voice", "Higher sounds more like her; too high can copy room noise.", 0.9)}
            {slider("stability", "Stability", "Lower is more expressive and varied; higher is steadier.", 0.45)}
          </>
        ) : (
          <>
            {slider("exaggeration", "Expressiveness", "0.5 is natural; higher is livelier (and a little faster).", 0.5, 0.2, 1.2)}
            {slider("cfg_weight", "Pace and clarity", "Lower is slower and more relaxed; 0.5 is the default.", 0.5)}
          </>
        )}
      </div>
    </div>
  );
}

function TryIt({ v, engines }: { v: Voice; engines: Engine[] }) {
  const [text, setText] = useState("नमस्ते दोस्तों! आज हम Python में variables सीखेंगे। Let's get started!");
  const [clips, setClips] = useState<Record<string, string>>({});
  useEffect(() => () => { Object.values(clips).forEach((u) => URL.revokeObjectURL(u)); }, []); // eslint-disable-line react-hooks/exhaustive-deps
  const [progress, setProgress] = useState("");
  const go = useMutation({
    // made in the background and fetched when ready: the first line can take minutes, longer than a web request may run
    mutationFn: async (k: string) => {
      const { job_id } = await api<{ job_id: string }>(`/voices/${v.id}/preview`, { method: "POST",
        json: { text, background: true, ...(k === "video" ? { as_video: true } : { engine: k }) } });
      setProgress("Waiting for your computer…");
      for (let i = 0; i < 400; i++) {
        await new Promise((r) => setTimeout(r, i < 5 ? 1500 : 3000));
        const blob = await apiBlob(`/voices/previews/${job_id}`);
        if (!blob.type.includes("json")) { setProgress(""); return { blob, k }; }
        const st = JSON.parse(await blob.text()) as { status: string; progress: string | null };
        setProgress(st.progress || (st.status === "queued" ? "Queued…" : "Speaking…"));
      }
      throw new Error("The preview is taking too long. Is the computer awake and the voice server running?");
    },
    onError: () => setProgress(""),
    onSuccess: ({ blob, k }) => setClips((c) => { if (c[k]) URL.revokeObjectURL(c[k]); return { ...c, [k]: URL.createObjectURL(blob) }; }),
  });
  const ready = engines.filter((e) => e.available);
  const label = (k: string) => k === "video" ? `As in a video (${engines.find((e) => e.id === v.engine)?.label.split(" (")[0] ?? ""})`
    : engines.find((e) => e.id === k)?.label.split(" (")[0] ?? k;
  return (
    <div className="space-y-2">
      <p className="text-sm text-muted">Type anything in English or Hindi and hear it in {v.speaker_name}'s voice. Compare the models on the same line, and hear how it sounds in a video (same voice-over processing, soft music under the voice).</p>
      <Textarea rows={2} maxLength={600} value={text} onChange={(e) => setText(e.target.value)} />
      {go.error && <Alert>{(go.error as Error).message}</Alert>}
      <div className="flex flex-wrap items-center gap-2">
        {ready.map((e) => (
          <Button key={e.id} variant="secondary" onClick={() => go.mutate(e.id)} disabled={go.isPending || !text.trim()}>
            <Volume2 size={15} /> {go.isPending && go.variables === e.id ? "Speaking…" : `Hear: ${label(e.id)}`}
          </Button>
        ))}
        <Button variant="secondary" onClick={() => go.mutate("video")} disabled={go.isPending || !text.trim() || !engines.find((e) => e.id === v.engine)?.available}>
          <Volume2 size={15} /> {go.isPending && go.variables === "video" ? "Making the video sound…" : "Hear it as in a video"}
        </Button>
        {ready.length === 0 && <span className="text-xs text-muted">Connect the voice server or add ElevenLabs first.</span>}
      </div>
      {go.isPending && <p className="text-xs text-muted">{progress || "The first time with a model can take a few minutes."}</p>}
      {Object.entries(clips).map(([k, u]) => (
        <div key={k} className="flex flex-wrap items-center gap-2 text-xs text-muted"><span className="w-56">{label(k)}</span><audio src={u} controls className="h-9" /></div>
      ))}
    </div>
  );
}
