import fs from "node:fs";
import { expect, test } from "@playwright/test";
import type { ProjectView } from "../src/types/project";
import { assertDisposableE2eProject } from "./env";
import { createRelocatedE2eProject } from "./liveProject";
import { silenceWav, withShareableProject } from "./shareableProject";
import { openPanel, openProject } from "./stageNav";

type Seeded = {
  timeline: {
    tracks: {
      id: string;
      role: string;
      media: { path: string; duration_sec: number };
      transcript?: unknown;
    }[];
    clips: Record<string, unknown>[];
    duration_sec: number;
  };
  editorial: {
    chapters: { time: number; title: string }[];
    edit_decisions?: Record<string, unknown>[];
  };
  transcripts: Record<string, unknown>;
};

const standardNames = ["Earlier chapter", "Inside chapter", "Later chapter"];
const blankNames = [" \u0085", "\ufeff", "Later chapter"];
const longNames = [
  'A long chapter title, with "quoted words" and a detailed description of the opening conversation about the project',
  'A long chapter title, with "quoted words" and a detailed description of the opening conversation about the project',
  "Later chapter",
];

function rippleChapterProject(prefix: string, names = standardNames) {
  const fixture = createRelocatedE2eProject(prefix);
  assertDisposableE2eProject(fixture.projectPath);
  const project = JSON.parse(
    fs.readFileSync(fixture.projectPath, "utf8"),
  ) as Seeded;
  const track = project.timeline.tracks.find((row) => row.role === "dialogue");
  if (!track) throw new Error("Missing synthetic dialogue track");
  track.media.duration_sec = 40;
  fs.writeFileSync(
    `${fixture.workspaceDir}/${track.media.path}`,
    silenceWav(40),
  );
  delete track.transcript;
  project.timeline.tracks = [track];
  project.timeline.clips = [
    { id: "before", start: 0, end: 10.6 },
    { id: "middle", start: 10.6, end: 30 },
    { id: "after", start: 30, end: 40 },
  ].map(({ id, start, end }) => ({
    id,
    track_id: track.id,
    source_id: null,
    timeline_start: start,
    source_start: start,
    source_end: end,
    fade_in_ms: 0,
    fade_out_ms: 0,
    join_in_mode: "fade",
    mute_regions: [],
  }));
  project.timeline.duration_sec = 40;
  project.editorial.chapters = [
    { time: 10, title: names[0] },
    { time: 20, title: names[1] },
    { time: 30.1, title: names[2] },
  ];
  project.transcripts = {};
  fs.writeFileSync(fixture.projectPath, JSON.stringify(project));
  return fixture;
}

for (const action of [
  { label: "ripple delete", shortcut: "ControlOrMeta+Backspace" },
  { label: "Cut to clipboard", shortcut: "ControlOrMeta+x" },
  {
    label: "grouped ripple and gap delete",
    shortcut: "ControlOrMeta+Backspace",
    grouped: true,
  },
  {
    label: "compact viewport with long duplicate names",
    shortcut: "ControlOrMeta+Backspace",
    compact: true,
  },
  {
    label: "legacy blank chapter titles",
    shortcut: "ControlOrMeta+Backspace",
    blank: true,
  },
]) {
  test(`host ${action.label} names both actually dropped chapters, and Undo restores them`, async ({
    page,
  }) => {
    if (action.compact) await page.setViewportSize({ width: 960, height: 600 });
    const names = action.blank
      ? blankNames
      : action.compact
        ? longNames
        : standardNames;
    await withShareableProject(
      async (projectPath) => {
        const snapshot = async () => {
          const response = await page.request.get(
            `/api/project?path=${encodeURIComponent(projectPath)}&phase=full`,
          );
          expect(response.ok()).toBe(true);
          const project = (await response.json()) as ProjectView;
          return { chapters: project.chapters, clips: project.clips.tracks };
        };
        const before = await snapshot();
        expect(before.chapters.map(({ title }) => title)).toEqual(names);
        await openProject(page, projectPath, { stage: "edit" });
        const middle = page.locator('[data-clip-id="middle"] .clip-hit');
        await expect(middle).toBeVisible();
        await middle.click();
        const response = page.waitForResponse(
          (reply) =>
            reply.url().includes("/api/document/command") &&
            reply.request().postDataJSON()?.type === "DeleteClip",
        );
        await page.keyboard.press(action.shortcut);
        expect((await response).ok()).toBe(true);
        await expect
          .poll(async () =>
            (await snapshot()).chapters.map(({ title }) => title),
          )
          .toEqual(["Later chapter"]);
        const toast = page.locator(".ui-toast-region--app .ui-toast");
        await expect(toast).toContainText(
          action.blank
            ? "Removed chapters: A chapter, A chapter"
            : `Removed chapters: ${names
                .slice(0, 2)
                .map((name) => JSON.stringify(name))
                .join(", ")}`,
        );
        if (action.compact) {
          const undo = toast.getByRole("button", { name: "Undo", exact: true });
          await expect(undo).toBeInViewport();
          const message = toast.locator(".ui-toast-message");
          await expect(message).toBeInViewport();
          const geometry = await message.evaluate((el) => ({
            horizontalOverflow: el.scrollWidth > el.clientWidth + 1,
            height: el.clientHeight,
          }));
          expect(geometry.horizontalOverflow).toBe(false);
          expect(geometry.height).toBeGreaterThan(0);
        }
        if (action.grouped) {
          const surviving = await snapshot();
          await page.locator('[data-clip-id="before"] .clip-hit').click();
          const next = page.waitForResponse(
            (reply) =>
              reply.url().includes("/api/document/command") &&
              reply.request().postDataJSON()?.type === "DeleteClip",
          );
          await page.keyboard.press("Backspace");
          expect((await next).ok()).toBe(true);
          await expect(toast).toContainText(
            /2 deletes.*Removed chapters.*Earlier chapter.*Inside chapter/,
          );
          expect((await snapshot()).chapters).toEqual(surviving.chapters);
          expect((await snapshot()).clips).not.toEqual(surviving.clips);
          await toast
            .getByRole("button", { name: "Undo all", exact: true })
            .click();
        } else {
          await toast
            .getByRole("button", { name: "Undo", exact: true })
            .click();
        }
        await expect.poll(snapshot).toEqual(before);
      },
      undefined,
      (prefix) => rippleChapterProject(prefix, names),
    );
  });
}

