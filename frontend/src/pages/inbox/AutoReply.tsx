// AI replies to comments: how replies are written (length, tone, emojis, your own instructions and system prompt, with
// a live preview) for both suggestions and automatic replies; and automation (off / drafts to approve / fully
// automatic), which platforms and kinds of comments, delay and daily limit. Negative or urgent comments are always
// left for a person.
import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Bot, ShieldCheck, Sparkles } from "lucide-react";
import { api } from "../../api/client";
import { Alert, Button, Modal, Textarea } from "../../components/ui";

export type AutoReplyCfg = {
  enabled: boolean; mode: "draft" | "auto"; platforms: string[]; emoji: "none" | "light" | "rich" | "brand";
  sentiments: ("positive" | "neutral" | "question")[]; delay_minutes: number; max_per_day: number; instructions: string;
  started_at: string | null; available_platforms: { id: string; label: string }[];
  length: "very_short" | "short" | "medium" | "platform"; tone: string[]; system_prompt: string;
  use_company_facts: boolean; suggestions_emoji: "none" | "light" | "rich" | "brand";
  tones: string[]; default_system_prompt: string; always_rules: string;
};

const LENGTHS: { id: AutoReplyCfg["length"]; label: string; hint: string }[] = [
  { id: "very_short", label: "Very short", hint: "One sentence, up to 160 characters" },
  { id: "short", label: "Short", hint: "One or two sentences, up to 280" },
  { id: "medium", label: "Medium", hint: "Two to four sentences, up to 500" },
  { id: "platform", label: "As needed", hint: "Up to what the platform allows" },
];
const STYLE_KEYS = ["length", "tone", "system_prompt", "instructions", "use_company_facts", "suggestions_emoji"] as const;

export function useAutoReply() {
  return useQuery({ queryKey: ["inbox-autoreply"], queryFn: () => api<AutoReplyCfg>("/inbox/autoreply"), staleTime: 60_000 });
}

const EMOJI: { id: AutoReplyCfg["emoji"]; label: string; sample: string }[] = [
  { id: "rich", label: "Expressive", sample: "Thank you so much, Priya! 🙏 Glad it helped 🚀" },
  { id: "light", label: "Subtle", sample: "Thanks, Priya, glad it helped 🙂" },
  { id: "none", label: "None", sample: "Thanks, Priya, glad it helped." },
  { id: "brand", label: "Brand setting", sample: "Follows the emoji rule in Brand settings" },
];
const KINDS: { id: AutoReplyCfg["sentiments"][number]; label: string }[] = [
  { id: "positive", label: "Praise and thanks" }, { id: "neutral", label: "General comments" }, { id: "question", label: "Questions" },
];

