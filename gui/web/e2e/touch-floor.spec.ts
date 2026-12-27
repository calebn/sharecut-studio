import { expect, type Locator, type Page, test } from "@playwright/test";
import {
  DEFAULT_STUDIO_PROGRAM,
  enableVideoCapabilityAndStubApi,
} from "../e2e-compat/videoStudioFixtures";
import { postDocumentCommand } from "./documentCommand";
import { e2eProjectPath } from "./env";
import { setRootFontSize } from "./rootFontSize";
import { withShareableProject } from "./shareableProject";
import {
  goToStage,
  openPanel,
  openProject,
  openViewPopover,
  phone,
  saveStatus,
} from "./stageNav";

/**
 * The 44 CSS px floor on a coarse pointer (docs/communication-philosophy.md, mobile checklist).
 * Every visible control under the floor must match a documented exception below; anything else
 * fails. The exceptions are not resized on purpose:
 * - canvas dense targets (`.fade-corner`, `.trim-handle`, `.track-headers-well`): the
 *   dense-target pattern, with 44px inspector fields and nudges as the equivalent;
 * - transcript words (`.sys-script-word`; the speaker and time buttons are 44px): inline words
 *   in running text,
 *   where a taller hit area would take the neighbouring line's taps; the transport seeks at
 *   44px, while the ruler is 24px by design and is in the `DENSE` exemption of
 *   `e2e-compat/reachability-sweep.spec.ts`;
 */
const DOCUMENTED_EXCEPTIONS = [
  ".fade-corner",
  ".trim-handle",
  ".track-headers-well",
  ".sys-script-word",
  ".sys-marker-hit",
  ".pending-hit",
  ".pending-handle",
];
const FLOOR_PX = 44 - 0.5;
const CONTROLS =
  "button, a[href], [role=button], [role=tab], [role=menuitem], [role=checkbox], [role=menuitemcheckbox], [role=menuitemradio], [role=switch], input, select, textarea, summary";
const STAGES = ["record", "prepare", "edit", "review", "deliver"] as const;

/** Visible controls whose touch target is under the floor and not a documented exception. */
async function undersized(page: Page, exceptions: string, scope = "body") {
  return page.evaluate(
    ({ controls, exceptions, floor, scope }) => {
      const out: string[] = [];
      const root = document.querySelector(scope);
      const isVisuallyHidden = (el: Element) => {
        for (let n: Element | null = el; n; n = n.parentElement) {
          const s = getComputedStyle(n);
          if (s.display === "none" || s.visibility === "hidden") return true;
          // Exclude CSS visually-hidden (sr-only) controls such as unfocused
          // skip links: they are clipped to zero area for keyboard/screen-reader
          // discovery until revealed (e.g. on focus), when they are checked.
          if (
            n instanceof HTMLElement &&
            n.offsetWidth <= 1 &&
            n.offsetHeight <= 1 &&
            (s.overflowX === "hidden" || s.overflowX === "clip") &&
            (s.overflowY === "hidden" || s.overflowY === "clip") &&
            (/^inset\(\s*50%(?:\s+50%){0,3}\s*\)$/.test(s.clipPath.trim()) ||
              /^rect\(\s*0(?:px)?(?:[,\s]+0(?:px)?){3}\s*\)$/.test(
                s.clip.trim(),
              ))
          ) {
            return true;
          }
        }
        return false;
      };
      for (const el of root?.querySelectorAll(controls) ?? []) {
        if (el.matches(exceptions)) continue;
        const style = getComputedStyle(el);
        if (style.pointerEvents === "none" || isVisuallyHidden(el)) continue;
        // A native checkbox or radio is the label's glyph; the label is the target.
        const target =
          el instanceof HTMLInputElement &&
          (el.type === "checkbox" || el.type === "radio")
            ? (el.closest("label") ?? el)
            : el;
        const r = target.getBoundingClientRect();
        if (r.width === 0 || r.height === 0) continue;
        if (r.width >= floor && r.height >= floor) continue;
        const name = (el.getAttribute("aria-label") || el.textContent || "")
          .trim()
          .slice(0, 28);
        out.push(
          `${el.tagName.toLowerCase()}.${[...el.classList].join(".")} "${name}" ${r.width.toFixed(0)}x${r.height.toFixed(0)}`,
        );
      }
      return out;
    },
    { controls: CONTROLS, exceptions, floor: FLOOR_PX, scope },
  );
}

