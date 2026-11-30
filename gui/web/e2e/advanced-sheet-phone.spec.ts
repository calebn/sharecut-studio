import { expect, type Locator, type Page, test } from "@playwright/test";
import { e2eProjectPath } from "./env";
import { newFinger } from "./finger";
import { openProject } from "./stageNav";

test.use({
  viewport: { width: 390, height: 844 },
  hasTouch: true,
  reducedMotion: "reduce",
});

const FIRST_STEP = "Transcribe each track";

async function openAdvanced(page: Page): Promise<Locator> {
  await openProject(page, e2eProjectPath, { stage: "prepare" });
  await page.getByRole("button", { name: /^Advanced/ }).tap();
  const sheet = page.getByRole("dialog", { name: "Advanced steps" });
  await expect(sheet).toBeVisible();
  return sheet;
}

function grip(sheet: Locator): Locator {
  return sheet.getByRole("slider", { name: "Sheet height" });
}

async function expectDetent(sheet: Locator, detent: "full" | "half") {
  await expect(sheet).toHaveClass(new RegExp(`bottom-sheet--${detent}`));
  await expect(grip(sheet)).toHaveAttribute(
    "aria-valuetext",
    detent === "full" ? "Full height" : "Half height",
  );
}

function row(sheet: Locator, name: string): Locator {
  return sheet.locator(".sys-adv-open", { hasText: name });
}

async function rowsInView(sheet: Locator): Promise<number> {
  return sheet.evaluate((panel) => {
    const body = panel.querySelector(".bottom-sheet-body");
    if (!body) return 0;
    const view = body.getBoundingClientRect();
    return [...panel.querySelectorAll(".sys-adv-open")].filter((node) => {
      const box = node.getBoundingClientRect();
      return box.top >= view.top - 0.5 && box.bottom <= view.bottom + 0.5;
    }).length;
  });
}

async function dragSheet(
  page: Page,
  sheet: Locator,
  finger: Awaited<ReturnType<typeof newFinger>>,
  dy: number,
) {
  const box = (await grip(sheet).boundingBox())!;
  const from = { x: box.x + box.width / 2, y: box.y + box.height / 2 };
  await page.evaluate(() => {
    const w = window as unknown as { lastMove: number };
    w.lastMove = 0;
    addEventListener(
      "pointermove",
      () => (w.lastMove = performance.now()),
      true,
    );
  });
  await finger.down(from);
  await finger.slide({ x: from.x, y: from.y + dy }, 12, 30);
  await expect
    .poll(() =>
      page.evaluate(
        () =>
          performance.now() -
          (window as unknown as { lastMove: number }).lastMove,
      ),
    )
    .toBeGreaterThan(150);
  await finger.up();
}

test("the step list has one heading, named for the dialog", async ({
  page,
}) => {
  const sheet = await openAdvanced(page);
  await expect(
    page.getByRole("dialog", { name: "Advanced steps" }),
  ).toHaveCount(1);
  await expect(sheet.getByRole("heading", { level: 2 })).toHaveCount(1);
  await expect(
    sheet.getByRole("heading", { level: 2, name: "Advanced steps" }),
  ).toHaveCount(1);
  await expect(
    sheet.getByRole("heading", { name: "Advanced steps" }),
  ).toHaveCount(1);
  await expect(sheet.getByRole("heading", { level: 3 }).nth(1)).toBeVisible();
  await expect(
    sheet.getByRole("button", { name: "Close", exact: true }),
  ).toBeFocused();
});

test("the step list opens at full height with at least five of six rows in view", async ({
  page,
}) => {
  const sheet = await openAdvanced(page);
  await expectDetent(sheet, "full");
  await expect(sheet.locator(".sys-adv-open")).toHaveCount(6);
  await expect.poll(() => rowsInView(sheet)).toBeGreaterThanOrEqual(5);
});

