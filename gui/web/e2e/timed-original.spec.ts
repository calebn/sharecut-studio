import fs from "node:fs";
import { expect, type Page, test } from "@playwright/test";
import { playButton, seekTo } from "./playback";
import { createScriptRecordingIdentityProject } from "./scriptRecordingIdentityProject";
import { switchE2eProject, withShareableProject } from "./shareableProject";
import { openProject, setAudition } from "./stageNav";

type Sample = {
  time: number;
  clock: string;
  leadRate: number;
  peerTime: number | null;
  peerRate: number | null;
  peerPreservesPitch: boolean | null;
};
type PeerSeek = { atMaster: number; toPeer: number };
type ProbeWindow = Window & {
  mediaSamples?: Sample[];
  rawPauses?: number[];
  rawStarts?: number[];
  rawSeeks?: number[];
  peerSeeks?: PeerSeek[];
};

async function observeOriginal(page: Page, recoveryLagSec = 0): Promise<void> {
  await page.addInitScript((lagSec) => {
    const samples: Sample[] = [];
    const watched = new WeakSet<HTMLMediaElement>();
    let primary: HTMLMediaElement | null = null;
    let peer: HTMLMediaElement | null = null;
    const peerSeeks: PeerSeek[] = [];
    (window as ProbeWindow).peerSeeks = peerSeeks;
    const pauses: number[] = [];
    const starts: number[] = [];
    (window as ProbeWindow).rawStarts = starts;
    (window as ProbeWindow).rawPauses = pauses;
    (window as ProbeWindow).mediaSamples = samples;
    const observe = (el: HTMLMediaElement) => {
      if (!el.paused && el.currentTime > 0 && samples.length < 3000) {
        samples.push({
          time: el.currentTime,
          leadRate: el.playbackRate,
          peerTime: peer && !peer.paused ? peer.currentTime : null,
          peerRate: peer?.playbackRate ?? null,
          peerPreservesPitch: peer?.preservesPitch ?? null,
          clock:
            document.querySelector(".stage-frame-player .sys-player-now")
              ?.textContent ?? "",
        });
      }
      if (samples.length < 3000) requestAnimationFrame(() => observe(el));
    };
    const seeks: number[] = [];
    (window as ProbeWindow).rawSeeks = seeks;
    const media = HTMLMediaElement.prototype;
    const time = Object.getOwnPropertyDescriptor(media, "currentTime")!;
    Object.defineProperty(media, "currentTime", {
      ...time,
      set(this: HTMLMediaElement, second: number) {
        if (watched.has(this)) seeks.push(second);
        if (this === peer && primary && !primary.paused) {
          peerSeeks.push({ atMaster: primary.currentTime, toPeer: second });
          if (primary.currentTime >= 0.9 && primary.currentTime < 1.2) {
            second -= lagSec;
          }
        }
        time.set!.call(this, second);
      },
    });
    HTMLMediaElement.prototype.pause = new Proxy(
      HTMLMediaElement.prototype.pause,
      {
        apply(pause, element: HTMLMediaElement, args: []) {
          if (watched.has(element) && !element.paused) {
            pauses.push(element.currentTime);
          }
          return Reflect.apply(pause, element, args);
        },
      },
    );
    HTMLMediaElement.prototype.play = new Proxy(
      HTMLMediaElement.prototype.play,
      {
        apply(play, element: HTMLMediaElement, args: []) {
          const url = new URL(element.currentSrc || element.src, location.href);
          if (
            url.searchParams.get("kind") === "raw" &&
            url.searchParams.get("track_id") === "peer"
          ) {
            peer = element;
          }
          if (
            url.searchParams.get("kind") === "raw" &&
            url.searchParams.get("track_id") === "host" &&
            !url.searchParams.has("source_id") &&
            !watched.has(element)
          ) {
            primary = element;
            starts.push(element.currentTime);
            watched.add(element);
            requestAnimationFrame(() => observe(element));
          }
          return Reflect.apply(play, element, args);
        },
      },
    );
  }, recoveryLagSec);
}

