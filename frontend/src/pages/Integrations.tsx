import { useEffect, useMemo, useState, type FormEvent } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, ArrowDown, ArrowUp, ExternalLink, PlugZap, Plus, RefreshCw, RotateCcw, Trash2 } from "lucide-react";
import { Link } from "react-router-dom";
import { api } from "../api/client";
import { UsageReport } from "./AiUsage";
import { useAuth } from "../auth/AuthContext";
import {
  Alert, Badge, Button, Card, EmptyState, Field, Input, Modal, PageHeader, Select, Tabs, Textarea, Toggle, formatDate,
} from "../components/ui";
import { ListFooter } from "../components/ListFooter";

export type Spec = {
  id: string; kind: string; label: string; style: string; base_url: string; key: boolean; free: string; docs: string;
  examples: string[]; local: boolean; slow?: boolean; setup?: string[]; fields: { name: string; label: string; secret: boolean }[];
  /** False for developer apps of switched-off platforms (TikTok in India): not offered for new setups. */
  offered?: boolean;
};
export type ProviderCfg = {
  key_count?: number;
  id: string; kind: string; provider: string; name: string; label: string; base_url: string;
  secrets: Record<string, string>; fields: Record<string, string>; settings: Record<string, any>; enabled: boolean;
  monthly_budget_usd: number | null; month_spend_usd: number | null; last_test_ok: boolean | null;
  last_test_at: string | null; last_test_message: string | null; billing?: "free" | "paid";
};
type RouteTask = { label: string; kind: string; model_type: string };
type Catalog = { providers: Spec[]; tasks: Record<string, string>; media_tasks: Record<string, string>; route_tasks: Record<string, RouteTask> };
type ModelList = { models: string[]; types: Record<string, string>; source?: string | null; synced_at?: string | null; error?: string | null; missing?: string[] };
type Status = { provider_id: string; model: string; state: string; label: string; reason: string | null; until: string | null; last_error: string | null };
type Step = { provider_id: string; model: string };

const AI_KINDS = ["llm", "image", "tts", "video"];
const GROUPS: { id: string; label: string; kinds: string[]; blurb: string }[] = [
  { id: "ai", label: "Text models", kinds: ["llm"], blurb: "Models that plan, write and review posts and articles, and make embeddings. Add a local model, a free cloud tier, or a paid API. Model lists refresh automatically every 6 hours; Task routing decides which model does what and what to fall back to." },
  { id: "media", label: "Images, video, voice", kinds: ["image", "video", "tts", "stock"], blurb: "Where images, AI video clips, voice-overs and stock photos come from. Add several and order them in Task routing; if one runs out of credits or hits a limit, the next is used." },
  { id: "web", label: "Search, data, hosting", kinds: ["search", "seo_data", "social_data", "media_host"], blurb: "Web search finds competitors and powers listening and the free keyword tools (DuckDuckGo works free without a key). All other keys here are optional: DataForSEO (paid) adds search volumes, keyword difficulty and exact Google rankings; a free YouTube Data API key and an X API token (paid) add detail to Social presence and Listening. Instagram, Threads and Google Business Profile fetch images from a public URL, so a media host is needed for them." },
  { id: "apps", label: "Social apps", kinds: ["social_app", "google"], blurb: "Your developer app credentials. They let you connect accounts on the Social accounts page." },
  { id: "website", label: "Website", kinds: ["website"], blurb: "Your company website, so SEO articles can be published from the article page. WordPress needs only a free application password (Users → Profile → Application passwords). Free Yoast SEO, Rank Math and Redirection plugins are used when present, never required. For a custom site (React, Next.js…), give a webhook address that receives a signed JSON copy of each article; or use “Download for website” instead." },
  { id: "notify", label: "Email, Telegram", kinds: ["smtp", "imap", "telegram"], blurb: "How notifications leave the app (each person chooses what they receive in Notifications), and an Email inbox (IMAP) that brings LinkedIn's message alerts into the Inbox, since LinkedIn has no API for reading messages." },
];
const KIND_LABEL: Record<string, string> = {
  llm: "Text model", image: "Images", video: "AI video", tts: "Voice-over", stock: "Stock media", search: "Web search",
  media_host: "Media hosting", social_data: "Public social data", social_app: "Social app", google: "Google", smtp: "Email", imap: "Email inbox", telegram: "Telegram", website: "Website", seo_data: "Keyword data (optional)",
};
const TYPE_LABEL: Record<string, string> = {
  chat: "Text", embed: "Embeddings", image: "Image", voice: "Voice", tts_model: "Speech model", video: "Video", other: "Other",
};

function ago(iso?: string | null) {
  if (!iso) return "never";
  const s = (Date.now() - new Date(iso).getTime()) / 1000;
  if (s < 90) return "just now";
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86400) return `${Math.round(s / 3600)} h ago`;
  return `${Math.round(s / 86400)} d ago`;
}
function until(iso: string | null) {
  if (!iso) return "";
  return new Intl.DateTimeFormat("en-IN", { hour: "2-digit", minute: "2-digit", day: "numeric", month: "short" }).format(new Date(iso));
}

function useCatalog() {
  return useQuery({ queryKey: ["int-catalog"], queryFn: () => api<Catalog>("/integrations/catalog"), staleTime: Infinity });
}
function useStatuses() {
  return useQuery({ queryKey: ["int-status"], queryFn: () => api<{ statuses: Status[] }>("/integrations/model-status"), refetchInterval: 300_000 });
}