test("a step's settings sit at half height and Back returns to the full list with the row focused", async ({
  page,
}) => {
  const sheet = await openAdvanced(page);
  await row(sheet, FIRST_STEP).tap();
  await expectDetent(sheet, "half");
  const detail = sheet.getByRole("heading", { level: 2, name: FIRST_STEP });
  await expect(detail).toBeFocused();
  await expect(detail).toBeInViewport();
  await expect(
    page.getByRole("dialog", { name: "Advanced steps" }),
  ).toHaveCount(1);
  await sheet.getByRole("button", { name: "Back to steps" }).tap();
  await expectDetent(sheet, "full");
  await expect(row(sheet, FIRST_STEP)).toBeFocused();
  await expect(sheet.getByRole("heading", { level: 2 })).toHaveCount(1);
});

test("a height the person picks sticks across the list and a step until the sheet closes", async ({
  page,
  context,
  browserName,
}) => {
  const sheet = await openAdvanced(page);
  const finger = await newFinger(context, page, browserName);
  await dragSheet(page, sheet, finger, 300);
  await expectDetent(sheet, "half");
  await row(sheet, FIRST_STEP).tap();
  await expect(
    sheet.getByRole("heading", { level: 2, name: FIRST_STEP }),
  ).toBeVisible();
  await expectDetent(sheet, "half");
  await sheet.getByRole("button", { name: "Back to steps" }).tap();
  await expect(row(sheet, FIRST_STEP)).toBeFocused();
  await expectDetent(sheet, "half");
  await sheet.getByRole("button", { name: "Close", exact: true }).tap();
  await expect(sheet).toHaveCount(0);
  await page.getByRole("button", { name: /^Advanced/ }).tap();
  const reopened = page.getByRole("dialog", { name: "Advanced steps" });
  await expect(reopened).toBeVisible();
  await expectDetent(reopened, "full");
});

test("expanding a step to full keeps the list and the next step at full", async ({
  page,
}) => {
  const sheet = await openAdvanced(page);
  await row(sheet, FIRST_STEP).tap();
  await expectDetent(sheet, "half");
  await sheet.getByRole("button", { name: "Expand to full height" }).tap();
  await expectDetent(sheet, "full");
  await sheet.getByRole("button", { name: "Back to steps" }).tap();
  await expectDetent(sheet, "full");
  await sheet.locator(".sys-adv-open").nth(1).tap();
  await expect(
    sheet.getByRole("button", { name: "Back to steps" }),
  ).toBeVisible();
  await expectDetent(sheet, "full");
});

test("choosing a step right after a drag leaves no drag styles behind", async ({
  page,
  context,
  browserName,
}) => {
  const sheet = await openAdvanced(page);
  const finger = await newFinger(context, page, browserName);
  await dragSheet(page, sheet, finger, 300);
  await row(sheet, FIRST_STEP).tap();
  await expect(
    sheet.getByRole("button", { name: "Back to steps" }),
  ).toBeVisible();
  await expectDetent(sheet, "half");
  await expect(sheet).not.toHaveAttribute("data-drawer-motion", /.+/);
  expect(await sheet.evaluate((node) => node.style.height)).toBe("");
  expect(await sheet.evaluate((node) => node.style.transform)).toBe("");
});

test("a strip choice does not hide the settings of the step chosen next", async ({
  page,
}) => {
  const sheet = await openAdvanced(page);
  await sheet.getByRole("button", { name: "Collapse to strip" }).tap();
  await expect(grip(sheet)).toHaveAttribute("aria-valuetext", "Strip");
  await row(sheet, FIRST_STEP).press("Enter");
  await expect(
    sheet.getByRole("heading", { level: 2, name: FIRST_STEP }),
  ).toBeAttached();
  await expectDetent(sheet, "half");
});

test.describe("a 320 wide phone", () => {
  test.use({ viewport: { width: 320, height: 640 } });

  test("opens the list at full height with its first rows in view and one heading", async ({
    page,
  }) => {
    const sheet = await openAdvanced(page);
    await expectDetent(sheet, "full");
    await expect(sheet.getByRole("heading", { level: 2 })).toHaveCount(1);
    await expect(row(sheet, FIRST_STEP)).toBeInViewport();
    await expect.poll(() => rowsInView(sheet)).toBeGreaterThanOrEqual(3);
  });
});
