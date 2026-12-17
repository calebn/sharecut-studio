import {
  type Browser,
  type BrowserContext,
  type BrowserContextOptions,
  expect,
  type Locator,
  type Page,
  test,
  type WebSocketRoute,
} from "@playwright/test";
import { CHROMIUM_FAKE_MEDIA_ARGS } from "./launchOptions";
import {
  clickHostTransport,
  createRecordRoom,
  fillDisplayNameField,
  hostRecordSnapshot,
  joinAsProducer,
  joinNameField,
  markSharecutE2e,
  openHostRecordRoom,
  openRecordLink,
  roomPill,
  roomTile,
  stopHostTake,
} from "./recordRoom";
import { inRoom, phoneAt } from "./recordRoomPages";
import { withShareableProject } from "./shareableProject";
import { goToStage, openProject } from "./stageNav";
import { withAppearance } from "./theme";
import { withBrowserPages } from "./twoBrowserPages";

test.use({ launchOptions: { args: [...CHROMIUM_FAKE_MEDIA_ARGS] } });

const TOUCH_MIN = 44;
const STILL_WAITING = "Still waiting. Check your browser's permission prompt.";
const SLOW_NOTE_TIMEOUT_MS = 20_000;
const ROOM_TIMEOUT_MS = 30_000;

const LAPTOP: BrowserContextOptions = {
  viewport: { width: 1280, height: 800 },
};
const PHONE: BrowserContextOptions = {
  viewport: { width: 360, height: 740 },
  hasTouch: true,
  isMobile: true,
};

type MicProbe = {
  __gumCalls: number;
  __holdMic: boolean;
  __answerMic: (call: number) => Promise<void>;
  __denyMic: (call: number) => void;
  __streams: MediaStream[];
};

async function installMicProbe(page: Page, hold = false): Promise<void> {
  await page.addInitScript((holdFirst) => {
    const probe = window as unknown as MicProbe;
    probe.__gumCalls = 0;
    probe.__holdMic = holdFirst;
    probe.__streams = [];
    const waiting: Array<{
      constraints: MediaStreamConstraints | undefined;
      resolve: (stream: MediaStream) => void;
      reject: (error: unknown) => void;
    }> = [];
    const devices = navigator.mediaDevices;
    const original = devices.getUserMedia.bind(devices);
    devices.getUserMedia = (constraints) => {
      probe.__gumCalls += 1;
      if (!probe.__holdMic) {
        return original(constraints).then((stream) => {
          probe.__streams.push(stream);
          return stream;
        });
      }
      return new Promise<MediaStream>((resolve, reject) => {
        waiting[probe.__gumCalls - 1] = { constraints, resolve, reject };
      });
    };
    probe.__answerMic = async (call) => {
      const pending = waiting[call - 1];
      const stream = await original(pending?.constraints);
      probe.__streams.push(stream);
      pending?.resolve(stream);
    };
    probe.__denyMic = (call) => {
      waiting[call - 1]?.reject(
        new DOMException("Permission denied", "NotAllowedError"),
      );
    };
  }, hold);
}

const gumCalls = (page: Page) =>
  page.evaluate(() => (window as unknown as MicProbe).__gumCalls);

const liveStreams = (page: Page) =>
  page.evaluate(
    () =>
      (window as unknown as MicProbe).__streams.filter((stream) =>
        stream.getTracks().some((track) => track.readyState === "live"),
      ).length,
  );

const answerMic = (page: Page, call: number) =>
  page.evaluate((n) => (window as unknown as MicProbe).__answerMic(n), call);

type SocketGate = {
  open: boolean;
  connections: number;
  dropLive: () => void;
};

async function gateRoomSocket(context: BrowserContext): Promise<SocketGate> {
  const live: WebSocketRoute[] = [];
  const gate: SocketGate = {
    open: false,
    connections: 0,
    dropLive: () => {
      for (const socket of live.splice(0)) void socket.close();
    },
  };
  await context.routeWebSocket(/\/api\/rec\/[^/]+\/ws/, (socket) => {
    if (!gate.open) {
      void socket.close({ code: 1011 });
      return;
    }
    gate.connections += 1;
    live.push(socket);
    const server = socket.connectToServer();
    socket.onMessage((message) => server.send(message));
    server.onMessage((message) => socket.send(message));
    socket.onClose(() => void server.close());
    server.onClose(() => void socket.close());
  });
  return gate;
}

