import { expect, type Locator, type Page, test } from "@playwright/test";
import { expectPageAxeClean } from "./axe";
import { postDocumentCommand } from "./documentCommand";
import { e2eProjectPath } from "./env";
import {
  createRelocatedE2eProject,
  removeRelocatedE2eProject,
} from "./liveProject";
import { expectPlaybackProgress } from "./playback";
import { switchE2eProject } from "./shareableProject";
import { openPanel, openProject, setAudition } from "./stageNav";
import { parseTimecodeSec } from "./timecode";

const CLIENT_ID = "e2e-space-plays";

let projectPath: string;
let workspaceDir: string;

test.use({ viewport: { width: 1280, height: 800 } });

test.beforeEach(async () => {
  const fixture = createRelocatedE2eProject("sharecut-e2e-space-plays-");
  projectPath = fixture.projectPath;
  workspaceDir = fixture.workspaceDir;
  await switchE2eProject(projectPath);
});

test.afterEach(async () => {
  await switchE2eProject(e2eProjectPath);
  if (workspaceDir) removeRelocatedE2eProject(workspaceDir);
});

const playToggle = (page: Page) => page.locator(".sys-play-btn").first();
const clock = (page: Page) => page.locator(".sys-player-now").first();
const words = (page: Page) =>
  page.locator(
    '.sys-script-body .sys-script-word[data-word-key^="reference:"]',
  );

async function suggestCut(page: Page, start: number, end: number) {
  const trackId = await page.evaluate(async (path) => {
    const response = await fetch(
      `/api/project?path=${encodeURIComponent(path)}&phase=shell`,
    );
    const project = (await response.json()) as {
      tracks: { id: string; role?: string }[];
    };
    return project.tracks.find((track) => track.role === "dialogue")?.id;
  }, projectPath);
  expect(trackId).toBeTruthy();
  await postDocumentCommand(
    page,
    CLIENT_ID,
    "SuggestPendingEdit",
    { track_id: trackId, start, end, reason: "guest:suggest" },
    projectPath,
  );
}

async function dialogueLaneCount(page: Page): Promise<number> {
  return page.evaluate(async (path) => {
    const response = await fetch(
      `/api/project?path=${encodeURIComponent(path)}&phase=shell`,
    );
    const project = (await response.json()) as {
      tracks: { role?: string }[];
    };
    return project.tracks.filter((track) => track.role === "dialogue").length;
  }, projectPath);
}

async function openScene(page: Page): Promise<void> {
  await openProject(page, projectPath);
  await suggestCut(page, 38, 40);
  await openProject(page, projectPath);
  await setAudition(page, "raw");
  await openPanel(page, "transcript");
  await expect(words(page).first()).toBeVisible();
  await words(page).nth(2).click();
  await words(page)
    .nth(8)
    .click({ modifiers: ["Shift"] });
  await page
    .getByRole("toolbar", { name: "Selection actions" })
    .getByRole("button", { name: "Cut", exact: true })
    .click();
  await expect(page.locator(".sys-script-pill .sys-seam-hit")).toHaveCount(1);
  await expect(page.locator(".timeline-area .sys-seam-hit")).toHaveCount(
    await dialogueLaneCount(page),
  );
  await expect(page.locator(".sys-script-run").first()).toBeVisible();
  await expect(page.locator(".pending-hit").first()).toBeVisible();
}

async function picked(page: Page): Promise<string[]> {
  return page.evaluate(() =>
    [
      ...document.querySelectorAll(
        '[aria-pressed="true"], [data-selected], .clip-block.selected, .pending-overlay.selected',
      ),
    ].map(
      (el) =>
        `${el.className}|${el.getAttribute("aria-label") ?? ""}|${el.getAttribute("aria-pressed") ?? ""}`,
    ),
  );
}

async function expectSpacePlaysInPlace(page: Page, target: Locator) {
  await expect(playToggle(page)).toHaveAttribute("aria-label", "Play");
  const before = await picked(page);
  const start = parseTimecodeSec(await clock(page).innerText());
  await expect(target).toBeFocused();
  await page.keyboard.press("Space");
  await expect(playToggle(page)).toHaveAttribute("aria-label", "Pause");
  await expectPlaybackProgress(clock(page), start);
  await page.keyboard.press("Space");
  await expect(playToggle(page)).toHaveAttribute("aria-label", "Play");
  await expect(target).toBeFocused();
  expect(await picked(page)).toEqual(before);
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(page.getByRole("menu")).toHaveCount(0);
}

