import { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api, onStudioCopy } from "../api/client";
import { Alert } from "./ui";

type CopyStatus = { copy: "laptop" | "cloud"; read_only: boolean; made_at?: string | null };

const when = (iso: string) =>
  new Intl.DateTimeFormat("en-IN", { dateStyle: "medium", timeStyle: "short" }).format(new Date(iso));

/** Shown while the studio's laptop is off: the pages come from the cloud's read-only copy of the last daily sync. */
export default function CopyBanner() {
  const [copy, setCopy] = useState("");
  useEffect(() => onStudioCopy(setCopy), []);
  const q = useQuery({
    queryKey: ["studio-copy"],
    queryFn: () => api<CopyStatus>("/system/copy"),
    enabled: copy === "cloud",
    staleTime: 300_000,
  });
  if (copy !== "cloud") return null;
  const made = q.data?.made_at;
  return (
    <div className="mb-4">
      <Alert tone="warn">
        <span className="font-semibold">The studio's laptop is off.</span> You're seeing the read-only copy
        {made ? ` from ${when(made)}` : " from the last daily sync"}. Changes, new videos and posting wait until the
        laptop is back on.
      </Alert>
    </div>
  );
}
