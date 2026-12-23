import { Link } from "react-router-dom";
import { useMutation } from "@tanstack/react-query";
import { AlertTriangle, AtSign, CheckCircle2, ExternalLink, Link2Off, PlugZap } from "lucide-react";
import { api } from "../../api/client";
import { useAuth } from "../../auth/AuthContext";
import { Button, Card } from "../../components/ui";
import { ReconnectButton } from "../../components/ReconnectButton";
import { PlatformMark, ago, type Status } from "./shared";

const SETUP: { platform: string; label: string; how: string }[] = [
  { platform: "facebook_page", label: "Facebook page", how: "Connect Facebook and Instagram. Replies need pages_manage_engagement." },
  { platform: "instagram", label: "Instagram", how: "Connect with Instagram ticked. Needs instagram_manage_comments." },
  { platform: "threads", label: "Threads", how: "Connect Threads. Needs threads_read_replies and threads_manage_replies." },
  { platform: "youtube", label: "YouTube", how: "Connect Google. Needs the youtube.force-ssl scope." },
  { platform: "bluesky", label: "Bluesky", how: "Add Bluesky with an app password." },
  { platform: "mastodon", label: "Mastodon", how: "Add Mastodon with a token that has read:notifications and write:statuses." },
];

/** What each connected account can do in the inbox, with permission problems spelled out. */
export default function Channels({ status }: { status: Status }) {
  const { can } = useAuth();
  const synced = status.accounts.filter((a) => a.sync);
  const openOnly = status.accounts.filter((a) => !a.sync && ["linkedin_org", "linkedin_person", "pinterest"].includes(a.platform));
  const missing = SETUP.filter((s) => !status.accounts.some((a) => a.platform === s.platform));
  return (
    <Card className="mb-6 p-0">
      <div className="grid gap-0 md:grid-cols-2">
        <section className="border-b border-line p-5 md:border-b-0 md:border-r">
          <h2 className="mb-3 font-semibold">Accounts in the inbox</h2>
          {synced.length === 0 && <p className="text-sm text-muted">No account that supports comments is connected yet.</p>}
          <ul className="space-y-3">
            {synced.map((a) => {
              const bad = a.ok === false || !!a.missing_permission;
              return (
                <li key={a.id} className="flex gap-3">
                  <PlatformMark platform={a.platform} label={a.platform_label} />
                  <div className="min-w-0 flex-1 text-sm">
                    <div className="flex items-center gap-1.5">
                      <span className="truncate font-medium">{a.name}</span>
                      {bad ? <AlertTriangle size={14} className="shrink-0 text-amber-600" aria-label="Needs attention" />
                        : a.last_synced_at ? <CheckCircle2 size={14} className="shrink-0 text-emerald-600" aria-label="Working" /> : null}
                    </div>
                    <div className="text-xs text-muted">
                      {a.platform_label} · {a.last_synced_at ? `checked ${ago(a.last_synced_at)}`
                        : a.last_attempt_at ? `last tried ${ago(a.last_attempt_at)}` : "not checked yet"}
                      {a.platform === "linkedin_person" ? " · comment and reaction counts" : a.like ? " · replies and likes" : " · replies"}
                      {a.messages?.supported && a.messages.ok ? " · messages" : ""}
                    </div>
                    {a.missing_permission ? (
                      <div className="mt-1.5 rounded-md bg-amber-50 px-2.5 py-2 text-xs text-amber-900">
                        <strong className="font-semibold">Needs {a.missing_permission}.</strong> {a.permission_help}
                        {a.message && <p className="mt-1.5 border-t border-amber-200 pt-1.5"><span className="font-semibold">What LinkedIn answered: </span>{a.message.split(": needs the ")[0]}</p>}
                      </div>
                    ) : a.ok === false && a.message ? (
                      <div className="mt-1.5 rounded-md bg-amber-50 px-2.5 py-2 text-xs text-amber-900">{a.message}</div>
                    ) : null}
                    {bad && a.granted && a.granted.length > 0 && (
                      <p className="mt-1 text-xs text-muted">LinkedIn granted this connection: {a.granted.join(", ")}</p>
                    )}
                    {a.messages?.supported && a.messages.ok === false && (
                      <div className="mt-1.5 rounded-md bg-slate-50 px-2.5 py-2 text-xs text-muted">
                        <span className="font-semibold text-ink">Direct messages are off{a.messages.missing_permission ? `: needs ${a.messages.missing_permission}` : ""}.</span>{" "}
                        {a.messages.message}
                        {can("integration.manage") && (a.platform === "facebook_page" || a.platform === "instagram" || a.platform === "bluesky") && (
                          <div className="mt-1.5">
                            <ReconnectButton accountId={a.id} name={a.name} returnTo="/inbox" compact variant="secondary"
                              enableMessages={a.platform !== "bluesky"} label={a.platform === "bluesky" ? "Use a new app password" : "Turn on messages"} />
                          </div>
                        )}
                      </div>
                    )}
                    {a.messages?.supported && a.messages.ok === true && (
                      <p className="mt-1 text-xs text-muted">Messages: read{a.messages.last_synced_at ? ` ${ago(a.messages.last_synced_at)}` : ""}</p>
                    )}
                    {a.messages && !a.messages.supported && (
                      <p className="mt-1 text-xs text-muted">Messages: {a.messages.note || `${a.platform_label} doesn't let apps like this read direct messages.`}</p>
                    )}
                    {a.platform === "linkedin_person" && a.missing_permission ? (
                      can("integration.manage") ? <ProfileCountsButton accountId={a.id} /> : null
                    ) : (a.reconnect || !!a.missing_permission) && can("integration.manage") && (
                      <div className="mt-1.5"><ReconnectButton accountId={a.id} name={a.name} returnTo="/inbox" compact /></div>
                    )}
                  </div>
                </li>
              );
            })}
          </ul>
          <MailAlerts status={status} />
          {missing.length > 0 && (
            <details className="mt-4 text-sm">
              <summary className="cursor-pointer font-medium text-primary-700">How to add more platforms</summary>
              <ul className="mt-2 space-y-1.5 text-xs text-muted">
                {missing.map((m) => <li key={m.platform}><span className="font-medium text-ink">{m.label}:</span> {m.how}</li>)}
              </ul>
              {can("integration.view") && <Link to="/settings/accounts" className="mt-2 inline-block text-xs font-medium text-primary-700 hover:underline">Go to Social accounts</Link>}
            </details>
          )}
        </section>
        <section className="p-5">
          <h2 className="mb-1 flex items-center gap-2 font-semibold"><Link2Off size={16} className="text-muted" /> Answer on the platform</h2>
          <p className="mb-3 text-xs text-muted">
            LinkedIn profiles and Pinterest don't let apps like this read comments (and LinkedIn has no messaging API), so
            open your recent posts there to reply. Your LinkedIn company page is read in the inbox.
            {openOnly.length === 0 && " Connect LinkedIn or Pinterest to list your posts here."}
          </p>
          {status.open_posts.length === 0 ? (
            <p className="text-sm text-muted">{openOnly.length ? "No posts published there in the last 30 days." : ""}</p>
          ) : (
            <ul className="max-h-56 space-y-1 overflow-y-auto pr-1">
              {status.open_posts.map((p) => (
                <li key={p.post_id}>
                  <a href={p.url} target="_blank" rel="noreferrer" className="group flex items-center gap-2.5 rounded-md px-2 py-1.5 text-sm hover:bg-primary-50">
                    <PlatformMark platform={p.platform} label={p.platform_label} size="xs" />
                    <span className="min-w-0 flex-1 truncate">{p.text || "Untitled post"}</span>
                    <span className="shrink-0 text-xs text-muted">{ago(p.published_at)}</span>
                    <ExternalLink size={13} className="shrink-0 text-muted group-hover:text-primary-700" />
                  </a>
                </li>
              ))}
            </ul>
          )}
        </section>
      </div>
    </Card>
  );
}


