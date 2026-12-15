import { readFileSync, writeFileSync } from "node:fs";
import { expect, type Page, test } from "@playwright/test";
import { e2eProjectPath } from "./env";
import {
  createRelocatedE2eProject,
  removeRelocatedE2eProject,
} from "./liveProject";
import { openSuggestedPendingEdit } from "./pendingEdit";
import { openPhoneTimeline } from "./phoneTimeline";
import { switchE2eProject } from "./shareableProject";
import { goToStage, openProject, phone } from "./stageNav";
import { inspectTrack } from "./trackHeader";
import { openScript, selectWord } from "./transcriptEdit";

const SIZES = [
  { width: 320, height: 640 },
  { width: 360, height: 740 },
  { width: 390, height: 844 },
];

const LONG_NAME = "Dr. Alexandra Whitmore";

let projectPath: string;
let workspaceDir: string;

test.beforeEach(async () => {
  const fixture = createRelocatedE2eProject("sharecut-e2e-dock-name-");
  projectPath = fixture.projectPath;
  workspaceDir = fixture.workspaceDir;
  await switchE2eProject(projectPath);
});

test.afterEach(async () => {
  await switchE2eProject(e2eProjectPath);
  if (workspaceDir) removeRelocatedE2eProject(workspaceDir);
});

const bar = (page: Page) => page.getByRole("group", { name: "Edit actions" });
const startSlot = (page: Page) => bar(page).locator(".sys-dock-slot--start");
const objectOf = (page: Page) => bar(page).locator(".sys-actions-object");
const nameOf = (page: Page) => bar(page).locator(".sys-actions-object-name");

async function startVerbs(page: Page): Promise<string[]> {
  return startSlot(page)
    .locator("button")
    .evaluateAll((buttons) =>
      buttons.map(
        (button) =>
          button.getAttribute("aria-label") ??
          (button.textContent ?? "").trim(),
      ),
    );
}

async function expectDockFits(page: Page, width: number) {
  await expect(bar(page)).toBeVisible();
  await expect
    .poll(() =>
      startSlot(page).evaluate((el) => el.scrollWidth - el.clientWidth),
    )
    .toBeLessThanOrEqual(1);
  for (const button of await bar(page).getByRole("button").all())
    await expect(button).toBeInViewport({ ratio: 1 });
  const scroll = await page.evaluate(
    () => document.documentElement.scrollWidth,
  );
  expect(scroll).toBeLessThanOrEqual(width);
}

async function expectNameFirst(page: Page, text: string) {
  const name = nameOf(page);
  await expect(name).toHaveText(text);
  await expect(name).toBeVisible();
  await expect(objectOf(page)).toHaveAttribute("title", text);
  await expect(objectOf(page).locator("svg")).toBeHidden();
  const fit = await name.evaluate((el) => ({
    client: el.clientWidth,
    scroll: el.scrollWidth,
  }));
  expect(fit.client, "the name is not clipped").toBeGreaterThanOrEqual(
    fit.scroll,
  );
  const nameBox = await name.boundingBox();
  const firstVerb = await startSlot(page)
    .locator("button")
    .first()
    .boundingBox();
  if (!nameBox || !firstVerb) throw new Error("the dock has no boxes");
  expect(nameBox.x + nameBox.width).toBeLessThanOrEqual(firstVerb.x + 1);
}

async function selectClip(page: Page) {
  await openProject(page, projectPath);
  await goToStage(page, "edit");
  await phone.showTimeline(page);
  const clip = page.locator(".clip-hit").first();
  await clip.tap();
  await expect(clip).toHaveAttribute("aria-pressed", "true");
}

async function selectTrackAtDock(page: Page) {
  await openProject(page, projectPath);
  await goToStage(page, "edit");
  await phone.showTimeline(page);
  await inspectTrack(page, page.locator(".sys-track-main").first(), "tap");
  const sheet = page.getByRole("dialog", { name: "Inspector", exact: true });
  const grip = sheet.getByRole("slider", { name: "Sheet height" });
  await grip.focus();
  await grip.press("Home");
  await expect(grip).toHaveAttribute("aria-valuetext", "Dock");
}

