// SPDX-License-Identifier: Apache-2.0
// Press everything: on each screen, every button, tab, choice and disclosure is pressed,
// then pressed again in the other order. Nobody writes a test for the second press or for
// moving from one thing to another, and that is where a screen falls over. Nothing here
// checks what a control does: only that the page is still standing afterwards.
//
// Changes are refused before they reach the server, so the world is left as it was and
// every control also meets a refusal it must show, not crash on.

import { expect, test, type Locator, type Page } from "@playwright/test";

const TOKEN = "test-token";
const FINISHED = "r_fixture0001";
const SCREENS = [
  "/environment",
  "/environment/systems/code",
  "/environment/systems/support",
  "/agents",
  "/agents/new",
  "/permissions",
  "/company",
  "/scenarios",
  "/scenarios/new",
  "/scenarios/rotate-leaked-token",
  "/constitution",
  "/runs",
  `/runs/${FINISHED}`,
  "/runs/r_fixture0003",
  "/health",
  "/commands",
  "/worlds",
  "/worlds/new",
  "/worlds/import",
  "/worlds/agent",
];
const MOST = 60; // controls pressed on one screen, in each order
const CONTROLS =
  'main button:not([disabled]), main [role="tab"], main summary, main input[type="radio"]:not([disabled]), main input[type="checkbox"]:not([disabled])';

interface Watch {
  errors: string[];
  reported: string[];
}

async function watch(page: Page): Promise<Watch> {
  const seen: Watch = { errors: [], reported: [] };
  page.on("pageerror", (error) => seen.errors.push(error.message));
  await page.route("**/api/v1/**", async (route) => {
    const request = route.request();
    if (request.method() === "GET") return route.continue();
    if (request.url().endsWith("/faults")) {
      seen.reported.push(request.postData() ?? "");
      return route.fulfill({ status: 204 });
    }
    return route.fulfill({
      status: 400,
      json: { what: "Refused, for the test.", why: "Nothing is changed here.", fix: "" },
    });
  });
  return seen;
}

async function standing(page: Page, seen: Watch, after: string): Promise<void> {
  expect(seen.errors, `a page error after ${after}`).toEqual([]);
  expect(seen.reported, `a fault was reported after ${after}`).toEqual([]);
  await expect(
    page.getByRole("alert", { name: "This screen could not be shown" }),
    `the screen failed after ${after}`,
  ).toHaveCount(0);
  await expect(page.locator("main"), `the page went blank after ${after}`).not.toBeEmpty();
}

async function label(control: Locator): Promise<string> {
  const text = await control
    .evaluate((el) => el.getAttribute("aria-label") || el.textContent || el.getAttribute("name") || el.tagName)
    .catch(() => "a control that had gone");
  return text.trim().replace(/\s+/g, " ").slice(0, 60);
}

/** Something in every field and another choice in every list, so that what waits for an
 * answer can be pressed, and a page meets input it did not choose. */
async function fillIn(page: Page, screen: string, seen: Watch): Promise<void> {
  const fields = page.locator(
    'main input[type="text"]:not([disabled]), main input[type="search"]:not([disabled]), main input:not([type]):not([disabled]), main textarea:not([disabled])',
  );
  for (let i = 0; i < Math.min(await fields.count(), 20); i++) {
    const field = fields.nth(i);
    if (!(await field.isVisible().catch(() => false))) continue;
    await field.fill("press-test 1", { timeout: 1500 }).catch(() => undefined);
    await standing(page, seen, `typing in field ${i + 1} on ${screen}`);
  }
  const lists = page.locator("main select:not([disabled])");
  for (let i = 0; i < Math.min(await lists.count(), 20); i++) {
    const list = lists.nth(i);
    if (!(await list.isVisible().catch(() => false))) continue;
    const options = await list.locator("option").count();
    for (const index of [options - 1, 0]) {
      if (index < 0) continue;
      await list.selectOption({ index }, { timeout: 1500 }).catch(() => undefined);
      await standing(page, seen, `choosing in list ${i + 1} on ${screen}`);
    }
  }
}

