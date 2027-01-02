import { spawn } from "node:child_process";
import { once } from "node:events";
import fs from "node:fs";
import path from "node:path";
import { expect, type Page, test } from "@playwright/test";
import { createRelocatedE2eProject } from "./liveProject";
import { withShareableProject } from "./shareableProject";
import { goToStage, openPanel, openProject } from "./stageNav";

const CLIP = "clip_53f0f87f";
const SUMMARY = "Move clips (clips: 1)";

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
  data.meta.agent_review = "required";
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

const DEBLEED =
  "Run bleed removal on the dialogue tracks where it is turned on";

function heldDebleed(prefix: string) {
  const copy = heldProject(prefix);
  const data = saved(copy.projectPath);
  const item = data.editorial.edit_decisions[0];
  item.reason = DEBLEED;
  item.command_proposal = {
    ...item.command_proposal,
    command_type: "DebleedTracks",
    payload: { force: false },
    proposed_command_id: "held-debleed",
    summary: DEBLEED,
  };
  fs.writeFileSync(copy.projectPath, `${JSON.stringify(data, null, 2)}\n`);
  return copy;
}

const HOLD_LOCK =
  "import fcntl,sys; f=open(sys.argv[1],'w'); fcntl.flock(f,fcntl.LOCK_EX); print('held',flush=True); sys.stdin.read()";

async function holdRenderLock(projectPath: string) {
  const artifacts = path.join(path.dirname(projectPath), "artifacts");
  fs.mkdirSync(artifacts, { recursive: true });
  const holder = spawn("python3", [
    "-c",
    HOLD_LOCK,
    path.join(artifacts, "render.lock"),
  ]);
  await once(holder.stdout, "data");
  return () => holder.stdin.end();
}

async function approveDebleed(page: Page, projectPath: string) {
  await openQueue(page, projectPath);
  await page.locator(".sys-queue-main", { hasText: DEBLEED }).click();
  const stage = page.locator(".rv-stage");
  await stage.getByRole("button", { name: "Approve", exact: true }).click();
  await expect(stage.getByRole("button", { name: "Stop" })).toBeVisible();
  return stage;
}

test("an approved de-bleed runs in the background and then leaves the queue", async ({
  page,
}) => {
  await withShareableProject(
    async (projectPath) => {
      const release = await holdRenderLock(projectPath);
      const stage = await approveDebleed(page, projectPath);
      await expect(
        page
          .getByText("Removing bleed in the background. You can keep working.")
          .first(),
      ).toBeVisible();
      await expect(
        stage.getByRole("button", { name: /Reject/ }),
      ).toBeDisabled();
      await expect(
        stage.getByRole("button", { name: /Reject/ }),
      ).toHaveAttribute("data-tip", "Stop it first");
      await expect(
        stage.getByRole("button", { name: "Approve", exact: true }),
      ).toHaveCount(0);

      await goToStage(page, "edit");
      const indicator = page.getByRole("button", {
        name: "Stop bleed removal",
      });
      await expect(indicator).toBeVisible();
      release();
      await expect(indicator).toHaveCount(0, { timeout: 60_000 });
      await expect(page.getByText(/^Bleed removed/).first()).toBeVisible();
      await expect(
        page.getByRole("button", { name: "Undo", exact: true }).first(),
      ).toBeVisible();
      await expect
        .poll(() => saved(projectPath).editorial.edit_decisions)
        .toEqual([]);
    },
    undefined,
    heldDebleed,
  );
});

test("Stop returns a running de-bleed to the queue with the reason", async ({
  page,
}) => {
  await withShareableProject(
    async (projectPath) => {
      const release = await holdRenderLock(projectPath);
      const stage = await approveDebleed(page, projectPath);
      await stage.getByRole("button", { name: "Stop" }).click();
      await expect(stage).toContainText(
        "Bleed removal stopped. Approve again to redo it.",
        { timeout: 60_000 },
      );
      await expect(
        stage.getByRole("button", { name: "Approve", exact: true }),
      ).toBeEnabled();
      await expect(stage.getByRole("button", { name: /Reject/ })).toBeEnabled();
      expect(saved(projectPath).editorial.edit_decisions).toHaveLength(1);
      release();
    },
    undefined,
    heldDebleed,
  );
});

async function startAgentExport(page: Page, projectPath: string) {
  const origin = new URL(page.url()).origin;
  const headers: Record<string, string> = {
    Origin: origin,
    Accept: "application/json, text/event-stream",
    "Content-Type": "application/json",
    "mcp-protocol-version": "2025-06-18",
  };
  const post = (data: object) =>
    page.request.post(`${origin}/mcp`, { headers, data, timeout: 90_000 });
  const opened = await post({
    jsonrpc: "2.0",
    id: 1,
    method: "initialize",
    params: {
      protocolVersion: "2025-06-18",
      capabilities: {},
      clientInfo: { name: "claude-code", version: "0" },
    },
  });
  const session = opened.headers()["mcp-session-id"];
  if (session) headers["mcp-session-id"] = session;
  await post({ jsonrpc: "2.0", method: "notifications/initialized" });
  const call = post({
    jsonrpc: "2.0",
    id: 2,
    method: "tools/call",
    params: {
      name: "export_transcript",
      arguments: { project_path: projectPath },
    },
  });
  return { done: call.then((reply) => reply.text()) };
}

test("an agent job started after Approve leaves the de-bleed stoppable and announced", async ({
  page,
}) => {
  await withShareableProject(
    async (projectPath) => {
      const release = await holdRenderLock(projectPath);
      const stage = await approveDebleed(page, projectPath);
      const agent = await startAgentExport(page, projectPath);
      await page.waitForResponse(
        async (reply) =>
          reply.url().includes("/api/pipeline/status") &&
          (await reply.json()).job?.kind === "agent",
        { timeout: 30_000 },
      );
      await expect(stage.getByRole("button", { name: "Stop" })).toBeVisible();
      await expect(
        stage.getByRole("button", { name: /Reject/ }),
      ).toBeDisabled();
      release();
      await expect(page.getByText(/^Bleed removed/).first()).toBeVisible({
        timeout: 60_000,
      });
      await expect(
        page.getByRole("button", { name: "Undo", exact: true }).first(),
      ).toBeVisible();
      await agent.done;
    },
    undefined,
    heldDebleed,
  );
});
