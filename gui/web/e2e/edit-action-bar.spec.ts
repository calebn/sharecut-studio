import { expect, type Locator, type Page, test } from "@playwright/test";
import { expectPageAxeClean } from "./axe";
import { postDocumentCommand } from "./documentCommand";
import { e2eProjectPath } from "./env";
import { CHROMIUM_FAKE_MEDIA_ARGS } from "./launchOptions";
import {
  createRelocatedE2eProject,
  removeRelocatedE2eProject,
} from "./liveProject";
import { rememberInspectorDetent } from "./phoneTimeline";
import { seekTo } from "./playback";
import {
  clickHostTransport,
  HOST_PARTICIPANT_ID,
  hostRecordSnapshot,
} from "./recordRoom";
import { switchE2eProject } from "./shareableProject";
import {
  goToStage,
  inspectSelection,
  inspectSelectionByKey,
  openPanel,
  openProject,
  phone,
  selectRangeSec,
} from "./stageNav";
import { projectJson, touch, watchCommands } from "./touchTimeline";
import { trackHeaderButton } from "./trackHeader";

const selectionBar = (page: Page) =>
  page.getByRole("group", { name: "Selection actions" });
const dockBar = (page: Page) =>
  page.getByRole("group", { name: "Edit actions" });
const inspector = (page: Page) =>
  page.getByRole("dialog", { name: "Inspector", exact: true });

test.use({ launchOptions: { args: [...CHROMIUM_FAKE_MEDIA_ARGS] } });

let projectPath: string;
let workspaceDir: string;

test.beforeEach(async () => {
  const fixture = createRelocatedE2eProject("sharecut-e2e-action-bar-");
  projectPath = fixture.projectPath;
  workspaceDir = fixture.workspaceDir;
  await switchE2eProject(projectPath);
});

test.afterEach(async () => {
  await switchE2eProject(e2eProjectPath);
  if (workspaceDir) removeRelocatedE2eProject(workspaceDir);
});

async function clipCount(page: Page): Promise<number> {
  const body = await projectJson(page, projectPath);
  return Object.values(body.clips.tracks).reduce(
    (sum, clips) => sum + clips.length,
    0,
  );
}

async function openEdit(page: Page): Promise<void> {
  await openProject(page, projectPath);
  await goToStage(page, "edit");
}

async function selectFirstClip(page: Page): Promise<Locator> {
  const clip = page.locator(".clip-hit").first();
  await clip.click();
  await expect(clip).toHaveAttribute("aria-pressed", "true");
  return clip;
}

async function selectRange(page: Page, from: string, to: string) {
  await selectRangeSec(page, from, to);
}

async function expectInside(page: Page, box: Locator): Promise<void> {
  const rect = await box.boundingBox();
  const view = page.viewportSize();
  expect(rect).not.toBeNull();
  if (!rect || !view) return;
  expect(rect.x).toBeGreaterThanOrEqual(0);
  expect(rect.y).toBeGreaterThanOrEqual(0);
  expect(rect.x + rect.width).toBeLessThanOrEqual(view.width);
  expect(rect.y + rect.height).toBeLessThanOrEqual(view.height);
}

for (const size of [
  { name: "desktop", width: 1280, height: 800 },
  { name: "narrow desktop", width: 1024, height: 768 },
  { name: "tablet", width: 820, height: 1180 },
]) {
  test.describe(`Action bar placement at ${size.name}`, () => {
    test.use({ viewport: { width: size.width, height: size.height } });

    test("floats beside a selected clip, inside the viewport, and opens no Inspector by itself", async ({
      page,
    }) => {
      await openEdit(page);
      await selectFirstClip(page);
      const bar = selectionBar(page);
      await expect(bar).toBeVisible();
      await expectInside(page, bar);
      await expect(inspector(page)).toHaveCount(0);
      await expect(page.getByRole("dialog")).toHaveCount(0);
    });

    test("stays inside the viewport for the clip on the last lane", async ({
      page,
    }) => {
      await openEdit(page);
      await page.locator(".clip-hit").last().click();
      const bar = selectionBar(page);
      await expect(bar).toBeVisible();
      await expectInside(page, bar);
    });
  });
}

