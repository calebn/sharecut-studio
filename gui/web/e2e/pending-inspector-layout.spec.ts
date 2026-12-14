import { expect, type Locator, type Page } from "@playwright/test";
import { decideOnBar, selectionBar } from "./actionBar";
import { expectPageAxeClean } from "./axe";
import { test } from "./isolatedProject";
import { openSuggestedPendingEdit } from "./pendingEdit";
import { phone } from "./stageNav";

const REFINE_GATE =
  "Transcript refine is required before focus/tighten/NL edits. Run podcast-transcript-refine (whole-episode pass), then `podcast transcript refine-waive --reason ...` / transcript_refine_waive_tool.";

function boxesOverlap(
  a: { x: number; y: number; width: number; height: number },
  b: { x: number; y: number; width: number; height: number },
): boolean {
  return !(
    a.y + a.height <= b.y + 0.5 ||
    b.y + b.height <= a.y + 0.5 ||
    a.x + a.width <= b.x + 0.5 ||
    b.x + b.width <= a.x + 0.5
  );
}

async function expectNoOverlap(a: Locator, b: Locator): Promise<void> {
  await expect(async () => {
    const boxA = await a.boundingBox({ timeout: 2_000 });
    const boxB = await b.boundingBox({ timeout: 2_000 });
    expect(boxA).toBeTruthy();
    expect(boxB).toBeTruthy();
    expect(boxesOverlap(boxA!, boxB!)).toBe(false);
  }).toPass({ timeout: 5_000, intervals: [100, 250, 500, 1_000] });
}

async function stubApproveEditsRefineGate(page: Page): Promise<void> {
  await page.route("**/api/document/command**", async (route) => {
    const body = route.request().postDataJSON() as { type?: string } | null;
    if (body?.type === "ApproveEdits") {
      await route.fulfill({
        status: 409,
        contentType: "application/json",
        headers: { "X-Sharecut-Error-Code": "transcript_refine_required" },
        body: JSON.stringify({ detail: REFINE_GATE }),
      });
      return;
    }
    await route.continue();
  });
}

async function clickApproveUntilError(
  page: Page,
  errorRoot: Locator,
): Promise<void> {
  const error = errorRoot.locator(".modifier-error");
  await expect(async () => {
    if (!(await error.isVisible())) await decideOnBar(page, "Cut");
    await expect(error).toBeVisible();
  }).toPass();
}

/** The preview footer is gone where the Action bar plays and seeks; the error sits above Ask. */
async function expectErrorAboveAskWithNoFooter(root: Locator): Promise<void> {
  const error = root.locator(".modifier-error");
  await expect(error).toBeVisible();
  await expect(
    root.getByRole("region", { name: "Ask about this edit" }),
  ).toBeAttached();
  await expect(root.getByRole("group", { name: "Preview mode" })).toHaveCount(
    0,
  );
  await expect(root.locator(".modifier-footer")).toHaveCount(0);
}

