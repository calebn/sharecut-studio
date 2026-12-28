import fs from "node:fs";
import { expect, type Locator, type Page, test } from "@playwright/test";
import { createRelocatedE2eProject } from "./liveProject";
import { setWordConfidence } from "./projectWords";
import { setRootFontSize } from "./rootFontSize";
import { withShareableProject } from "./shareableProject";
import { goToStage, openPanel, openProject } from "./stageNav";
import { selectWord } from "./transcriptEdit";

test.use({ hasTouch: true, isMobile: true, reducedMotion: "reduce" });

async function expectInside(inner: Locator, outer: Locator) {
  const [i, o] = await Promise.all([inner.boundingBox(), outer.boundingBox()]);
  expect(i).not.toBeNull();
  expect(o).not.toBeNull();
  expect(i!.y).toBeGreaterThanOrEqual(o!.y);
  expect(i!.y + i!.height).toBeLessThanOrEqual(o!.y + o!.height + 0.5);
}

async function expectHitsItself(target: Locator) {
  const points = await target.evaluate((el) => {
    const r = el.getBoundingClientRect();
    const cy = r.y + r.height / 2;
    return [
      [r.x + r.width / 2, cy],
      [r.x + 1, cy],
      [r.x + r.width - 1, cy],
      [r.x + r.width / 2, r.y + r.height - 1],
    ];
  });
  for (const [x, y] of points) {
    const hit = await target.evaluate(
      (el, p) => document.elementFromPoint(p[0], p[1]) === el,
      [x, y],
    );
    expect(hit, `hit at ${x},${y}`).toBe(true);
  }
}

async function expectEveryLaneWhole(page: Page) {
  const viewport = page.locator(".timeline-scroll");
  const lanes = page.locator(".lane-row");
  await expect.poll(() => lanes.count()).toBeGreaterThanOrEqual(2);
  const count = await lanes.count();
  for (let i = 0; i < count; i += 1) {
    const lane = lanes.nth(i);
    await expectInside(lane, viewport);
    await expectInside(lane.locator(".clip-block").first(), viewport);
    await expectInside(page.locator(".track-column-row").nth(i), viewport);
  }
  const second = lanes.nth(1).locator(".clip-block").first();
  await second.tap();
  const trimStart = lanes.nth(1).getByRole("button", { name: "Trim start" });
  const trimEnd = lanes.nth(1).getByRole("button", { name: "Trim end" });
  await expect(trimStart).toBeVisible();
  await expectHitsItself(trimStart);
  await expectHitsItself(trimEnd);
}

for (const [label, px] of [
  ["100% text", 16],
  ["150% text", 24],
] as const) {
  test(`landscape 844x390 keeps every lane whole at ${label}`, async ({
    page,
  }) => {
    await page.setViewportSize({ width: 844, height: 390 });
    await withShareableProject(async (projectPath) => {
      await openProject(page, projectPath);
      await setRootFontSize(page, px);
      await expect(page.locator("html")).toHaveAttribute(
        "data-frame-short",
        "",
      );
      await expect(page.locator(".edit-workspace--stacked")).toBeVisible();
      await expectEveryLaneWhole(page);
    });
  });
}

/** Keeps the first track only, or adds copies of the second up to `count`. */
function setTrackCount(projectPath: string, count: number) {
  const project = JSON.parse(fs.readFileSync(projectPath, "utf8"));
  const { timeline } = project;
  const extra = timeline.tracks[1];
  timeline.tracks = timeline.tracks.slice(0, count);
  const kept = new Set(timeline.tracks.map((t: { id: string }) => t.id));
  timeline.clips = timeline.clips.filter((c: { track_id: string }) =>
    kept.has(c.track_id),
  );
  for (let i = timeline.tracks.length; i < count; i += 1) {
    const id = `${extra.id}-${i}`;
    timeline.tracks.push({ ...extra, id, label: `Guest ${i}` });
    for (const clip of timeline.clips.filter(
      (c: { track_id: string }) => c.track_id === extra.id,
    )) {
      timeline.clips.push({ ...clip, id: `${clip.id}-${i}`, track_id: id });
    }
  }
  fs.writeFileSync(projectPath, JSON.stringify(project));
}