test.describe("Split", () => {
  test.use({ viewport: { width: 1280, height: 800 } });

  test("the Split verb cuts the selected clip at the playhead in one step", async ({
    page,
  }) => {
    await openEdit(page);
    await selectFirstClip(page);
    await seekTo(page, 10);
    const before = await clipCount(page);
    const sent = watchCommands(page);
    await selectionBar(page)
      .getByRole("button", { name: /^Split/ })
      .click();
    await expect.poll(() => clipCount(page)).toBeGreaterThan(before);
    expect(sent.filter((c) => c.type === "SplitAtTime")).toHaveLength(1);
  });

  test("S does the same, and says why when the playhead is off the clip", async ({
    page,
  }) => {
    await openEdit(page);
    await selectFirstClip(page);
    await seekTo(page, 20);
    const before = await clipCount(page);
    await page.keyboard.press("s");
    await expect.poll(() => clipCount(page)).toBeGreaterThan(before);
    await page.locator(".clip-hit").first().click();
    await seekTo(page, 50);
    const settled = await clipCount(page);
    await page.keyboard.press("s");
    await expect(
      page.getByRole("status").filter({ hasText: /playhead/i }),
    ).toHaveCount(1);
    expect(await clipCount(page)).toBe(settled);
  });

  test("Shift+S is Solo, so it does not split", async ({ page }) => {
    await openEdit(page);
    await selectFirstClip(page);
    await seekTo(page, 10);
    const before = await clipCount(page);
    await page.keyboard.press("Shift+S");
    expect(await clipCount(page)).toBe(before);
  });

  test("a range splits at both of its edges in one history step", async ({
    page,
  }) => {
    await openEdit(page);
    await selectRange(page, "10", "20");
    const before = await clipCount(page);
    const sent = watchCommands(page);
    await selectionBar(page)
      .getByRole("button", { name: /^Split/ })
      .click();
    await expect.poll(() => clipCount(page)).toBe(before + 2);
    expect(sent.filter((c) => c.type === "SplitAtTime")).toHaveLength(1);
    await page.keyboard.press("ControlOrMeta+z");
    await expect.poll(() => clipCount(page)).toBe(before);
  });

  test("selected words split at both edges and one Undo restores the saved clips", async ({
    page,
  }) => {
    await openEdit(page);
    await openPanel(page, "transcript");
    const words = page.locator(
      '.sys-script-body .sys-script-word[data-word-key^="reference:"]',
    );
    await words.nth(2).click();
    await words.nth(3).click({ modifiers: ["Shift"] });
    await expect(words.nth(2)).toHaveAttribute("data-selected");
    await expect(words.nth(3)).toHaveAttribute("data-selected");
    const before = await projectJson(page, projectPath);
    const beforeCount = await clipCount(page);
    const sent = watchCommands(page);
    await selectionBar(page)
      .getByRole("button", { name: /^Split/ })
      .click();
    await expect.poll(() => clipCount(page)).toBe(beforeCount + 2);
    expect(sent.filter((command) => command.type === "SplitAtTime")).toEqual([
      {
        type: "SplitAtTime",
        payload: {
          at_time: 2.79,
          extra_at_times: [3.56],
          track_ids: ["reference"],
          reason: null,
        },
      },
    ]);
    const split = await projectJson(page, projectPath);
    expect(
      split.clips.tracks.reference?.map((clip) => clip.timeline_start),
    ).toEqual([0, 2.79, 3.56]);
    expect(split.clips.tracks.guest).toEqual(before.clips.tracks.guest);
    await expect(page.locator(".clip-hit")).toHaveCount(beforeCount + 2);
    await page.screenshot({
      path: "playwright-report/words-actionbar/words-split-saved.png",
    });
    await page.reload();
    await expect(page.getByRole("heading", { level: 1 })).toContainText(
      /aligned dialogue/i,
    );
    await openPanel(page, "transcript");
    expect(await clipCount(page)).toBe(beforeCount + 2);
    await page.keyboard.press("ControlOrMeta+z");
    await expect.poll(() => clipCount(page)).toBe(beforeCount);
    const undone = await projectJson(page, projectPath);
    expect(undone.clips.tracks).toEqual(before.clips.tracks);
  });

  test("Alt-click on a clip still splits there", async ({ page }) => {
    await openEdit(page);
    const before = await clipCount(page);
    await page
      .locator(".clip-hit")
      .first()
      .click({ modifiers: ["Alt"] });
    await expect.poll(() => clipCount(page)).toBeGreaterThan(before);
  });
});

test("the words More menu restores ignored words after mixed-selection Mute, with saved Undo", async ({
  page,
}) => {
  await openEdit(page);
  await openPanel(page, "transcript");
  const words = page.locator(
    '.sys-script-body .sys-script-word[data-word-key^="reference:"]',
  );
  const bar = selectionBar(page);
  await words.nth(2).click();
  await bar.getByRole("button", { name: /^More/ }).click();
  await page.getByRole("menuitem", { name: "Mute", exact: true }).click();
  await expect(words.nth(2)).toHaveAttribute("data-state", "muted");
  await words.nth(3).click({ modifiers: ["Shift"] });
  await bar.getByRole("button", { name: /^More/ }).click();
  await expect(
    page.getByRole("menuitem", { name: "Restore ignored words", exact: true }),
  ).toHaveCount(0);
  await page.getByRole("menuitem", { name: "Mute", exact: true }).click();
  await expect(words.nth(2)).toHaveAttribute("data-state", "muted");
  await expect(words.nth(3)).toHaveAttribute("data-state", "muted");
  await bar.getByRole("button", { name: /^More/ }).click();
  const sent = watchCommands(page);
  await page.screenshot({
    path: "playwright-report/words-actionbar/words-restore-more.png",
  });
  await page
    .getByRole("menuitem", { name: "Restore ignored words", exact: true })
    .click();
  await expect(words.nth(2)).not.toHaveAttribute("data-state", "muted");
  await expect(words.nth(3)).not.toHaveAttribute("data-state", "muted");
  const restore = sent.filter(
    (command) => command.type === "SetTranscriptWordsIgnored",
  );
  expect(restore).toHaveLength(1);
  expect(restore[0]?.payload).toMatchObject({
    track_id: "reference",
    start_word_index: 2,
    end_word_index: 3,
    ignored: false,
  });
  await page.screenshot({
    path: "playwright-report/words-actionbar/words-restore-saved.png",
  });
  await page.reload();
  await expect(page.getByRole("heading", { level: 1 })).toContainText(
    /aligned dialogue/i,
  );
  await openPanel(page, "transcript");
  await expect(words.nth(2)).not.toHaveAttribute("data-state", "muted");
  await expect(words.nth(3)).not.toHaveAttribute("data-state", "muted");
  await page.keyboard.press("ControlOrMeta+z");
  await expect(words.nth(2)).toHaveAttribute("data-state", "muted");
  await expect(words.nth(3)).toHaveAttribute("data-state", "muted");
});

