import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { expect, type Page, test } from "@playwright/test";
import { registerE2eCleanupWorkspace } from "./cleanupManifest";
import { removeRelocatedE2eProject } from "./liveProject";
import { withShareableProject } from "./shareableProject";
import { openHostShare } from "./shareNavigation";
import { openProjectMenuItem } from "./stageNav";

async function withMoveDestination(
  run: (destination: string) => Promise<void>,
): Promise<void> {
  const rawDestination = fs.mkdtempSync(
    path.join(os.tmpdir(), "sharecut-e2e-move-"),
  );
  registerE2eCleanupWorkspace(rawDestination);
  const destination = fs.realpathSync(rawDestination);
  try {
    await run(destination);
  } finally {
    removeRelocatedE2eProject(rawDestination);
  }
}

function trackServerErrors(page: Page): number[] {
  const statuses: number[] = [];
  page.on("response", (response) => {
    if (response.status() >= 500) {
      statuses.push(response.status());
    }
  });
  return statuses;
}

async function openMoveSettings(page: Page, projectPath: string) {
  await openHostShare(page, projectPath);
  await page.evaluate(() => {
    (window as Window & { isTauri?: boolean }).isTauri = true;
  });
  await openProjectMenuItem(page, "Settings…");
  return page.getByRole("dialog", { name: "Settings" });
}

test("Settings explains a bad folder picker response before attempting a move", async ({
  page,
}) => {
  await withShareableProject(async (projectPath) => {
    let moves = 0;
    await page.route("**/api/project/move", (route) => {
      moves++;
      return route.abort();
    });
    await page.route("**/api/project/pick-folder", (route) =>
      route.fulfill({ json: { malformed: true } }),
    );
    const sheet = await openMoveSettings(page, projectPath);
    await sheet.getByRole("button", { name: "Move…" }).click();
    await expect(
      sheet.getByText(
        "Couldn't open the selected folder. The move hasn't started. Try Move again.",
      ),
    ).toBeVisible();
    expect(moves).toBe(0);
    expect(fs.existsSync(projectPath)).toBe(true);
  });
});

test("Settings asks the host to check the destination after a move response is lost", async ({
  page,
}) => {
  await withMoveDestination(async (destination) => {
    const serverErrors = trackServerErrors(page);
    await withShareableProject(async (projectPath) => {
      await page.route("**/api/project/pick-folder", (route) =>
        route.fulfill({ json: { folder: destination } }),
      );
      let releaseResponse!: () => void;
      const holdResponse = new Promise<void>((resolve) => {
        releaseResponse = resolve;
      });
      await page.route("**/api/project/move", async (route) => {
        const response = await route.fetch({ maxRetries: 0 });
        expect(response.ok(), await response.text()).toBe(true);
        await holdResponse;
        await route.abort("connectionreset");
      });
      const sheet = await openMoveSettings(page, projectPath);
      const move = sheet.getByRole("button", { name: /mov(e|ing)…/i });
      const reveal = sheet.getByRole("button", { name: "Reveal in folder" });
      try {
        await move.click();
        await expect(move).toHaveAccessibleName("Moving…");
        await expect(move).toHaveAttribute("aria-busy", "true");
        await expect(reveal).toBeDisabled();
        await expect(reveal).not.toHaveAttribute("aria-busy");
      } finally {
        releaseResponse();
      }
      const reload = sheet.getByRole("button", { name: "Reload and check" });
      await expect(reload).toBeVisible();
      await expect(sheet.getByText(/The move may have finished/)).toBeVisible();
      await expect(
        sheet.getByText(`a subfolder of ${destination}`),
      ).toBeVisible();
      await expect(move).toHaveCount(0);
      await expect(reveal).toHaveCount(0);
      const field = sheet.getByRole("spinbutton", {
        name: "Longest automatic join fade",
      });
      await expect(field).toHaveAttribute("aria-valuenow", /\d+/);
      await field.press("ArrowUp");
      await expect(
        sheet.getByText(
          "Studio couldn't confirm the move. Reload to check where the episode is, then try the edit again.",
        ),
      ).toBeVisible();
      expect(fs.existsSync(projectPath)).toBe(false);
      const moved = path.join(
        destination,
        path.basename(path.dirname(projectPath)),
        path.basename(projectPath),
      );
      expect(fs.existsSync(moved)).toBe(true);
      await reload.click();
      await expect(
        page.getByRole("heading", {
          name: "This episode isn't open on this computer",
        }),
      ).toBeVisible();
      await page.getByRole("button", { name: /^Open / }).click();
      await expect(page).toHaveURL(
        (url) => url.searchParams.get("project") === moved,
      );
      await expect(page.locator(".stage-frame")).toBeVisible();
      expect(serverErrors).toEqual([]);
    });
  });
});