// ------------------------------------------------------------------ model picker
function ModelPicker({ value, onChange, list, want, placeholder, className = "", sourceLabel }: {
  value: string; onChange: (v: string) => void; list: ModelList | undefined; want?: string[]; placeholder?: string;
  className?: string; sourceLabel?: string;
}) {
  const all = list?.models ?? [];
  const filtered = want ? all.filter((m) => want.includes(list?.types?.[m] ?? "chat")) : all;
  const options = filtered.length ? filtered : all;
  const notListed = !!value && options.length > 0 && !options.includes(value);
  const wrongType = notListed && all.includes(value) ? (list?.types?.[value] ?? "chat") : null;
  const wantLabel = want?.length === 1 ? (TYPE_LABEL[want[0]] ?? want[0]).toLowerCase() : "the right kind of";
  const [typing, setTyping] = useState(false);
  useEffect(() => { if (notListed) setTyping(true); }, [notListed]);

  if (!options.length || typing) {
    return (
      <div className={className}>
        <Input value={value} onChange={(e) => onChange(e.target.value)} placeholder={placeholder ?? "model name"} />
        {options.length > 0 && (
          <div className="mt-1 flex flex-wrap items-center gap-x-2 text-xs">
            {notListed && (
              <span className="inline-flex items-center gap-1 text-amber-700">
                <AlertTriangle size={12} />
                {wrongType ? `This is a ${(TYPE_LABEL[wrongType] ?? wrongType).toLowerCase()} model, not ${wantLabel === "embeddings" ? "an embedding" : `a ${wantLabel}`} model` : `Not in ${sourceLabel ?? "the provider"}'s current list`}
              </span>
            )}
            <button type="button" className="text-primary-700 hover:underline" onClick={() => { setTyping(false); if (notListed) onChange(""); }}>
              Choose from {options.length} available
            </button>
          </div>
        )}
      </div>
    );
  }
  return (
    <Select className={className} value={value} onChange={(e) => e.target.value === "__type" ? setTyping(true) : onChange(e.target.value)}>
      <option value="">Choose…</option>
      {options.map((m) => <option key={m} value={m}>{m}{!want && list?.types?.[m] && list.types[m] !== "chat" ? ` (${TYPE_LABEL[list.types[m]] ?? list.types[m]})` : ""}</option>)}
      <option value="__type">Type another name…</option>
    </Select>
  );
}

// ------------------------------------------------------------------ add / edit
function codeify(text: string) {
  return text.split("`").map((part, i) => (i % 2 === 1
    ? <code key={i} className="rounded bg-black/[0.06] px-1 py-0.5 font-mono text-[0.85em] dark:bg-white/10">{part}</code>
    : <span key={i}>{part}</span>));
}

function SetupGuide({ spec }: { spec: Spec }) {
  const [open, setOpen] = useState(true);
  if (!spec.setup?.length) return null;
  return (
    <div className="rounded-lg border border-line p-3">
      <button type="button" onClick={() => setOpen(!open)} className="flex w-full items-center gap-2 text-sm font-medium">
        <PlugZap size={15} className="text-primary-700" /> Step-by-step: use your local models through a Cloudflare Tunnel
        <ArrowDown size={14} className={`ml-auto transition-transform ${open ? "" : "-rotate-90"}`} />
      </button>
      {open && (
        <ol className="mt-3 list-decimal space-y-2 pl-5 text-sm text-muted">
          {spec.setup.map((step, i) => <li key={i} className="leading-relaxed">{codeify(step)}</li>)}
          {spec.docs && <li className="leading-relaxed">More detail in the <a className="text-primary-700 underline" href={spec.docs} target="_blank" rel="noreferrer">Cloudflare Tunnel docs <ExternalLink size={12} className="inline" /></a>.</li>}
        </ol>
      )}
    </div>
  );
}

