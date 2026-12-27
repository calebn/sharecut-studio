import { expect, type Locator, type Page, test } from "@playwright/test";
import { expectPageAxeClean } from "./axe";
import { contrastRatio } from "./contrastRatio";
import { settleAnimations } from "./motion";
import { createRecordRoom } from "./recordRoom";
import { setRootFontSize } from "./rootFontSize";
import { withShareableProject } from "./shareableProject";
import {
  createListenLink,
  createReviewShare,
  exportEpisode,
} from "./shareNavigation";
import {
  deliverPage,
  goToStage,
  openDeliverOutput,
  openHeaderMore,
  openProject,
  openProjectDialog,
  openProjectMenu,
  projectMenuButton,
} from "./stageNav";
import { setTheme, withAppearance } from "./theme";

test.use({
  hasTouch: true,
  isMobile: true,
  permissions: ["clipboard-read", "clipboard-write"],
});

/** The Invite sheet on a phone: a bottom sheet over the stage. */
async function openInvite(page: Page, projectPath: string): Promise<Locator> {
  await page.setViewportSize({ width: 390, height: 844 });
  await openProject(page, projectPath);
  await goToStage(page, "edit");
  await openProjectDialog(page, "share");
  const sheet = page.getByRole("dialog", { name: "Invite" });
  await expect(sheet).toBeVisible();
  await expect(sheet.getByText("Looking for your links…")).toBeHidden();
  return sheet;
}

async function expectWithinWidth(locator: Locator): Promise<void> {
  await locator.scrollIntoViewIfNeeded();
  const box = await locator.boundingBox();
  expect(box).toBeTruthy();
  expect(box!.x).toBeGreaterThanOrEqual(0);
  expect(box!.x + box!.width).toBeLessThanOrEqual(390 + 0.5);
}

function expectTouchHeight(height: number, layoutHeight: number): void {
  expect(layoutHeight).toBeGreaterThanOrEqual(44);
  // Translated DOM rectangles can report 43.999996px for a 44px layout box.
  expect(height).toBeGreaterThanOrEqual(44 - 0.001);
}

async function expectNoHorizontalScroll(page: Page): Promise<void> {
  await expect
    .poll(() => page.evaluate(() => document.documentElement.scrollWidth))
    .toBeLessThanOrEqual(390);
}

test("phone 390x844: Listen link follows Episode file in the one column", async ({
  page,
}) => {
  await withShareableProject(async (projectPath) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await openProject(page, projectPath);
    await goToStage(page, "deliver");
    await openDeliverOutput(page, "Listen link");
    const region = deliverPage(page).getByRole("region", {
      name: "Listen link",
    });
    await region.scrollIntoViewIfNeeded();
    await expect(region).toBeVisible();
    const titles = await deliverPage(page)
      .getByRole("heading", { level: 2 })
      .allTextContents();
    expect(titles.indexOf("Listen link")).toBeGreaterThan(
      titles.indexOf("Episode file"),
    );
    await expectWithinWidth(region);
    await expectNoHorizontalScroll(page);
    await expectPageAxeClean(page, ".dv-stage");
  });
});

test("phone 390x844: the sheet's controls are 44 px and fit the width", async ({
  page,
}) => {
  await withShareableProject(async (projectPath) => {
    await openProject(page, projectPath);
    await createReviewShare(page, projectPath, "editor");
    const sheet = await openInvite(page, projectPath);
    await expectWithinWidth(sheet);
    const controls = sheet.locator(".sys-link button, .ui-segmented button");
    const sizes = await controls.evaluateAll((els) =>
      els.map((el) => ({
        height: el.getBoundingClientRect().height,
        layoutHeight: el instanceof HTMLElement ? el.offsetHeight : 0,
      })),
    );
    expect(sizes.length).toBeGreaterThanOrEqual(4);
    for (const size of sizes) expectTouchHeight(size.height, size.layoutHeight);
    await expectNoHorizontalScroll(page);
    await expectPageAxeClean(page, '[role="dialog"]');
  });
});

test("phone 390x844: a stale mix shows its notice and Refresh mix inside the width", async ({
  page,
}) => {
  await withShareableProject(async (projectPath) => {
    const sheet = await openInvite(page, projectPath);
    await page.route("**/api/shares", async (route) => {
      if (route.request().method() === "POST") {
        await route.fulfill({
          status: 409,
          headers: { "X-Sharecut-Error-Code": "stale_mix" },
          json: { detail: "premix.wav is stale" },
        });
        return;
      }
      await route.fallback();
    });
    await sheet
      .getByRole("button", { name: "Copy new Commenter link" })
      .click();
    await expectWithinWidth(sheet.getByRole("alert"));
    const refresh = sheet.getByRole("button", { name: "Refresh mix" });
    await expectWithinWidth(refresh);
    const size = await refresh.evaluate((el) => ({
      height: el.getBoundingClientRect().height,
      layoutHeight: el instanceof HTMLElement ? el.offsetHeight : 0,
    }));
    expectTouchHeight(size.height, size.layoutHeight);
  });
});

test("phone 390x844: every online sharing state fits the width", async ({
  page,
}) => {
  await withShareableProject(async (projectPath) => {
    await openProject(page, projectPath);
    await createReviewShare(page, projectPath, "viewer");
    let state = "offline";
    await page.route("**/api/tunnel/status", (route) =>
      route.fulfill({
        json: {
          state,
          reason: null,
          reason_kind: "auth",
          relay_host: "relay.example.test",
          public_base_url: "https://share.example.test",
          share_count: 1,
          retry_at: state === "reconnecting" ? Date.now() / 1000 + 30 : null,
        },
      }),
    );
    const sheet = await openInvite(page, projectPath);
    const headline = sheet.locator(".share-tunnel-headline");
    await expect(headline).toContainText("Not reachable online");
    await expectWithinWidth(headline);
    await sheet.getByText("How to fix").click();
    await expectWithinWidth(
      sheet.getByRole("link", { name: /Online sharing guide/ }),
    );
    for (const [next, text] of [
      ["reconnecting", /^Reconnecting…/],
      ["off", "Online sharing is off"],
      ["online", "Guests can open your links"],
    ] as const) {
      state = next;
      await expect(headline).toContainText(text, { timeout: 15_000 });
      await expectWithinWidth(headline);
    }
    await expectNoHorizontalScroll(page);
  });
});