async function withRoom(
  browser: Browser,
  guestOptions: BrowserContextOptions,
  run: (room: {
    host: Page;
    guest: Page;
    guestContext: BrowserContext;
    token: string;
    projectPath: string;
  }) => Promise<void>,
): Promise<void> {
  await withShareableProject(async (projectPath) => {
    await withBrowserPages(
      browser,
      [{}, guestOptions],
      async ([host, guest]) => {
        await markSharecutE2e(host);
        await host.goto(`/?project=${encodeURIComponent(projectPath)}&e2e=1`);
        await expect(host.getByRole("heading", { level: 1 })).toBeVisible();
        const room = await createRecordRoom(host, projectPath);
        await goToStage(host, "record");
        await markSharecutE2e(guest);
        await run({
          host,
          guest,
          guestContext: guest.context(),
          token: room.guest.token,
          projectPath,
        });
      },
    );
  });
}

async function guestConsent(
  host: Page,
  projectPath: string,
  name: string,
): Promise<boolean | null | undefined> {
  const { participants } = await hostRecordSnapshot(host, projectPath);
  return participants.find((p) => p.display_name === name)?.consented;
}

const micRow = (page: Page): Locator => page.locator('[data-step="mic"]');
const retryButton = (page: Page): Locator =>
  page.getByRole("button", { name: "Retry microphone" });
const joinSheetHeading = (page: Page): Locator =>
  page.getByRole("heading", { name: /Join the room| (is|are) here$/ });

async function declineBeforeConnect(guest: Page, token: string): Promise<void> {
  await openRecordLink(guest, token);
  const dialog = guest.getByRole("dialog");
  await expect(dialog).toBeVisible();
  await guest.getByRole("button", { name: "Allow microphone" }).click();
  await expect(guest.locator(".sys-join-meter")).toBeAttached();
  await dialog.getByRole("button", { name: "Not now" }).click();
  await expect(dialog).toHaveCount(0);
}

test.describe("Not now before the room connects", () => {
  test("closes the sheet at once and reaches the host once the room answers", async ({
    browser,
  }) => {
    await withRoom(
      browser,
      LAPTOP,
      async ({ host, guest, token, projectPath }) => {
        const gate = await gateRoomSocket(guest.context());
        await installMicProbe(guest);
        await declineBeforeConnect(guest, token);
        await expect(
          guest.getByText("You're not being recorded."),
        ).toBeVisible();
        await expect(
          guest.getByRole("button", { name: "Join recording" }),
        ).toBeEnabled();
        await expect.poll(() => liveStreams(guest)).toBe(0);
        expect(gate.connections).toBe(0);
        gate.open = true;
        await expect
          .poll(() => guestConsent(host, projectPath, "Guest"), {
            timeout: ROOM_TIMEOUT_MS,
          })
          .toBe(false);
        await expect(roomTile(host, "Guest")).toHaveCount(0);
        await expect(
          guest.getByText("You're not being recorded."),
        ).toBeVisible();
      },
    );
  });

  test("a lobby reconnect keeps the decline and tells the room again", async ({
    browser,
  }) => {
    await withRoom(
      browser,
      LAPTOP,
      async ({ host, guest, token, projectPath }) => {
        const gate = await gateRoomSocket(guest.context());
        await installMicProbe(guest);
        await declineBeforeConnect(guest, token);
        gate.open = true;
        await expect
          .poll(() => guestConsent(host, projectPath, "Guest"), {
            timeout: ROOM_TIMEOUT_MS,
          })
          .toBe(false);
        const before = gate.connections;
        gate.dropLive();
        await expect
          .poll(() => gate.connections, { timeout: ROOM_TIMEOUT_MS })
          .toBeGreaterThan(before);
        await expect
          .poll(() => guestConsent(host, projectPath, "Guest"), {
            timeout: ROOM_TIMEOUT_MS,
          })
          .toBe(false);
        await expect(
          guest.getByText("You're not being recorded."),
        ).toBeVisible();
        await expect(joinSheetHeading(guest)).toHaveCount(0);
      },
    );
  });

  test("Join recording after the decline changes the guest's mind", async ({
    browser,
  }) => {
    await withRoom(
      browser,
      LAPTOP,
      async ({ host, guest, token, projectPath }) => {
        const gate = await gateRoomSocket(guest.context());
        await installMicProbe(guest);
        await declineBeforeConnect(guest, token);
        gate.open = true;
        await expect
          .poll(() => guestConsent(host, projectPath, "Guest"), {
            timeout: ROOM_TIMEOUT_MS,
          })
          .toBe(false);
        await guest.getByRole("button", { name: "Join recording" }).click();
        await expect(guest.getByRole("dialog")).toBeVisible();
        await fillDisplayNameField(guest, "Ava");
        await expect(guest.locator(".sys-join-meter")).toBeAttached();
        const headphones = guest.getByRole("button", {
          name: "I'm wearing headphones",
        });
        await headphones.click();
        await expect(headphones).toHaveAttribute("aria-pressed", "true");
        await guest.getByRole("button", { name: "Join and record" }).click();
        await expect(roomPill(guest)).toHaveText(/^Waiting for .+ to start$/);
        await expect
          .poll(() => guestConsent(host, projectPath, "Ava"), {
            timeout: ROOM_TIMEOUT_MS,
          })
          .toBe(true);
      },
    );
  });
});

