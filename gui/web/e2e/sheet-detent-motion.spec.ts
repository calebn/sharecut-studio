import { expect, type Locator, type Page, test } from "@playwright/test";
import { e2eProjectPath } from "./env";
import { newFinger } from "./finger";
import { openProject } from "./stageNav";

const FIRST_STEP = "Transcribe each track";

test.use({ viewport: { width: 390, height: 844 }, hasTouch: true });

async function openAdvanced(page: Page): Promise<Locator> {
  await openProject(page, e2eProjectPath, { stage: "prepare" });
  await page.getByRole("button", { name: /^Advanced/ }).tap();
  const sheet = page.getByRole("dialog", { name: "Advanced steps" });
  await expect(sheet).toBeVisible();
  await expect(sheet).toHaveClass(/bottom-sheet--full/);
  return sheet;
}

function grip(sheet: Locator): Locator {
  return sheet.getByRole("slider", { name: "Sheet height" });
}

function row(sheet: Locator): Locator {
  return sheet.locator(".sys-adv-open", { hasText: FIRST_STEP });
}

async function heightOf(sheet: Locator): Promise<number> {
  return sheet.evaluate((node) => node.getBoundingClientRect().height);
}

async function settle(sheet: Locator) {
  await sheet.evaluate(async (node) => {
    await Promise.all(
      node.getAnimations({ subtree: true }).map((a) => a.finished),
    );
  });
}

async function holdHeightTransitions(page: Page) {
  await page.evaluate(() => {
    const w = window as unknown as { heldHeight: Animation | null };
    w.heldHeight = null;
    document.addEventListener(
      "transitionrun",
      (event) => {
        if (event.propertyName !== "height") return;
        const target = event.target as Element;
        const found = target
          .getAnimations()
          .find(
            (a) =>
              a instanceof CSSTransition && a.transitionProperty === "height",
          );
        if (!found) return;
        found.pause();
        w.heldHeight = found;
      },
      true,
    );
  });
}

async function midway(page: Page, sheet: Locator): Promise<number> {
  await expect
    .poll(() =>
      page.evaluate(
        () =>
          (window as unknown as { heldHeight: Animation | null }).heldHeight !=
          null,
      ),
    )
    .toBe(true);
  return sheet.evaluate((node) => {
    const w = window as unknown as { heldHeight: Animation };
    const end = Number(w.heldHeight.effect?.getComputedTiming().endTime);
    w.heldHeight.currentTime = end / 4;
    return node.getBoundingClientRect().height;
  });
}

async function release(page: Page) {
  await page.evaluate(() => {
    const w = window as unknown as { heldHeight: Animation | null };
    w.heldHeight?.finish();
    w.heldHeight = null;
  });
}

async function heightTransitions(sheet: Locator): Promise<number> {
  return sheet.evaluate(
    (node) =>
      node
        .getAnimations()
        .filter(
          (a) =>
            a instanceof CSSTransition && a.transitionProperty === "height",
        ).length,
  );
}

async function dragSheet(
  sheet: Locator,
  finger: Awaited<ReturnType<typeof newFinger>>,
  dy: number,
) {
  const box = (await grip(sheet).boundingBox())!;
  const from = { x: box.x + box.width / 2, y: box.y + box.height / 2 };
  // A deliberate slow drag: each timestamped move is outside the 100 ms
  // release-velocity window, regardless of how quickly the host sends events.
  await finger.flick(from, { x: from.x, y: from.y + dy }, 12, 120);
}