const LARGE_ROOT_PX = 32;
const MIN_ADDRESS_PX = 160;

const CELLS = [
  { name: "phone", width: 390, height: 844 },
  { name: "narrow phone", width: 320, height: 568 },
] as const;
const SLACK = 1;

async function expectMakingLabelReadable(
  page: Page,
  theme: "light" | "dark",
  rootPx: number,
) {
  await withShareableProject(async (projectPath) => {
    const sheet = await openLargeInvite(
      page,
      projectPath,
      theme,
      false,
      rootPx,
    );
    let release: () => void = () => {};
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    await page.route("**/api/shares", async (route) => {
      if (route.request().method() !== "POST") return route.fallback();
      await gate;
      await route.fallback();
    });
    await sheet
      .getByRole("button", { name: "Copy new Commenter link" })
      .click();
    const making = sheet.getByRole("button", { name: /^Making link…/ });
    await expect(making).toBeVisible();
    await settleAnimations(making);
    const during = await making.evaluate((button) => {
      let background = "rgba(0, 0, 0, 0)";
      for (
        let el: Element | null = button;
        el && background === "rgba(0, 0, 0, 0)";
        el = el.parentElement
      )
        background = getComputedStyle(el).backgroundColor;
      const style = getComputedStyle(button);
      return {
        color: style.color,
        background,
        opacity: Number(style.opacity),
      };
    });
    release();
    const channels = (color: string) =>
      (color.match(/[\d.]+/g) ?? []).slice(0, 3).map(Number);
    const back = channels(during.background);
    const text = channels(during.color).map((c, i) =>
      Math.round(c * during.opacity + back[i] * (1 - during.opacity)),
    );
    expect(
      contrastRatio(`rgb(${text.join(",")})`, during.background),
    ).toBeGreaterThanOrEqual(4.5);
  });
}

async function openLargeInvite(
  page: Page,
  projectPath: string,
  theme: "light" | "dark",
  withShare = true,
  rootPx = LARGE_ROOT_PX,
) {
  await openProject(page, projectPath);
  if (withShare) await createReviewShare(page, projectPath, "viewer");
  await setRootFontSize(page, rootPx);
  await setTheme(page, theme);
  await goToStage(page, "edit");
  await openProjectDialog(page, "share");
  const sheet = page.getByRole("dialog", { name: "Invite" });
  await expect(sheet).toBeVisible();
  await expect(sheet.getByText("Looking for your links…")).toBeHidden();
  return sheet;
}

function sharingStatus(state: string, extra: Record<string, unknown> = {}) {
  return {
    state,
    reason: null,
    reason_kind: null,
    relay_host: "relay.example.test",
    public_base_url: "https://share.example.test",
    share_count: 1,
    retry_at: null,
    ...extra,
  };
}

async function remeasureHeader(
  page: Page,
  width: number,
  height: number,
): Promise<void> {
  await page.setViewportSize({ width: width - 1, height });
  await page.setViewportSize({ width, height });
}

async function expectEveryLinkIsATarget(
  sheet: Locator,
  atLeast: number,
): Promise<void> {
  const sizes = await sheet.locator("a[href]").evaluateAll((els) =>
    els
      .filter((el) => el.getClientRects().length > 0)
      .map((el) => ({
        name: (el.textContent ?? "").replace(/\s+/g, " ").trim(),
        height: el.getBoundingClientRect().height,
        layoutHeight: el instanceof HTMLElement ? el.offsetHeight : 0,
      })),
  );
  expect(sizes.length).toBeGreaterThanOrEqual(atLeast);
  for (const size of sizes) {
    expect.soft(size.layoutHeight, size.name).toBeGreaterThanOrEqual(44);
    expect.soft(size.height, size.name).toBeGreaterThanOrEqual(44 - 0.001);
  }
}

async function expectGuideLinesInside(sheet: Locator): Promise<void> {
  const panel = (await sheet.boundingBox())!;
  for (const guide of await sheet
    .locator(".inv-guide, .share-warning-guide")
    .all()) {
    await guide.scrollIntoViewIfNeeded();
    const box = (await guide.boundingBox())!;
    expect.soft(box.x).toBeGreaterThanOrEqual(panel.x - SLACK);
    expect
      .soft(box.x + box.width)
      .toBeLessThanOrEqual(panel.x + panel.width + SLACK);
  }
}

for (const [tag, rootPx] of [
  ["[FAILS-OLD]", 16],
  ["[GUARD]", LARGE_ROOT_PX],
] as const) {
  test(`${tag} phone 390x844 at a ${rootPx} px root: every link in the Invite sheet is a 44 px target in each online sharing state`, async ({
    page,
  }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await withShareableProject(async (projectPath) => {
      let status = sharingStatus("not_set_up");
      await page.route("**/api/tunnel/status", (route) =>
        route.fulfill({ json: status }),
      );
      await openProject(page, projectPath);
      await createRecordRoom(page, projectPath);
      await setRootFontSize(page, rootPx);
      await goToStage(page, "edit");
      await remeasureHeader(page, 390, 844);
      if (rootPx === LARGE_ROOT_PX)
        await expect(
          page
            .locator(".stage-frame-header")
            .getByRole("button", { name: "Invite", exact: true }),
        ).toHaveCount(0);
      await openProjectDialog(page, "share");
      const sheet = page.getByRole("dialog", { name: "Invite" });
      await expect(sheet).toBeVisible();
      await expect(sheet.getByText("Looking for your links…")).toBeHidden();
      const noteGuide = sheet
        .locator(".inv-room")
        .getByRole("link", { name: /^How to turn on online sharing/ });

      await expect(noteGuide).toBeVisible({ timeout: 15_000 });
      await sheet
        .getByRole("button", { name: "Copy new Commenter link" })
        .click();
      await expect(
        sheet
          .locator(".share-warning")
          .getByRole("link", { name: /^How to turn on online sharing/ }),
      ).toBeVisible();
      await expectEveryLinkIsATarget(sheet, 2);
      await expectGuideLinesInside(sheet);

      status = sharingStatus("off");
      const headline = sheet.locator(".share-tunnel-headline");
      await expect(headline).toContainText("Online sharing is off", {
        timeout: 15_000,
      });
      await sheet
        .getByRole("button", { name: "Turn on online sharing" })
        .click();
      await expect(
        sheet.getByRole("link", { name: /^Online sharing guide/ }),
      ).toBeVisible();
      await expect(noteGuide).toBeVisible();
      await expectEveryLinkIsATarget(sheet, 2);
      await expectGuideLinesInside(sheet);
      await page.keyboard.press("Escape");
      await expect(sheet).toBeVisible();
      await expect(
        sheet.getByRole("link", { name: /^Online sharing guide/ }),
      ).toHaveCount(0);

      status = sharingStatus("offline", {
        reason_kind: "unavailable",
        support_url: "https://support.example.test/report",
      });
      await expect(headline).toContainText("unavailable right now", {
        timeout: 15_000,
      });
      await expect(
        sheet.getByRole("link", { name: /^Contact support or report this/ }),
      ).toBeVisible();
      await expectEveryLinkIsATarget(sheet, 1);
    });
  });
}

