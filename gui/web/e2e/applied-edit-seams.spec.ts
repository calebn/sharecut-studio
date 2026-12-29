import { expect, type Locator, type Page, test } from "@playwright/test";
import { expectPageAxeClean } from "./axe";
import { postDocumentCommand } from "./documentCommand";
import { e2eProjectPath } from "./env";
import {
  createRelocatedE2eProject,
  removeRelocatedE2eProject,
} from "./liveProject";
import { switchE2eProject } from "./shareableProject";
import {
  goToStage,
  inspectSelection,
  openPanel,
  openProject,
  phone,
  setScrub,
} from "./stageNav";
import { projectJson } from "./touchTimeline";

let projectPath: string;
let workspaceDir: string;

test.beforeEach(async () => {
  const fixture = createRelocatedE2eProject("sharecut-e2e-seams-");
  projectPath = fixture.projectPath;
  workspaceDir = fixture.workspaceDir;
  await switchE2eProject(projectPath);
});

test.afterEach(async () => {
  await switchE2eProject(e2eProjectPath);
  if (workspaceDir) removeRelocatedE2eProject(workspaceDir);
});

const bar = (page: Page) =>
  page.getByRole("toolbar", { name: /^(Selection|Edit) actions$/ });

const glyphs = (page: Page) =>
  page.locator(".lane-row").first().locator(".seam-mark .sys-seam-hit");

async function historyLength(page: Page): Promise<number> {
  const body = (await projectJson(page, projectPath)) as unknown as {
    history?: { entries?: unknown[] };
  };
  return body.history?.entries?.length ?? 0;
}

async function historyCursor(page: Page): Promise<number> {
  const body = (await projectJson(page, projectPath)) as unknown as {
    history: { cursor: number };
  };
  return body.history.cursor;
}

async function waiveRefineGate(page: Page): Promise<void> {
  await page.request.post("/api/transcript/refine/waive", {
    data: { path: projectPath, reason: "e2e seams" },
  });
}

async function blurFocus(page: Page): Promise<void> {
  await page.evaluate(() => {
    if (document.activeElement instanceof HTMLElement)
      document.activeElement.blur();
  });
}

async function cutTwoRanges(page: Page): Promise<void> {
  const command = (payload: Record<string, unknown>) =>
    postDocumentCommand(
      page,
      "e2e-seams",
      "CutRange",
      { ...payload, mode: "ripple" },
      projectPath,
    );
  await waiveRefineGate(page);
  await command({ start: 40, end: 50 });
  await waiveRefineGate(page);
  await command({ start: 5, end: 15 });
}

async function openEdit(page: Page): Promise<void> {
  await openProject(page, projectPath);
  await goToStage(page, "edit");
  await expect(
    page.locator(".lane-row").first().locator(".clip-block"),
  ).not.toHaveCount(0);
}

async function splitAtPlayhead(page: Page): Promise<void> {
  await page.evaluate(() => {
    if (document.activeElement instanceof HTMLElement)
      document.activeElement.blur();
  });
  await page.keyboard.press("Home");
  await page.keyboard.press("ArrowRight");
  await page.keyboard.press("ArrowRight");
  await page.keyboard.press("ControlOrMeta+K");
}

// On a phone the Split toast covers the top of the seam's hit target. A click
// it intercepts makes Playwright rescroll the timeline, which leaves the glyph
// under the track headers or a coach tip for good.
async function dismissToast(page: Page): Promise<void> {
  const messages = page.getByRole("region", { name: "Status messages" });
  await messages.getByRole("button", { name: "Dismiss" }).click();
  await expect(messages.locator(".ui-toast")).toHaveCount(0);
}

async function expectBarNames(page: Page, names: string[]): Promise<void> {
  const group = bar(page);
  await expect(group).toBeVisible();
  for (const name of names) {
    await expect(
      group.getByRole(name === "Join type" ? "group" : "button", { name }),
    ).toBeVisible();
  }
}