async function pressAll(page: Page, screen: string, seen: Watch, backwards: boolean): Promise<number> {
  await page.goto(screen);
  await page.locator("main h1").first().waitFor();
  await page.waitForLoadState("networkidle");
  if (backwards) await fillIn(page, screen, seen);
  const count = Math.min(await page.locator(CONTROLS).count(), MOST);
  let pressed = 0;
  for (let step = 0; step < count; step++) {
    const index = backwards ? count - 1 - step : step;
    // Asked for again each time: a press may have redrawn the page.
    const control = page.locator(CONTROLS).nth(index);
    if (!(await control.isVisible().catch(() => false))) continue;
    const name = await label(control);
    await control.click({ timeout: 1500, noWaitAfter: true }).catch(() => undefined);
    pressed += 1;
    await page.waitForTimeout(40);
    await standing(page, seen, `pressing "${name}" on ${screen}`);
    if (new URL(page.url()).pathname !== screen) {
      // It led elsewhere: that page must stand too, and the round goes on from this one.
      await page.locator("main").waitFor();
      await standing(page, seen, `"${name}" on ${screen} led to ${new URL(page.url()).pathname}`);
      await page.goto(screen);
      await page.locator("main h1").first().waitFor();
    }
  }
  return pressed;
}

test.beforeEach(async ({ page }) => {
  await page.goto(`/?token=${TOKEN}`);
  await expect(page).toHaveURL(/\/environment$/);
});

for (const screen of SCREENS) {
  test(`pressing everything on ${screen}, twice over, leaves the page standing`, async ({ page }) => {
    test.setTimeout(90_000);
    const seen = await watch(page);
    await pressAll(page, screen, seen, false);
    await pressAll(page, screen, seen, true);
    await standing(page, seen, `both rounds on ${screen}`);
  });
}

test("pressing everything on a map with every kind of box leaves the page standing", async ({ page }) => {
  // The test world has no system without a twin, no device and no model route, so the map
  // is given one of each kind: the controls a fuller world shows are pressed too.
  test.setTimeout(90_000);
  const node = (id: string, kind: string, label: string, extra: Record<string, unknown> = {}) => ({
    id, kind, label, detail: "", hostname: null, product: null, visibility: null, built_as: null,
    group: null, mode: null, granted_to: [], location: null, column: 0, row: 0, ...extra,
  });
  const system = (id: string, group: string, extra: Record<string, unknown> = {}) =>
    node(`system:${id}`, "system", id, {
      hostname: `${id}.elmstead-mutual.com`, visibility: "granted", group,
      built_as: group === "unbuilt" ? "unavailable" : group === "page" ? "stand-in page" : "real software", ...extra,
    });
  const nodes = [
    node("gateway", "gateway", "Gateway"),
    node("agent:one", "agent", "one", { mode: "hosted" }),
    node("agent:two", "agent", "two", { mode: "remote" }),
    system("code", "software", { product: "gitea", granted_to: ["one"] }),
    system("crm", "described", { product: "described" }),
    system("tools", "tools"),
    system("intranet", "page"),
    system("sso", "unbuilt", { product: "okta" }),
    system("help", "unbuilt", { product: "zendesk" }),
    system("erp", "unbuilt", { product: "sap" }),
    node("device:door", "device", "Door", { detail: "Door lock", location: "HQ, floor 1" }),
    node("model:a", "model", "Model API", { hostname: "api.anthropic.com" }),
  ];
  const seen = await watch(page);
  await page.route("**/api/v1/environment/graph", (route) =>
    route.fulfill({ json: { project: "northfield-ops", company: "Elmstead Mutual", domain: "elmstead-mutual.com", nodes, edges: [] } }),
  );
  await pressAll(page, "/environment", seen, false);
  await pressAll(page, "/environment", seen, true);
  // And from one system's description to another's, which is where it once fell over.
  await page.goto("/environment");
  const add = page.getByRole("button", { name: /^Add a description for/ });
  await expect(add).toHaveCount(3);
  for (const index of [0, 1, 2, 1, 0, 0, 2]) {
    await add.nth(index).click();
    await expect(page.getByRole("heading", { name: /^Add a description for/ })).toHaveCount(1);
    await standing(page, seen, `opening the description of system ${index + 1}`);
  }
});

test("every menu entry in turn, there and back, leaves the page standing", async ({ page }) => {
  const seen = await watch(page);
  const menu = page.getByRole("navigation", { name: "Sections" }).getByRole("link");
  const count = await menu.count();
  for (const index of [...Array(count).keys(), ...[...Array(count).keys()].reverse()]) {
    await menu.nth(index).click();
    await page.locator("main").waitFor();
    await page.waitForTimeout(60);
    await standing(page, seen, `menu entry ${index + 1}`);
  }
});