async function hungPromptNote(
  guest: Page,
  token: string,
  minHeight: number,
): Promise<void> {
  await openRecordLink(guest, token);
  await fillDisplayNameField(guest, "Ava");
  await guest.getByRole("button", { name: "Allow microphone" }).click();
  await expect(micRow(guest)).toContainText("Waiting for your browser");
  await expect(micRow(guest)).toContainText(STILL_WAITING, {
    timeout: SLOW_NOTE_TIMEOUT_MS,
  });
  const retry = retryButton(guest);
  await expect(retry).toBeInViewport({ ratio: 1 });
  const box = await retry.boundingBox();
  expect(box?.height ?? 0).toBeGreaterThanOrEqual(minHeight);
  expect(await gumCalls(guest)).toBe(1);
}

for (const [label, options, minHeight] of [
  ["laptop", LAPTOP, 24],
  ["phone", PHONE, TOUCH_MIN],
] as const) {
  test.describe(`a microphone prompt that never answers on a ${label}`, () => {
    test("says so after 10 seconds, Retry asks again, and a late first answer is dropped", async ({
      browser,
    }) => {
      await withRoom(browser, options, async ({ guest, token }) => {
        const errors: string[] = [];
        guest.on("pageerror", (error) => errors.push(error.message));
        guest.on("console", (message) => {
          if (message.type() === "error") errors.push(message.text());
        });
        await installMicProbe(guest, true);
        await hungPromptNote(guest, token, minHeight);
        await retryButton(guest).click();
        await expect.poll(() => gumCalls(guest)).toBe(2);
        await expect(micRow(guest)).not.toContainText(STILL_WAITING);
        await answerMic(guest, 2);
        await expect(
          guest.locator('[data-step="mic"] .sys-status[data-state="done"]'),
        ).toBeVisible();
        const headphones = guest.getByRole("button", {
          name: "I'm wearing headphones",
        });
        await headphones.click();
        const join = guest.getByRole("button", { name: "Join and record" });
        await expect(join).toBeEnabled();
        await answerMic(guest, 1);
        await expect.poll(() => liveStreams(guest)).toBe(1);
        await expect(join).toBeEnabled();
        await expect(micRow(guest)).not.toContainText(STILL_WAITING);
        expect(errors).toEqual([]);
      });
    });
  });
}

