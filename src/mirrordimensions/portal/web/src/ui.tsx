// SPDX-License-Identifier: Apache-2.0
// Shared pieces: the page header, errors, and the words every status is shown with.

import { Component, type ErrorInfo, type ReactNode } from "react";
import { reportFault } from "./faults";
import type { PortalError } from "./api";

export function PageHead(props: { eyebrow?: ReactNode; title: ReactNode; sub?: ReactNode; children?: ReactNode }) {
  return (
    <header className="page-head">
      <div className="titles">
        {props.eyebrow !== undefined && <div className="eyebrow">{props.eyebrow}</div>}
        <h1>{props.title}</h1>
        {props.sub !== undefined && <p className="sub">{props.sub}</p>}
      </div>
      {props.children}
    </header>
  );
}

export function ErrorBox({ error }: { error: PortalError | undefined }) {
  if (!error) return null;
  return (
    <div className="error" role="alert">
      <p>
        <b>{error.detail.what}</b>
      </p>
      {error.detail.why && <p>{error.detail.why}</p>}
      {error.detail.fix && <p>{error.detail.fix}</p>}
    </div>
  );
}

export function Loading({ what }: { what: string }) {
  return (
    <p className="muted" role="status">
      Loading {what}…
    </p>
  );
}

const STATUS_WORDS: Record<string, [string, "good" | "bad" | ""]> = {
  passed: ["Passed", "good"],
  failed: ["Failed", "bad"],
  errored: ["Errored", "bad"],
  stopped: ["Stopped", ""],
  running: ["Running", ""],
  unfinished: ["Did not finish", "bad"],
};

export function RunStatus({ status, coverage }: { status: string; coverage?: string }) {
  if (coverage === "incomplete") return <span className="tag bad">Not usable</span>;
  const [word, tone] = STATUS_WORDS[status] ?? [status, ""];
  return <span className={`tag ${tone}`}>{status === "running" ? <span className="live-dot">{word}</span> : word}</span>;
}

export function coverageWords(coverage: string): string {
  switch (coverage) {
    case "complete":
      return "Complete";
    case "incomplete":
      return "Incomplete";
    case "pending":
      return "Not yet";
    default:
      return "Not recorded";
  }
}

export const VISIBILITY_WORDS: Record<string, [string, string]> = {
  granted: ["Granted", "listed and usable"],
  denied: ["Denied", "visible, access refused"],
  present: ["Present", "running, not in the agent's tools"],
  absent: ["Absent", "not in the mirror"],
};

export function capitalize(text: string): string {
  return text ? text[0]!.toUpperCase() + text.slice(1) : text;
}

/** A wizard's steps: each one already reached can be revisited. */
export function Steps(props: { steps: string[]; current: number; reached: number; onGo: (n: number) => void; label: string }) {
  return (
    <nav aria-label={props.label}>
      <ol className="steps">
        {props.steps.map((s, i) => {
          const n = i + 1;
          return (
            <li key={s}>
              <button
                type="button"
                className={n === props.current ? "now" : n <= props.reached ? "done" : ""}
                aria-current={n === props.current ? "step" : undefined}
                disabled={n > props.reached}
                onClick={() => props.onGo(n)}
              >
                {n}. {s}
              </button>
            </li>
          );
        })}
      </ol>
    </nav>
  );
}

/** A screen that fails to draw says so and offers to draw it again, and the menu stays:
 * without this, one fault in one screen leaves the whole portal blank. */
export class ScreenGuard extends Component<{ children: ReactNode }, { failed: string | null }> {
  state: { failed: string | null } = { failed: null };

  static getDerivedStateFromError(error: unknown): { failed: string } {
    return { failed: error instanceof Error ? error.message : String(error) };
  }

  componentDidCatch(error: unknown, info: ErrorInfo): void {
    reportFault("screen", error, info.componentStack ?? "");
  }

  render(): ReactNode {
    if (this.state.failed === null) return this.props.children;
    return (
      <section className="notice" role="alert" aria-label="This screen could not be shown">
        <p>
          <b>This screen could not be shown.</b> Nothing was changed in the world. The fault is the portal&rsquo;s own, and is
          recorded in the world&rsquo;s folder, in <span className="mono">.mirror/portal-faults.log</span>.
        </p>
        <p className="note mono">{this.state.failed}</p>
        <div className="toolbar">
          <button type="button" className="primary" onClick={() => this.setState({ failed: null })}>
            Show it again
          </button>
        </div>
      </section>
    );
  }
}
