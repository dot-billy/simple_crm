"use client";

import { useEffect, useState } from "react";
import { AppShell } from "@/components/app-shell";
import { apiFetch } from "@/lib/api";
import { useAuth } from "@/lib/auth";

type Activity = {
  id: string; kind: string; actor: string; at: string; note: string;
  sources?: string[]; thread_id?: string; message_id?: string; draft_id?: string;
  due?: string; next_step?: string;
};
type Prospect = {
  ref: string; company: string; contact?: string; email?: string; stage: string;
  stale: boolean; overdue: boolean; review: string | null; draft?: string; last_touch?: string;
  next_step?: string; due?: string; timeline: Activity[]; playbook: string;
  steps: [string, string][];
};
type Pipeline = {
  summary: {
    date: string; today: Record<string, number>; pending: number; overdue: number;
    stale: number; prospects: number; stages: Record<string, number>;
    gmail: {state: string; last_success: string | null};
  };
  prospects: Prospect[];
};

const pretty = (key: string) => key.replace(/_/g, " ");
const time = (iso: string) => new Date(iso).toLocaleString("en-US", {
  dateStyle: "medium", timeStyle: "short", timeZone: "America/New_York"
});
const field = "rounded-md border bg-background px-3 py-2 text-sm";
const button = "rounded-md border px-3 py-2 text-sm font-medium hover:bg-accent disabled:opacity-50";
const actions = ["note", "follow_up", "meeting_booked", "converted", "disqualified"];