const SIZES = [
  { name: "phone 390x844", width: 390, height: 844, phone: true },
  { name: "tablet 820x1180", width: 820, height: 1180, phone: false },
  { name: "landscape 932x432", width: 932, height: 432, phone: false },
];

for (const size of SIZES) {
  test(`coarse pointer, ${size.name}: no control is under 44px without a documented exception`, async ({
    browser,
  }) => {
    const context = await browser.newContext({
      viewport: { width: size.width, height: size.height },
      isMobile: true,
      hasTouch: true,
    });
    const page = await context.newPage();
    await openProject(page, e2eProjectPath);
    await expect(saveStatus(page)).toBeVisible();
    expect(
      await page.evaluate(() => matchMedia("(pointer: coarse)").matches),
    ).toBe(true);
    const exceptions = DOCUMENTED_EXCEPTIONS.join(", ");
    const found: string[] = (await undersized(page, exceptions)).map(
      (row) => `[Fresh] ${row}`,
    );
    for (const stage of STAGES) {
      await goToStage(page, stage);
      found.push(
        ...(await undersized(page, exceptions)).map(
          (row) => `[${stage}] ${row}`,
        ),
      );
    }
    await openPanel(page, "queue");
    found.push(
      ...(await undersized(page, exceptions)).map((row) => `[queue] ${row}`),
    );
    // The Review comment field (C) holds the floor too.
    await page.keyboard.press("c");
    await expect(
      page
        .locator(".rv-compose")
        .getByRole("textbox", { name: "Comment", exact: true }),
    ).toBeVisible();
    found.push(
      ...(await undersized(page, exceptions)).map((row) => `[composer] ${row}`),
    );
    if (size.phone) {
      await phone.showText(page);
      found.push(
        ...(await undersized(page, exceptions)).map((row) => `[Script] ${row}`),
      );
    }
    // The eye popover holds the layer chips and the scale segments: they hold
    // the floor and the last one is reachable in a short window.
    const sheet = await openViewPopover(page);
    const layers = sheet.getByRole("button");
    expect(await layers.count()).toBeGreaterThan(0);
    found.push(
      ...(await undersized(page, exceptions)).map((row) => `[View] ${row}`),
    );
    const last = layers.last();
    await last.scrollIntoViewIfNeeded();
    const box = (await last.boundingBox())!;
    expect(box.y + box.height).toBeLessThanOrEqual(size.height);
    expect(found).toEqual([]);
    await context.close();
  });
}