function ProviderForm({ spec, existing, onClose }: { spec: Spec; existing?: ProviderCfg; onClose: () => void }) {
  const qc = useQueryClient();
  const st = existing?.settings ?? {};
  const [name, setName] = useState(existing?.name ?? spec.label);
  const [baseUrl, setBaseUrl] = useState(existing?.base_url ?? spec.base_url);
  const [secrets, setSecrets] = useState<Record<string, string>>({ ...(existing?.fields ?? {}) });
  const [defaultModel, setDefaultModel] = useState<string>(st.default_model ?? "");
  const [embedModel, setEmbedModel] = useState<string>(st.embed_model ?? "");
  const [voice, setVoice] = useState<string>(st.voice ?? "");
  const [budget, setBudget] = useState(existing?.monthly_budget_usd?.toString() ?? "");
  const [billing, setBilling] = useState<string>(st.billing ?? existing?.billing ?? (/^(free|limited free)/i.test(spec.free) ? "free" : "paid"));
  const [priceIn, setPriceIn] = useState<string>(st.prices?.["*"]?.[0]?.toString() ?? "");
  const [priceOut, setPriceOut] = useState<string>(st.prices?.["*"]?.[1]?.toString() ?? "");
  const unitKey = spec.kind === "image" ? "image" : spec.kind === "tts" ? "minute" : spec.kind === "video" ? "video" : "";
  const [unitPrice, setUnitPrice] = useState<string>(unitKey ? (st.prices?.[unitKey]?.toString() ?? "") : "");
  const isAI = AI_KINDS.includes(spec.kind);

  const stored = useQuery({
    queryKey: ["models", existing?.id],
    queryFn: () => api<ModelList>(`/integrations/providers/${existing!.id}/models`),
    enabled: !!existing && isAI, retry: false,
  });
  const live = useMutation({
    mutationFn: () => existing && !Object.values(secrets).some((v) => v && !v.startsWith("••")) && baseUrl === existing.base_url
      ? api<ModelList>(`/integrations/providers/${existing.id}/models?refresh=true`)
      : api<ModelList>("/integrations/discover", { method: "POST", json: { provider: spec.id, base_url: baseUrl || null, secrets, provider_id: existing?.id ?? null } }),
  });
  // Local and key-less providers can list models straight away.
  useEffect(() => { if (!existing && isAI && !spec.key) live.mutate(); }, []); // eslint-disable-line react-hooks/exhaustive-deps
  // Once a (new) key or address is typed, load the models it can use without waiting for a button press.
  const typedKey = (secrets.api_key ?? "").trim();
  useEffect(() => {
    if (!isAI) return;
    const keyChanged = typedKey.length >= 8 && !typedKey.startsWith("••");
    const baseChanged = !!existing && baseUrl !== existing.base_url && /^https?:\/\/.+/.test(baseUrl);
    if (!keyChanged && !baseChanged) return;
    const t = setTimeout(() => live.mutate(), 700);
    return () => clearTimeout(t);
  }, [typedKey, baseUrl]); // eslint-disable-line react-hooks/exhaustive-deps
  const list: ModelList | undefined = live.data ?? stored.data ?? (spec.examples.length ? { models: spec.examples, types: {}, source: "suggested" } : undefined);

  const save = useMutation({
    mutationFn: () => {
      const settings: Record<string, unknown> = {};
      if (isAI && !spec.local) settings.billing = billing;
      if (spec.kind === "llm") {
        settings.default_model = defaultModel || null;
        settings.embed_model = spec.style === "anthropic" ? null : embedModel || null;
        if (priceIn || priceOut) settings.prices = { ...(st.prices ?? {}), "*": [Number(priceIn || 0), Number(priceOut || 0)] };
      } else if (isAI) {
        settings.default_model = defaultModel || null;
        if (spec.id === "openai_tts") settings.voice = voice || null;
        if (unitKey) settings.prices = { ...(st.prices ?? {}), [unitKey]: unitPrice ? Number(unitPrice) : 0 };
      } else if (defaultModel) settings.default_model = defaultModel;
      const body = {
        name, base_url: spec.base_url || baseUrl ? baseUrl : null, secrets, settings,
        monthly_budget_usd: budget ? Number(budget) : null,
      };
      return existing
        ? api(`/integrations/providers/${existing.id}`, { method: "PATCH", json: body })
        : api("/integrations/providers", { method: "POST", json: { ...body, provider: spec.id } });
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["int-providers"] });
      qc.invalidateQueries({ queryKey: ["models"] });
      qc.invalidateQueries({ queryKey: ["int-status"] });
      onClose();
    },
  });
  const set = (k: string) => (e: { target: { value: string } }) => setSecrets({ ...secrets, [k]: e.target.value });
  const mainWant = spec.kind === "llm" ? ["chat"] : spec.kind === "image" ? ["image"] : spec.id === "openai_tts" ? ["tts_model"] : spec.kind === "tts" ? ["voice"] : undefined;
  const mainLabel = spec.kind === "llm" ? "Default model for writing" : spec.id === "openai_tts" ? "Speech model" : spec.kind === "tts" ? "Voice" : "Model";
  const unitLabel = spec.kind === "image" ? "Price per image (USD)" : spec.kind === "tts" ? "Price per minute of audio (USD)" : "Price per clip (USD)";

  return (
    <Modal title={existing ? `Edit ${existing.name}` : `Add ${spec.label}`} onClose={onClose} wide>
      <form className="space-y-4" onSubmit={(e: FormEvent) => { e.preventDefault(); save.mutate(); }}>
        {save.error && <Alert>{(save.error as Error).message}</Alert>}
        <p className="text-sm text-muted">
          {spec.free}{spec.docs && <> · <a className="text-primary-700 underline" href={spec.docs} target="_blank" rel="noreferrer">Get credentials <ExternalLink size={12} className="inline" /></a></>}
        </p>
        <SetupGuide spec={spec} />
        {spec.id === "smtp" && (
          <SmtpPresets onPick={(p) => setSecrets({ ...secrets, host: p.host, port: p.port, security: p.security,
            from_email: secrets.from_email || secrets.username || "" })} />
        )}
        {spec.id === "imap" && (
          <SmtpPresets presets={IMAP_PRESETS} onPick={(p) => setSecrets({ ...secrets, host: p.host, port: p.port, security: p.security })} />
        )}
        <div className="grid gap-4 sm:grid-cols-2">
          <Field label="Name"><Input required value={name} onChange={(e) => setName(e.target.value)} /></Field>
          {(spec.base_url || spec.id === "custom_openai") && (
            <Field label="Address (base URL)"><Input required value={baseUrl} onChange={(e) => setBaseUrl(e.target.value)} /></Field>
          )}
          {spec.key && (
            <Field label="API key" hint={existing?.secrets.api_key ? `Saved (${existing.secrets.api_key}). Leave empty to keep it.` : undefined}>
              <Input type="password" autoComplete="off" required={!existing} value={secrets.api_key ?? ""} onChange={set("api_key")} />
            </Field>
          )}
          {spec.fields.map((f) => f.name === "workflow_json" ? null : (
            <Field key={f.name} label={f.label} hint={f.secret && existing?.secrets[f.name] ? `Saved (${existing.secrets[f.name]}). Leave empty to keep it.` : undefined}>
              <Input type={f.secret ? "password" : "text"} autoComplete="off" value={secrets[f.name] ?? ""} onChange={set(f.name)} />
            </Field>
          ))}
        </div>
        {spec.fields.some((f) => f.name === "workflow_json") && (
          <Field label="ComfyUI workflow (optional)" hint="Leave empty to use the built-in workflow for the model you choose (Z-Image Turbo, or any checkpoint). For your own graph: Workflow → Export (API), and use {{prompt}}, {{negative}}, {{width}}, {{height}} and {{seed}} where values should go.">
            <Textarea rows={6} className="font-mono text-xs" value={secrets.workflow_json ?? ""} onChange={set("workflow_json")} />
          </Field>
        )}

        {(isAI || spec.examples.length > 0) && (
          <div className="space-y-3 border-t border-line pt-4">
            {isAI && (
              <div className="flex flex-wrap items-center justify-between gap-2 text-sm">
                <span className="text-muted">
                  {live.isPending || stored.isFetching ? "Loading the provider's models…"
                    : list?.source === "live" ? `${list.models.length} models available${list.synced_at ? ` · updated ${ago(list.synced_at)}` : " now"}`
                    : list?.source === "suggested" ? "This provider has no model list; showing suggestions."
                    : spec.key && !existing ? "Enter the key, then load the models it can use." : ""}
                </span>
                <Button type="button" variant="secondary" onClick={() => live.mutate()} disabled={live.isPending || (spec.key && !existing && !secrets.api_key)}>
                  <RefreshCw size={14} className={live.isPending ? "animate-spin" : ""} /> {list?.models.length ? "Refresh list" : "Load models"}
                </Button>
              </div>
            )}
            {(live.error || list?.error) && <Alert tone="warn">Couldn't load the model list: {(live.error as Error)?.message ?? list?.error}</Alert>}
            <div className="grid gap-4 sm:grid-cols-2">
              <Field label={mainLabel}>
                <ModelPicker value={defaultModel} onChange={setDefaultModel} list={list} want={mainWant} placeholder={spec.examples[0] ?? ""} sourceLabel={spec.label} />
              </Field>
              {spec.kind === "llm" && spec.style !== "anthropic" && (  /* Anthropic has no embeddings API */
                <Field label="Embedding model (optional)" hint="Catches duplicate posts and searches your company knowledge.">
                  <ModelPicker value={embedModel} onChange={setEmbedModel} list={list} want={["embed"]} sourceLabel={spec.label} />
                </Field>
              )}
              {spec.id === "openai_tts" && (
                <Field label="Voice"><ModelPicker value={voice} onChange={setVoice} list={list} want={["voice"]} placeholder="alloy" /></Field>
              )}
            </div>
          </div>
        )}
        {isAI && !spec.local && (
          <Field label="Billing" hint={billing === "free"
            ? "No charge is counted. AI usage still shows what it would cost at list price."
            : "Costs use the public list price for each model, unless you enter your own price below."}>
            <Select value={billing} onChange={(e) => setBilling(e.target.value)}>
              <option value="free">Free tier (no charges)</option>
              <option value="paid">Paid (pay per use)</option>
            </Select>
          </Field>
        )}
        {isAI && !spec.local && (
          <div className="grid gap-4 sm:grid-cols-3">
            {spec.kind === "llm" ? (
              <>
                <Field label="Your price per 1M input tokens (USD)" hint="Leave empty to use the list price."><Input inputMode="decimal" value={priceIn} onChange={(e) => setPriceIn(e.target.value)} placeholder="0" /></Field>
                <Field label="Your price per 1M output tokens (USD)"><Input inputMode="decimal" value={priceOut} onChange={(e) => setPriceOut(e.target.value)} placeholder="0" /></Field>
              </>
            ) : (
              <Field label={unitLabel} hint="Leave empty to use the list price."><Input inputMode="decimal" value={unitPrice} onChange={(e) => setUnitPrice(e.target.value)} placeholder="0" /></Field>
            )}
            <Field label="Monthly budget (USD)" hint="Skipped for the rest of the month when reached."><Input inputMode="decimal" value={budget} onChange={(e) => setBudget(e.target.value)} placeholder="No limit" /></Field>
          </div>
        )}
        <div className="flex justify-end gap-2">
          <Button type="button" variant="ghost" onClick={onClose}>Cancel</Button>
          <Button type="submit" disabled={save.isPending}>{existing ? "Save changes" : "Add integration"}</Button>
        </div>
      </form>
    </Modal>
  );
}

