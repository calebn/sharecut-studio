import fs from "node:fs";
import { expect, type Page, test } from "@playwright/test";
import { createRelocatedE2eProject } from "./liveProject";
import { withShareableProject } from "./shareableProject";
import { openPanel, openProject } from "./stageNav";

const CLIP = "clip_53f0f87f";
const SUMMARY = "Move the reference clip to 5 s";

function heldProject(prefix: string) {
  const copy = createRelocatedE2eProject(prefix);
  const data = JSON.parse(fs.readFileSync(copy.projectPath, "utf8"));
  data.editorial.edit_decisions = [
    {
      id: "cmd_held1",
      proposal_origin: "programmatic",
      boundary_intent: "programmatic",
      track_id: "reference",
      type: "command",
      applied: false,
      review_required: true,
      start: 0,
      end: 5,
      timebase: "timeline",
      reason: SUMMARY,
      author: "agent:claude-code",
      command_proposal: {
        command_type: "MoveClips",
        payload: {
          clips: [{ clip_id: CLIP, timeline_start: 5, track_id: "reference" }],
        },
        proposed_command_id: "held-move",
        base_head_id: "root",
        summary: SUMMARY,
        overrides_audio_checks: false,
      },
    },
  ];
  data.editorial.edit_log = [];
  fs.writeFileSync(copy.projectPath, `${JSON.stringify(data, null, 2)}\n`);
  return copy;
}

const saved = (path: string) => JSON.parse(fs.readFileSync(path, "utf8"));
const clipStart = (path: string) =>
  saved(path).timeline.clips.find((c: { id: string }) => c.id === CLIP)
    .timeline_start;

async function openQueue(page: Page, projectPath: string) {
  await openProject(page, projectPath, { stage: "review" });
  await openPanel(page, "queue");
  await expect(page.locator(".rv-stage")).toBeVisible();
}

test("a held agent command shows its agent and summary, and Approve applies it credited to the agent", async ({
  page,
}) => {
  await withShareableProject(
    async (projectPath) => {
      await openQueue(page, projectPath);
      const row = page.locator(".sys-queue-main", { hasText: SUMMARY });
      await expect(row).toBeVisible();
      await row.click();
      const stage = page.locator(".rv-stage");
      await expect(stage).toContainText(SUMMARY);
      await expect(stage).toContainText("Suggested by Claude Code");
      expect(clipStart(projectPath)).toBe(0);

      const approved = page.waitForResponse(
        (reply) =>
          reply.request().postDataJSON()?.type === "ApproveEdits" && reply.ok(),
      );
      await stage.getByRole("button", { name: "Approve", exact: true }).click();
      await approved;

      await expect(
        page.locator(".sys-queue-main", { hasText: SUMMARY }),
      ).toHaveCount(0);
      await expect.poll(() => clipStart(projectPath)).toBe(5);
      const entries = saved(projectPath).history.entries;
      expect(entries[entries.length - 1].author).toBe("agent:claude-code");
      expect(saved(projectPath).editorial.edit_decisions).toEqual([]);
    },
    undefined,
    heldProject,
  );
});

test("Reject drops a held agent command and changes nothing else", async ({
  page,
}) => {
  await withShareableProject(
    async (projectPath) => {
      await openQueue(page, projectPath);
      await page.locator(".sys-queue-main", { hasText: SUMMARY }).click();
      const rejected = page.waitForResponse(
        (reply) =>
          reply.request().postDataJSON()?.type === "RejectEdits" && reply.ok(),
      );
      await page
        .locator(".rv-stage")
        .getByRole("button", { name: /Reject/ })
        .click();
      await rejected;
      await expect(
        page.locator(".sys-queue-main", { hasText: SUMMARY }),
      ).toHaveCount(0);
      expect(clipStart(projectPath)).toBe(0);
    },
    undefined,
    heldProject,
  );
});
