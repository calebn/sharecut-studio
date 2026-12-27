import fs from "node:fs";
import { expect, test } from "@playwright/test";
import type { ProjectView } from "../src/types/project";
import { expectPageAxeClean } from "./axe";
import { e2eProjectPath } from "./env";
import { hostOfflineQueueCount } from "./offlineQueue";
import { PLAYBACK_ADVANCE_SEC, playButton } from "./playback";
import { interceptCommentCommands, postHostComment } from "./queuedComment";
import { createScriptRecordingIdentityProject } from "./scriptRecordingIdentityProject";
import { seatedRows } from "./seatedRows";
import { withShareableProject } from "./shareableProject";
import { goToStage, openPanel, openProject, setAudition } from "./stageNav";
import { parseTimecodeSec } from "./timecode";
import { openScript } from "./transcriptEdit";

test.describe("ShareCut Studio smoke", () => {
  test("loads fixture project shell and is axe-clean on chrome", async ({
    page,
  }) => {
    await openProject(page, e2eProjectPath);

    await expect(page.getByRole("heading", { level: 1 })).toContainText(
      /aligned dialogue/i,
    );
    await expect(
      page.getByRole("button", { name: "Play", exact: true }),
    ).toBeVisible();
    await expect(page.getByRole("region", { name: "Script" })).toBeVisible();
    await openPanel(page, "comments");
    await expect(
      page.getByRole("region", { name: "Review queue" }),
    ).toBeVisible();
    await expect(
      page.getByRole("region", { name: "Queue", exact: true }),
    ).toBeVisible();
    await expect(page.locator(".stage-frame")).toBeVisible();

    await expectPageAxeClean(page);
  });
  test("Record has no Player: playing stops on entry, L is refused with a calm status, and leaving never resumes it", async ({
    page,
  }) => {
    await openProject(page, e2eProjectPath);
    await setAudition(page, "raw");
    const clock = page.locator(".stage-frame-player .sys-player-now");
    const start = parseTimecodeSec(await clock.innerText());
    await playButton(page).click();
    await expect(page.getByRole("button", { name: "Pause" })).toBeVisible();
    await expect
      .poll(async () => parseTimecodeSec(await clock.innerText()))
      .toBeGreaterThan(start + PLAYBACK_ADVANCE_SEC);

    await goToStage(page, "record");
    await page.keyboard.press("l");
    await expect(
      page.locator('.stage-frame > .sr-only[role="status"]'),
    ).toHaveText("Record has no player.");
    await goToStage(page, "edit");

    await expect(playButton(page)).toBeVisible();
    await expect(page.getByRole("button", { name: "Pause" })).toHaveCount(0);
    const held = await clock.innerText();
    expect(parseTimecodeSec(held)).toBeGreaterThan(
      start + PLAYBACK_ADVANCE_SEC,
    );
    await page.evaluate(
      () =>
        new Promise<void>((resolve) => {
          let frames = 0;
          const step = () =>
            ++frames >= 60 ? resolve() : requestAnimationFrame(step);
          step();
        }),
    );
    await expect(page.getByRole("button", { name: "Pause" })).toHaveCount(0);
    expect(await clock.innerText()).toBe(held);
  });

  test("shows a queued host comment without a false submission error", async ({
    page,
  }) => {
    const { commands, setOffline } = await interceptCommentCommands(page);
    await openProject(page, e2eProjectPath);
    await postHostComment(page, "Queued review note");
    await expect.poll(() => commands.length).toBe(1);
    await expect
      .poll(() => hostOfflineQueueCount(page, e2eProjectPath))
      .toBe(1);
    await expect(
      page.getByRole("group", {
        name: /^Needs attention\. 1 pending(?:,|$)/,
      }),
    ).toBeVisible();
    await expect(
      page.getByText("AddComment did not return a comment"),
    ).toHaveCount(0);
    await expect(
      page
        .locator(".rv-compose")
        .getByRole("textbox", { name: "Comment", exact: true }),
    ).toHaveCount(0);

    setOffline(false);
    await page.evaluate(() => window.dispatchEvent(new Event("online")));
    await expect.poll(() => commands.length).toBe(2);
    expect(commands[1]).toMatchObject({
      command_id: commands[0]?.command_id,
      client_id: commands[0]?.client_id,
      client_seq: commands[0]?.client_seq,
      type: "AddComment",
    });
    await expect(
      page.getByRole("group", { name: /^Needs attention/ }),
    ).toHaveCount(0);
  });
});

