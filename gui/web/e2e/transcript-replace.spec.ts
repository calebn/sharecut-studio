import { expect, test } from "@playwright/test";
import { LONG_PRESS_MS } from "../src/hooks/gestureConstants";
import { deferred } from "../src/test/deferred";
import { expectPageAxeClean } from "./axe";
import { postDocumentCommand } from "./documentCommand";
import { e2eProjectPath } from "./env";
import { newFinger } from "./finger";
import { withShareableProject } from "./shareableProject";
import { goToStage, openProject, phone } from "./stageNav";
import { setTheme, withAppearance } from "./theme";
import {
  openScript,
  SCRIPT_WORD,
  withDocumentCommandTypes,
} from "./transcriptEdit";

test.describe("phone Script Find", () => {
  test.use({
    viewport: { width: 390, height: 844 },
    isMobile: true,
    hasTouch: true,
  });

  test("a saved Replace leaves the selected word's dock reachable", async ({
    page,
    context,
    browserName,
  }) => {
    await withShareableProject(async (projectPath) => {
      await openProject(page, projectPath);
      await phone.showText(page);
      const script = await openScript(page);
      const selected = script
        .locator(SCRIPT_WORD)
        .filter({ hasText: /^the$/ })
        .first();
      await expect(selected).toBeVisible();
      const word = await selected.boundingBox();
      if (!word) throw new Error("The word to select must be on screen");
      const finger = await newFinger(context, page, browserName);
      await page.clock.install();
      await finger.down({
        x: word.x + word.width / 2,
        y: word.y + word.height / 2,
      });
      await page.clock.runFor(LONG_PRESS_MS + 150);
      await finger.up();
      await expect(selected).toHaveAttribute("data-selected");

      const dock = page.getByRole("group", { name: "Edit actions" });
      const grip = dock.getByRole("button", { name: "Inspect" });
      await expect(grip).toBeVisible();
      await page.getByRole("button", { name: "Find in transcript" }).tap();
      const find = page.getByRole("search", { name: "Find in transcript" });
      await find
        .getByRole("searchbox", { name: "Find", exact: true })
        .fill("delighted");
      await find.getByRole("button", { name: "Show replace" }).tap();
      await find.getByRole("textbox", { name: "Replace with" }).fill("Glad");
      await find.getByRole("button", { name: "Replace", exact: true }).tap();
      const replaced = script
        .locator(SCRIPT_WORD)
        .filter({ hasText: /^Glad$/ });
      await expect(replaced).toHaveCount(1);

      const toast = page.locator(".ui-toast-region--app .ui-toast");
      await expect(toast).toHaveCount(1);
      await expect(toast).toContainText("Replaced 1");
      await expect(grip).toBeVisible();
      await expect
        .poll(async () => {
          const [card, bar, inspect] = await Promise.all([
            toast.boundingBox(),
            dock.boundingBox(),
            grip.boundingBox(),
          ]);
          return card && bar && inspect
            ? Math.min(bar.y, inspect.y) - (card.y + card.height)
            : -Infinity;
        })
        .toBeGreaterThan(0);

      await dock.getByRole("button", { name: "Fix text", exact: true }).tap();
      await expect(
        script.getByRole("textbox", { name: "Fix text" }),
      ).toBeFocused();
      await script.getByRole("button", { name: "Cancel fix" }).tap();
      await toast.getByRole("button", { name: "Undo", exact: true }).tap();
      await expect(replaced).toHaveCount(0);
    });
  });
});

test("Mod+F opens Script Find and leaves a focused Fix text field alone", async ({
  page,
}) => {
  await withShareableProject(async (projectPath) => {
    await openProject(page, projectPath);
    const script = await openScript(page);
    const word = script.locator(SCRIPT_WORD).first();
    const findButton = page.getByRole("button", { name: "Find in transcript" });
    const find = page.getByRole("searchbox", { name: "Find", exact: true });
    await word.click();
    await expect(word).toBeFocused();
    await page.keyboard.press("ControlOrMeta+f");
    await expect(find).toBeFocused();
    await page.keyboard.press("Escape");
    await expect(find).toHaveCount(0);
    await expect(findButton).toBeFocused();

    await word.click();
    await page.keyboard.press("F2");
    const fix = script.getByRole("textbox", { name: "Fix text" });
    await expect(fix).toBeFocused();
    const text = await fix.inputValue();
    await page.keyboard.press("ControlOrMeta+f");
    await expect(fix).toBeFocused();
    await expect(fix).toHaveValue(text);
    await expect(find).toHaveCount(0);
    await page.keyboard.press("Escape");

    await goToStage(page, "review");
    await page.keyboard.press("ControlOrMeta+f");
    await expect(find).toBeFocused();
    await expect(script).toBeVisible();
  });
});

