import { useEffect, useMemo, useState, type FormEvent, type ReactNode } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, BookOpen, CheckCircle2, ExternalLink, MapPin, Plus, RefreshCw, Settings2, Trash2 } from "lucide-react";
import { api } from "../api/client";
import { useAuth } from "../auth/AuthContext";
import {
  Alert, Badge, Button, Card, EmptyState, Field, Input, Modal, PageHeader, Select, Spinner, StatusBadge, Toggle, formatDate,
} from "../components/ui";
import { Markdown } from "./social/Markdown";
import { needsReconnect, ReconnectButton } from "../components/ReconnectButton";
import { ListFooter } from "../components/ListFooter";

export type SocialAccount = {
  id: string; platform: string; platform_label: string; name: string; handle: string | null; avatar_url: string | null;
  profile_url: string | null; status: string; status_message: string | null; token_expires_at: string | null;
  auto_renews?: boolean;
  settings: Record<string, any>; last_checked_at: string | null; created_at: string;
  /** Set when the platform is switched off for the studio (TikTok in India): the account still works. */
  platform_note?: string | null;
};
type Connector = {
  id: string; label: string; method: "oauth" | "app_password" | "token" | "bot_token" | "webhook" | "manual"; platforms: string[]; blurb: string;
  app_provider: string | null; app_label: string | null; app_configured: boolean; redirect_uri: string | null;
  needs_public_media: boolean; guide: string; options: { name: string; label: string; default: boolean }[];
};
type PlatformsInfo = {
  connectors: Connector[]; media_host_configured: boolean; media_guide: string; intro: string; redirect_base: string;
};
type Location = { name: string; account_name: string | null; title: string | null; address: string; connected: boolean };
type Board = { id: string; name: string; privacy: string | null };

const KEY = ["social-accounts"];
const TIKTOK_PRIVACY: Record<string, string> = {
  PUBLIC_TO_EVERYONE: "Everyone", MUTUAL_FOLLOW_FRIENDS: "Friends", FOLLOWER_OF_CREATOR: "Followers", SELF_ONLY: "Only me",
};
const SOON_MS = 7 * 24 * 3600 * 1000;
const FORM_PLATFORMS: Record<string, string> = { bluesky: "bluesky", mastodon: "mastodon", telegram: "telegram", discord: "discord" };

function useAccounts() {
  return useQuery({ queryKey: KEY, queryFn: () => api<SocialAccount[]>("/social/accounts?all=true") });
}

function CopyField({ value }: { value: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <div className="flex items-center gap-2 rounded-lg border border-line bg-canvas px-2.5 py-1.5">
      <code className="min-w-0 flex-1 truncate font-mono text-xs" title={value}>{value}</code>
      <button
        type="button"
        className="shrink-0 text-xs font-medium text-primary-700 hover:underline"
        onClick={() => { navigator.clipboard?.writeText(value); setCopied(true); setTimeout(() => setCopied(false), 1500); }}
      >
        {copied ? "Copied" : "Copy"}
      </button>
    </div>
  );
}

function Avatar({ acc }: { acc: SocialAccount }) {
  const [broken, setBroken] = useState(false);
  if (acc.avatar_url && !broken) {
    return <img src={acc.avatar_url} alt="" onError={() => setBroken(true)} className="h-10 w-10 shrink-0 rounded-full border border-line object-cover" />;
  }
  const initials = acc.name.replace(/[^\p{L}\p{N}\s]/gu, " ").split(/\s+/).filter(Boolean).map((w) => w[0]).join("").slice(0, 2).toUpperCase();
  return <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-full bg-primary-50 text-sm font-semibold text-primary-700">{initials || "?"}</div>;
}

function Guide({ text, label = "Setup guide" }: { text: string; label?: string }) {
  if (!text) return null;
  return (
    <details className="group mt-3 rounded-lg border border-line">
      <summary className="flex cursor-pointer list-none items-center gap-2 px-3 py-2 text-sm font-medium text-primary-700 hover:bg-primary-50/60">
        <BookOpen size={15} /> {label}
        <span className="ml-auto text-xs text-muted group-open:hidden">Show</span>
        <span className="ml-auto hidden text-xs text-muted group-open:inline">Hide</span>
      </summary>
      <div className="max-h-[28rem] overflow-y-auto border-t border-line px-4 py-3"><Markdown text={text} skipFirstHeading /></div>
    </details>
  );
}