test.describe("a microphone prompt answered late or refused", () => {
  test("a late answer without Retry clears the note and finishes the row", async ({
    browser,
  }) => {
    await withRoom(browser, LAPTOP, async ({ guest, token }) => {
      await installMicProbe(guest, true);
      await hungPromptNote(guest, token, 24);
      await answerMic(guest, 1);
      await expect(retryButton(guest)).toHaveCount(0);
      await expect(
        guest.locator('[data-step="mic"] .sys-status[data-state="done"]'),
      ).toBeVisible();
      await expect(micRow(guest)).not.toContainText(STILL_WAITING);
    });
  });

  test("a refused prompt shows the blocked row and never the waiting note", async ({
    browser,
  }) => {
    await withRoom(browser, LAPTOP, async ({ guest, token }) => {
      await installMicProbe(guest, true);
      await openRecordLink(guest, token);
      await fillDisplayNameField(guest, "Ava");
      await guest.getByRole("button", { name: "Allow microphone" }).click();
      await expect(micRow(guest)).toContainText("Waiting for your browser");
      await guest.evaluate(() => (window as unknown as MicProbe).__denyMic(1));
      await expect(
        guest.getByRole("button", { name: "How to allow the microphone" }),
      ).toBeVisible();
      await expect(micRow(guest)).toContainText("Microphone blocked");
      await expect(guest.getByText(STILL_WAITING)).toHaveCount(0);
    });
  });
});

const UNKNOWN_INVITE = "unused-synthetic-record-invite";

for (const [name, options] of [
  ["phone", PHONE],
  ["laptop", LAPTOP],
] as const) {
  test.describe(`invalid Record invite on ${name}`, () => {
    for (const colorScheme of ["light", "dark"] as const) {
      test.describe(colorScheme, () => {
        test.use({ ...options, colorScheme });

        test("shows recovery guidance after the room bootstrap returns not found", async ({
          page,
        }, info) => {
          const bootstrap = page.waitForResponse(
            (response) =>
              new URL(response.url()).pathname ===
              `/api/rec/${UNKNOWN_INVITE}/bootstrap`,
          );
          const shell = await page.goto(`/rec/${UNKNOWN_INVITE}`);
          expect(shell?.status()).toBe(200);
          expect(shell?.headers()["content-type"]).toContain("text/html");
          expect((await bootstrap).status()).toBe(404);

          await expect(
            page.getByRole("heading", {
              level: 1,
              name: "This link doesn't open a room",
            }),
          ).toBeVisible();
          await expect(
            page.getByText("Ask the person who invited you for a new link."),
          ).toBeVisible();
          await expect(
            page.getByRole("button", { name: "Try again", exact: true }),
          ).toHaveCount(0);
          await page.screenshot({ path: info.outputPath("invalid-cover.png") });
        });
      });
    }
  });
}

for (const [name, options] of [
  ["phone", { ...PHONE, colorScheme: "light" }],
  ["laptop", { ...LAPTOP, colorScheme: "dark" }],
] as const) {
  test(`a producer can retry after a full room frees a slot on ${name}`, async ({
    browser,
  }, info) => {
    await withShareableProject(async (projectPath) => {
      await withBrowserPages(
        browser,
        [LAPTOP, LAPTOP, LAPTOP, options],
        async ([host, first, second, waiting]) => {
          await markSharecutE2e(host!);
          await openProject(host!, projectPath, { query: "&e2e=1" });
          const room = await createRecordRoom(host!, projectPath);
          await goToStage(host!, "record");

          await joinAsProducer(first!, room.producer.token, "Ari");
          await joinAsProducer(second!, room.producer.token, "Bea");
          await openRecordLink(waiting!, room.producer.token);
          await fillDisplayNameField(waiting!, "Cam");
          const join = waiting!.getByRole("button", { name: "Join to listen" });
          await join.click();

          const full = waiting!.getByRole("heading", {
            level: 1,
            name: "The room is full",
          });
          await expect(full).toBeVisible();
          await expect(
            waiting!.getByText(/make space or send you a new link/),
          ).toBeVisible();
          await waiting!.screenshot({
            path: info.outputPath("full-cover.png"),
          });

          const listening = host!.getByRole("list", { name: "Listening" });
          await expect(listening.getByText("Ari, listening")).toHaveCount(1);
          await first!.context().close();
          await expect
            .poll(async () => {
              const state = await hostRecordSnapshot(host!, projectPath);
              return state.participants.find(
                (person) => person.display_name === "Ari",
              )?.connected;
            })
            .toBe(false);
          await expect(
            host!.locator(".stage-host-record-notices .sr-only", {
              hasText: "Ari left",
            }),
          ).toHaveCount(1);
          await expect(listening.getByText("Bea, listening")).toHaveCount(1);
          await expect(listening.getByText("Ari, listening")).toHaveCount(0);
          await waiting!
            .getByRole("button", { name: "Try again", exact: true })
            .click();
          await expect(full).toBeHidden();
          await expect(join).toBeVisible();
          await fillDisplayNameField(waiting!, "Cam");
          await join.click();
          await expect(roomPill(waiting!)).toHaveText(
            /^Waiting for .+ to start$/,
          );
          await expect
            .poll(async () => {
              const state = await hostRecordSnapshot(host!, projectPath);
              return state.participants.find(
                (person) => person.display_name === "Cam",
              )?.connected;
            })
            .toBe(true);
        },
      );
    });
  });
}