test("Script Find keeps equal-index words in separate recordings beside a primary cut preview", async ({
  page,
}) => {
  await withShareableProject(
    async (projectPath) => {
      await page.setViewportSize({ width: 1440, height: 900 });
      await openProject(page, projectPath);
      const body = await openScript(page);
      const response = await page.request.get(
        `/api/project?path=${encodeURIComponent(projectPath)}&phase=full`,
      );
      expect(response.ok()).toBe(true);
      const project = (await response.json()) as ProjectView;
      const boundary = project.edit_boundaries?.find(
        (row) => row.left_clip_id === "left" && row.right_clip_id === "right",
      );
      expect(boundary?.cutaway_word_ids).toEqual([
        {
          track_id: "host",
          source_id: null,
          word_index: -2,
          text: "echo",
          start: 1.2,
          end: 1.5,
        },
      ]);
      const showCut = page.getByRole("button", {
        name: "Show cut text",
        exact: true,
      });
      if ((await showCut.getAttribute("aria-pressed")) !== "true")
        await showCut.click();
      await expect(showCut).toHaveAttribute("aria-pressed", "true");
      const echoes = body
        .locator(".sys-script-word")
        .filter({ hasText: /^echo$/ });
      await expect(echoes).toHaveCount(2);
      const cut = body.locator('.sys-script-word[data-word-key="host::-2"]');
      const other = body.locator(
        '.sys-script-word[data-word-key="host:other:1"]',
      );
      await expect(cut).toHaveText("echo");
      await expect(cut).toHaveAttribute("data-state", "cut");
      await expect(other).toHaveText("echo");
      await expect(other).not.toHaveAttribute("data-state", "cut");
      await page.getByRole("button", { name: "Find in transcript" }).click();
      const bar = page.getByRole("search", { name: "Find in transcript" });
      const field = bar.getByRole("searchbox", { name: "Find", exact: true });
      await field.fill("echo");
      await expect(bar).toContainText("1 of 1");
      await expect(other).toHaveAttribute("data-found");
      await expect(cut).not.toHaveAttribute("data-found");
      await field.fill("alpha omega");
      await expect(bar).toContainText("1 of 1");
      await expect(cut).not.toHaveAttribute("data-found");
      await field.fill("alpha echo");
      await expect(bar).toContainText("No matches");
      await field.fill("omega beta");
      await expect(bar).toContainText("No matches");
      await field.fill("beta echo");
      await expect(bar).toContainText("1 of 1");
    },
    undefined,
    createScriptRecordingIdentityProject,
  );
});

test("Script keeps a partially cut word once and leaves its seam editable", async ({
  page,
}) => {
  await withShareableProject(
    async (projectPath) => {
      await page.setViewportSize({ width: 1440, height: 900 });
      await openProject(page, projectPath);
      const body = await openScript(page);
      const response = await page.request.get(
        `/api/project?path=${encodeURIComponent(projectPath)}&phase=full`,
      );
      expect(response.ok()).toBe(true);
      const project = (await response.json()) as ProjectView;
      const boundary = project.edit_boundaries?.find(
        (row) => row.left_clip_id === "left" && row.right_clip_id === "right",
      );
      expect(boundary?.cutaway_word_ids).toEqual([
        {
          track_id: "host",
          source_id: null,
          word_index: -2,
          text: "echo",
          start: 1.2,
          end: 1.5,
        },
      ]);
      const kept = seatedRows(project.transcript)
        .filter((utterance) => !utterance.source_id)
        .flatMap((utterance) => utterance.words ?? [])
        .find((word) => word.word_index === 1 && word.mappable);
      expect(kept).toMatchObject({ timeline_start: 1.2, timeline_end: 1.35 });

      const showCut = page.getByRole("button", {
        name: "Show cut text",
        exact: true,
      });
      if ((await showCut.getAttribute("aria-pressed")) !== "true")
        await showCut.click();
      await expect(showCut).toHaveAttribute("aria-pressed", "true");
      await expect(body.locator('[data-word-key="host::1"]')).toHaveText(
        "echo",
      );
      await expect(body.locator('[data-word-key="host::-2"]')).toHaveCount(0);
      const seam = body
        .locator('[data-seam-id="eb:left:right"]')
        .getByRole("button", { name: /^Cut,/ });
      await expect(seam).toBeVisible();
      expect(await seam.getAttribute("aria-describedby")).toBeNull();
      await showCut.click();
      await expect(showCut).toHaveAttribute("aria-pressed", "false");
      await expect(seam).toBeVisible();
      await seam.click();
      await expect(seam).toHaveAttribute("aria-pressed", "true");
    },
    undefined,
    (prefix) => {
      const copy = createScriptRecordingIdentityProject(prefix);
      const data = JSON.parse(fs.readFileSync(copy.projectPath, "utf8")) as {
        timeline: {
          clips: Array<{
            id: string;
            source_end: number;
            timeline_start: number;
          }>;
        };
      };
      const left = data.timeline.clips.find((clip) => clip.id === "left");
      const right = data.timeline.clips.find((clip) => clip.id === "right");
      if (!left || !right) throw new Error("Missing primary clip join");
      left.source_end = 1.35;
      right.timeline_start = 1.35;
      fs.writeFileSync(copy.projectPath, JSON.stringify(data));
      return copy;
    },
  );
});
