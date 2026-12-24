import { expect, test } from "@playwright/test";
import { expectPageAxeClean } from "./axe";
import { expectNoHorizontalScroll } from "./modelsMock";
import { setRootFontSize } from "./rootFontSize";
import { withShareableProject } from "./shareableProject";
import {
  deliverBench,
  deliverPage,
  deliverRow,
  goToStage,
  openDeliverOutput,
  openProject,
  openProjectDialog,
  stageTab,
} from "./stageNav";

test("phone landing navigates list -> output page -> back bar and browser Back", async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await withShareableProject(async (projectPath) => {
    await openProject(page, projectPath);
    await goToStage(page, "deliver");

    const deliver = deliverPage(page);
    const nav = deliver.getByRole("navigation", { name: "Deliver outputs" });
    await expect(nav).toBeVisible();
    await expect(deliverBench(page)).toHaveCount(0);
    await expect(deliver.locator(".dv-dock .dv-export")).toBeVisible();
    await expectPageAxeClean(page);

    // Push Chapters page via rail row.
    await openDeliverOutput(page, "Chapters");
    const backBtn = deliver.getByRole("button", { name: "Back to Deliver" });
    await expect(backBtn).toBeVisible();
    await expect(
      deliverBench(page).getByRole("heading", { level: 2, name: "Chapters" }),
    ).toBeFocused();
    await expectPageAxeClean(page);

    // Esc on bench h2 returns to landing and keeps the Chapters row focused.
    await page.keyboard.press("Escape");
    await expect(nav).toBeVisible();
    await expect(deliverBench(page)).toHaveCount(0);
    await expect(deliverRow(page, "Chapters")).toBeFocused();

    // Re-open Chapters, press Backspace / browser Back -> returns to landing.
    await openDeliverOutput(page, "Chapters");
    await page.goBack();
    await expect(nav).toBeVisible();
    await expect(deliverBench(page)).toHaveCount(0);
    await expect(deliverRow(page, "Chapters")).toBeFocused();

    // 4.8a: hardware Back dismisses an open dialog before leaving the Deliver page.
    await openDeliverOutput(page, "Clips");
    await expect(backBtn).toBeVisible();
    await openProjectDialog(page, "palette");
    await expect(
      page.getByRole("combobox", { name: "Search commands" }),
    ).toBeVisible();
    await page.goBack();
    await expect(
      page.getByRole("combobox", { name: "Search commands" }),
    ).toHaveCount(0);
    await expect(
      deliverBench(page).getByRole("heading", { level: 2, name: "Clips" }),
    ).toBeVisible();

    // Tapping the active Deliver tab returns to landing from an open page.
    await stageTab(page, "deliver").click();
    await expect(nav).toBeVisible();
    await expect(deliverBench(page)).toHaveCount(0);
  });
});

test("short landscape viewport folds frame, keeps .dv-dock single row, and switches to list-to-page", async ({
  page,
}) => {
  await page.setViewportSize({ width: 844, height: 390 });
  await withShareableProject(async (projectPath) => {
    await openProject(page, projectPath);
    await goToStage(page, "deliver");

    const deliver = deliverPage(page);
    await expect
      .poll(() =>
        page.evaluate(() =>
          document.documentElement.hasAttribute("data-frame-short"),
        ),
      )
      .toBe(true);
    await expect(
      deliver.getByRole("navigation", { name: "Deliver outputs" }),
    ).toBeVisible();
    await expect(deliverBench(page)).toHaveCount(0);

    const dockBox = await deliver.locator(".dv-dock").boundingBox();
    expect(dockBox).not.toBeNull();
    expect(dockBox!.height).toBeLessThanOrEqual(48);
    await expectNoHorizontalScroll(page);
  });
});

test("desktop wide <-> narrow < 50rem preserves person-opened output and clean history", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  await withShareableProject(async (projectPath) => {
    await openProject(page, projectPath);
    await goToStage(page, "deliver");

    // Default auto-opened Episode file in wide mode returns to landing when narrowed.
    await expect(
      deliverBench(page).getByRole("heading", {
        level: 2,
        name: "Episode file",
      }),
    ).toBeVisible();
    await page.setViewportSize({ width: 640, height: 800 });
    await expect(deliverBench(page)).toHaveCount(0);
    await expect(
      deliverPage(page).getByRole("navigation", { name: "Deliver outputs" }),
    ).toBeVisible();

    // Widen, explicitly open Clips, then narrow -> stays on Clips page with Back button.
    await page.setViewportSize({ width: 1280, height: 800 });
    await openDeliverOutput(page, "Clips");
    await page.setViewportSize({ width: 640, height: 800 });
    await expect(
      deliverPage(page).getByRole("button", { name: "Back to Deliver" }),
    ).toBeVisible();
    await expect(
      deliverBench(page).getByRole("heading", { level: 2, name: "Clips" }),
    ).toBeVisible();

    // Return to wide -> restores wide side-by-side and cleans up deliver-page history marker.
    await page.setViewportSize({ width: 1280, height: 800 });
    await expect(
      deliverPage(page).getByRole("button", { name: "Back to Deliver" }),
    ).toHaveCount(0);
    await expect
      .poll(() => page.evaluate(() => window.history.state?.sharecut ?? null))
      .toBeNull();
    await expect(
      deliverBench(page).getByRole("heading", { level: 2, name: "Clips" }),
    ).toBeVisible();

    // Narrow again and press browser Back -> single back returns cleanly to landing (no duplicate entries).
    await page.setViewportSize({ width: 640, height: 800 });
    await expect(
      deliverPage(page).getByRole("button", { name: "Back to Deliver" }),
    ).toBeVisible();
    await page.goBack();
    await expect(deliverBench(page)).toHaveCount(0);
    await expect(
      deliverPage(page).getByRole("navigation", { name: "Deliver outputs" }),
    ).toBeVisible();
  });
});

