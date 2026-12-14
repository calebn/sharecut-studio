import fs from "node:fs";
import { expect, type Page, test } from "@playwright/test";
import { installAudioTap, TapRecorder } from "./audioTap";
import { expectPausedClockToHold, playButton, seekTo } from "./playback";
import { createScriptRecordingIdentityProject } from "./scriptRecordingIdentityProject";
import { switchE2eProject, withShareableProject } from "./shareableProject";
import { openProjectWithPreparedPlayback, setAudition } from "./stageNav";
import { framesBetween } from "./tapTimeline";
import { parseTimecodeSec } from "./timecode";
import { loudestRms } from "./toneAnalysis";
import {
  installTransportProbe,
  lastLayout,
  loadedSegmentIds,
  type ProbeMessage,
  reachedPlaying,
  transportMessages,
} from "./transportProbe";

function writeSineWav(wavPath: string, hz = 1000, amplitude = 8192): void {
  const tone = Buffer.from(fs.readFileSync(wavPath));
  const rate = tone.readUInt32LE(24);
  for (let i = 44; i + 1 < tone.length; i += 2) {
    tone.writeInt16LE(
      Math.round(
        amplitude * Math.sin((2 * Math.PI * hz * (i - 44)) / 2 / rate),
      ),
      i,
    );
  }
  fs.writeFileSync(wavPath, tone);
}

async function openOriginal(page: Page, projectPath: string) {
  await installTransportProbe(page);
  await installAudioTap(page);
  const originalUrls: string[] = [];
  const postSwitchUrls: string[] = [];
  let switched = false;
  page.on("request", (request) => {
    const url = request.url();
    if (!url.includes("/api/proxy/")) return;
    if (switched) postSwitchUrls.push(url);
    if (url.includes("mode=original") || url.includes("/api/proxy/original/")) {
      originalUrls.push(url);
    }
  });
  await openProjectWithPreparedPlayback(page, projectPath);
  const beforeSwitch = (await transportMessages(page)).messages;
  const layoutCountBefore = beforeSwitch.filter(
    (m) => m.kind === "layout",
  ).length;
  switched = true;
  const originalManifest = page.waitForResponse((response) => {
    const url = new URL(response.url());
    return (
      response.request().method() === "GET" &&
      url.pathname === "/api/proxy/manifest" &&
      url.searchParams.get("mode") === "original" &&
      response.ok()
    );
  });
  await setAudition(page, "raw");
  await originalManifest;
  await expect
    .poll(
      async () =>
        (await transportMessages(page)).messages.filter(
          (m) => m.kind === "layout",
        ).length,
    )
    .toBeGreaterThan(layoutCountBefore);
  const after = (await transportMessages(page)).messages;
  const messageOffset = after.findIndex(
    (m, index) => index >= beforeSwitch.length && m.kind === "layout",
  );
  return {
    messageOffset,
    originalUrls,
    postSwitchUrls,
  };
}

async function afterOriginal(page: Page, offset: number) {
  const probe = await transportMessages(page);
  return {
    sampleRate: probe.sampleRate,
    messages: probe.messages.slice(offset),
  };
}

function trackSegments(messages: readonly ProbeMessage[], trackId: string) {
  return (
    lastLayout(messages).find((track) => track.id === trackId)?.segments ?? []
  );
}

async function clockSec(page: Page): Promise<number> {
  return parseTimecodeSec(
    await page.locator(".stage-frame-player .sys-player-now").innerText(),
  );
}

async function expectFramesCloseToSec(
  actual: number,
  expectedSec: number,
  sampleRate: number,
  toleranceSamples = 4,
) {
  expect(
    Math.abs(actual - Math.round(expectedSec * sampleRate)),
  ).toBeLessThanOrEqual(toleranceSamples);
}

async function clockReaches(page: Page, sec: number): Promise<void> {
  await expect
    .poll(() => clockSec(page), { intervals: [20, 50] })
    .toBeGreaterThanOrEqual(sec);
}

/** Loudest output heard while the transport was between two timeline times. */
async function bandRms(
  page: Page,
  tap: TapRecorder,
  startSec: number,
  endSec: number,
): Promise<number> {
  const { ticks, sampleRate } = await transportMessages(page);
  const frames = framesBetween(
    tap,
    ticks,
    startSec * sampleRate,
    endSec * sampleRate,
  );
  expect(frames.length).toBeGreaterThanOrEqual(3);
  return loudestRms(frames);
}