test("replace all is one command and one Undo restores every instance", async ({
  page,
}) => {
  await openProject(page, e2eProjectPath);
  const list = await openScript(page);
  const words = (text: RegExp) =>
    list.locator(SCRIPT_WORD).filter({ hasText: text });
  await expect(words(/^delighted$/i).first()).toBeVisible();
  const originalCount = await words(/^delighted$/i).count();
  expect(originalCount).toBeGreaterThan(1);
  await page.getByRole("button", { name: "Find in transcript" }).click();
  const bar = page.getByRole("search", { name: "Find in transcript" });
  await bar
    .getByRole("searchbox", { name: "Find", exact: true })
    .fill("delighted");
  await bar.getByRole("button", { name: "Show replace" }).click();
  await bar
    .getByRole("textbox", { name: "Replace with" })
    .fill("Testreplacement");
  await expectPageAxeClean(page, ".sys-script");
  await withDocumentCommandTypes(page, async (types) => {
    await bar.getByRole("button", { name: "Replace all" }).click();
    await expect(words(/^delighted$/i)).toHaveCount(0);
    await expect(words(/^Testreplacement$/)).toHaveCount(originalCount);
    expect(
      types.filter((type) => type === "ReplaceTranscriptMatches"),
    ).toHaveLength(1);
    await page.keyboard.press("ControlOrMeta+Z");
    await expect(words(/^delighted$/i)).toHaveCount(originalCount);
    await expect(words(/^Testreplacement$/)).toHaveCount(0);
    expect(types.filter((type) => type === "UndoHistory")).toHaveLength(1);
  });
});

for (const {
  cell: { width, height },
  theme,
  reducedMotion,
} of withAppearance([
  { width: 1280, height: 800 },
  { width: 1280, height: 800 },
])) {
  test(`Replace all leaves deliberately moved keyboard focus alone (${theme})`, async ({
    page,
  }, testInfo) => {
    await page.setViewportSize({ width, height });
    await page.emulateMedia({
      reducedMotion: reducedMotion ? "reduce" : "no-preference",
    });
    await openProject(page, e2eProjectPath);
    await setTheme(page, theme);
    const script = await openScript(page);
    const words = (text: RegExp) =>
      script.locator(SCRIPT_WORD).filter({ hasText: text });
    await expect(words(/^delighted$/i).first()).toBeVisible();
    const count = await words(/^delighted$/i).count();
    expect(count).toBeGreaterThan(1);
    await page.getByRole("button", { name: "Find in transcript" }).click();
    const bar = page.getByRole("search", { name: "Find in transcript" });
    const find = bar.getByRole("searchbox", { name: "Find", exact: true });
    await find.fill("delighted");
    await bar.getByRole("button", { name: "Show replace" }).click();
    await bar.getByRole("textbox", { name: "Replace with" }).fill("Focusproof");
    const release = deferred();
    const submitted = deferred();
    await page.route(
      (url) => url.pathname === "/api/document/command",
      async (route) => {
        const request = route.request();
        if (
          request.method() === "POST" &&
          request.postDataJSON()?.type === "ReplaceTranscriptMatches"
        ) {
          submitted.resolve(undefined);
          await release.promise;
        }
        await route.continue();
      },
    );

    try {
      await withDocumentCommandTypes(page, async (types) => {
        await bar
          .getByRole("button", { name: "Replace all", exact: true })
          .click();
        await submitted.promise;
        const play = page.getByRole("button", { name: "Play", exact: true });
        for (let i = 0; i < 80; i++) {
          if (await play.evaluate((el) => el === document.activeElement)) break;
          await page.keyboard.press("Tab");
        }
        await expect(play).toBeFocused();
        await expect(find).toHaveAttribute("readonly", "");
        await page.screenshot({
          path: testInfo.outputPath("focus-before.png"),
        });
        release.resolve(undefined);
        await expect(words(/^Focusproof$/)).toHaveCount(count);
        await expect(find).not.toHaveAttribute("readonly", "");
        await expect(play).toBeFocused();
        await page.screenshot({ path: testInfo.outputPath("focus-after.png") });
        expect(
          types.filter((type) => type === "ReplaceTranscriptMatches"),
        ).toHaveLength(1);
        await page.keyboard.press("ControlOrMeta+Z");
        await expect(words(/^delighted$/i)).toHaveCount(count);
        await expect(words(/^Focusproof$/)).toHaveCount(0);
        expect(types.filter((type) => type === "UndoHistory")).toHaveLength(1);
      });
    } finally {
      release.resolve(undefined);
    }
  });
}