test("phone 200% text list-to-page keeps zero horizontal overflow across landing and output pages", async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await withShareableProject(async (projectPath) => {
    await openProject(page, projectPath);
    await goToStage(page, "deliver");
    await setRootFontSize(page, 32);
    await expectNoHorizontalScroll(page);

    // Verify landing scroll position survives opening a sub-page and backing out.
    const landing = page.locator(".dv-page--landing");
    const scrolled = await landing.evaluate((el) => {
      const target = Math.max(
        0,
        Math.floor((el.scrollHeight - el.clientHeight) / 2),
      );
      el.scrollTop = target;
      el.dispatchEvent(new Event("scroll"));
      return el.scrollTop;
    });
    expect(scrolled).toBeGreaterThan(0);

    await openDeliverOutput(page, "Episode file");
    await expect(
      deliverPage(page).getByRole("button", { name: "Back to Deliver" }),
    ).toBeVisible();
    await expectNoHorizontalScroll(page);

    await page.getByRole("button", { name: "Back to Deliver" }).click();
    await expect(landing).toBeVisible();
    await expect
      .poll(() => landing.evaluate((el) => el.scrollTop))
      .toBe(scrolled);
  });
});

test("phone 200% text: a failure message that has to scroll is a keyboard stop and passes axe", async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.addInitScript(() => {
    Object.defineProperty(navigator, "clipboard", {
      value: { writeText: () => Promise.reject(new Error("denied")) },
    });
  });
  await withShareableProject(async (projectPath) => {
    await openProject(page, projectPath);
    await goToStage(page, "deliver");
    await setRootFontSize(page, 32);
    await page.getByRole("button", { name: "Copy notes", exact: true }).click();
    const message = page.getByRole("group", { name: /^Could not copy notes/ });
    await expect(message).toHaveAttribute("tabindex", "0");
    await message.focus();
    await expect(message).toBeFocused();
    await expectPageAxeClean(page);
    await page.keyboard.press("End");
    await expect
      .poll(() => message.evaluate((el) => el.scrollTop))
      .toBeGreaterThan(0);
    await page.keyboard.press("Home");
    await expect.poll(() => message.evaluate((el) => el.scrollTop)).toBe(0);
    await page.keyboard.press("ArrowDown");
    await expect
      .poll(() => message.evaluate((el) => el.scrollTop))
      .toBeGreaterThan(0);
  });
});

test("wide Edit chapter Inspector Open in Deliver shows ‹ Back to Edit and returns to Edit", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  await withShareableProject(async (projectPath) => {
    await openProject(page, projectPath);
    await goToStage(page, "deliver");

    // Add a chapter from Deliver, switch back to Edit, open Inspector, and deep-link back.
    await openDeliverOutput(page, "Chapters");
    await page.getByRole("button", { name: "Add at playhead" }).click();
    const titleInput = page.locator(".dv-chapter-title").first();
    await expect(titleInput).toBeFocused();
    await titleInput.fill("Deep link test");
    await titleInput.press("Enter");

    await goToStage(page, "edit");
    const hit = page.locator('[data-hit-kind="chapter"]').first();
    await expect(hit).toBeVisible();
    await hit.click();
    await page.getByRole("button", { name: "Inspect" }).click();
    await page.getByRole("button", { name: "Open in Deliver" }).click();

    await expect(
      deliverBench(page).getByRole("heading", { level: 2, name: "Chapters" }),
    ).toBeVisible();
    const backChip = deliverBench(page).getByRole("button", {
      name: "Back to Edit",
    });
    await expect(backChip).toBeVisible();
    await expect(backChip).toHaveText("‹ Back to Edit");
    await backChip.click();
    await expect(page.locator('[data-stage="edit"]')).toBeVisible();
  });
});