test.describe("Cut", () => {
  test.use({ viewport: { width: 1280, height: 800 } });

  test("Backspace cuts the selected clip, and Undo brings it back", async ({
    page,
  }) => {
    await openEdit(page);
    await selectFirstClip(page);
    const before = await clipCount(page);
    await page.keyboard.press("Backspace");
    await expect.poll(() => clipCount(page)).toBeLessThan(before);
    await page.keyboard.press("ControlOrMeta+z");
    await expect.poll(() => clipCount(page)).toBe(before);
  });

  test("Backspace cuts a selected range", async ({ page }) => {
    await openEdit(page);
    await selectRange(page, "10", "20");
    const before = await clipCount(page);
    // The last typed Range field keeps focus, and Backspace there edits the field.
    await page.evaluate(() => {
      if (document.activeElement instanceof HTMLElement)
        document.activeElement.blur();
    });
    await page.keyboard.press("Backspace");
    await expect.poll(() => clipCount(page)).not.toBe(before);
  });

  test("the Cut button cuts a selected range and Undo restores it", async ({
    page,
  }) => {
    await openEdit(page);
    await selectRange(page, "10", "20");
    const before = await clipCount(page);
    await selectionBar(page)
      .getByRole("button", { name: "Cut", exact: true })
      .click();
    await expect.poll(() => clipCount(page)).not.toBe(before);
    await page.keyboard.press("ControlOrMeta+z");
    await expect.poll(() => clipCount(page)).toBe(before);
  });

  test("selected Script words highlight only their speaker's timeline lane", async ({
    page,
  }) => {
    await openEdit(page);
    await openPanel(page, "transcript");
    const words = page.locator(
      '.sys-script-body .sys-script-word[data-word-key^="reference:"]',
    );
    await words.nth(2).click();
    await words.nth(3).click({ modifiers: ["Shift"] });
    const overlay = page.locator(
      '.lane-row[data-track-id="reference"] .range-overlay',
    );
    await expect(overlay).toHaveAttribute("data-range-start", "2.79");
    await expect(overlay).toHaveAttribute("data-range-end", "3.56");
    await expect(page.locator(".lane-row .range-overlay")).toHaveCount(1);
    await page.keyboard.press("Escape");
    await expect(overlay).toHaveCount(0);
    await expect(words.nth(3)).not.toHaveAttribute("data-selected");
  });

  test("Backspace cuts selected words", async ({ page }) => {
    await openEdit(page);
    await openPanel(page, "transcript");
    const words = page.locator(
      '.sys-script-body .sys-script-word[data-word-key^="reference:"]',
    );
    await words.nth(2).click();
    await words.nth(3).click({ modifiers: ["Shift"] });
    await expect(words.nth(3)).toHaveAttribute("data-selected");
    const before = await clipCount(page);
    await page.keyboard.press("Backspace");
    await expect.poll(() => clipCount(page)).not.toBe(before);
  });
});

async function selectAroundCutWords(page: Page, bar: (page: Page) => Locator) {
  await page.request.post("/api/transcript/refine/waive", {
    data: { path: projectPath, reason: "e2e keep on words" },
  });
  const suggested = await page.request.post(
    `/api/document/command?path=${encodeURIComponent(projectPath)}`,
    {
      data: {
        type: "SuggestPendingEdit",
        payload: {
          track_id: "reference",
          start: 2.79,
          end: 4.04,
          reason: "filler:um",
        },
        client_id: "e2e-keep-suggest",
        role: "viewer",
        client_seq: 1,
      },
    },
  );
  expect(suggested.ok()).toBe(true);
  const id = (await suggested.json()).command.payload.result.id as string;
  await postDocumentCommand(
    page,
    "e2e-keep-approve",
    "ApproveEdits",
    { ids: [id] },
    projectPath,
  );
  await openEdit(page);
  await openPanel(page, "transcript");
  const showCut = page.getByRole("button", {
    name: "Show cut text",
    exact: true,
  });
  if ((await showCut.getAttribute("aria-pressed")) !== "true")
    await showCut.click();
  const struck = page.locator(
    '.sys-script-body .sys-script-word[data-state="cut"]',
  );
  await expect(struck).toHaveCount(3);
  const live = page.locator(
    '.sys-script-body .sys-script-word[data-word-key^="reference:"]:not([data-state="cut"])',
  );
  const firstText = ((await live.nth(1).textContent()) ?? "").trim();
  const lastText = ((await live.nth(2).textContent()) ?? "").trim();
  await live.nth(1).click();
  await live.nth(2).click({ modifiers: ["Shift"] });
  const keep = bar(page).getByRole("button", {
    name: "Keep",
    exact: true,
  });
  await expect(keep).toBeVisible();
  return { keep, struck, firstText, lastText };
}

test.describe("Keep on words", () => {
  test.use({ viewport: { width: 1280, height: 800 } });

  test("Keep across a join brings cut words back and Undo cuts them again", async ({
    page,
  }) => {
    const { keep, struck, firstText, lastText } = await selectAroundCutWords(
      page,
      selectionBar,
    );
    const sent = watchCommands(page);
    await keep.click();
    await expect(struck).toHaveCount(0);
    const selected = page.locator(
      ".sys-script-body .sys-script-word[data-selected]",
    );
    await expect(selected).toHaveCount(5);
    await expect(selected.first()).toHaveText(firstText);
    await expect(selected.last()).toHaveText(lastText);
    expect(
      sent.filter((command) => command.type === "RestoreAppliedEdit"),
    ).toHaveLength(1);
    const toast = page.locator(".ui-toast").filter({ hasText: "Kept 3 words" });
    await expect(toast).toBeVisible();
    await toast.getByRole("button", { name: "Undo", exact: true }).click();
    await expect(struck).toHaveCount(3);
  });

  test("focus stays on the bar after Keep and a second Enter splits nothing", async ({
    page,
  }) => {
    const { keep, struck } = await selectAroundCutWords(page, selectionBar);
    const sent = watchCommands(page);
    await keep.focus();
    await page.keyboard.press("Enter");
    await expect(struck).toHaveCount(0);
    await expect(selectionBar(page)).toBeVisible();
    await expect
      .poll(() =>
        page.evaluate(
          () =>
            document.activeElement
              ?.closest('[role="group"]')
              ?.getAttribute("aria-label") ?? document.activeElement?.tagName,
        ),
      )
      .toBe("Selection actions");
    await page.keyboard.press("Enter");
    await page.evaluate(
      () =>
        new Promise<void>((resolve) =>
          requestAnimationFrame(() => requestAnimationFrame(() => resolve())),
        ),
    );
    expect(sent.map((command) => command.type)).toEqual(["RestoreAppliedEdit"]);
  });

  test("a bar Cut on words shows Keep disabled with the History reason", async ({
    page,
  }) => {
    await openEdit(page);
    await openPanel(page, "transcript");
    const live = page.locator(
      '.sys-script-body .sys-script-word[data-word-key^="reference:"]:not([data-state="cut"])',
    );
    await live.nth(2).click();
    await live.nth(4).click({ modifiers: ["Shift"] });
    const before = await live.count();
    await page.keyboard.press("Backspace");
    await expect(live).toHaveCount(before - 3);
    await live.nth(1).click();
    await live.nth(2).click({ modifiers: ["Shift"] });
    await expect(selectionBar(page)).toBeVisible();
    const keep = selectionBar(page).getByRole("button", {
      name: "Keep",
      exact: true,
    });
    await expect(keep).toBeDisabled();
    await expect(keep).toHaveAttribute("title", "Undo this in History");
  });

  test("a muted word offers no Keep", async ({ page }) => {
    await openEdit(page);
    await openPanel(page, "transcript");
    const words = page.locator(
      '.sys-script-body .sys-script-word[data-word-key^="reference:"]',
    );
    await words.nth(2).click();
    const bar = selectionBar(page);
    await bar.getByRole("button", { name: /^More/ }).click();
    await page.getByRole("menuitem", { name: "Mute", exact: true }).click();
    await expect(words.nth(2)).toHaveAttribute("data-state", "muted");
    await words.nth(2).click();
    await expect(bar.getByRole("button", { name: /^Fix text/ })).toBeVisible();
    await expect(
      bar.getByRole("button", { name: "Keep", exact: true }),
    ).toHaveCount(0);
  });
});