// ------------------------------------------------------------------ account settings
function SettingsModal({ acc, onClose }: { acc: SocialAccount; onClose: () => void }) {
  const qc = useQueryClient();
  const [name, setName] = useState(acc.name);
  const [settings, setSettings] = useState<Record<string, any>>({ ...acc.settings });
  const boards = useQuery({
    queryKey: ["pinterest-boards", acc.id],
    queryFn: () => api<{ boards: Board[] }>(`/social/accounts/${acc.id}/boards`),
    enabled: acc.platform === "pinterest",
    retry: false,
  });
  const save = useMutation({
    mutationFn: () => api(`/social/accounts/${acc.id}`, { method: "PATCH", json: { name, settings } }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: KEY }); onClose(); },
  });
  const set = (k: string, v: unknown) => setSettings({ ...settings, [k]: v });
  return (
    <Modal title={`Settings for ${acc.name}`} onClose={onClose}>
      <form className="space-y-4" onSubmit={(e: FormEvent) => { e.preventDefault(); save.mutate(); }}>
        {save.error && <Alert>{(save.error as Error).message}</Alert>}
        <Field label="Display name" hint="Only used inside this app."><Input required value={name} onChange={(e) => setName(e.target.value)} /></Field>
        {acc.status !== "manual" && (
          <Field label="Monthly post limit" hint={acc.platform === "x" ? "Caps paid X API posts. When reached, the schedule stops planning posts and publishing stops until next month. 0 = no limit." : "Optional. 0 = no limit."}>
            <Input type="number" min={0} max={1000} className="w-32" value={settings.monthly_post_limit ?? 0}
              onChange={(e) => set("monthly_post_limit", Number(e.target.value || 0))} />
          </Field>
        )}
        {acc.platform === "pinterest" && (
          <>
            <Field label="Default board" hint="New pins go to this board.">
              {boards.isLoading ? <Spinner label="Loading boards…" /> : (
                <Select value={settings.board_id ?? ""} onChange={(e) => {
                  const b = boards.data?.boards.find((x) => x.id === e.target.value);
                  setSettings({ ...settings, board_id: e.target.value || null, board_name: b?.name ?? null });
                }}>
                  <option value="">Choose a board</option>
                  {boards.data?.boards.map((b) => <option key={b.id} value={b.id}>{b.name}{b.privacy === "SECRET" ? " (secret)" : ""}</option>)}
                </Select>
              )}
            </Field>
            {boards.error && <Alert>{(boards.error as Error).message}</Alert>}
            <Toggle checked={!!settings.sandbox} onChange={(v) => set("sandbox", v)} label="Use the sandbox API (only if Pinterest says your Trial app must)" />
          </>
        )}
        {acc.platform === "youtube" && (
          <Field label="Visibility of new Shorts" hint="Uploads from unverified Google projects may stay private until Google audits the project.">
            <Select value={settings.privacy ?? "public"} onChange={(e) => set("privacy", e.target.value)}>
              <option value="public">Public</option>
              <option value="unlisted">Unlisted</option>
              <option value="private">Private</option>
            </Select>
          </Field>
        )}
        {acc.platform === "gbp" && (
          <Field label="Post language" hint="Language code for Business Profile posts, for example en or hi.">
            <Input value={settings.language ?? "en"} onChange={(e) => set("language", e.target.value)} maxLength={10} />
          </Field>
        )}
        {acc.platform === "x" && (
          <>
            <Toggle checked={!!settings.allow_links} onChange={(v) => set("allow_links", v)}
              label="Allow links in posts (X charges about 13× more for a post with a link; when off, links become “Link in bio”)" />
            <Toggle checked={!!settings.long_posts} onChange={(v) => set("long_posts", v)}
              label="Post long text as one post (only for X Premium accounts; otherwise long text becomes a thread)" />
            <Toggle checked={!!settings.collect_metrics} onChange={(v) => set("collect_metrics", v)}
              label="Collect post numbers (views, likes). Only if your X plan includes reading posts: it uses credits." />
          </>
        )}
        {acc.platform === "tiktok" && (
          <>
            <Toggle checked={!!settings.audited} onChange={(v) => set("audited", v)}
              label="My TikTok app passed TikTok's audit (until then, posts are visible only to you)" />
            <Field label="Who can see new posts" hint={settings.audited ? "TikTok decides which choices this account has; the app checks before each post." : "Unaudited apps can only post as Only me."}>
              <Select value={settings.audited ? (settings.privacy_level ?? "") : "SELF_ONLY"} disabled={!settings.audited}
                onChange={(e) => set("privacy_level", e.target.value || null)}>
                <option value="" disabled>Choose who can see posts</option>
                {Object.entries(TIKTOK_PRIVACY)
                  .filter(([k]) => !(settings.privacy_options?.length) || settings.privacy_options.includes(k))
                  .map(([k, label]) => <option key={k} value={k}>{label}</option>)}
              </Select>
            </Field>
            <Field label="How videos reach TikTok" hint="Sending a link needs your media address verified under URL properties in the TikTok developer portal.">
              <Select value={settings.video_source ?? "upload"} onChange={(e) => set("video_source", e.target.value)}>
                <option value="upload">Upload the file (works without extra setup)</option>
                <option value="url">Send a public link</option>
              </Select>
            </Field>
            <Toggle checked={!!settings.disable_comment} onChange={(v) => set("disable_comment", v)} label="Turn off comments" />
            <Toggle checked={!!settings.disable_duet} onChange={(v) => set("disable_duet", v)} label="Turn off Duet" />
            <Toggle checked={!!settings.disable_stitch} onChange={(v) => set("disable_stitch", v)} label="Turn off Stitch" />
            <Toggle checked={!!settings.is_aigc} onChange={(v) => set("is_aigc", v)} label="Label videos as AI-generated" />
            <p className="text-xs text-muted">By posting to TikTok you agree to TikTok's Music Usage Confirmation.</p>
          </>
        )}
        {acc.platform === "reddit" && (
          <>
            <Field label="Where posts go" hint="A subreddit name without r/ (for example HRTech), or u_yourname for your own profile. Read the subreddit's rules on self-promotion first.">
              <Input value={settings.subreddit ?? ""} onChange={(e) => set("subreddit", e.target.value || null)}
                placeholder={settings.username ? `u_${settings.username}` : "HRTech"} maxLength={40} />
            </Field>
            <div className="grid gap-4 sm:grid-cols-2">
              <Field label="Flair ID (optional)" hint="Only if the subreddit requires a flair. Moderators can tell you the ID.">
                <Input value={settings.flair_id ?? ""} onChange={(e) => set("flair_id", e.target.value || null)} maxLength={64} />
              </Field>
              <Field label="Flair text (optional)">
                <Input value={settings.flair_text ?? ""} onChange={(e) => set("flair_text", e.target.value || null)} maxLength={64} />
              </Field>
            </div>
          </>
        )}
        {acc.platform === "discord" && (
          <Field label="Largest file the server accepts (MB)" hint="25 MB on most servers. Boosted servers allow more.">
            <Input type="number" min={1} max={500} className="w-32" value={settings.max_file_mb ?? 25}
              onChange={(e) => set("max_file_mb", Number(e.target.value || 25))} />
          </Field>
        )}
        {acc.platform === "mastodon" && (
          <Field label="Post visibility">
            <Select value={settings.visibility ?? "public"} onChange={(e) => set("visibility", e.target.value)}>
              <option value="public">Public</option>
              <option value="unlisted">Unlisted</option>
              <option value="private">Followers only</option>
            </Select>
          </Field>
        )}
        <div className="flex justify-end gap-2">
          <Button type="button" variant="ghost" onClick={onClose}>Cancel</Button>
          <Button type="submit" disabled={save.isPending}>Save settings</Button>
        </div>
      </form>
    </Modal>
  );
}

function RemoveModal({ acc, onClose }: { acc: SocialAccount; onClose: () => void }) {
  const qc = useQueryClient();
  const remove = useMutation({
    mutationFn: () => api(`/social/accounts/${acc.id}`, { method: "DELETE" }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: KEY }); onClose(); },
  });
  return (
    <Modal title={`Remove ${acc.name}?`} onClose={onClose}>
      <div className="space-y-3 text-sm">
        <p>The app deletes its stored access and stops its posting schedules. Posts already made stay in the app and on the platform.</p>
        {acc.platform === "google" && <Alert tone="warn">Business Profile, YouTube, Analytics and Search Console stop working until you connect Google again.</Alert>}
        <p className="text-muted">To fully revoke access, also remove this app in the platform's own settings.</p>
        {remove.error && <Alert>{(remove.error as Error).message}</Alert>}
        <div className="flex justify-end gap-2 pt-1">
          <Button variant="ghost" onClick={onClose}>Cancel</Button>
          <Button variant="danger" onClick={() => remove.mutate()} disabled={remove.isPending}>Remove account</Button>
        </div>
      </div>
    </Modal>
  );
}