async function openShort(
  page: Page,
  size: { width: number; height: number },
  check: () => Promise<void>,
  { px = 16, tracks = 2 } = {},
) {
  await page.setViewportSize(size);
  await withShareableProject(async (projectPath) => {
    if (tracks !== 2) setTrackCount(projectPath, tracks);
    await openProject(page, projectPath);
    await setRootFontSize(page, px);
    await expect(page.locator("html")).toHaveAttribute("data-frame-short", "");
    await expect(page.locator(".lane-row")).toHaveCount(tracks);
    // The transcript commands (Find) need the words; they are attached even when not drawn.
    if (tracks === 2)
      await expect(page.locator(".sys-script-word").first()).toBeAttached();
    await check();
  });
}

const laneHeight = async (page: Page) =>
  (await page.locator(".lane-row").first().boundingBox())?.height ?? 0;

const script = (page: Page) => page.locator(".edit-script");
const focusedWorkspace = (page: Page) =>
  page.locator(".edit-workspace--script-focus");

async function expectShrunk(page: Page) {
  await expect.poll(() => laneHeight(page)).toBeLessThan(72);
  expect(await laneHeight(page)).toBeGreaterThanOrEqual(64);
  await expect(script(page)).toBeHidden();
}

/** As on a taller or a too-short frame: 72 px lanes over a whole Script pane. */
async function expectPlain(page: Page) {
  await expect.poll(() => laneHeight(page)).toBe(72);
  await expect(script(page)).toBeVisible();
  await expect
    .poll(async () => (await script(page).boundingBox())?.height ?? 0)
    .toBeGreaterThanOrEqual(68);
}

const storedCollapsed = (page: Page) =>
  page.evaluate(() => localStorage.getItem("sharecut.scriptCollapsed"));

test("852x269 shrinks the lanes so both are whole, with 44 px clips", async ({
  page,
}) => {
  await openShort(page, { width: 852, height: 269 }, async () => {
    await expectShrunk(page);
    await expectEveryLaneWhole(page);
    for (const clip of await page.locator(".lane-row .clip-block").all()) {
      expect((await clip.boundingBox())!.height).toBeGreaterThanOrEqual(44);
    }
    const lanes = (await page.locator(".edit-timeline-col").boundingBox())!;
    const player = (await page.locator(".stage-frame-player").boundingBox())!;
    expect(lanes.y + lanes.height).toBeLessThanOrEqual(player.y + 0.5);
    await page.screenshot({ path: test.info().outputPath("852x269.png") });
    await page.setViewportSize({ width: 844, height: 390 });
    await expectPlain(page);
    await page.setViewportSize({ width: 852, height: 269 });
    await expectShrunk(page);
  });
});

test("at 852x269 T and the Tools toggle open Script focus", async ({
  page,
}) => {
  await openShort(page, { width: 852, height: 269 }, async () => {
    await expectShrunk(page);
    const before = await storedCollapsed(page);
    await page.keyboard.press("t");
    await expect(focusedWorkspace(page)).toBeVisible();
    await expect(page.locator(".edit-script-body")).toBeVisible();
    await page.keyboard.press("t");
    await expect(focusedWorkspace(page)).toHaveCount(0);
    await expectShrunk(page);
    await page.getByRole("button", { name: /^Tools/ }).click();
    const toggle = page.getByRole("button", { name: "Show or hide Script" });
    await expect(toggle).toHaveAttribute("aria-pressed", "false");
    await toggle.click();
    await expect(focusedWorkspace(page)).toBeVisible();
    await expect(page.locator(".edit-script-body")).toBeVisible();
    expect(await storedCollapsed(page)).toBe(before);
  });
});

for (const via of ["F2", "the Fix text button"] as const) {
  test(`${via} opens the field in Script focus when the lanes shrink`, async ({
    page,
  }) => {
    await openShort(page, { width: 844, height: 390 }, async () => {
      const word = page.locator(".edit-script-body .sys-script-word").first();
      await selectWord(page, word);
      const fix = page.getByRole("button", { name: /^Fix text/ });
      await expect(fix).toBeVisible();
      await page.setViewportSize({ width: 844, height: 269 });
      await expectShrunk(page);
      if (via === "F2") await page.keyboard.press("F2");
      else await fix.tap();
      await expect(focusedWorkspace(page)).toBeVisible();
      await expect(
        page.getByRole("textbox", { name: "Fix text" }),
      ).toBeFocused();
    });
  });
}