test("host Review approval names dropped chapters and Undo restores them", async ({
  page,
}) => {
  await withShareableProject(
    async (projectPath) => {
      const snapshot = async () => {
        const response = await page.request.get(
          `/api/project?path=${encodeURIComponent(projectPath)}&phase=full`,
        );
        expect(response.ok()).toBe(true);
        const project = (await response.json()) as ProjectView;
        return { chapters: project.chapters, clips: project.clips.tracks };
      };
      const before = await snapshot();
      expect(before.chapters.map(({ title }) => title)).toEqual(standardNames);
      await openProject(page, projectPath, { stage: "review" });
      await openPanel(page, "queue");
      await expect(page.locator(".rv-stage")).toBeVisible();
      // The fixture has no transcript, so there is no transcript check.
      await expect(
        page.getByRole("button", { name: "Checks, 0" }),
      ).toBeVisible();
      await page.locator(".sys-queue-main", { hasText: "0:11" }).click();
      await expect(page.locator(".rv-stage h2")).toHaveText("Suggestion");
      await page
        .locator(".rv-stage")
        .getByRole("button", { name: "Cut", exact: true })
        .click();
      const response = page.waitForResponse(
        (reply) =>
          reply.url().includes("/api/document/command") &&
          reply.request().postDataJSON()?.type === "ApproveEdits",
      );
      await page
        .locator(".rv-stage")
        .getByRole("button", { name: "Cut anyway", exact: true })
        .click();
      expect((await response).ok()).toBe(true);
      await expect
        .poll(async () => (await snapshot()).chapters.map(({ title }) => title))
        .toEqual(["Later chapter"]);
      const toast = page.locator(".ui-toast-region--app .ui-toast");
      await expect(toast).toContainText(
        'Removed chapters: "Earlier chapter", "Inside chapter"',
      );
      await toast.getByRole("button", { name: "Undo", exact: true }).click();
      await expect.poll(snapshot).toEqual(before);
    },
    undefined,
    (prefix) => {
      const fixture = rippleChapterProject(prefix, standardNames);
      const project = JSON.parse(
        fs.readFileSync(fixture.projectPath, "utf8"),
      ) as Seeded;
      const track = project.timeline.tracks[0];
      project.timeline.clips = [
        {
          id: "whole",
          track_id: track.id,
          source_id: null,
          timeline_start: 0,
          source_start: 0,
          source_end: 40,
          fade_in_ms: 0,
          fade_out_ms: 0,
          join_in_mode: "fade",
          mute_regions: [],
        },
      ];
      project.editorial.edit_decisions = [
        {
          id: "cut-drop",
          track_id: track.id,
          type: "remove",
          start: 10.6,
          end: 30,
          timebase: "source",
          scope: "session",
          reason: "guest:suggest",
          applied: false,
          review_required: true,
          proposal_origin: "programmatic",
          boundary_intent: "programmatic",
        },
      ];
      fs.writeFileSync(fixture.projectPath, JSON.stringify(project));
      return fixture;
    },
  );
});