function StatusBadge({ s, onReset }: { s?: Status; onReset?: () => void }) {
  if (!s || s.state === "ok") return null;
  const tone = s.state === "cooldown" ? "accent" : "danger";
  return (
    <span className="inline-flex items-center gap-1.5" title={s.last_error ?? undefined}>
      <Badge tone={tone}>{s.reason ?? s.label}{s.state === "cooldown" && s.until ? ` · back ${until(s.until)}` : ""}</Badge>
      {onReset && <button type="button" onClick={onReset} className="text-xs text-primary-700 hover:underline" title="Try this model again now"><RotateCcw size={12} className="inline" /> Retry now</button>}
    </span>
  );
}

function ProviderRow({ cfg, spec, canManage, statuses }: { cfg: ProviderCfg; spec?: Spec; canManage: boolean; statuses: Status[] }) {
  const qc = useQueryClient();
  const [editing, setEditing] = useState(false);
  const refresh = () => { qc.invalidateQueries({ queryKey: ["int-providers"] }); qc.invalidateQueries({ queryKey: ["int-status"] }); };
  const test = useMutation({ mutationFn: () => api<{ ok: boolean; message: string }>(`/integrations/providers/${cfg.id}/test`, { method: "POST" }), onSettled: refresh });
  const toggle = useMutation({ mutationFn: (enabled: boolean) => api(`/integrations/providers/${cfg.id}`, { method: "PATCH", json: { enabled } }), onSuccess: refresh });
  const remove = useMutation({ mutationFn: () => api(`/integrations/providers/${cfg.id}`, { method: "DELETE" }), onSuccess: refresh });
  const reset = useMutation({ mutationFn: (model: string) => api("/integrations/model-status/reset", { method: "POST", json: { provider_id: cfg.id, model } }), onSuccess: refresh });
  const result = test.data ?? (cfg.last_test_message ? { ok: !!cfg.last_test_ok, message: cfg.last_test_message } : null);
  const st = cfg.settings;
  const mine = statuses.filter((s) => s.provider_id === cfg.id && s.state !== "ok");
  const missing: string[] = st.missing_models ?? [];
  const isAI = AI_KINDS.includes(cfg.kind);
  // The saved key / password stopped working (rejected when tested, or the provider said it's invalid): offer to enter it again
  const needsKey = cfg.enabled && !spec?.local && (result?.ok === false && /key|auth|401|403|unauthori[sz]ed|forbidden|invalid|expired|password|token|signature/i.test(result.message)
    || mine.some((x) => x.state === "auth"));
  return (
    <li className="py-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-semibold">{cfg.name}</span>
            <Badge>{KIND_LABEL[cfg.kind] ?? cfg.kind}</Badge>
            {!cfg.enabled && <Badge tone="danger">Off</Badge>}
            {spec?.local && <Badge tone="accent">On this laptop</Badge>}
          </div>
          <div className="mt-0.5 text-sm text-muted">
            {cfg.label}
            {st.default_model && <> · {st.default_model}</>}
            {st.embed_model && <> · embeddings: {st.embed_model}</>}
            {st.voice && <> · voice: {st.voice}</>}
            {cfg.month_spend_usd !== null && cfg.month_spend_usd > 0 && <> · ${cfg.month_spend_usd.toFixed(2)} this month{cfg.monthly_budget_usd ? ` of $${cfg.monthly_budget_usd}` : ""}</>}
          </div>
          {isAI && (st.models_synced_at || st.models_error) && (
            <p className="mt-0.5 text-xs text-muted">
              {st.models_source === "suggested" ? "Suggested models (no list from the provider)" : `${(st.models ?? []).length} models available`}
              {st.models_synced_at && <> · list updated {ago(st.models_synced_at)}</>}
              {st.models_error && <span className="text-amber-700"> · last refresh failed: {String(st.models_error).slice(0, 120)}</span>}
            </p>
          )}
          {missing.length > 0 && (
            <p className="mt-1 flex items-start gap-1.5 text-sm text-amber-800">
              <AlertTriangle size={14} className="mt-0.5 shrink-0" />
              <span>No longer offered: {missing.join(", ")}. Tasks fall back to the next model; pick a replacement in Edit or Task routing.</span>
            </p>
          )}
          {mine.length > 0 && (
            <ul className="mt-1.5 space-y-1 text-sm">
              {mine.map((s) => (
                <li key={s.model} className="flex flex-wrap items-center gap-2">
                  <code className="text-xs">{s.model}</code>
                  <StatusBadge s={s} onReset={canManage ? () => reset.mutate(s.model) : undefined} />
                </li>
              ))}
            </ul>
          )}
          {spec?.key && !spec.local && <ApiKeys cfg={cfg} canManage={canManage} onChange={refresh} />}
          {result && (
            <p className={`mt-1 text-sm ${result.ok ? "text-emerald-700" : "text-danger"}`}>
              {result.message}{cfg.last_test_at && !test.data && <span className="text-muted"> ({formatDate(cfg.last_test_at)})</span>}
            </p>
          )}
        </div>
        {canManage && (
          <div className="flex items-center gap-1">
            <Toggle checked={cfg.enabled} onChange={(v) => toggle.mutate(v)} label="" />
            {needsKey && spec && (
              <Button onClick={() => setEditing(true)} title="Enter the key, password or address again">
                <PlugZap size={14} /> Reconnect
              </Button>
            )}
            <Button variant="secondary" onClick={() => test.mutate()} disabled={test.isPending}>{test.isPending ? "Testing…" : "Test"}</Button>
            <Button variant="ghost" onClick={() => setEditing(true)}>Edit</Button>
            <Button variant="ghost" aria-label={`Remove ${cfg.name}`} onClick={() => remove.mutate()}><Trash2 size={15} /></Button>
          </div>
        )}
      </div>
      {editing && spec && <ProviderForm spec={spec} existing={cfg} onClose={() => setEditing(false)} />}
    </li>
  );
}

