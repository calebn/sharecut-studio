import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { expect, test } from "@playwright/test";
import { registerE2eCleanupWorkspace } from "./cleanupManifest";
import { assertDisposableE2eProject, e2eProjectPath } from "./env";
import { createEpisodeFromHome, openHome } from "./home";
import { switchE2eProject, withShareableProject } from "./shareableProject";
import { goToStage, openProject, runPaletteCommand } from "./stageNav";

test("new project stays fresh without an audio error on desktop and phone", async ({
  page,
}) => {
  assertDisposableE2eProject(e2eProjectPath);
  const workspaceDir = fs.mkdtempSync(
    path.join(os.tmpdir(), "sharecut-e2e-fresh-"),
  );
  let registered = false;
  try {
    registered = registerE2eCleanupWorkspace(workspaceDir);
    if (!registered) {
      throw new Error("E2E workspace cleanup registration unavailable");
    }
    await openHome(page);
    await createEpisodeFromHome(page, { name: "Fresh QA", workspaceDir });

    const audioError = page.locator(".sys-player-pill", {
      hasText: "Audio error",
    });
    await expect(page.getByRole("heading", { name: "Fresh QA" })).toBeVisible();
    await expect(audioError).toHaveCount(0);

    // The Record tile lands on the Record stage, makes the first room and opens
    // Invite at Record links; close it, the player lives on Edit.
    const invite = page.getByRole("dialog", { name: "Invite" });
    await expect(invite).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(invite).toHaveCount(0);
    await goToStage(page, "edit");
    const main = page.getByRole("main", { name: "Edit" });
    await expect(
      main.getByRole("button", { name: /^Import audio/ }),
    ).toBeVisible();
    await expect(main.getByRole("button", { name: /^Record/ })).toBeVisible();
    await expect(
      page.getByRole("button", { name: "Play", exact: true }),
    ).toHaveCount(0);
    await expect(page.getByRole("group", { name: "Player" })).toHaveCount(0);
    await expect(page.getByRole("region", { name: "Script" })).toHaveCount(0);
    await page.keyboard.press("Space");
    await expect(
      page.getByRole("button", { name: "Pause", exact: true }),
    ).toHaveCount(0);
    await expect(audioError).toHaveCount(0);

    await runPaletteCommand(page, "New track");
    await expect(audioError).toHaveCount(0);
    const play = page.getByRole("button", { name: "Play", exact: true });
    await expect(play).toBeVisible();
    const player = page.getByRole("group", { name: "Player" });
    const clock = player.locator(".sys-player-time");
    await expect(clock).toHaveAccessibleName(/^00:00\.000\. Go to time$/);
    await expect(player.locator(".sys-player-total")).toHaveCount(0);

    await page.setViewportSize({ width: 390, height: 844 });
    await expect(page.locator(".stage-frame-player")).toBeVisible();
    await expect(clock).toHaveAccessibleName(/^00:00\.000\. Expand player$/);
    await expect(player.locator(".sys-player-total")).toHaveCount(0);
    await expect(page.getByText("Mix out of date")).toHaveCount(0);
    await expect(audioError).toHaveCount(0);
  } finally {
    try {
      await page.close();
    } finally {
      try {
        await switchE2eProject(e2eProjectPath);
      } finally {
        if (!registered) {
          fs.rmSync(workspaceDir, { recursive: true, force: true });
        }
      }
    }
  }
});

test("switching to Record with no active room receives 204 and logs zero errors", async ({
  page,
}) => {
  await withShareableProject(async (projectPath) => {
    const failedResponses: string[] = [];
    const consoleErrors: string[] = [];
    const pageErrors: string[] = [];
    const recordStateStatuses: number[] = [];

    page.on("response", (response) => {
      if (new URL(response.url()).pathname === "/api/record/state") {
        recordStateStatuses.push(response.status());
      }
      if (response.status() >= 400) {
        failedResponses.push(`${response.status()} ${response.url()}`);
      }
    });
    page.on("console", (message) => {
      if (message.type() === "error") {
        consoleErrors.push(message.text());
      }
    });
    page.on("pageerror", (error) => {
      pageErrors.push(error.message);
    });

    await openProject(page, projectPath, { stage: "edit" });
    await goToStage(page, "record");

    await expect(
      page.getByRole("button", { name: "Create record room" }),
    ).toBeVisible();
    await expect(page.getByText("No record room yet")).toBeVisible();
    expect(recordStateStatuses.length).toBeGreaterThanOrEqual(1);
    expect(recordStateStatuses.every((status) => status === 204)).toBe(true);
    expect(failedResponses).toEqual([]);
    expect(consoleErrors).toEqual([]);
    expect(pageErrors).toEqual([]);
  });
});