test.describe("Record over", () => {
  test.use({ viewport: { width: 1280, height: 800 } });

  test("opens Record with the words as the target, solo, then the lobby chip", async ({
    page,
  }) => {
    await openEdit(page);
    await openPanel(page, "transcript");
    const word = page.locator('.sys-script-word[data-word-key="reference::3"]');
    await word.click();
    const bar = selectionBar(page);
    await expect(
      bar.getByRole("button", { name: "Record over" }),
    ).toHaveAttribute("title", /Opens Record to replace these words/);
    await bar.getByRole("button", { name: "Record over" }).click();
    const note = page.getByRole("region", { name: "Record target" });
    await expect(note).toContainText("delighted");
    await expect(note).toContainText(/Replaces \d+:\d{2} to \d+:\d{2}/);
    const noteLeft = (await note.boundingBox())?.x ?? 0;
    const cardLeft =
      (
        await page
          .getByRole("region", { name: "No record room yet" })
          .boundingBox()
      )?.x ?? -1;
    expect(noteLeft).toBeGreaterThan(0);
    expect(noteLeft).toBeCloseTo(cardLeft, 0);
    await expect(
      page.getByText(
        "Create record room also copies a guest link you can send.",
      ),
    ).toBeVisible();
    await page.getByRole("button", { name: "Record without a guest" }).click();
    await expect(
      page.getByRole("button", { name: /^Where this session goes: Replaces/ }),
    ).toBeVisible();
    const start = page.getByRole("button", { name: "Record", exact: true });
    await expect(start).toBeFocused();
    await expect(start).toBeEnabled();
    await clickHostTransport(page, start, projectPath, "Start", "recording");
    const snapshot = await hostRecordSnapshot(page, projectPath);
    expect(snapshot.state).toBe("recording");
    expect(
      (snapshot.participants ?? []).filter(
        (participant) => participant.participant_id !== HOST_PARTICIPANT_ID,
      ),
    ).toHaveLength(0);
  });
});

test.describe("Hear", () => {
  test.use({ viewport: { width: 1280, height: 800 } });

  test("Shift+Space on a focused bar button hears the selection and does not press the button", async ({
    page,
  }) => {
    await openEdit(page);
    await selectRange(page, "10", "12");
    const split = selectionBar(page).getByRole("button", { name: /^Split/ });
    await split.focus();
    const before = await clipCount(page);
    await page.keyboard.press("Shift+Space");
    expect(await clipCount(page)).toBe(before);
    await expect(split).toBeFocused();
  });

  test("Shift+Space on a focused clip hears the clip and keeps the selection", async ({
    page,
  }) => {
    await openEdit(page);
    const clip = await selectFirstClip(page);
    await clip.focus();
    await page.keyboard.press("Shift+Space");
    await expect(clip).toHaveAttribute("aria-pressed", "true");
  });

  test("Shift+Space on a focused word chip hears the word and keeps it selected", async ({
    page,
  }) => {
    await openEdit(page);
    await openPanel(page, "transcript");
    const word = page
      .locator('.sys-script-body .sys-script-word[data-word-key^="reference:"]')
      .nth(2);
    await word.click();
    await word.focus();
    await page.keyboard.press("Shift+Space");
    await expect(word).toHaveAttribute("data-selected");
  });
});

test.describe("Inspect", () => {
  test.use({ viewport: { width: 1280, height: 800 } });

  test("selecting alone opens nothing; the Inspect verb opens the Inspector and Esc closes it", async ({
    page,
  }) => {
    await openEdit(page);
    await selectFirstClip(page);
    await expect(inspector(page)).toHaveCount(0);
    await inspectSelection(page);
    await expect(inspector(page)).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(inspector(page)).toHaveCount(0);
    await expect(page.locator(".clip-hit").first()).toHaveAttribute(
      "aria-pressed",
      "true",
    );
  });

  test("I opens the Inspector for the selection", async ({ page }) => {
    await openEdit(page);
    await selectFirstClip(page);
    await page.locator("body").press("i");
    await expect(inspector(page)).toBeVisible();
  });

  test("a double-click on a clip opens it", async ({ page }) => {
    await openEdit(page);
    await page.locator(".clip-hit").first().dblclick();
    await expect(inspector(page)).toBeVisible();
  });

  test("the Close button and a new selection both shut it", async ({
    page,
  }) => {
    await openEdit(page);
    await selectFirstClip(page);
    await inspectSelection(page);
    await inspector(page).getByRole("button", { name: "Close" }).click();
    await expect(inspector(page)).toHaveCount(0);
    await inspectSelection(page);
    await expect(inspector(page)).toBeVisible();
    // The card floats over the lanes; the clip's left edge is clear of it.
    await page
      .locator(".clip-hit")
      .last()
      .click({ position: { x: 20, y: 10 } });
    await expect(inspector(page)).toHaveCount(0);
  });

  test("Esc steps back one layer at a time: Inspector, then selection", async ({
    page,
  }) => {
    await openEdit(page);
    await selectFirstClip(page);
    await inspectSelection(page);
    await page.keyboard.press("Escape");
    await expect(inspector(page)).toHaveCount(0);
    await expect(selectionBar(page)).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(selectionBar(page)).toHaveCount(0);
  });
});