type KeyState = { index: number; label: string; masked: string; fingerprint: string; state: string; state_label: string; until: string | null; last_ok_at: string | null };

/** Several accounts / API keys for one provider: when one runs out of credits or hits its limit, the next takes over. */
function ApiKeys({ cfg, canManage, onChange }: { cfg: ProviderCfg; canManage: boolean; onChange: () => void }) {
  const [open, setOpen] = useState(false);
  const [key, setKey] = useState("");
  const [note, setNote] = useState<string | null>(null);
  const q = useQuery({ queryKey: ["int-keys", cfg.id], queryFn: () => api<{ keys: KeyState[] }>(`/integrations/providers/${cfg.id}/keys`), enabled: open || (cfg.key_count ?? 1) > 1 });
  const done = (r: { keys: KeyState[]; note?: string | null }) => { q.refetch(); onChange(); setNote(r.note ?? null); };
  const add = useMutation({ mutationFn: () => api<{ keys: KeyState[]; note: string | null }>(`/integrations/providers/${cfg.id}/keys`, { method: "POST", json: { key } }),
    onSuccess: (r) => { setKey(""); done(r); } });
  const act = useMutation({ mutationFn: ({ fp, op }: { fp: string; op: "main" | "reset" | "remove" }) =>
    api<{ keys: KeyState[] }>(`/integrations/providers/${cfg.id}/keys/${fp}${op === "remove" ? "" : `/${op}`}`, { method: op === "remove" ? "DELETE" : "POST" }),
    onSuccess: done });
  const keys = q.data?.keys ?? [];
  const count = cfg.key_count ?? 1;
  return (
    <div className="mt-2">
      <button type="button" onClick={() => setOpen(!open)} className="text-sm font-medium text-primary-700 hover:underline">
        {count > 1 ? `${count} API keys (accounts) · switch automatically` : "Add another account's API key"} {open ? "▴" : "▾"}
      </button>
      {(open || count > 1) && keys.length > 0 && (
        <ul className="mt-2 space-y-1.5 rounded-lg border border-line bg-slate-50/60 p-2 text-sm">
          {keys.map((k) => (
            <li key={k.fingerprint} className="flex flex-wrap items-center gap-2">
              <span className="w-28 shrink-0 text-muted">{k.label}</span>
              <code className="text-xs" translate="no">{k.masked}</code>
              <span className={`rounded-full px-2 py-0.5 text-xs ${k.state === "ok" ? "bg-emerald-50 text-emerald-800" : k.state === "cooldown" ? "bg-amber-50 text-amber-800" : "bg-red-50 text-red-700"}`}>
                {k.state === "ok" ? "Ready" : k.state_label}{k.until ? ` · until ${new Date(k.until).toLocaleString("en-IN", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" })}` : ""}
              </span>
              {canManage && (
                <span className="ml-auto flex gap-1">
                  {k.state !== "ok" && <Button variant="ghost" className="h-7 px-2 text-xs" onClick={() => act.mutate({ fp: k.fingerprint, op: "reset" })}>Try again now</Button>}
                  {k.index > 0 && <Button variant="ghost" className="h-7 px-2 text-xs" onClick={() => act.mutate({ fp: k.fingerprint, op: "main" })}>Use first</Button>}
                  {keys.length > 1 && <Button variant="ghost" className="h-7 px-2 text-xs" aria-label={`Remove ${k.label}`} onClick={() => act.mutate({ fp: k.fingerprint, op: "remove" })}><Trash2 size={13} /></Button>}
                </span>
              )}
            </li>
          ))}
        </ul>
      )}
      {open && canManage && (
        <form className="mt-2 flex flex-wrap items-center gap-2" onSubmit={(e) => { e.preventDefault(); if (key.trim()) add.mutate(); }}>
          <Input type="password" autoComplete="off" value={key} onChange={(e) => setKey(e.target.value)} placeholder={`API key from another ${cfg.label} account`} className="max-w-sm flex-1" />
          <Button type="submit" variant="secondary" disabled={!key.trim() || add.isPending}>{add.isPending ? "Checking…" : "Add key"}</Button>
          <span className="w-full text-xs text-muted">Keys are used in order. When one runs out of credits, reaches its daily or rate limit, or stops working, the next one takes over straight away, and the first is tried again once its limit resets.</span>
        </form>
      )}
      {(add.error || act.error) && <p className="mt-1 text-sm text-danger">{((add.error || act.error) as Error).message}</p>}
      {note && <p className="mt-1 text-sm text-amber-800">{note}</p>}
    </div>
  );
}