test("keeps the Original timeline clock at the join while source audio plays through a timing skip", async ({
  page,
}) => {
  await withShareableProject(
    async (projectPath) => {
      await observeOriginal(page);
      await openProject(page, projectPath);
      await setAudition(page, "raw");
      await playButton(page).click();
      const samples = () =>
        page.evaluate(() => (window as ProbeWindow).mediaSamples ?? []);
      await expect
        .poll(async () => (await samples()).some((s) => s.time > 3))
        .toBe(true);
      await page.getByRole("button", { name: "Pause" }).click();
      const all = await samples();
      // Ignore the edges, where the rendered clock may be one frame behind the element.
      const skipped = all.filter(
        (sample) => sample.time > 2.15 && sample.time < 2.55,
      );
      expect(skipped.length).toBeGreaterThan(0);
      expect([...new Set(skipped.map((sample) => sample.clock))]).toEqual([
        "00:01.000",
      ]);
      expect(
        all.some((sample) => sample.time > 2.9 && sample.clock > "00:01.000"),
      ).toBe(true);
    },
    switchE2eProject,
    (prefix) => timedProject(prefix, 1),
  );
});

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

test("Original Hear plays the selected clip to its mapped endpoint across a skip", async ({
  page,
}) => {
  await withShareableProject(
    async (projectPath) => {
      await observeOriginal(page);
      await openProject(page, projectPath);
      await setAudition(page, "raw");
      await page.locator('[data-clip-id="timed"] .clip-hit').click();
      await page.keyboard.press("Shift+Space");
      const pauses = () =>
        page.evaluate(() => (window as ProbeWindow).rawPauses ?? []);
      await expect.poll(async () => (await pauses()).length).toBeGreaterThan(0);
      const [firstPause] = await pauses();
      // Read the source clock before the UI settles at the requested end.
      expect(firstPause).toBeGreaterThan(7.9);
      expect(firstPause).toBeLessThan(8.08);
      await expect(
        page.locator(".stage-frame-player .sys-player-now"),
      ).toHaveText("00:02.250");
    },
    switchE2eProject,
    (prefix) => timedProject(prefix, 5),
  );
});

test("Original launch from an inserted timing hole", async ({ page }) => {
  await withShareableProject(
    async (path) => {
      await observeOriginal(page);
      await openProject(page, path);
      await setAudition(page, "raw");
      await seekTo(page, 1);
      await expect(
        page.locator(".stage-frame-player .sys-player-now"),
      ).toHaveText("00:01.000");
      await playButton(page).click();
      const samples = () =>
        page.evaluate(() => (window as ProbeWindow).mediaSamples ?? []);
      await expect
        .poll(async () => (await samples()).length)
        .toBeGreaterThan(0);
      const [start] = await page.evaluate(
        () => (window as ProbeWindow).rawStarts ?? [],
      );
      expect(start).toBeCloseTo(5.75, 2);
    },
    switchE2eProject,
    (prefix) => timedProject(prefix, 5, 0.75, 0.75),
  );
});

test("Original seeks to the source join from a timing hole while playing", async ({
  page,
}) => {
  await withShareableProject(
    async (projectPath) => {
      await observeOriginal(page);
      await openProject(page, projectPath);
      await setAudition(page, "raw");
      await seekTo(page, 2);
      await playButton(page).click();
      const samples = () =>
        page.evaluate(() => (window as ProbeWindow).mediaSamples ?? []);
      await expect
        .poll(async () => (await samples()).some(({ time }) => time >= 6.25))
        .toBe(true);
      await page.evaluate(() => {
        (document.activeElement as HTMLElement | null)?.blur();
        const seeks = (window as ProbeWindow).rawSeeks;
        if (seeks) seeks.length = 0;
      });
      await page.keyboard.press("ArrowLeft");
      await expect
        .poll(() => page.evaluate(() => (window as ProbeWindow).rawSeeks))
        .toContain(5.75);
      await expect
        .poll(async () =>
          (await samples()).some(({ time }) => time > 5.8 && time < 6.2),
        )
        .toBe(true);
    },
    switchE2eProject,
    (prefix) => timedProject(prefix, 5, 0.75, 0.75),
  );
});

