import { expect, type Page, test } from "@playwright/test";
import { e2eProjectPath } from "./env";
import {
  createRelocatedE2eProject,
  removeRelocatedE2eProject,
} from "./liveProject";
import { switchE2eProject } from "./shareableProject";
import { openProject } from "./stageNav";
import { withAppearance } from "./theme";
import {
  openScript,
  SCRIPT_SELECTED,
  SCRIPT_WORD,
  selectWord,
  servePendingEditsCleared,
} from "./transcriptEdit";

let projectPath: string;
let workspaceDir: string;

test.beforeEach(async () => {
  const fixture = createRelocatedE2eProject("sharecut-e2e-caret-delete-");
  projectPath = fixture.projectPath;
  workspaceDir = fixture.workspaceDir;
  await switchE2eProject(projectPath);
});

test.afterEach(async () => {
  await switchE2eProject(e2eProjectPath);
  if (workspaceDir) removeRelocatedE2eProject(workspaceDir);
});

async function openWords(page: Page) {
  await servePendingEditsCleared(page);
  await openProject(page, projectPath);
  const body = await openScript(page);
  const words = body.locator(SCRIPT_WORD);
  return { body, words, pills: body.locator(".sys-script-pill") };
}

test("a click places a caret and selects nothing", async ({ page }) => {
  const { body, words } = await openWords(page);
  await words.nth(3).click();
  await expect(body.locator(".sys-script-caret")).toHaveCount(1);
  await expect(page.locator(SCRIPT_SELECTED)).toHaveCount(0);
  await expect(page.locator(".ui-toast-message")).toHaveCount(0);
});

test("a double-click selects the word", async ({ page }) => {
  const { words } = await openWords(page);
  await selectWord(page, words.nth(3));
  await expect(page.locator(SCRIPT_SELECTED)).toHaveCount(1);
  await expect(page.locator(SCRIPT_SELECTED)).toHaveText(
    (await words.nth(3).innerText()).trim(),
  );
});

test("Backspace with a caret cuts the word before it, and Undo brings it back", async ({
  page,
}, testInfo) => {
  const { words, pills } = await openWords(page);
  const before = (await words.nth(2).innerText()).trim();
  await words.nth(3).click();
  await page.keyboard.press("Backspace");
  const toast = page.locator(".ui-toast-message");
  await expect(toast).toContainText(before);
  await expect(pills.first()).toBeVisible();
  await testInfo.attach("caret-delete", {
    body: await page.screenshot(),
    contentType: "image/png",
  });
  await page
    .locator(".ui-toast")
    .getByRole("button", { name: "Undo", exact: true })
    .click();
  await expect(pills).toHaveCount(0);
  await expect(words.nth(2)).toHaveText(before);
});

test("Backspace twice cuts two words", async ({ page }) => {
  const { words, pills } = await openWords(page);
  const total = await words.count();
  await words.nth(5).click();
  await page.keyboard.press("Backspace");
  await expect(words).toHaveCount(total - 1);
  await expect(pills).toHaveCount(1);
  await page.keyboard.press("Backspace");
  await expect(words).toHaveCount(total - 2);
  await expect(pills).toHaveCount(2);
});

test("three immediate Backspaces cut three words, and each Undo restores one", async ({
  page,
}) => {
  test.setTimeout(180_000);
  const { words } = await openWords(page);
  const total = await words.count();
  await words.nth(5).click();
  await page.keyboard.press("Backspace");
  await page.keyboard.press("Backspace");
  await page.keyboard.press("Backspace");
  await expect(words).toHaveCount(total - 3, { timeout: 60_000 });
  const undo = page
    .getByRole("banner")
    .getByRole("button", { name: "Undo", exact: true });
  for (const restored of [total - 2, total - 1, total]) {
    await undo.click();
    await expect(words).toHaveCount(restored, { timeout: 30_000 });
  }
});

test("Backspace after a click on the ruler cuts nothing in the Script", async ({
  page,
}) => {
  const { words, pills } = await openWords(page);
  await words.nth(3).click();
  await page.getByRole("slider", { name: "Timeline position" }).click();
  await page.keyboard.press("Backspace");
  await expect(pills).toHaveCount(0);
});

for (const { cell: viewport, theme } of withAppearance([
  { width: 1440, height: 900 },
  { width: 1024, height: 700 },
])) {
  test.describe(`the caret at ${viewport.width} wide`, () => {
    test.use({ viewport, colorScheme: theme });

    test(`shows beside the clicked word with no action bar in ${theme}`, async ({
      page,
    }, testInfo) => {
      const { body, words } = await openWords(page);
      await words.nth(3).click();
      await expect(body.locator(".sys-script-caret[data-own]")).toHaveCount(1);
      await expect(
        page.getByRole("toolbar", { name: "Selection actions" }),
      ).toHaveCount(0);
      await testInfo.attach(`caret-${theme}`, {
        body: await page.screenshot(),
        contentType: "image/png",
      });
    });
  });
}