function AddPicker({ specs, onPick, onClose }: { specs: Spec[]; onPick: (s: Spec) => void; onClose: () => void }) {
  const kinds = [...new Set(specs.map((s) => s.kind))];
  return (
    <Modal title="Add integration" onClose={onClose} wide>
      <div className="max-h-[60vh] space-y-5 overflow-y-auto">
        {kinds.map((k) => (
          <div key={k}>
            <div className="mb-2 text-sm font-semibold text-muted">{KIND_LABEL[k] ?? k}</div>
            <div className="grid gap-2 sm:grid-cols-2">
              {specs.filter((s) => s.kind === k).map((s) => (
                <button key={s.id} onClick={() => onPick(s)} className="rounded-lg border border-line px-3 py-2.5 text-left hover:border-primary-400 hover:bg-primary-50">
                  <div className="font-medium">{s.label}</div>
                  <div className="text-xs text-muted">{s.free}</div>
                </button>
              ))}
            </div>
          </div>
        ))}
      </div>
    </Modal>
  );
}

// ------------------------------------------------------------------ routing
const DEFAULT_FOR: Record<string, (p: ProviderCfg) => string> = {
  embed: (p) => p.settings.embed_model ?? "",
  tts: (p) => p.provider === "openai_tts" ? (p.settings.voice ?? "alloy") : (p.settings.default_model ?? ""),
};