export default function AutoReplySettings({ onClose }: { onClose: () => void }) {
  const qc = useQueryClient();
  const q = useAutoReply();
  const [f, setF] = useState<AutoReplyCfg | null>(null);
  useEffect(() => { if (q.data && !f) setF(q.data); }, [q.data, f]);
  const save = useMutation({
    mutationFn: (body: Partial<AutoReplyCfg>) => api<AutoReplyCfg>("/inbox/autoreply", { method: "PUT", json: body }),
    onSuccess: (d) => { qc.setQueryData(["inbox-autoreply"], d); onClose(); },
  });
  const [sample, setSample] = useState("Meaning change rating is a useful idea since reviewers usually waste time guessing why a clause was flagged.");
  const preview = useMutation({
    mutationFn: () => api<{ replies: string[] }>("/inbox/autoreply/preview", {
      method: "POST", json: { text: sample, platform: "linkedin_org", style: f && Object.fromEntries(STYLE_KEYS.map((k) => [k, f[k]])) },
    }),
  });
  if (!f) return <Modal title="AI replies" onClose={onClose} wide><p className="text-sm text-muted">Loading…</p></Modal>;
  const set = (p: Partial<AutoReplyCfg>) => setF({ ...f, ...p });
  const mode = !f.enabled ? "off" : f.mode;
  const card = (on: boolean) => `flex-1 rounded-xl border px-3 py-2.5 text-left text-sm transition-colors ${on ? "border-primary-500 bg-primary-50 ring-2 ring-primary-500/15" : "border-line hover:border-primary-300"}`;
  const chip = (on: boolean) => `rounded-full border px-2.5 py-1 text-xs ${on ? "border-primary-500 bg-primary-50 font-semibold text-primary-800" : "border-line text-muted hover:text-ink"}`;
  const allPlatforms = f.platforms.length === 0;

  return (
    <Modal title="AI replies to comments" onClose={onClose} wide>
      <div className="space-y-5 text-sm">
        {save.error && <Alert>{(save.error as Error).message}</Alert>}
        <section className="space-y-4 rounded-xl border border-line p-4">
          <div>
            <div className="font-semibold text-ink">How replies are written</div>
            <p className="text-xs text-muted">Used for the suggestions in every conversation and for automatic replies.</p>
          </div>
          <div>
            <div className="mb-2 font-medium text-ink">Length</div>
            <div className="grid gap-2 sm:grid-cols-4">
              {LENGTHS.map((l) => (
                <button key={l.id} type="button" className={card(f.length === l.id)} onClick={() => set({ length: l.id })}>
                  <b className="block">{l.label}</b><span className="text-xs text-muted">{l.hint}</span>
                </button>
              ))}
            </div>
          </div>
          <div>
            <div className="mb-2 font-medium text-ink">Tone <span className="font-normal text-muted">(up to 5)</span></div>
            <div className="flex flex-wrap gap-1.5">
              {f.tones.map((t) => {
                const on = f.tone.includes(t);
                return <button key={t} type="button" className={chip(on)} disabled={!on && f.tone.length >= 5}
                  onClick={() => set({ tone: on ? f.tone.filter((x) => x !== t) : [...f.tone, t] })}>{t[0].toUpperCase() + t.slice(1)}</button>;
              })}
            </div>
          </div>
          <div className="grid gap-4 sm:grid-cols-2">
            <label className="block"><span className="font-medium text-ink">Emojis in suggestions</span>
              <select value={f.suggestions_emoji} onChange={(e) => set({ suggestions_emoji: e.target.value as AutoReplyCfg["suggestions_emoji"] })}
                className="mt-1 h-9 w-full rounded-lg border border-line bg-surface px-2 text-sm">
                <option value="brand">Brand setting</option><option value="none">None</option>
                <option value="light">Subtle (at most one)</option><option value="rich">Expressive</option>
              </select>
            </label>
            <label className="flex items-start gap-2 pt-6">
              <input type="checkbox" className="mt-1" checked={f.use_company_facts} onChange={(e) => set({ use_company_facts: e.target.checked })} />
              <span><span className="font-medium text-ink">Use company facts</span>
                <span className="block text-xs text-muted">Products and company knowledge, so answers can be specific (never invented).</span></span>
            </label>
          </div>
          <label className="block"><span className="font-medium text-ink">Instructions <span className="font-normal text-muted">(optional)</span></span>
            <Textarea rows={2} maxLength={1000} value={f.instructions} onChange={(e) => set({ instructions: e.target.value })}
              placeholder="For example: invite people to book a demo at hrpai.in/contact when they ask about pricing. Sign off with — Team HRP AI." />
          </label>
          <label className="block"><span className="font-medium text-ink">System prompt <span className="font-normal text-muted">(optional: who the AI is when it writes replies)</span></span>
            <Textarea rows={4} maxLength={4000} value={f.system_prompt} onChange={(e) => set({ system_prompt: e.target.value })}
              placeholder={f.default_system_prompt} />
            <span className="mt-1 block text-xs text-muted">Empty uses the default shown above. These rules are always added after yours: {f.always_rules}</span>
          </label>
          <div className="rounded-lg bg-slate-50 p-3">
            <div className="mb-1.5 flex items-center gap-2 font-medium text-ink"><Sparkles size={14} /> Try it</div>
            <Textarea rows={2} maxLength={1500} value={sample} onChange={(e) => setSample(e.target.value)} placeholder="Paste a sample comment" />
            <div className="mt-2 flex items-center gap-2">
              <Button variant="secondary" disabled={!sample.trim() || preview.isPending} onClick={() => preview.mutate()}>
                <Sparkles size={14} /> {preview.isPending ? "Writing…" : "Preview replies"}</Button>
              <span className="text-xs text-muted">Uses the settings on this screen, saved or not. Nothing is sent.</span>
            </div>
            {preview.error && <div className="mt-2"><Alert>{(preview.error as Error).message}</Alert></div>}
            {preview.data && (
              <ul className="mt-2 space-y-1.5">
                {preview.data.replies.map((r, i) => <li key={i} className="rounded-lg border border-line bg-surface px-3 py-2">{r}
                  <span className="ml-2 text-xs text-muted">{r.length} chars</span></li>)}
              </ul>
            )}
          </div>
        </section>

        <div>
          <div className="mb-2 font-medium text-ink">Automatic replies</div>
          <div className="flex flex-col gap-2 sm:flex-row">
            <button type="button" className={card(mode === "off")} onClick={() => set({ enabled: false })}>
              <b className="block">Off</b><span className="text-xs text-muted">Suggestions only when you ask in a conversation.</span>
            </button>
            <button type="button" className={card(mode === "draft")} onClick={() => set({ enabled: true, mode: "draft" })}>
              <b className="block">Draft, I approve</b><span className="text-xs text-muted">Writes a reply for each new comment; you check it and press Send.</span>
            </button>
            <button type="button" className={card(mode === "auto")} onClick={() => set({ enabled: true, mode: "auto" })}>
              <b className="block">Reply automatically</b><span className="text-xs text-muted">Sends the reply itself, within the limits below.</span>
            </button>
          </div>
        </div>

        <div>
          <div className="mb-2 font-medium text-ink">Emojis in automatic replies</div>
          <div className="grid gap-2 sm:grid-cols-2">
            {EMOJI.map((e) => (
              <button key={e.id} type="button" onClick={() => set({ emoji: e.id })} className={card(f.emoji === e.id)}>
                <b className="block">{e.label}</b><span className="text-xs text-muted">{e.sample}</span>
              </button>
            ))}
          </div>
        </div>

        <div className="grid gap-4 sm:grid-cols-2">
          <div>
            <div className="mb-2 font-medium text-ink">Reply to</div>
            <div className="flex flex-wrap gap-1.5">
              {KINDS.map((k) => {
                const on = f.sentiments.includes(k.id);
                return <button key={k.id} type="button" className={chip(on)} onClick={() => set({ sentiments: on ? f.sentiments.filter((x) => x !== k.id) : [...f.sentiments, k.id] })}>{k.label}</button>;
              })}
            </div>
            <p className="mt-1.5 text-xs text-muted">Complaints and urgent comments are never answered by the AI; they wait for you.</p>
          </div>
          <div>
            <div className="mb-2 font-medium text-ink">On</div>
            <div className="flex flex-wrap gap-1.5">
              <button type="button" className={chip(allPlatforms)} onClick={() => set({ platforms: [] })}>Every channel</button>
              {f.available_platforms.map((p) => {
                const on = !allPlatforms && f.platforms.includes(p.id);
                return <button key={p.id} type="button" className={chip(on)}
                  onClick={() => set({ platforms: on ? f.platforms.filter((x) => x !== p.id) : [...f.platforms, p.id] })}>{p.label}</button>;
              })}
            </div>
          </div>
        </div>

        <div className="grid gap-4 sm:grid-cols-2">
          <label className="block"><span className="font-medium text-ink">Wait before replying</span>
            <select value={f.delay_minutes} onChange={(e) => set({ delay_minutes: Number(e.target.value) })}
              className="mt-1 h-9 w-full rounded-lg border border-line bg-surface px-2 text-sm">
              {[0, 2, 5, 10, 15, 30, 60, 120].map((m) => <option key={m} value={m}>{m === 0 ? "No wait" : m < 60 ? `${m} minutes` : `${m / 60} hour${m > 60 ? "s" : ""}`}</option>)}
            </select>
            <span className="mt-1 block text-xs text-muted">A short wait looks more natural than an instant answer.</span>
          </label>
          <label className="block"><span className="font-medium text-ink">At most per day</span>
            <input type="number" min={1} max={500} value={f.max_per_day} onChange={(e) => set({ max_per_day: Math.max(1, Number(e.target.value) || 1) })}
              className="mt-1 h-9 w-full rounded-lg border border-line bg-surface px-2 text-sm" />
            <span className="mt-1 block text-xs text-muted">Automatic replies stop for the day after this many.</span>
          </label>
        </div>

        <div className="flex items-start gap-2 rounded-lg bg-slate-50 px-3 py-2.5 text-xs text-muted">
          <ShieldCheck size={15} className="mt-0.5 shrink-0 text-emerald-600" />
          <span>Replies use your brand voice and company facts only (no invented prices or promises), answer in the commenter's language,
            only cover comments that arrive after you switch this on, and reply to the same person at most twice per thread.
            Every AI reply is marked in the inbox and the Activity log.</span>
        </div>

        <div className="flex justify-end gap-2 border-t border-line pt-3">
          <Button variant="secondary" onClick={onClose}>Cancel</Button>
          <Button disabled={save.isPending} onClick={() => save.mutate({
            enabled: f.enabled, mode: f.mode, emoji: f.emoji, sentiments: f.sentiments, platforms: f.platforms,
            delay_minutes: f.delay_minutes, max_per_day: f.max_per_day, instructions: f.instructions,
            length: f.length, tone: f.tone, system_prompt: f.system_prompt, use_company_facts: f.use_company_facts,
            suggestions_emoji: f.suggestions_emoji,
          })}><Bot size={15} /> {save.isPending ? "Saving…" : "Save"}</Button>
        </div>
      </div>
    </Modal>
  );
}