test("Settings opens the confirmed destination after the browser stays on the old page", async ({
  page,
}) => {
  await withMoveDestination(async (destination) => {
    const serverErrors = trackServerErrors(page);
    await withShareableProject(async (projectPath) => {
      const movedPath = path.join(
        destination,
        path.basename(path.dirname(projectPath)),
        path.basename(projectPath),
      );
      await page.route("**/api/project/pick-folder", (route) =>
        route.fulfill({ json: { folder: destination } }),
      );
      let moves = 0;
      let oldEdits = 0;
      page.on("request", (request) => {
        const url = new URL(request.url());
        if (url.pathname === "/api/project/move") moves++;
        if (
          url.pathname === "/api/document/command" &&
          url.searchParams.get("path") === projectPath
        ) {
          oldEdits++;
        }
      });

      const sheet = await openMoveSettings(page, projectPath);
      const originalUrl = page.url();
      await page.evaluate(() => {
        window.onbeforeunload = (event) => {
          event.preventDefault();
          event.returnValue = true;
          return "Stay on the current episode";
        };
      });
      const stay = page.waitForEvent("dialog").then(async (dialog) => {
        expect(dialog.type()).toBe("beforeunload");
        await dialog.dismiss();
      });
      const moved = page.waitForResponse("**/api/project/move");
      await sheet.getByRole("button", { name: "Move…" }).click();
      expect((await moved).ok()).toBe(true);
      await stay;
      await page.evaluate(() => {
        window.onbeforeunload = null;
      });

      expect(page.url()).toBe(originalUrl);
      expect(fs.existsSync(projectPath)).toBe(false);
      expect(fs.existsSync(movedPath)).toBe(true);
      const reopen = sheet.getByRole("button", { name: "Open episode" });
      await expect(reopen).toBeFocused();
      await expect(
        sheet.locator(`[data-tip="${path.dirname(movedPath)}"]`),
      ).toBeVisible();
      await expect(
        sheet.getByRole("button", { name: /mov(e|ing)…/i }),
      ).toHaveCount(0);
      await expect(
        sheet.getByRole("button", { name: "Reveal in folder" }),
      ).toHaveCount(0);

      const field = sheet.getByRole("spinbutton", {
        name: "Longest automatic join fade",
      });
      await expect(field).toHaveAttribute("aria-valuenow", /\d+/);
      await field.press("ArrowUp");
      await expect(
        sheet.getByText(
          "This episode is moving. Try the edit again after it opens.",
        ),
      ).toBeVisible();
      expect(oldEdits).toBe(0);

      await page.keyboard.press("Escape");
      await expect(sheet).toBeHidden();
      await openProjectMenuItem(page, "Settings…");
      await expect(reopen).toBeFocused();
      const recovered = page.waitForResponse((response) => {
        const url = new URL(response.url());
        return (
          url.pathname === "/api/document/state" &&
          url.searchParams.get("path") === movedPath
        );
      });
      await page.keyboard.press("Enter");
      expect((await recovered).ok()).toBe(true);
      await expect(page).toHaveURL(
        (url) => url.searchParams.get("project") === movedPath,
      );
      await expect(page.locator(".stage-frame")).toBeVisible();
      expect(moves).toBe(1);
      expect(serverErrors).toEqual([]);
    });
  });
});
