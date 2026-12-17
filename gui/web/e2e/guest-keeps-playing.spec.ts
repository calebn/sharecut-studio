import { expect, type Page, test } from "@playwright/test";
import { postDocumentCommand, waiveRefineGate } from "./documentCommand";
import { withShareableProject } from "./shareableProject";
import {
  createReviewShare,
  openGuestShare,
  openHostShare,
} from "./shareNavigation";
import { parseTimecodeSec } from "./timecode";
import { withBrowserPages } from "./twoBrowserPages";

const PAUSED_NOTICE = "Playback paused because the episode changed.";

type Snapshot = {
  tracks: { id: string }[];
  clips: {
    tracks: Record<
      string,
      {
        id: string;
        track_id: string;
        source_start: number;
        timeline_start: number;
      }[]
    >;
  };
};

const play = (page: Page) =>
  page.getByRole("button", { name: "Play", exact: true });
const pause = (page: Page) =>
  page.getByRole("button", { name: "Pause", exact: true });

async function clockSec(page: Page): Promise<number> {
  return parseTimecodeSec(await page.locator(".sys-player-now").innerText());
}

async function snapshot(host: Page, projectPath: string): Promise<Snapshot> {
  const response = await host.request.get(
    `/api/project?path=${encodeURIComponent(projectPath)}&phase=full`,
  );
  expect(response.ok(), await response.text()).toBe(true);
  return (await response.json()) as Snapshot;
}

async function firstClip(host: Page, projectPath: string) {
  const clip = Object.values((await snapshot(host, projectPath)).clips.tracks)
    .flat()
    .at(0);
  if (!clip) throw new Error("project has no clips");
  return clip;
}

async function trimIn(host: Page, projectPath: string): Promise<void> {
  const clips = Object.values(
    (await snapshot(host, projectPath)).clips.tracks,
  ).flat();
  const clip = clips.at(0);
  if (!clip) throw new Error("project has no clips");
  const context = await host.request.post("/api/boundary/context", {
    data: {
      path: projectPath,
      target: { kind: "trim", clip_id: clip.id, edge: "in", mode: "ripple" },
      expected_geometry: clips,
    },
  });
  expect(context.ok(), await context.text()).toBe(true);
  const { token } = (await context.json()) as { token: string };
  await postDocumentCommand(
    host,
    "e2e-keep-playing-trim",
    "TrimClipEdge",
    {
      clip_id: clip.id,
      edge: "in",
      source_sec: clip.source_start + 1,
      mode: "ripple",
      expected_token: token,
    },
    projectPath,
  );
}

async function staysPlaying(guest: Page): Promise<void> {
  const before = await clockSec(guest);
  await expect
    .poll(() => clockSec(guest), { timeout: 10_000 })
    .toBeGreaterThan(before + 1.5);
  await expect(pause(guest)).toBeVisible();
  await expect(guest.getByText(PAUSED_NOTICE)).toHaveCount(0);
}

test("a live Commenter keeps playing across a host cut, move, trim and fade", async ({
  browser,
}) => {
  await withShareableProject(async (projectPath) => {
    await withBrowserPages(
      browser,
      [{}, { viewport: { width: 1280, height: 800 } }],
      async ([host, guest]) => {
        await openHostShare(host!, projectPath);
        const token = await createReviewShare(host!, projectPath, "commenter", {
          frozen: false,
        });
        await openGuestShare(guest!, token);
        const waived = await waiveRefineGate(
          host!,
          "e2e keep playing",
          projectPath,
        );
        expect(waived.ok(), await waived.text()).toBe(true);

        await play(guest!).click();
        await expect(pause(guest!)).toBeVisible();
        await staysPlaying(guest!);

        await postDocumentCommand(
          host!,
          "e2e-keep-playing-cut",
          "CutRange",
          { mode: "ripple", start: 2, end: 5 },
          projectPath,
        );
        await staysPlaying(guest!);

        const clip = await firstClip(host!, projectPath);
        await postDocumentCommand(
          host!,
          "e2e-keep-playing-move",
          "MoveClips",
          {
            clips: [
              {
                clip_id: clip.id,
                track_id: clip.track_id,
                timeline_start: clip.timeline_start + 1,
              },
            ],
          },
          projectPath,
        );
        await staysPlaying(guest!);

        await trimIn(host!, projectPath);
        await staysPlaying(guest!);

        const current = await firstClip(host!, projectPath);
        await postDocumentCommand(
          host!,
          "e2e-keep-playing-fade",
          "SetClipFade",
          { clip_id: current.id, fade_in_ms: 200, fade_out_ms: 200 },
          projectPath,
        );
        await staysPlaying(guest!);
      },
    );
  });
});

test("a live Commenter keeps playing through an audio change and stops when the new audio cannot be fetched", async ({
  browser,
}) => {
  await withShareableProject(async (projectPath) => {
    await withBrowserPages(
      browser,
      [{}, { viewport: { width: 1280, height: 800 } }],
      async ([host, guest]) => {
        await openHostShare(host!, projectPath);
        const token = await createReviewShare(host!, projectPath, "commenter", {
          frozen: false,
        });
        await openGuestShare(guest!, token);
        const trackId = (await snapshot(host!, projectPath)).tracks[0]?.id;
        if (!trackId) throw new Error("project has no track");

        await play(guest!).click();
        await expect(pause(guest!)).toBeVisible();

        await postDocumentCommand(
          host!,
          "e2e-keep-playing-fx",
          "AddEffect",
          { track_id: trackId, effect: "highpass", params: {} },
          projectPath,
        );
        await staysPlaying(guest!);

        await guest!.route(
          `**/api/review/${token}/daw/proxy/manifest*`,
          (route) => route.fulfill({ status: 500, body: "unavailable" }),
        );
        await postDocumentCommand(
          host!,
          "e2e-keep-playing-fx-2",
          "RemoveEffect",
          { track_id: trackId, effect: "highpass" },
          projectPath,
        );
        await expect(play(guest!)).toBeVisible({ timeout: 15_000 });
        await expect(guest!.getByText(PAUSED_NOTICE).first()).toBeVisible();
      },
    );
  });
});