test.describe("Pending inspector layout", () => {
  for (const entrypoint of [
    "desktop Action bar",
    "phone inspector dock",
  ] as const) {
    for (const action of ["Approve", "Reject"] as const) {
      test(`${entrypoint} reports ${action} and Undo restores its pending edit`, async ({
        page,
        isolatedProject,
      }) => {
        await page.setViewportSize({ width: 1280, height: 720 });
        const editId = await openSuggestedPendingEdit(page, isolatedProject);
        if (action === "Approve") {
          const waiver = await page.request.post(
            "/api/transcript/refine/waive",
            {
              data: {
                path: isolatedProject,
                reason: "Single pending-review feedback fixture",
              },
            },
          );
          expect(waiver.ok(), await waiver.text()).toBe(true);
        }
        if (entrypoint === "phone inspector dock") {
          await page.setViewportSize({ width: 390, height: 844 });
          await phone.showTimeline(page);
          await expect(page.locator(".sys-inspector--phone")).toBeVisible();
        }
        await decideOnBar(page, action === "Approve" ? "Cut" : "Keep");
        const feedback = page.getByRole("region", { name: "Status messages" });
        await expect(feedback).toContainText(
          action === "Approve"
            ? "Approved 1 pending edit"
            : "Rejected 1 pending edit",
        );
        const undo = feedback.getByRole("button", {
          name: "Undo",
          exact: true,
        });
        await expect(undo).toBeVisible();
        await undo.click();
        await expect
          .poll(async () => {
            const response = await page.request.get(
              `/api/project?path=${encodeURIComponent(isolatedProject)}&phase=shell`,
            );
            const project = (await response.json()) as {
              pending_edits: { id: string }[];
            };
            return project.pending_edits.some((edit) => edit.id === editId);
          })
          .toBe(true);
      });
    }
  }

  test("error and Ask do not overlap at 1280px", async ({
    page,
    isolatedProject,
  }) => {
    await page.setViewportSize({ width: 1280, height: 720 });
    await stubApproveEditsRefineGate(page);
    await openSuggestedPendingEdit(page, isolatedProject);
    const inspector = page
      .locator(".modifier-inspector")
      .filter({ has: page.getByRole("heading", { name: "Pending edit" }) });
    await decideOnBar(page, "Cut");
    const error = inspector.locator(".modifier-error");
    const askHelp = inspector.getByText(
      /Ask a question here before you approve/,
    );
    const name = inspector.getByText("Your name");
    await expect(error).toBeVisible();
    await expectNoOverlap(error, askHelp);
    await expectNoOverlap(error, name);
    await expect(
      inspector.getByRole("group", { name: "Preview mode" }),
    ).toHaveCount(0);
  });

  test("tablet card keeps error above Ask and has no preview footer", async ({
    page,
    isolatedProject,
  }) => {
    await page.setViewportSize({ width: 1280, height: 720 });
    await stubApproveEditsRefineGate(page);
    await openSuggestedPendingEdit(page, isolatedProject);
    await page.setViewportSize({ width: 1024, height: 768 });
    await expect(page.locator(".stage-frame--tablet")).toBeVisible();
    // The tablet opens the Inspector card, which holds the whole pending inspector.
    const dialog = page.getByRole("dialog", { name: "Inspector", exact: true });
    await expect(dialog).toBeVisible();
    await expect(
      dialog.getByRole("heading", { name: "Pending edit" }),
    ).toBeVisible();
    const inspector = dialog.getByRole("complementary");
    await clickApproveUntilError(page, inspector);
    await expectErrorAboveAskWithNoFooter(inspector);
  });

  test("phone sheet keeps error above Ask and has no preview footer", async ({
    page,
    isolatedProject,
  }) => {
    await page.setViewportSize({ width: 1280, height: 720 });
    await stubApproveEditsRefineGate(page);
    await openSuggestedPendingEdit(page, isolatedProject);
    await page.setViewportSize({ width: 390, height: 844 });
    await expect(page.locator(".stage-frame--phone")).toBeVisible();
    expect(
      await page.evaluate(() => matchMedia("(pointer: fine)").matches),
    ).toBe(true);
    await phone.showTimeline(page);
    // The phone timeline opens the Inspector sheet; at full height it holds
    // the whole pending inspector.
    const dialog = page.locator(".sys-inspector--phone");
    await expect(dialog).toBeVisible();
    await page.getByRole("slider", { name: "Sheet height" }).press("End");
    await expect(
      dialog.getByRole("heading", { name: "Pending edit" }),
    ).toBeVisible();
    const inspector = dialog.getByRole("complementary");
    await clickApproveUntilError(page, inspector);
    // The sheet's dock carries Seek and Preview, so the preview footer is gone.
    await expectErrorAboveAskWithNoFooter(inspector);
  });

  test("a refused Approve on the bar leaves the recovery reachable in the Inspector", async ({
    page,
    isolatedProject,
  }) => {
    await page.setViewportSize({ width: 1280, height: 720 });
    await stubApproveEditsRefineGate(page);
    await openSuggestedPendingEdit(page, isolatedProject);
    await expect(selectionBar(page)).toHaveCount(1);
    await expect(selectionBar(page)).toBeVisible();
    await decideOnBar(page, "Cut");
    const inspector = page
      .locator(".modifier-inspector")
      .filter({ has: page.getByRole("heading", { name: "Pending edit" }) });
    const recovery = inspector.getByRole("region", {
      name: "Transcript refine recovery",
    });
    await expect(inspector.getByRole("alert")).toBeVisible();
    await expect(
      recovery.getByRole("button", { name: "Cut anyway" }),
    ).toBeInViewport();
    await expect(
      page.getByRole("group", { name: /^Needs attention/ }),
    ).toHaveCount(0);
  });
});

const TIMING_WAIT_REASON =
  /^(Wait for the current action to finish\.|Still sending\. It will retry automatically; if the host refuses it, it shows under Needs attention\.)$/;

