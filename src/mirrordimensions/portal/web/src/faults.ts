// SPDX-License-Identifier: Apache-2.0
// A fault in one of the portal's own pages is kept in the world's folder
// (.mirror/portal-faults.log), so its owner can see what failed. It goes nowhere else.

import { API } from "./api";

const MOST = 8; // per page load: a fault that repeats is not written a hundred times
let sent = 0;

export type FaultKind = "screen" | "error" | "promise";

export function reportFault(kind: FaultKind, error: unknown, detail = ""): void {
  if (sent >= MOST) return;
  sent += 1;
  const message = error instanceof Error ? error.message : String(error);
  const where = detail || (error instanceof Error ? (error.stack ?? "") : "");
  void fetch(`${API}/faults`, {
    method: "POST",
    credentials: "same-origin",
    headers: { "X-Mirror-Portal": "1", "Content-Type": "application/json" },
    body: JSON.stringify({
      kind,
      screen: window.location.pathname.slice(0, 200),
      message: message.slice(0, 500),
      detail: where.slice(0, 4000),
    }),
  }).catch(() => undefined); // reporting a fault must never be a second one
}

/** Faults outside drawing a screen: in a handler, or in a promise nobody waited for. */
export function watchForFaults(): void {
  window.addEventListener("error", (e) => reportFault("error", e.error ?? e.message));
  window.addEventListener("unhandledrejection", (e) => reportFault("promise", e.reason));
}
