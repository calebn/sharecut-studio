import { expect, type Page, test } from "@playwright/test";
import { expectPageAxeClean } from "./axe";
import { e2eProjectPath } from "./env";
import { openPhoneTimeline, rememberInspectorDetent } from "./phoneTimeline";
import { withShareableProject } from "./shareableProject";
import {
  inspectSelection,
  inspectSelectionByKey,
  openProject,
} from "./stageNav";

test.describe("Clip inspector join rows", () => {
  test("is axe-clean with a left neighbour and keeps focus order", async ({
    page,
  }) => {
    await openProject(page, e2eProjectPath);
    await expect(page.getByRole("heading", { level: 1 })).toContainText(
      /aligned dialogue/i,
    );
    const lanes = page.locator(".lane-row");
    await expect(lanes.first().locator(".clip-block")).toHaveCount(1);
    // Shift+ArrowRight nudges the playhead 5 s; Mod+K splits the dialogue tracks there.
    await page.keyboard.press("Shift+ArrowRight");
    await page.keyboard.press("Shift+ArrowRight");
    await page.keyboard.press("ControlOrMeta+K");
    await expect(lanes.first().locator(".clip-block")).toHaveCount(2);
    try {
      // The split leaves both dialogue clips selected and the multi-clip Inspector
      // has no join row, so drop the selection and pick the one clip.
      const actions = page.getByRole("toolbar", {
        name: /^(Selection|Edit) actions$/,
      });
      await expect(actions).toBeVisible();
      await page.keyboard.press("Escape");
      await expect(actions).toHaveCount(0);
      await lanes.first().locator(".clip-block").nth(1).click();
      await inspectSelection(page);
      const joinType = page.getByRole("group", { name: "Start join" });
      await expect(joinType).toBeVisible();
      await expect(page.getByRole("group", { name: "End join" })).toHaveCount(
        0,
      );
      await expectPageAxeClean(page, ".sys-inspector");
      await joinType.getByRole("button").last().focus();
      await page.keyboard.press("Tab");
      await expect(
        page.getByRole("spinbutton", { name: "Start join length" }),
      ).toBeFocused();
      await page.keyboard.press("Tab");
      await expect(
        page.getByRole("spinbutton", { name: "Start join offset" }),
      ).toBeFocused();
      await expectPageAxeClean(page, ".sys-inspector");
    } finally {
      // Leave the shared live E2E project as later specs expect it.
      await page.keyboard.press("Escape");
      await page.keyboard.press("ControlOrMeta+Z");
      await expect(lanes.first().locator(".clip-block")).toHaveCount(1);
    }
  });
});