function AccountRow({ acc, canManage, autoForm }: { acc: SocialAccount; canManage: boolean; autoForm?: boolean }) {
  const qc = useQueryClient();
  const [editing, setEditing] = useState(false);
  const [removing, setRemoving] = useState(false);
  // Bluesky / Mastodon / Telegram / Discord reconnect by entering their password, token or webhook again
  const [form, setForm] = useState<string | null>(autoForm ? (FORM_PLATFORMS[acc.platform] ?? null) : null);
  const check = useMutation({
    mutationFn: () => api<SocialAccount>(`/social/accounts/${acc.id}/refresh`, { method: "POST" }),
    onSettled: () => qc.invalidateQueries({ queryKey: KEY }),
  });
  const expires = acc.token_expires_at ? new Date(acc.token_expires_at).getTime() : null;
  const soon = expires !== null && !acc.auto_renews && expires - Date.now() < SOON_MS;
  const hasSettings = acc.platform !== "x" && acc.platform !== "manual" && acc.platform !== "whatsapp";
  const reconnect = acc.status !== "manual" && needsReconnect(acc.status, acc.token_expires_at, SOON_MS, acc.auto_renews);
  return (
    <li id={`account-${acc.id}`} className="flex flex-wrap items-start gap-3 py-4">
      <Avatar acc={acc} />
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-center gap-2">
          <span className="font-semibold">{acc.name}</span>
          <StatusBadge status={acc.status} />
          {acc.profile_url && (
            <a href={acc.profile_url} target="_blank" rel="noreferrer" className="text-muted hover:text-primary-700" aria-label={`Open ${acc.name} profile`}>
              <ExternalLink size={14} />
            </a>
          )}
        </div>
        <div className="mt-0.5 text-sm text-muted">
          {acc.handle && <>{acc.handle} · </>}{acc.platform_label}
          {acc.platform === "pinterest" && (acc.settings.board_name ? <> · Board: {acc.settings.board_name}</> : <> · <span className="text-danger">No board chosen</span></>)}
          {acc.platform === "youtube" && <> · New Shorts: {acc.settings.privacy ?? "public"}</>}
          {acc.platform === "reddit" && <> · Posts to {acc.settings.subreddit?.startsWith("u_") ? "your profile" : `r/${acc.settings.subreddit ?? "?"}`}</>}
          {acc.platform === "tiktok" && <> · New posts: {acc.settings.audited ? (TIKTOK_PRIVACY[acc.settings.privacy_level] ?? "choose in settings") : "Only me"}</>}
        </div>
        {acc.platform_note && <p className="mt-1 text-sm text-amber-800">{acc.platform_note}</p>}
        {acc.status_message && (
          <p className={`mt-1 text-sm ${acc.status === "expired" || acc.status === "error" ? "text-danger" : "text-muted"}`}>{acc.status_message}</p>
        )}
        <p className="mt-1 text-xs text-muted">
          {expires !== null && (acc.auto_renews
            ? <span>Access renews automatically · </span>
            : <span className={soon ? "font-medium text-danger" : ""}>Access until {formatDate(acc.token_expires_at)}{soon ? " (reconnect soon)" : ""} · </span>)}
          {acc.status === "manual" ? "Publish by hand" : acc.last_checked_at ? `Checked ${formatDate(acc.last_checked_at)}` : `Connected ${formatDate(acc.created_at)}`}
        </p>
        {check.error && <p className="mt-1 text-sm text-danger">{(check.error as Error).message}</p>}
      </div>
      {canManage && (
        <div className="flex flex-wrap items-start gap-1">
          {/* always offered: signing in again also picks up permissions added since (comments, counts …) */}
          {acc.status !== "manual" && <ReconnectButton accountId={acc.id} name={acc.name} onForm={setForm}
            variant={!reconnect ? "ghost" : acc.status === "connected" ? "secondary" : "primary"} />}
          {acc.status !== "manual" && (
            <Button variant="secondary" onClick={() => check.mutate()} disabled={check.isPending} title="Refresh access and check the account works">
              <RefreshCw size={14} className={check.isPending ? "animate-spin" : ""} /> {check.isPending ? "Checking…" : "Check now"}
            </Button>
          )}
          {hasSettings && <Button variant="ghost" onClick={() => setEditing(true)} aria-label={`Settings for ${acc.name}`}><Settings2 size={15} /></Button>}
          <Button variant="ghost" onClick={() => setRemoving(true)} aria-label={`Remove ${acc.name}`}><Trash2 size={15} /></Button>
        </div>
      )}
      {editing && <SettingsModal acc={acc} onClose={() => setEditing(false)} />}
      {removing && <RemoveModal acc={acc} onClose={() => setRemoving(false)} />}
      {form === "bluesky" && <BlueskyModal onClose={() => setForm(null)} />}
      {form === "mastodon" && <MastodonModal onClose={() => setForm(null)} />}
      {form === "telegram" && <TelegramModal onClose={() => setForm(null)} />}
      {form === "discord" && <DiscordModal onClose={() => setForm(null)} />}
    </li>
  );
}

// ------------------------------------------------------------------ Google
function LocationsModal({ onClose }: { onClose: () => void }) {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["gbp-locations"], queryFn: () => api<{ locations: Location[] }>("/social/google/locations"), retry: false });
  const [picked, setPicked] = useState<Set<string>>(new Set());
  const save = useMutation({
    mutationFn: () => api("/social/google/locations", { method: "POST", json: [...picked] }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: KEY }); onClose(); },
  });
  const toggle = (n: string) => { const s = new Set(picked); if (s.has(n)) s.delete(n); else s.add(n); setPicked(s); };
  return (
    <Modal title="Choose Business Profile locations" onClose={onClose} wide>
      <div className="space-y-4">
        {q.isLoading && <Spinner label="Loading your locations…" />}
        {q.error && <Alert>{(q.error as Error).message}</Alert>}
        {q.data && !q.data.locations.length && (
          <p className="text-sm text-muted">No locations found. Check that this Google account manages a Business Profile and that Google approved your Business Profile API access.</p>
        )}
        <ul className="max-h-[50vh] divide-y divide-line overflow-y-auto">
          {q.data?.locations.map((l) => (
            <li key={l.name} className="flex items-start gap-3 py-2.5">
              <input type="checkbox" className="mt-1 h-4 w-4 accent-primary-600" id={l.name} disabled={l.connected}
                checked={l.connected || picked.has(l.name)} onChange={() => toggle(l.name)} />
              <label htmlFor={l.name} className="min-w-0 flex-1 text-sm">
                <span className="font-medium">{l.title ?? l.name}</span>{l.connected && <span className="ml-2"><Badge tone="brand">Added</Badge></span>}
                <span className="block text-muted">{[l.address, l.account_name].filter(Boolean).join(" · ")}</span>
              </label>
            </li>
          ))}
        </ul>
        {save.error && <Alert>{(save.error as Error).message}</Alert>}
        <div className="flex justify-end gap-2">
          <Button variant="ghost" onClick={onClose}>Cancel</Button>
          <Button onClick={() => save.mutate()} disabled={!picked.size || save.isPending}>Add {picked.size || ""} {picked.size === 1 ? "location" : "locations"}</Button>
        </div>
      </div>
    </Modal>
  );
}