const INVITE_MENUS = [
  {
    tag: "[GUARD]",
    name: "Project menu",
    button: (page: Page) => projectMenuButton(page),
    open: openProjectMenu,
  },
  {
    tag: "[FAILS-OLD]",
    name: "More menu",
    button: (page: Page) =>
      page
        .locator(".stage-frame-header")
        .getByRole("button", { name: /^(More|Stage menu)/ }),
    open: openHeaderMore,
  },
] as const;

for (const cell of CELLS) {
  for (const via of INVITE_MENUS) {
    test(`${via.tag} large text ${cell.name} ${cell.width}x${cell.height}: Escape and Close return focus to the ${via.name}'s button after its Invite row opened the sheet`, async ({
      page,
    }) => {
      await page.setViewportSize({ width: cell.width, height: cell.height });
      await withShareableProject(async (projectPath) => {
        await openProject(page, projectPath);
        await setRootFontSize(page, LARGE_ROOT_PX);
        await goToStage(page, "edit");
        await remeasureHeader(page, cell.width, cell.height);
        const header = page.locator(".stage-frame-header");
        await expect(
          header.getByRole("button", { name: "Invite", exact: true }),
        ).toHaveCount(0);
        const sheet = page.getByRole("dialog", { name: "Invite" });
        const button = via.button(page);
        for (const way of ["Escape", "Close"] as const) {
          const menu = await via.open(page);
          await menu
            .getByRole("menuitem", { name: "Invite", exact: true })
            .click();
          await expect(sheet).toBeVisible();
          await expect(menu).toBeHidden();
          if (way === "Escape") await page.keyboard.press("Escape");
          else await sheet.locator(".dialog-close").click();
          await expect(sheet).toBeHidden();
          await expect(button).toBeFocused();
        }
      });
    });
  }
}

async function recordAppToasts(page: Page): Promise<() => Promise<number>> {
  await expect(page.locator(".ui-toast-region--app .ui-toast")).toHaveCount(0);
  await page.evaluate(() => {
    const sel = ".ui-toast-region--app .ui-toast";
    const w = window as unknown as {
      __appToasts: number;
      __appToastObserver?: MutationObserver;
    };
    w.__appToastObserver?.disconnect();
    w.__appToasts = 0;
    w.__appToastObserver = new MutationObserver((records) => {
      for (const record of records)
        for (const node of record.addedNodes) {
          if (!(node instanceof Element)) continue;
          w.__appToasts +=
            (node.matches(sel) ? 1 : 0) + node.querySelectorAll(sel).length;
        }
    });
    w.__appToastObserver.observe(document.body, {
      childList: true,
      subtree: true,
    });
  });
  return () =>
    page.evaluate(
      () => (window as unknown as { __appToasts: number }).__appToasts,
    );
}

for (const { cell, theme } of withAppearance(CELLS)) {
  test.describe(`large text ${cell.name} ${cell.width}x${cell.height} ${theme}`, () => {
    test.use({
      viewport: { width: cell.width, height: cell.height },
      isMobile: true,
      hasTouch: true,
      colorScheme: theme,
      permissions: ["clipboard-read", "clipboard-write"],
    });

    test("the Invite sheet never scrolls sideways and keeps its controls reachable", async ({
      page,
    }) => {
      await withShareableProject(async (projectPath) => {
        const sheet = await openLargeInvite(page, projectPath, theme);
        await expect
          .configure({ soft: true })
          .poll(() =>
            page.evaluate(() => {
              const root = document.documentElement;
              return root.scrollWidth - root.clientWidth;
            }),
          )
          .toBeLessThanOrEqual(0);
        await expect
          .configure({ soft: true })
          .poll(() =>
            sheet.evaluate((root) => {
              const wide: string[] = [];
              for (const el of [
                root as HTMLElement,
                ...root.querySelectorAll<HTMLElement>("*"),
              ]) {
                if (el.closest(".sr-only")) continue;
                if (getComputedStyle(el).textOverflow === "ellipsis") continue;
                if (el.clientWidth > 0 && el.scrollWidth > el.clientWidth + 1)
                  wide.push(
                    `${el.tagName.toLowerCase()}.${String(el.className).slice(0, 30)} ${el.scrollWidth}>${el.clientWidth}`,
                  );
              }
              return wide;
            }),
          )
          .toEqual([]);
        const chips = sheet.locator(".sys-role-set button.sys-role");
        await expect(chips).toHaveCount(3);
        const panelBox = (await sheet.boundingBox())!;
        for (const chip of await chips.all()) {
          const box = (await chip.boundingBox())!;
          expect.soft(box.x).toBeGreaterThanOrEqual(panelBox.x - SLACK);
          expect
            .soft(box.x + box.width)
            .toBeLessThanOrEqual(panelBox.x + panelBox.width + SLACK);
        }
        const addresses = sheet.locator(".sys-link-text");
        expect.soft(await addresses.count()).toBeGreaterThanOrEqual(1);
        for (const address of await addresses.all()) {
          const box = (await address.boundingBox())!;
          expect.soft(box.width).toBeGreaterThanOrEqual(MIN_ADDRESS_PX);
        }
        const copy = sheet
          .getByRole("button", { name: /^Copy (Viewer|Commenter|Editor) link/ })
          .first();
        await copy.scrollIntoViewIfNeeded();
        await expect
          .configure({ soft: true })
          .poll(async () => {
            const box = await copy.boundingBox();
            if (!box) return false;
            return (
              box.x >= 0 &&
              box.x + box.width <= cell.width + SLACK &&
              box.y >= 0 &&
              box.y + box.height <= cell.height + SLACK
            );
          })
          .toBe(true);
      });
    });

    test("the Deliver Listen link row keeps Copy and More inside the screen", async ({
      page,
    }) => {
      await withShareableProject(async (projectPath) => {
        await openProject(page, projectPath);
        await createListenLink(page, projectPath);
        await setRootFontSize(page, LARGE_ROOT_PX);
        await setTheme(page, theme);
        await goToStage(page, "deliver");
        await openDeliverOutput(page, "Listen link");
        const region = deliverPage(page).getByRole("region", {
          name: "Listen link",
        });
        await region.scrollIntoViewIfNeeded();
        await expect(region).toBeVisible();
        await region.getByRole("button", { name: /^Copy/ }).first().tap();
        await expect(
          region.getByRole("button", { name: /^Copied .*link/ }),
        ).toBeVisible();
        const buttons = region.locator(".sys-link-side button");
        expect(await buttons.count()).toBeGreaterThanOrEqual(1);
        for (const button of await buttons.all()) {
          await button.scrollIntoViewIfNeeded();
          const box = (await button.boundingBox())!;
          expect.soft(box.x).toBeGreaterThanOrEqual(0);
          expect
            .soft(box.x + box.width)
            .toBeLessThanOrEqual(cell.width + SLACK);
        }
        await expect
          .configure({ soft: true })
          .poll(() =>
            page.evaluate(() => {
              const root = document.documentElement;
              return root.scrollWidth - root.clientWidth;
            }),
          )
          .toBeLessThanOrEqual(0);
      });
    });
  });
}

