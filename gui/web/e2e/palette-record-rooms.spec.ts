import { expect, type Page, test } from "@playwright/test";
import { createRecordRoom } from "./recordRoom";
import { withShareableProject } from "./shareableProject";
import { goToStage, openProject } from "./stageNav";

const NO_ROOM = "Create a record room first.";

async function searchPalette(page: Page, text: string) {
  await page.keyboard.press("ControlOrMeta+k");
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
    await expect(pause).toHaveAttribute("aria-disabled", "true");
    await expect(pause).toContainText(NO_ROOM);
    await search.press("Enter");
    await expect(
      page.getByRole("dialog", { name: "Commands and shortcuts" }),
    ).toBeVisible();
    await search.fill("Copy guest link");
    const copy = paletteRow(page, "Copy guest link");
    await expect(copy).toHaveAttribute("aria-disabled", "true");
    await expect(copy).toContainText(NO_ROOM);
    await search.press("Enter");
    expect(commandRequests).toEqual([]);
    await expect(page.getByRole("alert")).toHaveCount(0);

    await createRecordRoom(page, projectPath);
    await expect(copy).not.toHaveAttribute("aria-disabled", "true", {
      timeout: 3_000,
    });
    await search.fill("Pause recording");
    await expect(paletteRow(page, "Pause recording")).not.toHaveAttribute(
      "aria-disabled",
      "true",
    );
  });
});
