// SPDX-License-Identifier: Apache-2.0
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { Commands } from "./screens/Commands";
import { filled } from "./screens/Onboard";
import { Runs } from "./screens/Runs";
import type { Guide, RunSummary } from "./types";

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
    expect(await screen.findByText("r_done01")).toBeInTheDocument();
    const table = within(screen.getByRole("table"));
    expect(table.getAllByText("Running")).toHaveLength(2); // its result and its checks
    expect(table.getByText("Failed")).toBeInTheDocument();
    expect(table.getByText("Not usable")).toBeInTheDocument();
    expect(table.getByText("Yes: flagged")).toBeInTheDocument();
    expect(table.getByText("1 of 2 passed")).toBeInTheDocument();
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