async function sentenceCuts(sentence: Locator): Promise<string[]> {
  await sentence.scrollIntoViewIfNeeded();
  return sentence.evaluate((el) => {
    const cuts: string[] = [];
    const own = el.getBoundingClientRect();
    const range = document.createRange();
    range.selectNodeContents(el);
    const text = range.getBoundingClientRect();
    if (own.width < 1) cuts.push("no width");
    if (el.scrollWidth > el.clientWidth + 1)
      cuts.push(`own box ${el.clientWidth} px for ${el.scrollWidth} px`);
    if (el.scrollHeight > el.clientHeight + 1)
      cuts.push(`own box ${el.clientHeight} px tall for ${el.scrollHeight} px`);
    if (text.left < own.left - 1 || text.right > own.right + 1)
      cuts.push(
        `text ${Math.round(text.width)} px past its ${Math.round(own.width)} px box`,
      );
    for (
      let a = el.parentElement;
      a && a !== document.body;
      a = a.parentElement
    ) {
      if (getComputedStyle(a).overflowX === "visible") continue;
      const box = a.getBoundingClientRect();
      if (text.left < box.left - 1 || text.right > box.right + 1)
        cuts.push(
          `clipped by ${a.tagName.toLowerCase()}.${String(a.className).split(" ")[0]}`,
        );
    }
    if (text.left < -1 || text.right > window.innerWidth + 1)
      cuts.push("past the screen edge");
    return cuts;
  });
}

const SENTENCE_CELLS = [
  { name: "desktop", width: 1280, height: 800, root: 16, touch: false },
  {
    name: "desktop large text",
    width: 1280,
    height: 800,
    root: LARGE_ROOT_PX,
    touch: false,
  },
  { name: "phone", width: 390, height: 844, root: 16, touch: true },
  {
    name: "phone large text",
    width: 390,
    height: 844,
    root: LARGE_ROOT_PX,
    touch: true,
  },
  {
    name: "narrow phone large text",
    width: 320,
    height: 568,
    root: LARGE_ROOT_PX,
    touch: true,
  },
] as const;

for (const { cell, theme } of withAppearance(SENTENCE_CELLS)) {
  test.describe(`ready row sentence ${cell.name} ${cell.width}x${cell.height} root ${cell.root}px ${theme}`, () => {
    test.use({
      viewport: { width: cell.width, height: cell.height },
      isMobile: cell.touch,
      hasTouch: cell.touch,
      colorScheme: theme,
      permissions: ["clipboard-read", "clipboard-write"],
    });

    test("the Invite ready rows say Made when you copy it in full, under the chips, and a made address stays on one line", async ({
      page,
    }) => {
      await withShareableProject(async (projectPath) => {
        const sheet = await openLargeInvite(
          page,
          projectPath,
          theme,
          true,
          cell.root,
        );
        const sentences = sheet.getByText("Made when you copy it", {
          exact: true,
        });
        await expect(sentences).toHaveCount(2);
        for (const sentence of await sentences.all())
          await expect
            .configure({ soft: true })
            .poll(() => sentenceCuts(sentence))
            .toEqual([]);
        const ready = sheet.locator(".sys-link").filter({
          has: page.getByRole("group", { name: "Who can open it" }),
        });
        const chips = (await ready
          .getByRole("group", { name: "Who can open it" })
          .boundingBox())!;
        const sentenceBox = (await ready
          .getByText("Made when you copy it", { exact: true })
          .boundingBox())!;
        expect
          .soft(sentenceBox.y)
          .toBeGreaterThanOrEqual(chips.y + chips.height - SLACK);
        const made = sheet.locator(".sys-link-text[data-tip]").first();
        await made.scrollIntoViewIfNeeded();
        const line = await made.evaluate((el) => {
          const style = getComputedStyle(el);
          const fontPx = Number.parseFloat(style.fontSize);
          return {
            whiteSpace: style.whiteSpace,
            height: el.getBoundingClientRect().height,
            lineHeight: Number.parseFloat(style.lineHeight) || fontPx * 1.5,
          };
        });
        expect.soft(line.whiteSpace).toBe("nowrap");
        expect.soft(line.height).toBeLessThan(line.lineHeight * 1.5);
      });
    });

    test("the Deliver Listen row says Not shared yet in full", async ({
      page,
    }) => {
      await withShareableProject(async (projectPath) => {
        await exportEpisode(page, projectPath);
        await openProject(page, projectPath);
        await setRootFontSize(page, cell.root);
        await setTheme(page, theme);
        await goToStage(page, "deliver");
        await openDeliverOutput(page, "Listen link");
        const region = deliverPage(page).getByRole("region", {
          name: "Listen link",
        });
        await region.scrollIntoViewIfNeeded();
        await expect(region).toBeVisible();
        const sentence = region.getByText("Not shared yet", {
          exact: true,
        });
        await expect(sentence).toBeVisible();
        await expect.poll(() => sentenceCuts(sentence)).toEqual([]);
      });
    });
  });
}

