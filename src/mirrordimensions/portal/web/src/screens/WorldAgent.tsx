// SPDX-License-Identifier: Apache-2.0
/**
 * Worlds, with your coding agent (decision 0039): how to give the coding agent you already
 * use the mirror's tools, what to ask it, what it has done in the worlds on this computer,
 * and what it is waiting on you for. The work is the operator MCP server's; this page
 * shows its record and takes your answers.
 */
import { useEffect, useState } from "react";
import { PortalError, send, useApi } from "../api";
import { ErrorBox, Loading, PageHead } from "../ui";
import { WorldTabs } from "./Worlds";

interface Connect {
  id: string;
  title: string;
  file: string;
  snippet: string;
  steps: string[];
}

interface Act {
  at: string;
  world: string;
  tool: string;
  what: string;
  state: string;
}

interface Waiting {
  folder: string;
  world: string;
  id: string;
  what: string;
  cost: string;
  asked: string;
}

export interface Assistant {
  worlds: string;
  connected: string;
  connect: Connect[];
  asks: string[];
  waiting: Waiting[];
  acts: Act[];
}

/** A moment as the clock on this computer shows it. */
export function clock(at: string): string {
  const when = new Date(at);
  if (Number.isNaN(when.getTime())) return "";
  return when.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

const STATES: Record<string, [string, string]> = {
  done: ["Done", "good"],
  approved: ["Allowed", "good"],
  refused: ["Refused", "bad"],
  waiting: ["Waiting for you", "warn"],
};

function Copy({ text, what }: { text: string; what: string }) {
  const [done, setDone] = useState(false);
  return (
    <button
      type="button"
      className="small copy"
      aria-label={`Copy ${what}`}
      onClick={() => {
        void navigator.clipboard
          ?.writeText(text)
          .then(() => {
            setDone(true);
            window.setTimeout(() => setDone(false), 1500);
          })
          .catch(() => undefined);
      }}
    >
      {done ? "Copied" : "Copy"}
    </button>
  );
}

export function WorldAgent() {
  const found = useApi<Assistant>("/assistant");
  const [tool, setTool] = useState("");
  const [error, setError] = useState<PortalError>();
  const [busy, setBusy] = useState("");
  const reload = found.reload;
  // What the coding agent does shows here as it does it.
  useEffect(() => {
    const timer = window.setInterval(reload, 2000);
    return () => window.clearInterval(timer);
  }, [reload]);
  const data = found.data;
  const chosen = data?.connect.find((c) => c.id === tool) ?? data?.connect[0];
  const answer = (w: Waiting, allow: boolean) => {
    setBusy(w.folder + w.id);
    setError(undefined);
    send<unknown>("POST", `/assistant/requests/${encodeURIComponent(w.id)}`, { folder: w.folder, allow })
      .then(reload)
      .catch((err: unknown) => err instanceof PortalError && setError(err))
      .finally(() => setBusy(""));
  };
  return (
    <>
      <PageHead
        eyebrow="Worlds"
        title="Set up with your coding agent"
        sub="Ask the coding agent you already use to define a world, its systems, the agents to test and the scenarios. It does the work on this computer, you watch it happen here, and you approve what costs time or money."
      />
      <WorldTabs />
      <ErrorBox error={error ?? found.error} />
      {found.loading && !data && <Loading what="how to connect" />}
      {data && chosen && (
        <div className="grid">
          <div className="wide agent-steps">
            <section className="card step" aria-labelledby="connect-title">
              <span className="num" aria-hidden="true">
                1
              </span>
              <div>
                <h2 id="connect-title">Connect your coding agent</h2>
                <p className="note">
                  It runs on this computer and is given the mirror&rsquo;s own tools. It may create worlds in{" "}
                  <span className="mono">{data.worlds}</span> and nowhere else. The mirror changes nothing in the tool&rsquo;s own settings:
                  you add this yourself.
                </p>
                <div className="tabs wide-tabs" role="tablist" aria-label="Which coding agent">
                  {data.connect.map((c) => (
                    <button key={c.id} type="button" role="tab" aria-selected={c.id === chosen.id} className={c.id === chosen.id ? "on" : ""} onClick={() => setTool(c.id)}>
                      {c.title}
                    </button>
                  ))}
                </div>
                <ol className="plain-steps">
                  {chosen.steps.map((s) => (
                    <li key={s}>{s}</li>
                  ))}
                </ol>
                {chosen.file && (
                  <p className="note">
                    Its settings file: <span className="mono">{chosen.file}</span>
                  </p>
                )}
                <div className="snippet">
                  <pre tabIndex={0} aria-label={`What to add for ${chosen.title}`}>
                    {chosen.snippet}
                  </pre>
                  <Copy text={chosen.snippet} what={`what to add for ${chosen.title}`} />
                </div>
                <p className="note" role="status">
                  {data.connected ? (
                    <>
                      <b className="connected">Connected</b> since {clock(data.connected)}.
                    </>
                  ) : (
                    "No coding agent is connected now. It connects when it starts with this added."
                  )}
                </p>
              </div>
            </section>
            <section className="card step" aria-labelledby="ask-title">
              <span className="num" aria-hidden="true">
                2
              </span>
              <div>
                <h2 id="ask-title">Ask for what you want</h2>
                <p className="note">In your coding agent, in your own words. Three to start from:</p>
                <ul className="asks">
                  {data.asks.map((a, i) => (
                    <li key={a}>
                      <span>{a}</span>
                      <Copy text={a} what={`request ${i + 1}`} />
                    </li>
                  ))}
                </ul>
                <p className="note">
                  Use a session of its own for this. An agent you mean to test must not be the one that set its world up: it would know
                  the test.
                </p>
              </div>
            </section>
            <section className="card step" aria-labelledby="approve-title">
              <span className="num" aria-hidden="true">
                3
              </span>
              <div>
                <h2 id="approve-title">You approve what costs time or money</h2>
                <dl className="facts stacked">
                  <dt>Asked every time</dt>
                  <dd>Building a world or applying changes (minutes of the engine), rehearsing, starting a run (model calls cost money), accepting reduced protections.</dd>
                  <dt>Done without asking</dt>
                  <dd>Reading, defining a world, adding and describing systems, onboarding an agent, writing and checking scenarios. Each is a file you can read and undo.</dd>
                  <dt>Not offered</dt>
                  <dd>Deleting a world, a run or the engine; reading a model key.</dd>
                </dl>
              </div>
            </section>
          </div>
          <aside className="card narrow follows" aria-labelledby="acts-title">
            <h2 id="acts-title">What it has done</h2>
            {data.waiting.length > 0 && (
              <ul className="requests" aria-label="Waiting for you">
                {data.waiting.map((w) => (
                  <li key={w.folder + w.id}>
                    <span className="label">
                      Waiting for you &middot; {w.world} &middot; {clock(w.asked)}
                    </span>
                    <b>{w.what}</b>
                    {w.cost && <span className="note">{w.cost}</span>}
                    <div className="toolbar">
                      <button type="button" className="primary" disabled={busy === w.folder + w.id} onClick={() => answer(w, true)} aria-label={`Approve: ${w.what}`}>
                        Approve
                      </button>
                      <button type="button" disabled={busy === w.folder + w.id} onClick={() => answer(w, false)} aria-label={`Not now: ${w.what}`}>
                        Not now
                      </button>
                    </div>
                  </li>
                ))}
              </ul>
            )}
            {data.acts.length === 0 ? (
              <p className="muted">Nothing yet. What your coding agent does in a world shows here as it does it.</p>
            ) : (
              <ol className="acts" aria-label="What it has done, newest first">
                {data.acts.map((a, i) => (
                  <li key={`${a.at}-${a.world}-${i}`}>
                    <span className="at mono">{clock(a.at)}</span>
                    <span className="what">
                      <b>{a.what}</b>
                      <span className="note">{a.world}</span>
                    </span>
                    {a.state !== "done" && <span className={`tag ${STATES[a.state]?.[1] ?? ""}`}>{STATES[a.state]?.[0] ?? a.state}</span>}
                  </li>
                ))}
              </ol>
            )}
            <p className="note">
              Each world keeps this record in its own folder, in <span className="mono">.mirror/operator.log</span>. From a terminal:{" "}
              <code>mirror mcp approvals</code>.
            </p>
          </aside>
        </div>
      )}
    </>
  );
}