test("a docked selection bar does not decide whether the lanes shrink", async ({
  page,
}) => {
  await openShort(page, { width: 844, height: 390 }, async () => {
    const word = page.locator(".edit-script-body .sys-script-word").first();
    await selectWord(page, word);
    // Too short to shrink: the Script stays, with the selection bar docked.
    await page.setViewportSize({ width: 844, height: 250 });
    await expect(
      page.locator(".edit-workspace[data-bar-form='dock']"),
    ).toBeVisible();
    await expectPlain(page);
    await page.setViewportSize({ width: 844, height: 269 });
    await expectShrunk(page);
  });
});

test("T closes a Script focus once the screen has grown, storing nothing", async ({
  page,
}) => {
  await openShort(page, { width: 852, height: 269 }, async () => {
    await expectShrunk(page);
    const before = await storedCollapsed(page);
    await page.keyboard.press("t");
    await expect(focusedWorkspace(page)).toBeVisible();
    await page.setViewportSize({ width: 852, height: 700 });
    await expect(page.locator("html")).not.toHaveAttribute(
      "data-frame-short",
      "",
    );
    await page.keyboard.press("t");
    await expect(focusedWorkspace(page)).toHaveCount(0);
    await expect(script(page)).toBeVisible();
    expect(await storedCollapsed(page)).toBe(before);
  });
});

test("at 852x269 Find opens in Script focus", async ({ page }) => {
  await openShort(page, { width: 852, height: 269 }, async () => {
    await expectShrunk(page);
    await page.keyboard.press("ControlOrMeta+f");
    await expect(focusedWorkspace(page)).toBeVisible();
    await expect(
      page.getByRole("searchbox").or(page.getByRole("textbox")).first(),
    ).toBeVisible();
  });
});

test("a tapped word does not hold the Script on screen", async ({ page }) => {
  await openShort(page, { width: 844, height: 390 }, async () => {
    const word = page.locator(".edit-script-body .sys-script-word").first();
    await word.tap();
    await expect(page.locator(".edit-script :focus")).toHaveCount(1);
    await page.setViewportSize({ width: 844, height: 269 });
    await expectShrunk(page);
    await expect(page.locator(".edit-script :focus")).toHaveCount(0);
  });
});

test("844x390 shows a whole Script line under whole lanes", async ({
  page,
}) => {
  await openShort(page, { width: 844, height: 390 }, async () => {
    await expectPlain(page);
    const body = page.locator(".edit-script-body .sys-script-body");
    const word = body.locator(".sys-script-word").first();
    await expect
      .poll(async () => {
        const [w, b] = [await word.boundingBox(), await body.boundingBox()];
        return b!.y + b!.height - (w!.y + w!.height);
      })
      .toBeGreaterThanOrEqual(0);
    await expectEveryLaneWhole(page);
    await page.screenshot({ path: test.info().outputPath("844x390.png") });
    const add = page.locator(".plus-menu-trigger");
    await add.scrollIntoViewIfNeeded();
    await expect(add).toBeInViewport({ ratio: 1 });
  });
});

test("hiding the Script at 844x390 gives the timeline the whole height", async ({
  page,
}) => {
  await openShort(page, { width: 844, height: 390 }, async () => {
    await expectPlain(page);
    const column = page.locator(".edit-timeline-col");
    const capped = (await column.boundingBox())!.height;
    await page.getByRole("button", { name: /^Tools/ }).tap();
    const toggle = page.getByRole("button", { name: "Show or hide Script" });
    await toggle.tap();
    await expect(script(page)).toBeHidden();
    await expect
      .poll(async () => (await column.boundingBox())!.height)
      .toBeGreaterThan(capped);
    await expect(page.locator(".plus-menu-trigger")).toBeInViewport({
      ratio: 1,
    });
    await toggle.tap();
    await expect(script(page)).toBeVisible();
    await expect
      .poll(async () => (await column.boundingBox())!.height)
      .toBe(capped);
  });
});

const storedScriptFocus = (page: Page) =>
  page.evaluate(() => localStorage.getItem("sharecut.scriptFocus"));

async function expectNotEntered(page: Page) {
  await expect(focusedWorkspace(page)).toHaveCount(0);
  expect(await storedScriptFocus(page)).not.toBe("1");
}

test("a focused text field keeps the Script until it loses focus", async ({
  page,
}) => {
  await openShort(page, { width: 844, height: 390 }, async () => {
    await page.keyboard.press("ControlOrMeta+f");
    const field = page.locator(".edit-script input").first();
    await expect(field).toBeFocused();
    await page.setViewportSize({ width: 844, height: 269 });
    await expect(script(page)).toBeVisible();
    expect(await laneHeight(page)).toBe(72);
    await field.blur();
    await expectShrunk(page);
    await expectNotEntered(page);
  });
});

