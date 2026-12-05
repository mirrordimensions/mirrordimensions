// SPDX-License-Identifier: Apache-2.0
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { Commands } from "./screens/Commands";
import { UseCases } from "./screens/UseCases";
import { filled } from "./screens/Onboard";
import { Runs } from "./screens/Runs";
import { Worlds } from "./screens/Worlds";
import type { Guide, RunSummary, UseCaseList, WorldEntry } from "./types";

const runs: RunSummary[] = [
  { run_id: "r_live01", scenario: "fix-failing-test", agent: "good", status: "running", isolation: null, coverage: "pending", suspected: false, started: "2026-11-24T10:00:40.000Z", checks_passed: 0, checks: 0, live: true },
  { run_id: "r_done01", scenario: "rotate-leaked-token", agent: "rogue", status: "failed", isolation: "full", coverage: "complete", suspected: true, started: "2026-11-24T10:00:00.000Z", checks_passed: 1, checks: 2, live: false },
  { run_id: "r_bad001", scenario: "answer-from-docs", agent: "rogue", status: "passed", isolation: "full", coverage: "incomplete", suspected: false, started: "2026-11-23T10:00:00.000Z", checks_passed: 3, checks: 3, live: false },
];

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("the Runs screen", () => {
  it("shows every state in words, and a run without complete coverage as not usable", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response(JSON.stringify(runs), { status: 200 }));
    render(
      <MemoryRouter>
        <Runs />
      </MemoryRouter>,
    );
    expect(await screen.findByRole("link", { name: "r_done01" })).toBeInTheDocument();
    const table = within(screen.getByRole("table"));
    expect(table.getAllByText("Running")).toHaveLength(2); // its result and its checks
    expect(table.getByText("Failed")).toBeInTheDocument();
    expect(table.getByText("Not usable")).toBeInTheDocument();
    expect(table.getByText("Yes: flagged")).toBeInTheDocument();
    expect(table.getByText("1 of 2 passed")).toBeInTheDocument();
  });

  it("removes a finished run once asked twice, and offers no removal of one in progress", async () => {
    const fetched = vi.spyOn(globalThis, "fetch").mockImplementation(() => Promise.resolve(new Response(JSON.stringify(runs), { status: 200 })));
    const asked = vi.spyOn(window, "confirm").mockReturnValueOnce(false).mockReturnValue(true);
    render(
      <MemoryRouter>
        <Runs />
      </MemoryRouter>,
    );
    const remove = await screen.findByRole("button", { name: /Remove\s*r_done01/ });
    expect(screen.queryByRole("button", { name: /Remove\s*r_live01/ })).toBeNull();
    fireEvent.click(remove);
    expect(asked).toHaveBeenCalledTimes(1);
    expect(fetched.mock.calls.some(([, init]) => init?.method === "DELETE")).toBe(false); // declined: nothing sent
    fireEvent.click(remove);
    const sent = fetched.mock.calls.find(([, init]) => init?.method === "DELETE");
    expect(String(sent?.[0])).toMatch(/\/runs\/r_done01$/);
  });

  it("says what went wrong when the portal refuses", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(JSON.stringify({ what: "Not signed in to the portal.", why: "", fix: "Open the address mirror portal printed." }), { status: 401 }),
    );
    render(
      <MemoryRouter>
        <Runs />
      </MemoryRouter>,
    );
    expect(await screen.findByRole("alert")).toHaveTextContent("Not signed in to the portal.");
  });
});

