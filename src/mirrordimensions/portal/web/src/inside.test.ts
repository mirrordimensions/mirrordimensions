// SPDX-License-Identifier: Apache-2.0
import { describe, expect, it } from "vitest";
import { leftByGroup, matches, nest, parseJson, roleWords } from "./inside";
import type { Inside, InsideGroup, InsideOperation } from "./types";

const op = (over: Partial<InsideOperation>): InsideOperation => ({
  id: "listTickets",
  method: "GET",
  path: "/tickets",
  role: "list",
  group: "tickets",
  keeps: true,
  checks: false,
  answer: "list",
  limit: "",
  behaviour: "",
  ...over,
});
const group = (name: string, parent = ""): InsideGroup => ({
  name,
  path: `/${name}`,
  parent,
  operations: 1,
  methods: ["GET"],
  records: 12,
  fields: 3,
  refers: [],
});
const status = op({ id: "serviceStatus", path: "/status", role: "other", group: "/status", keeps: false, answer: "empty" });

describe("a described system from the inside", () => {
  it("leaves the operations a filter and every word of a search match", () => {
    expect(matches(op({}), "all", "")).toBe(true);
    expect(matches(op({}), "all", "get TICKETS")).toBe(true);
    expect(matches(op({}), "all", "tickets post")).toBe(false);
    expect(matches(op({}), "shape", "")).toBe(false);
    expect(matches(status, "shape", "")).toBe(true);
    expect(matches(status, "empty", "")).toBe(true);
    expect(matches(op({}), "empty", "")).toBe(false);
    expect(matches(op({ behaviour: "record" }), "behaviour", "")).toBe(true);
    expect(matches(status, "behaviour", "")).toBe(false);
  });

  it("shows only what a run used when asked to", () => {
    expect(matches(op({}), "used", "", { listTickets: 2 })).toBe(true);
    expect(matches(status, "used", "", { listTickets: 2 })).toBe(false);
    expect(matches(op({}), "used", "")).toBe(false);
  });

  it("draws a group inside the group whose records it belongs to", () => {
    const found = nest([group("tickets"), group("comments", "tickets"), group("customers"), group("notes", "gone")]);
    expect(found.map((n) => n.group.name)).toEqual(["tickets", "customers", "notes"]);
    expect(found[0]?.inside.map((g) => g.name)).toEqual(["comments"]);
  });

  it("counts what is left in each group, telling a group of records from a path group of the same name", () => {
    const inside = { operations: [op({}), op({ id: "createTicket", method: "POST" }), status] } as Inside;
    const left = leftByGroup(inside, "all", "");
    expect(left.get("records:tickets")).toBe(2);
    expect(left.get("path:/status")).toBe(1);
    expect(leftByGroup(inside, "all", "post").get("records:tickets")).toBe(1);
  });

  it("says an operation's part and reads typed JSON", () => {
    expect(roleWords(op({}))).toBe("Lists");
    expect(roleWords(status)).toBe("Shape only");
    expect(parseJson("")).toEqual({});
    expect(parseJson('{"open": false}')).toEqual({ value: { open: false } });
    expect(parseJson("{open").problem).toMatch(/not JSON/);
  });
});
