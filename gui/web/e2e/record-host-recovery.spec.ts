import {
  type BrowserContextOptions,
  expect,
  type Page,
  test,
} from "@playwright/test";
import { expectPageAxeClean } from "./axe";
import { CHROMIUM_FAKE_MEDIA_ARGS } from "./launchOptions";
import { LAPTOP, PHONE } from "./recordLiveTake";
import { createRecordRoom } from "./recordRoom";
import { phoneAt } from "./recordRoomPages";
import { withShareableProject } from "./shareableProject";
import { goToStage, openProject, stageTab } from "./stageNav";
import { withBrowserPages } from "./twoBrowserPages";

test.use({ launchOptions: { args: [...CHROMIUM_FAKE_MEDIA_ARGS] } });

const PERMISSIONS = ["clipboard-read", "clipboard-write"];

const clipboard = (page: Page) =>
  page.evaluate(() => navigator.clipboard.readText());

type RecoveryParticipant = {
  participant_id: string;
  display_name: string;
  role: "host" | "guest" | "producer";
  track_id: string | null;
  recovery_status: "incomplete" | "sending" | "received" | "needs_attention";
  missing_takes: number[];
  landed_takes: number[];
  land_failed_takes: number[];
  conflict_reason: "partial_already_placed" | "suggestion_closed" | null;
  recovery_link: {
    id: string;
    token: string;
    url: string;
    expires_at: string | null;
  } | null;
};

type RecoverySession = {
  session_id: string;
  number: number | null;
  planned_number: number;
  name: string | null;
  state: "open" | "ended";
  target_kind: "start" | "end" | "insert" | "replace" | null;
  takes: { take_index: number; recording_ms: number }[];
  participants: RecoveryParticipant[];
  landed: boolean;
  ended_at: string | null;
};

function makeParticipant(
  over: Partial<RecoveryParticipant> = {},
): RecoveryParticipant {
  return {
    participant_id: "p_ava",
    display_name: "Ava",
    role: "guest",
    track_id: null,
    recovery_status: "received",
    missing_takes: [],
    landed_takes: [0],
    land_failed_takes: [],
    conflict_reason: null,
    recovery_link: null,
    ...over,
  };
}

function makeSession(
  id: string,
  over: Partial<RecoverySession> = {},
): RecoverySession {
  return {
    session_id: id,
    number: 1,
    planned_number: 1,
    name: null,
    state: "ended",
    target_kind: "end",
    takes: [{ take_index: 0, recording_ms: 61_000 }],
    participants: [makeParticipant()],
    landed: true,
    ended_at: "2026-12-01T12:00:00Z",
    ...over,
  };
}

function tunnelBody(state: string) {
  return {
    state,
    reason: null,
    reason_kind: null,
    relay_host: "relay.example.test",
    public_base_url: "https://share.example.test",
    share_count: 1,
    retry_at: null,
  };
}