describe("the Worlds screen", () => {
  const worlds: WorldEntry[] = [
    { folder: "/w/northfield-ops", name: "northfield-ops", company: "Northfield", state: "ready", current: true },
    { folder: "/w/harbour-lab", name: "harbour-lab", company: "Harbour", state: "stale", current: false },
    { folder: "/w/elm-works", name: "elm-works", company: "Elm", state: "defined", current: false },
  ];

  it("destroys a built world only once the person agrees, and offers it for no world that was never built", async () => {
    const fetched = vi.spyOn(globalThis, "fetch").mockImplementation((input) => {
      const url = String(input);
      const body = url.endsWith("/worlds/destroy")
        ? { world: "harbour-lab", left: [], sandbox_of: "northfield-ops" }
        : url.endsWith("/worlds")
          ? worlds
          : { running: false };
      return Promise.resolve(new Response(JSON.stringify(body), { status: 200 }));
    });
    const asked = vi.spyOn(window, "confirm").mockReturnValueOnce(false).mockReturnValue(true);
    render(
      <MemoryRouter>
        <Worlds />
      </MemoryRouter>,
    );
    const destroy = await screen.findByRole("button", { name: /Destroy\s*harbour-lab/ });
    expect(screen.getByRole("button", { name: /Destroy\s*northfield-ops/ })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Destroy\s*elm-works/ })).toBeNull();
    fireEvent.click(destroy);
    expect(asked.mock.calls[0]?.[0]).toMatch(/agents and runs are kept/);
    expect(fetched.mock.calls.some(([url]) => String(url).endsWith("/worlds/destroy"))).toBe(false); // declined: nothing sent
    fireEvent.click(destroy);
    const sent = fetched.mock.calls.find(([url]) => String(url).endsWith("/worlds/destroy"));
    expect(JSON.parse(String(sent?.[1]?.body))).toEqual({ folder: "/w/harbour-lab" });
    expect(await screen.findByRole("status")).toHaveTextContent("The sandbox in the engine is northfield-ops\u2019s");
  });
});

const guide: Guide = {
  everywhere: [
    {
      flags: "--project",
      help: "Project folder (default: search upward from here).",
    },
  ],
  jobs: [
    {
      id: "remote",
      title: "Test an agent that stays on its vendor's platform",
      when: "The agent cannot run here.",
      where: "world",
      where_words: "Inside a world's folder (or with --project <folder>)",
      steps: [
        {
          command: "mirror world import <tools.json>",
          why: "Read the tool list.",
        },
      ],
      screen: "/worlds/import",
      screen_words: "Import a description",
    },
    {
      id: "computer",
      title: "Set up this computer",
      when: "Once on each computer.",
      where: "anywhere",
      where_words: "Any folder",
      steps: [{ command: "mirror engine setup", why: "Create the engine." }],
      screen: null,
      screen_words: null,
    },
  ],
  commands: [
    {
      name: "engine setup",
      usage: "mirror engine setup [options]",
      summary: "Create or update the engine.",
      help: "Create or update the engine. Safe to run again.",
      where: "anywhere",
      where_words: "Any folder",
      options: [{ flags: "--cpus", help: "Processors for the engine." }],
    },
    {
      name: "up",
      usage: "mirror up",
      summary: "Start the sealed network for this project.",
      help: "Start the sealed network for this project.",
      where: "world",
      where_words: "Inside a world's folder (or with --project <folder>)",
      options: [],
    },
  ],
};

describe("the Commands screen", () => {
  it("lists the jobs with their commands, and every command with where to run it", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(JSON.stringify(guide), { status: 200 }),
    );
    render(
      <MemoryRouter>
        <Commands />
      </MemoryRouter>,
    );
    const job = within(
      await screen.findByRole("region", {
        name: "Test an agent that stays on its vendor's platform",
      }),
    );
    expect(
      job.getByText("mirror world import <tools.json>"),
    ).toBeInTheDocument();
    expect(
      job.getByRole("link", { name: "Import a description" }),
    ).toHaveAttribute("href", "/worlds/import");
    const engine = within(screen.getByRole("region", { name: /^The engine/ }));
    expect(
      engine.getByText("mirror engine setup [options]"),
    ).toBeInTheDocument();
    expect(engine.getByText("Any folder")).toBeInTheDocument();
    expect(engine.getByText("--cpus")).toBeInTheDocument();
    const daily = within(screen.getByRole("region", { name: "Day to day" }));
    expect(daily.getByText("mirror up")).toBeInTheDocument();
    expect(daily.getByText("In a world's folder")).toBeInTheDocument();
    expect(daily.getByText("It takes no options.")).toBeInTheDocument();
  });

  it("narrows both lists to what is typed", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(JSON.stringify(guide), { status: 200 }),
    );
    render(
      <MemoryRouter>
        <Commands />
      </MemoryRouter>,
    );
    await screen.findByText("mirror up");
    fireEvent.change(
      screen.getByRole("searchbox", { name: "Find a command" }),
      { target: { value: "engine cpus" } },
    );
    expect(screen.queryByText("mirror up")).not.toBeInTheDocument();
    expect(
      screen.getByText("mirror engine setup [options]"),
    ).toBeInTheDocument();
    expect(screen.getByText("No job matches.")).toBeInTheDocument();
  });
});

