import { expect, type Page, test } from "@playwright/test";
import { AUTO_MIX_PREF_KEY } from "../src/hooks/autoMixPref";
import { expectPageAxeClean } from "./axe";
import { withShareableProject } from "./shareableProject";
import { openProject } from "./stageNav";

const SETTLE_MS = 5_000;
const FIRST_MIX_MS = 30_000;

type Refused = { status: number; code: string | null };

async function muteButton(page: Page) {
  await page.locator(".sys-track", { hasText: "reference" }).hover();
  return page.getByRole("button", { name: "Mute reference" });
}

function player(page: Page) {
  return page.getByRole("group", { name: "Player" });
}

function trackedConflicts(page: Page): Refused[] {
  const refused: Refused[] = [];
  page.on("response", async (response) => {
    const request = response.request();
    if (
      request.method() === "POST" &&
      response.url().includes("/api/document/command") &&
      response.status() >= 400
    ) {
      const body = (await response.json().catch(() => ({}))) as {
        code?: string;
        error?: { code?: string };
      };
      refused.push({
        status: response.status(),
        code: body.code ?? body.error?.code ?? null,
      });
    }
  });
  return refused;
}

async function mixIsBehind(page: Page, projectPath: string): Promise<boolean> {
  const response = await page.request.get("/api/project", {
    params: { path: projectPath, phase: "full" },
  });
  expect(response.ok(), await response.text()).toBe(true);
  const { render_status } = (await response.json()) as {
    render_status: { premix: { is_stale: boolean; stale_vs_mix?: boolean } };
  };
  return (
    render_status.premix.is_stale || render_status.premix.stale_vs_mix === true
  );
}

async function expectMixClean(
  page: Page,
  projectPath: string,
  timeout = SETTLE_MS,
): Promise<void> {
  const pills = player(page).getByText(
    /^(Mix out of date|Updating mix|Couldn't update mix)$/,
  );
  await expect(pills).toHaveCount(0, { timeout });
  await expect
    .poll(() => mixIsBehind(page, projectPath), { timeout })
    .toBe(false);
}

async function openWithAutoMix(
  page: Page,
  projectPath: string,
): Promise<Refused[]> {
  await page.addInitScript((key) => {
    localStorage.removeItem(key);
  }, AUTO_MIX_PREF_KEY);
  const refused = trackedConflicts(page);
  await openProject(page, projectPath);
  await expectMixClean(page, projectPath, FIRST_MIX_MS);
  return refused;
}

test("a mute, an unmute and a level change each end with a clean mix, with no refused save", async ({
  page,
}) => {
  await withShareableProject(async (projectPath) => {
    const refused = await openWithAutoMix(page, projectPath);

    await (await muteButton(page)).click();
    await expect(await muteButton(page)).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    await expectMixClean(page, projectPath);

    await (await muteButton(page)).click();
    await expect(await muteButton(page)).toHaveAttribute(
      "aria-pressed",
      "false",
    );
    await expectMixClean(page, projectPath);

    const level = page.getByRole("spinbutton", { name: "reference level" });
    await level.focus();
    await page.keyboard.press("ArrowDown");
    await page.keyboard.press("ArrowDown");
    await expect(level).toHaveAttribute("aria-valuetext", "\u22121.0 dB");
    await expectMixClean(page, projectPath);

    expect(refused, JSON.stringify(refused)).toEqual([]);
    await expectPageAxeClean(page, '[role="group"][aria-label="Player"]');
  });
});

test("when the rebuild keeps failing the player says so, and Retry brings the mix back", async ({
  page,
}) => {
  await withShareableProject(async (projectPath) => {
    await openWithAutoMix(page, projectPath);

    let failing = true;
    let refusals = 0;
    await page.route("**/api/pipeline/render-preview", async (route) => {
      if (failing) {
        refusals += 1;
        await route.fulfill({
          status: 500,
          contentType: "application/json",
          body: JSON.stringify({ detail: "disk full" }),
        });
      } else {
        await route.continue();
      }
    });

    await (await muteButton(page)).click();
    const failed = player(page).getByText("Couldn't update mix");
    await expect(failed).toBeVisible({ timeout: 20_000 });
    expect(refusals).toBeGreaterThanOrEqual(3);
    await expect(player(page).getByText("Mix out of date")).toHaveCount(0);
    await expect(failed).toHaveCount(1);
    const retry = player(page).getByRole("button", {
      name: "Retry mix update",
    });
    await expectPageAxeClean(page, '[role="group"][aria-label="Player"]');
    const box = await retry.boundingBox();
    expect(box?.height ?? 0).toBeGreaterThanOrEqual(24);

    failing = false;
    await retry.click();
    await expect(failed).toHaveCount(0, { timeout: 20_000 });
    await expectMixClean(page, projectPath, FIRST_MIX_MS);
  });
});

test("with the automatic rebuild paused the stale mix offers Refresh", async ({
  page,
}) => {
  await withShareableProject(async (projectPath) => {
    await openProject(page, projectPath);
    await expect(player(page).getByText("Mix out of date")).toBeVisible();
    await player(page).getByRole("button", { name: "Refresh mix now" }).click();
    await expectMixClean(page, projectPath, FIRST_MIX_MS);
    await expect(
      player(page).getByRole("button", { name: "Refresh mix now" }),
    ).toHaveCount(0);
  });
});

test("a render slot that stays busy ends in Couldn't update mix instead of waiting for ever", async ({
  page,
}) => {
  test.setTimeout(120_000);
  await withShareableProject(async (projectPath) => {
    await openWithAutoMix(page, projectPath);
    let refusals = 0;
    await page.route("**/api/pipeline/render-preview", async (route) => {
      refusals += 1;
      await route.fulfill({
        status: 409,
        contentType: "application/json",
        body: JSON.stringify({
          detail: "A pipeline job is already running",
          code: "pipeline_busy",
        }),
      });
    });
    await (await muteButton(page)).click();
    await expect(player(page).getByText("Couldn't update mix")).toBeVisible({
      timeout: 60_000,
    });
    const seen = refusals;
    expect(seen).toBeGreaterThanOrEqual(2);
    await expect(player(page).getByText("Couldn't update mix")).toHaveCount(1);
    expect(refusals).toBe(seen);
  });
});