test.describe("Create menu", () => {
  test.use({ viewport: { width: 820, height: 1180 }, hasTouch: true });

  test("a long press on empty lane space opens the menu with Split here first", async ({
    page,
  }) => {
    await openEdit(page);
    const lane = page.locator('.lane-row[data-track-id="reference"]');
    await selectFirstClip(page);
    await seekTo(page, 30);
    await page.keyboard.press("s");
    await expect.poll(() => clipCount(page)).toBe(3);
    await lane.locator(".clip-hit").last().click();
    await page.keyboard.press("Backspace");
    await expect.poll(() => clipCount(page)).toBe(2);
    const box = await lane.boundingBox();
    if (!box) throw new Error("no lane");
    const cdp = await page.context().newCDPSession(page);
    const at = { x: box.x + box.width * 0.85, y: box.y + box.height / 2 };
    const before = await clipCount(page);
    await touch(cdp, "touchStart", [at]);
    const menu = page.getByRole("menu", { name: /^Create at / });
    await expect(menu).toBeVisible();
    await touch(cdp, "touchEnd");
    await expect(menu.getByRole("menuitem").first()).toHaveText(/Split here/);
    await menu.getByRole("menuitem", { name: /Split here/ }).click();
    await expect.poll(() => clipCount(page)).toBeGreaterThan(before);
  });
});

