// SPDX-License-Identifier: Apache-2.0
// Reading a described system from the inside: which operations a search and a filter
// leave, how groups of records sit inside one another, and what an answer is in words.

import type { Inside, InsideGroup, InsideOperation } from "./types";

export type Show = "all" | "keeps" | "shape" | "empty" | "behaviour" | "used";

export const SHOW_WORDS: [Show, string][] = [
  ["all", "Everything"],
  ["keeps", "Keeps records"],
  ["shape", "Shape only"],
  ["empty", "Empty answer"],
  ["behaviour", "Told what to do"],
];

/** Whether an operation is left by the filter and by every word of the search. */
export function matches(op: InsideOperation, show: Show, query: string, used?: Record<string, number>): boolean {
  if (show === "keeps" && !op.keeps) return false;
  if (show === "shape" && op.keeps) return false;
  if (show === "empty" && op.answer !== "empty") return false;
  if (show === "behaviour" && !op.behaviour) return false;
  if (show === "used" && !used?.[op.id]) return false;
  const text = `${op.method} ${op.path} ${op.id} ${op.group}`.toLowerCase();
  return query
    .toLowerCase()
    .split(/\s+/)
    .filter(Boolean)
    .every((word) => text.includes(word));
}

export interface Nested {
  group: InsideGroup;
  inside: InsideGroup[];
}

/** Groups of records with those that belong to each of another's records inside it. */
export function nest(groups: InsideGroup[]): Nested[] {
  const names = new Set(groups.map((g) => g.name));
  return groups
    .filter((g) => !g.parent || !names.has(g.parent))
    .map((group) => ({ group, inside: groups.filter((g) => g.parent === group.name) }));
}

/** How many operations of each group the filter and the search leave. */
export function leftByGroup(inside: Inside, show: Show, query: string, used?: Record<string, number>): Map<string, number> {
  const left = new Map<string, number>();
  for (const op of inside.operations) {
    if (!matches(op, show, query, used)) continue;
    const key = `${op.keeps ? "records" : "path"}:${op.group}`;
    left.set(key, (left.get(key) ?? 0) + 1);
  }
  return left;
}

export const ANSWER_WORDS: Record<InsideOperation["answer"], string> = {
  fixed: "The answer you gave it",
  record: "The record",
  list: "A list of records",
  shape: "A value of the declared shape",
  empty: "An empty body",
};

export const LIMIT_WORDS: Record<string, string> = {
  upload: "A file upload in the description. The stand-in takes JSON only.",
  stream: "A stream in the description. The stand-in answers once, with JSON.",
};

/** One operation's part in its group, in a word or two. */
export function roleWords(op: InsideOperation): string {
  const words: Record<string, string> = {
    list: "Lists",
    create: "Creates",
    read: "Reads one",
    replace: "Replaces one",
    update: "Changes one",
    delete: "Deletes one",
    action: "Acts on one",
  };
  return words[op.role] ?? "Shape only";
}

/** JSON a person typed, or why it cannot be read. Empty text is nothing said. */
export function parseJson(text: string): { value?: unknown; problem?: string } {
  if (!text.trim()) return {};
  try {
    return { value: JSON.parse(text) as unknown };
  } catch (err) {
    return { problem: `That is not JSON: ${err instanceof Error ? err.message : String(err)}` };
  }
}