test.describe("Clip inspector fade controls", () => {
  test("commits one keyboard fade step and one Undo restores the saved pair", async ({
    page,
  }) => {
    await openProject(page, e2eProjectPath);
    const snapshotResponse = await page.request.get(
      `/api/project?path=${encodeURIComponent(e2eProjectPath)}&phase=full`,
    );
    expect(snapshotResponse.ok()).toBe(true);
    const snapshot = (await snapshotResponse.json()) as {
      clips: {
        tracks: Record<
          string,
          { id: string; fade_in_ms: number; fade_out_ms: number }[]
        >;
      };
    };
    const firstBlock = page.locator(".lane-row .clip-block").first();
    const visibleClipId = await firstBlock.getAttribute("data-clip-id");
    const clip = Object.values(snapshot.clips.tracks)
      .flat()
      .find((row) => row.id === visibleClipId);
    if (clip === undefined)
      throw new Error("visible clip is missing from the project snapshot");
    await firstBlock.click();
    await inspectSelection(page);

    const fadeIn = page.getByRole("spinbutton", { name: "Fade in" });
    await expect(fadeIn).not.toHaveAttribute("aria-readonly", "true");
    const before = Number(await fadeIn.getAttribute("aria-valuenow"));
    const maximum = Number(await fadeIn.getAttribute("aria-valuemax"));
    const expected = before < maximum ? before + 1 : before - 1;
    const fadeRequest = page.waitForRequest((request) => {
      if (!request.url().includes("/api/document/command")) return false;
      try {
        const body = request.postDataJSON();
        return body?.type === "SetClipFade";
      } catch {
        return false;
      }
    });
    await fadeIn.press(expected > before ? "ArrowUp" : "ArrowDown");
    const request = await fadeRequest;
    expect(request.postDataJSON()).toMatchObject({
      type: "SetClipFade",
      payload: {
        clip_id: clip.id,
        fade_in_ms: expected,
        fade_out_ms: clip.fade_out_ms,
      },
    });
    const response = await request.response();
    expect(response?.ok()).toBe(true);

    await expect
      .poll(async () => {
        const result = await page.request.get(
          `/api/project?path=${encodeURIComponent(e2eProjectPath)}&phase=full`,
        );
        const current = (await result.json()) as typeof snapshot;
        return Object.values(current.clips.tracks)
          .flat()
          .find((row) => row.id === clip.id)?.fade_in_ms;
      })
      .toBe(expected);

    const undoRequest = page.waitForRequest((candidate) => {
      if (!candidate.url().includes("/api/document/command")) return false;
      try {
        return candidate.postDataJSON()?.type === "UndoHistory";
      } catch {
        return false;
      }
    });
    // A Scrub value owns its keys, so Undo needs a focus that is not a field.
    await page.getByRole("button", { name: "Close", exact: true }).focus();
    await page.keyboard.press("ControlOrMeta+Z");
    const undo = await undoRequest;
    expect(undo.postDataJSON()).toMatchObject({ type: "UndoHistory" });
    const undoResponse = await undo.response();
    expect(undoResponse?.ok()).toBe(true);
    // Undo answers with a delta (#7465): the saved project and the page hold the result.
    expect(await undoResponse?.json()).toHaveProperty("snapshot.delta");
    await expect
      .poll(async () => {
        const restored = (await savedJoinClips(page, e2eProjectPath)).find(
          (row) => row.id === clip.id,
        );
        return (
          restored && {
            fade_in_ms: restored.fade_in_ms,
            fade_out_ms: restored.fade_out_ms,
          }
        );
      })
      .toEqual({
        fade_in_ms: clip.fade_in_ms,
        fade_out_ms: clip.fade_out_ms,
      });
    await expect(fadeIn).toHaveAttribute("aria-valuenow", String(before));
  });
});

const JOIN_WAIT_REASON = "Wait for the current action to finish.";

type JoinSnapshot = {
  id: string;
  fade_in_ms: number;
  fade_out_ms: number;
  join_in_mode: string;
  source_start: number;
  source_end: number;
  timeline_start: number;
  timeline_end: number;
};
async function savedJoinClips(page: Page, projectPath: string) {
  const response = await page.request.get(
    `/api/project?path=${encodeURIComponent(projectPath)}&phase=full`,
  );
  expect(response.ok()).toBe(true);
  const snapshot = (await response.json()) as {
    clips: { tracks: Record<string, JoinSnapshot[]> };
  };
  return Object.values(snapshot.clips.tracks).flat();
}

