import fs from "node:fs";
import path from "node:path";
import { expect, type Page, test } from "@playwright/test";
import { e2eProjectPath } from "./env";
import {
  createRelocatedE2eProject,
  removeRelocatedE2eProject,
} from "./liveProject";
import { switchE2eProject, withShareableProject } from "./shareableProject";
import {
  createReviewShare,
  openGuestShare,
  openHostShare,
} from "./shareNavigation";
import { openProject, phone } from "./stageNav";
import {
  openScript,
  SCRIPT_SELECTED,
  SCRIPT_WORD,
  servePendingEditsCleared,
} from "./transcriptEdit";
import { withBrowserPages } from "./twoBrowserPages";

const PROOF_DIR = process.env.UI_PROOF_DIR;

async function proof(page: Page, name: string): Promise<void> {
  if (!PROOF_DIR) return;
  fs.mkdirSync(PROOF_DIR, { recursive: true });
  await page.screenshot({ path: path.join(PROOF_DIR, `${name}.png`) });
}

const dock = (page: Page) =>
  page.getByRole("toolbar", { name: "Edit actions" });
const select = (page: Page) =>
  dock(page).getByRole("button", { name: "Select", exact: true });

test.describe("on a host project", () => {
  let projectPath: string;
  let workspaceDir: string;

  test.beforeEach(async () => {
    const fixture = createRelocatedE2eProject("sharecut-e2e-select-word-");
    projectPath = fixture.projectPath;
    workspaceDir = fixture.workspaceDir;
    await switchE2eProject(projectPath);
  });

  test.afterEach(async () => {
    await switchE2eProject(e2eProjectPath);
    if (workspaceDir) removeRelocatedE2eProject(workspaceDir);
  });

  for (const viewport of [
    { width: 320, height: 640 },
    { width: 390, height: 844 },
  ]) {
    test.describe(`at ${viewport.width}px with touch`, () => {
      test.use({ viewport, hasTouch: true });

      test("a tapped word can be selected from the dock", async ({ page }) => {
        await servePendingEditsCleared(page);
        await openProject(page, projectPath);
        await phone.showText(page);
        await openScript(page);
        await expect(select(page)).toHaveCount(0);
        await page.locator(SCRIPT_WORD).nth(2).tap();
        await expect(page.locator(SCRIPT_SELECTED)).toHaveCount(0);
        await expect(select(page)).toBeInViewport();
        await proof(page, `phone-${viewport.width}-tapped`);
        await select(page).tap();
        await expect(page.locator(SCRIPT_SELECTED)).toHaveCount(1);
        await expect(select(page)).toHaveCount(0);
        await expect(
          dock(page).getByRole("button", { name: /^Hear/ }),
        ).toBeInViewport();
        await expect(
          dock(page).getByRole("button", { name: /^Cut/ }),
        ).toBeInViewport();
        await proof(page, `phone-${viewport.width}-selected`);
        const fix = dock(page).getByRole("button", { name: /^Fix text/ });
        if ((await fix.count()) === 0) {
          await dock(page).getByRole("button", { name: /^More/ }).tap();
        }
        await expect(
          page.getByText("Fix text", { exact: true }).last(),
        ).toBeVisible();
        await proof(page, `phone-${viewport.width}-fix-text`);
      });
    });
  }

  test("desktop turn times show without a hover", async ({ page }) => {
    await servePendingEditsCleared(page);
    await openProject(page, projectPath);
    await openScript(page);
    await page.mouse.move(0, 0);
    const time = page.locator(".sys-script-time").first();
    await expect(time).toHaveCSS("opacity", "1");
    await expect(time).toBeInViewport();
    await proof(page, "desktop-turn-times");
  });
});

test("a Viewer link on a phone offers no Select after a tap", async ({
  browser,
}) => {
  await withShareableProject(async (projectPath) => {
    await withBrowserPages(
      browser,
      [
        {},
        {
          viewport: { width: 390, height: 844 },
          isMobile: true,
          hasTouch: true,
        },
      ],
      async ([host, guest]) => {
        await openHostShare(host, projectPath);
        const token = await createReviewShare(host, projectPath, "viewer");
        await openGuestShare(guest, token);
        const word = guest.locator(SCRIPT_WORD).nth(2);
        await word.tap();
        await expect(word).toHaveAttribute("aria-current", "true");
        await expect(
          guest.getByRole("button", { name: "Select", exact: true }),
        ).toHaveCount(0);
        await proof(guest, "viewer-phone-tapped");
      },
    );
  });
});
