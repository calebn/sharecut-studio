import AxeBuilder from "@axe-core/playwright";
import { expect, type Locator, type Page, test } from "@playwright/test";
import { postDocumentCommand } from "./documentCommand";
import { e2eProjectPath } from "./env";
import { expectNoNativeTips } from "./nativeTips";
import { openPhoneTimeline, rememberInspectorDetent } from "./phoneTimeline";
import {
  goToStage,
  inspectSelection,
  openProject,
  openProjectMenu,
  type Panel,
  projectMenuButton,
  saveStatus,
  openPanel as stageOpenPanel,
} from "./stageNav";
import { setTheme, withAppearance } from "./theme";

const VIEWPORTS = [
  { name: "desktop", width: 1440, height: 900 },
  { name: "tablet", width: 820, height: 1024 },
  { name: "phone", width: 360, height: 800 },
] as const;

type PanelName = "History" | "Queue" | "Pipeline";

async function expectEditorAxeClean(
  page: Page,
  selector: string,
): Promise<void> {
  const result = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa"])
    .include(selector)
    .analyze();
  expect(result.violations, JSON.stringify(result.violations, null, 2)).toEqual(
    [],
  );
}

async function openPanel(page: Page, name: PanelName): Promise<void> {
  await stageOpenPanel(page, name.toLowerCase() as Panel);
}

async function expectTextFits(locator: Locator): Promise<void> {
  await expect(async () => {
    const widths = await locator.evaluate((element) => ({
      client: element.clientWidth,
      scroll: element.scrollWidth,
      overflow: [...element.querySelectorAll("*")]
        .filter(
          (child) =>
            child.getBoundingClientRect().right >
            element.getBoundingClientRect().right + 1,
        )
        .map((child) => ({
          tag: child.tagName,
          class: child.className,
          width: child.getBoundingClientRect().width,
          text: child.textContent?.slice(0, 80),
        }))
        .slice(0, 12),
    }));
    expect(widths.scroll, JSON.stringify(widths)).toBeLessThanOrEqual(
      widths.client + 1,
    );
  }).toPass({ timeout: 5000 });
}

const panelThemes = withAppearance(VIEWPORTS);
const chapterThemes = withAppearance(VIEWPORTS, 1);

