import { expect, type Page, test } from "@playwright/test";
import { expectPageAxeClean } from "./axe";
import { createRecordRoom } from "./recordRoom";
import { withShareableProject } from "./shareableProject";
import { goToStage, openProject, openProjectDialog } from "./stageNav";

const NO_ROOM = "Create a record room first.";

async function searchPalette(page: Page, text: string) {
  await openProjectDialog(page, "palette");
  const search = page.getByRole("combobox", { name: "Search commands" });
  await search.fill(text);
  return search;
}

function paletteRow(page: Page, label: string) {
  return page.getByRole("option", { name: new RegExp(`^${label}`) });
}

test("record commands are greyed in the palette with no room and enable when a room is made off the Record stage", async ({
  page,
}) => {
  await withShareableProject(async (projectPath) => {
    const commandRequests: string[] = [];
    page.on("request", (request) => {
      if (request.url().includes("/api/record/command")) {
        commandRequests.push(request.url());
      }
    });
    await openProject(page, projectPath);
    await goToStage(page, "edit");

    const search = await searchPalette(page, "Pause recording");
    const pause = paletteRow(page, "Pause recording");
    await expect(pause).toBeVisible();
    await expect(pause).toHaveAttribute("aria-disabled", "true");
    await expect(pause).toContainText(NO_ROOM);
    await search.press("Enter");
    await expect(
      page.getByRole("dialog", { name: "Commands and shortcuts" }),
    ).toBeVisible();
    await search.fill("Copy guest link");
    const copy = paletteRow(page, "Copy guest link");
    await expect(copy).toBeVisible();
    await expect(copy).toHaveAttribute("aria-disabled", "true");
    await expect(copy).toContainText(NO_ROOM);
    await search.press("Enter");
    expect(commandRequests).toEqual([]);

    await createRecordRoom(page, projectPath);
    await expect(copy).not.toHaveAttribute("aria-disabled", "true", {
      timeout: 8_000,
    });
    await search.fill("Pause recording");
    const pauseEnabled = paletteRow(page, "Pause recording");
    await expect(pauseEnabled).toBeVisible();
    await expect(pauseEnabled).not.toHaveAttribute("aria-disabled", "true");
  });
});

test("palette matches descriptions, disables Take the hand-off outside Prepare, and hides Set session target", async ({
  page,
}) => {
  await withShareableProject(async (projectPath) => {
    await openProject(page, projectPath);
    await goToStage(page, "edit");

    const search = await searchPalette(page, "Reverses your last change");
    await expect(paletteRow(page, "Undo")).toBeVisible();
    await expectPageAxeClean(page, '[role="dialog"]');

    await search.fill("Take the hand-off");
    const handoff = paletteRow(page, "Take the hand-off");
    await expect(handoff).toBeVisible();
    await expect(handoff).toHaveAttribute("aria-disabled", "true");
    await expect(handoff).toContainText("Open Prepare to take the hand-off");
    await search.press("Enter");
    await expect(
      page.getByRole("dialog", { name: "Commands and shortcuts" }),
    ).toBeVisible();

    await search.fill("Set session target");
    await expect(paletteRow(page, "Set session target")).toHaveCount(0);
  });
});