function GoogleConnection({ holder, canManage }: { holder: SocialAccount; canManage: boolean }) {
  const [locations, setLocations] = useState(false);
  return (
    <Card className="mb-6">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h3 className="font-semibold">Google connection</h3>
          <p className="text-sm text-muted">
            Signed in as {holder.handle ?? holder.name}. Used for Business Profile posts, YouTube Shorts, Google Analytics and Search Console.
          </p>
        </div>
        {canManage && <Button variant="secondary" onClick={() => setLocations(true)}><MapPin size={15} /> Choose Business Profile locations</Button>}
      </div>
      <ul className="mt-2 divide-y divide-line"><AccountRow acc={holder} canManage={canManage} /></ul>
      {locations && <LocationsModal onClose={() => setLocations(false)} />}
    </Card>
  );
}

// ------------------------------------------------------------------ connect forms
function BlueskyModal({ onClose }: { onClose: () => void }) {
  const qc = useQueryClient();
  const [handle, setHandle] = useState("");
  const [password, setPassword] = useState("");
  const [service, setService] = useState("");
  const add = useMutation({
    mutationFn: () => api("/social/accounts/bluesky", { method: "POST", json: { handle, app_password: password, service: service || null } }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: KEY }); onClose(); },
  });
  return (
    <Modal title="Add a Bluesky account" onClose={onClose}>
      <form className="space-y-4" onSubmit={(e: FormEvent) => { e.preventDefault(); add.mutate(); }}>
        {add.error && <Alert>{(add.error as Error).message}</Alert>}
        <Field label="Handle"><Input required value={handle} onChange={(e) => setHandle(e.target.value)} placeholder="hrpai.bsky.social" /></Field>
        <Field label="App password" hint="Create one in Bluesky under Settings → Privacy and security → App passwords, with “Allow access to your direct messages” ticked so the Inbox can read and answer messages. Don't use your main password.">
          <Input required type="password" autoComplete="off" value={password} onChange={(e) => setPassword(e.target.value)} placeholder="xxxx-xxxx-xxxx-xxxx" />
        </Field>
        <Field label="Server (optional)" hint="Only if your account isn't hosted on bsky.social.">
          <Input value={service} onChange={(e) => setService(e.target.value)} placeholder="https://bsky.social" />
        </Field>
        <div className="flex justify-end gap-2">
          <Button type="button" variant="ghost" onClick={onClose}>Cancel</Button>
          <Button type="submit" disabled={add.isPending}>{add.isPending ? "Signing in…" : "Add account"}</Button>
        </div>
      </form>
    </Modal>
  );
}

function MastodonModal({ onClose }: { onClose: () => void }) {
  const qc = useQueryClient();
  const [instance, setInstance] = useState("");
  const [token, setToken] = useState("");
  const add = useMutation({
    mutationFn: () => api("/social/accounts/mastodon", { method: "POST", json: { instance_url: instance, access_token: token } }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: KEY }); onClose(); },
  });
  return (
    <Modal title="Add a Mastodon account" onClose={onClose}>
      <form className="space-y-4" onSubmit={(e: FormEvent) => { e.preventDefault(); add.mutate(); }}>
        {add.error && <Alert>{(add.error as Error).message}</Alert>}
        <Field label="Server address"><Input required value={instance} onChange={(e) => setInstance(e.target.value)} placeholder="https://mastodon.social" /></Field>
        <Field label="Access token" hint="Preferences → Development → New application, with read:accounts, read:statuses, write:statuses and write:media.">
          <Input required type="password" autoComplete="off" value={token} onChange={(e) => setToken(e.target.value)} />
        </Field>
        <div className="flex justify-end gap-2">
          <Button type="button" variant="ghost" onClick={onClose}>Cancel</Button>
          <Button type="submit" disabled={add.isPending}>{add.isPending ? "Checking…" : "Add account"}</Button>
        </div>
      </form>
    </Modal>
  );
}

function Steps({ items }: { items: ReactNode[] }) {
  return (
    <ol className="list-decimal space-y-1 rounded-lg border border-line bg-canvas py-3 pl-8 pr-3 text-sm [overflow-wrap:anywhere]">
      {items.map((it, i) => <li key={i}>{it}</li>)}
    </ol>
  );
}

function TelegramModal({ onClose }: { onClose: () => void }) {
  const qc = useQueryClient();
  const [token, setToken] = useState("");
  const [channel, setChannel] = useState("");
  const add = useMutation({
    mutationFn: () => api("/social/accounts/telegram", { method: "POST", json: { bot_token: token, channel } }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: KEY }); onClose(); },
  });
  return (
    <Modal title="Add a Telegram channel" onClose={onClose} wide>
      <form className="space-y-4" onSubmit={(e: FormEvent) => { e.preventDefault(); add.mutate(); }}>
        <p className="text-sm text-muted">The app posts through a free Telegram bot that you make once and add to your channel as an admin.</p>
        <Steps items={[
          <>In Telegram, open <a className="font-medium text-primary-700 underline" href="https://t.me/BotFather" target="_blank" rel="noreferrer">@BotFather</a>, send <code>/newbot</code>, and choose a name and a username ending in “bot”.</>,
          <>BotFather replies with the bot token. Copy it (keep it secret).</>,
          <>Open your channel → Edit → Administrators → Add admin, pick your bot and keep <span className="font-medium">Post messages</span> switched on.</>,
          <>Paste the token and your channel below. Public channel: its @username or t.me link. Private channel: its id starting with -100.</>,
        ]} />
        {add.error && <Alert>{(add.error as Error).message}</Alert>}
        <Field label="Bot token"><Input required type="password" autoComplete="off" value={token} onChange={(e) => setToken(e.target.value)} placeholder="123456789:AA…" /></Field>
        <Field label="Channel"><Input required value={channel} onChange={(e) => setChannel(e.target.value)} placeholder="@hrpai_updates" /></Field>
        <p className="text-xs text-muted">The token is stored encrypted on this machine and never shown again.</p>
        <div className="flex justify-end gap-2">
          <Button type="button" variant="ghost" onClick={onClose}>Cancel</Button>
          <Button type="submit" disabled={add.isPending}>{add.isPending ? "Checking…" : "Add channel"}</Button>
        </div>
      </form>
    </Modal>
  );
}