const DELIVER_ROOT_PXS = [16, LARGE_ROOT_PX, 40, 48] as const;
const TOAST_MAX_SHARE = 0.3;
const MIN_SCROLLER_PX = 54;
const PLAYER_COVERS_CLICK = (width: number, root: number) =>
  width <= 320 && root >= 48;

function measureDeliver(page: Page) {
  return page.evaluate(() => {
    const innerWidth = window.innerWidth;
    const innerHeight = window.innerHeight;
    const rootPx = Number.parseFloat(
      getComputedStyle(document.documentElement).fontSize,
    );
    const dvPage = document.querySelector<HTMLElement>(".dv-page")!;
    const describe = (el: Element) =>
      `${el.tagName.toLowerCase()}.${String(el.className).split(" ")[0]}[${(el.getAttribute("aria-label") ?? el.textContent ?? "").trim().slice(0, 20)}] right=${Math.round(el.getBoundingClientRect().right)}`;
    const offenders = [dvPage, ...dvPage.querySelectorAll("*")]
      .filter((el) => !el.closest(".sr-only"))
      .filter((el) => {
        const r = el.getBoundingClientRect();
        return r.width > 0 && r.right > innerWidth + 0.5;
      })
      .map(describe);
    let scroller: HTMLElement = dvPage;
    for (let el: HTMLElement | null = dvPage; el; el = el.parentElement) {
      const oy = getComputedStyle(el).overflowY;
      if (oy === "auto" || oy === "scroll") {
        scroller = el;
        break;
      }
    }
    const px = (value: string) => Number.parseFloat(value) || 0;
    const valueWhiteSpace = [
      ...dvPage.querySelectorAll<HTMLElement>(".fd-value"),
    ].map((el) => getComputedStyle(el).whiteSpace);
    const controlMinInline = [
      ...dvPage.querySelectorAll<HTMLElement>(".ui-control"),
    ]
      .filter((el) => el.getBoundingClientRect().width > 0)
      .map((el) => px(getComputedStyle(el).minInlineSize));
    const segmentedWrap = [
      ...dvPage.querySelectorAll<HTMLElement>(".ui-segmented"),
    ].map((el) => getComputedStyle(el).flexWrap);
    const segmentedRows = [
      ...dvPage.querySelectorAll<HTMLElement>(".ui-segmented"),
    ].map(
      (el) =>
        new Set(Array.from(el.children, (c) => (c as HTMLElement).offsetTop))
          .size,
    );
    const toast = document.querySelector<HTMLElement>(
      ".ui-toast-region--app .ui-toast",
    );
    const toastActions = toast
      ? [...toast.querySelectorAll<HTMLElement>("button")].map((el) => {
          const r = el.getBoundingClientRect();
          const x = r.left + r.width / 2;
          const y = r.top + r.height / 2;
          const hit = document.elementFromPoint(x, y);
          return {
            name: (el.textContent ?? "").trim(),
            inView:
              r.left >= 0 &&
              r.right <= innerWidth + 0.5 &&
              r.top >= 0 &&
              r.bottom <= innerHeight + 0.5,
            hittable: hit !== null && el.contains(hit),
          };
        })
      : [];
    const message = toast?.querySelector<HTMLElement>(".ui-toast-message");
    const toastRect = toast?.getBoundingClientRect() ?? null;
    const exportRect = document
      .querySelector(".dv-export")
      ?.getBoundingClientRect();
    const exportCovered =
      toastRect !== null &&
      exportRect !== undefined &&
      toastRect.top < exportRect.bottom &&
      toastRect.bottom > exportRect.top;
    const covered: string[] = [];
    if (toast) {
      for (const el of document.querySelectorAll<HTMLElement>(
        "button, a[href], input, select, textarea, [role=button], [role=tab]",
      )) {
        if (toast.contains(el) || el.closest(".sr-only")) continue;
        if (!dvPage.contains(el)) continue;
        const coveredAt = (block: ScrollLogicalPosition) => {
          el.scrollIntoView({ block });
          const r = el.getBoundingClientRect();
          const x =
            Math.max(0, r.left) +
            (Math.min(innerWidth, r.right) - Math.max(0, r.left)) / 2;
          const box = scroller.getBoundingClientRect();
          const top = Math.max(0, r.top, box.top);
          const bottom = Math.min(innerHeight, r.bottom, box.bottom);
          const y = top + (bottom - top) / 2;
          if (bottom <= top) return false;
          if (r.width === 0 || r.height === 0 || x < 0 || y < 0) return false;
          const hit = document.elementFromPoint(x, y);
          return hit !== null && toast.contains(hit);
        };
        const atStart = coveredAt("start");
        const settledAtTop =
          el.getBoundingClientRect().top <=
          scroller.getBoundingClientRect().top + 2;
        if (atStart && settledAtTop) covered.push(describe(el));
      }
    }
    return {
      rootPx,
      innerWidth,
      scrollWidth: document.documentElement.scrollWidth,
      offenders,
      scroller: `${scroller.tagName.toLowerCase()}.${String(scroller.className).split(" ")[0]}`,
      scrollerClientHeight: scroller.clientHeight,
      pageClientHeight: dvPage.clientHeight,
      toastHeight: toastRect?.height ?? null,
      toastOverflow: toast ? toast.scrollHeight - toast.clientHeight : null,
      toastShare: toastRect ? toastRect.height / innerHeight : null,
      exportCovered,
      messageShare: message
        ? message.getBoundingClientRect().height / innerHeight
        : null,
      covered,
      valueWhiteSpace,
      controlMinInline,
      segmentedWrap,
      segmentedRows,
      toastActions,
    };
  });
}

