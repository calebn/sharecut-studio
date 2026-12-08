import fs from "node:fs";
import { expect, type Page, type Response, test } from "@playwright/test";
import { AUTO_MIX_PREF_KEY } from "../src/hooks/autoMixPref";
import { historyHead, postDocumentCommand } from "./documentCommand";
import { withShareableProject } from "./shareableProject";
import { createReviewShare, openHostShare } from "./shareNavigation";

const AGENT = "e2e-history-restore-agent";

function chapterTitles(projectPath: string): string[] {
  const data = JSON.parse(fs.readFileSync(projectPath, "utf8"));
  return (data.editorial?.chapters ?? data.chapters ?? []).map(
    (chapter: { title: string }) => chapter.title,
  );
}

async function addChapter(
  page: Page,
  projectPath: string,
  title: string,
  time: number,
): Promise<void> {
  await postDocumentCommand(
    page,
    AGENT,
    "AddChapter",
    { time, title },
    projectPath,
  );
}

function isCommand(type: string) {
  return (response: Response) =>
    response.request().method() === "POST" &&
    response.url().includes("/document/command") &&
    response.request().postDataJSON()?.type === type;
}

async function openHistory(page: Page) {
  await page.locator('button[aria-label="Undo"]').first().click({
    button: "right",
  });
  const history = page.getByRole("dialog", { name: "History" });
  await expect(history).toBeVisible();
  return history;
}

test("a pressed step previews, Go back to this makes it now, and one Undo returns", async ({
  page,
}) => {
  await withShareableProject(async (projectPath) => {
    await openHostShare(page, projectPath);
    await addChapter(page, projectPath, "Keep me", 5);
    await addChapter(page, projectPath, "Drop me", 9);
    await expect(page.getByLabel("Chapter Drop me")).toBeVisible();

    const history = await openHistory(page);
    const rows = history.locator(".history-list .history-row");
    await expect(rows).toHaveCount(3);
    for (const row of await rows.all()) {
      expect(await row.evaluate((el) => el.tagName)).toBe("BUTTON");
    }
    const head = await historyHead(page, projectPath);
    await rows.nth(1).click();

    const banner = page.getByRole("region", {
      name: "Viewing an earlier point",
    });
    await expect(banner).toContainText("Viewing:");
    const goBack = banner.getByRole("button", { name: "Go back to this" });
    await expect(goBack).toBeEnabled();
    await expect(page.getByLabel("Chapter Drop me")).toHaveCount(0);
    await expect(page.getByLabel("Chapter Keep me")).toBeVisible();
    expect(chapterTitles(projectPath)).toEqual(["Keep me", "Drop me"]);

    const restored = page.waitForResponse(isCommand("RestoreHistory"));
    await goBack.click();
    const response = await restored;
    expect(response.status()).toBe(200);
    expect(response.request().postDataJSON().payload.expected_head_id).toBe(
      head,
    );
    await expect.poll(() => chapterTitles(projectPath)).toEqual(["Keep me"]);
    await expect(
      page
        .getByRole("region", { name: "Status messages" })
        .getByText(/^Went back to "/),
    ).toBeVisible();
    await expect(banner).toHaveCount(0);

    await page.keyboard.press("Escape");
    await page.locator(".timeline-scroll").click({ position: { x: 4, y: 4 } });
    await page.keyboard.press("Escape");
    const undone = page.waitForResponse(isCommand("UndoHistory"));
    await page.keyboard.press("ControlOrMeta+Z");
    expect((await undone).status()).toBe(200);
    await expect
      .poll(() => chapterTitles(projectPath))
      .toEqual(["Keep me", "Drop me"]);
  });
});

test("Return to now leaves the project as it was and saves a named snapshot", async ({
  page,
}) => {
  await withShareableProject(async (projectPath) => {
    await openHostShare(page, projectPath);
    await addChapter(page, projectPath, "Only one", 5);
    const history = await openHistory(page);
    await history.locator(".history-list .history-row").first().click();
    const banner = page.getByRole("region", {
      name: "Viewing an earlier point",
    });
    await expect(page.getByLabel("Chapter Only one")).toHaveCount(0);
    await banner.getByRole("button", { name: "Return to now" }).click();
    await expect(banner).toHaveCount(0);
    await expect(page.getByLabel("Chapter Only one")).toBeVisible();
    expect(chapterTitles(projectPath)).toEqual(["Only one"]);

    await history.getByRole("button", { name: "Save a snapshot…" }).click();
    const name = history.getByLabel("Snapshot name");
    await expect(name).toHaveValue("Snapshot 1");
    const saved = page.waitForResponse(isCommand("SaveSnapshot"));
    await name.fill("Before the cuts");
    await name.press("Enter");
    expect((await saved).status()).toBe(200);
    await expect(
      history.getByRole("region", { name: "Snapshots" }),
    ).toContainText("Before the cuts");
  });
});

test("at 390px and 200% text the banner keeps 44px controls", async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await withShareableProject(async (projectPath) => {
    await openHostShare(page, projectPath);
    await addChapter(page, projectPath, "Phone", 5);
    await page.evaluate(() => {
      document.documentElement.style.fontSize = "200%";
    });
    const history = await openHistory(page);
    await history.locator(".history-list .history-row").first().click();
    const banner = page.getByRole("region", {
      name: "Viewing an earlier point",
    });
    for (const name of ["Go back to this", "Return to now"]) {
      const box = await banner.getByRole("button", { name }).boundingBox();
      expect(box?.height ?? 0).toBeGreaterThanOrEqual(44);
    }
    const overflow = await page.evaluate(
      () =>
        document.documentElement.scrollWidth >
        document.documentElement.clientWidth,
    );
    expect(overflow).toBe(false);
  });
});