function DiscordModal({ onClose }: { onClose: () => void }) {
  const qc = useQueryClient();
  const [url, setUrl] = useState("");
  const [name, setName] = useState("");
  const add = useMutation({
    mutationFn: () => api("/social/accounts/discord", { method: "POST", json: { webhook_url: url, name: name || null } }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: KEY }); onClose(); },
  });
  return (
    <Modal title="Add a Discord channel" onClose={onClose} wide>
      <form className="space-y-4" onSubmit={(e: FormEvent) => { e.preventDefault(); add.mutate(); }}>
        <p className="text-sm text-muted">The app posts with a channel webhook. You need the Manage Webhooks permission on the server.</p>
        <Steps items={[
          <>In Discord, hover the channel and press the gear (Edit channel).</>,
          <>Open <span className="font-medium">Integrations → Webhooks → New webhook</span>. Give it the name and picture posts should show (for example “HRP AI”).</>,
          <>Press <span className="font-medium">Copy webhook URL</span> and paste it below.</>,
        ]} />
        {add.error && <Alert>{(add.error as Error).message}</Alert>}
        <Field label="Webhook URL"><Input required type="password" autoComplete="off" value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://discord.com/api/webhooks/…" /></Field>
        <Field label="Name in this app (optional)" hint="For example “HRP AI · #announcements”."><Input value={name} onChange={(e) => setName(e.target.value)} maxLength={200} /></Field>
        <p className="text-xs text-muted">Anyone with the webhook URL can post in the channel, so it's stored encrypted and never shown again.</p>
        <div className="flex justify-end gap-2">
          <Button type="button" variant="ghost" onClick={onClose}>Cancel</Button>
          <Button type="submit" disabled={add.isPending}>{add.isPending ? "Checking…" : "Add channel"}</Button>
        </div>
      </form>
    </Modal>
  );
}

function ManualModal({ onClose, initial = "manual" }: { onClose: () => void; initial?: string }) {
  const qc = useQueryClient();
  const [platform, setPlatform] = useState(initial);
  const [name, setName] = useState("");
  const [handle, setHandle] = useState("");
  const [profileUrl, setProfileUrl] = useState("");
  const add = useMutation({
    mutationFn: () => api("/social/accounts/manual", { method: "POST", json: { platform, name, handle: handle || null, profile_url: profileUrl || null } }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: KEY }); onClose(); },
  });
  return (
    <Modal title="Add a manual account" onClose={onClose}>
      <form className="space-y-4" onSubmit={(e: FormEvent) => { e.preventDefault(); add.mutate(); }}>
        {add.error && <Alert>{(add.error as Error).message}</Alert>}
        <p className="text-sm text-muted">Posts for this account are prepared as usual and wait in Manual publish, ready to copy and post by hand.</p>
        <Field label="Platform">
          <Select value={platform} onChange={(e) => setPlatform(e.target.value)}>
            <option value="manual">Other</option>
            <option value="whatsapp">WhatsApp channel</option>
            <option value="x">X (Twitter), without the X API</option>
          </Select>
        </Field>
        {platform === "whatsapp" && (
          <p className="text-sm text-muted">WhatsApp has no API for posting to Channels. The app writes short WhatsApp-ready updates; when one is due, press Open WhatsApp on the post, attach the media and send it in your channel.</p>
        )}
        <Field label="Name"><Input required value={name} onChange={(e) => setName(e.target.value)} placeholder={platform === "x" ? "HRP AI on X" : platform === "whatsapp" ? "HRP AI WhatsApp channel" : "HRP AI on Quora"} /></Field>
        <div className="grid gap-4 sm:grid-cols-2">
          <Field label="Handle (optional)"><Input value={handle} onChange={(e) => setHandle(e.target.value)} placeholder="@hrpai" /></Field>
          <Field label={platform === "whatsapp" ? "Channel link (optional)" : "Profile link (optional)"}><Input type="url" value={profileUrl} onChange={(e) => setProfileUrl(e.target.value)} placeholder={platform === "whatsapp" ? "https://whatsapp.com/channel/…" : "https://"} /></Field>
        </div>
        <div className="flex justify-end gap-2">
          <Button type="button" variant="ghost" onClick={onClose}>Cancel</Button>
          <Button type="submit" disabled={add.isPending}>Add account</Button>
        </div>
      </form>
    </Modal>
  );
}

const APP_FIELDS: Record<string, { id: string; secret: string; idLabel: string; secretLabel: string; where: string;
  extra?: { name: string; label: string; hint?: string } }> = {
  meta_app: { id: "client_id", secret: "client_secret", idLabel: "App ID", secretLabel: "App secret",
    where: "developers.facebook.com → My Apps → your app → App settings → Basic" },
  linkedin_app: { id: "client_id", secret: "client_secret", idLabel: "Client ID", secretLabel: "Client secret",
    where: "linkedin.com/developers/apps → your app → Auth" },
  pinterest_app: { id: "client_id", secret: "client_secret", idLabel: "App ID", secretLabel: "App secret key",
    where: "developers.pinterest.com/apps → your app" },
  x_app: { id: "client_id", secret: "client_secret", idLabel: "OAuth 2.0 Client ID", secretLabel: "OAuth 2.0 Client secret",
    where: "developer.x.com → Projects & Apps → your app → Keys and tokens → OAuth 2.0 Client ID and Client Secret" },
  reddit_app: { id: "client_id", secret: "client_secret", idLabel: "Client ID", secretLabel: "Secret",
    where: "reddit.com/prefs/apps → your web app (the client ID is the code under the app's name)",
    extra: { name: "developer_username", label: "Your Reddit username", hint: "Reddit asks apps to say who runs them (sent in the User-Agent)." } },
  google_app: { id: "client_id", secret: "client_secret", idLabel: "Client ID", secretLabel: "Client secret",
    where: "console.cloud.google.com → APIs & Services → Credentials → OAuth 2.0 Client IDs (type: Web application)" },
};