test("Original keeps the other track playing when the lead track crosses a source skip", async ({
  page,
}) => {
  await withShareableProject(
    async (projectPath) => {
      await observeOriginal(page);
      await openProject(page, projectPath);
      await setAudition(page, "raw");
      await playButton(page).click();
      const samples = () =>
        page.evaluate(() => (window as ProbeWindow).mediaSamples ?? []);
      await expect
        .poll(async () => (await samples()).some(({ time }) => time > 6.95))
        .toBe(true);
      const seeks = await page.evaluate(
        () => (window as ProbeWindow).peerSeeks ?? [],
      );
      expect(
        seeks.filter(({ atMaster }) => atMaster >= 6 && atMaster < 6.75),
      ).toEqual([]);
      expect(
        seeks.some(
          ({ atMaster, toPeer }) =>
            atMaster >= 6.75 && toPeer >= 1 && toPeer < 1.25,
        ),
      ).toBe(true);
      const held = (await samples()).filter(
        ({ time }) => time > 6.15 && time < 6.55,
      );
      const firstAtJoin = held.findIndex(({ clock }) => clock === "00:01.000");
      expect(firstAtJoin).toBeGreaterThanOrEqual(0);
      expect(firstAtJoin).toBeLessThanOrEqual(1);
      if (firstAtJoin === 1) {
        expect(held[0]?.clock).toMatch(/^00:00\.9[89]\d$/);
      }
      const plateau = held.slice(firstAtJoin);
      expect(plateau.length).toBeGreaterThan(1);
      expect(plateau.every(({ clock }) => clock === "00:01.000")).toBe(true);
      expect(
        held.every(
          ({ peerTime }) => peerTime != null && peerTime > 1 && peerTime < 1.75,
        ),
      ).toBe(true);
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
      return created;
    },
  );
});

test("Original launches at the first playable source after an adjacent skip and hole", async ({
  page,
}) => {
  await withShareableProject(
    async (projectPath) => {
      await observeOriginal(page);
      await openProject(page, projectPath);
      await setAudition(page, "raw");
      await seekTo(page, 1);
      await expect(
        page.locator(".stage-frame-player .sys-player-now"),
      ).toHaveText("00:01.000");
      await playButton(page).click();
      const starts = () =>
        page.evaluate(() => (window as ProbeWindow).rawStarts ?? []);
      await expect.poll(async () => (await starts()).length).toBeGreaterThan(0);
      const [start] = await starts();
      expect(start).toBeCloseTo(6.5, 2);
      await expect
        .poll(() =>
          page.evaluate(() =>
            (window as ProbeWindow).mediaSamples?.some(
              ({ time }) => time > 6.55,
            ),
          ),
        )
        .toBe(true);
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
      await observeOriginal(page);
      await openProject(page, file);
      await setAudition(page, "raw");
      await seekTo(page, 1);
      await expect(
        page.locator(".stage-frame-player .sys-player-now"),
      ).toHaveText("00:01.000");
      await playButton(page).click();
      const starts = () =>
        page.evaluate(() => (window as ProbeWindow).rawStarts ?? []);
      await expect.poll(async () => (await starts()).length).toBeGreaterThan(0);
      const [start] = await starts();
      expect(start).toBeCloseTo(5.75, 2);
      await expect
        .poll(() =>
          page.evaluate(() =>
            (window as ProbeWindow).mediaSamples?.some(
              ({ time, clock }) =>
                time > 5.9 &&
                time < 6.15 &&
                clock >= "00:01.500" &&
                clock < "00:02.000",
            ),
          ),
        )
        .toBe(true);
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
      await observeOriginal(page);
      await openProject(page, projectPath);
      await setAudition(page, "raw");
      await page.locator('[data-clip-id="timed"] .clip-hit').click();
      await page.keyboard.press("Shift+Space");
      const pauses = () =>
        page.evaluate(() => (window as ProbeWindow).rawPauses ?? []);
      await expect.poll(async () => (await pauses()).length).toBeGreaterThan(0);
      const [firstPause] = await pauses();
      expect(firstPause).toBeGreaterThan(7.9);
      expect(firstPause).toBeLessThan(8.08);
      const samples = await page.evaluate(
        () => (window as ProbeWindow).mediaSamples ?? [],
      );
      expect(
        samples.some(
          ({ time, clock }) =>
            time > 6.15 && time < 6.55 && clock === "00:01.000",
        ),
      ).toBe(true);
      await expect(
        page.locator(".stage-frame-player .sys-player-now"),
      ).toHaveText("00:02.250");
    },
    switchE2eProject,
    disjointTimedProject,
  );
});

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

