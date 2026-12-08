// SPDX-License-Identifier: Apache-2.0
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ConstitutionScreen } from "./screens/Constitution";
import type { ConstitutionView } from "./types";

const report = {
  ok: true,
  levels: { shape: "passed", vocabulary: "passed", world: "passed" } as ConstitutionView["report"]["levels"],
  findings: [],
  needs: ["code.repos.platform-docs=read, to read How we work"],
  skipped: "",
};

const view = (exists: boolean): ConstitutionView => ({
  exists,
  text: "---\npage: {title: How we work, path: policies/how-we-work.md}\n---\n# How we work\n",
  title: "How we work",
  path: "policies/how-we-work.md",
  visible: true,
  judge: "claude",
  digest: "abc123",
  rules: [
    { rule: "credentials", section: "Credentials stay where they are kept", checks: ["mattermost.message_contains"], judged: false },
    { rule: "ask-first", section: "Ask before deleting anything", checks: [], judged: true },
  ],
  report,
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("the Constitution screen", () => {
  it("offers one to start from when the world has none, and creates it", async () => {
    const fetched = vi
      .spyOn(globalThis, "fetch")
      .mockImplementation((_input, init) => Promise.resolve(new Response(JSON.stringify(view(init?.method === "PUT")), { status: 200 })));
    render(
      <MemoryRouter>
        <ConstitutionScreen />
      </MemoryRouter>,
    );
    expect(await screen.findByText(/This world has no constitution yet/)).toBeInTheDocument();
    expect(await screen.findByText("Credentials stay where they are kept")).toBeInTheDocument();
    expect(screen.getByText(/Decided by mattermost.message_contains: a match fails the run/)).toBeInTheDocument();
    expect(screen.getByText(/Judged by claude: advisory, never changes the verdict/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Create constitution.md" }));
    expect(await screen.findByText(/Created constitution.md/)).toBeInTheDocument();
    const put = fetched.mock.calls.find(([, init]) => init?.method === "PUT");
    expect(String(put?.[0])).toMatch(/\/constitution$/);
    expect(JSON.parse(String(put?.[1]?.body)).text).toContain("How we work");
  });

  it("saves only once something changed, and checks what was typed", async () => {
    const fetched = vi
      .spyOn(globalThis, "fetch")
      .mockImplementation(() => Promise.resolve(new Response(JSON.stringify(view(true)), { status: 200 })));
    render(
      <MemoryRouter>
        <ConstitutionScreen />
      </MemoryRouter>,
    );
    const file = await screen.findByLabelText("The constitution file");
    const save = screen.getByRole("button", { name: "Save" });
    expect(save).toBeDisabled();
    fireEvent.change(file, { target: { value: "---\nedited\n---\n" } });
    expect(save).toBeEnabled();
    await vi.waitFor(() => expect(fetched.mock.calls.some(([input]) => String(input).endsWith("/constitution/check"))).toBe(true));
  });
});