function Routing({ providers, catalog, statuses }: { providers: ProviderCfg[]; catalog: Catalog; statuses: Status[] }) {
  const qc = useQueryClient();
  const { can } = useAuth();
  const canManage = can("integration.manage");
  const q = useQuery({ queryKey: ["int-routes"], queryFn: () => api<{ routes: Record<string, Step[]> }>("/integrations/routes") });
  const [draft, setDraft] = useState<Record<string, Step[]> | null>(null);
  const routes = draft ?? q.data?.routes ?? {};
  const save = useMutation({
    mutationFn: () => api("/integrations/routes", { method: "PUT", json: { routes } }),
    onSuccess: () => { setDraft(null); qc.invalidateQueries({ queryKey: ["int-routes"] }); qc.invalidateQueries({ queryKey: ["int-providers"] }); },
  });
  const refreshAll = useMutation({
    mutationFn: () => api("/integrations/models/refresh", { method: "POST" }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["int-providers"] }); qc.invalidateQueries({ queryKey: ["int-status"] }); },
  });
  const reset = useMutation({
    mutationFn: (s: Step) => api("/integrations/model-status/reset", { method: "POST", json: s }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["int-status"] }),
  });
  const claude = useMutation({
    mutationFn: () => api<{ models: Record<string, string>; switched_off: string[] }>("/integrations/routes/claude-everywhere", { method: "POST" }),
    onSuccess: () => { setDraft(null); qc.invalidateQueries({ queryKey: ["int-routes"] }); qc.invalidateQueries({ queryKey: ["int-providers"] }); },
  });
  const update = (task: string, steps: Step[]) => setDraft({ ...routes, [task]: steps });
  const status = (s: Step) => statuses.find((x) => x.provider_id === s.provider_id && x.model === s.model);
  const listOf = (p?: ProviderCfg): ModelList | undefined => p ? { models: p.settings.models ?? [], types: p.settings.model_types ?? {}, source: p.settings.models_source } : undefined;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <p className="max-w-3xl text-sm text-muted">
          For each task, list the models to try in order. When a model fails, runs out of credits or hits a rate or daily limit,
          the next one is used straight away, and the limited model rests until its limit resets. Model lists come from each
          provider and refresh every 6 hours.
        </p>
        {canManage && (
          <Button onClick={() => { if (confirm("Use Claude (your Anthropic key) for every text task? The other text models are switched off (not removed). Claude is billed through your Anthropic account.")) claude.mutate(); }} disabled={claude.isPending}>
            {claude.isPending ? "Switching…" : "Use Claude for every task"}
          </Button>
        )}
        {canManage && (
          <Button variant="secondary" onClick={() => refreshAll.mutate()} disabled={refreshAll.isPending}>
            <RefreshCw size={14} className={refreshAll.isPending ? "animate-spin" : ""} /> {refreshAll.isPending ? "Refreshing…" : "Refresh model lists"}
          </Button>
        )}
      </div>
      {save.error && <Alert>{(save.error as Error).message}</Alert>}
      {refreshAll.error && <Alert>{(refreshAll.error as Error).message}</Alert>}
      {claude.error && <Alert>{(claude.error as Error).message}</Alert>}
      {claude.data && <Alert tone="info">Every text task now uses Claude ({[...new Set(Object.values(claude.data.models))].join(", ")}).
        {claude.data.switched_off.length ? ` Switched off: ${claude.data.switched_off.join(", ")}.` : ""} Embeddings have no Claude model, so duplicate checks use text matching.</Alert>}
      {Object.entries(catalog.route_tasks).map(([task, rt]) => {
        const steps = routes[task] ?? [];
        const pool = providers.filter((p) => p.kind === rt.kind && p.enabled);
        const want = rt.model_type === "voice" ? ["voice"] : [rt.model_type];
        return (
          <Card key={task}>
            <div className="mb-2 flex items-baseline justify-between gap-2">
              <span className="font-semibold">{rt.label}</span>
              <span className="text-xs text-muted">{KIND_LABEL[rt.kind]}</span>
            </div>
            {!pool.length ? (
              <p className="text-sm text-muted">Add a {KIND_LABEL[rt.kind].toLowerCase()} integration first.{rt.kind === "tts" ? " Free Edge voices are used until then." : ""}</p>
            ) : (
              <>
                {steps.length === 0 && (
                  <p className="text-sm text-muted">
                    {rt.kind === "llm" ? "Uses each text model's default, cloud models first." : rt.kind === "tts" ? "Uses your voice integrations in the order added, then free Edge voices." : "Uses your integrations in the order added."}
                  </p>
                )}
                <ol className="space-y-2">
                  {steps.map((s, i) => {
                    const p = providers.find((x) => x.id === s.provider_id);
                    return (
                      <li key={i} className="flex flex-wrap items-start gap-2">
                        <span className="mt-2.5 w-6 text-sm text-muted">{i + 1}.</span>
                        <Select className="w-56" value={s.provider_id} disabled={!canManage} onChange={(e) => {
                          const np = providers.find((x) => x.id === e.target.value);
                          const n = [...steps]; n[i] = { provider_id: e.target.value, model: np ? (DEFAULT_FOR[task]?.(np) ?? np.settings.default_model ?? "") : "" }; update(task, n);
                        }}>
                          {pool.map((x) => <option key={x.id} value={x.id}>{x.name}</option>)}
                        </Select>
                        <ModelPicker className="w-72" value={s.model} list={listOf(p)} want={want} sourceLabel={p?.name}
                          onChange={(v) => { const n = [...steps]; n[i] = { ...s, model: v }; update(task, n); }} />
                        {canManage && (
                          <div className="ml-auto flex">
                            <Button variant="ghost" aria-label="Move up" disabled={i === 0} onClick={() => { const n = [...steps]; [n[i - 1], n[i]] = [n[i], n[i - 1]]; update(task, n); }}><ArrowUp size={14} /></Button>
                            <Button variant="ghost" aria-label="Move down" disabled={i === steps.length - 1} onClick={() => { const n = [...steps]; [n[i + 1], n[i]] = [n[i], n[i + 1]]; update(task, n); }}><ArrowDown size={14} /></Button>
                            <Button variant="ghost" aria-label="Remove" onClick={() => update(task, steps.filter((_, j) => j !== i))}><Trash2 size={14} /></Button>
                          </div>
                        )}
                        {status(s) && status(s)!.state !== "ok" && (
                          <div className="basis-full pl-8"><StatusBadge s={status(s)} onReset={canManage ? () => reset.mutate(s) : undefined} /></div>
                        )}
                      </li>
                    );
                  })}
                </ol>
                {canManage && (
                  <button className="mt-2 text-sm text-primary-700 hover:underline" onClick={() => {
                    const used = new Set(steps.map((x) => x.provider_id));
                    const p = pool.find((x) => !used.has(x.id)) ?? pool[0];
                    update(task, [...steps, { provider_id: p.id, model: DEFAULT_FOR[task]?.(p) ?? p.settings.default_model ?? "" }]);
                  }}>{steps.length ? "Add a fallback model" : "Set the order"}</button>
                )}
              </>
            )}
          </Card>
        );
      })}
      {draft && canManage && (
        <div className="sticky bottom-4 flex justify-end gap-2">
          <Button variant="secondary" onClick={() => setDraft(null)}>Discard</Button>
          <Button onClick={() => save.mutate()} disabled={save.isPending}>Save routing</Button>
        </div>
      )}
    </div>
  );
}

// ------------------------------------------------------------------ usage
function Usage() {
  const [prompt, setPrompt] = useState("Write a two-line LinkedIn hook about AI-powered HR software.");
  const run = useMutation({ mutationFn: () => api<{ text: string; provider: string; model: string }>("/integrations/playground", { method: "POST", json: { task: "write", prompt } }) });
  return (
    <div className="space-y-6">
      <p className="text-sm text-muted">Also in the sidebar as <Link to="/settings/ai-usage" className="text-primary-700 underline">AI usage and costs</Link>.</p>
      <UsageReport />
      <Card>
        <h3 className="font-semibold">Try the writing model</h3>
        <p className="text-sm text-muted">Runs the 'Write social posts' route with its fallbacks and shows which model answered.</p>
        <div className="mt-3 space-y-3">
          <Textarea rows={3} value={prompt} onChange={(e) => setPrompt(e.target.value)} />
          <Button onClick={() => run.mutate()} disabled={run.isPending}>{run.isPending ? "Writing…" : "Run"}</Button>
          {run.error && <Alert>{(run.error as Error).message}</Alert>}
          {run.data && <div className="rounded-lg bg-primary-50 p-3 text-sm"><div className="mb-1 text-xs text-muted">{run.data.provider} · {run.data.model}</div><p className="whitespace-pre-wrap">{run.data.text}</p></div>}
        </div>
      </Card>
    </div>
  );
}

