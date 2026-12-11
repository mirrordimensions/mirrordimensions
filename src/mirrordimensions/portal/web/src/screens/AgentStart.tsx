// SPDX-License-Identifier: Apache-2.0
// Where onboarding starts: where the agent runs, which agent program it is, and what job
// it does. Three separate choices; none is tied to one maker's agent. A program on this
// computer is listed first, by its name and version, which is all that is read of it.

import { useState } from "react";
import { PortalError, send, useApi } from "../api";
import type { AgentConnection, ProgramChoices } from "../types";
import { ErrorBox } from "../ui";

export type Where = "sealed" | "desktop" | "own";
const OTHER = "other";

export interface StartBody {
  name: string;
  program: string | null;
  where: "sealed" | "desktop";
  job: string;
  brief: string | null;
  install: string | null;
  run: string | null;
  provider: string | null;
  accepted: boolean;
  terms: boolean;
}

export function AgentStart({
  name,
  children,
  onStart,
}: {
  name: string;
  children: React.ReactNode;
  onStart: (body: StartBody) => void;
}) {
  const choices = useApi<ProgramChoices>("/agents/programs");
  const [where, setWhere] = useState<Where>("sealed");
  const [program, setProgram] = useState("");
  const [job, setJob] = useState("engineer");
  const [briefs, setBriefs] = useState<Record<string, string>>({});
  const [install, setInstall] = useState("");
  const [run, setRun] = useState("");
  const [provider, setProvider] = useState("anthropic");
  const [accepted, setAccepted] = useState(false);
  const [terms, setTerms] = useState(false);
  const data = choices.data;
  const listed = (data?.programs ?? []).filter((p) =>
    where === "desktop" ? p.desktop !== null : true,
  );
  const chosen = listed.find((p) => p.id === program);
  const brief = briefs[job] ?? data?.briefs[job] ?? "";
  const jobs = data?.jobs ?? [];
  const noRecipe = where === "sealed" && chosen && chosen.sealed === null;
  const closed = where === "sealed" ? (chosen?.closed ?? null) : null;
  const ready =
    name.trim() !== "" &&
    (where === "own" ||
      (where === "desktop" && program !== "" && accepted) ||
      (where === "sealed" &&
        program !== "" &&
        !noRecipe &&
        (closed === null || terms) &&
        (program !== OTHER || (install.trim() !== "" && run.trim() !== "")) &&
        brief.trim() !== "" &&
        (jobs.find((j) => j.id === job)?.available ?? false)));
  return (
    <form
      onSubmit={(e) => {
        e.preventDefault();
        if (!ready) return;
        onStart({
          name: name.trim(),
          program: where === "own" ? null : program,
          where: where === "desktop" ? "desktop" : "sealed",
          job,
          brief: where === "sealed" ? brief : null,
          install: program === OTHER ? install.trim() : null,
          run: program === OTHER ? run.trim() : null,
          provider: program === OTHER ? provider : null,
          accepted: where === "desktop" && accepted,
          terms: closed !== null && terms,
        });
      }}
    >
      <h2 id="name-title">Where does it run?</h2>
      <div className="options" role="radiogroup" aria-label="Where it runs">
        {(
          [
            [
              "sealed",
              "Inside the world",
              "A command-line agent, sealed in. The mirror writes its image's files; nothing to fill in. Strongest containment, fullest record. Recommended. It cannot use your sign-in in there: its model calls need an API key, which the mirror holds outside the world.",
            ],
            [
              "desktop",
              "A desktop app on this computer",
              "The app stays where it is, signed in as you are now: no API key is needed. It reaches the world through an MCP server opened to it. Reduced protections.",
            ],
            [
              "own",
              "I have its image, or it runs elsewhere",
              "Your own container image or a folder with its Dockerfile, a browser agent, or an agent on its vendor's platform.",
            ],
          ] as const
        ).map(([value, title, meta]) => (
          <label key={value} className="option">
            <input
              type="radio"
              name="where"
              checked={where === value}
              onChange={() => {
                setWhere(value);
                setProgram("");
              }}
            />
            <span>
              <b>{title}</b>
              <span className="meta">{meta}</span>
            </span>
          </label>
        ))}
      </div>
      {where === "desktop" && data ? (
        <div className="notice" role="note" aria-label="Reduced protections">
          <p>{data.notice}</p>
          <label>
            <input
              type="checkbox"
              checked={accepted}
              onChange={(e) => setAccepted(e.target.checked)}
            />{" "}
            I accept these reduced protections for this agent
          </label>
        </div>
      ) : null}
      {where !== "own" && (
        <>
          <h2>Which one?</h2>
          <div
            className="options program-choice"
            role="radiogroup"
            aria-label="Which agent program"
          >
            {listed.map((p) => {
              const status = where === "desktop" ? p.desktop : p.sealed;
              return (
                <label key={p.id} className="option">
                  <input
                    type="radio"
                    name="program"
                    checked={program === p.id}
                    onChange={() => {
                      setProgram(p.id);
                      setTerms(false);
                    }}
                  />
                  <span>
                    <b>
                      {where === "desktop"
                        ? p.desktop_title || p.title
                        : p.title}
                    </b>{" "}
                    <span className="muted">{p.maker}</span>
                    {where === "sealed" && p.closed ? (
                      <span className="muted"> · closed source</span>
                    ) : null}
                    <span className="meta">
                      {p.found
                        ? `On this computer: ${p.found}. `
                        : "Not found on this computer. "}
                      {status
                        ? `${capital(data?.words[status] ?? status)}.`
                        : p.note ||
                          "No recipe yet: its command line has no documentation to write one from. Choose Something else and give its commands."}
                      {where === "sealed" && p.sealed_note
                        ? ` ${p.sealed_note}`
                        : ""}
                    </span>
                    {where === "sealed" && p.sealed ? (
                      <span className="meta such">
                        {p.route
                          ? `Its model: this world's route ${p.route}.`
                          : `Its model: needs ${needs(p.providers, data?.providers ?? {})}. ${
                              data?.has_routes
                                ? "This world's model route does not serve that"
                                : "This world has no model route yet"
                            }: you add one at step 2, Model.`}
                      </span>
                    ) : null}
                  </span>
                </label>
              );
            })}
            {where === "sealed" && (
              <label className="option">
                <input
                  type="radio"
                  name="program"
                  checked={program === OTHER}
                  onChange={() => setProgram(OTHER)}
                />
                <span>
                  <b>Something else</b>
                  <span className="meta">
                    Any command-line agent: give the command that installs it
                    and the command that starts it.
                  </span>
                </span>
              </label>
            )}
          </div>
          {closed && chosen ? (
            <div className="notice" role="note" aria-label="Its maker's terms">
              <p>
                {chosen.title} is not open source. {closed.licence} It is built
                on your own engine, with your own account and key, under its
                maker&apos;s terms, which you accept yourself. Its image is
                never pushed or shared.
              </p>
              <ul>
                {closed.terms.map((t) => (
                  <li key={t.url}>
                    <a href={t.url} target="_blank" rel="noreferrer">
                      {t.title}
                    </a>{" "}
                    <span className="muted">
                      {t.read
                        ? `read by the project ${t.read}`
                        : "the project could not read it"}
                    </span>
                  </li>
                ))}
              </ul>
              <p>Training: {closed.training}</p>
              <p>Publishing results: {closed.publishing}</p>
              {closed.note ? <p>{closed.note}</p> : null}
              <p className="muted">This is not legal advice.</p>
              <label>
                <input
                  type="checkbox"
                  checked={terms}
                  onChange={(e) => setTerms(e.target.checked)}
                />{" "}
                I accept {chosen.maker}&apos;s terms for {chosen.title}
              </label>
            </div>
          ) : null}
        </>
      )}
      {where === "sealed" && program === OTHER && (
        <>
          <label className="field">
            The command that installs it in its image
            <input
              type="text"
              value={install}
              onChange={(e) => setInstall(e.target.value)}
              placeholder='npm install -g --prefix /opt/tools "your-agent@3.1.0"'
            />
          </label>
          <label className="field">
            The command that starts it on its brief, unattended
            <input
              type="text"
              value={run}
              onChange={(e) => setRun(e.target.value)}
              placeholder='exec your-agent --yes "$(cat "$ASSIST_BRIEF")"'
            />
          </label>
          <label className="field">
            Whose API its model calls use
            <select
              value={provider}
              onChange={(e) => setProvider(e.target.value)}
            >
              <option value="anthropic">Anthropic</option>
              <option value="openai">OpenAI</option>
              <option value="gemini">Google Gemini</option>
            </select>
          </label>
        </>
      )}
      {where === "sealed" && program !== "" && !noRecipe && (
        <>
          <h2>What is its job?</h2>
          <div className="options" role="radiogroup" aria-label="Its job">
            {jobs.map((j) => (
              <label key={j.id} className="option">
                <input
                  type="radio"
                  name="job"
                  checked={job === j.id}
                  disabled={!j.available}
                  onChange={() => setJob(j.id)}
                />
                <span>
                  <b>{j.label}</b>
                  <span className="meta">{j.summary}</span>
                  {j.missing ? (
                    <span className="meta such">{j.missing}</span>
                  ) : null}
                </span>
              </label>
            ))}
          </div>
          <label className="field">
            What it is told each time work arrives. Change it as you like.
            <textarea
              rows={8}
              value={brief}
              onChange={(e) => setBriefs({ ...briefs, [job]: e.target.value })}
              placeholder="You are working as…"
            />
          </label>
        </>
      )}
      <h2>What is it called?</h2>
      {children}
      <div className="toolbar">
        <button type="submit" className="primary" disabled={!ready}>
          Start
        </button>
      </div>
    </form>
  );
}