function recoverySuite(label: string, viewport: BrowserContextOptions) {
  const context = { ...viewport, permissions: PERMISSIONS };

  test(`${label}: incomplete session stays visible, Copy recovery link copies URL and instructions, Revoke works, and axe is clean`, async ({
    browser,
  }) => {
    await withShareableProject(async (projectPath) => {
      await withBrowserPages(browser, [context], async ([host]) => {
        const page = host!;
        let activeLink: RecoveryParticipant["recovery_link"] = null;
        let mintCalls = 0;
        let revokeCalls = 0;

        await page.route("**/api/tunnel/status", (route) =>
          route.fulfill({ json: tunnelBody("off") }),
        );
        await page.route("**/api/record/sessions?**", (route) =>
          route.fulfill({
            json: {
              sessions: [
                makeSession("sess-1", {
                  number: 1,
                  planned_number: 1,
                  participants: [
                    makeParticipant({
                      recovery_status: "incomplete",
                      missing_takes: [0],
                      landed_takes: [],
                      recovery_link: activeLink,
                    }),
                  ],
                }),
                makeSession("sess-2", {
                  number: 2,
                  planned_number: 2,
                  participants: [
                    makeParticipant({
                      participant_id: "p_ben",
                      display_name: "Ben",
                      recovery_status: "received",
                    }),
                  ],
                }),
              ],
            },
          }),
        );
        await page.route(
          "**/api/record/sessions/sess-1/recovery-link",
          (route) => {
            mintCalls += 1;
            activeLink = {
              id: "sh_rec_1",
              token: "recover-ava-tok",
              url: "https://share.example.test/rec/recover-ava-tok",
              expires_at: "2026-12-11T00:00:00Z",
            };
            return route.fulfill({ json: { recovery_link: activeLink } });
          },
        );
        await page.route(
          "**/api/record/sessions/sess-1/recovery-link/p_ava?**",
          (route) => {
            revokeCalls += 1;
            activeLink = null;
            return route.fulfill({
              json: {
                session_id: "sess-1",
                participant_id: "p_ava",
                revoked: ["recover-ava-tok"],
              },
            });
          },
        );

        await openProject(page, projectPath);
        await goToStage(page, "record");

        const session1 = page.getByRole("region", { name: /^Session 1/ });
        const session2 = page.getByRole("region", { name: /^Session 2/ });
        await expect(session1).toBeVisible();
        await expect(session2).toBeVisible();
        await expect(session1.getByText("Incomplete")).toBeVisible();
        await expect(session2.getByText("Received")).toBeVisible();
        await expect(
          session1.getByText(
            /Online sharing is off, so only people on this network/,
          ),
        ).toBeVisible();

        await expectPageAxeClean(page);

        await session1
          .getByRole("button", { name: "Copy recovery link for Ava" })
          .click();
        await expect.poll(() => mintCalls).toBe(1);
        await expect
          .poll(() => clipboard(page))
          .toContain("https://share.example.test/rec/recover-ava-tok");
        const copied = await clipboard(page);
        expect(copied).toContain("same browser");
        expect(copied).toContain("same device");
        expect(copied).toContain("keep the page open");

        const revokeBtn = session1.getByRole("button", {
          name: "Revoke link for Ava",
        });
        await expect(revokeBtn).toBeVisible();
        await revokeBtn.click();
        await expect.poll(() => revokeCalls).toBe(1);
        await expect(revokeBtn).toBeHidden();
      });
    });
  });

  test(`${label}: needs-attention Review disclosure supports Add alongside, confirmed Replace, and passes axe`, async ({
    browser,
  }) => {
    await withShareableProject(async (projectPath) => {
      await withBrowserPages(browser, [context], async ([host]) => {
        const page = host!;
        let resolved = false;
        const landBodies: Array<Record<string, unknown>> = [];

        await page.route("**/api/tunnel/status", (route) =>
          route.fulfill({ json: tunnelBody("online") }),
        );
        await page.route("**/api/record/sessions?**", (route) =>
          route.fulfill({
            json: {
              sessions: [
                makeSession("sess-1", {
                  number: 1,
                  planned_number: 1,
                  target_kind: "end",
                  participants: [
                    makeParticipant(
                      resolved
                        ? { recovery_status: "received", landed_takes: [0] }
                        : {
                            recovery_status: "needs_attention",
                            missing_takes: [0],
                            landed_takes: [],
                            land_failed_takes: [0],
                            conflict_reason: "partial_already_placed",
                          },
                    ),
                  ],
                }),
              ],
            },
          }),
        );
        await page.route(
          "**/api/record/sessions/sess-1/land",
          async (route) => {
            const body = route.request().postDataJSON() as Record<
              string,
              unknown
            >;
            landBodies.push(body);
            if (body.conflict_mode === "replace") {
              resolved = true;
            }
            await route.fulfill({
              json: { clips: [{ id: "c1" }], conflicts: [] },
            });
          },
        );

        await openProject(page, projectPath);
        await goToStage(page, "record");

        const session1 = page.getByRole("region", { name: /^Session 1/ });
        await expect(session1.getByText("Needs attention")).toBeVisible();
        await expect(
          session1.getByText(
            /Part of this recording is already on the timeline/,
          ),
        ).toBeVisible();

        await session1
          .getByRole("button", { name: "Review Ava's recording" })
          .click();
        await expect(
          session1.getByText(/original timeline position/i),
        ).toBeVisible();
        await expectPageAxeClean(page);

        await session1.getByRole("button", { name: "Add alongside" }).click();
        await expect.poll(() => landBodies.length).toBe(1);
        expect(landBodies[0]).toMatchObject({
          conflict_mode: "add",
          participant_id: "p_ava",
        });
        const toasts = page.getByRole("region", { name: "Status messages" });
        await expect(
          toasts.getByText("Added Ava's recording alongside the timeline."),
        ).toBeVisible();

        await session1.getByRole("button", { name: "Replace" }).click();
        await expect(
          session1.getByText(
            "Replace Ava's partial audio already on the timeline with the full recording?",
          ),
        ).toBeVisible();
        expect(landBodies).toHaveLength(1);
        await expectPageAxeClean(page);

        await session1.getByRole("button", { name: "Replace audio" }).click();
        await expect.poll(() => landBodies.length).toBe(2);
        expect(landBodies[1]).toMatchObject({
          conflict_mode: "replace",
          participant_id: "p_ava",
        });
        await expect(
          toasts.getByText("Replaced Ava's partial audio on the timeline."),
        ).toBeVisible();
        await expect(session1.getByText("Received")).toBeVisible();
      });
    });
  });
}

