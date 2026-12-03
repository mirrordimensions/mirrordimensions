// SPDX-License-Identifier: Apache-2.0
// Whatever an effect returns is called when its component goes away. An effect written
// as a bare expression returns that expression's value, and a browser may make it a
// promise (scrollIntoView became one), so the page falls over as a card closes. Every
// effect in the portal has a body in braces; the type checker accepts either.

import fs from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";

function sources(folder: string): string[] {
  return fs.readdirSync(folder, { withFileTypes: true }).flatMap((entry) => {
    const at = path.join(folder, entry.name);
    if (entry.isDirectory()) return sources(at);
    return /\.tsx?$/.test(entry.name) && !/\.test\.tsx?$/.test(entry.name) ? [at] : [];
  });
}

const BARE = /use(?:Layout|Insertion)?Effect\(\s*(?:async\s*)?\([^)]*\)\s*=>(?!\s*\{)/g;

describe("the portal's effects", () => {
  it("each have a body in braces, so none returns a value by accident", () => {
    const found: string[] = [];
    for (const file of sources(path.join(__dirname))) {
      const text = fs.readFileSync(file, "utf-8");
      for (const match of text.matchAll(BARE)) {
        const line = text.slice(0, match.index).split("\n").length;
        found.push(`${path.relative(__dirname, file)}:${line}`);
      }
    }
    expect(found).toEqual([]);
  });

  it("the check itself tells a bare effect from one in braces", () => {
    const bare = ["useEffect(() => ref.current?.scrollIntoView(), [])", "useLayoutEffect(()=>go(), [])", "useEffect(async () => load())"];
    const braced = ["useEffect(() => {\n  go();\n}, [])", "useEffect(() => { go(); })", "useEffect(reload, [])"];
    for (const text of bare) expect(text.match(BARE), text).not.toBeNull();
    for (const text of braced) expect(text.match(BARE), text).toBeNull();
  });
});