function needs(providers: string[], names: Record<string, string>): string {
  const said = providers.map((p) => names[p] ?? p);
  return said.length > 1
    ? `${said.slice(0, -1).join(", ")} or ${said[said.length - 1]}`
    : `${said[0] ?? "a model"}`;
}

function capital(text: string): string {
  return text.charAt(0).toUpperCase() + text.slice(1);
}

// For a desktop app: open one of the world's MCP servers to it, and show what to add to
// the app. The mirror changes nothing in the app's own settings.
export function ConnectApp({
  name,
  servers,
}: {
  name: string;
  servers: string[];
}) {
  const [app, setApp] = useState(servers[0] ?? "");
  const [link, setLink] = useState<AgentConnection>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<PortalError>();
  const [copied, setCopied] = useState(false);
  return (
    <section className="card setup" aria-label="Connect the app">
      <h3>Connect the app</h3>
      <p>
        The app reaches this world through one of its MCP servers. Opening it
        needs the world to be up; nothing is opened to any network.
      </p>
      <div className="toolbar">
        <label className="field">
          MCP server
          <select value={app} onChange={(e) => setApp(e.target.value)}>
            {servers.map((s) => (
              <option key={s} value={s}>
                {s}
              </option>
            ))}
          </select>
        </label>
        <button
          type="button"
          disabled={busy || !app}
          onClick={() => {
            setBusy(true);
            setError(undefined);
            send<AgentConnection>(
              "POST",
              `/agents/${encodeURIComponent(name)}/open`,
              { app },
            )
              .then(setLink)
              .catch(
                (err: unknown) => err instanceof PortalError && setError(err),
              )
              .finally(() => setBusy(false));
          }}
        >
          {busy ? "Opening…" : "Open it to the app"}
        </button>
      </div>
      <ErrorBox error={error} />
      {link && (
        <>
          <ol>
            {link.steps.map((s) => (
              <li key={s}>{s}</li>
            ))}
            <li>
              Start a run below, then give {link.title} the work yourself: the
              mirror cannot start an app on your computer.
            </li>
          </ol>
          {link.file && (
            <p>
              File: <code>{link.file}</code>
            </p>
          )}
          <pre aria-label="What to add">{link.snippet}</pre>
          <button
            type="button"
            onClick={() => {
              void navigator.clipboard?.writeText(link.snippet);
              setCopied(true);
            }}
          >
            {copied ? "Copied" : "Copy"}
          </button>
        </>
      )}
    </section>
  );
}
