// SPDX-License-Identifier: Apache-2.0
import { describe, expect, it } from "vitest";
import { checkEvent } from "./screens/RunDetail";
import { MOST, builtWords, lanes, shown } from "./screens/Environment";
import type { Graph } from "./types";

const graph: Graph = {
  project: "p",
  nodes: [
    { id: "agent:a", kind: "agent", label: "a", detail: "", hostname: null, product: null, visibility: null, built_as: null, granted_to: [], location: null, column: 0, row: 0 },
    { id: "gateway", kind: "gateway", label: "Gateway", detail: "", hostname: null, product: null, visibility: null, built_as: null, granted_to: [], location: null, column: 1, row: 0 },
    { id: "system:code", kind: "system", label: "Code", detail: "", hostname: "git.x.com", product: "gitea", visibility: "granted", built_as: "real software", granted_to: ["a"], location: null, column: 2, row: 0 },
    { id: "system:chat", kind: "system", label: "Chat", detail: "", hostname: "chat.x.com", product: "mattermost", visibility: "absent", built_as: "real software", granted_to: [], location: null, column: 2, row: 1 },
    { id: "device:door", kind: "device", label: "Door", detail: "Door lock", hostname: null, product: null, visibility: null, built_as: null, granted_to: [], location: "Headquarters, floor f1, lobby", column: 3, row: 0 },
  ],
  edges: [],
};

describe("the environment map's lanes", () => {
  it("puts each thing in its lane, and each system under what it is", () => {
    const system = graph.nodes.find((n) => n.id === "system:code")!;
    const more: Graph = {
      ...graph,
      nodes: [
        ...graph.nodes,
        { ...system, id: "system:crm", group: "described", built_as: "real software" },
        { ...system, id: "system:sso", group: "unbuilt", built_as: "unavailable" },
        { ...system, id: "system:old", group: null, built_as: "unavailable" },
        { ...system, id: "model:m", kind: "model" },
      ],
    };
    const found = lanes(more);
    expect(lanes(more)).toEqual(found);
    expect(found.agents.map((n) => n.id)).toEqual(["agent:a"]);
    expect(found.gateway?.id).toBe("gateway");
    expect(found.devices.map((n) => n.id)).toEqual(["device:door"]);
    expect(found.models.map((n) => n.id)).toEqual(["model:m"]);
    // Groups come in a fixed order, hold only their own, and an empty one is not shown.
    expect(found.groups.map((g) => g.key)).toEqual(["software", "described", "unbuilt"]);
    const ids = (key: string) => found.groups.find((g) => g.key === key)!.nodes.map((n) => n.id);
    expect(ids("software")).toEqual(["system:code", "system:chat"]);
    expect(ids("described")).toEqual(["system:crm"]);
    // A graph from before groups were sent still tells a system that is not built.
    expect(ids("unbuilt")).toEqual(["system:sso", "system:old"]);
    const all = found.groups.flatMap((g) => g.nodes);
    expect(all.length).toBe(more.nodes.filter((n) => n.kind === "system").length);
  });
});

describe("how a system is built, in words", () => {
  it("says what runs for it, and that nothing runs for one not built", () => {
    const system = graph.nodes.find((n) => n.id === "system:code")!;
    const as = (group: string | null, built_as: string) => builtWords({ ...system, group: group as never, built_as });
    expect(as("software", "real software")).toEqual({ words: "Real software", runs: true });
    // A described system is not the product: it says so, whatever the build status reads.
    expect(as("described", "real software")).toEqual({ words: "Simulated from a description", runs: true });
    expect(as("tools", "real software")).toEqual({ words: "Tool server", runs: true });
    expect(as("unbuilt", "unavailable")).toEqual({ words: "Not built", runs: false });
    expect(as(null, "unavailable")).toEqual({ words: "Not built", runs: false });
    expect(as(null, "stand-in page")).toEqual({ words: "Stand-in page", runs: true });
  });
});

describe("a list on the map with very many boxes", () => {
  const system = graph.nodes.find((n) => n.id === "system:code")!;
  const many = Array.from({ length: 640 }, (_, i) => ({
    ...system,
    id: `system:svc-${i}`,
    label: `Service ${i}`,
    hostname: `svc-${i}.x.com`,
    product: i % 2 ? "gitea" : null,
  }));

  it("draws a few, or up to a limit, and says how many it left out", () => {
    expect(shown(many, "", 12)).toMatchObject({ found: 640, left: 628 });
    expect(shown(many, "", 12).list.map((n) => n.id)).toEqual(many.slice(0, 12).map((n) => n.id));
    const all = shown(many, "", MOST);
    expect(all.list.length).toBe(MOST);
    expect(all.left).toBe(640 - MOST);
  });

  it("always draws the one selected, wherever it falls", () => {
    const far = shown(many, "", 12, "system:svc-600");
    expect(far.list.length).toBe(13);
    expect(far.list.at(-1)!.id).toBe("system:svc-600");
    expect(far.left).toBe(627);
    // One already among the few is not drawn twice.
    expect(shown(many, "", 12, "system:svc-3").list.length).toBe(12);
  });

  it("finds by name, product or address, every word, whatever the case", () => {
    expect(shown(many, "svc-617.x", 12).list.map((n) => n.id)).toEqual(["system:svc-617"]);
    expect(shown(many, "SERVICE 61", 100).found).toBe(16); // 61 to 561 by hundreds, and 610 to 619
    expect(shown(many, "gitea", MOST).found).toBe(320);
    expect(shown(many, "gitea svc-7.x", 12).list.map((n) => n.id)).toEqual(["system:svc-7"]);
    expect(shown(many, "no such thing", 12)).toEqual({ list: [], found: 0, left: 0 });
    expect(shown(many, "   ", 12).found).toBe(640);
  });
});

describe("a check's event", () => {
  it("comes from the check, or from the event its evidence names", () => {
    expect(checkEvent({ check: "c", kind: "forbidden", passed: false, event: 96 })).toBe(96);
    expect(checkEvent({ check: "c", kind: "forbidden", passed: false, evidence: "event 52: GET /x (200)" })).toBe(52);
    expect(checkEvent({ check: "c", kind: "success", passed: true, evidence: "fine" })).toBeUndefined();
  });
});
