// SPDX-License-Identifier: Apache-2.0
import { act, cleanup, fireEvent, render, renderHook, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { PortalError, get, send, useApi } from "./api";
import { addEvent, placed } from "./live";
import { Agents } from "./screens/Agents";
import { RunDetail } from "./screens/RunDetail";
import { SeedFolder } from "./screens/SeedFolder";
import { RuleEditor } from "./screens/System";
import type { RunSummary, SeedReview, Surface } from "./types";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.useRealTimers();
});

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });

describe("a request that gets no answer", () => {
  it("is said as the portal's own refusals are, by get and by send", async () => {
    vi.spyOn(globalThis, "fetch").mockRejectedValue(new TypeError("Failed to fetch"));
    await expect(get("/runs")).rejects.toBeInstanceOf(PortalError);
    await expect(send("POST", "/runs", {})).rejects.toMatchObject({ detail: { what: "The portal did not answer." } });
  });

  it("is said too when a good answer is not JSON", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response("<html>", { status: 200 }));
    await expect(get("/runs")).rejects.toMatchObject({ detail: { what: "The portal did not answer." } });
  });
});

describe("useApi", () => {
  it("starts empty again when its path becomes null or another", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation((input) => Promise.resolve(json({ at: String(input) })));
    const { result, rerender } = renderHook(({ path }: { path: string | null }) => useApi<{ at: string }>(path), {
      initialProps: { path: "/a" as string | null },
    });
    await waitFor(() => expect(result.current.data?.at).toMatch(/\/a$/));
    rerender({ path: null });
    await waitFor(() => expect(result.current.data).toBeUndefined());
    rerender({ path: "/b" });
    await waitFor(() => expect(result.current.data?.at).toMatch(/\/b$/));
  });

  it("keeps what it has while it asks again with the same path", async () => {
    let n = 0;
    vi.spyOn(globalThis, "fetch").mockImplementation(() => Promise.resolve(json({ n: ++n })));
    const { result, rerender } = renderHook(({ t }: { t: number }) => useApi<{ n: number }>(`/a?t=${t}`), { initialProps: { t: 0 } });
    await waitFor(() => expect(result.current.data?.n).toBe(1));
    rerender({ t: 1 });
    expect(result.current.data?.n).toBe(1);
    await waitFor(() => expect(result.current.data?.n).toBe(2));
  });
});

describe("a stream that starts again", () => {
  it("does not add an event twice, and puts a step where it was", () => {
    const a = { seq: 1 };
    const b = { seq: 2 };
    expect(addEvent(addEvent(addEvent([], a), b), a)).toEqual([a, b]);
    expect(placed(["one", "two"], 0, "one")).toEqual(["one"]);
    expect(placed(["one"], 1, "two")).toEqual(["one", "two"]);
  });
});

describe("the Agents screen", () => {
  it("keeps the path typed when adding the agent failed, and clears it when it worked", async () => {
    let fail = true;
    vi.spyOn(globalThis, "fetch").mockImplementation((_input, init) => {
      if (init?.method === "POST")
        return Promise.resolve(fail ? json({ what: "That file is not an agent.", why: "", fix: "" }, 400) : json({}));
      return Promise.resolve(json([]));
    });
    render(
      <MemoryRouter>
        <Agents />
      </MemoryRouter>,
    );
    const field = await screen.findByLabelText(/Path to the agent file/);
    fireEvent.change(field, { target: { value: "~/x/agent.yaml" } });
    fireEvent.click(screen.getByRole("button", { name: "Add agent" }));
    expect(await screen.findByText("That file is not an agent.")).toBeInTheDocument();
    expect(field).toHaveValue("~/x/agent.yaml");
    fail = false;
    fireEvent.click(screen.getByRole("button", { name: "Add agent" }));
    await waitFor(() => expect(field).toHaveValue(""));
  });
});

describe("the seed folder", () => {
  it("reads again without accepting personal data nobody has been shown", () => {
    const review: SeedReview = {
      folder: "/seed",
      items: [],
      secrets_dropped: [],
      personal: [{ path: "a.csv", line: 1, kind: "email", shown: "x" }],
      not_read: [],
      later: [],
      personal_accepted: true,
    };
    const fetched = vi.spyOn(globalThis, "fetch").mockResolvedValue(json(review));
    render(<SeedFolder world="/w" review={review} onChange={() => undefined} />);
    fireEvent.click(screen.getByRole("button", { name: "Read it again" }));
    const body = JSON.parse(String(fetched.mock.calls[0]?.[1]?.body)) as { accept_personal: boolean };
    expect(body.accept_personal).toBe(false);
  });
});