for (const size of SIZES.filter(
  (s) => s.name.startsWith("phone") || s.name.startsWith("tablet"),
)) {
  test(`coarse pointer, ${size.name}: a Decided comment row and its toggle hold 44px`, async ({
    browser,
  }) => {
    const context = await browser.newContext({
      viewport: { width: size.width, height: size.height },
      isMobile: true,
      hasTouch: true,
    });
    const page = await context.newPage();
    await withShareableProject(async (projectPath) => {
      for (const [index, body] of ["Open question", "Settled note"].entries()) {
        await postDocumentCommand(
          page,
          `floor-comment-${index}`,
          "AddComment",
          {
            body,
            author: "Host reviewer",
            timeline_start: index + 1,
            timeline_end: null,
            track_ids: [],
            action_texts: [],
          },
          projectPath,
        );
      }
      const snapshot = await page.request.get(
        `/api/document/comments?path=${encodeURIComponent(projectPath)}`,
      );
      const settled = (await snapshot.json()).comments.find(
        (comment: { body: string }) => comment.body === "Settled note",
      );
      await postDocumentCommand(
        page,
        "floor-resolve",
        "ResolveComment",
        { comment_id: settled.id, by: "Host reviewer", resolved: true },
        projectPath,
      );
      await openProject(page, projectPath);
      await openPanel(page, "comments");
      const panel = page.locator(".rv-stage");
      await expect(panel).toBeVisible();
      if (size.phone)
        await panel.getByRole("button", { name: / of \d+$/ }).click();
      await page.getByRole("button", { name: /^Decided/ }).click();
      const row = page.locator(".sys-queue-row--decided").first();
      await expect(row).toBeVisible();
      const exceptions = DOCUMENTED_EXCEPTIONS.join(", ");
      const scope = ".rv-group[aria-label='Decided']";
      await expect(page.locator(scope)).toHaveCount(1);
      expect(
        await page.locator(`${scope} .sys-queue-row--decided`).count(),
      ).toBeGreaterThan(0);
      expect(await undersized(page, exceptions, scope)).toEqual([]);
      const box = (await row.boundingBox())!;
      expect(box.height).toBeGreaterThanOrEqual(FLOOR_PX);
    });
    await context.close();
  });
}

async function expectViewPopoverWrappedAndContained(
  page: Page,
  popover: Locator,
  expectedChipCount: number,
): Promise<void> {
  const chips = popover.locator(".view-popover-chips > button");
  const scales = popover.locator(".view-popover-scales > button");
  await expect(chips).toHaveCount(expectedChipCount);
  await expect(scales).toHaveCount(3);

  const metrics = await popover.evaluate((el) => {
    const pr = el.getBoundingClientRect();
    const doc = el.ownerDocument.documentElement;
    const controls = [
      ...el.querySelectorAll<HTMLElement>(
        ".view-popover-chips > button, .view-popover-scales > button, .sys-scrub-box, .sys-scrub-reset",
      ),
    ].map((ctl) => {
      const br = ctl.getBoundingClientRect();
      return {
        label:
          ctl.getAttribute("aria-label") ||
          ctl.className.split(/\s+/)[0] ||
          ctl.tagName.toLowerCase(),
        left: br.left,
        right: br.right,
        top: br.top,
        bottom: br.bottom,
        width: br.width,
        height: br.height,
        sw: ctl.scrollWidth,
        cw: ctl.clientWidth,
      };
    });
    return {
      docSw: doc.scrollWidth,
      docCw: doc.clientWidth,
      popoverSw: el.scrollWidth,
      popoverCw: el.clientWidth,
      popoverLeft: pr.left,
      popoverRight: pr.right,
      controls,
    };
  });

  expect(metrics.docSw).toBeLessThanOrEqual(metrics.docCw + 1);
  expect(metrics.popoverSw).toBeLessThanOrEqual(metrics.popoverCw + 1);

  for (const ctl of metrics.controls) {
    expect(ctl.width, `${ctl.label} width`).toBeGreaterThanOrEqual(FLOOR_PX);
    expect(ctl.height, `${ctl.label} height`).toBeGreaterThanOrEqual(FLOOR_PX);
    expect(ctl.sw, `${ctl.label} scrollWidth`).toBeLessThanOrEqual(ctl.cw + 1);
    expect(ctl.left, `${ctl.label} left`).toBeGreaterThanOrEqual(
      metrics.popoverLeft - 1,
    );
    expect(ctl.right, `${ctl.label} right`).toBeLessThanOrEqual(
      metrics.popoverRight + 1,
    );
  }

  for (let i = 0; i < metrics.controls.length; i += 1) {
    const a = metrics.controls[i]!;
    for (let j = i + 1; j < metrics.controls.length; j += 1) {
      const b = metrics.controls[j]!;
      const ix = Math.min(a.right, b.right) - Math.max(a.left, b.left);
      const iy = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
      expect(
        ix > 1 && iy > 1,
        `controls "${a.label}" and "${b.label}" overlap`,
      ).toBe(false);
    }
  }

  const last = popover.getByRole("button").last();
  await last.scrollIntoViewIfNeeded();
  const vpHeight = page.viewportSize()?.height ?? 0;
  const lastBox = (await last.boundingBox())!;
  expect(lastBox.y + lastBox.height).toBeLessThanOrEqual(vpHeight + 1);
}