for (const { width, touch, short } of [
  { width: 1440, touch: false, short: false },
  { width: 390, touch: true, short: false },
  { width: 320, touch: true, short: true },
]) {
  test.describe(`Join save wait at ${width}`, () => {
    test.use({
      viewport: { width: 1440, height: 900 },
      hasTouch: touch,
      isMobile: touch,
      reducedMotion: "reduce",
    });
    for (const change of ["clip length", "clip type", "seam length"] as const) {
      test(`explains a held ${change} save`, async ({ page }, testInfo) => {
        await withShareableProject(async (projectPath) => {
          if (touch) await rememberInspectorDetent(page, "full");
          await openProject(page, projectPath);
          const lane = page.locator(".lane-row").first();
          await expect(lane.locator(".clip-block")).toHaveCount(1);
          await page.keyboard.press("Shift+ArrowRight");
          await page.keyboard.press("Shift+ArrowRight");
          await page.keyboard.press("ControlOrMeta+K");
          await expect(lane.locator(".clip-block")).toHaveCount(2);
          const setupToast = page
            .getByRole("region", { name: "Status messages" })
            .locator(".ui-toast")
            .filter({ hasText: "Split at" });
          await expect(setupToast).toBeVisible();
          await setupToast
            .getByRole("button", { name: "Dismiss", exact: true })
            .click();
          await expect(setupToast).toBeHidden();
          await page.keyboard.press("Escape");
          if (touch) {
            await page.setViewportSize({ width: 390, height: 844 });
            await openPhoneTimeline(page);
          }
          const leftId = await lane
            .locator(".clip-block")
            .first()
            .getAttribute("data-clip-id");
          const rightId = await lane
            .locator(".clip-block")
            .nth(1)
            .getAttribute("data-clip-id");
          if (!leftId || !rightId)
            throw new Error("split clips lack identities");
          const beforeClips = await savedJoinClips(page, projectPath);
          const left = beforeClips.find((clip) => clip.id === leftId)!;
          const right = beforeClips.find((clip) => clip.id === rightId)!;
          const seam = change === "seam length";
          await (seam
            ? lane.locator(".seam-mark .sys-seam-hit")
            : lane.locator(".clip-block").nth(1)
          ).click();
          await inspectSelectionByKey(page);
          const dialog = page.locator(".sys-inspector");
          const rows = dialog.locator(".sys-inspector-rows");
          const length = dialog.getByRole("spinbutton", {
            name: seam ? "Length" : "Start join length",
            exact: true,
          });
          const offset = dialog.getByRole("spinbutton", {
            name: seam ? "Offset" : "Start join offset",
            exact: true,
          });
          const type = dialog.getByRole("group", {
            name: "Start join",
            exact: true,
          });
          await expect(length).not.toHaveAttribute("aria-readonly", "true");
          await expect(offset).not.toHaveAttribute("aria-readonly", "true");
          if (short) {
            await page.setViewportSize({ width: 320, height: 568 });
            await page.locator("html").evaluate((html) => {
              html.style.fontSize = "32px";
            });
            await expect(
              page.locator(".sys-inspector--takeover"),
            ).toBeVisible();
          }
          const button = type.getByRole("button", { name: "Hard edge" });
          const active = change === "clip type" ? button : length;
          await active.scrollIntoViewIfNeeded();
          const before = Number(await length.getAttribute("aria-valuenow"));
          const max = Number(await length.getAttribute("aria-valuemax"));
          const next = before < max ? before + 1 : before - 1;
          const idleGap = () =>
            dialog.evaluate((node, isSeam) => {
              const last = node
                .querySelector(
                  isSeam ? '[data-row="offset"]' : '[data-row="start-offset"]',
                )!
                .getBoundingClientRect();
              const following = node
                .querySelector(
                  isSeam ? '[data-row="ab"]' : '[data-row="bleed"]',
                )!
                .getBoundingClientRect();
              return following.top - last.bottom;
            }, seam);
          const beforeGap = await idleGap();
          let finish!: () => void;
          const held = new Promise<void>((resolve) => {
            finish = resolve;
          });
          const commands: { type: string; payload: Record<string, unknown> }[] =
            [];
          await page.route("**/api/document/command**", async (route) => {
            const command = route.request().postDataJSON();
            if (command.type === "SetClipJoin") {
              commands.push(command);
              await held;
            }
            await route.continue();
          });
          const reply = page.waitForResponse(
            (response) =>
              response.url().includes("/api/document/command") &&
              response.request().postDataJSON()?.type === "SetClipJoin",
          );
          try {
            if (change === "clip type") {
              if (touch) await button.tap();
              else await button.click();
            } else if (touch) {
              await length.tap();
              const input = dialog.getByRole("textbox", {
                name: seam ? "Length" : "Start join length",
                exact: true,
              });
              await input.fill(String(next));
              await input.press("Enter");
            } else {
              await length.press(next > before ? "ArrowUp" : "ArrowDown");
            }
            await expect.poll(() => commands.length).toBe(1);
            const status = rows
              .getByRole("status")
              .filter({ hasText: JOIN_WAIT_REASON });
            await expect(status).toHaveCount(1);
            const noteId = await status
              .getByText(JOIN_WAIT_REASON, { exact: true })
              .getAttribute("id");
            if (!noteId) throw new Error("wait status lacks a description id");
            for (const field of [length, offset]) {
              await expect(field).toHaveAttribute("aria-readonly", "true");
              await expect(field).toHaveAccessibleDescription(JOIN_WAIT_REASON);
              await expect(field).toHaveAttribute("aria-describedby", noteId);
            }
            if (!seam) {
              for (const option of await type.getByRole("button").all()) {
                await expect(option).toBeDisabled();
                await expect(option).toHaveAccessibleDescription(
                  JOIN_WAIT_REASON,
                );
                await expect(option).toHaveAttribute(
                  "aria-describedby",
                  noteId,
                );
              }
              for (const name of ["Start", "Gain"]) {
                const field = dialog.getByRole("spinbutton", {
                  name,
                  exact: true,
                });
                await expect(field).toHaveAttribute("aria-readonly", "true");
                await expect(field).toHaveAccessibleDescription(
                  JOIN_WAIT_REASON,
                );
              }
            }
            await active.scrollIntoViewIfNeeded();
            if (change !== "clip type") await expect(active).toBeFocused();
            const labelGap = await active.evaluate((field) => {
              const label = field
                .closest(".sys-inspector-row")!
                .querySelector(".sys-inspector-label")!;
              const range = document.createRange();
              range.selectNodeContents(label);
              const labelBox = range.getBoundingClientRect();
              const fieldBox = field.getBoundingClientRect();
              return Math.max(
                fieldBox.left - labelBox.right,
                fieldBox.top - labelBox.bottom,
              );
            });
            expect(labelGap).toBeGreaterThan(0);
            await expect(status).toBeInViewport({ ratio: 1 });
            await expect(active).toBeInViewport({ ratio: 1 });
            for (const target of [status, active]) {
              expect(
                await target.evaluate((element) => {
                  const rect = element.getBoundingClientRect();
                  return element.contains(
                    document.elementFromPoint(
                      rect.x + rect.width / 2,
                      rect.y + rect.height / 2,
                    ),
                  );
                }),
              ).toBe(true);
            }
            if (change !== "clip type")
              await expect(active.locator(".sys-scrub-value")).toBeInViewport({
                ratio: 1,
              });
            await expectPageAxeClean(page, ".sys-inspector");
            await page.screenshot({ path: testInfo.outputPath("held.png") });
          } finally {
            finish();
          }
          expect((await reply).ok()).toBe(true);
          if (change === "clip type") {
            await expect(button).not.toBeDisabled();
            await expect(button).toHaveAttribute("aria-pressed", "true");
            await expect(length).toHaveCount(0);
          } else {
            await expect(length).not.toHaveAttribute("aria-readonly", "true");
            await expect(length).toHaveAttribute("aria-valuenow", String(next));
            await expect(length).toHaveAccessibleDescription("");
            await expect
              .poll(async () => Math.abs((await idleGap()) - beforeGap))
              .toBeLessThanOrEqual(0.001);
          }
          await expect(offset).not.toHaveAttribute("aria-readonly", "true");
          await expect(offset).toHaveAccessibleDescription("");
          if (!seam) {
            for (const option of await type.getByRole("button").all()) {
              await expect(option).not.toBeDisabled();
              await expect(option).not.toHaveAccessibleDescription(
                JOIN_WAIT_REASON,
              );
              await expect(option).toHaveAccessibleDescription(
                (await option.getAttribute("data-tip"))!,
              );
            }
            for (const name of ["Start", "Gain"]) {
              const field = dialog.getByRole("spinbutton", {
                name,
                exact: true,
              });
              await expect(field).not.toHaveAttribute("aria-readonly", "true");
              await expect(field).toHaveAccessibleDescription("");
            }
          }
          await expect(
            rows.getByText(JOIN_WAIT_REASON, { exact: true }),
          ).toHaveCount(0);
          expect(commands).toHaveLength(1);
          expect(commands[0].payload).toEqual(
            change === "clip type"
              ? { left_clip_id: leftId, right_clip_id: rightId, mode: "cut" }
              : {
                  left_clip_id: leftId,
                  right_clip_id: rightId,
                  mode: "fade",
                  length_ms: next,
                },
          );
          const after = await savedJoinClips(page, projectPath);
          const placement = ({
            source_start,
            source_end,
            timeline_start,
            timeline_end,
          }: JoinSnapshot) => ({
            source_start,
            source_end,
            timeline_start,
            timeline_end,
          });
          const leftAfter = after.find((clip) => clip.id === leftId)!;
          const rightAfter = after.find((clip) => clip.id === rightId)!;
          expect(placement(leftAfter)).toEqual(placement(left));
          expect(placement(rightAfter)).toEqual(placement(right));
          expect(rightAfter.join_in_mode).toBe(
            change === "clip type" ? "cut" : "fade",
          );
          if (change !== "clip type") {
            expect(leftAfter.fade_out_ms).toBe(next);
            expect(rightAfter.fade_in_ms).toBe(next);
          }
          await expectPageAxeClean(page, ".sys-inspector");
        });
      });
    }
  });
}