function AppSetupModal({ c, onClose }: { c: Connector; onClose: () => void }) {
  const qc = useQueryClient();
  const f = APP_FIELDS[c.app_provider ?? ""] ?? APP_FIELDS.meta_app;
  const [clientId, setClientId] = useState("");
  const [secret, setSecret] = useState("");
  const [pagesId, setPagesId] = useState("");
  const [pagesSecret, setPagesSecret] = useState("");
  const [extra, setExtra] = useState("");
  const isLinkedIn = c.app_provider === "linkedin_app";
  const save = useMutation({
    mutationFn: async () => {
      const existing = (await api<{ id: string; provider: string }[]>("/integrations/providers"))
        .find((p) => p.provider === c.app_provider);
      const secrets: Record<string, string> = {};
      if (clientId.trim()) secrets[f.id] = clientId.trim();
      if (secret.trim()) secrets[f.secret] = secret.trim();
      if (pagesId.trim()) secrets.pages_client_id = pagesId.trim();
      if (pagesSecret.trim()) secrets.pages_client_secret = pagesSecret.trim();
      if (f.extra && extra.trim()) secrets[f.extra.name] = extra.trim().replace(/^\/?u\//, "");
      if (existing) return api(`/integrations/providers/${existing.id}`, { method: "PATCH", json: { secrets, enabled: true } });
      return api("/integrations/providers", { method: "POST", json: { provider: c.app_provider, secrets } });
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["social-platforms"] });
      qc.invalidateQueries({ queryKey: ["int-providers"] });
      onClose();
    },
  });
  return (
    <Modal title={`Set up your ${c.app_label ?? "developer app"}`} onClose={onClose} wide>
      <form className="space-y-4" onSubmit={(e: FormEvent) => { e.preventDefault(); save.mutate(); }}>
        <p className="text-sm text-muted">
          Signing in to {c.label} goes through a free developer app that you create once. Follow the setup guide on the card, then paste
          the app's credentials here. You'll find them at: {f.where}.
        </p>
        {c.redirect_uri && (
          <div>
            <div className="mb-1 text-sm font-medium">Redirect URI to add to the app</div>
            <CopyField value={c.redirect_uri} />
          </div>
        )}
        {save.error && <Alert>{(save.error as Error).message}</Alert>}
        <div className="grid gap-4 sm:grid-cols-2">
          <Field label={f.idLabel}><Input required autoComplete="off" value={clientId} onChange={(e) => setClientId(e.target.value)} /></Field>
          <Field label={f.secretLabel}><Input required type="password" autoComplete="off" value={secret} onChange={(e) => setSecret(e.target.value)} /></Field>
        </div>
        {f.extra && (
          <Field label={f.extra.label} hint={f.extra.hint}><Input autoComplete="off" value={extra} onChange={(e) => setExtra(e.target.value)} /></Field>
        )}
        {isLinkedIn && (
          <div className="rounded-lg border border-line p-4">
            <div className="font-medium">Company pages app (optional)</div>
            <p className="mt-1 text-sm text-muted">
              LinkedIn only allows the Community Management API on an app that has no other products. To post on your company page,
              create a second LinkedIn app with only that product, add the same redirect URI, request access, and paste its credentials
              here. Then switch on "Include company pages" before connecting.
            </p>
            <div className="mt-3 grid gap-4 sm:grid-cols-2">
              <Field label="Client ID"><Input autoComplete="off" value={pagesId} onChange={(e) => setPagesId(e.target.value)} /></Field>
              <Field label="Client secret"><Input type="password" autoComplete="off" value={pagesSecret} onChange={(e) => setPagesSecret(e.target.value)} /></Field>
            </div>
          </div>
        )}
        <p className="text-xs text-muted">Stored encrypted on this machine. You can change it later in Integrations → Social apps and Google.</p>
        <div className="flex justify-end gap-2">
          <Button type="button" variant="ghost" onClick={onClose}>Cancel</Button>
          <Button type="submit" disabled={save.isPending}>{save.isPending ? "Saving…" : "Save and continue"}</Button>
        </div>
      </form>
    </Modal>
  );
}

// Platforms a connected card can still add, and the connect option that turns each one on.
const ADDABLE: Record<string, { option: string; label: string }> = {
  instagram: { option: "include_instagram", label: "Add Instagram" },
  linkedin_org: { option: "company_pages", label: "Add a LinkedIn company page" },
};

function ConnectedCard({ c, connected, onAddAnother, onAdd, onReconnect }: {
  c: Connector; connected: SocialAccount[]; onAddAnother?: () => void; onAdd?: (option: string) => void;
  onReconnect?: (a: SocialAccount, form: string) => void;
}) {
  const have = new Set(connected.map((a) => a.platform));
  const addable = c.platforms.filter((p) => !have.has(p) && ADDABLE[p] && c.options.some((o) => o.name === ADDABLE[p].option));
  const broken = connected.filter((a) => a.status === "expired" || a.status === "error");
  const ok = broken.length === 0;
  return (
    <Card className={`flex flex-col ${ok ? "border-emerald-200 bg-emerald-50/40" : "border-danger/30 bg-danger-tint/40"}`}>
      <div className="flex items-start justify-between gap-2">
        <h3 className="font-semibold">{c.label}</h3>
        {ok ? (
          <span className="inline-flex items-center gap-1 rounded-full bg-emerald-100 px-2.5 py-0.5 text-xs font-semibold text-emerald-800">
            <CheckCircle2 size={13} /> Connected
          </span>
        ) : (
          <span className="inline-flex items-center gap-1 rounded-full bg-red-100 px-2.5 py-0.5 text-xs font-semibold text-danger">
            <AlertTriangle size={13} /> Needs reconnecting
          </span>
        )}
      </div>
      <p className={`mt-2 text-sm ${ok ? "text-emerald-900" : "text-danger"}`}>
        {ok ? "Successfully connected and verified." : `${broken.length === 1 ? "One account has" : `${broken.length} accounts have`} lost access. Posts to ${broken.length === 1 ? "it" : "them"} can't go out until you reconnect.`}
      </p>
      <ul className="mt-3 space-y-1.5 text-sm">
        {connected.map((a) => {
          const bad = a.status === "expired" || a.status === "error";
          return (
            <li key={a.id} className="flex flex-wrap items-center gap-2">
              {bad ? <AlertTriangle size={14} className="shrink-0 text-danger" /> : <CheckCircle2 size={14} className="shrink-0 text-emerald-600" />}
              <span className="truncate font-medium">{a.platform === "google" ? (a.handle ?? a.name) : a.name}</span>
              <span className="shrink-0 text-muted">· {a.platform === "google" ? "Google sign-in" : a.platform_label}</span>
              {bad && onReconnect && (
                <span className="ml-auto"><ReconnectButton accountId={a.id} name={a.name} compact onForm={(f) => onReconnect(a, f)} /></span>
              )}
            </li>
          );
        })}
      </ul>
      {!ok && c.redirect_uri && (
        <div className="mt-3">
          <div className="mb-1 text-xs text-muted">
            If the sign-in page says the redirect URI doesn't match, add this to the developer app's authorized
            redirect URLs{c.id === "linkedin" ? " (both LinkedIn apps, if you use a separate one for company pages)" : ""}:
          </div>
          <CopyField value={c.redirect_uri} />
        </div>
      )}
      {onAdd && addable.length > 0 && (
        <div className="mt-4 flex flex-wrap gap-2">
          {addable.map((p) => (
            <Button key={p} variant="secondary" onClick={() => onAdd(ADDABLE[p].option)}>
              <Plus size={15} /> {ADDABLE[p].label}
            </Button>
          ))}
        </div>
      )}
      {onAdd && c.options.some((o) => o.name === "enable_replies") && (
        <button type="button" onClick={() => onAdd("enable_replies")}
          className="mt-3 self-start text-sm font-medium text-primary-700 hover:underline">
          Allow replying to comments from the Inbox
        </button>
      )}
      {onAdd && c.options.some((o) => o.name === "enable_messages") && (
        <button type="button" onClick={() => onAdd("enable_messages")}
          className="mt-1 self-start text-sm font-medium text-primary-700 hover:underline"
          title="Needs pages_messaging (and instagram_manage_messages) approved for your Meta app in App Review">
          Allow reading and answering direct messages in the Inbox
        </button>
      )}
      {onAddAnother && (
        <div className="mt-auto pt-4">
          <button type="button" onClick={onAddAnother} className="text-xs text-muted hover:text-primary-700 hover:underline">
            Connect a different account
          </button>
        </div>
      )}
    </Card>
  );
}