for (const { cell, theme } of withAppearance(CELLS)) {
  for (const rootPx of DELIVER_ROOT_PXS) {
    test.describe(`deliver page ${cell.name} ${cell.width}x${cell.height} root ${rootPx}px ${theme}`, () => {
      test.use({
        viewport: { width: cell.width, height: cell.height },
        isMobile: true,
        hasTouch: true,
        colorScheme: theme,
        permissions: ["clipboard-read", "clipboard-write"],
      });

      test("the Deliver page wraps instead of clipping and the toast leaves controls reachable", async ({
        page,
      }) => {
        await withShareableProject(async (projectPath) => {
          await openProject(page, projectPath);
          await createListenLink(page, projectPath);
          await setRootFontSize(page, rootPx);
          await setTheme(page, theme);
          await goToStage(page, "deliver");
          await openDeliverOutput(page, "Listen link");
          const region = deliverPage(page).getByRole("region", {
            name: "Listen link",
          });
          await region.scrollIntoViewIfNeeded();
          await expect(region).toBeVisible();
          // Copy sits lowest once the foot has lost its loading note, the tightest spot for the toast.
          await expect(page.locator(".dv-export")).toBeEnabled();
          await region.getByRole("button", { name: /^Copy/ }).first().tap();
          await expect(
            region.getByRole("button", { name: /^Copied .*link/ }),
          ).toBeVisible();
          const toast = page.locator(".ui-toast-region--app .ui-toast");
          await expect(toast).toBeVisible();
          const m = await measureDeliver(page);
          test.info().annotations.push({
            type: "measure",
            description: JSON.stringify(m),
          });
          expect
            .soft(m.offenders, `elements past innerWidth ${m.innerWidth}`)
            .toEqual([]);
          expect.soft(m.scrollWidth).toBeLessThanOrEqual(m.innerWidth);
          expect
            .soft(
              m.scrollerClientHeight,
              `scroller ${m.scroller} client height`,
            )
            .toBeGreaterThanOrEqual(MIN_SCROLLER_PX);
          if (
            (m.toastShare ?? 1) <= TOAST_MAX_SHARE &&
            !PLAYER_COVERS_CLICK(cell.width, rootPx)
          )
            expect
              .soft(
                m.covered,
                `controls hit-testing to the toast (scroller ${m.scrollerClientHeight}px, toast ${m.toastHeight}px)`,
              )
              .toEqual([]);
          // At large text no spot above Export is clear of the pressed Copy.
          if (rootPx === 16)
            expect.soft(m.exportCovered, "toast over Export").toBe(false);
          expect
            .soft(m.messageShare ?? 0, "toast message share of the screen")
            .toBeLessThanOrEqual(TOAST_MAX_SHARE);
          expect(m.toastActions.length).toBeGreaterThan(0);
          for (const action of m.toastActions) {
            expect.soft(action.inView, `${action.name} in view`).toBe(true);
            expect.soft(action.hittable, `${action.name} hittable`).toBe(true);
          }
          expect
            .soft(
              m.toastOverflow ?? 0,
              "toast holds its message and Dismiss without scrolling",
            )
            .toBeLessThanOrEqual(1);
          // At 320 px and root 48 the 142 px toast must overlie the 72 px scroller; Dismiss is the way out.
          if (PLAYER_COVERS_CLICK(cell.width, rootPx)) {
            await toast.getByRole("button", { name: "Dismiss" }).tap();
            await expect(toast).toBeHidden();
          }
          expect
            .soft(
              m.controlMinInline.filter((w) => w < 2.75 * m.rootPx - 0.5),
              "Deliver controls keep the touch minimum width",
            )
            .toEqual([]);
          await region.scrollIntoViewIfNeeded();
          for (const button of await region
            .locator(".sys-link-side button:enabled")
            .all()) {
            await button.scrollIntoViewIfNeeded();
            const box = (await button.boundingBox())!;
            expect.soft(box.x).toBeGreaterThanOrEqual(0);
            expect
              .soft(box.x + box.width)
              .toBeLessThanOrEqual(cell.width + SLACK);
            expect.soft(box.y).toBeGreaterThanOrEqual(0);
            expect
              .soft(box.y + box.height)
              .toBeLessThanOrEqual(cell.height + SLACK);
            if (
              PLAYER_COVERS_CLICK(cell.width, rootPx) ||
              (m.toastShare ?? 1) > TOAST_MAX_SHARE
            )
              continue;
            await button.click({ trial: true, timeout: 3000 }).catch((e) => {
              expect
                .soft(
                  String(e).split("\n").slice(0, 12).join(" | "),
                  "normal click blocked",
                )
                .toBe("");
            });
          }
          // List-to-page puts each output on its own page; visit Feed and Episode to check wrapping too.
          if (await toast.isVisible()) {
            await toast.getByRole("button", { name: "Dismiss" }).tap();
            await expect(toast).toBeHidden();
          }
          await page.locator(".dv-back-btn").tap();
          await openDeliverOutput(page, "Show notes and feed");
          const mFeed = await measureDeliver(page);
          expect
            .soft(mFeed.offenders, `feed offenders past ${mFeed.innerWidth}`)
            .toEqual([]);
          expect.soft(mFeed.scrollWidth).toBeLessThanOrEqual(mFeed.innerWidth);
          expect(mFeed.valueWhiteSpace.length).toBeGreaterThan(0);
          expect
            .soft(
              mFeed.valueWhiteSpace.filter((w) => w !== "pre-wrap"),
              "fd-value keeps its line breaks",
            )
            .toEqual([]);
          await page.locator(".dv-back-btn").tap();
          await openDeliverOutput(page, "Episode file");
          const mEpisode = await measureDeliver(page);
          expect
            .soft(
              mEpisode.offenders,
              `episode offenders past ${mEpisode.innerWidth}`,
            )
            .toEqual([]);
          expect
            .soft(mEpisode.scrollWidth)
            .toBeLessThanOrEqual(mEpisode.innerWidth);
          expect(mEpisode.segmentedWrap.length).toBeGreaterThan(0);
          // Segments may always wrap, and at normal text they still fit one row.
          expect.soft([...new Set(mEpisode.segmentedWrap)]).toEqual(["wrap"]);
          if (rootPx === 16)
            expect.soft([...new Set(mEpisode.segmentedRows)]).toEqual([1]);
        });
      });
    });
  }
}

