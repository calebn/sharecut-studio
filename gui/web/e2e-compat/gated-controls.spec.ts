import { expect, type Locator, type Page, test } from "@playwright/test";
import { postDocumentCommand } from "../e2e/documentCommand";
import { envelopeTrack } from "../e2e/envelopeCreationEvidence";
import { withShareableProject } from "../e2e/shareableProject";
import { openHostShare } from "../e2e/shareNavigation";
import { deliverPage, goToStage, openPanel } from "../e2e/stageNav";
import { watchCommands } from "../e2e/touchTimeline";
import { inspectTrack } from "../e2e/trackHeader";

/** A gate: a keyboard reaches it, its bubble says why, and no press does anything. */
async function expectGate(
  page: Page,
  control: Locator,
  reason: string | RegExp,
) {
  await expect(control).toHaveAttribute("aria-disabled", "true");
  await expect(control).not.toHaveAttribute("disabled");
  await control.scrollIntoViewIfNeeded();
  for (let presses = 0; presses < 250; presses++) {
    if (await control.evaluate((el) => el === document.activeElement)) break;
    await page.keyboard.press("Tab");
  }
  await expect(control).toBeFocused();
  await expect(page.locator(".ui-tip")).toBeVisible();
  await expect(page.locator(".ui-tip")).toContainText(reason);
  const pressed = await control.getAttribute("aria-pressed");

  const posts: string[] = [];
  const watch = (request: { method(): string; url(): string }) => {
    if (request.method() === "POST") posts.push(request.url());
  };
  page.on("request", watch);
  await page.keyboard.press("Enter");
  await page.keyboard.press("Space");
  // Playwright reads aria-disabled as disabled, so the click must be forced.
  await control.click({ force: true });
  await expect(control).toBeVisible();
  expect(await control.getAttribute("aria-pressed")).toBe(pressed);
  page.off("request", watch);
  expect(posts.filter((url) => /command|history|export/.test(url))).toEqual([]);
}

const waiveRefine = (page: Page, path: string) =>
  page.request.post("/api/transcript/refine/waive", {
    data: { path, reason: "e2e gated controls" },
  });

test.describe("gated controls take keyboard focus and do nothing", () => {
  test.use({ viewport: { width: 1280, height: 800 } });

  test("a History button and the snapshot submit", async ({ page }) => {
    await withShareableProject(async (projectPath) => {
      await openHostShare(page, projectPath);
      await waiveRefine(page, projectPath);
      // One step to undo: the History sheet opens from the header's Undo, and
      // Redo in it has nothing to redo.
      await postDocumentCommand(
        page,
        "e2e-gate-history",
        "CutRange",
        { start: 2.79, end: 4.04, mode: "gap" },
        projectPath,
      );
      await page.reload();
      await openPanel(page, "history");
      const history = page.getByRole("dialog", { name: "History" });
      const redo = history.getByRole("button", { name: "Redo", exact: true });
      await expectGate(page, redo, /redo/i);

      await history.getByRole("button", { name: "Save a snapshot…" }).click();
      const name = history.getByLabel("Snapshot name");
      await name.fill("");
      const save = history.getByRole("button", { name: "Save", exact: true });
      const sent = watchCommands(page);
      await expectGate(page, save, "Name the snapshot first.");
      await name.press("Enter");
      await expect(name).toBeVisible();
      expect(sent.filter((c) => c.type === "SaveSnapshot")).toEqual([]);
    });
  });

  test("an export format toggle", async ({ page }) => {
    await withShareableProject(async (projectPath) => {
      await openHostShare(page, projectPath);
      await goToStage(page, "deliver");
      const wav = deliverPage(page).getByRole("button", {
        name: "WAV",
        exact: true,
      });
      await expectGate(page, wav, "Always written.");
    });
  });

  test("a command button", async ({ page }) => {
    await withShareableProject(async (projectPath) => {
      const plans: unknown[] = [];
      await page.route(
        (url) => url.pathname === "/api/document/command",
        async (route) => {
          const body = route.request().postDataJSON();
          if (body.type !== "ApplyDucking") return route.fallback();
          plans.push(body);
          await route.fulfill({
            json: {
              command: {
                payload: {
                  ...body.payload,
                  result: {
                    plan_token: "plan-e2e",
                    depth_db: -18,
                    dialogue_track_ids: ["dialogue"],
                    tracks: [],
                    warnings: [],
                    dry_run: true,
                    applied: false,
                  },
                },
              },
            },
          });
        },
      );
      await openHostShare(page, projectPath);
      await goToStage(page, "edit");
      await inspectTrack(page, envelopeTrack(projectPath).label, "click");
      await page
        .getByRole("group", { name: "Kind", exact: true })
        .getByRole("button", { name: "Music", exact: true })
        .click();
      const duck = page.getByRole("button", {
        name: "Duck music under speech",
        exact: true,
      });
      await expect(duck).toHaveAttribute("data-tip", /\S/);
      await expect.poll(() => plans.length).toBeGreaterThan(0);
      await expect(duck).not.toHaveAttribute("data-tip", /Checking/);
      const reason = (await duck.getAttribute("data-tip")) ?? "";
      const planned = plans.length;
      await expectGate(page, duck, reason);
      expect(plans).toHaveLength(planned);
    });
  });

  test("an Action bar verb", async ({ page }) => {
    await withShareableProject(async (projectPath) => {
      await openHostShare(page, projectPath);
      await waiveRefine(page, projectPath);
      await postDocumentCommand(
        page,
        "e2e-keep-gap",
        "CutRange",
        { start: 2.79, end: 4.04, mode: "gap" },
        projectPath,
      );
      await page.reload();
      await goToStage(page, "edit");
      await openPanel(page, "transcript");
      const live = page.locator(
        '.sys-script-body .sys-script-word[data-word-key^="reference:"]:not([data-state="cut"])',
      );
      await live.nth(1).click();
      await live.nth(2).click({ modifiers: ["Shift"] });
      const keep = page
        .getByRole("group", { name: "Selection actions" })
        .getByRole("button", { name: "Keep", exact: true });
      const sent = watchCommands(page);
      await expectGate(page, keep, "Undo this in History");
      expect(sent.filter((c) => c.type === "RestoreAppliedEdit")).toEqual([]);
    });
  });
});
