import fs from "node:fs";
import { expect, type Page, test } from "@playwright/test";
import { createRelocatedE2eProject } from "./liveProject";
import { withShareableProject } from "./shareableProject";
import { openPanel, openProject } from "./stageNav";

const DECISION = {
  proposal_origin: "programmatic",
  boundary_intent: "programmatic",
  track_id: "reference",
  type: "remove",
  applied: false,
  review_required: true,
};

function queueProject(prefix: string) {
  const copy = createRelocatedE2eProject(prefix);
  const data = JSON.parse(fs.readFileSync(copy.projectPath, "utf8"));
  data.editorial.edit_decisions = [
    { ...DECISION, id: "a", start: 2, end: 3, reason: "guest:suggest" },
    {
      ...DECISION,
      id: "laugh",
      start: 10,
      end: 11,
      reason: "filler:acoustic:likely_laugh",
    },
  ];
  data.editorial.edit_log = [];
  fs.writeFileSync(copy.projectPath, `${JSON.stringify(data, null, 2)}\n`);
  return copy;
}

const UNSURE_WORD = 15;

function groupProject(prefix: string) {
  const copy = createRelocatedE2eProject(prefix);
  const data = JSON.parse(fs.readFileSync(copy.projectPath, "utf8"));
  data.editorial.edit_decisions = [
    { ...DECISION, id: "um-1", start: 3.6, end: 3.8, reason: "filler:um" },
    { ...DECISION, id: "um-2", start: 6.25, end: 6.45, reason: "filler:um" },
    { ...DECISION, id: "um-3", start: 8.0, end: 8.2, reason: "filler:um" },
  ];
  data.editorial.edit_log = [];
  const track = data.transcripts.per_track.find(
    (t: { track_id: string }) => t.track_id === "reference",
  );
  track.words[UNSURE_WORD].confidence = 0.4;
  fs.writeFileSync(copy.projectPath, `${JSON.stringify(data, null, 2)}\n`);
  return copy;
}

async function openQueue(page: Page, projectPath: string) {
  await openProject(page, projectPath, { stage: "review" });
  await openPanel(page, "queue");
  await expect(page.locator(".rv-stage")).toBeVisible();
}

const selectedRow = (page: Page) =>
  page.locator('.sys-queue-main[aria-current="true"]');

test("Keep, then Undo from the toast returns the row selected with focus on the stage", async ({
  page,
}) => {
  await withShareableProject(
    async (projectPath) => {
      await openQueue(page, projectPath);
      // Wait for the transcript check before Keep chooses the next row.
      await expect(
        page.getByRole("button", { name: "Checks, 1" }),
      ).toBeVisible();
      await page.locator(".sys-queue-main", { hasText: "0:02" }).click();
      await expect(selectedRow(page)).toContainText("0:02");
      await page
        .locator(".rv-stage")
        .getByRole("button", { name: "Keep", exact: true })
        .click();
      const toast = page.locator(".ui-toast-region--app");
      await expect(toast.getByText("Kept", { exact: true })).toBeVisible();
      await expect(
        page.getByRole("heading", {
          name: "Check the transcript before cutting",
        }),
      ).toBeVisible();
      await toast.getByRole("button", { name: /undo/i }).click();
      await expect(selectedRow(page)).toContainText("0:02");
      await expect(page.locator(".rv-stage")).toBeFocused();
    },
    undefined,
    queueProject,
  );
});

test("Lower on a laugh writes a lowered span into the clip", async ({
  page,
}) => {
  await withShareableProject(
    async (projectPath) => {
      await openQueue(page, projectPath);
      await page.locator(".sys-queue-main", { hasText: "0:10" }).click();
      const stage = page.locator(".rv-stage");
      await stage.getByRole("button", { name: "Lower", exact: true }).click();
      await expect(
        page.locator(".ui-toast-region--app").getByText(/^Lower/),
      ).toBeVisible();
      const lowered = await page.evaluate(async (path) => {
        const url = `/api/project?path=${encodeURIComponent(path)}&phase=shell`;
        const { clips } = await (await fetch(url)).json();
        return (JSON.stringify(clips).match(/"gain_db":-?\d/g) ?? []).length;
      }, projectPath);
      expect(lowered).toBeGreaterThan(0);
    },
    undefined,
    queueProject,
  );
});

test("Cut all cuts the group's sure cuts at once, leaves the unsure one, and one Undo restores them", async ({
  page,
}) => {
  await withShareableProject(
    async (projectPath) => {
      await openQueue(page, projectPath);
      const fillers = page.getByRole("region", { name: "Fillers" });
      const rows = fillers.locator(".sys-queue-main");
      await expect(rows).toHaveCount(3);
      await expect(
        page.getByText("Check the transcript before cutting", { exact: true }),
      ).toBeVisible();
      await fillers.getByRole("button", { name: "Cut all 2" }).click();
      await page.getByRole("button", { name: "Cut anyway" }).click();

      await expect(rows).toHaveCount(1);
      await expect(rows).toContainText("0:08");
      await expect(
        fillers.getByRole("button", { name: /^Cut all/ }),
      ).toHaveCount(0);

      await page
        .locator(".ui-toast-region--app")
        .getByRole("button", { name: /undo/i })
        .click();
      await expect(rows).toHaveCount(3);
      await expect(
        fillers.getByRole("button", { name: "Cut all 2" }),
      ).toBeVisible();
    },
    undefined,
    groupProject,
  );
});