recoverySuite("desktop", LAPTOP);
recoverySuite("phone", PHONE);

test("sending to received toast and needs-attention badge appear outside the Record stage", async ({
  browser,
}) => {
  await withShareableProject(async (projectPath) => {
    await withBrowserPages(
      browser,
      [{ ...LAPTOP, permissions: PERMISSIONS }],
      async ([host]) => {
        const page = host!;
        let phase: "sending" | "received" | "attention" = "sending";
        let pollCount = 0;

        await page.route("**/api/record/sessions?**", (route) => {
          pollCount += 1;
          // After the initial baseline read, advance on the next poll.
          if (pollCount === 2 && phase === "sending") {
            phase = "received";
          }
          const participant =
            phase === "sending"
              ? makeParticipant({
                  recovery_status: "sending",
                  missing_takes: [0],
                  landed_takes: [],
                })
              : phase === "received"
                ? makeParticipant({
                    recovery_status: "received",
                    landed_takes: [0],
                  })
                : makeParticipant({
                    participant_id: "p_ben",
                    display_name: "Ben",
                    recovery_status: "needs_attention",
                    missing_takes: [0],
                    landed_takes: [],
                    land_failed_takes: [0],
                    conflict_reason: "suggestion_closed",
                  });
          return route.fulfill({
            json: {
              sessions: [
                makeSession("sess-1", {
                  participants: [
                    participant,
                    // Keep Ben sending during phase 1 & 2 so polling continues to phase 3.
                    ...(phase === "attention"
                      ? []
                      : [
                          makeParticipant({
                            participant_id: "p_ben",
                            display_name: "Ben",
                            recovery_status: "sending",
                            missing_takes: [0],
                            landed_takes: [],
                          }),
                        ]),
                  ],
                }),
              ],
            },
          });
        });

        await openProject(page, projectPath);
        await goToStage(page, "edit");

        const toasts = page.getByRole("region", { name: "Status messages" });
        await expect(
          toasts.getByText("Recording received from Ava."),
        ).toBeVisible({ timeout: 15_000 });

        phase = "attention";
        await expect(
          toasts.getByText(
            "Recording from Ben needs attention. Open Record to review it.",
          ),
        ).toBeVisible({ timeout: 15_000 });
        await expect(stageTab(page, "record")).toHaveAccessibleName(
          /Record.*failed|Record.*needs attention/i,
        );
      },
    );
  });
});