test.describe("motion allowed", () => {
  test.use({ reducedMotion: "no-preference" });

  test("a step eases the sheet from full down to half and Back eases it up again", async ({
    page,
  }) => {
    const sheet = await openAdvanced(page);
    const full = await heightOf(sheet);
    await holdHeightTransitions(page);
    await row(sheet).tap();
    const down = await midway(page, sheet);
    await expect(sheet).toHaveClass(/bottom-sheet--half/);
    expect(down).toBeLessThan(full - 1);
    await expect(sheet).toHaveAttribute("data-detent-motion", "");
    await release(page);
    await expect(sheet).not.toHaveAttribute("data-detent-motion", /.*/);
    const half = await heightOf(sheet);
    expect(down).toBeGreaterThan(half + 1);
    expect(half).toBeLessThan(full);

    await sheet.getByRole("button", { name: "Back to steps" }).tap();
    const up = await midway(page, sheet);
    await expect(sheet).toHaveClass(/bottom-sheet--full/);
    expect(up).toBeGreaterThan(half + 1);
    expect(up).toBeLessThan(full - 1);
    await release(page);
    await expect(sheet).not.toHaveAttribute("data-detent-motion", /.*/);
    expect(await heightOf(sheet)).toBeCloseTo(full, 0);
  });

  test("Expand eases a step from half to full", async ({ page }) => {
    const sheet = await openAdvanced(page);
    const full = await heightOf(sheet);
    await row(sheet).tap();
    await expect(sheet).toHaveClass(/bottom-sheet--half/);
    await settle(sheet);
    await expect(sheet).not.toHaveAttribute("data-detent-motion", /.*/);
    const half = await heightOf(sheet);
    await holdHeightTransitions(page);
    await sheet.getByRole("button", { name: "Expand to full height" }).tap();
    const mid = await midway(page, sheet);
    expect(mid).toBeGreaterThan(half + 1);
    expect(mid).toBeLessThan(full - 1);
    await release(page);
    await expect(sheet).not.toHaveAttribute("data-detent-motion", /.*/);
    expect(await heightOf(sheet)).toBeCloseTo(full, 0);
  });

  test("the strip is not animated", async ({ page }) => {
    const sheet = await openAdvanced(page);
    await sheet.getByRole("button", { name: "Collapse to strip" }).tap();
    await expect(grip(sheet)).toHaveAttribute("aria-valuetext", "Strip");
    expect(await heightTransitions(sheet)).toBe(0);
    await expect(sheet).not.toHaveAttribute("data-detent-motion", /.*/);
  });

  test("drag and settle leave no height transition behind", async ({
    page,
    context,
    browserName,
  }) => {
    const sheet = await openAdvanced(page);
    const finger = await newFinger(context, page, browserName);
    await dragSheet(sheet, finger, 300);
    await expect(sheet).toHaveClass(/bottom-sheet--half/);
    await expect(sheet).not.toHaveAttribute("data-drawer-motion", /.*/);
    expect(await heightTransitions(sheet)).toBe(0);
    expect(await sheet.evaluate((node) => node.style.height)).toBe("");
    await expect(sheet).not.toHaveAttribute("data-detent-motion", /.*/);

    await dragSheet(sheet, finger, 12);
    await expect(sheet).not.toHaveAttribute("data-drawer-motion", /.*/);
    await expect(sheet).toHaveClass(/bottom-sheet--half/);
    expect(await heightTransitions(sheet)).toBe(0);
    expect(await sheet.evaluate((node) => node.style.height)).toBe("");
  });

  test("a grab while the height eases ends that ease and the drag settles on a detent", async ({
    page,
    context,
    browserName,
  }) => {
    const sheet = await openAdvanced(page);
    await holdHeightTransitions(page);
    await row(sheet).tap();
    await midway(page, sheet);
    await expect(sheet).toHaveAttribute("data-detent-motion", "");
    const finger = await newFinger(context, page, browserName);
    const box = (await grip(sheet).boundingBox())!;
    await finger.down({ x: box.x + box.width / 2, y: box.y + box.height / 2 });
    await expect(sheet).toHaveAttribute("data-drawer-motion", "drag");
    await expect(sheet).not.toHaveAttribute("data-detent-motion", /.*/);
    await finger.up();
    await expect(sheet).not.toHaveAttribute("data-drawer-motion", /.*/);
    expect(await heightTransitions(sheet)).toBe(0);
    expect(await sheet.evaluate((node) => node.style.height)).toBe("");
    await expect(sheet).toHaveClass(/bottom-sheet--(half|full)/);
  });

  test("a screen resize under an open sheet is not eased", async ({ page }) => {
    const sheet = await openAdvanced(page);
    await page.setViewportSize({ width: 390, height: 700 });
    await page.evaluate(
      () =>
        new Promise<void>((resolve) =>
          requestAnimationFrame(() => requestAnimationFrame(() => resolve())),
        ),
    );
    expect(await heightTransitions(sheet)).toBe(0);
    await expect(sheet).not.toHaveAttribute("data-detent-motion", /.*/);
  });
});

test.describe("reduced motion", () => {
  test.use({ reducedMotion: "reduce" });

  test("a step lands at half at once, with no height transition", async ({
    page,
  }) => {
    const sheet = await openAdvanced(page);
    const full = await heightOf(sheet);
    await row(sheet).tap();
    await expect(sheet).toHaveClass(/bottom-sheet--half/);
    expect(await heightTransitions(sheet)).toBe(0);
    const half = await heightOf(sheet);
    expect(half).toBeLessThan(full - 1);
    await expect(sheet).not.toHaveAttribute("data-detent-motion", /.*/);
    await sheet.getByRole("button", { name: "Back to steps" }).tap();
    await expect(sheet).toHaveClass(/bottom-sheet--full/);
    expect(await heightTransitions(sheet)).toBe(0);
    expect(await heightOf(sheet)).toBeCloseTo(full, 0);
  });
});
