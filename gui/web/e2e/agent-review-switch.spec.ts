import { expect, type Page, test } from "@playwright/test";
import { expectPageAxeClean } from "./axe";
import { e2eProjectPath } from "./env";
import { goToStage, openProject, openProjectMenuItem } from "./stageNav";

type Command = { type: string; payload: Record<string, unknown> };
type HostMeta = {
  agent_review?: string;
  agent_review_changed?: { surface: string; actor_kind: string };
};

const LABEL = "Let AI assistants apply edits without asking";

async function hostMeta(page: Page): Promise<HostMeta> {
  const response = await page.request.get(
    `/api/project?path=${encodeURIComponent(e2eProjectPath)}&phase=shell`,
  );
  expect(response.ok()).toBe(true);
  return ((await response.json()) as { meta: HostMeta }).meta;
}

async function setFromCommandLine(page: Page, mode: "off" | "required") {
  const response = await page.request.post(
    `/api/document/command?path=${encodeURIComponent(e2eProjectPath)}`,
    {
      data: {
        type: "SetAgentReview",
        payload: { mode },
        client_id: "e2e-command-line",
        role: "cli",
      },
    },
  );
  expect(response.ok(), await response.text()).toBe(true);
}

function recordCommands(page: Page) {
  const commands: Command[] = [];
  page.on("request", (request) => {
    if (
      request.method() === "POST" &&
      request.url().includes("/api/document/command")
    )
      commands.push(request.postDataJSON() as Command);
  });
  return commands;
}

test.afterEach(async ({ page }) => {
  await setFromCommandLine(page, "required");
});

test.describe("AI assistants switch", () => {
  test("the Review chip spaces its separator on desktop", async ({ page }) => {
    await openProject(page, e2eProjectPath);
    await setFromCommandLine(page, "off");
    await goToStage(page, "review");
    const chip = page.locator(".rv-assistants");
    await expect(chip).toBeVisible();
    const [text, dot, link] = await Promise.all([
      chip.locator("span").first().boundingBox(),
      chip.locator("span[aria-hidden]").boundingBox(),
      chip.getByRole("button", { name: "Settings", exact: true }).boundingBox(),
    ]);
    if (!text || !dot || !link) throw new Error("chip parts not laid out");
    expect(dot.x - (text.x + text.width)).toBeGreaterThan(4);
    expect(link.x - (dot.x + dot.width)).toBeGreaterThan(4);
  });

  test("the Settings switch lets assistants apply edits, shows the reminder in Review and turns back", async ({
    page,
  }) => {
    await openProject(page, e2eProjectPath);
    const commands = recordCommands(page);
    await openProjectMenuItem(page, "Settings…");
    const sheet = page.getByRole("dialog", { name: "Settings" });
    const toggle = sheet.getByRole("switch", { name: LABEL });
    await expect(toggle).not.toBeChecked();
    await expect(
      sheet.getByText(
        "Most edits from connected assistants wait in the Review Queue",
      ),
    ).toBeVisible();
    await expectPageAxeClean(page, ".settings-sheet");

    await toggle.click();
    await expect(toggle).toBeChecked();
    await expect
      .poll(async () => (await hostMeta(page)).agent_review)
      .toBe("off");
    expect(commands.filter((c) => c.type === "SetAgentReview")).toEqual([
      expect.objectContaining({ payload: { mode: "off" } }),
    ]);
    await expect(
      sheet.getByText(/^Last changed from Studio or another app, /),
    ).toBeVisible();
    await expect(
      page.getByText("AI assistants can now apply edits"),
    ).toHaveCount(0);
    await expectPageAxeClean(page, ".settings-sheet");

    await page.keyboard.press("Escape");
    await expect(sheet).toBeHidden();
    await goToStage(page, "review");
    const chip = page.getByText("Assistants apply edits directly");
    await expect(chip).toBeVisible();
    await page.getByRole("button", { name: "Settings", exact: true }).click();
    await expect(sheet).toBeVisible();

    await sheet.getByRole("switch", { name: LABEL }).click();
    await expect(sheet.getByRole("switch", { name: LABEL })).not.toBeChecked();
    await expect
      .poll(async () => (await hostMeta(page)).agent_review)
      .toBe("required");
    await page.keyboard.press("Escape");
    await expect(chip).toBeHidden();
  });

  test("a change from the command line shows a toast and updates the open switch", async ({
    page,
  }) => {
    await openProject(page, e2eProjectPath);
    await openProjectMenuItem(page, "Settings…");
    const sheet = page.getByRole("dialog", { name: "Settings" });
    const toggle = sheet.getByRole("switch", { name: LABEL });
    await expect(toggle).not.toBeChecked();

    await setFromCommandLine(page, "off");
    await expect(toggle).toBeChecked();
    await expect(
      page
        .getByRole("region", { name: "Status messages" })
        .getByText(
          "AI assistants can now apply edits without asking. Changed from the command line.",
        ),
    ).toBeVisible();
    await expect(
      sheet.getByText(/^Last changed from the command line, /),
    ).toBeVisible();
    expect((await hostMeta(page)).agent_review_changed).toMatchObject({
      surface: "cli",
      actor_kind: "host_person",
    });
  });
});

test.describe("AI assistants switch on a phone", () => {
  test.use({ viewport: { width: 390, height: 844 }, hasTouch: true });

  test("every switch row in Settings is a 44 px touch target", async ({
    page,
  }) => {
    await openProject(page, e2eProjectPath);
    await openProjectMenuItem(page, "Settings…");
    const sheet = page.getByRole("dialog", { name: "Settings" });
    await expect(sheet.getByRole("switch", { name: LABEL })).toBeVisible();
    expect(
      await page.evaluate(() => matchMedia("(pointer: coarse)").matches),
    ).toBe(true);
    const rows = sheet.locator("label.settings-sheet-switch");
    expect(await rows.count()).toBeGreaterThan(0);
    for (const row of await rows.all()) {
      const box = await row.boundingBox();
      expect(box?.height ?? 0).toBeGreaterThanOrEqual(43.9);
    }
    const own = rows.filter({ hasText: LABEL });
    await expect(own).toHaveCount(1);
    const box = await own.boundingBox();
    expect(box?.height ?? 0).toBeGreaterThanOrEqual(43.9);
  });
});