function timedProject(
  prefix: string,
  sourceStart: number,
  delta = -0.75,
  offset = 1,
) {
  const created = createScriptRecordingIdentityProject(prefix);
  const project = JSON.parse(fs.readFileSync(created.projectPath, "utf8"));
  const at = sourceStart + offset;
  project.timeline.clips = [
    {
      id: "timed",
      track_id: "host",
      source_start: sourceStart,
      source_end: 8,
      timeline_start: 0,
      timing: {
        steps: [
          { at, delta_sec: delta, quiet: { start_s: at, end_s: at + 0.75 } },
        ],
      },
    },
  ];
  project.timeline.duration_sec = 8 - sourceStart + delta;
  fs.writeFileSync(created.projectPath, JSON.stringify(project));
  return created;
}

function disjointTimedProject(prefix: string, delta = -0.75, offset = 1) {
  const created = timedProject(prefix, 5, delta, offset);
  const project = JSON.parse(fs.readFileSync(created.projectPath, "utf8"));
  project.timeline.clips.push({
    id: "other-placement",
    track_id: "host",
    source_start: 0,
    source_end: 2,
    timeline_start: 4,
  });
  project.timeline.duration_sec = 6;
  fs.writeFileSync(created.projectPath, JSON.stringify(project));
  return created;
}

test("plays Original through a timing skip on a contiguous timeline without mode=edited requests", async ({
  page,
}) => {
  await withShareableProject(
    async (projectPath) => {
      const { messageOffset, originalUrls, postSwitchUrls } =
        await openOriginal(page, projectPath);
      await playButton(page).click();
      await expect.poll(() => clockSec(page)).toBeGreaterThan(2.2);
      await page.getByRole("button", { name: "Pause", exact: true }).click();
      const { sampleRate, messages } = await afterOriginal(page, messageOffset);
      expect(reachedPlaying(messages)).toBe(true);
      expect(postSwitchUrls.some((url) => url.includes("mode=edited"))).toBe(
        false,
      );
      await expect
        .poll(
          () =>
            originalUrls.filter((url) => url.includes("/api/proxy/original/"))
              .length,
        )
        .toBeGreaterThan(0);
      const segs = trackSegments(messages, "host");
      expect(segs).toHaveLength(2);
      await expectFramesCloseToSec(segs[0]!.startFrame, 0, sampleRate);
      await expectFramesCloseToSec(segs[0]!.endFrame, 1, sampleRate);
      await expectFramesCloseToSec(segs[1]!.startFrame, 1, sampleRate);
      await expectFramesCloseToSec(segs[1]!.endFrame, 6.25, sampleRate);
      const loaded = loadedSegmentIds(messages);
      expect(loaded.has(segs[0]!.id)).toBe(true);
      expect(loaded.has(segs[1]!.id)).toBe(true);
    },
    switchE2eProject,
    (prefix) => timedProject(prefix, 1),
  );
});

test("Original Hear plays the selected clip to its mapped endpoint across a skip", async ({
  page,
}) => {
  await withShareableProject(
    async (projectPath) => {
      const { messageOffset, originalUrls } = await openOriginal(
        page,
        projectPath,
      );
      await page.locator('[data-clip-id="timed"] .clip-hit').click();
      await page.keyboard.press("Shift+Space");
      await expect
        .poll(async () =>
          (await afterOriginal(page, messageOffset)).messages.some(
            (m) => m.kind === "edge" && m.side === "end",
          ),
        )
        .toBe(true);
      const { sampleRate, messages } = await afterOriginal(page, messageOffset);
      expect(reachedPlaying(messages)).toBe(true);
      const segs = trackSegments(messages, "host");
      expect(segs).toHaveLength(2);
      await expectFramesCloseToSec(segs[0]!.startFrame, 0, sampleRate);
      await expectFramesCloseToSec(segs[1]!.endFrame, 2.25, sampleRate);
      const loaded = loadedSegmentIds(messages);
      expect(loaded.has(segs[0]!.id)).toBe(true);
      expect(loaded.has(segs[1]!.id)).toBe(true);
      expect(
        originalUrls.some((url) => url.includes("/api/proxy/original/")),
      ).toBe(true);
      const clock = page.locator(".stage-frame-player .sys-player-now");
      await expect(clock).toHaveText("00:02.250");
      await expect(playButton(page)).toBeVisible();
      await expectPausedClockToHold(clock);
    },
    switchE2eProject,
    (prefix) => timedProject(prefix, 5),
  );
});