test.describe("Phone dock", () => {
  test.use({ viewport: { width: 390, height: 844 }, hasTouch: true });

  test("a word selected on the phone Script highlights its timeline lane", async ({
    page,
  }) => {
    await openEdit(page);
    await openPanel(page, "transcript");
    const word = page.locator('.sys-script-word[data-word-key="reference::3"]');
    await word.tap();
    await expect(word).toHaveAttribute("data-selected");
    await phone.showTimeline(page);
    const highlight = page.locator(
      '.lane-row[data-track-id="reference"] .range-overlay',
    );
    await expect(highlight).toHaveAttribute("data-range-start", "2.97");
    await expect(highlight).toHaveAttribute("data-range-end", "3.56");
    await expect(page.locator(".lane-row .range-overlay")).toHaveCount(1);
  });

  test("selected words keep Split reachable and Fix text in More, with a visible Undo", async ({
    page,
  }) => {
    await openEdit(page);
    await openPanel(page, "transcript");
    const word = page.locator('.sys-script-word[data-word-key="reference::3"]');
    await word.tap();
    await expect(word).toHaveAttribute("data-selected");
    const dock = dockBar(page);
    await expect(dock.getByRole("button", { name: /^Fix text/ })).toBeVisible();
    await expect(
      dock.getByRole("button", { name: "Keep", exact: true }),
    ).toHaveCount(0);
    await dock.getByRole("button", { name: /^More/ }).tap();
    await expect(
      page.getByRole("menuitem", { name: "Record over", exact: true }),
    ).toBeVisible();
    await page.screenshot({
      path: "playwright-report/words-actionbar/phone-live-more.png",
    });
    await dock.getByRole("button", { name: /^More/ }).tap();
    const before = await clipCount(page);
    const sent = watchCommands(page);
    await dock.getByRole("button", { name: /^Split/ }).tap();
    await expect.poll(() => clipCount(page)).toBe(before + 2);
    const split = sent.filter((command) => command.type === "SplitAtTime");
    expect(split).toHaveLength(1);
    expect(split[0]?.payload).toMatchObject({
      at_time: 2.97,
      extra_at_times: [3.56],
      track_ids: ["reference"],
    });
    await page.screenshot({
      path: "playwright-report/words-actionbar/phone-dock-split.png",
    });
    await page
      .locator(".ui-toast")
      .filter({ hasText: "Split at" })
      .getByRole("button", { name: "Undo", exact: true })
      .tap();
    await expect.poll(() => clipCount(page)).toBe(before);
    await word.tap();
    await dock.getByRole("button", { name: "Inspect", exact: true }).tap();
    const sheet = inspector(page);
    await expect(sheet).toBeVisible();
    await sheet.getByRole("button", { name: "Suppress", exact: true }).tap();
    await expect(word).toHaveAttribute("data-state", "muted");
    const suppression = sent.filter(
      (command) => command.type === "SetTranscriptWordSuppressed",
    );
    expect(suppression).toHaveLength(1);
    expect(suppression[0]?.payload).toMatchObject({
      track_id: "reference",
      word_index: 3,
      suppressed: true,
      expected_text: "delighted",
    });
    await sheet.getByRole("button", { name: "Close", exact: true }).tap();
    await expect(sheet).toBeHidden();
    await page.reload();
    await expect(page.getByRole("heading", { level: 1 })).toContainText(
      /aligned dialogue/i,
    );
    await openPanel(page, "transcript");
    await expect(word).toHaveAttribute("data-state", "muted");
    await word.tap();
    await expect(
      dock.getByRole("button", { name: "Keep", exact: true }),
    ).toHaveCount(0);
    await expect(dock.getByRole("button", { name: /^Fix text/ })).toBeVisible();
    await page.screenshot({
      path: "playwright-report/words-actionbar/phone-suppressed-dock.png",
    });
  });

  test("keeps the dock inside a 320 px screen with Record over reachable", async ({
    page,
  }) => {
    await page.setViewportSize({ width: 320, height: 640 });
    await openEdit(page);
    await openPanel(page, "transcript");
    const word = page.locator('.sys-script-word[data-word-key="reference::3"]');
    await word.tap();
    await expect(word).toHaveAttribute("data-selected");
    const dock = dockBar(page);
    await expect(dock).toBeVisible();
    const fits = await dock.evaluate((el) =>
      [el, ...el.querySelectorAll<HTMLElement>(".sys-dock-slot")].every(
        (node) => node.scrollWidth <= node.clientWidth,
      ),
    );
    expect(fits).toBe(true);
    const direct = dock.getByRole("button", { name: "Record over" });
    if ((await direct.count()) > 0) {
      await expect(direct).toBeVisible();
    } else {
      await dock.getByRole("button", { name: /^More/ }).tap();
      await expect(
        page.getByRole("menuitem", { name: "Record over", exact: true }),
      ).toBeVisible();
    }
  });

  test("docks the bar above the Player with 44 px targets that a touch reaches", async ({
    page,
  }) => {
    await openProject(page, projectPath);
    await phone.showTimeline(page);
    const dock = dockBar(page);
    await expect(dock).toBeVisible();
    const player = page.getByRole("group", { name: "Player" });
    const dockBox = await dock.boundingBox();
    const playerBox = await player.boundingBox();
    expect(dockBox && playerBox).toBeTruthy();
    if (!dockBox || !playerBox) return;
    expect(dockBox.y + dockBox.height).toBeLessThanOrEqual(playerBox.y + 1);
    for (const button of await dock.getByRole("button").all()) {
      const box = await button.boundingBox();
      expect(box?.height ?? 0).toBeGreaterThanOrEqual(44);
      expect(box?.width ?? 0).toBeGreaterThanOrEqual(44);
      const hit = await button.evaluate((el) => {
        const r = el.getBoundingClientRect();
        const top = document.elementFromPoint(
          r.x + r.width / 2,
          r.y + r.height / 2,
        );
        return top === el || el.contains(top);
      });
      expect(hit).toBe(true);
    }
  });

  test("Split from the dock cuts at the playhead, and Inspect on a selected clip opens the sheet", async ({
    page,
  }) => {
    await openProject(page, projectPath);
    await phone.showTimeline(page);
    await seekTo(page, 10);
    const before = await clipCount(page);
    await dockBar(page)
      .getByRole("button", { name: /^Split/ })
      .tap();
    await expect.poll(() => clipCount(page)).toBeGreaterThan(before);
    await page.locator(".clip-hit").first().tap();
    await expect(page.getByRole("dialog")).toHaveCount(0);
    await inspectSelection(page);
    await expect(page.getByRole("dialog")).toBeVisible();
  });

  const selectedTrack = (page: Page) =>
    page.locator(".sys-track[data-selected]");
  const dockInspect = (page: Page) =>
    dockBar(page).getByRole("button", { name: "Inspect", exact: true });

  test("a first tap on a track avatar selects it and shows its dock, a second opens the sheet at half", async ({
    page,
  }) => {
    await openProject(page, projectPath);
    await phone.showTimeline(page);
    const header = trackHeaderButton(page, "reference");
    await expect(header).toHaveAttribute("aria-pressed", "false");
    await header.tap();
    await expect(header).toHaveAttribute("aria-pressed", "true");
    await expect(selectedTrack(page)).toHaveCount(1);
    await expect(dockInspect(page)).toBeVisible();
    await expect(inspector(page)).toHaveCount(0);
    await header.tap();
    await expect(inspector(page)).toBeVisible();
    await expect(inspector(page)).toHaveAttribute("data-detent", "half");
  });

  test("Enter on a track avatar follows the same select-then-open rule", async ({
    page,
  }) => {
    await openProject(page, projectPath);
    await phone.showTimeline(page);
    const header = trackHeaderButton(page, "reference");
    await header.focus();
    await page.keyboard.press("Enter");
    await expect(header).toHaveAttribute("aria-pressed", "true");
    await expect(dockInspect(page)).toBeVisible();
    await expect(inspector(page)).toHaveCount(0);
    await page.keyboard.press("Enter");
    await expect(inspector(page)).toBeVisible();
    await expect(inspector(page)).toHaveAttribute("data-detent", "half");
  });

  test("with a clip selected, the first tap on an avatar selects the track and opens nothing", async ({
    page,
  }) => {
    await openProject(page, projectPath);
    await phone.showTimeline(page);
    const clip = page.locator(".clip-hit").first();
    await clip.tap();
    await expect(clip).toHaveAttribute("aria-pressed", "true");
    const header = trackHeaderButton(page, "reference");
    await header.tap();
    await expect(header).toHaveAttribute("aria-pressed", "true");
    await expect(clip).toHaveAttribute("aria-pressed", "false");
    await expect(inspector(page)).toHaveCount(0);
    await expect(dockInspect(page)).toBeVisible();
  });
});

test.describe("Tablet track header", () => {
  test.use({ viewport: { width: 1024, height: 768 }, hasTouch: true });

  test("one touch tap on a track avatar still opens the Inspector", async ({
    page,
  }) => {
    await openEdit(page);
    const header = trackHeaderButton(page, "reference");
    await header.tap();
    await expect(inspector(page)).toBeVisible();
    await expect(header).toHaveAttribute("aria-pressed", "true");
  });
});