function ConnectCard({ c, canManage, mediaReady, mediaGuide, connected }: {
  c: Connector; canManage: boolean; mediaReady: boolean; mediaGuide: string; connected: SocialAccount[];
}) {
  const [showConnect, setShowConnect] = useState(false);
  const [preset, setPreset] = useState<Record<string, boolean>>({});
  const [form, setForm] = useState<string | null>(null);
  if (c.method !== "manual" && connected.length > 0 && !showConnect) {
    return <>
      {form === "bluesky" && <BlueskyModal onClose={() => setForm(null)} />}
      {form === "mastodon" && <MastodonModal onClose={() => setForm(null)} />}
      {form === "telegram" && <TelegramModal onClose={() => setForm(null)} />}
      {form === "discord" && <DiscordModal onClose={() => setForm(null)} />}
      <ConnectedCard c={c} connected={connected}
      onReconnect={canManage ? (_a, f) => setForm(f) : undefined}
      onAddAnother={canManage ? () => { setPreset({}); setShowConnect(true); } : undefined}
      onAdd={canManage ? (option) => {
        // Reconnecting replaces the granted permissions, so keep what's already connected (e.g. Instagram).
        const keep: Record<string, boolean> = connected.some((a) => a.platform === "instagram") ? { include_instagram: true } : {};
        setPreset({ ...keep, [option]: true }); setShowConnect(true);
      } : undefined} />
    </>;
  }
  return <ConnectForm key={JSON.stringify(preset)} c={c} canManage={canManage} mediaReady={mediaReady} mediaGuide={mediaGuide}
    preset={preset} onBack={showConnect ? () => setShowConnect(false) : undefined} />;
}

function ConnectForm({ c, canManage, mediaReady, mediaGuide, onBack, preset = {} }: {
  c: Connector; canManage: boolean; mediaReady: boolean; mediaGuide: string; onBack?: () => void; preset?: Record<string, boolean>;
}) {
  const [opts, setOpts] = useState<Record<string, boolean>>({ ...Object.fromEntries(c.options.map((o) => [o.name, o.default])), ...preset });
  const [form, setForm] = useState(false);
  const [setup, setSetup] = useState(false);
  const start = useMutation({
    mutationFn: () => api<{ authorize_url: string }>(`/social/connect/${c.id}`, { method: "POST", json: opts }),
    onSuccess: (d) => { window.location.href = d.authorize_url; },
  });
  const needsApp = c.method === "oauth" && !c.app_configured;
  const action = () => {
    if (needsApp) setSetup(true);
    else if (c.method === "oauth") start.mutate();
    else setForm(true);
  };
  const buttonLabel = needsApp ? "Set up app" : c.method === "oauth" ? (c.id === "google" ? "Connect Google" : `Connect ${c.label}`) : c.method === "manual" ? (c.id === "whatsapp" ? "Add WhatsApp channel" : "Add manual account") : `Add ${c.label}`;
  return (
    <Card className="flex flex-col">
      <div className="flex items-start justify-between gap-2">
        <h3 className="font-semibold">{c.label}</h3>
        {(c.id === "manual" || c.id === "whatsapp") && <Badge>Publish by hand</Badge>}
        {onBack && <button type="button" onClick={onBack} className="text-xs text-muted hover:text-primary-700 hover:underline">Cancel</button>}
      </div>
      <p className="mt-1 text-sm text-muted">{c.blurb}</p>
      {c.method === "oauth" && c.options.length > 0 && canManage && (
        <div className="mt-3 space-y-2">
          {c.options.map((o) => (
            <Toggle key={o.name} checked={!!opts[o.name]} onChange={(v) => setOpts({ ...opts, [o.name]: v })} label={o.label} />
          ))}
        </div>
      )}
      {c.redirect_uri && (
        <div className="mt-3">
          <div className="mb-1 text-xs text-muted">Redirect URI to register in the developer app</div>
          <CopyField value={c.redirect_uri} />
        </div>
      )}
      {c.method === "oauth" && !c.app_configured && (
        <p className="mt-3 text-sm text-amber-800">
          Connecting needs your {c.app_label ?? "developer app"} first. Press <span className="font-medium">Set up app</span> and paste its ID and secret (see the setup guide below).
        </p>
      )}
      {c.needs_public_media && !mediaReady && (
        <p className="mt-2 text-sm text-amber-800">
          Instagram, Threads, Business Profile and Reddit image posts fetch media from a public link. Set up Cloudinary or a public URL in{" "}
          <Link to="/settings/integrations" className="font-medium underline">Integrations</Link> before publishing.
        </p>
      )}
      {start.error && <div className="mt-3"><Alert>{(start.error as Error).message}</Alert></div>}
      <div className="mt-auto pt-4">
        {canManage && (
          <Button onClick={action} disabled={start.isPending} variant={c.method === "manual" || needsApp ? "secondary" : "primary"}>
            <Plus size={15} /> {start.isPending ? "Opening sign-in…" : buttonLabel}
          </Button>
        )}
        <Guide text={c.guide} />
        {c.needs_public_media && <Guide text={mediaGuide} label="Public media hosting guide" />}
      </div>
      {setup && <AppSetupModal c={c} onClose={() => setSetup(false)} />}
      {form && c.id === "bluesky" && <BlueskyModal onClose={() => setForm(false)} />}
      {form && c.id === "mastodon" && <MastodonModal onClose={() => setForm(false)} />}
      {form && c.id === "telegram" && <TelegramModal onClose={() => setForm(false)} />}
      {form && c.id === "discord" && <DiscordModal onClose={() => setForm(false)} />}
      {form && c.id === "manual" && <ManualModal onClose={() => setForm(false)} />}
      {form && c.id === "whatsapp" && <ManualModal initial="whatsapp" onClose={() => setForm(false)} />}
    </Card>
  );
}

