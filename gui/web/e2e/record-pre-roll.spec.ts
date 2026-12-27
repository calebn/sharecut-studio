import { type Browser, expect, type Locator, test } from "@playwright/test";
import { expectSurfaceAxeClean } from "./axe";
import { controlGeometry } from "./inspectorResponsiveEvidence";
import { CHROMIUM_FAKE_MEDIA_ARGS } from "./launchOptions";
import {
  createRecordRoom,
  expectHostSeesJoined,
  hostRecordSnapshot,
  joinAsGuest,
  markSharecutE2e,
  openHostMore,
  openHostRecordRoom,
  roomPill,
  roomTile,
} from "./recordRoom";
import { inRoom, LAPTOP, phoneAt } from "./recordRoomPages";
import { withShareableProject } from "./shareableProject";
import { openProject } from "./stageNav";
import { withBrowserPages } from "./twoBrowserPages";

test.use({
  launchOptions: { args: [...CHROMIUM_FAKE_MEDIA_ARGS] },
});

const QUIET = /^Quiet please( · [123])?$/;
const LIVE_PILL = /^\d+:\d{2} · Take \d+$/;

type PreRollSnapshot = Awaited<ReturnType<typeof hostRecordSnapshot>> & {
  pre_roll?: { requested_wall_ms: number } | null;
  takes?: Array<{ session_start_wall_ms: number }>;
};

test.describe("Quiet please", () => {
  test("the first Record counts down in every room, then a second tap skips it", async ({
    browser,
  }: {
    browser: Browser;
  }) => {
    await withShareableProject(async (projectPath) => {
      await withBrowserPages(browser, [{}, {}], async ([host, guest]) => {
        await markSharecutE2e(host);
        await openProject(host, projectPath, { query: "&e2e=1" });
        await expect(host.getByRole("heading", { level: 1 })).toBeVisible();
        const room = await createRecordRoom(host, projectPath);
        const roomDlg = await openHostRecordRoom(host);
        await markSharecutE2e(guest);
        await joinAsGuest(guest, room.guest.token, "Ava");
        const record = roomDlg.getByRole("button", {
          name: "Record",
          exact: true,
        });
        await expect(record).toBeEnabled();

        await expectHostSeesJoined(host, roomDlg, "Ava");
        const tileBefore = await roomTile(host, "Ava").boundingBox();
        await record.click();
        await expect(roomPill(guest)).toHaveText(QUIET);
        await expect(roomPill(host)).toHaveText(QUIET);
        // The count does not move the room: the tiles stay where they were.
        const tileDuring = await roomTile(host, "Ava").boundingBox();
        expect(tileDuring?.y).toBe(tileBefore?.y);
        // The numeral covers the avatar only, so the name keeps full contrast.
        await expect(host.locator(".sys-room-numeral").first()).toBeVisible();
        // The guest's pill and numeral read the same countdown the host runs.
        await expect(guest.locator(".sys-room-numeral").first()).toBeVisible();
        const startNow = roomDlg.getByRole("button", {
          name: /^Start now(, [123])?$/,
        });
        await expect(startNow).toBeVisible();
        // The second tap lands past the double-click guard, once the count reads 2.
        await expect(roomPill(host)).toHaveText(/^Quiet please · [21]$/);
        await startNow.click();
        await expect(roomPill(guest)).toHaveText(LIVE_PILL);

        const snap = (await hostRecordSnapshot(
          host,
          projectPath,
        )) as PreRollSnapshot;
        expect(snap.state).toBe("recording");
        expect(snap.takes).toHaveLength(1);
        expect(snap.pre_roll ?? null).toBeNull();
      });
    });
  });

  test("with nobody skipping, the take starts when the count ends", async ({
    browser,
  }: {
    browser: Browser;
  }) => {
    await withShareableProject(async (projectPath) => {
      await withBrowserPages(browser, [{}, {}], async ([host, guest]) => {
        await markSharecutE2e(host);
        await openProject(host, projectPath, { query: "&e2e=1" });
        await expect(host.getByRole("heading", { level: 1 })).toBeVisible();
        const room = await createRecordRoom(host, projectPath);
        const roomDlg = await openHostRecordRoom(host);
        await markSharecutE2e(guest);
        await joinAsGuest(guest, room.guest.token, "Ava");
        const record = roomDlg.getByRole("button", {
          name: "Record",
          exact: true,
        });
        await expect(record).toBeEnabled();
        await expectHostSeesJoined(host, roomDlg, "Ava");
        await record.click();
        await expect(roomPill(guest)).toHaveText(QUIET);
        await expect(roomPill(guest)).toHaveText(LIVE_PILL, {
          timeout: 10_000,
        });
        const snap = (await hostRecordSnapshot(
          host,
          projectPath,
        )) as PreRollSnapshot;
        expect(snap.state).toBe("recording");
        expect(snap.takes).toHaveLength(1);
      });
    });
  });
});