function Review({ person, reload }: {person: Prospect; reload: () => Promise<void>}) {
  const [action, setAction] = useState("note");
  const [note, setNote] = useState("");
  const [due, setDue] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [id, setId] = useState("");
  const closed = ["converted", "disqualified"].includes(person.stage);
  async function record(kind: string) {
    const key = id || crypto.randomUUID();
    setId(key);
    setError("");
    setBusy(true);
    try {
      await apiFetch("/api/fleetglass/events", {
        method: "POST",
        body: JSON.stringify({
          prospect: person.ref, kind, event_id: key, note: note.trim() || pretty(kind),
          ...(["approved", "rejected"].includes(kind) ? {draft_id: person.draft} : {}),
          ...(kind === "follow_up" ? {due, next_step: note.trim()} : {})
        })
      });
      setNote(""); setDue(""); setId(""); setAction("note");
      await reload();
    } catch (e) { setError(e instanceof Error ? e.message : "Could not save activity"); }
    finally { setBusy(false); }
  }
  return <section className="min-w-0 rounded-xl border bg-card p-5">
    <h2 className="text-xl font-semibold">{person.company}</h2>
    <p className="break-words text-sm text-muted-foreground">{[person.contact, person.email].filter(Boolean).join(" · ")}</p>
    <p className="mt-2 text-sm capitalize">{pretty(person.stage)} · {person.playbook} cadence</p>
    <p className="text-sm">Last verified contact {person.last_touch || "—"}</p>
    {person.review && <div className="mt-4 rounded-lg border p-3 text-sm">
      <strong>Draft {person.review === "pending" ? "awaiting review" : person.review}</strong>
      <p>Review the message in Gmail. Recording a decision here never sends it.</p>
      {person.review === "pending" && <div className="mt-2 flex gap-2">
        <button className={button} disabled={busy} onClick={() => record("approved")}>Approve</button>
        <button className={button} disabled={busy} onClick={() => record("rejected")}>Reject</button>
      </div>}
    </div>}
    {person.steps.map(([day, task], i) => <div key={day + task} className="mt-3 flex flex-wrap items-center justify-between gap-2 text-sm">
      <span>{day} · {task}</span>
      {!i && <button className={button} disabled={busy} onClick={() => record("completed")}>Mark done</button>}
    </div>)}
    {!closed && <form onSubmit={e => {e.preventDefault(); void record(action);}} className="my-4 grid gap-2">
      <select aria-label="Activity" className={field} value={action} onChange={e => {setAction(e.target.value); setId("");}}>
        {actions.map(a => <option value={a} key={a}>{pretty(a)}</option>)}
      </select>
      <textarea required aria-label="Details" className={field} placeholder={action === "follow_up" ? "Next step" : "Details or reason"}
        maxLength={action === "follow_up" ? 240 : 2000} value={note} onChange={e => {setNote(e.target.value); setId("");}} />
      {action === "follow_up" && <input type="date" aria-label="Due date" required className={field} value={due} onChange={e => {setDue(e.target.value); setId("");}} />}
      <button className={button} disabled={busy || !note.trim()}>Log {pretty(action)}</button>
    </form>}
    {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
    <h3 className="mt-6 font-semibold">Activity history</h3>
    <ol className="divide-y">{person.timeline.map(a => <li key={a.id} className="break-words py-3 text-sm">
      <p className="font-medium capitalize">{pretty(a.kind)} · {a.actor}</p>
      <time className="text-xs text-muted-foreground">{time(a.at)} ET</time>
      <p className="mt-1 whitespace-pre-wrap">{a.note}</p>
      {a.due && <p>{a.due} · {a.next_step}</p>}
      {a.thread_id && <p className="text-xs text-muted-foreground">Gmail thread {a.thread_id}</p>}
      {a.sources?.map((url, i) => <a key={i} href={url} target="_blank" rel="noreferrer" className="mr-3 underline">{new URL(url).hostname}</a>)}
    </li>)}</ol>
  </section>;
}

function Dashboard() {
  const {user} = useAuth();
  const [data, setData] = useState<Pipeline>();
  const [error, setError] = useState("");
  const [filter, setFilter] = useState("all");
  const [query, setQuery] = useState("");
  const [selected, setSelected] = useState("");
  const access = !!user && ["admin", "manager"].includes(user.role);
  async function reload() {
    try {
      setData(await apiFetch<Pipeline>("/api/fleetglass/pipeline", {cache: "no-store"}));
      setError("");
    } catch (e) { setError(e instanceof Error ? e.message : "Refresh failed"); }
  }
  useEffect(() => { if (access) void reload(); }, [access]);
  if (!access) return <p>Manager access required.</p>;
  if (!data) return <p>{error || "Loading Fleetglass…"}</p>;
  const s = data.summary;
  const rows = data.prospects.filter(p =>
    (filter === "all" || p.stage === filter || (filter === "stale" && p.stale) ||
      (filter === "overdue" && p.overdue) || (filter === "pending" && p.review === "pending"))
    && [p.company, p.contact, p.email].join(" ").toLowerCase().includes(query.trim().toLowerCase()));
  const active = rows.find(p => p.ref === selected) || rows[0];
  return <div className="mx-auto max-w-screen-2xl space-y-5">
    <header className="flex flex-wrap items-center justify-between gap-3">
      <div><h1 className="text-2xl font-bold">Fleetglass SDR</h1>
        <p className="text-sm text-muted-foreground">{s.date} ET · Gmail {s.gmail.state}
          {s.gmail.last_success && " · Last sync " + time(s.gmail.last_success) + " ET"}</p>
      </div>
      <button className={button} onClick={reload}>Refresh</button>
    </header>
    {error && <p role="alert">{error}</p>}
    {s.gmail.state !== "ok" && <p className="rounded-md border border-amber-500 p-3 text-sm">Gmail verification is {s.gmail.state}. Sent and reply totals may be incomplete.</p>}
    <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
      {Object.entries(s.today).map(([k, count]) => <div key={k} className="rounded-lg border bg-card p-3">
        <div className="text-xs font-medium uppercase tracking-wide text-muted-foreground">{k === "contacted" ? "Emails sent" : k === "responded" ? "Replies" : pretty(k)} today</div>
        <div className="mt-1 text-2xl font-semibold tabular-nums">{count}</div>
      </div>)}
    </div>
    <div className="flex flex-wrap gap-2">
      {Object.entries({all: s.prospects, pending: s.pending, overdue: s.overdue, stale: s.stale}).map(([key, value]) =>
        <button key={key} aria-pressed={filter === key} className={button + (filter === key ? " bg-accent" : "")}
          onClick={() => setFilter(key)}>{key === "pending" ? "Needs review" : pretty(key)} · {value}</button>)}
      <select className={field} aria-label="Stage" value={filter in s.stages ? filter : "all"} onChange={e => setFilter(e.target.value)}>
        <option value="all">All stages</option>
        {Object.entries(s.stages).map(([k, n]) => <option key={k} value={k}>{pretty(k)} ({n})</option>)}
      </select>
      <input className={field} aria-label="Search" placeholder="Company, name or email" value={query} onChange={e => setQuery(e.target.value)} />
    </div>
    <div className="grid items-start gap-5 xl:grid-cols-2">
      <section className="min-w-0 divide-y rounded-xl border bg-card">
        {!rows.length && <p className="p-5 text-sm">{s.prospects ? "No matching prospects." : "No SDR events recorded yet."}</p>}
        {rows.map(p => <button key={p.ref} className={"block w-full break-words p-4 text-left hover:bg-accent " + (active?.ref === p.ref ? "bg-accent" : "")}
          aria-pressed={active?.ref === p.ref} onClick={() => setSelected(p.ref)}>
          <span className="float-right text-sm capitalize">{pretty(p.stage)}</span>
          <strong>{p.company}</strong>
          <span className="block text-sm text-muted-foreground">{p.contact || p.email || p.ref}</span>
          <span className="mt-2 block text-sm">{[p.review === "pending" && "Needs review", p.overdue && "Overdue", p.stale && "Stale", p.due, p.next_step].filter(Boolean).join(" · ")}</span>
        </button>)}
      </section>
      {active && <Review key={active.ref} person={active} reload={reload} />}
    </div>
  </div>;
}

export default function FleetglassPage() {
  return <AppShell><Dashboard /></AppShell>;
}