// ------------------------------------------------------------------ page
export default function SocialAccounts() {
  const { can } = useAuth();
  const canManage = can("integration.manage");
  const accounts = useAccounts();
  const info = useQuery({ queryKey: ["social-platforms"], queryFn: () => api<PlatformsInfo>("/social/platforms") });
  const [params, setParams] = useSearchParams();
  const [banner, setBanner] = useState<{ tone: "info" | "danger" | "warn"; text: string } | null>(null);
  const qc = useQueryClient();

  // ?reconnect=<account id> (from the Inbox or the dashboard): open that account's reconnect form
  const [reconnectId] = useState(() => params.get("reconnect"));
  useEffect(() => {
    if (!reconnectId || !accounts.data) return;
    document.getElementById(`account-${reconnectId}`)?.scrollIntoView({ block: "center", behavior: "smooth" });
    setParams((p) => { p.delete("reconnect"); return p; }, { replace: true });
  }, [reconnectId, accounts.data, setParams]);

  useEffect(() => {
    const connected = params.get("connected");
    const error = params.get("error");
    if (!connected && !error) return;
    const warning = params.get("warning");
    if (error) setBanner({ tone: "danger", text: error });
    else if (warning) { setBanner({ tone: "warn", text: warning }); qc.invalidateQueries({ queryKey: KEY }); }
    else {
      const n = Number(params.get("count") ?? "0");
      const label = { meta: "Facebook and Instagram", threads: "Threads", linkedin: "LinkedIn", pinterest: "Pinterest", google: "Google", x: "X", reddit: "Reddit" }[connected!] ?? connected;
      setBanner({
        tone: "info",
        text: connected === "google"
          ? `Google connected${n ? ` with ${n} YouTube channel${n === 1 ? "" : "s"}` : ""}. Choose your Business Profile locations below.`
          : `${label} connected: ${n} account${n === 1 ? "" : "s"} added or updated. Remove any you don't want to post to.`,
      });
      qc.invalidateQueries({ queryKey: KEY });
    }
    setParams({}, { replace: true });
  }, [params, setParams, qc]);

  const all = accounts.data ?? [];
  const holder = all.find((a) => a.platform === "google");
  const visible = all.filter((a) => a.platform !== "google");
  const groups = useMemo(() => {
    const g = new Map<string, SocialAccount[]>();
    for (const a of visible) g.set(a.platform_label, [...(g.get(a.platform_label) ?? []), a]);
    return [...g.entries()];
  }, [visible]);
  const issues = visible.filter((a) => a.status === "expired" || a.status === "error").length;

  return (
    <div>
      <PageHeader
        title="Social accounts"
        description="Connect the pages and profiles the app posts to. Access is stored encrypted and checked every 6 hours."
      />
      {banner && (
        <div className="mb-4 flex items-start gap-2">
          <div className="flex-1"><Alert tone={banner.tone}>{banner.text}</Alert></div>
          <Button variant="ghost" onClick={() => setBanner(null)}>Dismiss</Button>
        </div>
      )}
      {accounts.error && <Alert>{(accounts.error as Error).message}</Alert>}
      {issues > 0 && (
        <div className="mb-4"><Alert tone="warn">{issues === 1 ? "One account needs" : `${issues} accounts need`} reconnecting. Posts for {issues === 1 ? "it" : "them"} can't be published until then.</Alert></div>
      )}

      <section className="mb-10">
        <h2 className="mb-3 text-lg font-semibold">Connected accounts</h2>
        {holder && <GoogleConnection holder={holder} canManage={canManage} />}
        {accounts.isLoading && <Spinner label="Loading accounts…" />}
        {accounts.data && !visible.length && (
          <EmptyState title="No accounts yet" body="Connect a platform below. Each platform's setup guide explains the developer app it needs." />
        )}
        <div className="space-y-4">
          {groups.map(([label, list]) => (
            <Card key={label} className="py-1">
              <div className="flex items-center justify-between pt-3 text-sm font-semibold text-muted">
                <span>{label}</span><span className="text-xs font-normal">{list.length}</span>
              </div>
              <ul className="divide-y divide-line">{list.map((a) => <AccountRow key={a.id} acc={a} canManage={canManage} autoForm={a.id === reconnectId} />)}</ul>
            </Card>
          ))}
        </div>
        {visible.length > 0 && <ListFooter rows={visible} noun={["account", "accounts"]} groups={[
          { label: "Status", of: (a) => a.status, tones: { active: "good", expired: "danger", error: "danger" } },
          { label: "Platform", of: (a) => a.platform_label ?? a.platform },
        ]} />}
      </section>

      <section>
        <h2 className="mb-1 text-lg font-semibold">Connect an account</h2>
        <p className="mb-4 max-w-3xl text-sm text-muted">
          Platforms with sign-in need a free developer app of your own. Create it using the setup guide, add the redirect URI shown on the card to it, press Set up app to paste its ID and secret, then connect. Platforms that are already connected show only their status.
        </p>
        {info.isLoading && <Spinner label="Loading platforms…" />}
        {info.error && <Alert>{(info.error as Error).message}</Alert>}
        {info.data && (
          <>
            <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
              {info.data.connectors.map((c) => (
                <ConnectCard key={c.id} c={c} canManage={canManage} mediaReady={info.data.media_host_configured} mediaGuide={info.data.media_guide}
                  connected={all.filter((a) => ["connected", "expired", "error"].includes(a.status) && (c.platforms.includes(a.platform) || (c.id === "google" && a.platform === "google")))} />
              ))}
            </div>
            <Card className="mt-6">
              <h3 className="font-semibold">How connections work</h3>
              <Guide text={info.data.intro} label="Overview" />
            </Card>
          </>
        )}
      </section>
    </div>
  );
}