for (const cfg of [
  {
    name: "tablet 1024x768 at 100% text with picture (5 chips)",
    width: 1024,
    height: 768,
    rootPx: 16,
    chips: 5,
  },
  {
    name: "phone 390x844 at 100% text",
    width: 390,
    height: 844,
    rootPx: 16,
    chips: 4,
  },
  {
    name: "phone 320x568 at 200% text",
    width: 320,
    height: 568,
    rootPx: 32,
    chips: 4,
  },
] as const) {
  test(`coarse pointer, ${cfg.name}: .view-popover wraps cleanly without overflow or sub-44px targets (#6911)`, async ({
    browser,
  }) => {
    const context = await browser.newContext({
      viewport: { width: cfg.width, height: cfg.height },
      isMobile: true,
      hasTouch: true,
    });
    const page = await context.newPage();
    await enableVideoCapabilityAndStubApi(page, {
      programVideo: DEFAULT_STUDIO_PROGRAM,
    });
    await openProject(page, e2eProjectPath);
    await expect(saveStatus(page)).toBeVisible();
    await setRootFontSize(page, cfg.rootPx);
    if (cfg.rootPx >= 32) {
      await expect(
        page.getByRole("button", {
          name: /^Tools(, (Timeline|Script))?(, range armed)?$/,
        }),
      ).toBeVisible();
    }
    const popover = await openViewPopover(page);
    await expectViewPopoverWrappedAndContained(page, popover, cfg.chips);
    await context.close();
  });
}

for (const cfg of [
  {
    name: "phone 390x844 at 100% text",
    width: 390,
    height: 844,
    rootPx: 16,
    expectSingleRow: true,
  },
  {
    name: "phone 320x568 at 200% text",
    width: 320,
    height: 568,
    rootPx: 32,
    expectSingleRow: false,
  },
] as const) {
  test(`coarse pointer, ${cfg.name} with non-default amplitude: .sys-scrub-row lays out cleanly without overflow (#6933)`, async ({
    browser,
  }) => {
    const context = await browser.newContext({
      viewport: { width: cfg.width, height: cfg.height },
      isMobile: true,
      hasTouch: true,
    });
    const page = await context.newPage();
    await openProject(page, e2eProjectPath);
    await expect(saveStatus(page)).toBeVisible();
    await setRootFontSize(page, cfg.rootPx);
    if (cfg.rootPx >= 32) {
      await expect(
        page.getByRole("button", {
          name: /^Tools(, (Timeline|Script))?(, range armed)?$/,
        }),
      ).toBeVisible();
    }
    const popover = await openViewPopover(page);
    const amp = popover.getByRole("spinbutton", { name: "Waveform amplitude" });
    await amp.focus();
    await page.keyboard.press("ArrowUp");
    const reset = popover.locator(".sys-scrub-reset");
    await expect(reset).toBeVisible();
    await expectViewPopoverWrappedAndContained(page, popover, 4);
    const ampBox = (await amp.boundingBox())!;
    const resetBox = (await reset.boundingBox())!;
    if (cfg.expectSingleRow) {
      expect(ampBox.width).toBeGreaterThanOrEqual(88 - 0.5);
      expect(Math.abs(ampBox.y - resetBox.y)).toBeLessThanOrEqual(2);
    } else {
      expect(resetBox.y).toBeGreaterThan(ampBox.y + ampBox.height - 1);
    }
    await reset.click();
    await expect(reset).toBeHidden();
    await expect(amp).toHaveAttribute("aria-valuenow", "1");
    await context.close();
  });
}