// LinkedIn profile: post counts come from the company-pages app; this signs in there (keeping the page's permissions).
function ProfileCountsButton({ accountId }: { accountId: string }) {
  const go = useMutation({
    mutationFn: () => api<{ authorize_url: string }>(`/social/accounts/${accountId}/profile-counts`, { method: "POST", json: { return_to: "/inbox" } }),
    onSuccess: (d) => { window.location.href = d.authorize_url; },
  });
  return (
    <div className="mt-1.5">
      <Button variant="secondary" className="h-8 px-3 text-xs" onClick={() => go.mutate()} disabled={go.isPending}>
        <PlugZap size={13} /> {go.isPending ? "Opening LinkedIn…" : "Turn on post counts"}
      </Button>
      {go.error && <p className="mt-1 text-xs text-danger">{(go.error as Error).message}</p>}
    </div>
  );
}


// LinkedIn messages come in through LinkedIn's own email alerts (Email inbox integrations).
function MailAlerts({ status }: { status: Status }) {
  const { can } = useAuth();
  const boxes = status.mail_alerts ?? [];
  const hasLinkedIn = status.accounts.some((a) => a.platform.startsWith("linkedin"));
  if (!boxes.length && !hasLinkedIn) return null;
  return (
    <div className="mt-5 border-t border-line pt-4 text-sm">
      <h3 className="mb-1 flex items-center gap-1.5 font-semibold"><AtSign size={15} className="text-muted" /> LinkedIn messages by email</h3>
      {boxes.length === 0 ? (
        <p className="text-xs text-muted">
          LinkedIn has no API for messages, but it emails you each one. Connect the mailbox those emails go to and new
          LinkedIn messages come into the Messages tab by themselves (read-only: nothing is marked read or moved).{" "}
          {can("integration.manage") ? <Link to="/settings/integrations" className="font-medium text-primary-700 hover:underline">Add an Email inbox</Link>
            : "Ask an administrator to add an Email inbox in Integrations."}
          {" "}Or paste one with Add a message.
        </p>
      ) : (
        <ul className="space-y-2">
          {boxes.map((b) => (
            <li key={b.id} className="text-xs">
              <div className="flex items-center gap-1.5">
                <span className="font-medium text-ink">{b.name}</span>
                {b.ok === false ? <AlertTriangle size={13} className="text-amber-600" aria-label="Needs attention" />
                  : b.ok ? <CheckCircle2 size={13} className="text-emerald-600" aria-label="Working" /> : null}
              </div>
              <div className="text-muted">
                {b.address}{b.folder !== "INBOX" ? ` · ${b.folder}` : ""} · {b.last_run_at ? `checked ${ago(b.last_run_at)}` : "not checked yet"}
                {b.ok && b.added ? ` · ${b.added} new` : ""}
              </div>
              {b.ok === false && b.message && <div className="mt-1 rounded-md bg-amber-50 px-2.5 py-2 text-amber-900">{b.message}</div>}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