test("Space plays and pauses from every focused Script and timeline object without selecting it", async ({
  page,
}) => {
  await openScene(page);
  const script = page.locator(".sys-script-body");
  const targets: [string, () => Locator][] = [
    ["a Script word", () => words(page).nth(6)],
    ["a suggestion run", () => script.locator(".sys-script-run").first()],
    ["a cut pill", () => script.locator(".sys-seam-hit").first()],
    ["a margin time", () => script.locator('[data-margin="time"]').first()],
    [
      "a margin speaker",
      () => script.locator('[data-margin="speaker"]').first(),
    ],
    ["the first clip", () => page.locator(".clip-hit").first()],
    ["the last clip", () => page.locator(".clip-hit").last()],
    ["a pending edit", () => page.locator(".pending-hit").first()],
    [
      "a timeline seam",
      () => page.locator(".timeline-area .sys-seam-hit").first(),
    ],
  ];
  for (const [, locate] of targets) {
    const target = locate();
    await target.focus();
    await expectSpacePlaysInPlace(page, target);
  }
});

test("Space on a clicked Script word plays and keeps the caret", async ({
  page,
}) => {
  await openScene(page);
  const word = words(page).nth(6);
  const caret = page.locator(".sys-script-caret[data-own]");
  await word.click();
  await expect(caret).toHaveCount(1);
  await expect(word).not.toHaveAttribute("data-selected");
  await expectSpacePlaysInPlace(page, word);
  await expect(caret).toHaveCount(1);
  await expect(word).not.toHaveAttribute("data-selected");
});

test("controls keep their native Space", async ({ page }) => {
  await openScene(page);
  const play = playToggle(page);
  await play.focus();
  await page.keyboard.press("Space");
  await expect(play).toHaveAttribute("aria-label", "Pause");
  await page.keyboard.press("Space");
  await expect(play).toHaveAttribute("aria-label", "Play");

  const speed = page.getByRole("button", { name: /^Playback speed/ }).first();
  const rate = await speed.getAttribute("aria-label");
  await speed.focus();
  await page.keyboard.press("Space");
  await expect(speed).not.toHaveAttribute("aria-label", rate ?? "");
  await expect(play).toHaveAttribute("aria-label", "Play");

  await page.locator(".clip-hit").first().click();
  for (const handle of [".fade-corner.in", ".trim-handle.in"]) {
    const control = page.locator(handle).first();
    await control.focus();
    await page.keyboard.press("Space");
    await expect(control).toBeFocused();
    await expect(play).toHaveAttribute("aria-label", "Play");
  }

  await page.getByRole("button", { name: "Find in transcript" }).click();
  const find = page.getByRole("searchbox", { name: "Find" });
  await find.fill("a");
  await page.keyboard.press("Space");
  await expect(find).toHaveValue("a ");
  await expect(play).toHaveAttribute("aria-label", "Play");
});

test("Enter still selects and seeks, and Shift+Space still hears", async ({
  page,
}) => {
  await openScene(page);
  const word = words(page).nth(6);
  await word.focus();
  const start = await clock(page).innerText();
  await page.keyboard.press("Enter");
  await expect(word).toHaveAttribute("data-selected");
  await expect(clock(page)).not.toHaveText(start);
  await page.keyboard.press("Shift+Space");
  await expect(playToggle(page)).toHaveAttribute("aria-label", "Pause");
  await page.keyboard.press("Space");
  await expect(playToggle(page)).toHaveAttribute("aria-label", "Play");

  const run = page.locator(".sys-script-body .sys-script-run").first();
  await run.focus();
  await page.keyboard.press("Enter");
  await expect(run).toHaveAttribute("aria-pressed", "true");
  const clip = page.locator(".clip-hit").first();
  await clip.focus();
  await page.keyboard.press("Enter");
  await expect(clip).toHaveAttribute("aria-pressed", "true");
});

test("Space on a focused word places the caret natively once Play is remapped off Space", async ({
  page,
}) => {
  await page.addInitScript(() => {
    window.localStorage.setItem(
      "sharecut.keymap.overrides",
      JSON.stringify({ "transport.togglePlay": ["P"] }),
    );
  });
  await openScene(page);
  const word = words(page).nth(6);
  await word.focus();
  const key = await word.getAttribute("data-word-key");
  const caret = page.locator(
    `.sys-script-caret[data-own] + [data-word-key="${key}"]`,
  );
  await page.keyboard.press("Space");
  await expect(caret).toHaveCount(1);
  await expect(word).not.toHaveAttribute("data-selected");
  await expect(playToggle(page)).toHaveAttribute("aria-label", "Play");
});

test("holding Space on a word toggles once", async ({ page }) => {
  await openScene(page);
  const word = words(page).nth(6);
  await word.focus();
  for (let repeat = 0; repeat < 12; repeat++) await page.keyboard.down("Space");
  await page.keyboard.up("Space");
  await expect(playToggle(page)).toHaveAttribute("aria-label", "Pause");
  await expect
    .poll(async () => playToggle(page).getAttribute("aria-label"))
    .toBe("Pause");
  await expect(word).toBeFocused();
});

test("the Script and the timeline stay free of accessibility violations with a word focused", async ({
  page,
}) => {
  await openScene(page);
  await words(page).nth(6).focus();
  await page.keyboard.press("Space");
  await expect(playToggle(page)).toHaveAttribute("aria-label", "Pause");
  await expectPageAxeClean(page);
});