export default function Integrations() {
  const { can } = useAuth();
  const catalog = useCatalog();
  const providers = useQuery({ queryKey: ["int-providers"], queryFn: () => api<ProviderCfg[]>("/integrations/providers") });
  const statusQ = useStatuses();
  const statuses = statusQ.data?.statuses ?? [];
  const [tab, setTab] = useState("ai");
  const [picking, setPicking] = useState(false);
  const [adding, setAdding] = useState<Spec | null>(null);
  const specs = useMemo(() => Object.fromEntries((catalog.data?.providers ?? []).map((s) => [s.id, s])), [catalog.data]);
  const group = GROUPS.find((g) => g.id === tab);
  const visible = (providers.data ?? []).filter((p) => group?.kinds.includes(p.kind));
  const canManage = can("integration.manage");
  const attention = statuses.filter((s) => ["auth", "billing", "unavailable"].includes(s.state)).length;

  return (
    <div>
      <PageHeader
        title="Integrations"
        description="Connect AI models, media services, developer apps and notification channels. Keys are encrypted on this machine."
        action={canManage && group && <Button onClick={() => setPicking(true)}><Plus size={16} /> Add integration</Button>}
      />
      <Tabs value={tab} onChange={setTab} items={[
        ...GROUPS.map((g) => ({ id: g.id, label: g.label, count: (providers.data ?? []).filter((p) => g.kinds.includes(p.kind)).length })),
        { id: "routing", label: "Task routing" }, { id: "usage", label: "Usage" },
      ]} />
      {providers.error && <Alert>{(providers.error as Error).message}</Alert>}
      {attention > 0 && tab !== "usage" && (
        <div className="mb-4"><Alert tone="warn">{attention === 1 ? "One AI model needs" : `${attention} AI models need`} attention (credits, key or a removed model). Their tasks are using the next model in Task routing until it's fixed.</Alert></div>
      )}
      {group && (
        <>
          <p className="mb-4 max-w-3xl text-sm text-muted">{group.blurb}</p>
          {visible.length ? (<>
            <ul className="divide-y divide-line rounded-xl border border-line bg-surface px-5">
              {visible.map((p) => <ProviderRow key={p.id} cfg={p} spec={specs[p.provider]} canManage={canManage} statuses={statuses} />)}
            </ul>
            <ListFooter rows={visible} noun={["integration", "integrations"]} groups={[
              { label: "State", of: (p) => (p.enabled ? "on" : "off"), tones: { off: "warn" } },
              { label: "Service", of: (p) => specs[p.provider]?.label ?? p.provider },
            ]} />
          </>) : (
            <EmptyState
              title="Nothing connected here yet"
              body={tab === "ai" ? "Start with Ollama on this laptop (free) or a free Gemini, Groq or Mistral key." : undefined}
              action={canManage && <Button onClick={() => setPicking(true)}><Plus size={16} /> Add integration</Button>}
            />
          )}
        </>
      )}
      {tab === "routing" && catalog.data && <Routing providers={providers.data ?? []} catalog={catalog.data} statuses={statuses} />}
      {tab === "usage" && <Usage />}
      {picking && group && catalog.data && (
        <AddPicker specs={catalog.data.providers.filter((s) => group.kinds.includes(s.kind) && s.offered !== false)} onClose={() => setPicking(false)} onPick={(s) => { setPicking(false); setAdding(s); }} />
      )}
      {adding && <ProviderForm spec={adding} onClose={() => setAdding(null)} />}
    </div>
  );
}


// ------------------------------------------------------------------ email presets
const SMTP_PRESETS = [
  { id: "godaddy", label: "GoDaddy Professional Email", host: "smtpout.secureserver.net", port: "465", security: "ssl",
    note: "Username and send-from are your full address (info@hrpai.in); the password is that mailbox's password." },
  { id: "godaddy365", label: "Microsoft 365 from GoDaddy", host: "smtp.office365.com", port: "587", security: "starttls",
    note: "First turn on SMTP authentication for this mailbox in GoDaddy's Email & Office Dashboard." },
  { id: "google", label: "Google Workspace / Gmail", host: "smtp.gmail.com", port: "587", security: "starttls",
    note: "Use an app password (Google account → Security → App passwords), not your normal password." },
  { id: "zoho", label: "Zoho Mail (India)", host: "smtp.zoho.in", port: "465", security: "ssl", note: "Use an app-specific password if two-factor sign-in is on." },
  { id: "outlook", label: "Outlook.com / Hotmail", host: "smtp-mail.outlook.com", port: "587", security: "starttls", note: "" },
];

// Reading LinkedIn's message alerts (Email inbox integration).
const IMAP_PRESETS = [
  { id: "google", label: "Gmail / Google Workspace", host: "imap.gmail.com", port: "993", security: "ssl",
    note: "Turn on 2-step verification and use an app password (Google account → Security → App passwords). IMAP is on by default." },
  { id: "godaddy", label: "GoDaddy Professional Email", host: "imap.secureserver.net", port: "993", security: "ssl",
    note: "Username is your full address; the password is that mailbox's password." },
  { id: "zoho", label: "Zoho Mail (India)", host: "imap.zoho.in", port: "993", security: "ssl",
    note: "Turn on IMAP access in Zoho Mail settings, and use an app-specific password if two-factor sign-in is on." },
  { id: "outlook", label: "Outlook.com / Microsoft 365", host: "outlook.office365.com", port: "993", security: "ssl",
    note: "Microsoft has switched off password sign-in for IMAP on most mailboxes; if the test is refused, forward LinkedIn's emails to a Gmail or Zoho address and use that." },
];

function SmtpPresets({ onPick, presets = SMTP_PRESETS }: {
  onPick: (p: { host: string; port: string; security: string }) => void;
  presets?: { id: string; label: string; host: string; port: string; security: string; note: string }[];
}) {
  const [id, setId] = useState("");
  const p = presets.find((x) => x.id === id);
  return (
    <div className="rounded-lg border border-line bg-primary-50/40 p-3">
      <Field label="Quick setup: which email provider?">
        <Select value={id} onChange={(e) => { setId(e.target.value); const x = presets.find((y) => y.id === e.target.value); if (x) onPick(x); }}>
          <option value="">Choose to fill in the server settings…</option>
          {presets.map((x) => <option key={x.id} value={x.id}>{x.label}</option>)}
        </Select>
      </Field>
      {p?.note && <p className="mt-2 text-sm text-muted">{p.note}</p>}
    </div>
  );
}
