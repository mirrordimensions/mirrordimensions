// SPDX-License-Identifier: Apache-2.0
// A world being created or rebuilt: each stage, and each step the work has reported. The
// page reads the job the portal keeps, so it can be left and come back to at any time.

import { useEffect, useRef, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { PortalError, send } from "../api";
import { stageStates, useProgress } from "../progress";
import type { BuildJob, WorldProgress as Progress } from "../types";
import { ErrorBox, Loading, PageHead } from "../ui";
import { WorldTabs } from "./Worlds";

const STATE_WORDS = { done: "Done", kept: "Kept", running: "Running", waiting: "Waiting" } as const;

function title(p: Progress): string {
  if (p.running) return `${p.what === "Applying the changes" ? "Rebuilding" : "Creating"} ${p.name}`;
  if (p.error || p.failed) return `${p.name} is not finished`;
  if (p.finished || p.last_stage >= p.stages.length) return `${p.name} is ready`;
  if (p.last_stage > 0) return `${p.name} is not finished`;
  return `${p.name} has not been created`;
}

function who(p: Progress): string {
  if (p.source === "portal" && p.running)
    return "Started from this portal. It keeps going if you leave this page or close the browser, and stops if the portal is stopped.";
  if (p.source === "elsewhere")
    return "Another mirror process is building this world, most likely mirror world create or mirror build in a terminal. This page shows each stage as that process finishes it; its own output has the detail.";
  if (p.source === "portal") return "The last job started from this portal.";
  return "Nothing is being created or rebuilt now.";
}

export function WorldProgress() {
  const { progress: p, reload } = useProgress(1500, 5000);
  const navigate = useNavigate();
  const [error, setError] = useState<PortalError>();
  const wasRunning = useRef(false);
  const [ended, setEnded] = useState(false);
  const [starting, setStarting] = useState(false);
  useEffect(() => {
    if (p?.running) wasRunning.current = true;
    else if (p && wasRunning.current) setEnded(true);
  }, [p]);

  if (!p)
    return (
      <>
        <PageHead eyebrow="Worlds" title="Progress" />
        <WorldTabs />
        <Loading what="progress" />
      </>
    );
  const states = stageStates(p);
  const detail = p.steps.filter((s) => !/^\d+\. /.test(s));
  const ready = !p.running && !p.error && !p.failed && (p.finished || p.last_stage >= p.stages.length);
  const unfinished = !p.running && !ready && (p.last_stage > 0 || p.error || p.failed);
  const build = (resume: boolean) => {
    setError(undefined);
    setStarting(true);
    send<BuildJob>("POST", "/world/build", { resume })
      .then(reload)
      .catch((err: unknown) => err instanceof PortalError && setError(err))
      .finally(() => setStarting(false));
  };
  return (
    <>
      <PageHead
        eyebrow={
          <>
            <Link to="/worlds">Worlds</Link> / Progress
          </>
        }
        title={title(p)}
        sub={who(p)}
      />
      <WorldTabs />
      <section className="card" aria-labelledby="stages-title">
        <h2 id="stages-title">Stages</h2>
        <p className="note mono">{p.folder}</p>
        <ol className="stages" aria-label="Creation stages">
          {p.stages.map((name, i) => {
            const state = states[i] ?? "waiting";
            return (
              <li key={name}>
                <span className={`tag ${state === "done" ? "good" : ""}`}>{STATE_WORDS[state]}</span> {i + 1}. {name}
              </li>
            );
          })}
        </ol>
        <p role="status" className="note">
          {p.running
            ? p.source === "elsewhere" && !states.includes("running")
              ? "Working. The first stage shows here when it finishes."
              : "Working. This takes a few minutes."
            : ended && ready
              ? "Finished."
              : ""}
        </p>
        {states.includes("kept") && <p className="note">Kept: the stage was already in place and the changes did not affect it.</p>}
        <ErrorBox error={error ?? (p.error ? new PortalError(500, p.error) : undefined)} />
        {!p.error && p.failed && !p.running && (
          <p className="note" role="status">
            The last attempt stopped at {p.failed.replace(/\.$/, "")}.
          </p>
        )}
        {ready && p.current && (
          <div className="toolbar">
            <button type="button" className="primary" onClick={() => void navigate("/environment")}>
              Open the environment map
            </button>
            <button type="button" onClick={() => void navigate("/agents/new")}>
              Onboard an agent
            </button>
          </div>
        )}
        {unfinished && p.current && (
          <div className="toolbar">
            <button type="button" className="primary" disabled={starting} onClick={() => build(true)}>
              Resume from stage {Math.min(p.last_stage + 1, p.stages.length)}
            </button>
            <button type="button" disabled={starting} onClick={() => build(false)}>
              Start over
            </button>
          </div>
        )}
        {!p.running && !p.current && (
          <p className="note">
            The portal serves another world now. <Link to="/worlds">Switch to {p.name}</Link> to see it or to build it.
          </p>
        )}
        {!p.running && !ready && !unfinished && p.current && (
          <p className="note">
            Nothing has been built for this world yet. <Link to="/worlds/new">Define a new world</Link>, or build this one with{" "}
            <code>mirror world create</code>.
          </p>
        )}
      </section>
      {detail.length > 0 && (
        <section className="card" aria-labelledby="detail-title">
          <h2 id="detail-title">What it reported</h2>
          <div role="log" aria-label="Steps reported">
            <ol className="build-steps">
              {detail.map((s, i) => (
                <li key={i}>{s}</li>
              ))}
            </ol>
          </div>
        </section>
      )}
    </>
  );
}
