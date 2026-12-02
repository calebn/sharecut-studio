import { expect, type Page, test } from "@playwright/test";
import { expectSurfaceAxeClean } from "./axe";
import { dismissSetupCard, expectHome, SETUP_DISMISSED_KEY } from "./home";
import { expectNoHorizontalScroll, mockBootstrap } from "./modelsMock";
import { setRootFontSize } from "./rootFontSize";

const WAITING = {
  path: "/tmp/sharecut-e2e-home-setup-line/rosa/episode.sharecut",
  name: "Rosa and Maya",
  opened_at: "2026-10-27T10:00:00Z",
  edited_at: "2026-10-27T10:00:00Z",
  duration_sec: 3130,
  stage: "prepare",
  chip: { text: "Waiting for setup", state: "needs-you" },
  peaks: [],
  folder_missing: false,
};

const LINE = "1 episode is waiting for setup.";

async function mockRecents(page: Page, projects: object[]): Promise<void> {
  await page.route(
    (url) => url.pathname === "/api/projects/recent",
    (route) => route.fulfill({ json: { projects } }),
  );
}

async function openDismissedHome(
  page: Page,
  theme: "light" | "dark",
): Promise<void> {
  await page.emulateMedia({ colorScheme: theme });
  await mockBootstrap(page);
  await mockRecents(page, [WAITING]);
  await dismissSetupCard(page);
  await page.goto("/?home=1");
  await expectHome(page);
  await expect(page.getByText(LINE)).toBeVisible();
}

async function notNow(page: Page): Promise<void> {
  await page.getByRole("button", { name: "More about setup" }).click();
  await page.getByRole("menuitem", { name: "Not now" }).click();
}

async function showSetupThenNotNowAgain(page: Page): Promise<void> {
  const show = page.getByRole("button", { name: "Show setup" });
  await show.click();
  await expect(page.getByRole("button", { name: "Get ready" })).toBeFocused();
  await expect(page.getByText(LINE)).toHaveCount(0);
  expect(
    await page.evaluate(
      (key) => window.sessionStorage.getItem(key),
      SETUP_DISMISSED_KEY,
    ),
  ).toBeNull();
  await notNow(page);
  await expect(show).toBeFocused();
  expect(
    await page.evaluate(
      (key) => window.sessionStorage.getItem(key),
      SETUP_DISMISSED_KEY,
    ),
  ).toBe("1");
}

test.describe("Home waiting-for-setup line on a phone", () => {
  test.use({
    viewport: { width: 390, height: 844 },
    isMobile: true,
    hasTouch: true,
  });

  test("Show setup brings the Setup card back and Not now returns to the line", async ({
    page,
  }) => {
    await openDismissedHome(page, "dark");
    const show = page.getByRole("button", { name: "Show setup" });
    await expect(show).toHaveAccessibleDescription(LINE);
    const box = (await show.boundingBox())!;
    expect(box.height).toBeGreaterThanOrEqual(43.5);
    await expectNoHorizontalScroll(page);
    await expectSurfaceAxeClean(page, ".sys-setup-next");
    await showSetupThenNotNowAgain(page);
    await showSetupThenNotNowAgain(page);
  });

  test("the line wraps at a 200% root and the card still returns", async ({
    page,
  }) => {
    await openDismissedHome(page, "light");
    await setRootFontSize(page, 32);
    await expectNoHorizontalScroll(page);
    const line = page.locator(".sys-setup-next");
    const box = (await line.boundingBox())!;
    expect(box.x).toBeGreaterThanOrEqual(0);
    expect(box.x + box.width).toBeLessThanOrEqual(390);
    await expectSurfaceAxeClean(page, ".sys-setup-next");
    await page.getByRole("button", { name: "Show setup" }).click();
    await expect(page.getByRole("button", { name: "Get ready" })).toBeFocused();
  });

  test("the line sits between the Setup slot and Recent", async ({ page }) => {
    await openDismissedHome(page, "light");
    const order = await page.evaluate(() => {
      const main = document.querySelector(".sys-home-main")!;
      return [...main.children].map((el) => el.className);
    });
    expect(order.indexOf("sys-setup-next")).toBeGreaterThanOrEqual(0);
    expect(order.indexOf("sys-setup-next")).toBeLessThan(
      order.indexOf("sys-home-recent"),
    );
  });
});

test.describe("Home waiting-for-setup line on a laptop", () => {
  test.use({ viewport: { width: 1280, height: 800 } });

  test("shows the line in the light theme and reopens the card", async ({
    page,
  }) => {
    await openDismissedHome(page, "light");
    await expectNoHorizontalScroll(page);
    await expectSurfaceAxeClean(page, ".sys-setup-next");
    await showSetupThenNotNowAgain(page);
    await showSetupThenNotNowAgain(page);
  });

  test("shows the line in the dark theme", async ({ page }) => {
    await openDismissedHome(page, "dark");
    await expectSurfaceAxeClean(page, ".sys-setup-next");
  });

  test("Tab reaches Show setup after the tiles and before Recent", async ({
    page,
  }) => {
    await openDismissedHome(page, "light");
    await page.locator(".sys-start--record").focus();
    await page.keyboard.press("Tab");
    await expect(
      page.getByRole("button", { name: "Show setup" }),
    ).toBeFocused();
  });

  test("a dismissed Home with no waiting episode shows no line", async ({
    page,
  }) => {
    await mockBootstrap(page);
    await mockRecents(page, [
      { ...WAITING, chip: { text: "Review 6", state: "needs-you" } },
    ]);
    await dismissSetupCard(page);
    await page.goto("/?home=1");
    await expectHome(page);
    await expect(
      page.getByRole("list", { name: "Recent episodes" }),
    ).toBeVisible();
    await expect(page.getByText(/waiting for setup\./)).toHaveCount(0);
  });
});