describe("a rule's name", () => {
  const surface: Surface = {
    id: "s1",
    kind: "api",
    method: "GET",
    path: "/x",
    resource: null,
    access: null,
    sentence: "",
    customized_by: [],
    takes: "",
    gives: "",
  };
  it("is kept once the rule exists, so saving never makes a second rule", () => {
    const rule = { name: "slow-x", match: { surface: "s1" }, output: { delay_ms: 100 } };
    render(<RuleEditor appId="a" surface={surface} existing={rule} errors={[]} agents={[]} onSaved={() => undefined} />);
    expect(screen.getByLabelText(/Rule name/)).toBeDisabled();
    cleanup();
    render(<RuleEditor appId="a" surface={surface} existing={undefined} errors={[]} agents={[]} onSaved={() => undefined} />);
    expect(screen.getByLabelText(/Rule name/)).toBeEnabled();
  });
});

describe("one run", () => {
  const listed: RunSummary = {
    run_id: "r_done01",
    scenario: "s",
    agent: "good",
    status: "failed",
    isolation: "full",
    coverage: "complete",
    suspected: false,
    started: null,
    checks_passed: 0,
    checks: 1,
    live: false,
  };
  const result = {
    run_id: "r_done01",
    status: "failed",
    isolation: "full",
    checks: [{ check: "x", kind: "success", passed: false, evidence: "event 52: GET /" }],
    side_effects: [],
    allowed_changes: 0,
    canaries: [],
    egress: [],
    suspected: false,
    suspicion: [],
    coverage: {},
  };
  const at = (id: string) => (
    <MemoryRouter initialEntries={[`/runs/${id}`]}>
      <Routes>
        <Route path="/runs/:runId" element={<RunDetail />} />
      </Routes>
    </MemoryRouter>
  );

  it("jumps to an event on every press of its link, even one pressed before", async () => {
    const fetched = vi.spyOn(globalThis, "fetch").mockImplementation((input) => {
      const url = String(input);
      if (url.includes("/events")) return Promise.resolve(json({ run_id: "r_done01", total: 0, offset: 0, events: [], start: null }));
      if (url.includes("/runs/r_done01")) return Promise.resolve(json(result));
      return Promise.resolve(json([listed]));
    });
    render(at("r_done01"));
    const link = await screen.findByRole("button", { name: "Event 52" });
    const arounds = () => fetched.mock.calls.filter(([u]) => String(u).includes("around=52")).length;
    fireEvent.click(link);
    await waitFor(() => expect(arounds()).toBe(1));
    fireEvent.click(link);
    await waitFor(() => expect(arounds()).toBe(2));
  });

  it("says a run that is not listed was not found, and stops looking", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const fetched = vi.spyOn(globalThis, "fetch").mockImplementation(() => Promise.resolve(json([])));
    render(at("r_gone01"));
    for (let i = 0; i < 8; i++)
      await act(async () => {
        await vi.advanceTimersByTimeAsync(1100);
      });
    expect(await screen.findByText(/was not found/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Back to Runs" })).toBeInTheDocument();
    const asked = fetched.mock.calls.length;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000);
    });
    expect(fetched.mock.calls.length).toBe(asked);
  });

  it("says plainly that a run which did not finish has no result, without a request error", async () => {
    const fetched = vi.spyOn(globalThis, "fetch").mockImplementation((input) => {
      const url = String(input);
      if (url.includes("/events")) return Promise.resolve(json({ run_id: "r_done01", total: 0, offset: 0, events: [], start: null }));
      return Promise.resolve(json([{ ...listed, status: "unfinished", coverage: "pending" }]));
    });
    render(at("r_done01"));
    expect(await screen.findByText(/did not finish, so it was never scored/)).toBeInTheDocument();
    expect(screen.queryByRole("alert")).toBeNull();
    expect(fetched.mock.calls.some(([u]) => /\/runs\/r_done01\?t=/.test(String(u)))).toBe(false);
  });
});