test("a remote cut clears the deleted current Find match", async ({ page }) => {
  await withShareableProject(async (projectPath) => {
    await openProject(page, projectPath);
    const body = await openScript(page);
    const peer = await page.context().newPage();
    try {
      await openProject(peer, projectPath);
      await page.getByRole("button", { name: "Find in transcript" }).click();
      const bar = page.getByRole("search", { name: "Find in transcript" });
      await bar
        .getByRole("searchbox", { name: "Find", exact: true })
        .fill("delighted");
      await expect(bar).toContainText("1 of 2");
      const current = body.locator('[data-found="current"]');
      await expect(current).toHaveText(/^delighted$/i);

      await peer.request.post("/api/transcript/refine/waive", {
        data: { path: projectPath, reason: "e2e Script Find" },
      });
      await postDocumentCommand(
        peer,
        "e2e-script-find-remote-cut",
        "CutRange",
        { mode: "ripple", start: 2.9, end: 3.65 },
        projectPath,
      );
      await expect(bar).toContainText("1 match");
      await expect(current).toHaveCount(0);
      await bar.getByRole("button", { name: "Next match" }).click();
      await expect(bar).toContainText("1 of 1");
      await expect(current).toHaveText(/^delighted$/i);
      await bar.getByRole("button", { name: "Show replace" }).click();
      await bar.getByRole("textbox", { name: "Replace with" }).fill("Glad");
      await bar.getByRole("button", { name: "Replace", exact: true }).click();
      await expect(
        body.locator(SCRIPT_WORD).filter({ hasText: /^Glad$/ }),
      ).toHaveCount(1);
    } finally {
      await peer.close();
    }
  });
});

for (const {
  cell: { width, height },
  theme,
  reducedMotion,
} of withAppearance([
  { width: 1280, height: 800 },
  { width: 1280, height: 800 },
  { width: 1024, height: 768 },
])) {
  test(`a focused current Find match keeps the keyboard ring (${theme}, ${width}px)`, async ({
    page,
  }, testInfo) => {
    await page.setViewportSize({ width, height });
    await page.emulateMedia({
      reducedMotion: reducedMotion ? "reduce" : "no-preference",
    });
    await withShareableProject(async (projectPath) => {
      await openProject(page, projectPath);
      const script = await openScript(page);
      await setTheme(page, theme);
      await expect(script.locator(SCRIPT_WORD).first()).toHaveText("my");
      await page.getByRole("button", { name: "Find in transcript" }).click();
      const field = page.getByRole("searchbox", { name: "Find", exact: true });
      await field.fill("my");
      const current = script.locator('[data-found="current"]');
      await expect(current).toHaveCount(1);
      const focusRing = await current.evaluate((word) => {
        const probe = document.createElement("span");
        probe.style.outline =
          "var(--focus-ring-width) solid var(--color-accent)";
        probe.style.outlineOffset = "var(--focus-ring-offset)";
        word.append(probe);
        const style = getComputedStyle(probe);
        const ring = { outline: style.outline, offset: style.outlineOffset };
        probe.remove();
        return ring;
      });
      const readStyle = () =>
        current.evaluate((word) => {
          const style = getComputedStyle(word);
          const { width, height } = word.getBoundingClientRect();
          return {
            outline: style.outline,
            offset: style.outlineOffset,
            background: style.backgroundColor,
            width,
            height,
            focusVisible: word.matches(":focus-visible"),
          };
        });

      const before = await readStyle();
      await page.screenshot({ path: testInfo.outputPath("search-match.png") });
      for (let i = 0; i < 50; i++) {
        await page.keyboard.press("Tab");
        if (await current.evaluate((word) => word === document.activeElement))
          break;
      }
      await expect(current).toBeFocused();
      const focused = await readStyle();
      await page.screenshot({
        path: testInfo.outputPath("keyboard-focus.png"),
      });
      expect(focused).toEqual({
        ...before,
        ...focusRing,
        focusVisible: true,
      });
      expect(focused.outline).not.toBe(before.outline);

      await page.keyboard.press("Tab");
      await expect(current).not.toBeFocused();
      await expect(current).toHaveAttribute("data-found", "current");
      expect(await readStyle()).toEqual(before);
    });
  });
}