async function hitsItself(
  locator: ReturnType<Page["locator"]>,
): Promise<boolean> {
  return locator.evaluate((el) => {
    const r = el.getBoundingClientRect();
    if (r.width <= 0 || r.height <= 0) return false;
    const hit = document.elementFromPoint(
      r.left + r.width / 2,
      r.top + r.height / 2,
    );
    return hit !== null && (hit === el || el.contains(hit));
  });
}

async function openRoomWithEndedRecovery(
  page: Page,
  projectPath: string,
): Promise<void> {
  const room = await createRecordRoom(page, projectPath);
  await page.route("**/api/record/sessions?**", (route) =>
    route.fulfill({
      json: {
        sessions: [
          makeSession("sess-1", {
            number: 1,
            planned_number: 1,
            target_kind: "end",
            participants: [
              makeParticipant({
                recovery_status: "needs_attention",
                missing_takes: [0],
                landed_takes: [],
                land_failed_takes: [0],
                conflict_reason: "partial_already_placed",
              }),
            ],
          }),
          makeSession(room.session_id, {
            number: null,
            planned_number: 2,
            state: "open",
            takes: [],
            participants: [],
            landed: false,
            ended_at: null,
          }),
        ],
      },
    }),
  );
  await openProject(page, projectPath);
  await goToStage(page, "record");
  await expect(page.locator(".sys-room-view[data-embedded]")).toBeVisible();
  await expect(page.getByRole("region", { name: /^Session 1/ })).toBeAttached();
}

async function assertRoomFlushAndReachable(
  page: Page,
  options: { checkTileMinHeight?: boolean; checkEndRoom?: boolean } = {},
): Promise<void> {
  const hostEl = page.locator(".stage-host--record");
  const roomEl = page.locator(".sys-room-view[data-embedded]");
  const recordBtn = page.locator(".sys-record-btn");
  const recordWrap = page.locator(".sys-record");
  const tabBar = page.locator(".stage-frame-tabs");

  const [hostBox, roomBox, btnBox] = await Promise.all([
    hostEl.boundingBox(),
    roomEl.boundingBox(),
    recordBtn.boundingBox(),
  ]);
  expect(hostBox).not.toBeNull();
  expect(roomBox).not.toBeNull();
  expect(btnBox).not.toBeNull();
  // Room bottom must meet the host container bottom cleanly (zero overflow behind tab bar).
  const roomBottom = roomBox!.y + roomBox!.height;
  const hostBottom = hostBox!.y + hostBox!.height;
  expect(Math.abs(roomBottom - hostBottom)).toBeLessThanOrEqual(1);

  if (await tabBar.isVisible()) {
    const tabBox = await tabBar.boundingBox();
    expect(tabBox).not.toBeNull();
    const wrapBox = (await recordWrap.boundingBox()) ?? btnBox!;
    expect(wrapBox.y + wrapBox.height).toBeLessThanOrEqual(tabBox!.y + 1);
  }
  if (options.checkTileMinHeight) {
    const tileBox = await page.locator(".sys-room-tile").first().boundingBox();
    expect(tileBox).not.toBeNull();
    expect(tileBox!.height).toBeGreaterThanOrEqual(96);
  }
  expect(await hitsItself(recordBtn)).toBe(true);
  if (options.checkEndRoom) {
    expect(
      await hitsItself(page.getByRole("button", { name: "End room" })),
    ).toBe(true);
  }
}

async function stubBlockedMic(page: Page): Promise<void> {
  await page.addInitScript(() => {
    Object.defineProperty(navigator, "mediaDevices", {
      value: {
        enumerateDevices: async () => [],
        getUserMedia: () =>
          Promise.reject(
            new DOMException("Permission denied", "NotAllowedError"),
          ),
      },
      configurable: true,
    });
  });
}