for (const delta of [0, -0.75, 0.75, 5]) {
  test(`Original peer output across a timing correction of ${delta} s`, async ({
    page,
  }) => {
    await withShareableProject(
      async (path) => {
        const resumeStart = delta === 5 ? 6.35 : 2.05;
        const captureEnd = resumeStart + 0.5;
        await page.addInitScript((end) => {
          const w = window as Window & { pcm?: unknown[] };
          const samples: unknown[] = [];
          w.pcm = samples;
          let host: HTMLMediaElement | undefined;
          let context: AudioContext | undefined;
          const attached = new WeakSet<HTMLMediaElement>();
          const play = HTMLMediaElement.prototype.play;
          HTMLMediaElement.prototype.play = function () {
            const url = new URL(this.currentSrc || this.src, location.href);
            const track = url.searchParams.get("track_id");
            if (url.searchParams.get("kind") === "raw" && track === "host")
              host = this;
            if (
              url.searchParams.get("kind") === "raw" &&
              track === "peer" &&
              !attached.has(this)
            ) {
              attached.add(this);
              context ??= new AudioContext();
              void context.resume();
              const meter = context.createAnalyser();
              meter.fftSize = 2048;
              context.createMediaElementSource(this).connect(meter);
              meter.connect(context.destination);
              const buffer = new Float32Array(meter.fftSize);
              const tick = () => {
                if (host && host.currentTime > 0.5 && host.currentTime < end) {
                  meter.getFloatTimeDomainData(buffer);
                  const rms = Math.sqrt(
                    buffer.reduce((sum, v) => sum + v * v, 0) / buffer.length,
                  );
                  samples.push({
                    lead: host.currentTime,
                    peer: this.currentTime,
                    rms,
                    muted: this.muted,
                    volume: this.volume,
                    paused: this.paused,
                    ended: this.ended,
                    state: context?.state,
                  });
                }
                if (!host || host.currentTime < end + 0.05)
                  requestAnimationFrame(tick);
              };
              requestAnimationFrame(tick);
            }
            return play.call(this);
          };
        }, captureEnd);
        await openProject(page, path);
        await setAudition(page, "raw");
        await playButton(page).click();
        const pcm = () =>
          page.evaluate(
            () =>
              (
                window as Window & {
                  pcm?: {
                    lead: number;
                    peer: number;
                    rms: number;
                    ended: boolean;
                  }[];
                }
              ).pcm ?? [],
          );
        await expect
          .poll(async () =>
            (await pcm()).some((x) => x.lead > captureEnd - 0.1),
          )
          .toBe(true);
        const rows = await pcm();
        if (delta === 5) {
          expect(rows.some(({ lead, ended }) => lead < 6 && ended)).toBe(true);
        }
        expect(
          rows.every(
            (row, index) => index === 0 || row.lead >= rows[index - 1]!.lead,
          ),
        ).toBe(true);
        const resumed = rows.filter(
          ({ lead }) => lead > resumeStart && lead < resumeStart + 0.3,
        );
        expect(
          resumed.every(
            ({ lead, peer }) => Math.abs(peer - (lead + 5 - delta)) < 0.2,
          ),
        ).toBe(true);
        for (const [a, b] of [
          [0.65, 0.9],
          [1.2, 1.55],
          [resumeStart, resumeStart + 0.3],
        ]) {
          const band = rows.filter((x) => x.lead > a && x.lead < b);
          expect(band.length).toBeGreaterThan(4);
          expect(
            band.every((x) =>
              delta > 0 && a === 1.2 ? x.rms < 0.002 : x.rms > 0.08,
            ),
          ).toBe(true);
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
        const tone = Buffer.from(
          fs.readFileSync(created.workspaceDir + "/raw/other.wav"),
        );
        const rate = tone.readUInt32LE(24);
        for (let i = 44; i + 1 < tone.length; i += 2)
          tone.writeInt16LE(
            Math.round(
              8192 * Math.sin((2 * Math.PI * 1000 * (i - 44)) / 2 / rate),
            ),
            i,
          );
        fs.writeFileSync(created.workspaceDir + "/raw/other.wav", tone);
        return created;
      },
    );
  });
}

function medianPeerOffset(samples: Sample[], start: number, end: number) {
  const offsets = samples
    .filter(({ time }) => start <= time && time < end)
    .flatMap(({ time, peerTime }) =>
      peerTime === null ? [] : [peerTime - time],
    )
    .sort((a, b) => a - b);
  expect(offsets.length).toBeGreaterThanOrEqual(3);
  return offsets[Math.floor(offsets.length / 2)]!;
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

async function originalSamples(page: Page): Promise<Sample[]> {
  return page.evaluate(() => (window as ProbeWindow).mediaSamples ?? []);
}

for (const correctedTrack of correctedTracks) {
  test(`Original keeps the sibling on its source clock with a small skip on ${correctedTrack}`, async ({
    page,
  }) => {
    await withShareableProject(
      async (projectPath) => {
        await observeOriginal(page);
        await openProject(page, projectPath);
        await setAudition(page, "raw");
        await playButton(page).click();
        await expect
          .poll(async () =>
            (await originalSamples(page)).some(({ time }) => time > 4.4),
          )
          .toBe(true);
        const rows = await originalSamples(page);
        const before = medianPeerOffset(rows, 0.15, 0.94);
        const after = medianPeerOffset(rows, 3.18, 4.35);
        const correction =
          correctedTrack === "the lead"
            ? -0.08
            : correctedTrack === "the peer"
              ? 0.08
              : 0;
        expect(Math.abs(before - 5)).toBeLessThan(0.1);
        expect(Math.abs(after - (5 + correction))).toBeLessThan(0.025);
        const seeks = await page.evaluate(
          () => (window as ProbeWindow).peerSeeks ?? [],
        );
        expect(
          seeks.filter(({ atMaster }) => atMaster >= 0.9 && atMaster < 4.4),
        ).toHaveLength(correctedTrack === "the peer" ? 1 : 0);
        expect(rows.every(({ leadRate }) => leadRate === 1)).toBe(true);
        const peerRows = rows.filter(({ peerRate }) => peerRate !== null);
        expect(peerRows.length).toBeGreaterThan(8);
        if (correctedTrack === "the lead") {
          expect(peerRows.some(({ peerRate }) => peerRate === 0.9)).toBe(true);
        }
        expect(
          peerRows.every(
            ({ peerRate }) => peerRate! >= 0.9 && peerRate! <= 1.1,
          ),
        ).toBe(true);
        expect(
          peerRows
            .filter(({ peerRate }) => peerRate !== 1)
            .every(({ peerPreservesPitch }) => peerPreservesPitch === true),
        ).toBe(true);
        expect(
          peerRows
            .filter(({ time }) => time > 3.1 || correction === 0)
            .every(({ peerRate }) => peerRate === 1),
        ).toBe(true);
      },
      switchE2eProject,
      (prefix) => smallSkipProject(prefix, correctedTrack),
    );
  });
}

test("seeking Original restores the sibling rate during skip recovery", async ({
  page,
}) => {
  await withShareableProject(
    async (projectPath) => {
      await observeOriginal(page, 0.1);
      await openProject(page, projectPath);
      await setAudition(page, "raw");
      await playButton(page).click();
      await expect
        .poll(async () => (await originalSamples(page)).at(-1)?.peerRate)
        .toBe(1.1);
      const first = (await originalSamples(page)).length;
      await seekTo(page, 0);
      await expect
        .poll(async () =>
          (await originalSamples(page))
            .slice(first)
            .some(({ time, peerRate }) => time < 0.7 && peerRate === 1),
        )
        .toBe(true);
    },
    switchE2eProject,
    (prefix) => smallSkipProject(prefix, "the peer"),
  );
});