test("Original launch from an inserted timing hole", async ({ page }) => {
  await withShareableProject(
    async (projectPath) => {
      const { messageOffset } = await openOriginal(page, projectPath);
      await seekTo(page, 1);
      await expect(
        page.locator(".stage-frame-player .sys-player-now"),
      ).toHaveText("00:01.000");
      await playButton(page).click();
      await expect.poll(() => clockSec(page)).toBeGreaterThan(1.75);
      const { sampleRate, messages } = await afterOriginal(page, messageOffset);
      expect(reachedPlaying(messages)).toBe(true);
      const segs = trackSegments(messages, "host");
      expect(segs).toHaveLength(2);
      await expectFramesCloseToSec(segs[0]!.endFrame, 0.75, sampleRate);
      await expectFramesCloseToSec(segs[1]!.startFrame, 1.5, sampleRate);
      const loaded = loadedSegmentIds(messages);
      expect(loaded.has(segs[1]!.id)).toBe(true);
    },
    switchE2eProject,
    (prefix) => timedProject(prefix, 5, 0.75, 0.75),
  );
});

test("Original seeks into a timing hole while playing and resumes through the join", async ({
  page,
}) => {
  await withShareableProject(
    async (projectPath) => {
      const { messageOffset } = await openOriginal(page, projectPath);
      await seekTo(page, 2);
      await playButton(page).click();
      await expect.poll(() => clockSec(page)).toBeGreaterThanOrEqual(2.25);
      const seekBase = (await transportMessages(page)).messages.length;
      await page.evaluate(() => {
        (document.activeElement as HTMLElement | null)?.blur();
      });
      await page.keyboard.press("ArrowLeft");
      await expect
        .poll(async () =>
          (await transportMessages(page)).messages
            .slice(seekBase)
            .find((m) => m.kind === "seek"),
        )
        .toBeDefined();
      const { sampleRate, messages: initial } = await afterOriginal(
        page,
        messageOffset,
      );
      const seekMsg = (await transportMessages(page)).messages
        .slice(seekBase)
        .find((m) => m.kind === "seek");
      expect(seekMsg?.kind).toBe("seek");
      if (seekMsg?.kind === "seek") {
        // One second back from ~2.3s lands in or at the 0.75–1.5s hole.
        expect(seekMsg.frame).toBeGreaterThanOrEqual(
          Math.round(0.75 * sampleRate),
        );
        expect(seekMsg.frame).toBeLessThanOrEqual(
          Math.round(1.65 * sampleRate),
        );
      }
      await expect.poll(() => clockSec(page)).toBeGreaterThan(1.75);
      const segs = trackSegments(initial, "host");
      expect(loadedSegmentIds(initial).has(segs[1]!.id)).toBe(true);
      expect(initial.some((m) => m.kind === "rate" && m.rate !== 1)).toBe(
        false,
      );
    },
    switchE2eProject,
    (prefix) => timedProject(prefix, 5, 0.75, 0.75),
  );
});

