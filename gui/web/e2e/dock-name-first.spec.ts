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

const bar = (page: Page) => page.getByRole("toolbar", { name: "Edit actions" });
const startSlot = (page: Page) => bar(page).locator(".sys-dock-slot--start");
const objectOf = (page: Page) => bar(page).locator(".sys-actions-object");
const nameOf = (page: Page) => bar(page).locator(".sys-actions-object-name");

async function startVerbs(page: Page): Promise<string[]> {
  return startSlot(page)
    .locator("button:not(.sys-actions-object-cue)")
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

async function expectNameFirst(
  page: Page,
  text: string,
  { cue, fits }: { cue: boolean; fits: boolean },
) {
  const name = nameOf(page);
  await expect(name).toHaveText(text);
  await expect(name).toBeVisible();
  await expect(objectOf(page)).toHaveAttribute("data-tip", text);
  if (cue) await expect(objectOf(page).locator("svg")).toBeVisible();
  else await expect(objectOf(page).locator("svg")).toBeHidden();
  const fit = await name.evaluate((el) => ({
    client: el.clientWidth,
    scroll: el.scrollWidth,
  }));
  if (fits)
    expect(fit.client, "the name is not clipped").toBeGreaterThanOrEqual(
      fit.scroll,
    );
  const nameBox = await name.boundingBox();
  const firstVerb = await startSlot(page)
    .locator("button:not(.sys-actions-object-cue)")
    .first()
    .boundingBox();
  if (!nameBox || !firstVerb) throw new Error("the dock has no boxes");
  expect(nameBox.x + nameBox.width).toBeLessThanOrEqual(firstVerb.x + 1);
}

async function expectInspectCue(page: Page) {
  const cue = objectOf(page).locator(".sys-actions-object-cue");
  await expect(cue).toBeVisible();
  const box = await cue.boundingBox();
  expect(box?.width).toBeGreaterThanOrEqual(44);
  expect(box?.height).toBeGreaterThanOrEqual(44);
  await cue.tap();
  await expect(
    page.getByRole("dialog", { name: "Inspector", exact: true }),
  ).toBeVisible();
}

const cueShown = async (page: Page) => {
  const cue = objectOf(page).locator(".sys-actions-object-cue");
  if ((await cue.count()) === 0) return false;
  const box = await cue.boundingBox();
  return box !== null && box.width > 1;
};

async function expectNoCueOverlap(page: Page) {
  const found = await page.evaluate(() => {
    const rect = (el: Element) => {
      const { x, y, width, height } = el.getBoundingClientRect();
      return { x, y, width, height };
    };
    const cue = document.querySelector(".sys-actions-object-cue");
    const chip = document.querySelector(".sys-dock-slot--start > .sys-scope");
    const others = Array.from(
      document.querySelectorAll(
        ".sys-actions--dock .sys-actions-dock-btn, .sys-actions--dock .sys-scope",
      ),
    ).map(rect);
    const taps: boolean[] = [];
    if (chip) {
      const box = chip.getBoundingClientRect();
      for (let x = Math.ceil(box.x) + 1; x < box.right - 1; x += 1) {
        const hit = document.elementFromPoint(x, box.y + box.height / 2);
        taps.push(hit?.closest(".sys-scope") === chip);
      }
    }
    return { cue: cue ? rect(cue) : null, others, taps };
  });
  if (found.cue && found.cue.width > 1)
    for (const other of found.others) {
      const across =
        Math.min(found.cue.x + found.cue.width, other.x + other.width) -
        Math.max(found.cue.x, other.x);
      expect(across, "the cue overlaps a control").toBeLessThanOrEqual(0.5);
    }
  expect(
    found.taps.every(Boolean),
    "every x of the chip reaches the chip",
  ).toBe(true);
}

async function sweep(page: Page, widths: number[]) {
  const seen = new Map<number, { verbs: Set<string>; cue: boolean }>();
  for (const width of widths) {
    await page.setViewportSize({ width, height: 844 });
    await page.evaluate(
      () =>
        new Promise<void>((done) =>
          requestAnimationFrame(() => requestAnimationFrame(() => done())),
        ),
    );
    await expect(bar(page)).toBeVisible();
    const before = JSON.stringify(await startVerbs(page));
    await expect
      .poll(async () => JSON.stringify(await startVerbs(page)))
      .toBe(before);
    await expectNoCueOverlap(page);
    seen.set(width, {
      verbs: new Set(await startVerbs(page)),
      cue: await cueShown(page),
    });
  }
  return seen;
}

const WIDTHS = Array.from({ length: 29 }, (_, i) => 300 + i * 5);

function expectSameWhateverTheRoute(
  forward: Map<number, { verbs: Set<string>; cue: boolean }>,
  backward: Map<number, { verbs: Set<string>; cue: boolean }>,
) {
  for (const [width, here] of forward) {
    const there = backward.get(width);
    expect(there?.cue, `cue at ${width}`).toBe(here.cue);
    expect([...(there?.verbs ?? [])].sort(), `verbs at ${width}`).toEqual(
      [...here.verbs].sort(),
    );
  }
}

async function expectGripChevron(page: Page) {
  const grip = page.getByRole("button", { name: "Inspect", exact: true });
  await expect(grip).toBeVisible();
  const box = await grip.boundingBox();
  expect(box?.width).toBeGreaterThanOrEqual(44);
  expect(box?.height).toBeGreaterThanOrEqual(44);
  const chevron = await grip.evaluate((el) => {
    const style = getComputedStyle(el, "::after");
    return {
      content: style.content,
      display: style.display,
      width: Number.parseFloat(style.width),
      edge: Number.parseFloat(style.borderTopWidth),
    };
  });
  expect(chevron.content).toBe('""');
  expect(chevron.display).not.toBe("none");
  expect(chevron.width).toBeGreaterThan(0);
  expect(chevron.edge).toBeGreaterThan(0);
}

function expectCueCostsNoVerb(
  seen: Map<number, { verbs: Set<string>; cue: boolean }>,
) {
  const widths = [...seen.keys()];
  for (const width of widths) {
    const here = seen.get(width);
    if (!here?.cue) continue;
    const narrower = widths.filter((w) => w < width && !seen.get(w)?.cue).pop();
    const wider = widths.find((w) => w > width && !seen.get(w)?.cue);
    if (narrower !== undefined)
      for (const verb of seen.get(narrower)?.verbs ?? [])
        expect(here.verbs, `${verb} at ${width} with the cue`).toContain(verb);
    if (wider !== undefined)
      for (const verb of here.verbs)
        expect(
          seen.get(wider)?.verbs,
          `${verb} at ${width} with the cue`,
        ).toContain(verb);
  }
}

async function selectClip(page: Page, index = 0) {
  await openProject(page, projectPath);
  await goToStage(page, "edit");
  await phone.showTimeline(page);
  const clip = page.locator(".clip-hit").nth(index);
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

async function labelTracks(label: string, speaker = false) {
  const project = JSON.parse(readFileSync(projectPath, "utf8")) as {
    timeline: { tracks: { label?: string; speaker?: string }[] };
  };
  for (const track of project.timeline.tracks) {
    track.label = label;
    if (speaker) track.speaker = label;
  }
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
      await expectNameFirst(page, "reference", {
        cue: true,
        fits: width > 320,
      });
      expect(await startVerbs(page)).toEqual(
        width === 390
          ? ["Hear", "Split", "Comment", "More"]
          : ["Hear", "Split", "More"],
      );
    });

    test("the clip's Inspect cue is a 44 px target that opens the Inspector", async ({
      page,
    }) => {
      await selectClip(page);
      await expectInspectCue(page);
    });

    test("a track with the sheet at the dock leads with its name", async ({
      page,
    }) => {
      await selectTrackAtDock(page);
      await expectDockFits(page, width);
      await expectNameFirst(page, "reference", { cue: false, fits: true });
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
      await expect(objectOf(page)).toHaveAttribute("data-tip", LONG_NAME);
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
      const text = (
        await list
          .locator(".sys-script-word[data-selected]")
          .first()
          .innerText()
      ).trim();
      await expect(nameOf(page)).toHaveText(text);
      await expect(bar(page).locator(".sys-scope")).toHaveCount(1);
      const dock = bar(page);
      for (const name of ["Hear", "Split", "Comment"])
        await expect(dock.getByRole("button", { name })).toBeVisible();
      const fix = dock.getByRole("button", { name: /^Fix text/ });
      if (width === 320) await expect(fix).toHaveCount(0);
      else await expect(fix).toBeVisible();
      await expect(
        dock.getByRole("button", { name: "Cut", exact: true }),
      ).toBeVisible();
      await expectNoCueOverlap(page);
      await expectGripChevron(page);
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

test.describe("the Inspect cue across widths", () => {
  test.use({
    viewport: { width: 390, height: 844 },
    hasTouch: true,
    isMobile: true,
  });

  test("a clip's cue never costs a verb from 300 to 440 px", async ({
    page,
  }) => {
    await selectClip(page);
    const forward = await sweep(page, WIDTHS);
    expect([...forward.values()].some((entry) => entry.cue)).toBe(true);
    expectCueCostsNoVerb(forward);
    const backward = await sweep(page, [...WIDTHS].reverse());
    expectSameWhateverTheRoute(forward, backward);
  });

  test("a pending edit's Hear A and B pair is counted button by button when the cue is sized", async ({
    page,
  }) => {
    await page.setViewportSize({ width: 1280, height: 800 });
    await openSuggestedPendingEdit(page, projectPath, {
      reason: "filler:um",
      inspect: false,
    });
    await page.setViewportSize({ width: 410, height: 844 });
    await openPhoneTimeline(page);
    const widths = [410, 415, 420, 425, 430, 435, 440];
    const seen = await sweep(page, widths);
    for (const width of [425, 430, 435])
      expect(seen.get(width)?.cue, `cue at ${width}`).toBe(true);
    expectCueCostsNoVerb(seen);
    for (const width of widths) {
      await page.setViewportSize({ width, height: 844 });
      await expect
        .poll(
          () =>
            startSlot(page).evaluate((el) => el.scrollWidth - el.clientWidth),
          { message: `overflow at ${width}` },
        )
        .toBeLessThanOrEqual(1);
    }
  });

  test("a short clip name gets the cue wherever the room is there", async ({
    page,
  }) => {
    await selectClip(page, 1);
    await expect(nameOf(page)).toHaveText("guest");
    const forward = await sweep(page, WIDTHS);
    expect(forward.get(390)?.cue).toBe(true);
    expect(forward.get(440)?.cue).toBe(true);
    expectCueCostsNoVerb(forward);
    const box = await objectOf(page).boundingBox();
    expect(box?.width).toBeGreaterThanOrEqual(44);
    await page.setViewportSize({ width: 390, height: 844 });
    await expectInspectCue(page);
  });

  test("a one or two letter clip name gets the cue too", async ({ page }) => {
    await labelTracks("Ed", true);
    await selectClip(page);
    await expect(nameOf(page)).toHaveText("Ed");
    const forward = await sweep(page, WIDTHS);
    expect([...forward.values()].some((entry) => entry.cue)).toBe(true);
    expectCueCostsNoVerb(forward);
  });

  test("a word keeps its chip, every verb and a free chip tap from 300 to 440 px", async ({
    page,
  }) => {
    await openProject(page, projectPath);
    await phone.showText(page);
    const list = await openScript(page);
    await selectWord(page, list.locator(".sys-script-word").nth(3));
    const forward = await sweep(page, WIDTHS);
    expectCueCostsNoVerb(forward);
    const backward = await sweep(page, [...WIDTHS].reverse());
    expectSameWhateverTheRoute(forward, backward);
  });

  for (const width of [320, 360, 390, 430]) {
    test(`the grip carries a visible chevron for a clip and a word at ${width}`, async ({
      page,
    }) => {
      await selectClip(page);
      await page.setViewportSize({ width, height: 844 });
      await expectGripChevron(page);
      await page.getByRole("button", { name: "Inspect", exact: true }).tap();
      await expect(
        page.getByRole("dialog", { name: "Inspector", exact: true }),
      ).toBeVisible();
    });

    test(`the word's grip carries the chevron at ${width}`, async ({
      page,
    }) => {
      await openProject(page, projectPath);
      await phone.showText(page);
      const list = await openScript(page);
      await selectWord(page, list.locator(".sys-script-word").nth(3));
      await page.setViewportSize({ width, height: 844 });
      await expectGripChevron(page);
    });
  }

  test("closing the Inspector after a cue tap returns focus to the Inspect grip", async ({
    page,
  }) => {
    await selectClip(page);
    const cue = objectOf(page).locator(".sys-actions-object-cue");
    await expect(cue).toBeVisible();
    await cue.tap();
    const sheet = page.getByRole("dialog", { name: "Inspector", exact: true });
    await expect(sheet).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(sheet).toBeHidden();
    const grip = page.getByRole("button", { name: "Inspect", exact: true });
    await expect(grip).toBeFocused();
  });
});