for (const [index, viewport] of VIEWPORTS.entries()) {
  const panelTheme = panelThemes[index]!.theme;
  const chapterTheme = chapterThemes[index]!.theme;
  test.describe(`Editor reading areas at ${viewport.name} size`, () => {
    test.use({ viewport });

    test(`keeps all editor panels reachable and named in ${panelTheme}`, async ({
      page,
    }) => {
      // History opens from a right-click on Undo, which stays disabled until the
      // project has a step to undo; the comment is that step.
      await postDocumentCommand(
        page,
        `e2e-panels-comment-${viewport.name}`,
        "AddComment",
        {
          body: `Panels reachable ${viewport.name}`,
          author: "Panels",
          timeline_start: 1,
          timeline_end: null,
          track_ids: [],
          action_texts: [],
        },
      );
      await openProject(page, e2eProjectPath);
      await expect(
        page
          .locator(".sys-header-history")
          .getByRole("button", { name: /^Undo/ }),
      ).toBeEnabled();
      await setTheme(page, panelTheme);
      await expect(
        page.locator(`.stage-frame--${viewport.name}`),
      ).toBeVisible();
      for (const [name, selector] of [
        ["History", ".history-panel"],
        ["Queue", ".rv-stage"],
        ["Pipeline", ".sys-prepare"],
      ] as const) {
        await openPanel(page, name);
        await expect(page.locator(selector)).toBeVisible();
        await expectEditorAxeClean(page, selector);
        await expectNoNativeTips(page);
        if (name === "History") {
          // History is a sheet over the stage: close it to reach the next panel.
          await page.keyboard.press("Escape");
          await expect(
            page.getByRole("dialog", { name: "History" }),
          ).toBeHidden();
        }
      }
      await expect(
        page.getByRole("heading", { name: "Sources", exact: true }),
      ).toBeVisible();
    });

    test("wraps long comments without moving reply or resolve controls sideways", async ({
      page,
    }) => {
      const body = `https://example.com/${viewport.name}/${"longpath".repeat(30)}`;
      await postDocumentCommand(
        page,
        `e2e-long-comment-${viewport.name}`,
        "AddComment",
        {
          body,
          author: "LongCommentAuthor".repeat(6),
          timeline_start: 1,
          timeline_end: null,
          track_ids: [],
          action_texts: [],
        },
      );
      await openProject(page, e2eProjectPath);
      await openPanel(page, "Queue");
      if (viewport.name === "phone")
        await page.getByRole("button", { name: / of \d+$/ }).click();
      await page
        .locator('.sys-queue-row[data-kind="comment"]')
        .filter({ hasText: `https://example.com/${viewport.name}/` })
        .getByRole("button")
        .click();
      const card = page.locator("article.sys-decision");
      await expect(card.locator(".sys-comment-body").first()).toHaveText(body);
      await expectTextFits(card);
      await expectTextFits(card.locator(".sys-comment-main"));
      await expectTextFits(card.locator(".sys-comment-body").first());
      const resolve = card.getByRole("button", {
        name: "Resolve",
        exact: true,
      });
      await resolve.scrollIntoViewIfNeeded();
      const box = await resolve.boundingBox();
      expect(box).not.toBeNull();
      expect(box!.x).toBeGreaterThanOrEqual(0);
      expect(box!.x + box!.width).toBeLessThanOrEqual(viewport.width + 1);
      await expectEditorAxeClean(page, ".rv-stage");
    });

    test("keeps a maximum-length vocabulary entry and Remove action within the stage", async ({
      page,
    }) => {
      await openProject(page, e2eProjectPath);
      await openPanel(page, "Pipeline");
      const vocabulary = page.locator(".sys-vocab, .sys-chipinput").first();
      const term = `${viewport.name}-`.padEnd(100, "W");
      const input = page.getByLabel("Names and terms", { exact: true });
      await input.fill(term);
      await input.press("Enter");
      const remove = page.getByRole("button", {
        name: `Remove ${term}`,
        exact: true,
      });
      await expectTextFits(remove.locator(".."));
      await expectTextFits(vocabulary);
      await remove.scrollIntoViewIfNeeded();
      const box = await remove.boundingBox();
      expect(box).not.toBeNull();
      expect(box!.x).toBeGreaterThanOrEqual(0);
      expect(box!.x + box!.width).toBeLessThanOrEqual(viewport.width + 1);
      await remove.click();
      await expect(remove).toHaveCount(0);
    });

    test(`wraps a long chapter title in its named inspector in ${chapterTheme}`, async ({
      page,
    }) => {
      const title = `${viewport.name}-`.padEnd(100, "X");
      await postDocumentCommand(
        page,
        `e2e-long-chapter-${viewport.name}`,
        "AddChapter",
        { time: 22, title },
      );
      try {
        if (viewport.name !== "desktop") {
          await rememberInspectorDetent(page, "half");
        }
        await openProject(page, e2eProjectPath);
        await setTheme(page, chapterTheme);
        if (viewport.name === "phone") await openPhoneTimeline(page);
        await page
          .getByRole("button", { name: new RegExp(`^Chapter ${title},`) })
          .click();
        await inspectSelection(page);
        const inspector = page.getByRole("dialog").filter({
          has: page.getByRole("heading", { name: "Chapter", exact: true }),
        });
        await expect(
          inspector.getByRole("heading", { name: "Chapter", exact: true }),
        ).toBeVisible();
        await expect(
          inspector.getByRole("textbox", { name: "Title" }),
        ).toHaveValue(title);
        await expect(
          inspector.getByRole("spinbutton", { name: "Time" }),
        ).toHaveAttribute("aria-valuenow", "22");
        await expectTextFits(inspector);
        await expectEditorAxeClean(page, '[role="dialog"]');
      } finally {
        await postDocumentCommand(
          page,
          `e2e-remove-chapter-${viewport.name}`,
          "DeleteChapter",
          { time: 22, title },
        );
      }
    });
  });
}

const failedSaveInit = () => {
  // An unreadable offline queue is the Failed save state.
  indexedDB.open = () => {
    throw new Error("queue unreadable");
  };
};