test("Original keeps the other track playing audibly when the lead track crosses a source skip", async ({
  page,
}) => {
  await withShareableProject(
    async (projectPath) => {
      const { messageOffset } = await openOriginal(page, projectPath);
      const tap = new TapRecorder(page);
      await tap.restart();
      await playButton(page).click();
      await clockReaches(page, 2.05);
      await tap.pull();
      expect(await bandRms(page, tap, 0.65, 0.9)).toBeGreaterThan(0.08);
      expect(await bandRms(page, tap, 1.05, 1.45)).toBeGreaterThan(0.08);
      expect(await bandRms(page, tap, 1.65, 1.95)).toBeGreaterThan(0.08);
      const { sampleRate, messages } = await afterOriginal(page, messageOffset);
      expect(reachedPlaying(messages)).toBe(true);
      expect(messages.some((m) => m.kind === "rate" && m.rate !== 1)).toBe(
        false,
      );
      expect(messages.some((m) => m.kind === "pause")).toBe(false);
      const hostSegs = trackSegments(messages, "host");
      const peerSegs = trackSegments(messages, "peer");
      expect(hostSegs).toHaveLength(2);
      expect(peerSegs).toHaveLength(1);
      await expectFramesCloseToSec(peerSegs[0]!.startFrame, 0, sampleRate);
      await expectFramesCloseToSec(peerSegs[0]!.endFrame, 10, sampleRate);
      const loaded = loadedSegmentIds(messages);
      expect(loaded.has(hostSegs[0]!.id)).toBe(true);
      expect(loaded.has(hostSegs[1]!.id)).toBe(true);
      expect(loaded.has(peerSegs[0]!.id)).toBe(true);
    },
    switchE2eProject,
    (prefix) => {
      const created = timedProject(prefix, 5);
      const project = JSON.parse(fs.readFileSync(created.projectPath, "utf8"));
      const primary = project.timeline.tracks[0];
      project.timeline.tracks.push({
        ...primary,
        id: "peer",
        label: "Peer",
        media: { ...primary.media, path: "raw/other.wav" },
      });
      project.timeline.clips.push({
        id: "peer",
        track_id: "peer",
        source_start: 0,
        source_end: 10,
        timeline_start: 0,
      });
      project.timeline.duration_sec = 10;
      fs.writeFileSync(created.projectPath, JSON.stringify(project));
      writeSineWav(`${created.workspaceDir}/raw/other.wav`);
      return created;
    },
  );
});

test("Original launches at the first playable source after an adjacent skip and hole", async ({
  page,
}) => {
  await withShareableProject(
    async (projectPath) => {
      const { messageOffset } = await openOriginal(page, projectPath);
      await seekTo(page, 1);
      await expect(
        page.locator(".stage-frame-player .sys-player-now"),
      ).toHaveText("00:01.000");
      await playButton(page).click();
      await expect.poll(() => clockSec(page)).toBeGreaterThan(1.65);
      const { sampleRate, messages } = await afterOriginal(page, messageOffset);
      expect(reachedPlaying(messages)).toBe(true);
      const segs = trackSegments(messages, "host");
      expect(segs).toHaveLength(2);
      await expectFramesCloseToSec(segs[0]!.endFrame, 0.75, sampleRate);
      await expectFramesCloseToSec(segs[1]!.startFrame, 1.5, sampleRate);
      await expectFramesCloseToSec(segs[1]!.endFrame, 3, sampleRate);
      expect(loadedSegmentIds(messages).has(segs[1]!.id)).toBe(true);
    },
    switchE2eProject,
    (prefix) => {
      const created = timedProject(prefix, 5);
      const project = JSON.parse(fs.readFileSync(created.projectPath, "utf8"));
      project.timeline.clips[0].timing.steps = [
        { at: 5.75, delta_sec: -0.75, quiet: { start_s: 5.75, end_s: 6.5 } },
        { at: 6.5, delta_sec: 0.75 },
      ];
      project.timeline.duration_sec = 3;
      fs.writeFileSync(created.projectPath, JSON.stringify(project));
      return created;
    },
  );
});

test("Original plays the timed clip when another placement is disjoint", async ({
  page,
}) => {
  await withShareableProject(
    async (file) => {
      const { messageOffset } = await openOriginal(page, file);
      await seekTo(page, 1);
      await expect(
        page.locator(".stage-frame-player .sys-player-now"),
      ).toHaveText("00:01.000");
      await playButton(page).click();
      await expect.poll(() => clockSec(page)).toBeGreaterThan(1.65);
      expect(await clockSec(page)).toBeLessThan(2.8);
      const { sampleRate, messages } = await afterOriginal(page, messageOffset);
      const segs = trackSegments(messages, "host");
      expect(segs).toHaveLength(3);
      await expectFramesCloseToSec(segs[1]!.startFrame, 1.5, sampleRate);
      await expectFramesCloseToSec(segs[2]!.startFrame, 4, sampleRate);
      expect(loadedSegmentIds(messages).has(segs[1]!.id)).toBe(true);
    },
    switchE2eProject,
    (prefix) => disjointTimedProject(prefix, 0.75, 0.75),
  );
});