const WAIT = "Wait for the current action to finish.";
const SETTINGS = [
  {
    label: "Quiet please countdown",
    command: "SetPreRoll",
    payload: { enabled: false },
  },
  { label: "Record my mic", command: "Consent", payload: { accepted: false } },
] as const;

async function description(button: Locator): Promise<Locator> {
  const id = await button.getAttribute("aria-describedby");
  expect(id).toBeTruthy();
  return button.page().locator(`[id="${id}"]`);
}

async function expectUncovered(locator: Locator): Promise<void> {
  await expect(locator).toBeInViewport({ ratio: 1 });
  expect(
    await locator.evaluate((element) => {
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

for (const { name, options, large } of [
  { name: "desktop", options: LAPTOP, large: false },
  { name: "phone", options: phoneAt(390), large: false },
  { name: "short phone 200%", options: phoneAt(320, 568), large: true },
]) {
  for (const setting of SETTINGS) {
    test(`${name}: explains waiting for ${setting.label}`, async ({
      browser,
    }, info) => {
      await inRoom(
        browser,
        { host: options },
        async ({ host, projectPath }) => {
          if (large) {
            await host.locator("html").evaluate((node) => {
              node.style.fontSize = "32px";
            });
            await expect(host.locator("html")).toHaveAttribute(
              "data-frame-short",
              "",
            );
          }
          const more = await openHostMore(host);
          const countdown = more.getByRole("button", {
            name: "Quiet please countdown",
          });
          const mic = more.getByRole("button", { name: "Record my mic" });
          const active = more.getByRole("button", { name: setting.label });
          const note = (await description(active)).locator(
            "span:not([aria-hidden])",
          );
          const live = more.getByRole("status").filter({ hasText: WAIT });
          await expect(active).toHaveAttribute("aria-pressed", "true");
          await expect(active).toBeEnabled();
          await expect(live).toHaveCount(0);
          let release!: () => void;
          const held = new Promise<void>((resolve) => {
            release = resolve;
          });
          const commands: unknown[] = [];
          await host.route("**/api/record/command", async (route) => {
            const body = route.request().postDataJSON();
            if (body?.command_type === setting.command) {
              commands.push(body.payload);
              await held;
            }
            await route.continue();
          });
          try {
            await active.scrollIntoViewIfNeeded();
            const before = await active.boundingBox();
            expect(before).not.toBeNull();
            if (options.hasTouch) await active.tap();
            else await active.press("Enter");
            await expect.poll(() => commands.length).toBe(1);
            for (const button of [countdown, mic]) {
              await expect(button).toBeDisabled();
              await expect(button).toHaveAccessibleDescription(WAIT);
              await expect(
                (await description(button)).locator("span:not([aria-hidden])"),
              ).toHaveText(WAIT);
            }
            await expect(live).toHaveCount(1);
            // A gate keeps keyboard focus; a tap's focus is let go.
            if (options.hasTouch) await expect(active).not.toBeFocused();
            else await expect(active).toBeFocused();
            await expectUncovered(active);
            await expectUncovered(note);
            const waiting = await active.boundingBox();
            expect(waiting).toEqual(before);
            await info.attach("wait geometry", {
              body: JSON.stringify({
                viewport: host.viewportSize(),
                setting: setting.label,
                before,
                waiting,
                reason: await note.boundingBox(),
              }),
              contentType: "application/json",
            });
            await expect(more.locator(".sys-sheet-centered")).toHaveCount(1);
            await expectSurfaceAxeClean(host, ".sys-sheet-centered");
            await host.screenshot({ path: info.outputPath("waiting.png") });
            await active.press("Enter");
          } finally {
            release();
          }
          await expect(countdown).toBeEnabled();
          await expect(mic).toBeEnabled();
          await expect(active).toHaveAttribute("aria-pressed", "false");
          await expect(live).toHaveCount(0);
          await expect(countdown).toHaveAccessibleDescription(
            /Counts down 3 seconds/,
          );
          await expect(mic).toHaveAccessibleDescription(
            setting.command === "Consent"
              ? /Off: you run the session/
              : /On: your mic is recorded/,
          );
          const snapshot = await hostRecordSnapshot(host, projectPath);
          if (setting.command === "SetPreRoll") {
            expect(snapshot).toMatchObject({ pre_roll_enabled: false });
          } else {
            expect(
              snapshot.participants.find(
                (participant) => participant.participant_id === "p_host",
              ),
            ).toMatchObject({ consented: false });
          }
          expect(commands).toEqual([setting.payload]);
        },
      );
    });
  }
}

for (const { name, options, large } of [
  { name: "desktop", options: LAPTOP, large: false },
  { name: "phone", options: phoneAt(390), large: false },
  { name: "short phone 200%", options: phoneAt(320, 568), large: true },
]) {
  test(`Target save wait ${name}: ordinary host target change`, async ({
    browser,
  }, info) => {
    await withShareableProject(async (projectPath) => {
      await withBrowserPages(browser, [options], async ([host]) => {
        await markSharecutE2e(host);
        await openProject(host, projectPath, { query: "&e2e=1" });
        await expect(host.getByRole("heading", { level: 1 })).toBeVisible();
        await createRecordRoom(host, projectPath, { kind: "end" });
        const room = await openHostRecordRoom(host);
        if (large) {
          await host.locator("html").evaluate((node) => {
            node.style.fontSize = "32px";
          });
          await expect(host.locator("html")).toHaveAttribute(
            "data-frame-short",
            "",
          );
          const comments = host.getByRole("dialog", {
            name: "Comments and takes",
          });
          if (await comments.isVisible())
            await comments
              .getByRole("button", { name: "Close", exact: true })
              .click();
          await expect(comments).toHaveCount(0);
        }
        const chip = room.getByRole("button", {
          name: /Where this session goes/,
        });
        const local = room.locator(".sys-record-target-wait");
        const dock = room.locator(".sys-dock-reason");
        const live = room.getByRole("status").filter({ hasText: WAIT });
        await expect(chip).toBeEnabled();
        await expect(chip).toHaveAccessibleName(/Lands at the end/);
        await expect(local).toHaveCount(0);
        await chip.scrollIntoViewIfNeeded();
        const before = await controlGeometry(chip);
        let release!: () => void;
        const held = new Promise<void>((resolve) => {
          release = resolve;
        });
        const commands: unknown[] = [];
        const reply = host.waitForResponse(
          (r) =>
            r.url().includes("/api/record/command") &&
            r.request().postDataJSON()?.command_type === "SetTarget",
        );
        await host.route("**/api/record/command", async (route) => {
          const body = route.request().postDataJSON();
          if (body?.command_type === "SetTarget") {
            commands.push(body.payload);
            await held;
          }
          await route.continue();
        });
        try {
          if (options.hasTouch) await chip.tap();
          else await chip.press("Enter");
          const choice = host.getByRole("menuitemradio", {
            name: "At the start",
            exact: true,
          });
          if (options.hasTouch) await choice.tap();
          else await choice.press("Enter");
          await expect.poll(() => commands.length).toBe(1);
          await expect(chip).toBeDisabled();
          await expect(chip).toHaveAttribute("data-tip", WAIT);
          await expect(chip).toHaveAccessibleDescription(WAIT);
          await expect(local).toHaveText(WAIT);
          const localId = await local.getAttribute("id");
          expect(localId).toBeTruthy();
          await expect(chip).toHaveAttribute("aria-describedby", localId!);
          await expect(local).not.toHaveAttribute("role", "status");
          await expect(dock).toHaveText(WAIT);
          await expect(live).toHaveCount(1);
          const initialChip = await controlGeometry(chip);
          const initialLocal = await controlGeometry(local);
          if (large) {
            await expect(local).toBeVisible();
            const bottom = initialLocal.rect.bottom;
            const clip = initialLocal.measured[0].clip;
            if (bottom > clip.bottom) {
              const point = initialChip.point;
              await host.mouse.move(point.x, point.y);
              await host.mouse.wheel(0, Math.ceil(bottom - clip.bottom));
              await expect
                .poll(async () => (await controlGeometry(local)).fullyVisible)
                .toBe(true);
            }
            await expectUncovered(local);
            await expectUncovered(chip);
            const chipBox = await chip.boundingBox();
            const noteBox = await local.boundingBox();
            expect(chipBox!.y + chipBox!.height).toBeLessThanOrEqual(
              noteBox!.y,
            );
          } else {
            await expect(local).toBeHidden();
            await expectUncovered(dock);
            await expectUncovered(chip);
          }
          await info.attach("target-wait-geometry", {
            body: JSON.stringify(
              {
                before,
                initialChip,
                initialLocal,
                heldChip: await controlGeometry(chip),
                local: await controlGeometry(local),
                dock: await controlGeometry(dock),
              },
              null,
              2,
            ),
            contentType: "application/json",
          });
          await host.screenshot({ path: info.outputPath("held.png") });
          await expectSurfaceAxeClean(host, ".sys-room-view");
        } finally {
          release();
        }
        expect((await reply).ok()).toBe(true);
        await expect(chip).toBeEnabled();
        await expect(chip).toHaveAccessibleName(
          "Where this session goes: Starts the episode",
        );
        await expect(chip).not.toHaveAttribute("aria-describedby");
        await expect(local).toHaveCount(0);
        await expect(dock).toHaveCount(0);
        await expect(live).toHaveCount(0);
        const snap = await hostRecordSnapshot(host, projectPath);
        expect(snap).toMatchObject({ target: { kind: "start" } });
        await chip.press("Enter");
        await expect(
          host.getByRole("menuitemradio", { name: "At the end", exact: true }),
        ).toBeVisible();
        await host.keyboard.press("Escape");
        await expect(
          host.getByRole("menuitemradio", { name: "At the end", exact: true }),
        ).toHaveCount(0);
        await expect(chip).toBeFocused();
        expect(commands).toEqual([{ target: { kind: "start" } }]);
      });
    });
  });
}