test("phone landscape (667x375): open room keeps flush height and hit-testable controls with ended recovery card below", async ({
  browser,
}) => {
  await withShareableProject(async (projectPath) => {
    await withBrowserPages(
      browser,
      [{ ...phoneAt(667, 375), permissions: PERMISSIONS }],
      async ([host]) => {
        const page = host!;
        await openRoomWithEndedRecovery(page, projectPath);

        const hostEl = page.locator(".stage-host--record");
        const session1 = page.getByRole("region", { name: /^Session 1/ });

        // Review closed: room bottom flush with host, tile >= 96px, Record & End room hit-testable.
        await assertRoomFlushAndReachable(page, {
          checkTileMinHeight: true,
          checkEndRoom: true,
        });

        // Scroll down to Session 1 recovery card and open Review.
        await session1.scrollIntoViewIfNeeded();
        await expect(session1.getByText("Needs attention")).toBeVisible();
        await session1
          .getByRole("button", { name: "Review Ava's recording" })
          .click();
        await expect(
          session1.getByRole("button", { name: "Add alongside" }),
        ).toBeVisible();
        await expect(
          session1.getByRole("button", { name: "Replace" }),
        ).toBeVisible();

        // Scroll back to top: live room stays flush and hit-testable with Review open.
        await hostEl.evaluate((el) => {
          el.scrollTop = 0;
        });
        await assertRoomFlushAndReachable(page, {
          checkTileMinHeight: true,
          checkEndRoom: true,
        });
      },
    );
  });
});

test("phone portrait (390x844): open room stays flush above tabs and hit-testable with Review open on ended recovery card", async ({
  browser,
}) => {
  await withShareableProject(async (projectPath) => {
    await withBrowserPages(
      browser,
      [{ ...phoneAt(390, 844), permissions: PERMISSIONS }],
      async ([host]) => {
        const page = host!;
        await openRoomWithEndedRecovery(page, projectPath);

        const hostEl = page.locator(".stage-host--record");
        const session1 = page.getByRole("region", { name: /^Session 1/ });

        await assertRoomFlushAndReachable(page, { checkEndRoom: true });

        // Scroll to Session 1 and expand Review disclosure.
        await session1.scrollIntoViewIfNeeded();
        await session1
          .getByRole("button", { name: "Review Ava's recording" })
          .click();
        await expect(
          session1.getByRole("button", { name: "Add alongside" }),
        ).toBeVisible();
        await expect(
          session1.getByRole("button", { name: "Replace" }),
        ).toBeVisible();

        // Scroll back to top: room stays flush above .stage-frame-tabs and Record + End room are hit-testable.
        await hostEl.evaluate((el) => {
          el.scrollTop = 0;
        });
        await assertRoomFlushAndReachable(page, { checkEndRoom: true });
      },
    );
  });
});

for (const [label, dims] of [
  ["phone portrait (390x844)", [390, 844]] as const,
  ["phone landscape (667x375)", [667, 375]] as const,
]) {
  test(`${label}: visible record notice strip + open room + ended recovery card never pushes Record behind tabs`, async ({
    browser,
  }) => {
    await withShareableProject(async (projectPath) => {
      await withBrowserPages(
        browser,
        [{ ...phoneAt(dims[0], dims[1]), permissions: PERMISSIONS }],
        async ([host]) => {
          const page = host!;
          await stubBlockedMic(page);
          await openRoomWithEndedRecovery(page, projectPath);

          const notices = page.locator(".stage-host-record-notices");
          await expect(
            notices.locator(".stage-host-note").first(),
          ).toBeVisible();
          const noticeBox = await notices.boundingBox();
          expect(noticeBox).not.toBeNull();
          expect(noticeBox!.height).toBeGreaterThan(20);

          await assertRoomFlushAndReachable(page, { checkEndRoom: true });

          const session1 = page.getByRole("region", { name: /^Session 1/ });
          await session1.scrollIntoViewIfNeeded();
          await expect(session1.getByText("Needs attention")).toBeVisible();
        },
      );
    });
  });
}

