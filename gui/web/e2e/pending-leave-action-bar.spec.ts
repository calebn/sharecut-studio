import fs from "node:fs";
import { expect } from "@playwright/test";
import { test } from "./isolatedProject";
import { openSuggestedPendingEdit } from "./pendingEdit";
import { projectJson } from "./touchTimeline";

const LEAVE = { reason: "filler:acoustic:possible_word", inspect: false };

const clipCount = (projectPath: string): number =>
  JSON.parse(fs.readFileSync(projectPath, "utf8")).timeline.clips.length;

test.use({ viewport: { width: 1280, height: 800 } });

test("the Action bar Leave button dismisses a leave suggestion and Undo restores it", async ({
  page,
  isolatedProject,
}) => {
  const clipsBefore = clipCount(isolatedProject);
  const commands: string[] = [];
  page.on("request", (request) => {
    if (!request.url().includes("/api/document/command")) return;
    const type = (request.postDataJSON() as { type?: string } | null)?.type;
    if (type) commands.push(type);
  });
  const editId = await openSuggestedPendingEdit(page, isolatedProject, LEAVE);
  const pending = async () =>
    (await projectJson(page, isolatedProject)).pending_edits.map(
      ({ id }) => id,
    );
  await expect.poll(pending).toEqual([editId]);
  const bar = page.getByRole("toolbar", { name: /^(Selection|Edit) actions$/ });
  await expect(
    bar.getByRole("button", { name: "Approve", exact: true }),
  ).toHaveCount(0);
  await bar.getByRole("button", { name: "Leave", exact: true }).click();
  await expect(
    page.getByRole("region", { name: "Status messages" }),
  ).toContainText(/Left|Leave|Applied|dismiss/i);
  await expect.poll(pending).not.toContain(editId);
  expect(clipCount(isolatedProject)).toBe(clipsBefore);
  expect(commands).not.toContain("ApproveEdits");

  await page
    .getByRole("region", { name: "Status messages" })
    .getByRole("button", { name: /^Undo/ })
    .click();
  await expect.poll(pending).toContain(editId);
  expect(clipCount(isolatedProject)).toBe(clipsBefore);
});
