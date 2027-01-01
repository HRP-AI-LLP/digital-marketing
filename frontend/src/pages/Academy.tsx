// Academy: free IT courses (C, Python, ML, networking …) for people outside IT, made lesson by lesson, by hand.
// A course gets an AI-written outline (modules → lessons). "Make lesson" writes that lesson's Shorts, full lesson
// videos and carousels in English and Hindi as drafts; you review and publish them from Posts.
import { useMemo, useState } from "react";
import { Link, Route, Routes, useNavigate, useParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, BookOpen, GraduationCap, Pencil, Plus, RefreshCw, Sparkles, Trash2, Wand2 } from "lucide-react";
import { api } from "../api/client";
import { useAuth } from "../auth/AuthContext";
import { Alert, Badge, Button, Card, EmptyState, Field, Input, Modal, PageHeader, Select, Spinner, StatusBadge, Textarea } from "../components/ui";
import { ListFooter, STATUS_TONES } from "../components/ListFooter";

type CatalogItem = { id: string; title: string; topic: string };
type Account = { id: string; platform: string; name: string; status: string; formats: string[] };
type Catalog = {
  groups: { name: string; items: CatalogItem[] }[];
  languages: { id: string; name: string; voice: string }[];
  formats: { id: string; label: string; youtube_only: boolean }[];
  levels: string[];
  accounts: Account[];
};
type Lesson = { n: number; module_no: number; module: string; title: string; summary: string; kind?: string; module_end?: boolean;
  made_at: string | null; posts: Record<string, number> };
type Story = { name: string; business: string; characters: string[]; data: string };
type Challenge = { month: string; title: string; task: string; post_ids: string[]; solution_post_ids: string[] };
type Course = {
  id: string; title: string; catalog_id: string | null; topic: string; audience: string; level: string; status: string;
  languages: string[]; formats: Record<string, boolean>; account_ids: Record<string, string[]>; next_lesson: number;
  lessons_total: number; modules_total: number; lessons_made: number; lessons_published: number;
  outline_status: string | null; outline_error: string | null; created_at: string | null;
  outline?: { modules: { title: string; lessons: { title: string; summary: string; kind?: string }[] }[]; story?: Story }; lessons?: Lesson[];
  story?: Story | null; public_page?: boolean; page_url?: string | null; challenges?: Challenge[];
  voice_profile?: string; playlists_off?: boolean; playlist_error?: string | null; auto_publish?: boolean;
  playlists?: { key: string; url: string; count: number; lang: string; format: string }[];
};
type LessonPost = { id: string; platform: string; status: string; post_type: string; format: string; lang: string; title: string | null; error: string | null };

const FORMAT_HINT: Record<string, string> = {
  short: "Under 60 s, vertical: one idea, an everyday example, a few lines of code.",
  lesson: "5-10 minutes, 16:9: slides, code, diagrams, a quiz and 3D scenes. YouTube only.",
  carousel: "Swipeable slides: a summary / cheat sheet of the lesson.",
};
const LANG_NAME: Record<string, string> = { en: "English", hi: "Hindi" };

const useCatalog = () => useQuery({ queryKey: ["academy", "catalog"], queryFn: () => api<Catalog>("/academy/catalog"), staleTime: 60_000 });

// ------------------------------------------------------------------ course form (create / edit)
type FormValue = { title: string; catalog_id: string | null; topic: string; audience: string; level: string; languages: string[];
  formats: Record<string, boolean>; account_ids: Record<string, string[]> };