test.describe("Seam selection", () => {
  test("a cut seam selects from its glyph, Keep restores it in one History entry, Undo cuts it again", async ({
    page,
  }) => {
    await openEdit(page);
    await cutTwoRanges(page);
    await expect(
      page.locator(".lane-row").first().locator(".clip-block"),
    ).toHaveCount(3);
    const before = await historyLength(page);

    const glyph = glyphs(page).first();
    await glyph.click();
    await expect(glyph).toHaveAttribute("aria-pressed", "true");
    await expectBarNames(page, [
      "Hear",
      "Join type",
      "Keep",
      "Comment",
      "Inspect",
    ]);

    await bar(page).getByRole("button", { name: "Keep", exact: true }).click();
    await expect(
      page.locator(".lane-row").first().locator(".clip-block"),
    ).toHaveCount(4);
    await expect.poll(() => historyLength(page)).toBe(before + 1);

    await page.keyboard.press("ControlOrMeta+Z");
    await expect(
      page.locator(".lane-row").first().locator(".clip-block"),
    ).toHaveCount(3);
  });

  test("a split seam is selectable and offers no Keep", async ({ page }) => {
    await openEdit(page);
    const lane = page.locator(".lane-row").first();
    const clips = lane.locator(".clip-block");
    const start = await clips.count();
    await splitAtPlayhead(page);
    await expect(clips).toHaveCount(start + 1);
    const glyph = glyphs(page).first();
    await glyph.click();
    await expect(glyph).toHaveAttribute("aria-pressed", "true");
    await expectBarNames(page, ["Hear", "Join type", "Comment", "Inspect"]);
    await expect(
      bar(page).getByRole("button", { name: "Keep", exact: true }),
    ).toHaveCount(0);
  });

  test("the Script pill and the Seam diamond select the same seam", async ({
    page,
  }) => {
    await openEdit(page);
    await cutTwoRanges(page);
    await openProject(page, projectPath);
    await goToStage(page, "edit");
    const glyph = glyphs(page).first();
    await expect(glyph).toBeVisible();
    await glyph.click();
    await expect(glyph).toHaveAttribute("aria-pressed", "true");
    await page.keyboard.press("Escape");
    await page.keyboard.press("Escape");
    await expect(glyph).toHaveAttribute("aria-pressed", "false");
    const pill = page.locator(".sys-script-pill button").first();
    await pill.click();
    await expect(glyph).toHaveAttribute("aria-pressed", "true");
  });

  test("the join type persists after a reload and the length survives Undo and Redo with the sheet open", async ({
    page,
  }) => {
    await openEdit(page);
    await splitAtPlayhead(page);
    const glyph = glyphs(page).first();
    await glyph.click();
    const join = bar(page).getByRole("group", { name: "Join type" });
    await join.getByRole("button", { name: "Fade", exact: true }).click();
    await expect(
      join.getByRole("button", { name: "Fade", exact: true }),
    ).toHaveAttribute("aria-pressed", "true");

    await page.reload();
    await goToStage(page, "edit");
    await glyphs(page).first().click();
    await expect(
      bar(page)
        .getByRole("group", { name: "Join type" })
        .getByRole("button", { name: "Fade", exact: true }),
    ).toHaveAttribute("aria-pressed", "true");

    await inspectSelection(page);
    const length = page.getByRole("spinbutton", { name: "Length" });
    await expect(length).toBeVisible();
    const saved = await length.getAttribute("aria-valuenow");
    await length.focus();
    await page.keyboard.press("ArrowUp");
    await expect(length).not.toHaveAttribute("aria-valuenow", saved ?? "");
    const changed = await length.getAttribute("aria-valuenow");

    await blurFocus(page);
    await page.keyboard.press("ControlOrMeta+Z");
    await expect(length).toHaveAttribute("aria-valuenow", saved ?? "");
    await blurFocus(page);
    await page.keyboard.press("ControlOrMeta+Shift+Z");
    await expect(length).toHaveAttribute("aria-valuenow", changed ?? "");
  });

  test("on a phone the seam sheet docks with the bar", async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 780 });
    await openEdit(page);
    await phone.show(page, "timeline");
    await splitAtPlayhead(page);
    await dismissToast(page);
    const glyph = glyphs(page).first();
    await glyph.click();
    await inspectSelection(page);
    const sheet: Locator = page.getByRole("dialog", {
      name: "Inspector",
      exact: true,
    });
    await expect(sheet).toBeVisible();
    await expect(sheet.getByRole("spinbutton", { name: "Length" })).toHaveCount(
      1,
    );
  });
});

async function leftSourceEnd(page: Page): Promise<number> {
  const lane = (await projectJson(page, projectPath)).clips.tracks.reference;
  const first = [...(lane ?? [])].sort(
    (a, b) => a.timeline_start - b.timeline_start,
  )[0];
  if (!first) throw new Error("no clip");
  return first.source_end;
}