async function headerScroll(header: Locator) {
  return header.evaluate((el) => ({
    scrollHeight: el.scrollHeight,
    clientHeight: el.clientHeight,
  }));
}

test("tablet unreadable save indicator names the failure and the Review queue Retry has a full touch target", async ({
  browser,
}) => {
  const context = await browser.newContext({
    viewport: { width: 834, height: 1194 },
    isMobile: true,
    hasTouch: true,
  });
  try {
    const page = await context.newPage();
    await page.addInitScript(failedSaveInit);
    await openProject(page, e2eProjectPath);
    const status = saveStatus(page);
    await expect(status).toBeVisible();
    await expect(status).toContainText("Save failed");
    const lightBox = await page
      .locator(".sys-app-header-host .sys-save-btn")
      .first()
      .boundingBox();
    expect(lightBox).not.toBeNull();
    const reach = await page.evaluate(({ x, y, width, height }) => {
      const hit = (px: number, py: number) =>
        document.elementFromPoint(px, py)?.closest(".sys-save-btn") !== null;
      const slackX = Math.max(0, (44 - width) / 2) - 1;
      const slackY = Math.max(0, (44 - height) / 2) - 1;
      const cx = x + width / 2;
      const cy = y + height / 2;
      return [
        hit(x - slackX, cy),
        hit(x + width + slackX, cy),
        hit(cx, y - slackY),
        hit(cx, y + height + slackY),
      ];
    }, lightBox!);
    expect(reach).toEqual([true, true, true, true]);
    const { scrollHeight, clientHeight } = await headerScroll(
      page.locator(".stage-frame-header"),
    );
    expect(scrollHeight, "failed header does not scroll").toBeLessThanOrEqual(
      clientHeight,
    );
    await goToStage(page, "review");
    const attention = page.getByRole("group", {
      name: /Saved edits could not be read/,
    });
    const retry = attention.getByRole("button", { name: "Retry", exact: true });
    const retryBox = await retry.boundingBox();
    expect(retryBox).not.toBeNull();
    expect(retryBox!.width).toBeGreaterThanOrEqual(44);
    expect(retryBox!.height).toBeGreaterThanOrEqual(44);
    for (const offset of [-20, 0, 20]) {
      expect(
        await retry.evaluate((element, offset) => {
          const box = element.getBoundingClientRect();
          const hit = document.elementFromPoint(
            box.x + box.width / 2,
            box.y + box.height / 2 + offset,
          );
          return hit === element || (hit !== null && element.contains(hit));
        }, offset),
        `tap ${offset}px from centre reaches Retry`,
      ).toBe(true);
    }
    const reads = await page.evaluateHandle(() => {
      const reads = { attempts: 0 };
      indexedDB.open = () => {
        reads.attempts++;
        throw new Error("queue remains unreadable");
      };
      return reads;
    });
    await retry.click();
    await expect
      .poll(() => reads.evaluate((reads) => reads.attempts))
      .toBeGreaterThan(0);
    await expect(attention).toContainText(
      "Could not read saved edits on this device.",
    );
    await expect(retry).toBeVisible();
    await reads.dispose();
  } finally {
    await context.close();
  }
});

for (const state of ["saved", "failed"] as const) {
  test(`desktop header does not scroll while the save indicator is ${state}`, async ({
    page,
  }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    if (state === "failed") {
      await page.addInitScript(failedSaveInit);
    }
    await openProject(page, e2eProjectPath);
    await expect(saveStatus(page)).toBeVisible();
    const { scrollHeight, clientHeight } = await headerScroll(
      page.locator(".stage-frame-header"),
    );
    expect(scrollHeight).toBeLessThanOrEqual(clientHeight);
  });
}

test("Project menu trigger closes on a second pointer click", async ({
  page,
}) => {
  await openProject(page, e2eProjectPath);
  await expect(page.getByRole("heading", { level: 1 })).toContainText(
    /aligned dialogue/i,
  );
  const menu = await openProjectMenu(page);
  await expect(menu).toBeVisible();
  const trigger = projectMenuButton(page);
  await trigger.click();
  await expect(menu).toHaveCount(0);
  await expect(trigger).toBeFocused();
  await trigger.click();
  await expect(menu).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(menu).toHaveCount(0);
  await expect(trigger).toBeFocused();
});