function CourseForm({ initial, onSubmit, pending, error, submitLabel, showCatalog }: {
  initial: FormValue; onSubmit: (v: FormValue) => void; pending: boolean; error?: string; submitLabel: string; showCatalog: boolean;
}) {
  const cat = useCatalog();
  const [v, setV] = useState<FormValue>(initial);
  const set = (p: Partial<FormValue>) => setV((x) => ({ ...x, ...p }));
  const all = useMemo(() => (cat.data?.groups ?? []).flatMap((g) => g.items), [cat.data]);
  if (!cat.data) return <Spinner />;
  const accountsFor = (f: string) => cat.data.accounts.filter((a) => a.formats.includes(f));
  const toggleAcc = (f: string, id: string) => {
    const cur = v.account_ids[f] ?? [];
    set({ account_ids: { ...v.account_ids, [f]: cur.includes(id) ? cur.filter((x) => x !== id) : [...cur, id] } });
  };
  return (
    <form className="space-y-4" onSubmit={(e) => { e.preventDefault(); onSubmit(v); }}>
      {showCatalog && (
        <Field label="Subject" hint="Pick a ready course or choose “My own topic” and describe it.">
          <Select value={v.catalog_id ?? ""} onChange={(e) => {
            const it = all.find((x) => x.id === e.target.value);
            set(it ? { catalog_id: it.id, title: it.title, topic: it.topic } : { catalog_id: null });
          }}>
            <option value="">My own topic</option>
            {cat.data.groups.map((g) => (
              <optgroup key={g.name} label={g.name}>{g.items.map((i) => <option key={i.id} value={i.id}>{i.title}</option>)}</optgroup>
            ))}
          </Select>
        </Field>
      )}
      <Field label="Course name"><Input value={v.title} onChange={(e) => set({ title: e.target.value })} required minLength={2} /></Field>
      <Field label="What it covers" hint="The AI plans the lessons from this, from the very basics to advanced.">
        <Textarea rows={3} value={v.topic} onChange={(e) => set({ topic: e.target.value })} />
      </Field>
      <div className="grid gap-4 sm:grid-cols-2">
        <Field label="Who it's for" hint="Leave empty for people with no IT background.">
          <Input value={v.audience} onChange={(e) => set({ audience: e.target.value })} placeholder="Students, working adults, career changers" />
        </Field>
        <Field label="Starts at">
          <Select value={v.level} onChange={(e) => set({ level: e.target.value })}>
            {cat.data.levels.map((l) => <option key={l} value={l}>{l[0].toUpperCase() + l.slice(1)}</option>)}
          </Select>
        </Field>
      </div>
      <Field label="Languages" hint="Each lesson is made once per language, as its own post.">
        <div className="flex flex-wrap gap-4">
          {cat.data.languages.map((l) => (
            <label key={l.id} className="flex items-center gap-2 text-sm">
              <input type="checkbox" checked={v.languages.includes(l.id)}
                onChange={() => set({ languages: v.languages.includes(l.id) ? v.languages.filter((x) => x !== l.id) : [...v.languages, l.id] })} />
              {l.name}
            </label>
          ))}
        </div>
      </Field>
      <div className="space-y-3">
        <div className="text-sm font-medium">Formats and where each goes</div>
        {cat.data.formats.map((f) => (
          <Card key={f.id} className="p-3">
            <label className="flex items-start gap-2 text-sm">
              <input type="checkbox" className="mt-1" checked={!!v.formats[f.id]} onChange={(e) => set({ formats: { ...v.formats, [f.id]: e.target.checked } })} />
              <span><span className="font-medium">{f.label}</span><span className="block text-muted">{FORMAT_HINT[f.id]}</span></span>
            </label>
            {v.formats[f.id] && (
              <div className="mt-2 flex flex-wrap gap-x-4 gap-y-1 pl-6">
                {accountsFor(f.id).length === 0 && <span className="text-sm text-muted">No connected account can take this format{f.youtube_only ? " (connect YouTube)" : ""}.</span>}
                {accountsFor(f.id).map((a) => (
                  <label key={a.id} className="flex items-center gap-2 text-sm">
                    <input type="checkbox" checked={(v.account_ids[f.id] ?? []).includes(a.id)} onChange={() => toggleAcc(f.id, a.id)} />
                    {a.name} <span className="text-muted">({a.platform})</span>
                  </label>
                ))}
              </div>
            )}
          </Card>
        ))}
      </div>
      {error && <Alert>{error}</Alert>}
      <div className="flex justify-end"><Button disabled={pending || !v.title.trim() || !v.languages.length}>{pending ? "Saving…" : submitLabel}</Button></div>
    </form>
  );
}

