import { expect, type Route, test } from "@playwright/test";
import { withShareableProject } from "./shareableProject";
import { openProject, saveStatus } from "./stageNav";
import {
  openScript,
  SCRIPT_SELECTED,
  selectWord,
  servePendingEditsCleared,
} from "./transcriptEdit";

type RangeCommand = { type: string };

test("a Script cut the server could not take is kept and its word waits to send", async ({
  page,
}) => {
  await withShareableProject(async (projectPath) => {
    let failing = true;
    await page.route("**/api/document/command?*", async (route: Route) => {
      if (route.request().method() !== "POST") return route.continue();
      const command = route.request().postDataJSON() as RangeCommand;
      if (command.type !== "EditSelectedRange" || !failing)
        return route.continue();
      return route.fulfill({ status: 500, body: "unavailable" });
    });
    await servePendingEditsCleared(page);
    await openProject(page, projectPath);
    const body = await openScript(page);
    const word = body.locator(".sys-script-word").first();
    const text = ((await word.textContent()) ?? "").trim();
    await selectWord(page, word);
    await expect(body.locator(SCRIPT_SELECTED)).toHaveCount(1);
    await page.keyboard.press("Backspace");

    const quoted = text.length <= 24 ? text : `${text.slice(0, 23)}…`;
    await expect(
      page
        .getByText(
          `Couldn't cut "${quoted}" yet. Your cut is kept and will be sent again.`,
        )
        .first(),
    ).toBeVisible();
    await expect(
      body.locator('.sys-script-word[data-waiting="cut"]'),
    ).toHaveCount(1);
    await expect(body.locator(SCRIPT_SELECTED)).toHaveCount(0);

    failing = false;
    await saveStatus(page).click();
    await page
      .getByRole("dialog")
      .getByRole("button", { name: "Retry" })
      .click();
    await expect(body.locator("[data-waiting]")).toHaveCount(0);
    await expect(body.locator(".sys-script-pill").first()).toBeVisible();
  });
});