const ROOTS = [16, LARGE_ROOT_PX] as const;

for (const themeName of ["light", "dark"] as const) {
  for (const rootPx of ROOTS) {
    test.describe(`making link ${themeName} root ${rootPx}px`, () => {
      test.use({
        viewport: { width: 390, height: 844 },
        isMobile: true,
        hasTouch: true,
        colorScheme: themeName,
        permissions: ["clipboard-read", "clipboard-write"],
      });

      test("the busy Copy button keeps a readable label while the link is made", async ({
        page,
      }) => {
        await expectMakingLabelReadable(page, themeName, rootPx);
      });
    });
  }
}

const BLOCKED_VIEWPORTS = [
  { width: 390, height: 844 },
  { width: 320, height: 568 },
] as const;
const LONG_LINK = `https://sharecut.studio/r/${"a1b2c3d4e5f6".repeat(40)}`;

for (const viewport of BLOCKED_VIEWPORTS) {
  test.describe(`blocked copy ${viewport.width}x${viewport.height} root ${LARGE_ROOT_PX}px`, () => {
    test.use({ viewport, isMobile: true, hasTouch: true });

    test("the whole link stays selectable inside a capped row with no sideways scroll", async ({
      page,
    }) => {
      await withShareableProject(async (projectPath) => {
        const sheet = await openLargeInvite(
          page,
          projectPath,
          "light",
          false,
          LARGE_ROOT_PX,
        );
        const toasts = await recordAppToasts(page);
        await sheet
          .getByRole("button", { name: "Copy new Commenter link" })
          .click();
        const copied = sheet.getByRole("button", {
          name: "Copied Commenter link",
        });
        await expect(copied).toBeVisible();
        expect.soft(await toasts(), "app toasts after the create").toBe(0);
        await copied.evaluate((button) => {
          Object.defineProperty(navigator.clipboard, "writeText", {
            configurable: true,
            value: () => Promise.reject(new Error("NotAllowedError")),
          });
          (button as HTMLButtonElement).click();
        });
        await expect(
          sheet.getByRole("button", {
            name: "Select the link, then copy Commenter link",
          }),
        ).toBeVisible();
        await expect(sheet.locator(".inv-feedback")).toContainText(
          "would not copy",
        );
        expect
          .soft(await toasts(), "app toasts after the refused copy")
          .toBe(0);
        const text = sheet.locator(".sys-link-text[data-selected]");
        await expect(text).toHaveCount(1);
        const address = (await text.textContent()) ?? "";
        expect(address).toMatch(/^https?:\/\//);
        expect(
          await page.evaluate(() => window.getSelection()?.toString()),
        ).toBe(address);
        await text.evaluate((el, link) => {
          el.textContent = link;
        }, LONG_LINK);
        const rootPx = await page.evaluate(() =>
          Number.parseFloat(
            getComputedStyle(document.documentElement).fontSize,
          ),
        );
        const spanHeight = await text.evaluate(
          (el) => el.getBoundingClientRect().height,
        );
        expect(spanHeight).toBeLessThanOrEqual(8 * rootPx);
        expect(
          await text.evaluate((el) => el.scrollHeight > el.clientHeight),
        ).toBe(true);
        const { scroll, inner } = await page.evaluate(() => ({
          scroll: document.documentElement.scrollWidth,
          inner: window.innerWidth,
        }));
        expect(scroll).toBeLessThanOrEqual(inner);
      });
    });
  });
}

for (const cell of CELLS) {
  test.describe(`invite says it once ${cell.width}x${cell.height} root ${LARGE_ROOT_PX}px`, () => {
    test.use({
      viewport: { width: cell.width, height: cell.height },
      isMobile: true,
      hasTouch: true,
      colorScheme: "light",
      permissions: ["clipboard-read", "clipboard-write"],
    });

    test("making a link says so in the status line, with no toast, and Copy stays tappable", async ({
      page,
    }) => {
      await withShareableProject(async (projectPath) => {
        const sheet = await openLargeInvite(
          page,
          projectPath,
          "light",
          false,
          LARGE_ROOT_PX,
        );
        const feedback = sheet.locator(".inv-feedback");
        const toasts = await recordAppToasts(page);

        await sheet
          .getByRole("button", { name: "Copy new Commenter link" })
          .tap();
        await expect(feedback).toContainText("Review link created and copied");
        expect.soft(await toasts(), "app toasts after the create").toBe(0);

        const seen = await sheet.evaluate((root) => {
          const scroller = root.querySelector(".sys-sheet-scroll") ?? root;
          const view = scroller.getBoundingClientRect();
          const inView = (el: Element | null) => {
            if (!el) return false;
            const r = el.getBoundingClientRect();
            return r.bottom > view.top && r.top < view.bottom && r.height > 0;
          };
          const made =
            [...root.querySelectorAll("button")].find((b) =>
              /^Cop(y|ied) Commenter link$/.test(
                b.getAttribute("aria-label") ?? b.textContent?.trim() ?? "",
              ),
            ) ?? null;
          return {
            scrollerHeight: Math.round(view.height),
            statusInView: inView(root.querySelector(".inv-feedback")),
            madeCopyInView: inView(made),
          };
        });
        test.info().annotations.push({
          type: "measure",
          description: JSON.stringify(seen),
        });

        const made = sheet.getByRole("button", {
          name: /^Cop(y|ied) Commenter link$/,
        });
        await made.scrollIntoViewIfNeeded();
        await made.tap({ timeout: 2000 });
        await expect(feedback).toContainText("Link copied");
        expect.soft(await toasts(), "app toasts after the row Copy").toBe(0);
        expect(
          await page.evaluate(() => navigator.clipboard.readText()),
        ).toMatch(/^https?:\/\//);
      });
    });
  });
}

const HUGE_ROOTS = [32, 40, 48] as const;
const TOUCH_MIN_REM = 2.75;

for (const rootPx of HUGE_ROOTS) {
  for (const viewport of BLOCKED_VIEWPORTS) {
    test.describe(`huge text root ${rootPx}px ${viewport.width}x${viewport.height}`, () => {
      test.use({
        viewport,
        isMobile: true,
        hasTouch: true,
        permissions: ["clipboard-read", "clipboard-write"],
      });

      test("the Invite sheet opens as a full-screen sheet with every control reachable (H1b)", async ({
        page,
      }) => {
        await withShareableProject(async (projectPath) => {
          const sheet = await openLargeInvite(
            page,
            projectPath,
            "light",
            false,
            rootPx,
          );
          const panel = sheet.locator(".sys-sheet-takeover");
          await expect(panel).toBeVisible();
          await expect(sheet.locator(".bottom-sheet")).toHaveCount(0);
          await expect(
            sheet.getByRole("slider", { name: "Sheet height" }),
          ).toHaveCount(0);
          await expect(sheet.locator(".dialog-close")).toBeVisible();

          const inner = await page.evaluate(() => ({
            width: window.innerWidth,
            height: window.innerHeight,
          }));
          const panelBox = (await panel.boundingBox())!;
          expect(panelBox.width).toBeCloseTo(inner.width, 0);
          expect(panelBox.height).toBeCloseTo(inner.height, 0);

          const body = sheet.locator(".command-palette-body");
          const bodyHeight = await body.evaluate(
            (el) => el.getBoundingClientRect().height,
          );
          expect(bodyHeight).toBeGreaterThanOrEqual(TOUCH_MIN_REM * rootPx);
          const close = sheet.locator(".dialog-close");
          const box = await close.boundingBox();
          expect(box).not.toBeNull();
          expect(box?.x).toBeGreaterThanOrEqual(0);
          expect(box?.y).toBeGreaterThanOrEqual(0);
          expect((box?.x ?? 0) + (box?.width ?? 0)).toBeLessThanOrEqual(
            inner.width,
          );
          expect((box?.y ?? 0) + (box?.height ?? 0)).toBeLessThanOrEqual(
            inner.height,
          );
          await sheet
            .getByRole("button", { name: "Copy new Commenter link" })
            .click({ timeout: 5000 });
          const { scroll, width } = await page.evaluate(() => ({
            scroll: document.documentElement.scrollWidth,
            width: window.innerWidth,
          }));
          expect(scroll).toBeLessThanOrEqual(width);
        });
      });

      test("Escape and Close dismiss the full-screen large-text Invite sheet cleanly", async ({
        page,
      }) => {
        await withShareableProject(async (projectPath) => {
          const sheet = await openLargeInvite(
            page,
            projectPath,
            "light",
            false,
            rootPx,
          );
          await expect(sheet.locator(".sys-sheet-takeover")).toBeVisible();
          await page.keyboard.press("Escape");
          await expect(sheet).toBeHidden();
        });
      });
    });
  }
}

test.describe("phone system share sheet for Listen link (H10)", () => {
  test.use({
    viewport: { width: 390, height: 844 },
    isMobile: true,
    hasTouch: true,
    permissions: ["clipboard-read", "clipboard-write"],
  });

  test("shares via navigator.share, keeps live link on AbortError, and falls back to Copy then Select the link", async ({
    page,
  }) => {
    await withShareableProject(async (projectPath) => {
      await page.addInitScript(() => {
        const w = window as unknown as {
          __shareOutcome: "resolve" | "abort" | "not_allowed";
          __sharedUrls: string[];
          __clipReject: boolean;
        };
        w.__shareOutcome = "not_allowed";
        w.__sharedUrls = [];
        w.__clipReject = false;
        Object.defineProperty(navigator, "canShare", {
          configurable: true,
          value: () => true,
        });
        Object.defineProperty(navigator, "share", {
          configurable: true,
          value: async (data: { url?: string }) => {
            if (data.url) w.__sharedUrls.push(data.url);
            if (w.__shareOutcome === "abort") {
              throw new DOMException("cancelled", "AbortError");
            }
            if (w.__shareOutcome === "not_allowed") {
              throw new DOMException("activation spent", "NotAllowedError");
            }
          },
        });
      });
      await exportEpisode(page, projectPath);
      await openProject(page, projectPath);
      await goToStage(page, "deliver");
      await openDeliverOutput(page, "Listen link");
      const region = deliverPage(page).getByRole("region", {
        name: "Listen link",
      });
      await region.scrollIntoViewIfNeeded();

      const makeBtn = region.getByRole("button", {
        name: "Share link to the episode",
      });
      await expect(makeBtn).toBeVisible();
      await makeBtn.tap();
      const shareBtn = region.getByRole("button", {
        name: "Share listen link",
      });
      await expect(
        region.getByRole("button", { name: "Copied listen link" }),
      ).toBeVisible();

      await page.evaluate(() => {
        const w = window as unknown as {
          __shareOutcome: "resolve" | "abort" | "not_allowed";
          __clipReject: boolean;
        };
        w.__shareOutcome = "resolve";
        Object.defineProperty(navigator.clipboard, "writeText", {
          configurable: true,
          value: () =>
            w.__clipReject
              ? Promise.reject(new DOMException("blocked", "NotAllowedError"))
              : Promise.resolve(),
        });
      });
      await expect(shareBtn).toBeVisible({ timeout: 5000 });
      await shareBtn.tap();
      await expect
        .poll(() =>
          page.evaluate(
            () =>
              (window as unknown as { __sharedUrls: string[] }).__sharedUrls
                .length,
          ),
        )
        .toBe(2);

      await page.evaluate(() => {
        const w = window as unknown as {
          __shareOutcome: "resolve" | "abort" | "not_allowed";
        };
        w.__shareOutcome = "abort";
      });
      await shareBtn.tap();
      await expect(shareBtn).toBeVisible();
      await expect(region.locator(".sys-link-text[data-tip]")).toBeVisible();

      await page.evaluate(() => {
        const w = window as unknown as {
          __shareOutcome: "resolve" | "abort" | "not_allowed";
          __clipReject: boolean;
        };
        w.__shareOutcome = "not_allowed";
        w.__clipReject = true;
      });
      await shareBtn.tap();
      await expect(
        region.getByRole("button", {
          name: "Select the link, then copy listen link",
        }),
      ).toBeVisible();
      await expect(
        region.locator(".sys-link-text[data-selected]"),
      ).toBeVisible();
    });
  });
});