test("an Editor link cannot go back or save a snapshot", async ({ page }) => {
  await withShareableProject(async (projectPath) => {
    await openHostShare(page, projectPath);
    await addChapter(page, projectPath, "Host only", 5);
    const token = await createReviewShare(page, projectPath, "editor");
    const head = await historyHead(page, projectPath);
    for (const [type, payload] of [
      [
        "RestoreHistory",
        { target: { entry_id: head }, expected_head_id: head },
      ],
      ["SaveSnapshot", { name: "Guest" }],
    ] as const) {
      const refused = await page.request.post(
        `/api/review/${token}/daw/document/command`,
        {
          data: {
            type,
            payload,
            client_id: "e2e-guest-go-back",
            client_seq: 1,
            role: "guest",
          },
        },
      );
      expect(refused.ok()).toBe(false);
    }
    expect(chapterTitles(projectPath)).toEqual(["Host only"]);
  });
});

test("Escape returns to now once the History sheet is closed", async ({
  page,
}) => {
  await withShareableProject(async (projectPath) => {
    await openHostShare(page, projectPath);
    await addChapter(page, projectPath, "Still here", 5);
    const history = await openHistory(page);
    await history.locator(".history-list .history-row").first().click();
    const banner = page.getByRole("region", {
      name: "Viewing an earlier point",
    });
    await expect(banner).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(history).toBeHidden();
    await expect(banner).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(banner).toHaveCount(0);
    await expect(page.getByLabel("Chapter Still here")).toBeVisible();
    expect(chapterTitles(projectPath)).toEqual(["Still here"]);
  });
});

async function mixIsBehind(page: Page, projectPath: string): Promise<boolean> {
  const response = await page.request.get("/api/project", {
    params: { path: projectPath, phase: "full" },
  });
  expect(response.ok(), await response.text()).toBe(true);
  const { render_status } = (await response.json()) as {
    render_status: { premix: { is_stale: boolean; stale_vs_mix?: boolean } };
  };
  return (
    render_status.premix.is_stale || render_status.premix.stale_vs_mix === true
  );
}

async function expectMixClean(
  page: Page,
  projectPath: string,
  timeout: number,
) {
  const pills = page
    .getByRole("group", { name: "Player" })
    .getByText(/^(Mix out of date|Updating mix|Couldn't update mix)$/);
  await expect(pills).toHaveCount(0, { timeout });
  await expect
    .poll(() => mixIsBehind(page, projectPath), { timeout })
    .toBe(false);
}

async function muteButton(page: Page) {
  await page.locator(".sys-track", { hasText: "reference" }).hover();
  return page.getByRole("button", { name: "Mute reference" });
}

test("going back to before a mute settles the mix again", async ({ page }) => {
  await page.addInitScript((key) => {
    localStorage.removeItem(key);
  }, AUTO_MIX_PREF_KEY);
  await withShareableProject(async (projectPath) => {
    await openHostShare(page, projectPath);
    await expectMixClean(page, projectPath, 30_000);

    await (await muteButton(page)).click();
    await expect(await muteButton(page)).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    await expectMixClean(page, projectPath, 15_000);

    const history = await openHistory(page);
    await history.locator(".history-list .history-row").first().click();
    const banner = page.getByRole("region", {
      name: "Viewing an earlier point",
    });
    const restored = page.waitForResponse(isCommand("RestoreHistory"));
    await banner.getByRole("button", { name: "Go back to this" }).click();
    expect((await restored).status()).toBe(200);
    await expect(banner).toHaveCount(0);
    await page.keyboard.press("Escape");
    await expect(await muteButton(page)).toHaveAttribute(
      "aria-pressed",
      "false",
    );
    await expectMixClean(page, projectPath, 15_000);
  });
});
