import fs from "node:fs";
import { expect, test } from "@playwright/test";
import { expectPageAxeClean } from "./axe";
import { e2eProjectPath } from "./env";
import { expectFeedback } from "./feedback";
import { createRelocatedE2eProject } from "./liveProject";
import { describeReach, reachFailures } from "./reachability";
import { withShareableProject } from "./shareableProject";
import { openProject, phone, saveStatus } from "./stageNav";
import {
  openScript,
  servePendingEditsCleared,
  withDocumentCommandTypes,
} from "./transcriptEdit";

test("rename a transcript speaker updates all its turns and Undo restores them", async ({
  page,
}) => {
  await servePendingEditsCleared(page);
  await openProject(page, e2eProjectPath);
  const list = await openScript(page);
  const original = list
    .getByRole("button", { name: /, change speaker$/ })
    .first();
  const oldLabel = (await original.innerText()).trim();
  const named = (name: string) =>
    list.getByRole("button", { name: `${name}, change speaker`, exact: true });
  const count = await named(oldLabel).count();
  expect(count).toBeGreaterThan(1);
  await withDocumentCommandTypes(page, async (commands) => {
    await original.click();
    await page
      .getByRole("button", { name: /Fix text/ })
      .first()
      .click();
    const input = page.getByRole("textbox", { name: `Name for ${oldLabel}` });
    await expect(input).toBeFocused();
    await expectPageAxeClean(page, ".sys-popover, .sys-sheet, .sys-script");
    await input.fill("Renamed speaker");
    await input.press("Enter");
    await expect(named("Renamed speaker")).toHaveCount(count);
    await expect
      .poll(() => commands.filter((type) => type === "SetTrackMeta").length)
      .toBe(1);
    await page
      .locator(".sys-header-history")
      .getByRole("button", { name: /^Undo/ })
      .click();
    await expect(named(oldLabel)).toHaveCount(count);
    await expect(named("Renamed speaker")).toHaveCount(0);
  });
});

test("queued speaker save stays visible and reports pending delivery", async ({
  page,
}) => {
  await openProject(page, e2eProjectPath);
  const list = await openScript(page);
  await page.route("**/api/document/command?**", async (route) => {
    if (route.request().postDataJSON()?.type === "SetTrackMeta")
      await route.abort("failed");
    else await route.continue();
  });
  const first = list.getByRole("button", { name: /, change speaker$/ }).first();
  const oldLabel = (await first.innerText()).trim();
  await first.click();
  await page
    .getByRole("button", { name: /Fix text/ })
    .first()
    .click();
  const input = page.getByRole("textbox", { name: `Name for ${oldLabel}` });
  await input.fill("Queued speaker");
  await input.press("Enter");
  await expect(input).toHaveCount(0);
  await expect(
    list
      .getByRole("button", {
        name: "Queued speaker, change speaker",
        exact: true,
      })
      .first(),
  ).toBeVisible();
  // The aborted send leaves an unknown outcome, so the dot says Save failed; the queue drains by itself.
  await expect(saveStatus(page)).toContainText("Save failed");
  await expectFeedback(page, "Track metadata change queued. Still sending.", {
    superseded: true,
  });
});

function mutedTrackProject(prefix: string) {
  const fixture = createRelocatedE2eProject(prefix);
  const project = JSON.parse(fs.readFileSync(fixture.projectPath, "utf8"));
  project.timeline.tracks[0].muted = true;
  fs.writeFileSync(
    fixture.projectPath,
    `${JSON.stringify(project, null, 2)}\n`,
  );
  return fixture;
}

test.describe("muted track margin on coarse 360px phone at 200% text", () => {
  test.use({ viewport: { width: 360, height: 640 }, hasTouch: true });

  test("wraps muted note and timestamp inside bounds with 44px targets", async ({
    page,
  }) => {
    await withShareableProject(
      async (projectPath) => {
        await servePendingEditsCleared(page);
        await openProject(page, projectPath);
        await phone.showText(page);
        await page.evaluate(() => {
          document.documentElement.style.fontSize = "32px";
        });
        await expect(page.locator("html")).toHaveCSS("font-size", "32px");
        const mutedTurn = page
          .locator(".sys-script-turn[data-track-muted]")
          .first();
        await expect(mutedTurn).toBeVisible();
        const margin = mutedTurn.locator(".sys-script-margin");
        const time = mutedTurn.locator("button.sys-script-time");
        const note = mutedTurn.locator(".sys-script-track-muted");
        await expect(note).toBeVisible();
        await expect(time).toBeVisible();

        const failures = await reachFailures(page, {
          scope: ".phone-edit-script",
          dense: [".sys-script-word"],
        });
        expect(describeReach(failures), "Script reachability failures").toBe(
          "",
        );

        const [marginBox, noteBox, timeBox] = await Promise.all([
          margin.boundingBox(),
          note.boundingBox(),
          time.boundingBox(),
        ]);
        expect(marginBox).not.toBeNull();
        expect(noteBox).not.toBeNull();
        expect(timeBox).not.toBeNull();
        expect(noteBox!.x).toBeGreaterThanOrEqual(marginBox!.x - 0.5);
        expect(noteBox!.x + noteBox!.width).toBeLessThanOrEqual(
          marginBox!.x + marginBox!.width + 0.5,
        );
        expect(timeBox!.x).toBeGreaterThanOrEqual(marginBox!.x - 0.5);
        expect(timeBox!.x + timeBox!.width).toBeLessThanOrEqual(
          marginBox!.x + marginBox!.width + 0.5,
        );
      },
      undefined,
      mutedTrackProject,
    );
  });
});
