import { useMutation, useQuery } from "@tanstack/react-query";
import { Download } from "lucide-react";
import { api, apiBlob } from "../api/client";
import { Alert, Button, Card, PageHeader, Spinner } from "../components/ui";

type Notice = { notice: string; grievance: { name: string; email: string; phone: string }; company: string };

/** The organization's privacy notice and grievance contact, and each person's own data (DPDP section 11). */
export default function PrivacyNotice() {
  const q = useQuery({ queryKey: ["privacy-notice"], queryFn: () => api<Notice>("/privacy/notice") });
  const mine = useMutation({
    mutationFn: () => apiBlob("/privacy/my-data"),
    onSuccess: (blob) => {
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url; a.download = "my-data.json"; a.click();
      URL.revokeObjectURL(url);
    },
  });
  const g = q.data?.grievance;
  return (
    <div className="mx-auto max-w-3xl">
      <PageHeader title="Privacy" description="How your personal data is handled here, and a copy of what the studio holds about you." />
      {q.error && <Alert>{(q.error as Error).message}</Alert>}
      {!q.data ? <Spinner /> : (
        <div className="space-y-5">
          <Card>
            <h2 className="mb-2 font-semibold">Privacy notice: {q.data.company}</h2>
            <p className="whitespace-pre-wrap text-sm leading-relaxed">{q.data.notice}</p>
            <div className="mt-4 rounded-lg bg-slate-50 p-3 text-sm">
              <b>Grievance officer:</b>{" "}
              {g && (g.name || g.email) ? <>{g.name}{g.email && <> · <a className="text-primary-700 hover:underline" href={`mailto:${g.email}`}>{g.email}</a></>}{g.phone && <> · {g.phone}</>}</>
                : "not set yet (an administrator adds this in Settings → Privacy)."}
            </div>
          </Card>
          <Card>
            <h2 className="mb-1 font-semibold">Your data</h2>
            <p className="mb-3 text-sm text-muted">Download everything the studio holds about you: your profile, organizations, sign-in sessions, notification settings and your activity.</p>
            {mine.error && <div className="mb-2"><Alert>{(mine.error as Error).message}</Alert></div>}
            <Button variant="secondary" onClick={() => mine.mutate()} disabled={mine.isPending}><Download size={15} /> {mine.isPending ? "Preparing…" : "Download my data"}</Button>
            <p className="mt-3 text-xs text-muted">To correct or erase your data, ask your administrator or the grievance officer.</p>
          </Card>
        </div>
      )}
    </div>
  );
}
