import { readFileSync, writeFileSync } from "node:fs";
import { expect, type Locator, type Page, test } from "@playwright/test";
import { postDocumentCommand } from "../e2e/documentCommand";
import { e2eProjectPath } from "../e2e/env";
import { newFinger } from "../e2e/finger";
import {
  createRelocatedE2eProject,
  removeRelocatedE2eProject,
} from "../e2e/liveProject";
import { expectNoNativeTips } from "../e2e/nativeTips";
import { switchE2eProject } from "../e2e/shareableProject";
import { goToStage, openPanel, openProject } from "../e2e/stageNav";

let projectPath: string;
let workspaceDir: string;

test.beforeEach(async () => {
  const fixture = createRelocatedE2eProject("sharecut-compat-tooltip-");
  projectPath = fixture.projectPath;
  workspaceDir = fixture.workspaceDir;
  const project = JSON.parse(readFileSync(projectPath, "utf8")) as {
    editorial: { chapters: { time: number; title: string }[] };
  };
  project.editorial.chapters = [
    { time: 2, title: "Opening" },
    { time: 14, title: "Interview" },
  ];
  writeFileSync(projectPath, `${JSON.stringify(project, null, 2)}\n`);
  await switchE2eProject(projectPath);
});

test.afterEach(async () => {
  await switchE2eProject(e2eProjectPath);
  if (workspaceDir) removeRelocatedE2eProject(workspaceDir);
});

function addClipIdea() {
  const project = JSON.parse(readFileSync(projectPath, "utf8")) as {
    timeline: { tracks: { id: string }[] };
    social: { clip_candidates: unknown[] };
  };
  project.social.clip_candidates = [
    {
      id: "e2e-idea",
      track_id: project.timeline.tracks[0]?.id,
      start: 18,
      end: 24,
      score: 0.8,
      title_suggestion: "Best joke",
    },
  ];
  writeFileSync(projectPath, `${JSON.stringify(project, null, 2)}\n`);
}

const tooltip = (page: Page) => page.locator(".ui-tip");
const marker = (page: Page, title: string) =>
  page.getByRole("button", { name: new RegExp(`^Chapter ${title},`) });

async function centre(locator: Locator) {
  const box = await locator.boundingBox();
  if (!box) throw new Error("no box");
  return { x: box.x + box.width / 2, y: box.y + box.height / 2 };
}

const AWAY = { x: 400, y: 640 };

async function hover(page: Page, target: Locator) {
  const at = await centre(target);
  await page.mouse.move(at.x, at.y);
}

async function open(page: Page) {
  await page.clock.install({ time: new Date("2026-01-01T00:00:00Z") });
  await openProject(page, projectPath);
  await expect(marker(page, "Opening")).toBeVisible();
  await page.clock.pauseAt(new Date("2026-01-01T00:01:00Z"));
}

const drawn = (page: Page) =>
  tooltip(page).evaluate((el) => ({
    className: el.className,
    html: el.innerHTML,
  }));

const described = (target: Locator) =>
  target.evaluate((el) => [
    el.getAttribute("aria-describedby"),
    el.getAttribute("aria-description"),
    el.getAttribute("title"),
  ]);

async function focusByKeyboard(page: Page, target: Locator) {
  await target.focus();
  await page.keyboard.press("Shift+Tab");
  await page.keyboard.press("Tab");
  await expect(target).toBeFocused();
}

async function boxOf(locator: Locator) {
  const box = await locator.boundingBox();
  if (!box) throw new Error("no box");
  return box;
}

async function hoverMatchesFocus(
  page: Page,
  scheme: "light" | "dark",
  screenshot: string,
) {
  await page.emulateMedia({ colorScheme: scheme });
  await open(page);
  const opening = marker(page, "Opening");

  await focusByKeyboard(page, opening);
  await expect(tooltip(page)).toHaveCount(1);
  const byFocus = await drawn(page);
  await page.keyboard.press("Escape");
  await expect(tooltip(page)).toHaveCount(0);
  await opening.blur();

  await hover(page, opening);
  await page.clock.runFor(499);
  await expect(tooltip(page)).toHaveCount(0);
  await page.clock.runFor(1);
  await expect(tooltip(page)).toHaveCount(1);
  expect(await drawn(page)).toEqual(byFocus);
  await expect(tooltip(page)).toContainText("Opening");
  await expect(tooltip(page)).toHaveAttribute("aria-hidden", "true");
  expect(await described(opening)).toEqual([null, null, null]);
  await expectNoNativeTips(page);
  await page.clock.resume();
  await page.screenshot({
    path: screenshot,
    animations: "disabled",
  });
}

