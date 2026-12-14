import fs from "node:fs";
import path from "node:path";
import {
  expect,
  type Locator,
  type Page,
  type TestInfo,
  test,
} from "@playwright/test";
import { selectionBar } from "./actionBar";
import { createRelocatedE2eProject } from "./liveProject";
import { markerGestureProbe } from "./markerGestureProbe";
import { openPhoneTimeline } from "./phoneTimeline";
import { withShareableProject } from "./shareableProject";
import { openPanel, openProjectWithPreparedPlayback, phone } from "./stageNav";
import { setTheme } from "./theme";

type Clip = {
  id: string;
  track_id: string;
  source_start: number;
  source_end: number;
  timeline_start: number;
};
type Project = {
  timeline: { clips: Clip[]; tracks: { id: string }[] };
  editorial: {
    chapters: { time: number; title: string }[];
    edit_decisions: {
      id: string;
      track_id: string;
      type: string;
      start: number;
      end: number;
      applied: boolean;
      review_required: boolean;
      proposal_origin?: string;
      boundary_intent?: string;
    }[];
  };
  social: {
    clip_candidates: {
      id: string;
      track_id: string;
      start: number;
      end: number;
      score: number;
      title_suggestion: string;
    }[];
  };
};
type Command = { type: string; payload: unknown };
const profiles = [
  {
    id: "desktop-light",
    width: 1440,
    height: 900,
    theme: "light",
    motion: "no-preference",
  },
  {
    id: "tablet-dark",
    width: 820,
    height: 1024,
    theme: "dark",
    motion: "reduce",
  },
  {
    id: "phone-light",
    width: 390,
    height: 844,
    theme: "light",
    motion: "reduce",
  },
] as const;
function read(projectPath: string): Project {
  return JSON.parse(fs.readFileSync(projectPath, "utf8")) as Project;
}
function saved(projectPath: string) {
  const project = read(projectPath);
  const file = path.join(path.dirname(projectPath), "history", "index.json");
  return {
    timeline: {
      clips: project.timeline.clips.map(
        ({ id, track_id, source_start, source_end, timeline_start }) => ({
          id,
          track_id,
          source_start,
          source_end,
          timeline_start,
        }),
      ),
    },
    chapters: project.editorial.chapters.map(({ time, title }) => ({
      time,
      title,
    })),
    pending: project.editorial.edit_decisions.map(
      ({ id, track_id, type, start, end, applied, review_required }) => ({
        id,
        track_id,
        type,
        start,
        end,
        applied,
        review_required,
      }),
    ),
    social: {
      clip_candidates: project.social.clip_candidates.map(
        ({ id, track_id, start, end, score, title_suggestion }) => ({
          id,
          track_id,
          start,
          end,
          score,
          title_suggestion,
        }),
      ),
    },
    history: fs.existsSync(file)
      ? (JSON.parse(fs.readFileSync(file, "utf8")) as unknown)
      : null,
  };
}
function factory(
  movable: boolean,
  exactSnap: "single" | "pair" | false = false,
) {
  return (prefix: string) => {
    const fixture = createRelocatedE2eProject(prefix);
    const project = read(fixture.projectPath);
    const track = project.timeline.tracks[0].id;
    if (movable) {
      const clip = project.timeline.clips.find(
        (row) => row.track_id === track,
      )!;
      clip.id = "inventory-move";
      clip.source_start = 0;
      clip.source_end = 10;
      clip.timeline_start = exactSnap === "pair" ? 3 : exactSnap ? 7 : 5;
      if (exactSnap) {
        const snapTarget = project.timeline.clips.find(
          (row) => row.track_id !== track,
        )!;
        snapTarget.timeline_start = exactSnap === "pair" ? 7 : 27;
        if (exactSnap === "pair") {
          project.timeline.clips.push({
            ...clip,
            id: "inventory-pair",
            source_start: 12,
            source_end: 22,
            timeline_start: 23,
          });
        }
      }
    }
    project.editorial.chapters = [{ time: 12, title: "Inventory chapter" }];
    project.editorial.edit_decisions = movable
      ? []
      : [
          {
            id: "inventory-pending",
            track_id: track,
            type: "remove",
            start: 8,
            end: 24,
            applied: false,
            review_required: true,
            proposal_origin: "programmatic",
            boundary_intent: "programmatic",
          },
        ];
    project.social.clip_candidates = [
      {
        id: "inventory-social",
        track_id: track,
        start: 18,
        end: 24,
        score: 0.8,
        title_suggestion: "Inventory social",
      },
    ];
    fs.writeFileSync(
      fixture.projectPath,
      `${JSON.stringify(project, null, 2)}\n`,
    );
    return fixture;
  };
}
async function center(target: Locator) {
  await target.scrollIntoViewIfNeeded();
  const box = await target.boundingBox();
  if (!box) throw new Error("Audit target has no bounding box");
  return {
    x: box.x + box.width / 2,
    y: box.y + box.height / 2,
    width: box.width,
  };
}
async function prepareMoveBody(page: Page, info: TestInfo, block: Locator) {
  await expect(block).toHaveCount(1);
  const fit = await drawn(block);
  let zoomSteps = 0;
  while ((await drawn(block)).width < 120 && zoomSteps < 12) {
    const width = (await drawn(block)).width;
    await page.getByRole("slider", { name: "Timeline position" }).focus();
    await page.keyboard.press("=");
    await expect
      .poll(async () => (await drawn(block)).width)
      .toBeGreaterThan(width);
    zoomSteps += 1;
  }
  await expect
    .poll(async () => (await drawn(block)).width)
    .toBeGreaterThanOrEqual(120);
  const hit = block.locator(".clip-hit");
  const point = await center(hit);
  const actualHit = await hit.evaluate((element, point) => {
    const actual = document.elementFromPoint(point.x, point.y);
    return {
      owned: actual === element || actual?.closest(".clip-hit") === element,
      hit: actual?.outerHTML,
      owner: element.outerHTML,
    };
  }, point);
  fs.writeFileSync(
    info.outputPath("clip-body-preparation.json"),
    `${JSON.stringify({ fit, prepared: await drawn(block), zoomSteps, zoomPxPerSec: (await drawn(block)).width / 10, zoomChanged: zoomSteps > 0, input: "native keyboard = with existing ruler focused", actualHit }, null, 2)}\n`,
  );
  expect(
    actualHit.owned,
    "native mouse start must hit clip body, without pending or edge overlay interception",
  ).toBe(true);
  return { point };
}
async function drawn(target: Locator) {
  return target.evaluate((element) => {
    const r = element.getBoundingClientRect();
    return {
      x: r.x,
      y: r.y,
      width: r.width,
      left: (element as HTMLElement).style.left,
    };
  });
}
async function evidence(
  page: Page,
  info: TestInfo,
  name: string,
  value: unknown,
) {
  fs.writeFileSync(
    info.outputPath(`${name}.json`),
    `${JSON.stringify(value, null, 2)}\n`,
  );
  await page.screenshot({ path: info.outputPath(`${name}.png`) });
  if (name === "UpdateChapter" || name === "UpdateSocialClip") {
    const profile = profiles.find(({ id }) =>
      info.titlePath.some((part) => part.includes(id)),
    )?.id;
    const file = path.join(
      "playwright-report",
      `issue-2964-${info.project.name}-${profile}-${name}.png`,
    );
    fs.mkdirSync(path.dirname(file), { recursive: true });
    await page.screenshot({ path: file });
    await info.attach(name, { path: file, contentType: "image/png" });
  }
}
async function audit(
  page: Page,
  info: TestInfo,
  profile: (typeof profiles)[number],
  movable: boolean,
  run: (projectPath: string, commands: Command[]) => Promise<void>,
  exactSnap: "single" | "pair" | false = false,
) {
  await withShareableProject(
    async (projectPath) => {
      const commands: Command[] = [];
      const listener = (request: import("@playwright/test").Request) => {
        if (
          request.method() === "POST" &&
          request.url().includes("/api/document/command")
        )
          commands.push(request.postDataJSON() as Command);
      };
      page.on("request", listener);
      try {
        await openProjectWithPreparedPlayback(page, projectPath);
        await expect(page.locator(".stage-frame")).toBeVisible();
        if (profile.width < 720) await openPhoneTimeline(page);
        await setTheme(page, profile.theme);
        await expect(page.locator("html")).toHaveAttribute(
          "data-theme",
          profile.theme,
        );
        await run(projectPath, commands);
      } finally {
        await evidence(page, info, "audit-final", {
          profile,
          ownerNative: true,
          syntheticForeign: false,
          physicalDevice: false,
          saved: saved(projectPath),
          commands,
        });
        page.off("request", listener);
      }
    },
    undefined,
    factory(movable, exactSnap),
  );
}
for (const profile of profiles) {
  test.describe(`878 supplemental ${profile.id}`, () => {
    test.use({
      viewport: { width: profile.width, height: profile.height },
      reducedMotion: profile.motion,
    });
    test("F01 native clip move previews reversal, commits once, and Undo restores origin", async ({
      page,
    }, info) => {
      await audit(page, info, profile, true, async (projectPath, commands) => {
        const block = page.locator(
          '[data-testid="timeline-clip"][data-clip-id="inventory-move"]',
        );
        const { point: start } = await prepareMoveBody(page, info, block);
        const before = saved(projectPath);
        const origin = await drawn(block);
        await page.mouse.move(start.x, start.y);
        await page.mouse.down();
        await page.mouse.move(start.x + 30, start.y, { steps: 6 });
        await expect
          .poll(async () => (await drawn(block)).x)
          .not.toBe(origin.x);
        const forward = await drawn(block);
        expect(saved(projectPath)).toEqual(before);
        await page.mouse.move(start.x + 16, start.y, { steps: 4 });
        await expect
          .poll(async () => (await drawn(block)).x)
          .toBeLessThan(forward.x);
        const preview = await drawn(block);
        expect(saved(projectPath)).toEqual(before);
        await evidence(page, info, "clip-preview", {
          origin,
          forward,
          preview,
          before,
        });
        await page.mouse.up();
        await expect
          .poll(() => commands.filter((c) => c.type === "MoveClips").length)
          .toBe(1);
        await expect
          .poll(
            () =>
              read(projectPath).timeline.clips.find(
                (c) => c.id === "inventory-move",
              )!.timeline_start,
          )
          .not.toBe(5);
        const after = read(projectPath).timeline.clips.find(
          (c) => c.id === "inventory-move",
        )!;
        expect(after.source_start).toBe(0);
        expect(after.source_end).toBe(10);
        await page.keyboard.press("ControlOrMeta+z");
        await expect
          .poll(
            () =>
              saved(projectPath).timeline.clips.find(
                (c) => c.id === "inventory-move",
              )!,
          )
          .toEqual(
            before.timeline.clips.find((c) => c.id === "inventory-move"),
          );
        const restored = await center(block.locator(".clip-hit"));
        await page.mouse.move(restored.x, restored.y);
        await page.mouse.down();
        await page.mouse.up();
        expect(commands.filter((c) => c.type === "MoveClips")).toHaveLength(1);
        expect(saved(projectPath).timeline.clips).toEqual(
          before.timeline.clips,
        );
      });
    });
    if (profile.id === "desktop-light") {
      test("F01 a clip snaps from 7 to 27 seconds and Undo restores it", async ({
        page,
      }, info) => {
        await audit(
          page,
          info,
          profile,
          true,
          async (projectPath, commands) => {
            const block = page.locator(
              '[data-testid="timeline-clip"][data-clip-id="inventory-move"]',
            );
            const { point: start } = await prepareMoveBody(page, info, block);
            const before = saved(projectPath);
            const clip = () =>
              read(projectPath).timeline.clips.find(
                (candidate) => candidate.id === "inventory-move",
              )!;
            expect(clip().timeline_start).toBe(7);
            const origin = await drawn(block);
            const pxPerSec = origin.width / 10;
            const targetX = start.x + 20 * pxPerSec;
            await page.mouse.move(start.x, start.y);
            await page.mouse.down();
            // Stop short of the target in CSS pixels. The nearby clip on the
            // other lane supplies an exact snap tick at 27 seconds.
            await page.mouse.move(targetX - 2, start.y, { steps: 8 });
            await expect
              .poll(async () => (await drawn(block)).x)
              .toBeGreaterThan(origin.x);
            expect(saved(projectPath)).toEqual(before);
            await page.mouse.up();
            await expect.poll(() => clip().timeline_start).toBe(27);
            expect(
              commands.filter((command) => command.type === "MoveClips"),
            ).toHaveLength(1);
            await page.keyboard.press("ControlOrMeta+z");
            await expect.poll(() => clip().timeline_start).toBe(7);
            expect(saved(projectPath).timeline.clips).toEqual(
              before.timeline.clips,
            );
          },
          "single",
        );
      });
      test("F01 the selected pair saves exact 7 and 27 second positions", async ({
        page,
      }, info) => {
        await audit(
          page,
          info,
          profile,
          true,
          async (projectPath, commands) => {
            const ids = ["inventory-move", "inventory-pair"];
            const [first, second] = ids.map((id) =>
              page.locator(
                `[data-testid="timeline-clip"][data-clip-id="${id}"]`,
              ),
            );
            const { point: start } = await prepareMoveBody(page, info, first);
            await first.locator(".clip-hit").click();
            await second
              .locator(".clip-hit")
              .click({ modifiers: ["ControlOrMeta"] });
            await expect(first).toHaveClass(/\bselected\b/);
            await expect(second).toHaveClass(/\bselected\b/);
            const before = saved(projectPath);
            const selectedStarts = () =>
              ids.map(
                (id) =>
                  read(projectPath).timeline.clips.find((row) => row.id === id)!
                    .timeline_start,
              );
            expect(selectedStarts()).toEqual([3, 23]);
            const firstOrigin = await drawn(first);
            const secondOrigin = await drawn(second);
            const pxPerSec = firstOrigin.width / 10;
            await page.mouse.move(start.x, start.y);
            await page.mouse.down();
            await page.mouse.move(start.x + 4 * pxPerSec + 12, start.y, {
              steps: 8,
            });
            await expect
              .poll(async () => (await drawn(first)).x)
              .toBeGreaterThan(firstOrigin.x);
            await expect
              .poll(async () => (await drawn(second)).x)
              .toBeGreaterThan(secondOrigin.x);
            const forward = [await drawn(first), await drawn(second)];
            await page.mouse.move(start.x + 4 * pxPerSec - 2, start.y, {
              steps: 4,
            });
            await expect
              .poll(async () => (await drawn(first)).x)
              .toBeLessThan(forward[0].x);
            await expect
              .poll(async () => (await drawn(second)).x)
              .toBeLessThan(forward[1].x);
            expect(saved(projectPath)).toEqual(before);
            await page.mouse.up();
            await expect.poll(selectedStarts).toEqual([7, 27]);
            const expected = before.timeline.clips.map((clip) => {
              const index = ids.indexOf(clip.id);
              return index < 0
                ? clip
                : { ...clip, timeline_start: [7, 27][index] };
            });
            expect(saved(projectPath).timeline.clips).toEqual(expected);
            expect(
              commands.filter((command) => command.type === "MoveClips"),
            ).toHaveLength(1);
            await page.keyboard.press("ControlOrMeta+z");
            await expect
              .poll(() => saved(projectPath).timeline.clips)
              .toEqual(before.timeline.clips);
          },
          "pair",
        );
      });
    }

    test("F01 native clip move Escape restores preview before later release", async ({
      page,
    }, info) => {
      await audit(page, info, profile, true, async (projectPath, commands) => {
        const block = page.locator(
          '[data-testid="timeline-clip"][data-clip-id="inventory-move"]',
        );
        const { point: start } = await prepareMoveBody(page, info, block);
        const before = saved(projectPath);
        const beforeSelection = await drawn(block);
        const keys: { key: string; trusted: boolean; prevented: boolean }[] =
          [];
        await page.exposeFunction(
          "recordClipRecovery",
          (event: (typeof keys)[number]) => keys.push(event),
        );
        await page.evaluate(() => {
          const report = (
            window as unknown as {
              recordClipRecovery: (event: {
                key: string;
                trusted: boolean;
                prevented: boolean;
              }) => Promise<void>;
            }
          ).recordClipRecovery;
          document.addEventListener(
            "keydown",
            (event) => {
              setTimeout(() => {
                void report({
                  key: event.key,
                  trusted: event.isTrusted,
                  prevented: event.defaultPrevented,
                });
              }, 0);
            },
            true,
          );
        });
        await page.mouse.move(start.x, start.y);
        await page.mouse.down();
        await expect(block).toHaveClass(/selected/);
        await page.evaluate(
          () =>
            new Promise<void>((resolve) =>
              requestAnimationFrame(() =>
                requestAnimationFrame(() => resolve()),
              ),
            ),
        );
        const origin = await drawn(block);
        await evidence(page, info, "clip-selected-layout", {
          beforeSelection,
          origin,
          saved: saved(projectPath),
          commands,
        });
        expect(saved(projectPath)).toEqual(before);
        expect(commands).toEqual([]);
        await page.mouse.move(start.x + 24, start.y, { steps: 5 });
        await expect
          .poll(async () => (await drawn(block)).x)
          .not.toBe(origin.x);
        await page.keyboard.press("Escape");
        await expect.poll(() => drawn(block)).toEqual(origin);
        await expect(page.locator(".clip-moving,.clip-move-ghost")).toHaveCount(
          0,
        );
        await page.mouse.move(start.x + 40, start.y);
        await expect.poll(() => drawn(block)).toEqual(origin);
        await page.mouse.up();
        expect(saved(projectPath)).toEqual(before);
        expect(commands).toEqual([]);
        expect(keys).toContainEqual({
          key: "Escape",
          trusted: true,
          prevented: true,
        });
        await evidence(page, info, "clip-cancel-layout", {
          beforeSelection,
          origin,
          canceled: await drawn(block),
          keys,
          saved: saved(projectPath),
          commands,
        });
      });
    });
    test("F10 native chapter and social body drag preview then one commit and Undo", async ({
      page,
    }, info) => {
      await audit(page, info, profile, false, async (projectPath, commands) => {
        for (const item of [
          {
            label: /^Chapter Inventory chapter,/,
            type: "UpdateChapter",
            social: false,
          },
          {
            label: /^Clip idea Inventory social,/,
            type: "UpdateSocialClip",
            social: true,
          },
        ]) {
          const target = page.getByRole("button", {
            name: item.label,
            exact: true,
          });
          await expect(target).toBeVisible();
          const before = saved(projectPath);
          const tap = await center(target);
          const beforeTap = await drawn(target);
          const count = commands.filter((c) => c.type === item.type).length;
          await page.mouse.move(tap.x, tap.y);
          await page.mouse.down();
          await page.mouse.up();
          expect(saved(projectPath)).toEqual(before);
          expect(commands.filter((c) => c.type === item.type)).toHaveLength(
            count,
          );
          await page.evaluate(
            () =>
              new Promise<void>((resolve) =>
                requestAnimationFrame(() =>
                  requestAnimationFrame(() => resolve()),
                ),
              ),
          );
          const start = await center(target);
          const origin = await drawn(target);
          const hit = await target.evaluate(
            (element, point) => ({
              owned: element.contains(
                document.elementFromPoint(point.x, point.y),
              ),
              hit: document.elementFromPoint(point.x, point.y)?.outerHTML,
            }),
            start,
          );
          expect(hit.owned).toBe(true);
          await page.mouse.move(start.x, start.y);
          await page.mouse.down();
          const owner = await target.evaluate((element) => {
            for (let id = 1; id < 32; id++)
              if (element.hasPointerCapture(id)) return id;
            return null;
          });
          expect(owner).not.toBeNull();
          await page.mouse.move(start.x + 26.5, start.y, { steps: 5 });
          await expect
            .poll(async () => (await drawn(target)).x)
            .not.toBe(origin.x);
          const forward = await drawn(target);
          expect(Math.abs(forward.x - origin.x - 26.5)).toBeLessThan(
            item.social ? 0.05 : 0.6,
          );
          expect(saved(projectPath)).toEqual(before);
          await page.mouse.move(start.x + 14.25, start.y, { steps: 4 });
          await expect
            .poll(async () => (await drawn(target)).x)
            .toBeLessThan(forward.x);
          await evidence(page, info, item.type, {
            beforeTap,
            hit,
            owner,
            origin,
            forward,
            before,
            preview: await drawn(target),
          });
          await page.mouse.up();
          await expect
            .poll(() => commands.filter((c) => c.type === item.type).length)
            .toBe(count + 1);
          await expect
            .poll(() =>
              item.social
                ? saved(projectPath).social
                : saved(projectPath).chapters,
            )
            .not.toEqual(item.social ? before.social : before.chapters);
          await page.keyboard.press("ControlOrMeta+z");
          await expect
            .poll(() =>
              item.social
                ? saved(projectPath).social
                : saved(projectPath).chapters,
            )
            .toEqual(item.social ? before.social : before.chapters);
        }
      });
    });
    test("F10 native chapter and social Escape cancel held movement and release", async ({
      page,
    }, info) => {
      await audit(page, info, profile, false, async (projectPath, commands) => {
        const probe = await markerGestureProbe(page);
        try {
          for (const label of [
            /^Chapter Inventory chapter,/,
            /^Clip idea Inventory social,/,
          ]) {
            const target = page.getByRole("button", {
              name: label,
              exact: true,
            });
            const start = await center(target);
            const origin = await drawn(target);
            const before = saved(projectPath);
            await probe.mark(`${label.source}:before-begin`);
            await page.mouse.move(start.x, start.y);
            await page.mouse.down();
            await page.mouse.move(start.x + 20.5, start.y, { steps: 5 });
            await probe.mark(`${label.source}:after-begin`);
            await expect
              .poll(async () => (await drawn(target)).x)
              .not.toBe(origin.x);
            await page.keyboard.press("Escape");
            await expect.poll(() => drawn(target)).toEqual(origin);
            await page.mouse.move(start.x + 40.25, start.y);
            await expect.poll(() => drawn(target)).toEqual(origin);
            await probe.mark(`${label.source}:before-up`);
            await page.mouse.up();
            await probe.mark(`${label.source}:after-up`);
            expect(saved(projectPath)).toEqual(before);
            expect(commands).toEqual([]);
          }
        } finally {
          await probe.attach(
            info,
            `inventory-escape-focus-pointer-order-${profile.id}`,
          );
        }
      });
    });
    test("F10 native Tab cancels a held chapter or social pointer drag", async ({
      page,
    }, info) => {
      await audit(page, info, profile, false, async (projectPath, commands) => {
        for (const label of [
          /^Chapter Inventory chapter,/,
          /^Clip idea Inventory social,/,
        ]) {
          const target = page.getByRole("button", { name: label, exact: true });
          await target.focus();
          await expect(target).toBeFocused();
          const start = await center(target);
          const origin = await drawn(target);
          const before = saved(projectPath);
          await page.mouse.move(start.x, start.y);
          await page.mouse.down();
          await page.mouse.move(start.x + 20.5, start.y, { steps: 5 });
          await expect
            .poll(async () => (await drawn(target)).x)
            .not.toBe(origin.x);
          await page.keyboard.press("Tab");
          await expect(target).not.toBeFocused();
          await expect.poll(() => drawn(target)).toEqual(origin);
          await expect(page.locator(".sys-readout")).toHaveCount(0);
          await page.mouse.move(start.x + 40.25, start.y);
          await expect.poll(() => drawn(target)).toEqual(origin);
          await page.mouse.up();
          expect(saved(projectPath)).toEqual(before);
          expect(commands).toEqual([]);
        }
      });
    });
    test("F10 exposed pending drag or constrained exact timing restores with Undo", async ({
      page,
    }, info) => {
      await audit(page, info, profile, false, async (projectPath, commands) => {
        const region = page.locator(
          '.pending-overlay[data-pending-id="inventory-pending"]',
        );
        await region.locator(".pending-hit").click();
        const handle = region.locator(".pending-handle.end");
        const handleCount = await handle.count();
        const handleHit =
          handleCount > 0
            ? await handle.evaluate((element) => {
                const rect = element.getBoundingClientRect();
                const hit = document.elementFromPoint(
                  rect.x + rect.width / 2,
                  rect.y + rect.height / 2,
                );
                return {
                  owned: element.contains(hit),
                  hit: hit?.outerHTML,
                  rect: rect.toJSON(),
                };
              })
            : null;
        if (!handleHit?.owned) {
          const end = page.getByLabel("Source end", { exact: true });
          if (handleCount === 0 && !(await end.isVisible()))
            await selectionBar(page)
              .getByRole("button", { name: "Inspect" })
              .click();
          const before = saved(projectPath);
          await expect(end).toBeVisible();
          await end.press("Enter");
          await page
            .getByRole("textbox", { name: "Source end", exact: true })
            .fill("25");
          expect(saved(projectPath)).toEqual(before);
          expect(commands).toEqual([]);
          await page
            .getByRole("textbox", { name: "Source end", exact: true })
            .press("Alt+Enter");
          await expect
            .poll(
              () =>
                commands.filter((c) => c.type === "UpdatePendingEdit").length,
            )
            .toBe(1);
          await expect.poll(() => saved(projectPath).pending[0].end).toBe(25);
          expect(saved(projectPath).pending[0].start).toBe(8);
          await page.keyboard.press("ControlOrMeta+z");
          await expect
            .poll(() => saved(projectPath).pending)
            .toEqual(before.pending);
          await evidence(page, info, "pending-numeric-alternative", {
            draggable: false,
            reason:
              handleCount === 0
                ? "Inspect opens the numeric fields"
                : "Inspector covers the inline handle center",
            handleHit,
            before,
            restored: saved(projectPath).pending,
            commands,
          });
          return;
        }
        const start = await center(handle);
        const origin = await drawn(region);
        const before = saved(projectPath);
        await handle.focus();
        await page.mouse.move(start.x, start.y);
        await page.mouse.down();
        await page.mouse.move(start.x + 12, start.y, { steps: 4 });
        await expect
          .poll(async () => (await drawn(region)).width)
          .not.toBe(origin.width);
        expect(saved(projectPath)).toEqual(before);
        await page.keyboard.press("Escape");
        await expect
          .poll(async () => (await drawn(region)).width)
          .toBe(origin.width);
        await page.mouse.up();
        expect(saved(projectPath)).toEqual(before);
        expect(
          commands.filter((c) => c.type === "UpdatePendingEdit"),
        ).toHaveLength(0);
        await page.mouse.move(start.x, start.y);
        await page.mouse.down();
        await page.mouse.move(start.x + 18, start.y, { steps: 4 });
        await expect
          .poll(async () => (await drawn(region)).width)
          .not.toBe(origin.width);
        const forward = await drawn(region);
        await page.mouse.move(start.x + 12, start.y, { steps: 3 });
        await expect
          .poll(async () => (await drawn(region)).width)
          .toBeLessThan(forward.width);
        expect(saved(projectPath)).toEqual(before);
        await evidence(page, info, "pending-edge-preview", {
          origin,
          forward,
          preview: await drawn(region),
          before,
        });
        await page.mouse.up();
        await expect
          .poll(
            () => commands.filter((c) => c.type === "UpdatePendingEdit").length,
          )
          .toBe(1);
        await expect
          .poll(() => saved(projectPath).pending)
          .not.toEqual(before.pending);
        expect(saved(projectPath).pending[0].start).toBe(8);
        await page.keyboard.press("ControlOrMeta+z");
        await expect
          .poll(() => saved(projectPath).pending)
          .toEqual(before.pending);
      });
    });
    test("F06 native passage drag and Shift click select literal word endpoints without writes", async ({
      page,
    }, info) => {
      await audit(page, info, profile, false, async (projectPath, commands) => {
        if (profile.width < 720) await phone.showText(page);
        else await openPanel(page, "transcript");
        await expect(page.locator(".sys-script-word").first()).toBeVisible();
        const words = page.locator(
          '.sys-script-body .sys-script-word[data-word-key^="reference:"]',
        );
        const first = words.nth(0),
          third = words.nth(2);
        const a = await center(first);
        const before = saved(projectPath);
        await page.mouse.move(a.x, a.y);
        await page.mouse.down();
        // The Inspector tracks the growing range and can reflow the list, so
        // the pointer follows the third word until its position holds still.
        let b = await center(third);
        await expect
          .poll(async () => {
            await page.mouse.move(b.x, b.y, { steps: 8 });
            const next = await center(third);
            const settled = next.x === b.x && next.y === b.y;
            b = next;
            return settled;
          })
          .toBe(true);
        await page.mouse.up();
        await expect(first).toHaveAttribute("data-selected");
        await expect(words.nth(1)).toHaveAttribute("data-selected");
        await expect(third).toHaveAttribute("data-selected");
        await expect(words.nth(3)).not.toHaveAttribute("data-selected");
        expect(saved(projectPath)).toEqual(before);
        expect(commands).toHaveLength(0);
        await evidence(page, info, "passage-native", {
          first: await first.getAttribute("data-word-key"),
          third: await third.getAttribute("data-word-key"),
          before,
        });
        await first.click();
        await third.click({ modifiers: ["Shift"] });
        await expect(first).toHaveAttribute("data-selected");
        await expect(words.nth(1)).toHaveAttribute("data-selected");
        await expect(third).toHaveAttribute("data-selected");
        await expect(words.nth(3)).not.toHaveAttribute("data-selected");
        expect(saved(projectPath)).toEqual(before);
        expect(commands).toHaveLength(0);
        await page.keyboard.press("Escape");
        await expect(first).not.toHaveAttribute("data-selected");
        expect(saved(projectPath)).toEqual(before);
      });
    });
  });
}