for (const [label, dims] of [
  ["phone portrait (390x844)", [390, 844]] as const,
  ["compact portrait (360x640)", [360, 640]] as const,
]) {
  test(`${label}: fixed Comments sheet suspends on scroll so Copy recovery link is clickable and restores below End room on scroll-back`, async ({
    browser,
  }) => {
    await withShareableProject(async (projectPath) => {
      await withBrowserPages(
        browser,
        [{ ...phoneAt(dims[0], dims[1]), permissions: PERMISSIONS }],
        async ([host]) => {
          const page = host!;
          const room = await createRecordRoom(page, projectPath);
          let activeLink: RecoveryParticipant["recovery_link"] = null;
          let mintCalls = 0;

          await page.route("**/api/tunnel/status", (route) =>
            route.fulfill({ json: tunnelBody("online") }),
          );
          await page.route("**/api/record/sessions?**", (route) =>
            route.fulfill({
              json: {
                sessions: [
                  makeSession("sess-1", {
                    number: 1,
                    planned_number: 1,
                    target_kind: "end",
                    participants: [
                      makeParticipant({
                        recovery_status: "incomplete",
                        missing_takes: [0],
                        landed_takes: [],
                        recovery_link: activeLink,
                      }),
                    ],
                  }),
                  makeSession(room.session_id, {
                    number: null,
                    planned_number: 2,
                    state: "open",
                    takes: [],
                    participants: [],
                    landed: false,
                    ended_at: null,
                  }),
                ],
              },
            }),
          );
          await page.route(
            "**/api/record/sessions/sess-1/recovery-link",
            (route) => {
              mintCalls += 1;
              activeLink = {
                id: "sh_rec_scroll",
                token: "recover-scroll-tok",
                url: "https://share.example.test/rec/recover-scroll-tok",
                expires_at: "2026-12-11T00:00:00Z",
              };
              return route.fulfill({ json: { recovery_link: activeLink } });
            },
          );

          await openProject(page, projectPath);
          await goToStage(page, "record");

          const hostEl = page.locator(".stage-host--record");
          const sheet = page.locator(".bottom-sheet.sys-room-comments");
          const endRoomBtn = page.getByRole("button", { name: "End room" });
          const session1 = page.getByRole("region", { name: /^Session 1/ });
          const copyBtn = session1.getByRole("button", {
            name: "Copy recovery link for Ava",
          });

          // At scrollTop = 0, Comments sheet is open and both Record and End room are hit-testable.
          await expect(sheet).toBeVisible();
          await assertRoomFlushAndReachable(page, { checkEndRoom: true });

          // Scroll host container to maxScroll: fixed sheet suspends and Copy recovery link is hit-testable.
          await hostEl.evaluate((el) => {
            el.scrollTop = el.scrollHeight;
          });
          await expect(sheet).toBeHidden();
          await expect(copyBtn).toBeVisible();
          expect(await hitsItself(copyBtn)).toBe(true);

          // Clicking Copy triggers a mint + session refresh re-render while scrolled down.
          await copyBtn.click();
          await expect.poll(() => mintCalls).toBe(1);
          await expect(
            session1.getByRole("button", { name: "Revoke link for Ava" }),
          ).toBeVisible();

          // Scroll back to 0: sheet restores below End room, and Record + End room stay hit-testable.
          await hostEl.evaluate((el) => {
            el.scrollTop = 0;
          });
          await expect(sheet).toBeVisible();
          await assertRoomFlushAndReachable(page, { checkEndRoom: true });
          const [endBox, sheetBox] = await Promise.all([
            endRoomBtn.boundingBox(),
            sheet.boundingBox(),
          ]);
          expect(endBox).not.toBeNull();
          expect(sheetBox).not.toBeNull();
          expect(sheetBox!.y).toBeGreaterThanOrEqual(
            endBox!.y + endBox!.height - 1,
          );
        },
      );
    });
  });
}
