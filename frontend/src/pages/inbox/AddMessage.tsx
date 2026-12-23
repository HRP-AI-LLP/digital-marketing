import { useState, type FormEvent } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { api } from "../../api/client";
import { Alert, Button, Field, Input, Modal, Select, Textarea } from "../../components/ui";
import type { AccountStatus, Detail } from "./shared";

/** LinkedIn doesn't let apps read messages: paste one here, get suggested replies, answer on LinkedIn. */
export default function AddMessage({ accounts, onClose, onAdded }: {
  accounts: AccountStatus[]; onClose: () => void; onAdded: (id: string, warning: string | null) => void;
}) {
  const qc = useQueryClient();
  const linkedin = accounts.filter((a) => a.platform === "linkedin_person" || a.platform === "linkedin_org");
  const [f, setF] = useState({
    platform: linkedin.find((a) => a.platform === "linkedin_person") || !linkedin.length ? "linkedin_person" : "linkedin_org",
    account_id: "", author_name: "", headline: "", text: "", conversation_url: "", sent_at: "",
  });
  const set = (k: keyof typeof f) => (e: { target: { value: string } }) => setF({ ...f, [k]: e.target.value });
  const choices = linkedin.filter((a) => a.platform === f.platform);
  const add = useMutation({
    mutationFn: () => api<Detail & { created: boolean; warning: string | null }>("/inbox/messages", {
      method: "POST",
      json: {
        platform: f.platform, author_name: f.author_name, text: f.text, headline: f.headline || null,
        conversation_url: f.conversation_url || null, account_id: f.account_id || null,
        sent_at: f.sent_at ? new Date(f.sent_at).toISOString() : null,
      },
    }),
    onSuccess: (d) => {
      qc.invalidateQueries({ queryKey: ["inbox-items"] });
      qc.invalidateQueries({ queryKey: ["inbox-summary"] });
      qc.setQueryData(["inbox-item", d.item.id], d);
      onAdded(d.item.id, d.created ? d.warning : "That message is already in the inbox.");
    },
  });
  return (
    <Modal title="Add a LinkedIn message" onClose={onClose} wide>
      <form className="space-y-4" onSubmit={(e: FormEvent) => { e.preventDefault(); add.mutate(); }}>
        <p className="text-sm text-muted">
          LinkedIn doesn't let apps read messages, so paste one here. The AI suggests replies using what it knows about
          your products and offerings; you send the reply on LinkedIn and press <b>Mark as sent</b>.
        </p>
        {add.error && <Alert>{(add.error as Error).message}</Alert>}
        <div className="grid gap-4 sm:grid-cols-2">
          <Field label="Received on">
            <Select value={f.platform} onChange={(e) => setF({ ...f, platform: e.target.value, account_id: "" })}>
              <option value="linkedin_person">LinkedIn profile</option>
              <option value="linkedin_org">LinkedIn company page</option>
            </Select>
          </Field>
          {choices.length > 1 ? (
            <Field label="Account">
              <Select value={f.account_id} onChange={set("account_id")}>
                <option value="">{choices[0].name}</option>
                {choices.slice(1).map((a) => <option key={a.id} value={a.id}>{a.name}</option>)}
              </Select>
            </Field>
          ) : <div />}
          <Field label="From (their name)"><Input required maxLength={200} value={f.author_name} onChange={set("author_name")} placeholder="Arailym Amirtay" /></Field>
          <Field label="Their headline (optional)"><Input maxLength={300} value={f.headline} onChange={set("headline")} placeholder="Business Development Manager at INXY Hosting" /></Field>
        </div>
        <Field label="Message" hint="Paste what they wrote. Add their earlier messages one at a time, oldest first, to keep the conversation together.">
          <Textarea required rows={6} maxLength={8000} value={f.text} onChange={set("text")} />
        </Field>
        <div className="grid gap-4 sm:grid-cols-2">
          <Field label="Link to the conversation (optional)" hint="Copy it from the address bar on LinkedIn.">
            <Input type="url" maxLength={2000} value={f.conversation_url} onChange={set("conversation_url")} placeholder="https://www.linkedin.com/messaging/thread/…" />
          </Field>
          <Field label="Sent at (optional)"><Input type="datetime-local" value={f.sent_at} onChange={set("sent_at")} /></Field>
        </div>
        <div className="flex justify-end gap-2">
          <Button type="button" variant="secondary" onClick={onClose}>Cancel</Button>
          <Button type="submit" disabled={add.isPending || !f.author_name.trim() || !f.text.trim()}>
            {add.isPending ? "Adding and writing suggestions…" : "Add and suggest replies"}
          </Button>
        </div>
      </form>
    </Modal>
  );
}