// ------------------------------------------------------------------ list
function CourseList() {
  const { can } = useAuth();
  const nav = useNavigate();
  const qc = useQueryClient();
  const [creating, setCreating] = useState(false);
  const courses = useQuery({ queryKey: ["academy", "courses"], queryFn: () => api<{ items: Course[] }>("/academy/courses") });
  const create = useMutation({
    mutationFn: (v: FormValue) => api<Course>("/academy/courses", { method: "POST", json: v }),
    onSuccess: (c) => { void qc.invalidateQueries({ queryKey: ["academy"] }); nav(`/academy/${c.id}`); },
  });
  return (
    <div className="space-y-6">
      <PageHeader title="Academy" description="Free IT courses for everyone, in simple English and Hindi. Pick a lesson, and its Shorts, full lesson videos and carousels are written for you to review and publish."
        action={can("content.create") && <Button onClick={() => setCreating(true)}><Plus size={16} /> New course</Button>} />
      {courses.isLoading && <Spinner />}
      {courses.data && courses.data.items.length === 0 && (
        <EmptyState title="No courses yet" body="Start with Python, C, networking, machine learning or any topic. The AI plans the full course; you make the lessons one by one."
          action={can("content.create") && <Button onClick={() => setCreating(true)}><GraduationCap size={16} /> Create your first course</Button>} />
      )}
      <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
        {courses.data?.items.map((c) => (
          <Link key={c.id} to={`/academy/${c.id}`} className="block">
            <Card className="h-full p-4 transition hover:border-brand">
              <div className="flex items-start justify-between gap-2">
                <div className="font-semibold">{c.title}</div>
                <StatusBadge status={c.outline_status === "writing" ? "writing" : c.status} />
              </div>
              <div className="mt-1 line-clamp-2 text-sm text-muted">{c.topic}</div>
              <div className="mt-3 h-2 overflow-hidden rounded-full bg-black/10 dark:bg-white/10">
                <div className="h-full bg-brand" style={{ width: `${c.lessons_total ? (100 * c.lessons_made) / c.lessons_total : 0}%` }} />
              </div>
              <div className="mt-2 flex flex-wrap gap-2 text-xs text-muted">
                <span>{c.lessons_made}/{c.lessons_total || "…"} lessons made</span>
                <span>· {c.languages.map((l) => LANG_NAME[l] ?? l).join(" + ")}</span>
                <span>· {Object.entries(c.formats).filter(([, on]) => on).length} formats</span>
              </div>
            </Card>
          </Link>
        ))}
      </div>
      {creating && (
        <Modal title="New course" onClose={() => setCreating(false)} wide>
          <CourseForm showCatalog submitLabel="Create and plan the lessons" pending={create.isPending} error={(create.error as Error | null)?.message}
            initial={{ title: "", catalog_id: null, topic: "", audience: "", level: "beginner", languages: ["en", "hi"],
              formats: { short: true, lesson: true, carousel: true }, account_ids: {} }}
            onSubmit={(v) => create.mutate(v)} />
        </Modal>
      )}
      {!!courses.data?.items.length && <ListFooter rows={courses.data.items} noun={["course", "courses"]} groups={[
        { label: "Status", of: (c) => c.status, tones: STATUS_TONES },
        { label: "Level", of: (c) => c.level },
      ]} sums={[{ label: "Lessons made", value: courses.data.items.reduce((a, c) => a + c.lessons_made, 0) },
        { label: "Published", value: courses.data.items.reduce((a, c) => a + c.lessons_published, 0) }]} />}
    </div>
  );
}

// ------------------------------------------------------------------ outline editor (plain text)
const outlineToText = (o: Course["outline"]) =>
  (o?.modules ?? []).map((m) => `# ${m.title}\n` + m.lessons.map((l) =>
    `- ${l.kind && l.kind !== "lesson" ? `[${l.kind}] ` : ""}${l.title}${l.summary ? ` | ${l.summary}` : ""}`).join("\n")).join("\n\n");

