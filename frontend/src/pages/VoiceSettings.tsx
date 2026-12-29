import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CheckCircle2, Mic, Pause, Play, Square, Trash2, Upload, Volume2 } from "lucide-react";
import { api, apiBlob, apiFile } from "../api/client";
import { useAuth } from "../auth/AuthContext";
import { Alert, Badge, Button, Card, Field, Input, PageHeader, Select, Spinner, Textarea } from "../components/ui";

type Analysis = { seconds: number; speech_seconds: number; mean_db: number | null; peak_db: number | null; noise_db: number | null;
  source_rate: number | null; score: number; tips: string[] };
type Sample = { id: string; name: string; seconds: number; speech_seconds: number; analysis: Analysis; added_at: string };
type Voice = { id: string; name: string; speaker_name: string; status: "recording" | "ready" | "disabled"; is_default: boolean;
  when_offline: "wait" | "standard"; consent_at: string | null; samples: Sample[]; ready: boolean;
  analysis: { speech_seconds?: number; quality?: number; recordings?: number; tips?: string[] } };
type Section = { title: string; text: string; consent?: boolean };
type Data = { voices: Voice[]; script: Section[]; tips: string[]; server: { connected: boolean; name: string | null };
  min_seconds: number; good_seconds: number };

const KEY = ["voices"];

export default function VoiceSettings() {
  const { can } = useAuth();
  const canEdit = can("integration.manage");
  const [speaker, setSpeaker] = useState("");
  const q = useQuery({ queryKey: [...KEY, speaker], queryFn: () => api<Data>(`/voices${speaker ? `?speaker=${encodeURIComponent(speaker)}` : ""}`) });
  const d = q.data;
  const voice = d?.voices[d.voices.length - 1];
  return (
    <div className="mx-auto max-w-4xl space-y-6">
      <PageHeader title="Voice"
        description="Give every video and voice-over a real person's voice. She reads the script below, you upload the recording, and the voice server on your computer speaks every voice-over in her voice (open-source Chatterbox, English and Hindi, free)." />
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
          {voice ? <VoiceCard v={voice} d={d} canEdit={canEdit} /> : <NewVoice canEdit={canEdit} speaker={speaker} setSpeaker={setSpeaker} />}
          <ScriptCard d={d} speaker={voice?.speaker_name || speaker} />
        </>
      )}
    </div>
  );
}

function NewVoice({ canEdit, speaker, setSpeaker }: { canEdit: boolean; speaker: string; setSpeaker: (s: string) => void }) {
  const qc = useQueryClient();
  const [consent, setConsent] = useState(false);
  const create = useMutation({
    mutationFn: () => api<Voice>("/voices", { method: "POST", json: { speaker_name: speaker, consent } }),
    onSuccess: () => qc.invalidateQueries({ queryKey: KEY }),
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
            <p className="whitespace-pre-line text-lg leading-relaxed">{s.text}</p>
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
            {v.is_default && <Badge tone="brand"><CheckCircle2 size={12} className="mr-1 inline" />Speaks every voice-over</Badge>}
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
          <p className="mb-3 text-sm text-muted">She reads the script below, starting with the consent paragraph. Record here with the microphone, or upload a file from a voice-recorder app (MP3, M4A, WAV, OGG, WebM).</p>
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
          <h2 className="mb-1 font-semibold">3. Try it and switch it on</h2>
          <TryIt v={v} connected={d.server.connected} />
          {canEdit && (
            <div className="mt-4 flex flex-wrap items-end gap-3 border-t border-line pt-4">
              {v.is_default
                ? <Button variant="secondary" onClick={() => save.mutate({ is_default: false })}>Stop using it for voice-overs</Button>
                : <Button onClick={() => save.mutate({ is_default: true })}><Volume2 size={15} /> Use for every voice-over</Button>}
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
      const stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: false, noiseSuppression: false, autoGainControl: true, channelCount: 1 } });
      const mime = ["audio/webm;codecs=opus", "audio/webm", "audio/mp4"].find((m) => MediaRecorder.isTypeSupported(m)) || "";
      const r = new MediaRecorder(stream, mime ? { mimeType: mime, audioBitsPerSecond: 128000 } : undefined);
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
  const [url, setUrl] = useState<string | null>(null);
  const audio = useRef<HTMLAudioElement | null>(null);
  const [playing, setPlaying] = useState(false);
  useEffect(() => () => { if (url) URL.revokeObjectURL(url); }, [url]);
  const play = async () => {
    let u = url;
    if (!u) { u = URL.createObjectURL(await apiBlob(`/voices/${vid}/recordings/${s.id}/audio`)); setUrl(u); }
    if (!audio.current) { audio.current = new Audio(u); audio.current.onended = () => setPlaying(false); }
    if (playing) { audio.current.pause(); setPlaying(false); } else { await audio.current.play(); setPlaying(true); }
  };
  const a = s.analysis;
  return (
    <li className="py-3 text-sm">
      <div className="flex flex-wrap items-center gap-2">
        <button type="button" onClick={play} className="rounded-full border border-line p-1.5 hover:bg-slate-50" aria-label="Play">{playing ? <Pause size={14} /> : <Play size={14} />}</button>
        <span className="font-medium">{s.name}</span>
        <span className="text-muted">{Math.round(s.speech_seconds)} s of speech</span>
        <Badge tone={a.score >= 75 ? "brand" : a.score >= 50 ? "neutral" : "danger"}>Quality {a.score}/100</Badge>
        {canEdit && <button type="button" onClick={onDelete} className="ml-auto text-xs text-muted hover:text-danger">Remove</button>}
      </div>
      <div className="mt-1 text-xs text-muted">
        Loudness {a.mean_db ?? "–"} dB · peak {a.peak_db ?? "–"} dB · background {a.noise_db ?? "–"} dB{a.source_rate ? ` · ${Math.round(a.source_rate / 1000)} kHz` : ""}
      </div>
      {a.tips.length > 0 && <ul className="mt-1 list-disc pl-5 text-xs text-amber-800">{a.tips.map((t) => <li key={t}>{t}</li>)}</ul>}
    </li>
  );
}

function TryIt({ v, connected }: { v: Voice; connected: boolean }) {
  const [text, setText] = useState("नमस्ते दोस्तों! आज हम Python में variables सीखेंगे। Let's get started!");
  const [url, setUrl] = useState<string | null>(null);
  useEffect(() => () => { if (url) URL.revokeObjectURL(url); }, [url]);
  const go = useMutation({
    mutationFn: () => apiFile(`/voices/${v.id}/preview`, { text }),
    onSuccess: ({ blob }) => { if (url) URL.revokeObjectURL(url); setUrl(URL.createObjectURL(blob)); },
  });
  return (
    <div className="space-y-2">
      <p className="text-sm text-muted">Type anything in English or Hindi and hear it in {v.speaker_name}'s voice.</p>
      <Textarea rows={2} maxLength={600} value={text} onChange={(e) => setText(e.target.value)} />
      {go.error && <Alert>{(go.error as Error).message}</Alert>}
      <div className="flex flex-wrap items-center gap-3">
        <Button variant="secondary" onClick={() => go.mutate()} disabled={!connected || go.isPending || !text.trim()}>
          <Volume2 size={15} /> {go.isPending ? "Speaking… (first time can take a minute)" : "Hear it"}
        </Button>
        {!connected && <span className="text-xs text-muted">Connect the voice server first.</span>}
        {url && <audio src={url} controls autoPlay className="h-9" />}
      </div>
    </div>
  );
}
