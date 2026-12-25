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
import { setRootFontSize } from "./rootFontSize";
import {
  type Box,
  endKnobCentre,
  extendBy,
  openScriptWithBar,
  pointerOnBar,
  SCRIPT_BAR,
  type ScriptBarProbe,
  scriptScrollTo,
  selectWord,
  settledProbe,
  wordKeyOnLine,
} from "./scriptBarFlow";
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
import {
  selectWord as pressWord,
  withDocumentCommandTypes,
} from "./transcriptEdit";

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
  await pressWord(page, words.nth(2));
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

  test("a bar Cut on words ripples and Keep brings the words back", async ({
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
    await expect(keep).toBeEnabled();
    const sent = watchCommands(page);
    await keep.click();
    await expect(live).toHaveCount(before);
    expect(
      sent.filter((command) => command.type === "RestoreAppliedEdit"),
    ).toHaveLength(1);
  });

  test("a gap cut on words shows Keep disabled with the History reason", async ({
    page,
  }) => {
    await page.request.post("/api/transcript/refine/waive", {
      data: { path: projectPath, reason: "e2e keep on words" },
    });
    await postDocumentCommand(
      page,
      "e2e-keep-gap",
      "CutRange",
      { start: 2.79, end: 4.04, mode: "gap" },
      projectPath,
    );
    await openEdit(page);
    await openPanel(page, "transcript");
    const live = page.locator(
      '.sys-script-body .sys-script-word[data-word-key^="reference:"]:not([data-state="cut"])',
    );
    await live.nth(1).click();
    await live.nth(2).click({ modifiers: ["Shift"] });
    await expect(selectionBar(page)).toBeVisible();
    const keep = selectionBar(page).getByRole("button", {
      name: "Keep",
      exact: true,
    });
    await expect(keep).toBeDisabled();
    await expect(keep).toHaveAttribute("data-tip", "Undo this in History");
  });

  test("a muted word offers no Keep", async ({ page }) => {
    await openEdit(page);
    await openPanel(page, "transcript");
    const words = page.locator(
      '.sys-script-body .sys-script-word[data-word-key^="reference:"]',
    );
    await pressWord(page, words.nth(2));
    const bar = selectionBar(page);
    await bar.getByRole("button", { name: /^More/ }).click();
    await page.getByRole("menuitem", { name: "Mute", exact: true }).click();
    await expect(words.nth(2)).toHaveAttribute("data-state", "muted");
    await pressWord(page, words.nth(2));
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
    await pressWord(page, word);
    const bar = selectionBar(page);
    await expect(
      bar.getByRole("button", { name: "Record over" }),
    ).toHaveAttribute("data-tip", /Opens Record to replace these words/);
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
    await pressWord(page, word);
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
    await pressWord(page, word);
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
    await pressWord(page, word);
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
    await pressWord(page, word);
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
    await pressWord(page, word);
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
    await pressWord(page, word);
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

  test("hangs below a selected word, and a later word clear of the bar still extends the range", async ({
    page,
  }) => {
    await openEdit(page);
    await openPanel(page, "transcript");
    const words = page.locator(
      '.sys-script-body .sys-script-word[data-word-key^="reference:"]',
    );
    await pressWord(page, words.nth(2));
    const bar = selectionBar(page);
    await expect(bar).toBeVisible();
    const word = await words.nth(2).boundingBox();
    await expect
      .poll(async () => (await bar.boundingBox())?.y ?? Number.NaN)
      .toBeGreaterThanOrEqual((word?.y ?? 0) + (word?.height ?? 0));
    const barBox = await bar.boundingBox();
    const count = await words.count();
    let later = -1;
    for (let i = 3; i < count; i++) {
      const box = await words.nth(i).boundingBox();
      if (
        box &&
        word &&
        barBox &&
        box.y > word.y + word.height &&
        (box.y >= barBox.y + barBox.height ||
          box.x + box.width <= barBox.x ||
          box.x >= barBox.x + barBox.width)
      ) {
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
        await pressWord(page, word);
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
          await page.setViewportSize({ width: 320, height: 435 });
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
        await expect(active).toHaveAccessibleDescription(
          (await active.getAttribute("data-tip"))!,
        );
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
          await expect(button).toHaveAccessibleDescription(
            (await button.getAttribute("data-tip")) ?? "",
          );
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

const SCRIPT_BAR_CELLS = [
  { name: "laptop 1280x800", width: 1280, height: 800, touch: false, font: 16 },
  { name: "iPad 820x1180", width: 820, height: 1180, touch: true, font: 16 },
  {
    name: "laptop 200% text",
    width: 1280,
    height: 800,
    touch: false,
    font: 32,
  },
  { name: "iPad 200% text", width: 820, height: 1180, touch: true, font: 32 },
] as const;

for (const cell of SCRIPT_BAR_CELLS) {
  test.describe(`the floating word bar over the Script at ${cell.name}`, () => {
    test.use({
      viewport: { width: cell.width, height: cell.height },
      hasTouch: cell.touch,
    });

    async function open(page: Page): Promise<void> {
      await page.addInitScript(() => {
        localStorage.setItem("sharecut.coachTipSeen.selectionHandles", "1");
      });
      await openScriptWithBar(page, projectPath);
      if (cell.font !== 16) await setRootFontSize(page, cell.font);
      await scriptScrollTo(page, 0);
    }

    function expectBelowOrDocked(probe: ScriptBarProbe): void {
      const bar = probe.bar as Box;
      const selected = probe.selected as Box;
      if (cell.font === 16 || bar.top >= selected.bottom) {
        expect(bar.top).toBeGreaterThanOrEqual(selected.bottom);
        return;
      }
      if (bar.bottom <= selected.top) return;
      expectInsideScript(probe);
    }

    function expectInsideScript(probe: ScriptBarProbe): void {
      const bar = probe.bar as Box;
      expect(bar.top).toBeGreaterThanOrEqual(probe.region.top);
      expect(bar.bottom).toBeLessThanOrEqual(probe.region.bottom);
    }

    function expectOnScreen(probe: ScriptBarProbe): void {
      expect(probe.bar).not.toBeNull();
      const bar = probe.bar as Box;
      expect(bar.left).toBeGreaterThanOrEqual(0);
      expect(bar.top).toBeGreaterThanOrEqual(0);
      expect(bar.right).toBeLessThanOrEqual(probe.viewport.width);
      expect(bar.bottom).toBeLessThanOrEqual(probe.viewport.height);
      expect(probe.headerOverlap).toBe(0);
      expect(probe.headerButtons.filter((b) => b.covered)).toEqual([]);
      if (cell.touch)
        for (const button of probe.barButtons)
          expect(button.height, button.name).toBeGreaterThanOrEqual(44);
    }

    test("sits below a mid-turn word, so a click on the line above still reaches its word", async ({
      page,
    }) => {
      await open(page);
      await selectWord(page, await wordKeyOnLine(page, 1), cell.touch);
      const probe = await settledProbe(page);
      expectOnScreen(probe);
      expectBelowOrDocked(probe);
      expect(probe.lineAbove.length).toBeGreaterThan(0);
      expect(probe.lineAbove.filter((w) => w.covered)).toEqual([]);
      const above = probe.lineAbove.at(-1)?.key ?? "";
      await selectWord(page, above, cell.touch);
      await expect(selectionBar(page)).toBeVisible();
      await page.keyboard.press("Escape");
      await expect(selectionBar(page)).toBeHidden();
    });

    test("sits below a first-line word and leaves the Script header and its buttons alone", async ({
      page,
    }) => {
      await open(page);
      await selectWord(page, await wordKeyOnLine(page, 0), cell.touch);
      const probe = await settledProbe(page);
      expectOnScreen(probe);
      expectBelowOrDocked(probe);
      await selectionBar(page)
        .getByRole("button", { name: "Cut", exact: true })
        .click({ trial: true });
    });

    test("a selection that spans lines hangs below its last line", async ({
      page,
    }) => {
      await open(page);
      await selectWord(page, await wordKeyOnLine(page, 0), cell.touch);
      await extendBy(page, 9);
      const probe = await settledProbe(page);
      expectOnScreen(probe);
      expectBelowOrDocked(probe);
    });

    test("on the last line it covers no word below, or flips above the line, never far away", async ({
      page,
    }) => {
      await open(page);
      await scriptScrollTo(page, "bottom");
      const last = page.locator(".sys-script-word").last();
      await last.scrollIntoViewIfNeeded();
      const key = (await last.getAttribute("data-word-key")) ?? "";
      await selectWord(page, key, cell.touch);
      const probe = await settledProbe(page);
      expectOnScreen(probe);
      const bar = probe.bar as Box;
      const selected = probe.selected as Box;
      if (bar.top >= selected.bottom) {
        expect(probe.coveredWords).toEqual([]);
        return;
      }
      if (bar.bottom <= selected.top) {
        expect(selected.top - bar.bottom).toBeLessThanOrEqual(
          2 * (bar.bottom - bar.top),
        );
        return;
      }
      expectInsideScript(probe);
    });

    test("the bar is not under the pointer while a knob is held, and returns on release", async ({
      page,
    }) => {
      await open(page);
      await selectWord(page, await wordKeyOnLine(page, 1), cell.touch);
      await settledProbe(page);
      const start = await endKnobCentre(page);
      await page.mouse.move(start.x, start.y);
      await page.mouse.down();
      const covered: number[] = [];
      for (let step = 1; step <= 24; step++) {
        const point = { x: start.x, y: start.y + 4 * step };
        await page.mouse.move(point.x, point.y);
        if (await pointerOnBar(page, point)) covered.push(step);
      }
      await page.mouse.up();
      expect(covered).toEqual([]);
      await expect(selectionBar(page)).toBeVisible();
      await expect(selectionBar(page)).toHaveCSS("visibility", "visible");
      const probe = await settledProbe(page);
      expectOnScreen(probe);
    });

    test("growing the selection keeps the bar's left edge fixed", async ({
      page,
    }) => {
      await open(page);
      await selectWord(page, await wordKeyOnLine(page, 0), cell.touch);
      const lefts: number[] = [];
      for (let press = 0; press <= 18; press++) {
        if (press > 0) await page.keyboard.press("Shift+ArrowRight");
        const probe = await settledProbe(page);
        expectOnScreen(probe);
        lefts.push(Math.round((probe.bar as Box).left));
      }
      const runs = lefts.filter(
        (left, at) => at === 0 || left !== lefts[at - 1],
      );
      expect(runs.length).toBeLessThanOrEqual(2);
      expect(new Set(runs).size).toBe(runs.length);
      if (cell.font === 16) expect(runs).toHaveLength(1);
    });

    if (cell.font > 16)
      test("sweeping the Script by hand leaves the Script for the dock at most once, and never covers the selected words", async ({
        page,
      }) => {
        await open(page);
        await selectWord(page, await wordKeyOnLine(page, 1), cell.touch);
        await settledProbe(page);
        const SWEEP_STEP = 6;
        const MIN_SHOWN = 4;
        let inView = 0;
        let switches = 0;
        let wasDocked: boolean | null = null;
        for (let scrolled = 0; scrolled <= 600; scrolled += SWEEP_STEP) {
          await scriptScrollTo(page, scrolled);
          const probe = await settledProbe(page);
          const sel = probe.selected as Box;
          const shown =
            Math.min(sel.bottom, probe.region.bottom) -
            Math.max(sel.top, probe.region.top);
          if (shown < MIN_SHOWN) continue;
          inView += 1;
          const bar = probe.bar as Box;
          const at = `scrolled ${scrolled}`;
          expect(probe.headerOverlap, at).toBe(0);
          const apart =
            bar.right <= sel.left ||
            bar.left >= sel.right ||
            bar.bottom <= sel.top ||
            bar.top >= sel.bottom;
          expect(apart, at).toBe(true);
          const docked =
            bar.right <= probe.region.left ||
            bar.bottom <= probe.region.top ||
            bar.top >= probe.region.bottom;
          if (wasDocked !== null && docked !== wasDocked) switches += 1;
          wasDocked = docked;
        }
        expect(inView).toBeGreaterThan(1);
        expect(switches).toBeLessThanOrEqual(2);
      });

    if (cell.font > 16)
      test("after a hand scroll the selection leaves, and the bar docks clear of the Script header and Find", async ({
        page,
      }) => {
        await open(page);
        await selectWord(page, await wordKeyOnLine(page, 1), cell.touch);
        await scriptScrollTo(page, "bottom");
        const probe = await settledProbe(page);
        expect(probe.selected?.bottom).toBeLessThanOrEqual(probe.region.top);
        expectOnScreen(probe);
        const bar = probe.bar as Box;
        if (
          cell.width > 1000 &&
          probe.trackHeaders &&
          bar.left < probe.trackHeaders.right
        )
          throw new Error("the dock covers the track headers");
        await page
          .getByRole("button", { name: "Find in transcript" })
          .click({ timeout: 3000 });
        await expect(
          page.getByRole("searchbox", { name: "Find", exact: true }),
        ).toBeVisible();
      });
  });
}

const HINT_CELLS = [
  { name: "iPad 820x1180", width: 820, height: 1180 },
  { name: "iPad 1024x1366", width: 1024, height: 1366 },
  { name: "iPad 1180x820 landscape", width: 1180, height: 820 },
] as const;

for (const cell of HINT_CELLS) {
  for (const line of [0, 1]) {
    test.describe(`the touch hint and the word bar at ${cell.name}, line ${line}`, () => {
      test.use({
        viewport: { width: cell.width, height: cell.height },
        hasTouch: true,
      });

      test("never overlap: the hint and its Dismiss are what a finger reaches", async ({
        page,
      }) => {
        await openScriptWithBar(page, projectPath);
        await scriptScrollTo(page, 0);
        await selectWord(page, await wordKeyOnLine(page, line), true);
        const hint = page.locator(".sys-coach-tip", {
          hasText: "Drag the handles to adjust",
        });
        await expect(hint).toBeVisible();
        const probe = await settledProbe(page);
        const dismiss = hint.getByRole("button", { name: "Dismiss hint" });
        const reached = async (target: Locator) => {
          const box = (await target.boundingBox()) as {
            x: number;
            y: number;
            width: number;
            height: number;
          };
          return page.evaluate(
            ([x, y]) =>
              document.elementFromPoint(x, y)?.closest(".sys-coach-tip") !==
              null,
            [box.x + box.width / 2, box.y + box.height / 2],
          );
        };
        expect(await reached(hint)).toBe(true);
        expect(await reached(dismiss)).toBe(true);
        const tipBox = (await hint.boundingBox()) as {
          x: number;
          y: number;
          width: number;
          height: number;
        };
        const bar = probe.bar as Box;
        const apart =
          bar.right <= tipBox.x ||
          bar.left >= tipBox.x + tipBox.width ||
          bar.bottom <= tipBox.y ||
          bar.top >= tipBox.y + tipBox.height;
        expect(apart).toBe(true);
        expect(probe.headerOverlap).toBe(0);
      });
    });
  }
}

const KNOB_CELLS = [
  {
    name: "laptop 1280x640 at 200%",
    width: 1280,
    height: 640,
    touch: false,
    hint: false,
    line: 1,
  },
  {
    name: "iPad 1180x820 landscape at 200%",
    width: 1180,
    height: 820,
    touch: true,
    hint: false,
    line: 0,
  },
  {
    name: "iPad 1180x820 landscape at 200% with the hint",
    width: 1180,
    height: 820,
    touch: true,
    hint: true,
    line: 0,
  },
  {
    name: "iPad 820x1180 at 200% with the hint",
    width: 820,
    height: 1180,
    touch: true,
    hint: true,
    line: 1,
  },
] as const;

for (const cell of KNOB_CELLS) {
  test.describe(`the word bar never covers the selection or its knobs at ${cell.name}`, () => {
    test.use({
      viewport: { width: cell.width, height: cell.height },
      hasTouch: cell.touch,
    });

    async function openSelected(page: Page): Promise<void> {
      await page.addInitScript((hint) => {
        if (!hint)
          localStorage.setItem("sharecut.coachTipSeen.selectionHandles", "1");
      }, cell.hint);
      await openScriptWithBar(page, projectPath);
      await setRootFontSize(page, 32);
      await scriptScrollTo(page, 0);
      await selectWord(page, await wordKeyOnLine(page, cell.line), cell.touch);
      await settledProbe(page);
    }

    const knobAt = (page: Page) =>
      page.evaluate(() => {
        const rect = (el: Element | null) => {
          if (!el) return null;
          const r = el.getBoundingClientRect();
          return { x: (r.left + r.right) / 2, y: (r.top + r.bottom) / 2 };
        };
        const bar = document.querySelector(
          '[role="group"][aria-label="Selection actions"]',
        );
        const hits = ["start", "end"].map((edge) => {
          const knob = document.querySelector(
            `.sys-handle[data-edge="${edge}"] .sys-handle-knob`,
          );
          const at = rect(knob);
          const top = at ? document.elementFromPoint(at.x, at.y) : null;
          return {
            edge,
            at,
            onBar: top !== null && bar !== null && bar.contains(top),
            onKnob: top !== null && top.closest(".sys-handle") !== null,
          };
        });
        return hits;
      });

    test("the end knob is what a pointer reaches, and dragging it grows the selection", async ({
      page,
    }) => {
      await openSelected(page);
      const hits = await knobAt(page);
      const end = hits.find((h) => h.edge === "end");
      expect(end?.onBar).toBe(false);
      expect(end?.onKnob).toBe(true);
      const from = end?.at as { x: number; y: number };
      const before = await page
        .locator(".sys-script-word[data-selected]")
        .count();
      if (cell.touch) {
        const cdp = await page.context().newCDPSession(page);
        const DRAG_STEPS = 10;
        await cdp.send("Input.dispatchTouchEvent", {
          type: "touchStart",
          touchPoints: [from],
        });
        for (let step = 1; step <= DRAG_STEPS; step++)
          await cdp.send("Input.dispatchTouchEvent", {
            type: "touchMove",
            touchPoints: [{ x: from.x + step * 6, y: from.y + step * 4 }],
          });
        await cdp.send("Input.dispatchTouchEvent", {
          type: "touchEnd",
          touchPoints: [],
        });
      } else {
        await page.mouse.move(from.x, from.y);
        await page.mouse.down();
        for (let step = 1; step <= 10; step++)
          await page.mouse.move(from.x + step * 6, from.y + step * 4);
        await page.mouse.up();
      }
      await expect
        .poll(() => page.locator(".sys-script-word[data-selected]").count())
        .toBeGreaterThan(before);
    });

    test("a tap on the end knob runs no bar verb", async ({ page }) => {
      await openSelected(page);
      const end = (await knobAt(page)).find((h) => h.edge === "end");
      const at = end?.at as { x: number; y: number };
      const types = await withDocumentCommandTypes(page, async (sent) => {
        if (cell.touch) await page.touchscreen.tap(at.x, at.y);
        else await page.mouse.click(at.x, at.y);
        await expect(page.getByText(/Record stage|Saving/)).toHaveCount(0);
        return [...sent];
      });
      expect(types).toEqual([]);
    });

    test("the bar clears the selected words, both knobs and the Timeline corner", async ({
      page,
    }) => {
      await openSelected(page);
      const probe = await settledProbe(page);
      const bar = probe.bar as Box;
      const overlap = (a: Box, b: Box) =>
        a.left < b.right &&
        a.right > b.left &&
        a.top < b.bottom &&
        a.bottom > b.top;
      expect(overlap(bar, probe.selected as Box)).toBe(false);
      const corner = await page.evaluate(() => {
        const el = document.querySelector(".edit-corner");
        if (!el) return null;
        const r = el.getBoundingClientRect();
        return { left: r.left, top: r.top, right: r.right, bottom: r.bottom };
      });
      if (corner) expect(overlap(bar, corner)).toBe(false);
      expect(probe.headerOverlap).toBe(0);
    });
  });
}

const REACH_CELLS = [
  {
    name: "laptop 1280x640",
    width: 1280,
    height: 640,
    touch: false,
    hint: false,
  },
  {
    name: "iPad 1180x820 landscape",
    width: 1180,
    height: 820,
    touch: true,
    hint: false,
  },
  {
    name: "iPad 1180x820 landscape with the hint",
    width: 1180,
    height: 820,
    touch: true,
    hint: true,
  },
] as const;

for (const cell of REACH_CELLS) {
  test.describe(`every word bar verb stays reachable at ${cell.name} at 200% text`, () => {
    test.use({
      viewport: { width: cell.width, height: cell.height },
      hasTouch: cell.touch,
    });

    test("no verb, Cut included, is clipped or covered while the Script scrolls", async ({
      page,
    }) => {
      await page.addInitScript((hint) => {
        if (!hint)
          localStorage.setItem("sharecut.coachTipSeen.selectionHandles", "1");
      }, cell.hint);
      await openScriptWithBar(page, projectPath);
      await setRootFontSize(page, 32);
      await scriptScrollTo(page, 0);
      await selectWord(page, await wordKeyOnLine(page, 0), cell.touch);
      const SWEEP_STEP = 8;
      const SWEEP_END = 400;
      for (let scrolled = 0; scrolled <= SWEEP_END; scrolled += SWEEP_STEP) {
        await scriptScrollTo(page, scrolled);
        await settledProbe(page);
        const found = await page.evaluate((selector) => {
          const bar = document.querySelector(selector) as HTMLElement;
          const row = bar.querySelector(".sys-actions-row") as HTMLElement;
          const box = bar.getBoundingClientRect();
          const buttons = [...bar.querySelectorAll<HTMLElement>("button")];
          return {
            clipped: row.scrollWidth > row.clientWidth + 1,
            names: buttons.map(
              (b) =>
                b.getAttribute("aria-label") ?? b.textContent?.trim() ?? "",
            ),
            unreachable: buttons
              .filter((b) => {
                const r = b.getBoundingClientRect();
                const x = (r.left + r.right) / 2;
                const y = (r.top + r.bottom) / 2;
                const hit = document.elementFromPoint(x, y);
                return (
                  x < box.left ||
                  x > box.right ||
                  hit === null ||
                  hit.closest("button") !== b
                );
              })
              .map(
                (b) => b.getAttribute("aria-label") ?? b.textContent?.trim(),
              ),
          };
        }, SCRIPT_BAR);
        const at = `scrolled ${scrolled}`;
        expect(found.clipped, at).toBe(false);
        expect(found.unreachable, at).toEqual([]);
        expect(found.names.join("|"), at).toMatch(/Cut/);
      }
    });
  });
}

const WHEEL_CELLS = [
  { name: "iPad 1180x820 landscape", width: 1180, height: 820 },
  { name: "iPad 820x1180", width: 820, height: 1180 },
] as const;

for (const cell of WHEEL_CELLS) {
  test.describe(`the word bar folds and unfolds with the room at ${cell.name} at 200% text`, () => {
    test.use({
      viewport: { width: cell.width, height: cell.height },
      hasTouch: true,
    });

    const seen = (page: Page) =>
      page.evaluate(
        (selector) =>
          [...document.querySelectorAll(`${selector} button`)].map(
            (b) => b.getAttribute("aria-label") ?? b.textContent?.trim() ?? "",
          ),
        SCRIPT_BAR,
      );

    async function pick(page: Page): Promise<void> {
      await page.addInitScript(() => {
        localStorage.setItem("sharecut.coachTipSeen.selectionHandles", "1");
      });
      await openScriptWithBar(page, projectPath);
      await setRootFontSize(page, 32);
      await scriptScrollTo(page, 0);
      await selectWord(page, await wordKeyOnLine(page, 0), true);
      await settledProbe(page);
    }

    test("the More menu either fits or shows a half-visible row as its cue to scroll", async ({
      page,
    }) => {
      await pick(page);
      await page.locator(`${SCRIPT_BAR} [aria-haspopup="menu"]`).tap();
      const panel = page.locator(".ui-menu-panel");
      await expect(panel).toBeVisible();
      const cue = await panel.evaluate((el) => {
        const box = el.getBoundingClientRect();
        const rows = [...el.querySelectorAll<HTMLElement>('[role="menuitem"]')];
        const fractions = rows.map((row) => {
          const r = row.getBoundingClientRect();
          const shown =
            Math.min(r.bottom, box.bottom) - Math.max(r.top, box.top);
          return Math.max(0, Math.min(1, shown / r.height));
        });
        return {
          scrolls: el.scrollHeight > el.clientHeight + 1,
          partial: fractions.filter((f) => f > 0 && f < 1),
        };
      });
      if (cue.scrolls) {
        expect(cue.partial).toHaveLength(1);
        expect(cue.partial[0]).toBeGreaterThanOrEqual(0.3);
        expect(cue.partial[0]).toBeLessThanOrEqual(0.7);
      }
    });

    if (cell.width > 1000) {
      test("a verb that folds away hands its focus to More, and folding never paints the whole bar", async ({
        page,
      }) => {
        await pick(page);
        const bar = page.locator(SCRIPT_BAR);
        await bar.getByRole("button", { name: "Split", exact: true }).focus();
        const HAND_SCROLL = 184;
        await scriptScrollTo(page, HAND_SCROLL);
        await settledProbe(page);
        await expect(
          bar.getByRole("button", { name: "Split", exact: true }),
        ).toHaveCount(0);
        const onMore = await page.evaluate(
          (selector) =>
            document
              .querySelector(selector)
              ?.contains(document.activeElement) === true &&
            document.activeElement?.getAttribute("aria-haspopup") === "menu",
          SCRIPT_BAR,
        );
        expect(onMore).toBe(true);
        const FRAMES = 20;
        const counts = page.evaluate(
          ([selector, frames]) =>
            new Promise<number[]>((done) => {
              const out: number[] = [];
              const sample = () => {
                out.push(
                  document.querySelectorAll(`${selector} button`).length,
                );
                if (out.length < (frames as number))
                  requestAnimationFrame(sample);
                else done(out);
              };
              requestAnimationFrame(sample);
            }),
          [SCRIPT_BAR, FRAMES] as const,
        );
        await page.keyboard.press("Shift+ArrowRight");
        expect(new Set(await counts).size).toBe(1);
      });
    }

    test("an 8 px wheel sweep down and back shows what a jump to the same place shows", async ({
      page,
      context,
    }) => {
      test.setTimeout(240000);
      await pick(page);
      const body = (await page.locator(".sys-script-body").boundingBox()) as {
        x: number;
        y: number;
        width: number;
        height: number;
      };
      await page.mouse.move(body.x + body.width / 2, body.y + body.height / 2);
      const NOTCH = 8;
      const CHECKPOINTS = [96, 184, 240, 320];
      const top = async () =>
        page.evaluate(
          () =>
            document.querySelector<HTMLElement>(".sys-script-body")
              ?.scrollTop ?? 0,
        );
      const along: { at: number; names: string[]; dir: string }[] = [];
      const walk = async (dir: "down" | "up", goal: number) => {
        const FRAMES = 60;
        const STABLE = 4;
        for (;;) {
          const now = await top();
          if (dir === "down" ? now >= goal : now <= goal) return;
          const free = await page.evaluate(() => {
            const el = document.querySelector(".sys-script-body");
            if (!el) return null;
            const r = el.getBoundingClientRect();
            const GRID = 7;
            for (let row = 0; row < GRID; row++)
              for (let col = 0; col < GRID; col++) {
                const x = r.left + ((col + 0.5) / GRID) * r.width;
                const y = r.top + ((row + 0.5) / GRID) * r.height;
                if (
                  document.elementFromPoint(x, y)?.closest(".sys-script-body")
                )
                  return { x, y };
              }
            return null;
          });
          if (free) await page.mouse.move(free.x, free.y);
          await page.mouse.wheel(0, dir === "down" ? NOTCH : -NOTCH);
          let at = now;
          let same = 0;
          for (let frame = 0; frame < FRAMES && same < STABLE; frame++) {
            await page.evaluate(
              () =>
                new Promise<void>((done) =>
                  requestAnimationFrame(() => done()),
                ),
            );
            const next = await top();
            same = next === at && next !== now ? same + 1 : 0;
            at = next;
          }
          if (at === now) return;
          if (CHECKPOINTS.includes(at))
            along.push({ at, names: await seen(page), dir });
        }
      };
      const LAST = CHECKPOINTS[CHECKPOINTS.length - 1] as number;
      await walk("down", LAST);
      await walk("up", 0);
      expect(along.length).toBeGreaterThanOrEqual(CHECKPOINTS.length - 1);
      const fresh = await context.newPage();
      await fresh.setViewportSize({ width: cell.width, height: cell.height });
      for (const row of along) {
        await pick(fresh);
        await scriptScrollTo(fresh, row.at);
        await settledProbe(fresh);
        expect(row.names, `${row.dir} at ${row.at}`).toEqual(await seen(fresh));
      }
    });
  });
}

test.describe("the word bar on the phone dock", () => {
  test.use({
    viewport: { width: 390, height: 844 },
    hasTouch: true,
    isMobile: true,
  });

  test("a tapped word shows the dock inside the screen with 44 px targets", async ({
    page,
  }) => {
    await openProject(page, projectPath);
    await phone.showText(page);
    await pressWord(page, page.locator(".sys-script-word").first());
    const dock = dockBar(page);
    await expect(dock).toBeVisible();
    await expect(dock).toBeInViewport({ ratio: 1 });
    const heights = await dock
      .getByRole("button")
      .evaluateAll((buttons) =>
        buttons.map((b) => b.getBoundingClientRect().height),
      );
    for (const height of heights) expect(height).toBeGreaterThanOrEqual(44);
  });
});

const MENU_CELLS = [
  { name: "iPad 1180x820", width: 1180, height: 820, touch: true },
  { name: "iPad 820x1180", width: 820, height: 1180, touch: true },
  { name: "laptop 1280x640", width: 1280, height: 640, touch: false },
] as const;
const MENU_FONTS = [16, 32] as const;
const MENU_SCROLLS = [0, 60, 120, 184, 240, 320] as const;
const MENU_LINES = [0, 1] as const;
const MENU_MIN_OPENINGS = 37;
const MENU_TOP_TAP = 6;

for (const cell of MENU_CELLS) {
  test.describe(`the More menu stays in its room and clear of More at ${cell.name}`, () => {
    test.use({
      viewport: { width: cell.width, height: cell.height },
      hasTouch: cell.touch,
    });

    for (const font of MENU_FONTS) {
      test(`at ${font === 16 ? 100 : 200}% text, above and below`, async ({
        page,
      }) => {
        test.setTimeout(240000);
        await page.addInitScript(() => {
          localStorage.setItem("sharecut.coachTipSeen.selectionHandles", "1");
        });
        await openScriptWithBar(page, projectPath);
        await setRootFontSize(page, font);
        const trigger = page.locator(`${SCRIPT_BAR} [aria-haspopup="menu"]`);
        const panel = page.locator(".ui-menu-panel");
        let openings = 0;
        const sides = new Set<string>();
        for (const line of MENU_LINES) {
          for (const at of MENU_SCROLLS) {
            await page.keyboard.press("Escape");
            await expect(
              page.locator(".sys-script-word[data-selected]"),
            ).toHaveCount(0);
            await scriptScrollTo(page, 0);
            await selectWord(page, await wordKeyOnLine(page, line), cell.touch);
            await scriptScrollTo(page, at);
            await settledProbe(page);
            if ((await trigger.count()) === 0) continue;
            if (cell.touch) await trigger.tap();
            else await trigger.click();
            await expect(panel).toBeVisible();
            const seen = await page.evaluate(
              ([selector, tap]) => {
                const more = document.querySelector<HTMLElement>(
                  `${selector} [aria-haspopup="menu"]`,
                );
                const menu =
                  document.querySelector<HTMLElement>(".ui-menu-panel");
                if (!more || !menu) return null;
                const m = more.getBoundingClientRect();
                const p = menu.getBoundingClientRect();
                const rootPx =
                  Number.parseFloat(
                    getComputedStyle(document.documentElement).fontSize,
                  ) || 16;
                const room =
                  Number.parseFloat(
                    menu.style.getPropertyValue("--menu-available-height"),
                  ) * rootPx;
                const x = m.left + m.width / 2;
                const y = m.top + (tap as number);
                const hit = document.elementFromPoint(x, y);
                return {
                  above: p.bottom <= m.top + 1,
                  height: p.height,
                  room,
                  top: p.top,
                  bottom: p.bottom,
                  overlaps:
                    p.left < m.right &&
                    p.right > m.left &&
                    p.top < m.bottom &&
                    p.bottom > m.top,
                  inside: innerHeight,
                  x,
                  y,
                  onMore: hit !== null && more.contains(hit),
                };
              },
              [SCRIPT_BAR, MENU_TOP_TAP] as const,
            );
            expect(seen).not.toBeNull();
            if (!seen) continue;
            openings += 1;
            sides.add(seen.above ? "above" : "below");
            const where = `${cell.name} ${font}px line ${line} scroll ${at}`;
            expect(seen.overlaps, `${where}: the menu covers More`).toBe(false);
            expect(
              seen.height,
              `${where}: taller than its room`,
            ).toBeLessThanOrEqual(seen.room + 1);
            expect(
              seen.top,
              `${where}: above the screen`,
            ).toBeGreaterThanOrEqual(0);
            expect(
              seen.bottom,
              `${where}: below the screen`,
            ).toBeLessThanOrEqual(seen.inside);
            expect(seen.onMore, `${where}: the top of More hits a row`).toBe(
              true,
            );
            if (cell.touch) await page.touchscreen.tap(seen.x, seen.y);
            else await page.mouse.click(seen.x, seen.y);
            await expect(panel).toBeHidden();
          }
        }
        test.info().annotations.push({
          type: "openings",
          description: `${openings} ${[...sides].join("+")}`,
        });
        expect(openings).toBeGreaterThanOrEqual(
          Math.ceil(
            MENU_MIN_OPENINGS / (MENU_CELLS.length * MENU_FONTS.length),
          ),
        );
      });
    }
  });
}

test.describe("a window resize that folds the focused verb hands its focus to More", () => {
  const WIDE_WITH_FEWER_VERBS = { width: 1180, height: 820 };
  const NARROW_WITH_MORE_VERBS = { width: 768, height: 820 };
  test.use({ hasTouch: true, viewport: WIDE_WITH_FEWER_VERBS });

  test("focus stays inside the bar on a button", async ({ page }) => {
    await page.addInitScript(() => {
      localStorage.setItem("sharecut.coachTipSeen.selectionHandles", "1");
    });
    await openScriptWithBar(page, projectPath);
    await setRootFontSize(page, 32);
    await selectWord(page, await wordKeyOnLine(page, 0), true);
    await page.setViewportSize(NARROW_WITH_MORE_VERBS);
    await settledProbe(page);
    const bar = page.locator(SCRIPT_BAR);
    const name = "Comment";
    const verb = bar.getByRole("button", { name, exact: true });
    await verb.focus();
    await page.setViewportSize(WIDE_WITH_FEWER_VERBS);
    await expect(verb).toHaveCount(0);
    const now = await page.evaluate((selector) => {
      const active = document.activeElement;
      return {
        inBar: document.querySelector(selector)?.contains(active) === true,
        isButton: active instanceof HTMLButtonElement,
      };
    }, SCRIPT_BAR);
    expect(now, `focus after folding ${name}`).toEqual({
      inBar: true,
      isButton: true,
    });
  });
});