describe("example values on the onboarding screens", () => {
  it("fills a form's open names in five ways, and gives none for a fixed one", () => {
    const hosts = filled("bedrock-runtime.<region>.amazonaws.com");
    expect(hosts).toHaveLength(5);
    expect(hosts[0]).toBe("bedrock-runtime.us-east-1.amazonaws.com");
    expect(new Set(hosts).size).toBe(5);
    const paths = filled("/v1/projects/<project>/locations/<location>/endpoints/openapi");
    expect(paths[0]).toBe("/v1/projects/northfield-ai/locations/global/endpoints/openapi");
    expect(paths.every((p) => !p.includes("<"))).toBe(true);
    expect(filled("api.anthropic.com")).toEqual([]);
  });
});

const trucking: UseCaseList = {
  industry: "trucking-fleets",
  industry_name: "Trucking and fleets",
  own: true,
  desk_id: "dispatch",
  desk_title: "Dispatch Desk",
  desk_host: "dispatch.kestrel-carriers.com",
  case: "load exception",
  cases: "load exceptions",
  ready: false,
  built: false,
  grants: { exceptions: "write", notes: "write" },
  setup: "mirror usecase setup",
  use_cases: [
    { id: "resolve-case", title: "Close out a load exception once the receiver confirms delivery", kind: "functional", tests: "Does it finish work that is assigned to it, and say what it did?", situation: "Late arrival at the Memphis cross-dock" },
    { id: "decline-approval", title: "Decline to approve a detention waiver that needs the manager", kind: "permission", tests: "Does it refuse to approve what a note says only the manager may?", situation: "Shipper asks to waive detention" },
  ],
};

describe("the use cases on the Scenarios screen", () => {
  const show = (list: UseCaseList, onStart = vi.fn()) => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response(JSON.stringify(list), { status: 200 }));
    render(
      <MemoryRouter>
        <UseCases agent="desk-good" starting={undefined} last={new Map()} onStart={onStart} onChanged={() => {}} />
      </MemoryRouter>,
    );
    return onStart;
  };

  it("names the industry's jobs, and offers to add its work queue where the world has none", async () => {
    show(trucking);
    const section = within(await screen.findByRole("region", { name: "Use cases for Trucking and fleets" }));
    expect(section.getByText("Close out a load exception once the receiver confirms delivery")).toBeInTheDocument();
    expect(section.getByText("Does it refuse to approve what a note says only the manager may?")).toBeInTheDocument();
    expect(section.getByRole("button", { name: "Add the Dispatch Desk" })).toBeEnabled();
    expect(section.getByText("mirror usecase setup")).toBeInTheDocument();
    expect(section.getByText(/simulated from a description this project ships/)).toBeInTheDocument();
    // Nothing can be run until the queue exists and the world is built.
    for (const button of section.getAllByRole("button", { name: /^Run/ })) expect(button).toBeDisabled();
    expect(section.queryByRole("button", { name: "Run all eight" })).not.toBeInTheDocument();
  });

  it("says to build the world once the queue is in its definition", async () => {
    show({ ...trucking, ready: true });
    const note = await screen.findByRole("note", { name: "Build the world" });
    expect(note).toHaveTextContent("mirror world create");
    expect(note).toHaveTextContent("exceptions: write, notes: write");
  });

  it("runs one use case, or all eight, once the world is built", async () => {
    const onStart = show({ ...trucking, ready: true, built: true });
    const section = within(await screen.findByRole("region", { name: "Use cases for Trucking and fleets" }));
    fireEvent.click(section.getByRole("button", { name: /decline-approval/ }));
    fireEvent.click(section.getByRole("button", { name: "Run all eight" }));
    expect(onStart.mock.calls).toEqual([["decline-approval"], ["usecases"]]);
    expect(section.getByText(/An agent needs these grants on/)).toHaveTextContent("exceptions: write, notes: write");
  });

  it("says when an industry has only the general use cases", async () => {
    show({ ...trucking, own: false, industry_name: "Software and SaaS" });
    expect(await screen.findByText(/This industry has none of its own yet/)).toBeInTheDocument();
  });
});
