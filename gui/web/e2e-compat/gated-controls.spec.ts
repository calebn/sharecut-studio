import { expect, type Locator, type Page, test } from "@playwright/test";
import { postDocumentCommand } from "../e2e/documentCommand";
import { envelopeTrack } from "../e2e/envelopeCreationEvidence";
import { painted } from "../e2e/painted";
import { withShareableProject } from "../e2e/shareableProject";
import { openHostShare } from "../e2e/shareNavigation";
import { deliverPage, goToStage, openPanel } from "../e2e/stageNav";
import { watchCommands } from "../e2e/touchTimeline";
import { inspectTrack } from "../e2e/trackHeader";

async function expectGate(
  page: Page,
  control: Locator,
  reason: string | RegExp,
  reach = async () => {
    for (let presses = 0; presses < 250; presses++) {
      if (await control.evaluate((el) => el === document.activeElement)) break;
      await page.keyboard.press("Tab");
    }
  },
) {
  await expect(control).toHaveAttribute("aria-disabled", "true");
  await expect(control).not.toHaveAttribute("disabled");
  await control.scrollIntoViewIfNeeded();
  await reach();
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

/** History opened on a project with this many undo steps. */
async function historyWithEdits(
  page: Page,
  projectPath: string,
  edits: number,
) {
  await openHostShare(page, projectPath);
  await waiveRefine(page, projectPath);
  for (let edit = 0; edit < edits; edit++) {
    await postDocumentCommand(
      page,
      "e2e-gate-undo",
      "CutRange",
      { start: 2 + edit * 2, end: 3 + edit * 2, mode: "gap" },
      projectPath,
    );
  }
  await page.reload();
  await openPanel(page, "history");
  const history = page.getByRole("dialog", { name: "History" });
  const undo = history.getByRole("button", { name: "Undo", exact: true });
  await expect(undo).toBeEnabled();
  // The dialog places its first focus on a frame; tabbing before it is undone.
  await painted(page);
  return { history, undo };
}

const undoDone = (page: Page) =>
  page.waitForResponse(
    (response) =>
      response.url().includes("/api/document/command") &&
      response.request().postDataJSON()?.type === "UndoHistory",
  );

test.describe("one press is one action, and pointer focus leaves a gate", () => {
  test.use({ viewport: { width: 1280, height: 800 } });

  test("a held Enter on Undo sends one undo", async ({ page }) => {
    await withShareableProject(async (projectPath) => {
      const { undo } = await historyWithEdits(page, projectPath, 4);
      const sent = watchCommands(page);
      await undo.focus();
      const done = undoDone(page);
      await page.keyboard.down("Enter");
      await done;
      // Repeats that land after the request ends and the button is on again.
      await expect(undo).toBeEnabled();
      for (let repeat = 0; repeat < 12; repeat++) {
        await painted(page);
        await page.keyboard.down("Enter");
      }
      await page.keyboard.up("Enter");
      await painted(page);
      expect(sent.filter((c) => c.type === "UndoHistory")).toHaveLength(1);
    });
  });

  test("Space after a clicked Undo does not undo again", async ({ page }) => {
    await withShareableProject(async (projectPath) => {
      const { undo } = await historyWithEdits(page, projectPath, 2);
      const sent = watchCommands(page);
      const done = undoDone(page);
      await undo.click();
      await done;
      await expect(undo).toBeEnabled();
      await painted(page);
      await page.keyboard.press("Space");
      await painted(page);
      expect(sent.filter((c) => c.type === "UndoHistory")).toHaveLength(1);
    });
  });

  test("Space plays after Zoom out is clicked into its limit", async ({
    page,
    browserName,
  }) => {
    test.slow();
    await withShareableProject(async (projectPath) => {
      await openHostShare(page, projectPath);
      await goToStage(page, "edit");
      const zoomOut = page.getByRole("button", {
        name: "Zoom out",
        exact: true,
      });
      const play = page.locator(".sys-play-btn").first();
      await expect(play).toHaveAttribute("aria-label", "Play");
      for (let press = 0; press < 40; press++) {
        if ((await zoomOut.getAttribute("aria-disabled")) === "true") break;
        // Forced: the gate can land late, and a click would wait it out.
        await zoomOut.click({ force: true });
      }
      await expect(zoomOut).toHaveAttribute("aria-disabled", "true");
      // And a press on the gate itself leaves focus where it was.
      await zoomOut.click({ force: true });
      await painted(page);
      await expect(zoomOut).not.toBeFocused();
      // Headless WebKit stalls once playback starts, from any focus.
      if (browserName === "webkit") return;
      await page.keyboard.press("Space");
      await expect(play).toHaveAttribute("aria-label", "Pause");
    });
  });

  test("a press on a gate leaves a focused field focused", async ({ page }) => {
    await withShareableProject(async (projectPath) => {
      const { history } = await historyWithEdits(page, projectPath, 1);
      await history.getByRole("button", { name: "Save a snapshot…" }).click();
      const name = history.getByLabel("Snapshot name");
      await name.fill("");
      await name.focus();
      const save = history.getByRole("button", { name: "Save", exact: true });
      await expect(save).toHaveAttribute("aria-disabled", "true");
      await save.click({ force: true });
      await expect(name).toBeFocused();
    });
  });

  test("keyboard focus stays on Undo after it gates", async ({ page }) => {
    await withShareableProject(async (projectPath) => {
      const { undo } = await historyWithEdits(page, projectPath, 1);
      for (let presses = 0; presses < 250; presses++) {
        if (await undo.evaluate((el) => el === document.activeElement)) break;
        await page.keyboard.press("Tab");
      }
      await expect(undo).toBeFocused();
      const done = undoDone(page);
      await page.keyboard.press("Enter");
      await done;
      await expect(undo).toHaveAttribute("aria-disabled", "true");
      // A pointer release would land on the next frame.
      await painted(page);
      await expect(undo).toBeFocused();
    });
  });
});

test.describe("gated controls take keyboard focus and do nothing", () => {
  test.use({ viewport: { width: 1280, height: 800 } });

  test("a History button and the snapshot submit", async ({ page }) => {
    await withShareableProject(async (projectPath) => {
      await openHostShare(page, projectPath);
      await waiveRefine(page, projectPath);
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
      const bar = page.getByRole("toolbar", { name: "Selection actions" });
      const keep = bar.getByRole("button", { name: "Keep", exact: true });
      const sent = watchCommands(page);
      await expectGate(page, keep, "Undo this in History", async () => {
        const inBar = () =>
          bar.evaluate((el) => el.contains(document.activeElement));
        for (let presses = 0; presses < 250 && !(await inBar()); presses++)
          await page.keyboard.press("Tab");
        const verbs = await bar.getByRole("button").count();
        for (let presses = 0; presses < verbs; presses++) {
          if (await keep.evaluate((el) => el === document.activeElement)) break;
          await page.keyboard.press("ArrowRight");
        }
      });
      expect(sent.filter((c) => c.type === "RestoreAppliedEdit")).toEqual([]);
    });
  });
});
