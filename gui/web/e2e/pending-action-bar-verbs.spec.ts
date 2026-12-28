import { expect, type Page } from "@playwright/test";
import { waiveRefineGate } from "./documentCommand";
import { test } from "./isolatedProject";
import { openSuggestedPendingEdit } from "./pendingEdit";
import { openPhoneTimeline } from "./phoneTimeline";
import { inspectSelection, openProject } from "./stageNav";
import { projectJson } from "./touchTimeline";

const APPROVED = {
  ok: true,
  history_head_id: "e2e-head",
  review_result: { count: 1, held: [] },
  command: { payload: { result: { count: 1 } } },
};

const FILLER = { reason: "filler:um", inspect: false };

const editActions = (page: Page) =>
  page.getByRole("toolbar", { name: /^(Selection|Edit) actions$/ });

async function withSuggestion(
  page: Page,
  projectPath: string,
  phone: boolean,
  run: () => Promise<void>,
): Promise<void> {
  await openSuggestedPendingEdit(page, projectPath, FILLER);
  if (phone) {
    await page.setViewportSize({ width: 390, height: 844 });
    await openPhoneTimeline(page);
  }
  await run();
}

for (const shell of [
  { name: "desktop", phone: false },
  { name: "phone", phone: true },
]) {
  test.describe(`${shell.name}: a cut suggestion's verbs are the Action bar's`, () => {
    test.use({
      viewport: { width: 1280, height: 800 },
      hasTouch: shell.phone,
      isMobile: shell.phone,
    });

    test("Cut on the bar decides it once and the Action bar is the only bar", async ({
      page,
      isolatedProject,
    }) => {
      const approvals: Record<string, unknown>[] = [];
      await page.route("**/api/document/command**", async (route) => {
        const body = route.request().postDataJSON() as {
          type?: string;
          payload?: Record<string, unknown>;
        } | null;
        if (body?.type !== "ApproveEdits") return route.continue();
        approvals.push(body.payload ?? {});
        return route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify(APPROVED),
        });
      });
      await withSuggestion(page, isolatedProject, shell.phone, async () => {
        await expect(editActions(page)).toHaveCount(1);
        const cut = editActions(page).getByRole("button", {
          name: "Cut",
          exact: true,
        });
        await expect(cut).toBeVisible();
        await expect(
          editActions(page).getByRole("button", { name: "Keep", exact: true }),
        ).toBeVisible();
        await cut.click();
        await expect.poll(() => approvals.length).toBe(1);
        await expect(
          page
            .getByRole("region", { name: "Status messages" })
            .getByText("Approved 1 pending edit", { exact: true }),
        ).toBeVisible();
        await expect(cut).toHaveCount(0);
      });
    });

    test("Inspect on the bar puts focus on the Start field", async ({
      page,
      isolatedProject,
    }) => {
      await withSuggestion(page, isolatedProject, shell.phone, async () => {
        await inspectSelection(page);
        await expect(
          page.getByLabel("Source start", { exact: true }),
        ).toBeFocused();
      });
    });
  });
}

test.describe("desktop: a guest-suggested remove says Cut and Keep", () => {
  test.use({ viewport: { width: 1280, height: 800 } });

  test("Cut on the bar approves it and its name carries no code or author", async ({
    page,
    isolatedProject,
  }) => {
    const commands: string[] = [];
    page.on("request", (request) => {
      if (!request.url().includes("/api/document/command")) return;
      const type = (request.postDataJSON() as { type?: string } | null)?.type;
      if (type) commands.push(type);
    });
    const editId = await openSuggestedPendingEdit(page, isolatedProject, {
      reason: "guest:suggest",
      inspect: false,
    });
    // The real server refuses ApproveEdits until the transcript-refine gate
    // is settled; this test is about the verb, so waive it as a host would.
    const waived = await waiveRefineGate(
      page,
      "e2e pending action bar verbs",
      isolatedProject,
    );
    expect(waived.ok(), await waived.text()).toBe(true);
    const bar = editActions(page);
    await expect(
      bar.getByRole("button", { name: "Keep", exact: true }),
    ).toBeVisible();
    await expect(
      bar.getByRole("button", { name: /^(Approve|Reject)$/ }),
    ).toHaveCount(0);
    const hit = page.locator(`[data-pending-id="${editId}"] .pending-hit`);
    await expect(hit).toHaveAttribute("aria-label", /^Suggested cut /);
    await expect(hit).not.toHaveAttribute("aria-label", /remove|guest|pending/);
    await bar.getByRole("button", { name: "Cut", exact: true }).click();
    await expect
      .poll(async () =>
        (await projectJson(page, isolatedProject)).pending_edits.map(
          ({ id }) => id,
        ),
      )
      .not.toContain(editId);
    expect(commands).toContain("ApproveEdits");
  });
});

const REFINE_REFUSAL = {
  status: 409,
  contentType: "application/json",
  headers: { "X-Sharecut-Error-Code": "transcript_refine_required" },
  body: JSON.stringify({
    detail: "Transcript refine is required before focus/tighten/NL edits.",
  }),
};