test.describe("desktop 1280x800", () => {
  test.use({ viewport: { width: 1280, height: 800 } });

  test("hover at 500 ms draws the bubble keyboard focus draws, in light", async ({
    page,
  }, info) => {
    await hoverMatchesFocus(page, "light", info.outputPath("tooltip.png"));
  });

  test("hover at 500 ms draws the bubble keyboard focus draws, in dark", async ({
    page,
  }, info) => {
    await hoverMatchesFocus(page, "dark", info.outputPath("tooltip.png"));
  });

  test("a neighbour opens at once, the bubble can be reached and takes no click", async ({
    page,
  }) => {
    await open(page);
    await hover(page, marker(page, "Opening"));
    await page.clock.runFor(500);
    await expect(tooltip(page)).toContainText("Opening");

    await hover(page, marker(page, "Interview"));
    await expect(tooltip(page)).toContainText("Interview");
    await expect(tooltip(page)).toHaveCount(1);

    const at = await centre(tooltip(page));
    await page.mouse.move(at.x, at.y, { steps: 6 });
    await page.clock.runFor(1000);
    await expect(tooltip(page)).toContainText("Interview");
    expect(
      await page.evaluate(
        ([x, y]) =>
          document
            .elementFromPoint(x as number, y as number)
            ?.closest(".ui-tip") != null,
        [at.x, at.y],
      ),
    ).toBe(false);
    await page.mouse.down();
    await expect(tooltip(page)).toHaveCount(0);
    await page.mouse.up();
  });

  test("a clip's tip leaves when the pointer works away from its spot", async ({
    page,
  }) => {
    await open(page);
    const clip = page.locator(".clip-hit").first();
    const box = await boxOf(clip);
    expect(box.width).toBeGreaterThan(320);
    const at = { x: box.x + 40, y: box.y + box.height / 2 };
    await page.mouse.move(at.x, at.y);
    await page.clock.runFor(500);
    await expect(tooltip(page)).toContainText("Select ");

    const onBubble = await boxOf(tooltip(page));
    await page.mouse.move(
      onBubble.x + onBubble.width * 0.75,
      onBubble.y + onBubble.height / 2,
      { steps: 20 },
    );
    await expect(tooltip(page)).toHaveCount(1);

    await page.mouse.move(at.x + 280, at.y, { steps: 6 });
    await expect(tooltip(page)).toHaveCount(0);
    await page.clock.runFor(500);
    await expect(tooltip(page)).toHaveCount(1);
  });

  test("a focus bubble holds only for a pointer that came from its control", async ({
    page,
  }) => {
    await open(page);
    const opening = marker(page, "Opening");
    await focusByKeyboard(page, opening);
    await expect(tooltip(page)).toContainText("Opening");
    const at = await centre(tooltip(page));
    await page.evaluate(
      ([x, y]) =>
        document
          .elementFromPoint(x as number, y as number)
          ?.setAttribute("data-tip", "Under the bubble"),
      [at.x, at.y],
    );

    await hover(page, opening);
    await page.mouse.move(at.x, at.y, { steps: 6 });
    await page.clock.runFor(1000);
    await expect(tooltip(page)).toContainText("Opening");

    await page.mouse.move(AWAY.x, AWAY.y);
    await expect(tooltip(page)).toContainText("Opening");
    await page.mouse.move(at.x, at.y);
    await page.clock.runFor(500);
    await expect(tooltip(page)).toHaveText("Under the bubble");
  });

  test("a marker the arrows leave and come back to shows its tip", async ({
    page,
  }) => {
    addClipIdea();
    await switchE2eProject(projectPath);
    await open(page);
    const idea = page.getByRole("button", { name: /^Clip idea Best joke,/ });
    await focusByKeyboard(page, idea);
    await page.keyboard.press("Enter");
    await expect(idea).toHaveAttribute("aria-pressed", "true");
    await page.keyboard.press("Alt+ArrowRight");
    await expect(idea).not.toBeFocused();
    await page.keyboard.press("Alt+ArrowLeft");
    await expect(idea).toBeFocused();
    await expect(tooltip(page)).toContainText("Best joke");
  });

  test("content moving under a still pointer opens nothing and takes an open tip with it", async ({
    page,
  }) => {
    await open(page);
    const opening = marker(page, "Opening");
    const at = await centre(opening);
    const shift = (px: number) =>
      opening.evaluate((el, by) => {
        (el.parentElement as HTMLElement).style.translate = `${by}px 0`;
      }, px);

    await shift(300);
    await page.mouse.move(at.x, at.y);
    await shift(0);
    await page.clock.runFor(1000);
    await expect(tooltip(page)).toHaveCount(0);

    await page.mouse.move(at.x + 1, at.y);
    await page.clock.runFor(500);
    await expect(tooltip(page)).toHaveCount(1);
    await shift(300);
    await page.clock.runFor(100);
    await expect(tooltip(page)).toHaveCount(0);
  });

  test("a drag across a marker opens nothing", async ({ page }) => {
    await open(page);
    const at = await centre(marker(page, "Opening"));
    await page.mouse.move(AWAY.x, AWAY.y);
    await page.mouse.down();
    await page.mouse.move(at.x, at.y, { steps: 6 });
    await page.clock.runFor(1000);
    await expect(tooltip(page)).toHaveCount(0);
    await page.mouse.up();
  });

  test("a hover tip stays when Tab then lands on its control", async ({
    page,
  }) => {
    await open(page);
    const opening = marker(page, "Opening");
    await opening.focus();
    await page.keyboard.press("Shift+Tab");
    await hover(page, opening);
    await page.clock.runFor(500);
    await expect(tooltip(page)).toContainText("Opening");

    await page.keyboard.press("Tab");
    await expect(opening).toBeFocused();
    await page.mouse.move(AWAY.x, AWAY.y);
    await page.clock.runFor(1000);
    await expect(tooltip(page)).toContainText("Opening");
    await opening.blur();
    await expect(tooltip(page)).toHaveCount(0);
  });

  test("one Escape closes the focus tip and still reaches the dialog", async ({
    page,
  }) => {
    await openProject(page, projectPath);
    await expect(marker(page, "Opening")).toBeVisible();
    await page.keyboard.press("?");
    const dialog = page.getByRole("dialog");
    await expect(dialog).toBeVisible();
    const close = dialog.getByRole("button", { name: "Close", exact: true });
    await close.focus();
    await page.keyboard.press("Shift+Tab");
    await page.keyboard.press("Tab");
    await expect(close).toBeFocused();
    await expect(tooltip(page)).toContainText("Close (Esc)");
    await page.keyboard.press("Escape");
    await expect(tooltip(page)).toHaveCount(0);
    await expect(dialog).toBeHidden();
  });
});

