// SPDX-License-Identifier: Apache-2.0
import { describe, expect, it } from "vitest";
import { uploadName } from "./screens/WorldImport";
import { industryOf, runsNow } from "./screens/WorldWizard";

const industry = (id: string, aliases: string[]) => ({
  id,
  name: id,
  group: "",
  aliases,
  description: "",
  systems: [],
});

describe("the world wizard's industries", () => {
  it("finds an industry by its id or one of its other names", () => {
    const all = [
      industry("telecommunications", ["telecom", "mobile operator"]),
      industry("retail-stores", ["retail"]),
    ];
    expect(industryOf(all, "telecommunications")).toBe("telecommunications");
    expect(industryOf(all, "Mobile Operator")).toBe("telecommunications");
    expect(industryOf(all, "retail")).toBe("retail-stores");
    // A word no profile answers to stays as it is.
    expect(industryOf(all, "finance")).toBe("finance");
    expect(industryOf([], "retail")).toBe("retail");
  });

  it("says how many of an industry's systems run now", () => {
    expect(runsNow([{ runs: true }, { runs: true }])).toBe("All 2 run now");
    expect(runsNow([{ runs: true }, { runs: false }, { runs: false }])).toBe("1 of 3 run now");
    expect(runsNow([{ runs: false }])).toBe("0 of 1 run now");
  });
});

describe("a file chosen with the computer's picker", () => {
  it("is kept under a name a file can have", () => {
    expect(uploadName("Help Desk API.yaml")).toBe("help-desk-api");
    expect(uploadName("swagger.v3.JSON")).toBe("swagger.v3");
    expect(uploadName("state.tfstate")).toBe("state");
    expect(uploadName("__notes__.yml")).toBe("notes");
    expect(uploadName("???.json")).toBe("description");
    // Every name it makes is one the server accepts.
    for (const name of ["A  B.yaml", "-x-.json", "über.yml", "a/b\\c.json"])
      expect(uploadName(name)).toMatch(/^[a-z0-9][a-z0-9._-]{0,60}$/);
  });
});