test("Find bar keeps Close find paired on two rows at 200% text on desktop", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  await withShareableProject(async (projectPath) => {
    await openProject(page, projectPath);
    await openScript(page);
    await page.evaluate(() => {
      document.documentElement.style.fontSize = "32px";
    });
    await page.getByRole("button", { name: "Find in transcript" }).click();
    const bar = page.getByRole("search", { name: "Find in transcript" });
    await bar.getByRole("searchbox", { name: "Find", exact: true }).fill("a");
    await expect(bar.getByRole("button", { name: /^Cut all / })).toBeVisible();
    const rowBoxes = await page.evaluate(() => {
      const row = document.querySelector(".sys-edit-find-row");
      const kids = row ? [...row.children] : [];
      const rowTops: number[] = [];
      for (const kid of kids) {
        const top = Math.round(kid.getBoundingClientRect().top);
        if (!rowTops.some((seen) => Math.abs(seen - top) < 16)) {
          rowTops.push(top);
        }
      }
      const cut = document
        .querySelector(".sys-edit-find-row button[aria-keyshortcuts]")
        ?.getBoundingClientRect();
      const close = document
        .querySelector('.sys-edit-find-row button[aria-label="Close find"]')
        ?.getBoundingClientRect();
      return {
        rowCount: rowTops.length,
        cutTop: cut ? Math.round(cut.top) : null,
        closeTop: close ? Math.round(close.top) : null,
      };
    });
    expect(rowBoxes.rowCount).toBeLessThanOrEqual(2);
    expect(rowBoxes.cutTop).not.toBeNull();
    expect(rowBoxes.closeTop).toBe(rowBoxes.cutTop);
    await expectPageAxeClean(page, ".sys-script");
  });
});

test("floating ActionBar with Show selection stays clear of FindBar Replace row at 200% text", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  await withShareableProject(async (projectPath) => {
    await openProject(page, projectPath);
    await openScript(page);
    await page.evaluate(() => {
      document.documentElement.style.fontSize = "32px";
    });
    await page.getByRole("button", { name: "Find in transcript" }).click();
    const find = page.getByRole("search", { name: "Find in transcript" });
    await find.getByRole("searchbox", { name: "Find", exact: true }).fill("a");
    await find.getByRole("button", { name: "Show replace" }).click();
    await expect(
      find.getByRole("textbox", { name: "Replace with" }),
    ).toBeVisible();

    await find.getByRole("button", { name: /^Select all / }).click();
    const bar = page.getByRole("group", { name: "Selection actions" });
    await expect(bar).toBeVisible();

    // Zoom and pan the timeline so the selected range leaves the viewport and Show selection appears.
    const zoomIn = page.getByRole("button", { name: "Zoom in" });
    for (let i = 0; i < 6; i++) await zoomIn.click();
    await page.evaluate(() => {
      const scroll = document.querySelector<HTMLElement>(".timeline-scroll");
      if (scroll) scroll.scrollLeft = scroll.scrollWidth;
    });
    await expect(
      bar.getByRole("button", { name: "Show selection" }),
    ).toBeVisible();

    // "Show selection" widens the bar for a moment before the placer caps its
    // width and moves it clear: judge where it comes to rest.
    const overlap = () =>
      page.evaluate(() => {
        const findEl = document.querySelector(".sys-edit-find");
        const toolbar = [...document.querySelectorAll('[role="group"]')].find(
          (el) => el.getAttribute("aria-label") === "Selection actions",
        );
        if (!toolbar || !findEl) return null;
        const a = toolbar.getBoundingClientRect();
        const b = findEl.getBoundingClientRect();
        return (
          a.left < b.right &&
          a.right > b.left &&
          a.top < b.bottom &&
          a.bottom > b.top
        );
      });
    await expect.poll(overlap).toBe(false);
    await expectPageAxeClean(page, ".edit-workspace");
  });
});