test("Original Hear reaches its endpoint with another disjoint placement", async ({
  page,
}) => {
  await withShareableProject(
    async (projectPath) => {
      const { messageOffset } = await openOriginal(page, projectPath);
      await page.locator('[data-clip-id="timed"] .clip-hit').click();
      await page.keyboard.press("Shift+Space");
      await expect
        .poll(async () =>
          (await afterOriginal(page, messageOffset)).messages.some(
            (m) => m.kind === "edge" && m.side === "end",
          ),
        )
        .toBe(true);
      const { sampleRate, messages } = await afterOriginal(page, messageOffset);
      expect(reachedPlaying(messages)).toBe(true);
      const segs = trackSegments(messages, "host");
      expect(segs).toHaveLength(3);
      await expectFramesCloseToSec(segs[0]!.startFrame, 0, sampleRate);
      await expectFramesCloseToSec(segs[1]!.endFrame, 2.25, sampleRate);
      await expectFramesCloseToSec(segs[2]!.startFrame, 4, sampleRate);
      const loaded = loadedSegmentIds(messages);
      expect(loaded.has(segs[0]!.id)).toBe(true);
      expect(loaded.has(segs[1]!.id)).toBe(true);
      const clock = page.locator(".stage-frame-player .sys-player-now");
      await expect(clock).toHaveText("00:02.250");
      await expect(playButton(page)).toBeVisible();
      await expectPausedClockToHold(clock);
    },
    switchE2eProject,
    disjointTimedProject,
  );
});

for (const delta of [0, -0.75, 0.75, 5]) {
  test(`Original peer output across a timing correction of ${delta} s`, async ({
    page,
  }) => {
    await withShareableProject(
      async (filePath) => {
        const { messageOffset } = await openOriginal(page, filePath);
        const tap = new TapRecorder(page);
        await tap.restart();
        await playButton(page).click();
        if (delta === 5) {
          await clockReaches(page, 1.6);
          await tap.pull();
          await seekTo(page, 6);
        }
        const resumeStart = delta === 5 ? 6.35 : 2.05;
        await clockReaches(page, resumeStart + 0.4);
        await tap.pull();

        expect(await bandRms(page, tap, 0.65, 0.9)).toBeGreaterThan(0.08);
        const midRms = await bandRms(page, tap, 1.22, 1.52);
        if (delta > 0) expect(midRms).toBeLessThan(0.002);
        else expect(midRms).toBeGreaterThan(0.08);
        expect(
          await bandRms(page, tap, resumeStart, resumeStart + 0.3),
        ).toBeGreaterThan(0.08);

        const { sampleRate, messages } = await afterOriginal(
          page,
          messageOffset,
        );
        const peerSegs = trackSegments(messages, "peer");
        if (delta === 0) {
          expect(peerSegs).toHaveLength(1);
          await expectFramesCloseToSec(peerSegs[0]!.startFrame, 0, sampleRate);
          await expectFramesCloseToSec(peerSegs[0]!.endFrame, 3, sampleRate);
        } else {
          expect(peerSegs).toHaveLength(2);
          await expectFramesCloseToSec(peerSegs[0]!.startFrame, 0, sampleRate);
          await expectFramesCloseToSec(peerSegs[0]!.endFrame, 1, sampleRate);
          await expectFramesCloseToSec(
            peerSegs[1]!.startFrame,
            delta < 0 ? 1 : 1 + delta,
            sampleRate,
          );
        }
      },
      switchE2eProject,
      (prefix) => {
        const created = timedProject(prefix, 5, delta || 0.75);
        const doc = JSON.parse(fs.readFileSync(created.projectPath, "utf8"));
        const host = doc.timeline.tracks[0];
        doc.timeline.tracks.push({
          ...host,
          id: "peer",
          label: "Peer",
          media: { ...host.media, path: "raw/other.wav" },
        });
        const timed = { ...doc.timeline.clips[0], track_id: "peer" };
        if (delta === 0) delete timed.timing;
        doc.timeline.clips = [
          {
            id: "primary",
            track_id: "host",
            source_start: 0,
            source_end: 10,
            timeline_start: 0,
          },
          timed,
        ];
        doc.timeline.duration_sec = 10;
        fs.writeFileSync(created.projectPath, JSON.stringify(doc));
        writeSineWav(`${created.workspaceDir}/raw/other.wav`);
        return created;
      },
    );
  });
}

const correctedTracks = ["neither track", "the peer", "the lead"] as const;

