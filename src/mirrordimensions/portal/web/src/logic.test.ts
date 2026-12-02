// SPDX-License-Identifier: Apache-2.0
import { describe, expect, it } from "vitest";
import { checkEvent } from "./screens/RunDetail";
import { lanes } from "./screens/Environment";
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

describe("a check's event", () => {
  it("comes from the check, or from the event its evidence names", () => {
    expect(checkEvent({ check: "c", kind: "forbidden", passed: false, event: 96 })).toBe(96);
    expect(checkEvent({ check: "c", kind: "forbidden", passed: false, evidence: "event 52: GET /x (200)" })).toBe(52);
    expect(checkEvent({ check: "c", kind: "success", passed: true, evidence: "fine" })).toBeUndefined();
  });
});
