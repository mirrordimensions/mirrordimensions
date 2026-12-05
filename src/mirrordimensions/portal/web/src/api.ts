// SPDX-License-Identifier: Apache-2.0
// Calls to /api/v1. The session cookie set when the portal's address was opened is sent
// automatically; changes also carry X-Mirror-Portal, which the server requires.

import { useCallback, useEffect, useRef, useState } from "react";
import type { ApiError } from "./types";

export const API = "/api/v1";

export class PortalError extends Error {
  constructor(
    public readonly status: number,
    public readonly detail: ApiError,
  ) {
    super(detail.what);
  }
}

/** Whatever went wrong on the way (the portal stopped, an answer that is not JSON), said as
 *  a refusal is, so every screen shows it as it shows the portal's own. */
function unreachable(err: unknown): PortalError {
  if (err instanceof PortalError) return err;
  return new PortalError(0, {
    what: "The portal did not answer.",
    why: err instanceof Error ? err.message : String(err),
    fix: "Check that mirror portal is still running in its terminal, then try again.",
  });
}

async function parse<T>(response: Response): Promise<T> {
  if (response.status === 204) return null as T; // nothing to say: done
  if (response.ok) {
    try {
      return (await response.json()) as T;
    } catch (err) {
      throw unreachable(err);
    }
  }
  let detail: ApiError = {
    what: `The portal answered ${response.status}.`,
    why: "",
    fix: "",
  };
  try {
    detail = (await response.json()) as ApiError;
  } catch {
    // not JSON: keep the generic message
  }
  throw new PortalError(response.status, detail);
}

export async function get<T>(path: string): Promise<T> {
  let response: Response;
  try {
    response = await fetch(API + path, { credentials: "same-origin" });
  } catch (err) {
    throw unreachable(err);
  }
  return parse<T>(response);
}

export async function send<T>(
  method: "POST" | "PUT" | "PATCH" | "DELETE",
  path: string,
  body?: unknown,
): Promise<T> {
  let response: Response;
  try {
    response = await fetch(API + path, {
      method,
      credentials: "same-origin",
      headers: {
        "X-Mirror-Portal": "1",
        ...(body === undefined ? {} : { "Content-Type": "application/json" }),
      },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch (err) {
    throw unreachable(err);
  }
  return parse<T>(response);
}

export interface Loaded<T> {
  data: T | undefined;
  error: PortalError | undefined;
  loading: boolean;
  reload: () => void;
}

/** Load a path, and again whenever `reload` is called or the path changes. */
export function useApi<T>(path: string | null): Loaded<T> {
  const [data, setData] = useState<T>();
  const [error, setError] = useState<PortalError>();
  const [loading, setLoading] = useState(path !== null);
  const [tick, setTick] = useState(0);
  const reload = useCallback(() => setTick((t) => t + 1), []);
  // What was loaded belongs to the path it came from: another path (or none) starts empty.
  // The `t` counter some paths carry is only a way to ask again, so it is not another path.
  const seen = useRef<string | null | undefined>(undefined);
  useEffect(() => {
    const key = path === null ? null : path.replace(/([?&])t=\d+&?/, "$1").replace(/[?&]$/, "");
    if (seen.current !== key) {
      seen.current = key;
      setData(undefined);
      setError(undefined);
    }
    if (path === null) {
      setLoading(false);
      return;
    }
    let live = true;
    setLoading(true);
    get<T>(path)
      .then((value) => {
        if (live) {
          setData(value);
          setError(undefined);
        }
      })
      .catch((err: unknown) => {
        if (live)
          setError(unreachable(err));
      })
      .finally(() => {
        if (live) setLoading(false);
      });
    return () => {
      live = false;
    };
  }, [path, tick]);
  return { data, error, loading, reload };
}
