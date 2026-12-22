import { expect, test } from "@playwright/test";
import { openSuggestedPendingEdit } from "./pendingEdit";
import { openPhoneTimeline, rememberInspectorDetent } from "./phoneTimeline";
import { setRootFontSize } from "./rootFontSize";
import { withShareableProject } from "./shareableProject";
import {
  goToStage,
  inspectSelection,
  openProject,
  runPaletteCommand,
} from "./stageNav";

test("keeps desktop feedback above the Player with a long note in the side composer", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await withShareableProject(async (projectPath) => {
    await openSuggestedPendingEdit(page, projectPath);
    await expect(page.getByRole("dialog", { name: "Inspector" })).toBeVisible();
    await expect(page.locator("input:focus, textarea:focus")).toHaveCount(0);
    const composer = page.locator(".edit-ask .sys-composer");
    await composer.scrollIntoViewIfNeeded();
    const textarea = composer.getByRole("textbox", { name: "Your question" });
    const before = await textarea.boundingBox();
    if (!before) throw new Error("The composer field must be visible");
    await textarea.fill(
      ["one", "two", "three", "four", "five", "six"].join("\n"),
    );
    // The system Composer cannot be dragged taller; long text scrolls inside it.
    await expect
      .poll(async () => (await textarea.boundingBox())?.height)
      .toBe(before.height);
    await textarea.evaluate((el) => el.blur());
    await page.route("**/api/pipeline/render-preview", (route) =>
      route.fulfill({
        status: 400,
        contentType: "application/json",
        body: JSON.stringify({ detail: "Bad request" }),
      }),
    );
    await runPaletteCommand(page, "Refresh mix");
    const toast = page.locator(".ui-toast-region--app .ui-toast");
    await expect(toast).toBeVisible();
    // The card reaches over the timeline's corner buttons, which sit just above
    // the Player, so it rests the same gap above them instead.
    const corner = page.locator(".edit-timeline-col > .edit-corner");
    await expect
      .poll(
        async () => {
          const card = await toast.boundingBox();
          const buttons = await corner.boundingBox();
          return card && buttons
            ? Math.abs(card.y + card.height - (buttons.y - 8))
            : Infinity;
        },
        { timeout: 3_000 },
      )
      .toBeLessThan(1);
    const card = await toast.boundingBox();
    const field = await composer.boundingBox();
    const buttons = await corner.boundingBox();
    const player = await page.locator(".stage-frame-player").boundingBox();
    expect(card).not.toBeNull();
    expect(field).not.toBeNull();
    if (!card || !field || !buttons || !player)
      throw new Error("Feedback and the side composer must remain visible");
    expect(card.x < buttons.x + buttons.width).toBe(true);
    expect(card.x + card.width > buttons.x).toBe(true);
    expect(buttons.y + buttons.height).toBeLessThanOrEqual(player.y);
    // The Inspector card holds the composer at the left of the stage, so the
    // feedback may sit on either side of it; it must clear it horizontally.
    expect(
      card.x + card.width <= field.x || card.x >= field.x + field.width,
    ).toBe(true);
    const overlapWidth = Math.max(
      0,
      Math.min(card.x + card.width, field.x + field.width) -
        Math.max(card.x, field.x),
    );
    const overlapHeight = Math.max(
      0,
      Math.min(card.y + card.height, field.y + field.height) -
        Math.max(card.y, field.y),
    );
    expect(overlapWidth * overlapHeight).toBe(0);
  });
});

for (const cell of [
  { name: "desktop", width: 1280, height: 800, rootPx: 16, touch: false },
  {
    name: "phone large text",
    width: 390,
    height: 844,
    rootPx: 32,
    touch: true,
  },
] as const) {
  test(`keeps the Edit chapter inspector inline refusal clear of an Undo toast (${cell.name})`, async ({
    page,
  }) => {
    await page.setViewportSize({ width: cell.width, height: cell.height });
    await withShareableProject(async (projectPath) => {
      if (cell.touch) await rememberInspectorDetent(page, "full");
      await openProject(page, projectPath);
      await setRootFontSize(page, cell.rootPx);
      await goToStage(page, "edit");
      if (cell.touch) await openPhoneTimeline(page);

      // Add a chapter via Shift+C so a live Undo toast docks at the bottom.
      await page.keyboard.press("Shift+C");
      const toast = page.locator(".ui-toast-region--app .ui-toast");
      await expect(toast).toBeVisible();
      await expect(toast.getByRole("button", { name: "Undo" })).toBeVisible();

      // Open a chapter inspector and trigger an inline empty-title refusal.
      await page
        .getByRole("button", { name: /^Chapter / })
        .first()
        .click();
      await inspectSelection(page);
      const inspector = page.getByRole("dialog", { name: "Inspector" });
      await expect(inspector).toBeVisible();
      const titleInput = inspector.getByRole("textbox", { name: "Title" });
      await titleInput.fill("");
      await titleInput.press("Enter");
      const refusal = inspector.locator('[data-row="refused"]');
      await expect(refusal).toBeVisible();
      await refusal.scrollIntoViewIfNeeded();

      // Wait for toastDock RAF layout and verify refusal hit samples are uncovered.
      await expect
        .poll(
          () =>
            refusal.evaluate((el) => {
              const rect = el.getBoundingClientRect();
              const toastEl = document.querySelector(
                ".ui-toast-region--app .ui-toast",
              );
              if (!toastEl || rect.width === 0 || rect.height === 0) {
                return ["missing"];
              }
              const xs = [0.2, 0.5, 0.8].map((f) => rect.left + rect.width * f);
              const ys = [0.3, 0.7].map((f) => rect.top + rect.height * f);
              const hits: string[] = [];
              for (const x of xs) {
                for (const y of ys) {
                  const hit = document.elementFromPoint(x, y);
                  if (!hit || toastEl.contains(hit) || !el.contains(hit)) {
                    hits.push(`${Math.round(x)},${Math.round(y)}`);
                  }
                }
              }
              return hits;
            }),
          { timeout: 5_000 },
        )
        .toEqual([]);

      if (cell.touch) {
        await toast.getByRole("button", { name: "Dismiss" }).click();
        await expect(toast).toBeHidden();
        const resting = await inspector.evaluate((dialog) => {
          const scroll = dialog.querySelector(".sys-inspector-scroll");
          if (!scroll) return null;
          const styles = getComputedStyle(scroll);
          return {
            paddingBottom: Number.parseFloat(styles.paddingBlockEnd),
            scrollPaddingBottom: styles.scrollPaddingBlockEnd,
          };
        });
        expect(resting).not.toBeNull();
        expect(resting!.paddingBottom).toBeGreaterThanOrEqual(4);
        expect(resting!.scrollPaddingBottom).not.toBe("auto");
      }
    });
  });
}
