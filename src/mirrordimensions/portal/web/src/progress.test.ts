// SPDX-License-Identifier: Apache-2.0
import { describe, expect, it } from "vitest";
import { stageLine, stageStates } from "./progress";
import type { WorldProgress } from "./types";

const STAGES = ["Generate the company", "Set up the sealed network", "Start each system", "Load each system", "Remove setup traces", "Save the base snapshot", "Run checks", "Ready"];
const base: WorldProgress = {
  source: "portal",
  what: "Creating the world",
  folder: "/worlds/northfield",
  name: "northfield",
  current: true,
  running: true,
  stages: STAGES,
  last_stage: 0,
  failed: null,
  steps: [],
  error: null,
  finished: false,
};

describe("the stages of a world being created", () => {
  it("starts at the first stage", () => {
    expect(stageStates(base)).toEqual(["running", ...Array<string>(7).fill("waiting")]);
    expect(stageLine(base)).toBe("Stage 1 of 8");
  });

  it("follows the steps a job started in the portal reports", () => {
    const p = { ...base, steps: ["Defined in /worlds/northfield", "1. Generate the company", "2. Set up the sealed network"] };
    expect(stageStates(p).slice(0, 4)).toEqual(["done", "done", "running", "waiting"]);
    expect(stageLine(p)).toBe("Stage 3 of 8");
  });

  it("marks the stages a rebuild did not touch as kept", () => {
    const p = { ...base, what: "Applying the changes", steps: ["Rebuilding the world from stage 4"] };
    expect(stageStates(p).slice(0, 5)).toEqual(["kept", "kept", "kept", "running", "waiting"]);
    const later = { ...p, steps: [...p.steps, "4. Load each system"] };
    expect(stageStates(later).slice(0, 6)).toEqual(["kept", "kept", "kept", "done", "running", "waiting"]);
  });

  it("shows where a failed job stopped, with nothing running", () => {
    const p = { ...base, running: false, steps: ["1. Generate the company"], error: { what: "x", why: "", fix: "" } };
    expect(stageStates(p).slice(0, 3)).toEqual(["done", "waiting", "waiting"]);
  });

  it("shows every stage done when the job ended well, even one with nothing to do", () => {
    const p = { ...base, running: false, finished: true, steps: ["Already created; nothing in the definition changed"] };
    expect(stageStates(p).every((s) => s === "done")).toBe(true);
  });

  it("reads a world built by another process from the stage its folder records", () => {
    const p = { ...base, source: "elsewhere" as const, what: "mirror build", last_stage: 3 };
    expect(stageStates(p).slice(0, 5)).toEqual(["done", "done", "done", "running", "waiting"]);
  });

  it("claims nothing while another process rebuilds a world whose record is still the old one", () => {
    const p = { ...base, source: "elsewhere" as const, last_stage: 8 };
    expect(stageStates(p)).toEqual(Array<string>(8).fill("waiting"));
    expect(stageLine(p)).toBe("Working");
  });
});