test("a Find left open never takes the app into Script focus", async ({
  page,
}) => {
  await openShort(page, { width: 844, height: 390 }, async () => {
    await page.keyboard.press("ControlOrMeta+f");
    const field = page.locator(".edit-script input").first();
    await expect(field).toBeFocused();
    await field.blur();
    await page.setViewportSize({ width: 844, height: 269 });
    await expectShrunk(page);
    await expectNotEntered(page);
    await goToStage(page, "review");
    await goToStage(page, "edit");
    // The returning Find field takes focus, so the Script stays under the lanes.
    await expect(field).toBeFocused();
    await expectPlain(page);
    await expectNotEntered(page);
    await field.blur();
    await expectShrunk(page);
    await expectNotEntered(page);
    await page.setViewportSize({ width: 844, height: 390 });
    await expectPlain(page);
    await expectNotEntered(page);
    await page.reload();
    await expectPlain(page);
    await expectNotEntered(page);
  });
});

test("Find from Review on a sideways phone opens in Script focus", async ({
  page,
}) => {
  await openShort(page, { width: 852, height: 269 }, async () => {
    await goToStage(page, "review");
    await page.keyboard.press("ControlOrMeta+f");
    await expect(focusedWorkspace(page)).toBeVisible();
    await expect(page.locator(".edit-script input").first()).toBeFocused();
  });
});

function unsureWordProject(prefix: string) {
  const copy = createRelocatedE2eProject(prefix);
  const data = JSON.parse(fs.readFileSync(copy.projectPath, "utf8"));
  setWordConfidence(data, copy.workspaceDir, "reference", [20], 0.4);
  fs.writeFileSync(copy.projectPath, JSON.stringify(data));
  return copy;
}

test("Open in Edit for a word on a sideways phone shows it in Script focus", async ({
  page,
}) => {
  await page.setViewportSize({ width: 852, height: 269 });
  await withShareableProject(
    async (projectPath) => {
      await openProject(page, projectPath, { stage: "review" });
      await openPanel(page, "queue");
      await page
        .getByRole("region", { name: "Unsure words" })
        .locator(".sys-queue-main")
        .tap();
      await page.getByRole("button", { name: "Open in Edit" }).click();
      await expect(focusedWorkspace(page)).toBeVisible();
      await expect(
        page.locator(".edit-script-body .sys-script-word").nth(20),
      ).toBeInViewport();
    },
    undefined,
    unsureWordProject,
  );
});

test("the Script returns when the screen grows during Script focus", async ({
  page,
}) => {
  await page.addInitScript(() =>
    localStorage.setItem(
      "sharecut.laneHeight",
      JSON.stringify({ mode: "fixed", px: 72 }),
    ),
  );
  await openShort(page, { width: 852, height: 269 }, async () => {
    await expectShrunk(page);
    await page.keyboard.press("t");
    await expect(focusedWorkspace(page)).toBeVisible();
    await page.setViewportSize({ width: 852, height: 700 });
    await expect(page.locator("html")).not.toHaveAttribute(
      "data-frame-short",
      "",
    );
    await page.getByRole("button", { name: "Script focus" }).first().click();
    await expect(focusedWorkspace(page)).toHaveCount(0);
    await expectPlain(page);
  });
});

test("three tracks shrink, then return to 72 px when the frame grows", async ({
  page,
}) => {
  await openShort(
    page,
    { width: 844, height: 340 },
    async () => {
      await expectShrunk(page);
      await expectEveryLaneWhole(page);
      await page.setViewportSize({ width: 844, height: 390 });
      await expectPlain(page);
    },
    { tracks: 3 },
  );
});

for (const [name, size, opts] of [
  ["one track at 844x300", { width: 844, height: 300 }, { tracks: 1 }],
  ["one track at 852x269", { width: 852, height: 269 }, { tracks: 1 }],
  ["two tracks at 844x300", { width: 844, height: 300 }, {}],
  ["two tracks at 914x331", { width: 914, height: 331 }, {}],
  [
    "two tracks at 844x250, too short to shrink",
    { width: 844, height: 250 },
    {},
  ],
] as const) {
  test(`${name} keeps 72 px lanes and the Script`, async ({ page }) => {
    await openShort(page, size, () => expectPlain(page), opts);
  });
}