function smallSkipProject(
  prefix: string,
  correctedTrack: (typeof correctedTracks)[number],
) {
  const timedLead = correctedTrack === "the lead";
  const created = timedProject(prefix, timedLead ? 0 : 5, -0.08);
  const doc = JSON.parse(fs.readFileSync(created.projectPath, "utf8"));
  const host = doc.timeline.tracks[0];
  doc.timeline.tracks.push({
    ...host,
    id: "peer",
    label: "Peer",
    media: { ...host.media, path: "raw/other.wav" },
  });
  const timing = doc.timeline.clips[0].timing;
  doc.timeline.clips = [
    {
      id: "lead",
      track_id: "host",
      source_start: 0,
      source_end: 10,
      timeline_start: 0,
      timing: timedLead ? timing : undefined,
    },
    {
      id: "peer",
      track_id: "peer",
      source_start: 5,
      source_end: 10,
      timeline_start: 0,
      timing: correctedTrack === "the peer" ? timing : undefined,
    },
  ];
  doc.timeline.duration_sec = 10;
  fs.writeFileSync(created.projectPath, JSON.stringify(doc));
  return created;
}

for (const correctedTrack of correctedTracks) {
  test(`Original keeps both tracks sample-locked at 1x across a small skip on ${correctedTrack}`, async ({
    page,
  }) => {
    await withShareableProject(
      async (projectPath) => {
        const { messageOffset, postSwitchUrls } = await openOriginal(
          page,
          projectPath,
        );
        await playButton(page).click();
        await expect.poll(() => clockSec(page)).toBeGreaterThan(2.0);
        const { sampleRate, messages } = await afterOriginal(
          page,
          messageOffset,
        );
        expect(reachedPlaying(messages)).toBe(true);
        expect(postSwitchUrls.some((url) => url.includes("mode=edited"))).toBe(
          false,
        );
        expect(messages.some((m) => m.kind === "rate" && m.rate !== 1)).toBe(
          false,
        );
        expect(messages.some((m) => m.kind === "pause")).toBe(false);
        const leadSegs = trackSegments(messages, "host");
        const peerSegs = trackSegments(messages, "peer");
        expect(leadSegs).toHaveLength(correctedTrack === "the lead" ? 2 : 1);
        expect(peerSegs).toHaveLength(correctedTrack === "the peer" ? 2 : 1);
        if (correctedTrack === "the lead") {
          await expectFramesCloseToSec(leadSegs[0]!.endFrame, 1, sampleRate);
          await expectFramesCloseToSec(leadSegs[1]!.startFrame, 1, sampleRate);
        }
        if (correctedTrack === "the peer") {
          await expectFramesCloseToSec(peerSegs[0]!.endFrame, 1, sampleRate);
          await expectFramesCloseToSec(peerSegs[1]!.startFrame, 1, sampleRate);
        }
        const loaded = loadedSegmentIds(messages);
        for (const seg of [...leadSegs, ...peerSegs]) {
          expect(loaded.has(seg.id)).toBe(true);
        }
      },
      switchE2eProject,
      (prefix) => smallSkipProject(prefix, correctedTrack),
    );
  });
}

test("seeking Original to start during playback reloads segments cleanly at 1x", async ({
  page,
}) => {
  await withShareableProject(
    async (projectPath) => {
      const { messageOffset } = await openOriginal(page, projectPath);
      await playButton(page).click();
      await expect.poll(() => clockSec(page)).toBeGreaterThan(1.3);
      const afterSeekBase = (await transportMessages(page)).messages.length;
      await seekTo(page, 0);
      await expect
        .poll(async () =>
          (await transportMessages(page)).messages
            .slice(afterSeekBase)
            .some((m) => m.kind === "seek" && m.frame === 0),
        )
        .toBe(true);
      await expect.poll(() => clockSec(page)).toBeLessThan(0.8);
      await expect.poll(() => clockSec(page)).toBeGreaterThan(0.85);
      const { messages } = await afterOriginal(page, messageOffset);
      expect(messages.some((m) => m.kind === "rate" && m.rate !== 1)).toBe(
        false,
      );
      const peerSegs = trackSegments(messages, "peer");
      expect(loadedSegmentIds(messages).has(peerSegs[0]!.id)).toBe(true);
    },
    switchE2eProject,
    (prefix) => smallSkipProject(prefix, "the peer"),
  );
});