for (const { cell, theme, reducedMotion } of withAppearance([
  { name: "phone", peer: PHONE },
  { name: "laptop", peer: LAPTOP },
])) {
  test(`a declined guest can rejoin only after the live take stops on ${cell.name}`, async ({
    browser,
  }, info) => {
    await withRoom(
      browser,
      {
        ...cell.peer,
        colorScheme: theme,
        reducedMotion: reducedMotion ? "reduce" : "no-preference",
      },
      async ({ host, guest, token, projectPath }) => {
        await installMicProbe(guest);
        await declineBeforeConnect(guest, token);
        await expect
          .poll(() => guestConsent(host, projectPath, "Guest"))
          .toBe(false);
        const rejoin = guest.getByRole("button", {
          name: "Join recording",
          exact: true,
        });
        const holdReason = guest.getByText("You can join after this take.");
        await expect(rejoin).toBeEnabled();

        const record = await openHostRecordRoom(host);
        await clickHostTransport(
          host,
          record.getByRole("button", { name: "Record", exact: true }),
          projectPath,
          "Start",
          "recording",
        );
        await expect(roomPill(guest)).toHaveText(/^\d+:\d{2} · Take \d+$/);
        await expect(rejoin).toBeDisabled();
        await expect(holdReason).toBeVisible();
        await expect.poll(() => liveStreams(guest)).toBe(0);
        await guest.screenshot({
          path: info.outputPath("declined-during-take.png"),
        });

        await clickHostTransport(
          host,
          record.getByRole("button", { name: "Pause take", exact: true }),
          projectPath,
          "Pause",
          "paused",
        );
        await expect(roomPill(guest)).toHaveText(/^Paused · \d+:\d{2}$/);
        await expect(rejoin).toBeDisabled();
        await expect(holdReason).toBeVisible();

        await clickHostTransport(
          host,
          record.getByRole("button", { name: "Resume recording", exact: true }),
          projectPath,
          "Resume",
          "recording",
        );
        await stopHostTake(host, record, projectPath);
        await expect(rejoin).toBeEnabled();
        await expect(holdReason).toHaveCount(0);
      },
    );
  });
}