test.describe("Keys and focus", () => {
  test.use({ viewport: { width: 1280, height: 800 } });

  test("C opens the Review composer, focused, so typing a comment fires no shortcut", async ({
    page,
  }) => {
    await openEdit(page);
    await selectFirstClip(page);
    const sent = watchCommands(page);
    await page.locator("body").press("c");
    const composer = page.locator(".rv-compose").getByRole("textbox", {
      name: "Comment",
      exact: true,
    });
    await expect(composer).toBeFocused();
    await page.keyboard.type("my");
    await expect(composer).toHaveValue("my");
    expect(sent.filter((c) => c.type === "EditSelectedRange")).toHaveLength(0);
  });

  test("M outside the Edit stage never mutes the hidden Edit selection", async ({
    page,
  }) => {
    await openEdit(page);
    await selectFirstClip(page);
    await goToStage(page, "review");
    const sent = watchCommands(page);
    await page.locator("body").press("m");
    await expect(
      page.getByRole("status").filter({ hasText: /Range mute/ }),
    ).toHaveCount(0);
    expect(sent.filter((c) => c.type === "EditSelectedRange")).toHaveLength(0);
  });

  test("Close hands focus back to the Inspect button", async ({ page }) => {
    await openEdit(page);
    await selectFirstClip(page);
    await inspectSelection(page);
    await inspector(page).getByRole("button", { name: "Close" }).click();
    await expect(inspector(page)).toHaveCount(0);
    await expect(
      selectionBar(page).getByRole("button", { name: "Inspect", exact: true }),
    ).toBeFocused();
  });

  test("a track header says it is selected while its Inspector is open", async ({
    page,
  }) => {
    // System/TrackHeader's select button reports aria-pressed (selected), not
    // aria-expanded; the Inspector it opens is announced by its own region.
    await openEdit(page);
    const header = trackHeaderButton(page, "reference");
    await expect(header).toHaveAttribute("aria-pressed", "false");
    await header.focus();
    await page.keyboard.press("Enter");
    await expect(inspector(page)).toBeVisible();
    await expect(header).toHaveAttribute("aria-pressed", "true");
  });
});

test.describe("Action bar follows and stays clear", () => {
  test.use({ viewport: { width: 1280, height: 800 } });

  test("follows the next clip when the selection moves to another lane", async ({
    page,
  }) => {
    await openEdit(page);
    await selectFirstClip(page);
    const bar = selectionBar(page);
    await expect(bar).toBeVisible();
    const first = await bar.boundingBox();
    const last = page.locator(".clip-hit").last();
    await last.click();
    await expect(last).toHaveAttribute("aria-pressed", "true");
    // The bar hangs above its selection and drops below only where hanging would
    // cross the ruler (#3489); the last lane is well clear of it, so it stays above.
    await expect(bar).toBeVisible();
    await expect
      .poll(async () => {
        const [clip, box] = await Promise.all([
          last.boundingBox(),
          bar.boundingBox(),
        ]);
        if (!clip || !box || !first || box.y === first.y) return null;
        return clip.y - (box.y + box.height);
      })
      .toBeGreaterThanOrEqual(-1);
    const [clip, box] = await Promise.all([
      last.boundingBox(),
      bar.boundingBox(),
    ]);
    expect(clip!.y - (box!.y + box!.height)).toBeLessThanOrEqual(16);
  });

  test("hangs above a selected word so the next lines stay clickable", async ({
    page,
  }) => {
    await openEdit(page);
    await openPanel(page, "transcript");
    const words = page.locator(
      '.sys-script-body .sys-script-word[data-word-key^="reference:"]',
    );
    await words.nth(2).click();
    const bar = selectionBar(page);
    await expect(bar).toBeVisible();
    const word = await words.nth(2).boundingBox();
    await expect
      .poll(async () => (await bar.boundingBox())?.y ?? Number.NaN)
      .toBeLessThanOrEqual((word?.y ?? 0) + 1);
    const count = await words.count();
    let later = -1;
    for (let i = 3; i < count; i++) {
      const box = await words.nth(i).boundingBox();
      if (box && word && box.y > word.y + word.height) {
        later = i;
        break;
      }
    }
    expect(later).toBeGreaterThan(2);
    await words.nth(later).click({ modifiers: ["Shift"] });
    await expect(words.nth(later)).toHaveAttribute("data-selected");
  });
});

const WORD_WAIT_REASON = "Wait for the current action to finish.";

async function savedWord(page: Page) {
  const response = await page.request.get(
    `/api/project?path=${encodeURIComponent(projectPath)}&phase=full`,
  );
  expect(response.ok()).toBe(true);
  const snapshot = (await response.json()) as {
    transcript: {
      utterances: {
        track_id: string;
        words?: {
          word_index: number;
          text: string;
          start: number;
          end: number;
          suppressed?: boolean;
          ignored?: boolean;
        }[];
      }[];
    };
  };
  const word = snapshot.transcript.utterances
    .filter((utterance) => utterance.track_id === "reference")
    .flatMap((utterance) => utterance.words ?? [])
    .find((item) => item.word_index === 3);
  if (!word) throw new Error("word missing from saved transcript");
  return word;
}

