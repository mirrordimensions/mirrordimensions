// SPDX-License-Identifier: Apache-2.0
// A world being created or rebuilt, wherever it was started: the portal keeps the job and
// its steps, so any page can show it and a page that was left can be returned to.

import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { get } from "./api";
import type { WorldProgress } from "./types";

export type StageState = "done" | "kept" | "running" | "waiting";

/** The stage numbers a job's steps report as finished ("3. Start each system"). */
function finished(steps: string[]): number[] {
  return steps.flatMap((s) => {
    const found = /^(\d+)\. /.exec(s);
    return found ? [Number(found[1])] : [];
  });
}

/** Where each stage stands. A job started in the portal says so in its steps; a world held
 *  by another process is read from the last stage its folder records. A stage before the
 *  one a rebuild started from was kept as it was. */
export function stageStates(p: WorldProgress): StageState[] {
  const count = p.stages.length;
  const done = new Set<number>();
  let first = 1;
  if (p.source === "portal") {
    finished(p.steps).forEach((n) => done.add(n));
    const from = p.steps.map((s) => /from stage (\d+)/.exec(s)).find(Boolean);
    first = done.size ? Math.min(...done) : from ? Number(from[1]) : 1;
    if (p.finished) for (let n = first; n <= count; n++) done.add(n);
  } else {
    // A rebuild keeps the old record until its first stage ends: nothing is known till then.
    if (p.running && p.last_stage >= count) return p.stages.map(() => "waiting");
    for (let n = 1; n <= p.last_stage; n++) done.add(n);
  }
  const next = done.size ? Math.max(...done) + 1 : first;
  return p.stages.map((_, i) => {
    const n = i + 1;
    if (done.has(n)) return "done";
    if (p.source === "portal" && n < first) return "kept";
    if (p.running && n === next) return "running";
    return "waiting";
  });
}

/** One line for the work under way: "Stage 3 of 8". */
export function stageLine(p: WorldProgress): string {
  const states = stageStates(p);
  const at = states.indexOf("running");
  return at < 0 ? "Working" : `Stage ${at + 1} of ${states.length}`;
}

/** The progress, asked again every `every` ms while something runs, and every `idle` ms
 *  otherwise (0: once). A page keeps what it last heard if the portal does not answer. */
export function useProgress(every = 1500, idle = 0): { progress: WorldProgress | undefined; reload: () => void } {
  const [progress, setProgress] = useState<WorldProgress>();
  const [tick, setTick] = useState(0);
  const running = progress?.running ?? false;
  useEffect(() => {
    let live = true;
    const ask = () =>
      get<WorldProgress>("/worlds/progress")
        .then((p) => live && p && Array.isArray(p.stages) && setProgress(p))
        .catch(() => undefined);
    void ask();
    const wait = running ? every : idle;
    const timer = wait ? window.setInterval(() => void ask(), wait) : undefined;
    return () => {
      live = false;
      if (timer) window.clearInterval(timer);
    };
  }, [running, every, idle, tick]);
  return { progress, reload: () => setTick((t) => t + 1) };
}

/** In the sidebar, on every page: what is being built, and the way back to its progress. */
export function ProgressLink() {
  const { progress } = useProgress(3000, 15000);
  if (!progress?.running) return null;
  return (
    <Link className="building" to="/worlds/progress">
      <span className="label">{progress.what === "Applying the changes" ? "Rebuilding" : "Creating"}</span>
      <b>{progress.name}</b>
      <span>{stageLine(progress)} · See progress</span>
    </Link>
  );
}