for (const role of ["guest", "producer"] as const) {
  for (const [kind, options] of [
    ["laptop", LAPTOP],
    ["phone", phoneAt(390, 844)],
  ] as const) {
    test(`${role} ${kind} still Join scrim preserves name focus and selection`, async ({
      browser,
    }) => {
      await inRoom(browser, { guest: options }, async ({ guest, room }) => {
        await openRecordLink(guest, room[role].token);
        const field = joinNameField(guest);
        const dialog = guest.getByRole("dialog").filter({ has: field });
        const scrim = guest.locator(".command-palette-scrim--still");
        await expect(dialog).toBeVisible();
        await expect(scrim).toBeVisible();
        if (kind === "phone") await field.tap();
        else await field.click();
        await guest.keyboard.press("ControlOrMeta+A");
        await guest.keyboard.type("Ava Stone");
        await expect(field).toHaveValue("Ava Stone");
        await guest.keyboard.press("End");
        for (let letter = 0; letter < 5; letter += 1) {
          await guest.keyboard.press("Shift+ArrowLeft");
        }
        const inputState = () =>
          field.evaluate((node) => {
            if (!(node instanceof HTMLInputElement))
              throw new Error("Expected name input");
            return {
              value: node.value,
              focused: document.activeElement === node,
              start: node.selectionStart,
              end: node.selectionEnd,
            };
          });
        const selected = {
          value: "Ava Stone",
          focused: true,
          start: 4,
          end: 9,
        };
        expect(await inputState()).toEqual(selected);
        const point = await scrim.evaluate((node) => {
          const r = node.getBoundingClientRect();
          for (const y of [r.top + 24, r.top + 48, r.bottom - 24]) {
            for (const x of [
              (r.left + r.right) / 2,
              r.left + 24,
              r.right - 24,
            ]) {
              if (
                x >= 0 &&
                y >= 0 &&
                x < innerWidth &&
                y < innerHeight &&
                document.elementFromPoint(x, y) === node
              )
                return { x, y };
            }
          }
          return null;
        });
        if (!point) throw new Error("No reachable visible still scrim");
        if (kind === "phone") await guest.touchscreen.tap(point.x, point.y);
        else await guest.mouse.click(point.x, point.y);
        await expect(dialog).toBeVisible();
        const afterPress = await inputState();
        await guest.keyboard.type("Reed");
        const afterTyping = await inputState();
        expect({ afterPress, afterTyping }).toEqual({
          afterPress: selected,
          afterTyping: { value: "Ava Reed", focused: true, start: 8, end: 8 },
        });
        await expect(dialog).toBeVisible();
        if (kind === "phone") {
          await dialog
            .getByRole("button", { name: "Not now", exact: true })
            .tap();
        } else if (role === "guest") {
          await guest.keyboard.press("Escape");
        } else {
          await dialog
            .getByRole("button", { name: "Close", exact: true })
            .click();
        }
        await expect(dialog).toBeHidden();
      });
    });
  }
}

test("host sees inline notice when a guest declines or leaves before a take, clearing on rejoin and Dismiss", async ({
  browser,
}) => {
  await withRoom(
    browser,
    LAPTOP,
    async ({ host, guest, token, projectPath }) => {
      await installMicProbe(guest);
      await openRecordLink(guest, token);
      const dialog = guest.getByRole("dialog");
      await expect(dialog).toBeVisible();
      await fillDisplayNameField(guest, "Jon");
      await guest.getByRole("button", { name: "Allow microphone" }).click();
      await expect(guest.locator(".sys-join-meter")).toBeAttached();
      await dialog.getByRole("button", { name: "Not now" }).click();
      await expect(dialog).toHaveCount(0);

      await expect
        .poll(() => guestConsent(host, projectPath, "Jon"), {
          timeout: ROOM_TIMEOUT_MS,
        })
        .toBe(false);

      const strip = host.locator(".stage-host-record-notices");
      await expect(strip.getByText("Jon declined")).toBeVisible();
      await expect(roomTile(host, "Jon")).toHaveCount(0);
      await expect(host.getByRole("alert")).toHaveCount(0);

      // Rejoin clears "Jon declined" automatically and restores Jon's tile.
      await guest.getByRole("button", { name: "Join recording" }).click();
      const rejoinDialog = guest.getByRole("dialog");
      await expect(rejoinDialog).toBeVisible();
      const headphones = rejoinDialog.getByRole("button", {
        name: /headphones/i,
      });
      if ((await headphones.getAttribute("aria-pressed")) !== "true") {
        await headphones.click();
      }
      await rejoinDialog
        .getByRole("button", { name: "Join and record" })
        .click();
      await expect(roomTile(host, "Jon")).toBeVisible({
        timeout: ROOM_TIMEOUT_MS,
      });
      await expect(strip.getByText("Jon declined")).toHaveCount(0);

      // Leaving before a take frees the Invite slot and shows "Jon left", cleared by Dismiss.
      await guest.getByRole("button", { name: "Leave" }).click();
      await expect(roomTile(host, "Jon")).toHaveCount(0, {
        timeout: ROOM_TIMEOUT_MS,
      });
      await expect(strip.getByText("Jon left")).toBeVisible();
      await strip.getByRole("button", { name: "Dismiss Jon left" }).click();
      await expect(strip.getByText("Jon left")).toHaveCount(0);
    },
  );
});