test.describe("narrow window 1000x700", () => {
  test.use({ viewport: { width: 1000, height: 700 } });

  test("the tip of a 450-word cut stays inside the window", async ({
    page,
  }) => {
    await open(page);
    const interview = marker(page, "Interview");
    await interview.evaluate(
      (el, words) => el.setAttribute("data-tip-detail", words),
      Array.from({ length: 450 }, (_, i) => `word${i % 10}`).join(" "),
    );
    await hover(page, interview);
    await page.clock.runFor(500);
    const box = await boxOf(tooltip(page));
    expect(box.x).toBeGreaterThanOrEqual(0);
    expect(box.y).toBeGreaterThanOrEqual(0);
    expect(box.x + box.width).toBeLessThanOrEqual(1000);
    expect(box.y + box.height).toBeLessThanOrEqual(700);
  });
});

async function cutRange(page: Page) {
  await page.request.post("/api/transcript/refine/waive", {
    data: { path: projectPath, reason: "e2e tooltip" },
  });
  await postDocumentCommand(
    page,
    "e2e-tooltip",
    "CutRange",
    { start: 5, end: 15, mode: "ripple" },
    projectPath,
  );
}

test.describe("touch", () => {
  test.use({ viewport: { width: 1280, height: 800 }, hasTouch: true });

  test("a tap and a 600 ms hold open nothing", async ({
    page,
    context,
    browserName,
  }) => {
    await open(page);
    const opening = marker(page, "Opening");
    const finger = await newFinger(context, page, browserName);
    const at = await centre(opening);
    await finger.down(at);
    await page.clock.runFor(600);
    await expect(tooltip(page)).toHaveCount(0);
    await finger.up();
    await finger.tap(await centre(marker(page, "Interview")));
    await page.clock.runFor(600);
    await expect(tooltip(page)).toHaveCount(0);
  });

  test("Tab out of the View popover shows the eye's tip after a tap", async ({
    page,
  }) => {
    await openProject(page, projectPath);
    await goToStage(page, "edit");
    const eye = page.getByRole("button", { name: "View options" });
    await eye.tap();
    const popover = page.getByRole("dialog", { name: "View options" });
    const first = popover.getByRole("button").first();
    await expect(first).toBeFocused();
    // A tap silences script focus, and WebKit rings it only after a key has moved focus.
    await page.keyboard.press("Tab");
    await page.keyboard.press("Shift+Tab");
    await expect(first).toBeFocused();
    await page.keyboard.press("Shift+Tab");
    await expect(popover).toBeHidden();
    await expect(eye).toBeFocused();
    await expect(tooltip(page)).toContainText("View options");
  });
});

test.describe("touchscreen beside a mouse", () => {
  test.use({ viewport: { width: 1280, height: 800 } });

  test("holding and dragging a seam edge, with nothing focused, opens nothing", async ({
    page,
    context,
    browserName,
  }) => {
    await openProject(page, projectPath);
    await cutRange(page);
    await openProject(page, projectPath);
    await goToStage(page, "edit");
    await openPanel(page, "transcript");
    const pill = page.locator("[data-seam-id]").first();
    await pill.scrollIntoViewIfNeeded();
    const finger = await newFinger(context, page, browserName);
    const at = await centre(pill.locator('.sys-seam-edge[data-side="right"]'));
    await page.evaluate(() => {
      if (document.activeElement instanceof HTMLElement)
        document.activeElement.blur();
    });

    await finger.down(at);
    await expect(pill.locator(".sys-seam-hit")).toBeFocused();
    await expect(tooltip(page)).toHaveCount(0);
    await finger.move({ x: at.x + 40, y: at.y });
    await expect(pill.locator(".sys-seam-readout")).toBeVisible();
    await expect(tooltip(page)).toHaveCount(0);
    await finger.up();
    await expect(tooltip(page)).toHaveCount(0);
  });
});