test.describe("desktop: Keep, a refused Cut and an edge drag still settling", () => {
  test.use({ viewport: { width: 1280, height: 800 } });

  test("Keep on the bar rejects the suggestion through the real server", async ({
    page,
    isolatedProject,
  }) => {
    const commands: string[] = [];
    page.on("request", (request) => {
      if (!request.url().includes("/api/document/command")) return;
      const type = (request.postDataJSON() as { type?: string } | null)?.type;
      if (type) commands.push(type);
    });
    const editId = await openSuggestedPendingEdit(
      page,
      isolatedProject,
      FILLER,
    );
    const pending = async () =>
      (await projectJson(page, isolatedProject)).pending_edits.map(
        ({ id }) => id,
      );
    await expect.poll(pending).toEqual([editId]);
    await editActions(page)
      .getByRole("button", { name: "Keep", exact: true })
      .click();
    await expect.poll(pending).not.toContain(editId);
    expect(commands).toContain("RejectEdits");
    expect(commands).not.toContain("ApproveEdits");
  });

  test("a Cut the server refuses for the transcript check opens the sheet to Cut anyway", async ({
    page,
    isolatedProject,
  }) => {
    await page.route("**/api/document/command**", async (route) => {
      const body = route.request().postDataJSON() as { type?: string } | null;
      if (body?.type === "ApproveEdits") return route.fulfill(REFINE_REFUSAL);
      return route.continue();
    });
    await withSuggestion(page, isolatedProject, false, async () => {
      await editActions(page)
        .getByRole("button", { name: "Cut", exact: true })
        .click();
      const status = page.getByRole("region", { name: "Status messages" });
      await expect(status).toContainText(/transcript isn.t checked yet/i);
      await status.getByRole("button", { name: "Open Inspect" }).click();
      await expect(
        page.getByRole("button", { name: "Cut anyway" }),
      ).toBeVisible();
    });
  });

  test("Cut waits for an edge drag's snap lookup and save instead of cutting the old bounds", async ({
    page,
    isolatedProject,
  }) => {
    const sent: string[] = [];
    page.on("request", (request) => {
      if (!request.url().includes("/api/document/command")) return;
      const type = (request.postDataJSON() as { type?: string } | null)?.type;
      if (type === "ApproveEdits" || type === "UpdatePendingEdit")
        sent.push(type);
    });
    let releaseSnap: () => void = () => {};
    const snapGate = new Promise<void>((resolve) => {
      releaseSnap = resolve;
    });
    await page.route("**/api/waveform-snap**", async (route) => {
      await snapGate;
      await route.continue();
    });
    await withSuggestion(page, isolatedProject, false, async () => {
      const region = page.locator(".pending-overlay.selected").first();
      const hit = region.locator(".pending-hit");
      await hit.focus();
      for (
        let step = 0;
        step < 12 && ((await region.boundingBox())?.width ?? 0) < 132;
        step += 1
      )
        await page.keyboard.press("=");
      const end = region.locator(".pending-handle.end");
      await expect(end).toBeVisible();
      const box = (await end.boundingBox())!;
      const x = box.x + box.width / 2;
      const y = box.y + box.height / 2;
      await page.mouse.move(x, y);
      await page.mouse.down();
      await page.mouse.move(x - 40, y, { steps: 6 });
      await page.mouse.up();
      const cut = editActions(page).getByRole("button", {
        name: "Cut",
        exact: true,
      });
      const keep = editActions(page).getByRole("button", {
        name: "Keep",
        exact: true,
      });
      await expect(cut).toBeDisabled();
      await expect(keep).toBeDisabled();
      await page.keyboard.press("Delete");
      expect(sent).toEqual([]);
      releaseSnap();
      await expect.poll(() => sent).toEqual(["UpdatePendingEdit"]);
      await expect(cut).toBeEnabled();
    });
  });
});

for (const shell of [
  { name: "desktop", width: 1280, height: 800, touch: false },
  { name: "phone", width: 390, height: 844, touch: true },
]) {
  test.describe(`${shell.name}: B with nothing selected`, () => {
    test.use({
      viewport: { width: shell.width, height: shell.height },
      hasTouch: shell.touch,
      isMobile: shell.touch,
    });

    test("says so calmly, and plays once a suggestion is selected", async ({
      page,
      isolatedProject,
    }) => {
      const calm = "Select a suggestion to hear it applied.";
      const toast = page.locator(".ui-toast-region--app .ui-toast");
      await openProject(page, isolatedProject);
      await page.keyboard.press("b");
      const sentence = toast.getByText(calm, { exact: true });
      await expect(sentence).toBeVisible();
      await expect(sentence).toBeInViewport();
      await expect(toast.filter({ hasText: calm })).toHaveClass("ui-toast");
      if (shell.touch) return;
      await withSuggestion(page, isolatedProject, false, async () => {
        const preview = page.waitForRequest((request) =>
          request.url().includes("/api/pending-preview?"),
        );
        await page.keyboard.press("b");
        await preview;
      });
    });
  });
}