for (const { width, touch, short } of [
  { width: 1440, touch: false, short: false },
  { width: 390, touch: true, short: false },
  { width: 320, touch: true, short: true },
]) {
  test.describe(`Word Inspector save wait at ${width}`, () => {
    test.use({
      viewport: touch
        ? { width: 390, height: 844 }
        : { width: 1440, height: 900 },
      hasTouch: touch,
      isMobile: touch,
      reducedMotion: "reduce",
    });
    for (const suppress of [true, false]) {
      test(`explains a held ${suppress ? "Suppress" : "Unsuppress"} save`, async ({
        page,
      }, testInfo) => {
        if (touch) await rememberInspectorDetent(page, "full");
        await openEdit(page);
        await openPanel(page, "transcript");
        const word = page.locator(
          '.sys-script-word[data-word-key="reference::3"]',
        );
        if (touch) await word.tap();
        else await word.click();
        await expect(word).toHaveAttribute("data-selected");
        await inspectSelectionByKey(page);
        const dialog = page.locator(".sys-inspector");
        const body = dialog.locator('.sys-inspector-row[data-row="actions"]');
        const suppressButton = body.getByRole("button", {
          name: "Suppress",
          exact: true,
        });
        await expect(suppressButton).toBeEnabled();
        if (!suppress) {
          if (touch) await suppressButton.tap();
          else await suppressButton.click();
          await expect(word).toHaveAttribute("data-state", "muted");
          const setupToast = page
            .getByRole("region", { name: "Status messages" })
            .locator(".ui-toast")
            .filter({ hasText: "Word dropped from the transcript text" });
          await expect(setupToast).toBeVisible();
          await setupToast
            .getByRole("button", { name: "Dismiss", exact: true })
            .click();
          await expect(setupToast).toBeHidden();
        }
        if (short) {
          await page.setViewportSize({ width: 320, height: 568 });
          await page.locator("html").evaluate((html) => {
            html.style.fontSize = "32px";
          });
          await expect(page.locator(".sys-inspector--takeover")).toBeVisible();
        }
        const active = body.getByRole("button", {
          name: suppress ? "Suppress" : "Unsuppress",
          exact: true,
        });
        await active.scrollIntoViewIfNeeded();
        await expect(active).toBeEnabled();
        await expect(active).not.toHaveAttribute("aria-describedby");
        const status = body.getByRole("status");
        await expect(status).toHaveCount(1);
        await expect(status).toHaveText("");
        expect(
          await status.evaluate((node) => node.getBoundingClientRect().height),
        ).toBe(0);
        const before = await savedWord(page);
        expect(before.text).toBe("delighted");
        expect(Boolean(before.suppressed)).toBe(!suppress);
        let finish!: () => void;
        const held = new Promise<void>((resolve) => {
          finish = resolve;
        });
        const commands: { type: string; payload: Record<string, unknown> }[] =
          [];
        await page.route("**/api/document/command**", async (route) => {
          const command = route.request().postDataJSON();
          if (command.type === "SetTranscriptWordSuppressed") {
            commands.push(command);
            await held;
          }
          await route.continue();
        });
        const reply = page.waitForResponse(
          (response) =>
            response.url().includes("/api/document/command") &&
            response.request().postDataJSON()?.type ===
              "SetTranscriptWordSuppressed",
        );
        try {
          if (touch) await active.tap();
          else await active.press("Enter");
          await expect.poll(() => commands.length).toBe(1);
          await expect(active).toBeDisabled();
          await expect(status).toHaveText(WORD_WAIT_REASON);
          const note = status.getByText(WORD_WAIT_REASON, { exact: true });
          const noteId = await note.getAttribute("id");
          if (!noteId) throw new Error("wait note lacks a description id");
          const buttons = body.locator(".modifier-actions").getByRole("button");
          await expect(buttons).toHaveCount(suppress ? 1 : 2);
          for (const button of await buttons.all()) {
            await expect(button).toBeDisabled();
            await expect(button).toHaveAccessibleDescription(WORD_WAIT_REASON);
            await expect(button).toHaveAttribute("aria-describedby", noteId);
          }
          await status.scrollIntoViewIfNeeded();
          await expect(note).toBeInViewport({ ratio: 1 });
          await expect(active).toBeInViewport({ ratio: 1 });
          for (const target of [note, active]) {
            expect(
              await target.evaluate((element) => {
                const rect = element.getBoundingClientRect();
                return element.contains(
                  document.elementFromPoint(
                    rect.x + rect.width / 2,
                    rect.y + rect.height / 2,
                  ),
                );
              }),
            ).toBe(true);
          }
          const activeBox = await active.boundingBox();
          const noteBox = await note.boundingBox();
          expect(activeBox).not.toBeNull();
          expect(noteBox).not.toBeNull();
          expect(noteBox!.y).toBeGreaterThanOrEqual(
            activeBox!.y + activeBox!.height,
          );
          await expectPageAxeClean(page, ".sys-inspector");
          await page.screenshot({ path: testInfo.outputPath("held.png") });
        } finally {
          finish();
        }
        expect((await reply).ok()).toBe(true);
        const recovered = body.getByRole("button", {
          name: suppress ? "Unsuppress" : "Suppress",
          exact: true,
        });
        await expect(recovered).toBeEnabled();
        await expect(status).toHaveText("");
        expect(
          await status.evaluate((node) => node.getBoundingClientRect().height),
        ).toBe(0);
        for (const button of await body
          .locator(".modifier-actions")
          .getByRole("button")
          .all()) {
          await expect(button).toBeEnabled();
          await expect(button).not.toHaveAttribute("aria-describedby");
          await expect(button).not.toHaveAccessibleDescription(
            WORD_WAIT_REASON,
          );
        }
        expect(commands).toHaveLength(1);
        expect(commands[0].payload).toEqual({
          track_id: "reference",
          word_index: 3,
          suppressed: suppress,
          expected_text: "delighted",
        });
        const after = await savedWord(page);
        expect(Boolean(after.suppressed)).toBe(suppress);
        expect(after).toMatchObject({
          text: before.text,
          start: before.start,
          end: before.end,
        });
        expect(Boolean(after.ignored)).toBe(Boolean(before.ignored));
        if (suppress) await expect(word).toHaveAttribute("data-state", "muted");
        else await expect(word).not.toHaveAttribute("data-state", "muted");
        await recovered.focus();
        await expect(recovered).toBeFocused();
        await page.keyboard.press("Tab");
        await expect(
          body.getByRole("button", {
            name: "Return to automatic",
            exact: true,
          }),
        ).toBeFocused();
        await expectPageAxeClean(page, ".sys-inspector");
      });
    }
  });
}

test.describe("Keep on words at 320 px", () => {
  test.use({ viewport: { width: 320, height: 640 }, hasTouch: true });

  test("focus stays on the dock after Keep and Enter splits nothing", async ({
    page,
  }) => {
    const { keep, struck } = await selectAroundCutWords(page, dockBar);
    const sent = watchCommands(page);
    await keep.focus();
    await page.keyboard.press("Enter");
    await expect(struck).toHaveCount(0);
    await expect
      .poll(() =>
        page.evaluate(
          () =>
            document.activeElement
              ?.closest('[role="group"]')
              ?.getAttribute("aria-label") ?? document.activeElement?.tagName,
        ),
      )
      .toBe("Edit actions");
    await page.keyboard.press("Enter");
    await page.evaluate(
      () =>
        new Promise<void>((resolve) =>
          requestAnimationFrame(() => requestAnimationFrame(() => resolve())),
        ),
    );
    expect(sent.map((command) => command.type)).toEqual(["RestoreAppliedEdit"]);
  });
});