function textToOutline(t: string) {
  const modules: { title: string; lessons: { title: string; summary: string; kind?: string }[] }[] = [];
  for (const raw of t.split("\n")) {
    const line = raw.trim();
    if (!line) continue;
    if (line.startsWith("#")) modules.push({ title: line.replace(/^#+\s*/, ""), lessons: [] });
    else {
      if (!modules.length) modules.push({ title: "Module 1", lessons: [] });
      let body = line.replace(/^[-*\d.)\s]+/, "");
      const kind = /^\[(project|capstone)\]\s*/i.exec(body)?.[1]?.toLowerCase();
      if (kind) body = body.replace(/^\[(project|capstone)\]\s*/i, "");
      const [title, ...rest] = body.split("|");
      if (title.trim()) modules[modules.length - 1].lessons.push({ title: title.trim(), summary: rest.join("|").trim(), ...(kind ? { kind } : {}) });
    }
  }
  return { modules };
}

// ------------------------------------------------------------------ make a lesson
function MakeLesson({ course, lesson, onClose }: { course: Course; lesson: Lesson; onClose: () => void }) {
  const qc = useQueryClient();
  const [formats, setFormats] = useState(Object.entries(course.formats).filter(([, on]) => on).map(([f]) => f));
  const [langs, setLangs] = useState(course.languages);
  const count = formats.reduce((s, f) => s + (course.account_ids[f]?.length ?? 0), 0) * langs.length;
  const make = useMutation({
    mutationFn: () => api<{ count: number }>(`/academy/courses/${course.id}/lessons/${lesson.n}`, { method: "POST", json: { formats, languages: langs } }),
    onSuccess: () => { void qc.invalidateQueries({ queryKey: ["academy"] }); },
  });
  return (
    <Modal title={`Lesson ${lesson.n}: ${lesson.title}`} onClose={onClose}>
      {make.isSuccess ? (
        <div className="space-y-3">
          <Alert tone="info">{make.data.count} drafts are being written and their videos and slides made. A full lesson video takes several minutes.
            Nothing is published until you do it: open each post, check it, then schedule or publish.</Alert>
          <div className="flex justify-end gap-2"><Link to="/posts?status=draft"><Button variant="secondary">Open drafts</Button></Link><Button onClick={onClose}>Done</Button></div>
        </div>
      ) : (
        <div className="space-y-4">
          {lesson.summary && <p className="text-sm text-muted">{lesson.summary}</p>}
          {lesson.made_at && <Alert tone="warn">This lesson was already made on {new Date(lesson.made_at).toLocaleString()}. Making it again writes new drafts.</Alert>}
          <Field label="Formats">
            <div className="flex flex-wrap gap-4">
              {Object.entries(course.formats).filter(([, on]) => on).map(([f]) => (
                <label key={f} className="flex items-center gap-2 text-sm">
                  <input type="checkbox" checked={formats.includes(f)} onChange={() => setFormats(formats.includes(f) ? formats.filter((x) => x !== f) : [...formats, f])} />
                  {f === "short" ? "Shorts / Reels" : f === "lesson" ? "Full lesson video" : "Carousel"} ({course.account_ids[f]?.length ?? 0} accounts)
                </label>
              ))}
            </div>
          </Field>
          <Field label="Languages">
            <div className="flex gap-4">
              {course.languages.map((l) => (
                <label key={l} className="flex items-center gap-2 text-sm">
                  <input type="checkbox" checked={langs.includes(l)} onChange={() => setLangs(langs.includes(l) ? langs.filter((x) => x !== l) : [...langs, l])} />
                  {LANG_NAME[l] ?? l}
                </label>
              ))}
            </div>
          </Field>
          {make.error && <Alert>{(make.error as Error).message}</Alert>}
          <div className="flex items-center justify-between gap-2">
            <span className="text-sm text-muted">{count} draft{count === 1 ? "" : "s"} will be written.</span>
            <Button onClick={() => make.mutate()} disabled={make.isPending || !count}><Wand2 size={16} /> {make.isPending ? "Starting…" : "Make this lesson"}</Button>
          </div>
        </div>
      )}
    </Modal>
  );
}

function LessonPosts({ courseId, n }: { courseId: string; n: number }) {
  const qc = useQueryClient();
  const { can } = useAuth();
  const retry = useMutation({
    mutationFn: (id: string) => api(`/content/posts/${id}/regenerate`, { method: "POST", json: {} }),
    onSettled: () => void qc.invalidateQueries({ queryKey: ["academy"] }),
  });
  const q = useQuery({ queryKey: ["academy", "lesson", courseId, n], queryFn: () => api<{ posts: LessonPost[] }>(`/academy/courses/${courseId}/lessons/${n}`),
    refetchInterval: (x) => (x.state.data?.posts.some((p) => ["planned", "generating"].includes(p.status)) ? 10_000 : false) });
  if (!q.data) return <Spinner />;
  if (!q.data.posts.length) return <div className="text-sm text-muted">No posts yet.</div>;
  return (
    <ul className="space-y-1 text-sm">
      {q.data.posts.map((p) => (
        <li key={p.id} className="flex flex-wrap items-center gap-2">
          <StatusBadge status={p.status} />
          <Link to={`/posts/${p.id}`} className="hover:underline">
            {p.format === "lesson" ? "Full lesson" : p.format === "short" ? "Short" : "Carousel"} · {p.platform} · {LANG_NAME[p.lang] ?? p.lang}
          </Link>
          {p.status === "failed" && can("content.create") && (
            <Button variant="secondary" className="h-7 px-2.5 text-xs" disabled={retry.isPending && retry.variables === p.id}
              onClick={() => retry.mutate(p.id)}><RefreshCw size={12} /> Try again</Button>
          )}
          {retry.error && retry.variables === p.id && <span className="w-full text-xs text-danger">{(retry.error as Error).message}</span>}
          {p.error && <span className="w-full whitespace-pre-wrap pl-1 text-xs text-danger [overflow-wrap:anywhere]">{p.error}</span>}
        </li>
      ))}
      <li><ListFooter rows={q.data.posts} noun={["post", "posts"]} groups={[
        { label: "Status", of: (p) => p.status, tones: STATUS_TONES },
        { label: "Format", of: (p) => p.format, names: { lesson: "Full lesson", short: "Short", carousel: "Carousel" } },
      ]} /></li>
    </ul>
  );
}

// ------------------------------------------------------------------ running example, public page, monthly challenges
function CourseExtras({ course: c, edit, onPatch, patching }: { course: Course; edit: boolean; onPatch: (b: object) => void; patching: boolean }) {
  const qc = useQueryClient();
  const [msg, setMsg] = useState<string | null>(null);
  const done = (t: string) => { setMsg(t); void qc.invalidateQueries({ queryKey: ["academy"] }); };
  const challenge = useMutation({ mutationFn: () => api<{ month: string; title: string; post_ids: string[] }>(`/academy/courses/${c.id}/challenges`, { method: "POST", json: {} }),
    onSuccess: (r) => done(`“${r.title}” is ready: ${r.post_ids.length} draft post${r.post_ids.length === 1 ? "" : "s"} in Posts to review and publish.`) });
  const solution = useMutation({ mutationFn: (month: string) => api<{ post_ids: string[] }>(`/academy/courses/${c.id}/challenges/${month}/solution`, { method: "POST" }),
    onSuccess: (r) => done(`The solution is ready: ${r.post_ids.length} draft post${r.post_ids.length === 1 ? "" : "s"} in Posts.`) });
  const bio = useMutation({ mutationFn: () => api<{ added: boolean }>(`/academy/courses/${c.id}/link-in-bio`, { method: "POST" }),
    onSuccess: (r) => setMsg(r.added ? "Added to the top of your Link in bio page." : "It's already on your Link in bio page.") });
  const voicesQ = useQuery({ queryKey: ["voices"], queryFn: () => api<{ voices: { id: string; name: string; ready: boolean; is_default: boolean }[] }>("/voices"),
    retry: false });
  const readyVoices = (voicesQ.data?.voices ?? []).filter((v) => v.ready);
  const defVoice = voicesQ.data?.voices.find((v) => v.is_default);
  const sync = useMutation({ mutationFn: () => api<{ added: number; videos: number; error: string | null }>(`/academy/courses/${c.id}/playlists/sync`, { method: "POST" }),
    onSuccess: (r) => done(r.error ? r.error : `${r.added} video${r.added === 1 ? "" : "s"} added; ${r.videos} published lesson video${r.videos === 1 ? "" : "s"} are in the playlists, in order.`) });
  const month = new Date().toISOString().slice(0, 7);
  const thisMonth = (c.challenges ?? []).find((x) => x.month === month);
  const err = (challenge.error ?? solution.error ?? bio.error ?? sync.error) as Error | null;
  return (
    <div className="grid gap-4 md:grid-cols-3">
      <Card className="p-4">
        <div className="mb-1 font-semibold">Running example</div>
        {c.story ? (
          <div className="text-sm"><div className="font-medium">{c.story.name}</div><div className="text-muted">{c.story.business}</div>
            {c.story.characters?.length > 0 && <div className="mt-1 text-muted">People: {c.story.characters.join(", ")}</div>}</div>
        ) : <div className="text-sm text-muted">Invented with the first lesson you make: one fictional business every lesson, exercise and project uses.</div>}
      </Card>
      <Card className="p-4">
        <div className="mb-1 font-semibold">Public course page</div>
        <div className="text-sm text-muted">Roadmap, published lessons, code with output, notes, quizzes and exercises. Lesson videos link to it in their description; add it to your Link in bio.</div>
        {c.public_page && c.page_url && <a href={c.page_url} target="_blank" rel="noreferrer" className="mt-2 block break-all text-sm text-brand hover:underline">{c.page_url}</a>}
        {edit && <Button variant="secondary" className="mt-2 h-8 px-3 text-sm" disabled={patching} onClick={() => onPatch({ public_page: !c.public_page })}>
          {c.public_page ? "Turn off" : "Turn on"}</Button>}
        {edit && c.public_page && <Button variant="ghost" className="ml-2 mt-2 h-8 px-3 text-sm" disabled={bio.isPending} onClick={() => bio.mutate()}>Add to Link in bio</Button>}
      </Card>
      <Card className="p-4">
        <div className="mb-1 font-semibold">Monthly challenge</div>
        <div className="text-sm text-muted">One problem from what the course has taught so far. Post it, then post the solution at the end of the month.</div>
        {thisMonth && <div className="mt-2 text-sm"><span className="font-medium">{thisMonth.month}:</span> {thisMonth.title}</div>}
        {edit && (
          <div className="mt-2 flex flex-wrap gap-2">
            <Button variant="secondary" className="h-8 px-3 text-sm" disabled={challenge.isPending}
              onClick={() => { if (!thisMonth || confirm("This month already has a challenge. Make a new one?")) challenge.mutate(); }}>
              <Sparkles size={14} /> {challenge.isPending ? "Writing…" : thisMonth ? "Make a new one" : "Make this month's challenge"}</Button>
            {(c.challenges ?? []).filter((x) => x.post_ids?.length && !x.solution_post_ids?.length).slice(0, 2).map((x) => (
              <Button key={x.month} variant="ghost" className="h-8 px-3 text-sm" disabled={solution.isPending} onClick={() => solution.mutate(x.month)}>
                Post the {x.month} solution</Button>
            ))}
          </div>
        )}
      </Card>
      <Card className="p-4">
        <div className="mb-1 font-semibold">Voice</div>
        <div className="text-sm text-muted">Who speaks this course's videos.</div>
        <Select className="mt-2 w-full" value={c.voice_profile ?? "default"} disabled={!edit || patching}
          onChange={(e) => onPatch({ voice_profile: e.target.value })}>
          <option value="default">Account / default voice{defVoice ? ` (${defVoice.name})` : ""}</option>
          {readyVoices.map((v) => <option key={v.id} value={v.id}>{v.name}</option>)}
          <option value="standard">Standard voice</option>
        </Select>
        <Link to="/settings/voice" className="mt-1 block text-xs text-brand hover:underline">Add or record voices</Link>
      </Card>
      <Card className="p-4 md:col-span-2">
        <div className="mb-1 font-semibold">YouTube playlists</div>
        <div className="text-sm text-muted">Every lesson video joins this course's playlist on YouTube, in lesson order (full lessons and Shorts, English and Hindi, each get their own).</div>
        {c.playlist_error && !c.playlists_off && <div className="mt-2"><Alert tone="warn">{c.playlist_error}</Alert></div>}
        {(c.playlists ?? []).length > 0 && (
          <ul className="mt-2 space-y-1 text-sm">{c.playlists!.map((pl) => (
            <li key={pl.key}><a href={pl.url} target="_blank" rel="noreferrer" className="text-brand hover:underline">
              {pl.format === "lesson" ? "Lessons" : "Shorts"}{pl.lang === "hi" ? " (हिंदी)" : ""}</a> · {pl.count} video{pl.count === 1 ? "" : "s"}</li>
          ))}</ul>
        )}
        {edit && (
          <div className="mt-2 flex flex-wrap gap-2">
            {!c.playlists_off && <Button variant="secondary" className="h-8 px-3 text-sm" disabled={sync.isPending} onClick={() => sync.mutate()}>
              {sync.isPending ? "Updating…" : "Add published videos now"}</Button>}
            <Button variant="ghost" className="h-8 px-3 text-sm" disabled={patching} onClick={() => onPatch({ playlists_off: !c.playlists_off })}>
              {c.playlists_off ? "Turn playlists on" : "Turn playlists off"}</Button>
          </div>
        )}
      </Card>
      {(msg || err) && <div className="md:col-span-3">{err ? <Alert>{err.message}</Alert> : <Alert tone="info">{msg}</Alert>}</div>}
    </div>
  );
}

// ------------------------------------------------------------------ course page
function CourseView() {
  const { id = "" } = useParams();
  const { can } = useAuth();
  const nav = useNavigate();
  const qc = useQueryClient();
  const [editing, setEditing] = useState(false);
  const [editOutline, setEditOutline] = useState<string | null>(null);
  const [making, setMaking] = useState<Lesson | null>(null);
  const [open, setOpen] = useState<number | null>(null);
  const course = useQuery({ queryKey: ["academy", "course", id], queryFn: () => api<Course>(`/academy/courses/${id}`),
    refetchInterval: (q) => (q.state.data?.outline_status === "writing" ? 5000 : false) });
  const refresh = () => qc.invalidateQueries({ queryKey: ["academy"] });
  const patch = useMutation({ mutationFn: (body: object) => api<Course>(`/academy/courses/${id}`, { method: "PATCH", json: body }),
    onSuccess: () => { setEditing(false); setEditOutline(null); void refresh(); } });
  const replan = useMutation({ mutationFn: () => api(`/academy/courses/${id}/outline`, { method: "POST" }), onSuccess: () => void refresh() });
  const del = useMutation({ mutationFn: () => api(`/academy/courses/${id}`, { method: "DELETE" }), onSuccess: () => { void refresh(); nav("/academy"); } });
  const c = course.data;
  if (course.isLoading) return <Spinner />;
  if (!c) return <Alert>{(course.error as Error | null)?.message ?? "Course not found."}</Alert>;
  const lessons = c.lessons ?? [];
  const byModule = lessons.reduce<Record<number, Lesson[]>>((acc, l) => ((acc[l.module_no] ||= []).push(l), acc), {});
  const edit = can("content.create");
  return (
    <div className="space-y-6">
      <Link to="/academy" className="inline-flex items-center gap-1 text-sm text-muted hover:underline"><ArrowLeft size={14} /> All courses</Link>
      <PageHeader title={c.title} description={c.topic}
        action={edit && (
          <div className="flex flex-wrap gap-2">
            <Button variant="secondary" onClick={() => setEditing(true)}><Pencil size={14} /> Settings</Button>
            <Button variant="ghost" onClick={() => { if (confirm(`Delete “${c.title}”? Posts already made stay in Posts.`)) del.mutate(); }}><Trash2 size={14} /></Button>
          </div>
        )} />
      <div className="flex flex-wrap gap-2 text-sm">
        <Badge tone="brand">{c.lessons_made}/{c.lessons_total} lessons made</Badge>
        <Badge>{c.level}</Badge>
        {c.languages.map((l) => <Badge key={l}>{LANG_NAME[l] ?? l}</Badge>)}
        {Object.entries(c.formats).filter(([, on]) => on).map(([f]) => <Badge key={f} tone="accent">{f === "short" ? "Shorts" : f === "lesson" ? "Full lessons" : "Carousels"} · {c.account_ids[f]?.length ?? 0} accounts</Badge>)}
      </div>

      {c.outline_status === "writing" && <Alert tone="info"><span className="inline-flex items-center gap-2"><Sparkles size={14} /> The AI is planning the lessons. This takes a minute or two.</span></Alert>}
      {c.outline_status === "error" && (
        <Alert>Couldn't plan the course: {c.outline_error} {edit && <Button variant="secondary" className="ml-2" onClick={() => replan.mutate()}>Try again</Button>}</Alert>
      )}

      {lessons.length > 0 && can("content.approve") && <PublishCard course={c} onPatch={(b) => patch.mutate(b)} patching={patch.isPending} onDone={() => void refresh()} />}

      {lessons.length > 0 && <CourseExtras course={c} edit={edit} onPatch={(b) => patch.mutate(b)} patching={patch.isPending} />}

      {lessons.length > 0 && (
        <Card className="p-4">
          <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
            <div className="font-semibold"><BookOpen size={16} className="mr-1 inline" /> Lessons ({c.modules_total} modules)</div>
            {edit && (
              <div className="flex gap-2">
                <Button variant="secondary" onClick={() => setEditOutline(outlineToText(c.outline))}><Pencil size={14} /> Edit outline</Button>
                <Button variant="ghost" disabled={replan.isPending} onClick={() => { if (confirm("Plan the whole course again? The current outline is replaced.")) replan.mutate(); }}><RefreshCw size={14} /> Plan again</Button>
              </div>
            )}
          </div>
          <div className="space-y-5">
            {Object.entries(byModule).map(([mno, ls]) => (
              <div key={mno}>
                <div className="mb-2 text-sm font-semibold text-muted">Module {mno}: {ls[0].module}</div>
                <ul className="divide-y divide-black/5 dark:divide-white/10">
                  {ls.map((l) => {
                    const made = Object.values(l.posts).reduce((a, b) => a + b, 0);
                    return (
                      <li key={l.n} className="py-2">
                        <div className="flex flex-wrap items-center gap-3">
                          <span className={`w-8 shrink-0 text-right text-sm tabular-nums ${l.n === c.next_lesson ? "font-bold text-brand" : "text-muted"}`}>{l.n}</span>
                          <button type="button" className="min-w-0 flex-1 text-left" onClick={() => setOpen(open === l.n ? null : l.n)}>
                            <div className="font-medium">{l.title}
                              {l.kind === "project" && <span className="ml-2"><Badge tone="accent">Project</Badge></span>}
                              {l.kind === "capstone" && <span className="ml-2"><Badge tone="brand">Capstone</Badge></span>}
                              {l.module_end && l.kind !== "capstone" && <span className="ml-2 text-xs text-muted">+ interview / exam corner</span>}</div>
                            {l.summary && <div className="text-sm text-muted">{l.summary}</div>}
                          </button>
                          {made > 0 && (
                            <span className="flex flex-wrap gap-1">
                              {Object.entries(l.posts).map(([st, k]) => (
                                <Badge key={st} tone={st === "published" ? "brand" : st === "failed" ? "danger" : ["planned", "generating"].includes(st) ? "accent" : "neutral"}>
                                  {k} {st === "planned" || st === "generating" ? "writing" : st.replace(/_/g, " ")}</Badge>
                              ))}
                            </span>
                          )}
                          {edit && <Button variant={l.n === c.next_lesson ? "primary" : "secondary"} className="h-8 px-3 text-sm" onClick={() => setMaking(l)}>
                            <Wand2 size={14} /> {l.made_at ? "Make again" : "Make lesson"}</Button>}
                        </div>
                        {open === l.n && <div className="mt-2 pl-11"><LessonPosts courseId={c.id} n={l.n} /></div>}
                      </li>
                    );
                  })}
                </ul>
              </div>
            ))}
          </div>
        </Card>
      )}

      {editing && (
        <Modal title="Course settings" onClose={() => setEditing(false)} wide>
          <CourseForm showCatalog={false} submitLabel="Save" pending={patch.isPending} error={(patch.error as Error | null)?.message}
            initial={{ title: c.title, catalog_id: c.catalog_id, topic: c.topic, audience: c.audience, level: c.level, languages: c.languages,
              formats: c.formats, account_ids: c.account_ids }}
            onSubmit={(v) => patch.mutate({ title: v.title, topic: v.topic, audience: v.audience, level: v.level, languages: v.languages,
              formats: v.formats, account_ids: v.account_ids })} />
        </Modal>
      )}
      {editOutline !== null && (
        <Modal title="Edit outline" onClose={() => setEditOutline(null)} wide>
          <div className="space-y-3">
            <p className="text-sm text-muted">One module per “# ” line, one lesson per “- ” line. Add “| summary” after a lesson title if you like.
              Start a lesson with “[project]” or “[capstone]” to make it a build-along project.</p>
            <Textarea rows={20} className="font-mono text-sm" value={editOutline} onChange={(e) => setEditOutline(e.target.value)} />
            {patch.error && <Alert>{(patch.error as Error).message}</Alert>}
            <div className="flex justify-end"><Button disabled={patch.isPending} onClick={() => patch.mutate({ outline: textToOutline(editOutline) })}>Save outline</Button></div>
          </div>
        </Modal>
      )}
      {making && <MakeLesson course={c} lesson={making} onClose={() => setMaking(null)} />}
    </div>
  );
}

export default function Academy() {
  return (
    <Routes>
      <Route index element={<CourseList />} />
      <Route path=":id" element={<CourseView />} />
    </Routes>
  );
}


type FinishOut = { duplicates_removed: number; approved: number; writing: number; restarted: number; already_scheduled: number; failed: string[] };

/** Publishing for the course: the "publish automatically" switch and "Finish and publish everything". */
function PublishCard({ course: c, onPatch, patching, onDone }: { course: Course; onPatch: (b: object) => void; patching: boolean; onDone: () => void }) {
  const [res, setRes] = useState<FinishOut | null>(null);
  const finish = useMutation({ mutationFn: () => api<FinishOut>(`/academy/courses/${c.id}/finish`, { method: "POST" }),
    onSuccess: (r) => { setRes(r); onDone(); } });
  const waiting = (c.lessons ?? []).reduce((n, l) => n + Object.entries(l.posts ?? {}).filter(([s]) => !["published", "skipped"].includes(s)).reduce((a, [, k]) => a + k, 0), 0);
  return (
    <Card className="p-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="max-w-2xl">
          <div className="font-semibold">Publishing</div>
          <p className="mt-1 text-sm text-muted">
            {c.auto_publish
              ? "Lesson posts publish on their own once they're written and pass the quality checks (in lesson order, spaced out per account)."
              : "Lesson posts stop as drafts for you to review, then you approve them."}
            {" "}Videos are built one at a time, and the voice-over needs your computer's voice server to be on.
          </p>
          {waiting > 0 && <p className="mt-1 text-sm text-slate-700">{waiting} posts of this course haven't gone out yet.</p>}
        </div>
        <div className="flex flex-wrap gap-2">
          <Button variant="secondary" className="h-8 px-3 text-sm" disabled={patching} onClick={() => onPatch({ auto_publish: !c.auto_publish })}>
            {c.auto_publish ? "Review before publishing" : "Publish automatically"}</Button>
          <Button className="h-8 px-3 text-sm" disabled={finish.isPending || waiting === 0}
            onClick={() => { if (confirm("Finish and publish everything made for this course? Each lesson goes out once per account and language: duplicates are set aside, ready drafts are approved, and the rest publishes when it's ready.")) finish.mutate(); }}>
            {finish.isPending ? "Working…" : "Finish and publish everything"}</Button>
        </div>
      </div>
      {finish.error && <div className="mt-2"><Alert>{(finish.error as Error).message}</Alert></div>}
      {res && (
        <div className="mt-3"><Alert tone="info">
          {res.approved} ready posts approved (they go out about 30 minutes apart per account) · {res.writing} being written ·{" "}
          {res.restarted} started again · {res.already_scheduled} already scheduled · {res.duplicates_removed} duplicates set aside.
          {res.failed.length > 0 && <> Not done: {res.failed.join("; ")}</>}
        </Alert></div>
      )}
    </Card>
  );
}