test.describe("Seam roll from the sheet", () => {
  test("an Offset roll is one History entry, Undo restores it and A/B plays", async ({
    page,
  }) => {
    await openEdit(page);
    await splitAtPlayhead(page);
    await glyphs(page).first().click();
    await inspectSelection(page);
    const offset = page.getByRole("spinbutton", { name: "Offset" });
    await expect(offset).toBeVisible();
    await expect(offset).toHaveAttribute("aria-valuenow", "0");
    await expect(page.getByText("Roll the seam to compare")).toBeVisible();
    await expectPageAxeClean(page, ".sys-inspector");

    const origin = await leftSourceEnd(page);
    const before = await historyLength(page);
    await setScrub(page, offset, "20");
    await expect.poll(() => historyLength(page)).toBe(before + 1);
    await expect.poll(() => leftSourceEnd(page)).toBeCloseTo(origin + 0.02, 6);
    await expect(offset).toHaveAttribute("aria-valuenow", "20");

    const audition = page.waitForResponse(
      (r) =>
        r.url().includes("/api/boundary/audition") &&
        r.request().method() === "POST",
    );
    await page
      .locator(".sys-inspector")
      .getByRole("button", { name: "A", exact: true })
      .click();
    expect((await audition).ok()).toBe(true);
    const reaudition = page.waitForResponse(
      (r) =>
        r.url().includes("/api/boundary/audition") &&
        r.request().method() === "POST",
    );
    await postDocumentCommand(
      page,
      "e2e-seams",
      "SetTrackFader",
      { track_id: "reference", fader_db: -9 },
      projectPath,
    );
    await page
      .locator(".sys-inspector")
      .getByRole("button", { name: "A", exact: true })
      .click();
    expect((await reaudition).ok()).toBe(true);
    await expectPageAxeClean(page, ".sys-inspector");

    for (let undone = 0; undone < 2; undone++) {
      const cursor = await historyCursor(page);
      await blurFocus(page);
      await page.keyboard.press("ControlOrMeta+Z");
      await expect.poll(() => historyCursor(page)).toBeLessThan(cursor);
    }
    await expect.poll(() => leftSourceEnd(page)).toBeCloseTo(origin, 6);
    await expect(offset).toHaveAttribute("aria-valuenow", "0");
    await expect(page.getByText("Roll the seam to compare")).toBeVisible();
  });

  test("rolling a cut seam from its Script pill still saves one entry", async ({
    page,
  }) => {
    await openEdit(page);
    await cutTwoRanges(page);
    await openProject(page, projectPath);
    await goToStage(page, "edit");
    await openPanel(page, "transcript");
    const before = await historyLength(page);
    const pill = page.locator("[data-seam-id]").first();
    await pill.scrollIntoViewIfNeeded();
    const box = await pill
      .locator('.sys-seam-edge[data-side="right"]')
      .boundingBox();
    if (!box) throw new Error("no pill edge");
    const x = box.x + box.width / 2;
    const y = box.y + box.height / 2;
    await page.mouse.move(x, y);
    await page.mouse.down();
    await page.mouse.move(x + 40, y, { steps: 5 });
    await page.mouse.up();
    await expect.poll(() => historyLength(page)).toBe(before + 1);
  });

  test("Escape drops a roll held from a Script pill edge: the press keeps the focus on the seam and its tip closed", async ({
    page,
  }) => {
    await openEdit(page);
    await cutTwoRanges(page);
    await openProject(page, projectPath);
    await goToStage(page, "edit");
    await openPanel(page, "transcript");
    const before = await historyLength(page);
    const rolls: unknown[] = [];
    page.on("request", (request) => {
      if (
        request.method() === "POST" &&
        request.url().includes("/api/document/command") &&
        (request.postDataJSON() as { type?: string }).type === "RollClipJoin"
      )
        rolls.push(request.postDataJSON());
    });
    const pill = page.locator("[data-seam-id]").first();
    await pill.scrollIntoViewIfNeeded();
    const hit = pill.locator(".sys-seam-hit");
    const tip = page.locator(".ui-tip");
    await hit.hover();
    await expect(tip).toBeVisible();
    const box = await pill
      .locator('.sys-seam-edge[data-side="right"]')
      .boundingBox();
    if (!box) throw new Error("no pill edge");
    const x = box.x + box.width / 2;
    const y = box.y + box.height / 2;
    await page.mouse.move(x, y);
    await expect(tip).toBeVisible();
    await page.mouse.down();
    await expect(hit).toBeFocused();
    await expect(tip).toHaveCount(0);
    await page.mouse.move(x + 40, y, { steps: 5 });
    const readout = pill.locator(".sys-seam-readout");
    await expect(readout).toHaveText(/^\+\d+ ms$/);
    await expect(hit).toBeFocused();
    await expect(tip).toHaveCount(0);
    await page.keyboard.press("Escape");
    await expect(readout).toHaveCount(0);
    await page.mouse.move(x + 80, y, { steps: 5 });
    await expect(readout).toHaveCount(0);
    await page.mouse.up();
    await page.evaluate(
      () => new Promise((done) => requestAnimationFrame(() => done(null))),
    );
    expect(rolls).toEqual([]);
    expect(await historyLength(page)).toBe(before);
  });

  test.describe("on a phone", () => {
    test.use({ hasTouch: true });

    test("a tap-typed Offset rolls once and the sheet passes axe", async ({
      page,
    }) => {
      await page.setViewportSize({ width: 390, height: 780 });
      await openEdit(page);
      await phone.show(page, "timeline");
      await splitAtPlayhead(page);
      await dismissToast(page);
      await glyphs(page).first().click();
      await inspectSelection(page);
      const sheet = page.getByRole("dialog", {
        name: "Inspector",
        exact: true,
      });
      const offset = sheet.getByRole("spinbutton", { name: "Offset" });
      await expect(offset).toBeVisible();
      const box = await offset.boundingBox();
      expect(box?.height ?? 0).toBeGreaterThanOrEqual(24);
      const before = await historyLength(page);
      await offset.tap();
      const input = sheet.getByRole("textbox", { name: "Offset" });
      await input.fill("15");
      await input.press("Enter");
      await expect.poll(() => historyLength(page)).toBe(before + 1);
      await expect(offset).toHaveAttribute("aria-valuenow", "15");
      await expect(
        sheet.getByRole("button", { name: "A", exact: true }),
      ).toBeVisible();
      await expectPageAxeClean(page, '[role="dialog"]');
    });
  });
});