async function expectUncovered(locator: Locator): Promise<void> {
  await expect(locator).toBeInViewport({ ratio: 1 });
  expect(
    await locator.evaluate((element) => {
      const bounds = element.getBoundingClientRect();
      const hit = document.elementFromPoint(
        bounds.x + bounds.width / 2,
        bounds.y + bounds.height / 2,
      );
      return element.contains(hit);
    }),
  ).toBe(true);
}

for (const viewport of [
  { width: 1280, height: 720 },
  { width: 390, height: 844 },
  { width: 320, height: 568 },
]) {
  test.describe(`Timing save at ${viewport.width}px`, () => {
    const touch = viewport.width < 500;
    test.use({ hasTouch: touch, isMobile: touch });

    test("explains read-only timing fields until the actual save settles", async ({
      page,
      isolatedProject,
    }, testInfo) => {
      await page.setViewportSize({ width: 1280, height: 720 });
      const id = await openSuggestedPendingEdit(page, isolatedProject);
      await page.setViewportSize(viewport);
      if (touch) {
        await phone.showTimeline(page);
        await page.getByRole("slider", { name: "Sheet height" }).press("End");
      }
      if (viewport.width === 320) {
        await page.locator("html").evaluate((html) => {
          html.style.fontSize = "32px";
        });
        // The takeover replaces the sheet and its fields: interact after it has.
        await expect(page.locator(".sys-inspector--takeover")).toBeVisible();
      }

      const inspector = page.locator(".modifier-inspector").filter({
        has: page.getByRole("heading", { name: "Pending edit" }),
      });
      const start = inspector.getByRole("spinbutton", { name: "Source start" });
      const end = inspector.getByRole("spinbutton", { name: "Source end" });
      await expect(end).toHaveAttribute("aria-valuetext", "2.000000 s");
      await expect(end).not.toHaveAttribute("aria-readonly", "true");

      let finish!: () => void;
      const held = new Promise<void>((resolve) => {
        finish = resolve;
      });
      const commands: unknown[] = [];
      await page.route("**/api/document/command**", async (route) => {
        const command = route.request().postDataJSON();
        if (command?.type === "UpdatePendingEdit") {
          commands.push(command.payload);
          await held;
        }
        await route.continue();
      });

      const reply = page.waitForResponse(
        (response) =>
          response.url().includes("/api/document/command") &&
          response.request().postDataJSON()?.type === "UpdatePendingEdit",
      );
      try {
        await end.scrollIntoViewIfNeeded();
        if (touch) await end.tap();
        else await end.click();
        const input = inspector.getByRole("textbox", { name: "Source end" });
        await input.fill("1.5");
        await input.press("Alt+Enter");
        await expect.poll(() => commands.length).toBe(1);

        const status = inspector.getByRole("status").filter({
          hasText: TIMING_WAIT_REASON,
        });
        await expect(status).toHaveCount(1);
        await Promise.all([
          expect(start).toHaveAttribute("aria-readonly", "true"),
          expect(end).toHaveAttribute("aria-readonly", "true"),
          expect(start).toHaveAccessibleDescription(TIMING_WAIT_REASON),
          expect(end).toHaveAccessibleDescription(TIMING_WAIT_REASON),
        ]);
        await end.scrollIntoViewIfNeeded();
        await Promise.all([expectUncovered(end), expectUncovered(status)]);
        await expect(end.locator(".sys-scrub-value")).toBeInViewport({
          ratio: 1,
        });
        expect(commands).toHaveLength(1);
        await page.screenshot({ path: testInfo.outputPath("held.png") });
      } finally {
        finish();
      }

      expect((await reply).ok()).toBe(true);
      for (const field of [start, end]) {
        await expect(field).not.toHaveAttribute("aria-readonly", "true");
        await expect(field).toHaveAccessibleDescription("");
      }
      await expect(end).toHaveAttribute("aria-valuetext", "1.500000 s");
      await expect(inspector.getByText(TIMING_WAIT_REASON)).toHaveCount(0);
      await expectPageAxeClean(page, ".modifier-inspector");
      expect(commands).toEqual([
        expect.objectContaining({ id, start: 0, end: 1.5, snap: false }),
      ]);
      const response = await page.request.get(
        `/api/project?path=${encodeURIComponent(isolatedProject)}&phase=full`,
      );
      expect(response.ok()).toBe(true);
      const project = (await response.json()) as {
        pending_edits: {
          id: string;
          source_start: number;
          source_end: number;
        }[];
      };
      expect(
        project.pending_edits.find((edit) => edit.id === id),
      ).toMatchObject({
        source_start: 0,
        source_end: 1.5,
      });
    });
  });
}