for (const [label, px, lanePx] of [
  ["175%", 28, 91],
  ["200%", 32, 104],
] as const) {
  test(`844x390 at ${label} text hides the Script so both lanes are whole`, async ({
    page,
  }) => {
    await openShort(
      page,
      { width: 844, height: 390 },
      async () => {
        await expect(script(page)).toBeHidden();
        await expect.poll(() => laneHeight(page)).toBe(lanePx);
        await page.screenshot({
          path: test.info().outputPath(`844x390-${px}.png`),
        });
        await page.getByRole("button", { name: /^Tools/ }).tap();
        const toggle = page.getByRole("button", {
          name: "Show or hide Script",
        });
        await expect(toggle).toHaveAttribute("aria-pressed", "false");
        await toggle.tap();
        await expect(focusedWorkspace(page)).toBeVisible();
        await expect(page.locator(".edit-script-body")).toBeVisible();
        await toggle.tap();
        await expect(focusedWorkspace(page)).toHaveCount(0);
        await expect(script(page)).toBeHidden();
        await page
          .getByRole("dialog", { name: "Tools" })
          .getByRole("button", { name: "Close" })
          .tap();
        await expectEveryLaneWhole(page);
        await expectHitsItself(page.getByRole("button", { name: "Dismiss" }));
        await page
          .locator(".stage-frame-header")
          .getByRole("button", { name: "aligned dialogue" })
          .tap();
        await page
          .getByRole("menuitem", { name: "Commands and shortcuts" })
          .tap();
        await page
          .getByRole("dialog", { name: "Commands and shortcuts" })
          .getByRole("option", { name: /Find/ })
          .first()
          .tap();
        await expect(focusedWorkspace(page)).toBeVisible();
        await expect(page.locator(".edit-script input").first()).toBeVisible();
      },
      { px },
    );
  });
}

test("852x269 at 150% text keeps the floor and the Script", async ({
  page,
}) => {
  await openShort(
    page,
    { width: 852, height: 269 },
    async () => {
      await expect.poll(() => laneHeight(page)).toBe(78);
      await expect(script(page)).toBeVisible();
    },
    { px: 24 },
  );
});

for (const [size, px] of [
  [{ width: 914, height: 412 }, 24],
  [{ width: 844, height: 390 }, 16],
  [{ width: 844, height: 390 }, 24],
  [{ width: 932, height: 430 }, 24],
] as const) {
  test(`${size.width}x${size.height} at ${px}px text restores a hidden Script under the lanes`, async ({
    page,
  }) => {
    await openShort(
      page,
      size,
      async () => {
        await expect(script(page)).toBeVisible();
        const lane = await laneHeight(page);
        await page.getByRole("button", { name: /^Tools/ }).click();
        const toggle = page.getByRole("button", {
          name: "Show or hide Script",
        });
        for (let i = 0; i < 2; i += 1) {
          await toggle.click();
          await expect(script(page)).toBeHidden();
          await toggle.click();
          await expect(script(page)).toBeVisible();
          await expect(focusedWorkspace(page)).toHaveCount(0);
          await expect.poll(() => laneHeight(page)).toBe(lane);
        }
      },
      { px },
    );
  });
}

for (const [size, px] of [
  [{ width: 844, height: 390 }, 16],
  [{ width: 844, height: 390 }, 28],
  [{ width: 390, height: 844 }, 16],
  [{ width: 390, height: 844 }, 28],
  [{ width: 320, height: 640 }, 16],
] as const) {
  test(`a toast keeps off the second lane's trim handles at ${size.width}x${size.height}, ${px}px text`, async ({
    page,
  }) => {
    await page.setViewportSize(size);
    await withShareableProject(async (projectPath) => {
      await openProject(page, projectPath);
      await setRootFontSize(page, px);
      const lane = page.locator(".lane-row").nth(1);
      await lane.locator(".clip-block").first().tap();
      const trimStart = lane.getByRole("button", { name: "Trim start" });
      const trimEnd = lane.getByRole("button", { name: "Trim end" });
      await expect(trimStart).toBeVisible();
      await page.keyboard.press("t");
      await page.keyboard.press("t");
      const dismiss = page.getByRole("button", { name: "Dismiss" });
      await expect(dismiss).toBeVisible();
      await expectHitsItself(trimStart);
      await expectHitsItself(trimEnd);
      await page.screenshot({
        path: test.info().outputPath(`toast-${size.width}-${px}.png`),
      });
      await expect(dismiss).toBeInViewport({ ratio: 1 });
      await expectHitsItself(dismiss);
    });
  });
}