async function labelTracks(label: string) {
  const project = JSON.parse(readFileSync(projectPath, "utf8")) as {
    timeline: { tracks: { label?: string }[] };
  };
  for (const track of project.timeline.tracks) track.label = label;
  writeFileSync(projectPath, `${JSON.stringify(project, null, 2)}\n`);
  await switchE2eProject(projectPath);
}

for (const { width, height } of SIZES) {
  test.describe(`${width}x${height} at a 16 px root`, () => {
    test.use({
      viewport: { width, height },
      hasTouch: true,
      isMobile: true,
      reducedMotion: "reduce",
    });

    test("a clip with the sheet closed leads with its name", async ({
      page,
    }) => {
      await selectClip(page);
      await expectDockFits(page, width);
      await expectNameFirst(page, "reference");
      expect(await startVerbs(page)).toEqual(
        width === 390
          ? ["Hear", "Split", "Comment", "More"]
          : ["Hear", "Split", "More"],
      );
    });

    test("a track with the sheet at the dock leads with its name", async ({
      page,
    }) => {
      await selectTrackAtDock(page);
      await expectDockFits(page, width);
      await expectNameFirst(page, "reference");
      expect(await startVerbs(page)).toEqual(
        width === 390
          ? ["Hear", "Export", "Remove", "More"]
          : ["Hear", "Export", "More"],
      );
    });

    test("a long name is clipped with an ellipsis and keeps its title", async ({
      page,
    }) => {
      await labelTracks(LONG_NAME);
      await selectTrackAtDock(page);
      await expectDockFits(page, width);
      await expect(objectOf(page)).toHaveAttribute("title", LONG_NAME);
      const name = nameOf(page);
      await expect(name).toHaveText(LONG_NAME);
      const fit = await name.evaluate((el) => ({
        client: el.clientWidth,
        scroll: el.scrollWidth,
      }));
      expect(fit.scroll).toBeGreaterThan(fit.client);
      const box = await objectOf(page).boundingBox();
      expect(box?.width).toBeLessThanOrEqual(width === 320 ? 67 : 97);
    });

    test("a pending edit keeps Hear A, Hear B and its Cut and reads its name", async ({
      page,
    }) => {
      await page.setViewportSize({ width: 1280, height: 800 });
      await openSuggestedPendingEdit(page, projectPath, {
        reason: "filler:um",
        inspect: false,
      });
      await page.setViewportSize({ width, height });
      await openPhoneTimeline(page);
      await expectDockFits(page, width);
      await expect(objectOf(page)).toContainText("Suggestion");
      const hidden = await objectOf(page).boundingBox();
      expect(hidden?.width).toBeLessThanOrEqual(1);
      const verbs = await startVerbs(page);
      expect(verbs.slice(0, 2)).toEqual(["Hear before", "Hear after"]);
      if (width === 390) expect(verbs).toContain("Keep");
      await expect(
        bar(page).getByRole("button", { name: "Cut", exact: true }),
      ).toBeVisible();
    });

    test("a word keeps its verbs and reads its name", async ({ page }) => {
      await openProject(page, projectPath);
      await phone.showText(page);
      const list = await openScript(page);
      await selectWord(page, list.locator(".sys-script-word").nth(3));
      await expect(
        list.locator(".sys-script-word[data-selected]"),
      ).not.toHaveCount(0);
      await expectDockFits(page, width);
      await expect(objectOf(page)).toContainText("Word");
      const hidden = await objectOf(page).boundingBox();
      expect(hidden?.width).toBeLessThanOrEqual(1);
      const dock = bar(page);
      for (const name of ["Hear", "Split", "Comment"])
        await expect(dock.getByRole("button", { name })).toBeVisible();
      const fix = dock.getByRole("button", { name: /^Fix text/ });
      if (width === 320) await expect(fix).toHaveCount(0);
      else await expect(fix).toBeVisible();
      await expect(
        dock.getByRole("button", { name: "Cut", exact: true }),
      ).toBeVisible();
    });
  });
}

test.describe("at a 24 px root", () => {
  test.use({
    viewport: { width: 390, height: 844 },
    hasTouch: true,
    isMobile: true,
  });

  test("the phone dock is absent", async ({ page }) => {
    await selectClip(page);
    await expect(bar(page)).toBeVisible();
    await page.locator("html").evaluate((root) => {
      root.style.fontSize = "24px";
    });
    await expect(bar(page)).toBeHidden();
  });
});
