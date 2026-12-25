import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import {
  afterAll,
  afterEach,
  beforeAll,
  describe,
  expect,
  it,
  vi,
} from "vitest";
import { expectNoA11yViolations } from "../test/a11y";
import { FakeLocks } from "../test/inbox/fakeLocks";
import { seedKeeper, seedRoomTone } from "../test/inbox/keeperRig";
import {
  cloneIntoThisRealm,
  hostAway,
  openOnRig,
  recoveryBootstrap,
} from "../test/inbox/recoveryPage";
import { createRig, fragmentOf, LINK, type Rig } from "../test/inbox/rig";
import {
  envelope,
  hexBytes,
  openAndAccept,
  swapped,
  tabs,
  unprovenSaved,
} from "../test/inbox/scenarios";
import type { InboxDeps } from "./inbox/inbox";
import { COPY_SAVED, COPY_WAITING_PICKUP } from "./inbox/receipt";
import { toHex } from "./inbox/wire";
import { type ByteSink, keeperMetaPath } from "./keeper/store";
import { RecordRecoveryView } from "./RecordRecoveryView";
import type { RecordRecoveryBootstrap } from "./recordBootstrap";
import {
  memoryUploadTransport,
  type RecordUploadPutArgs,
  type RecordUploadTransport,
} from "./upload/transport";
import type { OpenInbox } from "./useGuestInbox";

const CLOSE = /You can close this tab/;
const SEND = { name: "Send to temporary storage" };
const HOUR = 3_600_000;
/** The seeded files are far shorter than the take, so the page says so. */
const SHORT_SAVED = "Everything the host received is saved to the project";

const rigs: Rig[] = [];

function rig(): Rig {
  const made = createRig();
  rigs.push(made);
  return made;
}

let restore = () => {};
beforeAll(() => {
  restore = cloneIntoThisRealm();
});
afterAll(() => restore());

afterEach(() => {
  vi.restoreAllMocks();
  for (const made of rigs.splice(0)) made.stopAll();
  window.history.replaceState(null, "", window.location.pathname);
});

async function run(r: Rig, ms = 0): Promise<void> {
  await act(() => r.run(ms));
}

/** A direct route that is away until the test says otherwise. */
function switchable(row: { landed?: boolean } = {}) {
  const real = memoryUploadTransport();
  const transport = {
    online: false,
    status: async () => {
      if (!transport.online) return hostAway.status();
      const { segments } = await real.status();
      const participant_id = recoveryBootstrap.participant_id;
      return {
        segments: segments.map((sent) => ({
          ...sent,
          ...row,
          participant_id,
        })),
      };
    },
    put: (args: RecordUploadPutArgs) => real.put(args),
  };
  return transport;
}

function mount(
  r: Rig,
  overrides: Partial<InboxDeps> = {},
  page: {
    hash?: string;
    openInbox?: OpenInbox;
    transport?: RecordUploadTransport;
    bootstrap?: RecordRecoveryBootstrap;
  } = {},
) {
  window.location.hash = page.hash ?? `ib=${fragmentOf(LINK)}`;
  const options = {
    sinkFactory: async () => r.sink,
    transport: page.transport ?? hostAway,
    offlinePollMs: 600_000,
  };
  return render(
    <RecordRecoveryView
      bootstrap={page.bootstrap ?? recoveryBootstrap}
      token="recover-tok"
      uploadOptions={options}
      inboxBroker={r.broker}
      openInbox={page.openInbox ?? openOnRig(r, overrides)}
    />,
  );
}

/** The page's own lock manager, over the locks the rig's clients share. */
function stubLocks(locks: FakeLocks): void {
  vi.spyOn(window, "navigator", "get").mockReturnValue(
    Object.create(window.navigator, {
      locks: {
        value: {
          request: (
            name: string,
            options: { signal: AbortSignal },
            run: () => Promise<void>,
          ) => locks.request(name, options, run),
          query: async () => ({
            held: (await locks.held()).map((held) => ({ name: held })),
          }),
        },
      },
      onLine: { value: true },
      userAgent: { value: "test" },
    }),
  );
}

/** An earlier visit: everything on the device is staged, then the tab closes. */
async function stageThenStop(r: Rig, locks: FakeLocks | null): Promise<void> {
  const earlier = r.client(locks ? tabs(r, locks) : {});
  await openAndAccept(earlier);
  await earlier.start();
  await r.run(HOUR);
  earlier.stop();
}

async function accept(r: Rig): Promise<void> {
  await userEvent.click(await screen.findByRole("button", SEND));
  await run(r);
}

const body = () => document.querySelector(".sys-cover-text")?.textContent;
const status = () =>
  document.querySelector(".sys-recovery-status")?.textContent;

describe("RecordRecoveryView with the guest inbox", () => {
  it("sends nothing until the guest accepts, then stages and is picked up", async () => {
    const r = rig();
    const { fileSha256 } = await seedKeeper(r.sink);
    const { container } = mount(r);
    await screen.findByRole("button", SEND);
    await run(r, 24 * HOUR);
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    await run(r);
    act(() => r.wake());
    await run(r);
    expect(r.broker.log.filter(({ method }) => method !== "keys")).toEqual([]);
    expect(screen.getByRole("button", SEND)).toHaveAccessibleDescription(
      /temporary storage/,
    );
    expect(body()).not.toMatch(CLOSE);
    await expectNoA11yViolations(container);

    await accept(r);
    await waitFor(() => expect(status()).toBe(COPY_WAITING_PICKUP));
    expect(body()).toMatch(CLOSE);
    expect(screen.queryByText(COPY_SAVED)).toBeNull();
    expect(
      screen.getByRole("heading", { name: "Recordings on this link" }),
    ).toHaveFocus();
    await expectNoA11yViolations(container);

    const forged = unprovenSaved(r);
    await run(r, HOUR);
    expect(screen.queryByText(COPY_SAVED)).toBeNull();
    forged();
    r.broker.land(envelope(r), hexBytes(fileSha256));
    await run(r, HOUR);
    expect(
      await screen.findByRole("heading", { name: "Nothing to send" }),
    ).toBeVisible();
    expect(screen.getByText(COPY_SAVED)).toBeVisible();
  });

  it("accepts only the link on screen and says when its keys changed", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    mount(r);
    await accept(r);
    expect(screen.queryByRole("button", SEND)).toBeNull();
    r.clock.advance(1000);
    r.broker.offerKeys(swapped());
    act(() => {
      window.location.hash = `ib=${fragmentOf(swapped())}`;
    });
    await waitFor(() =>
      expect(screen.getByText(/not the one you agreed to/)).toBeVisible(),
    );
  });

  it("opens a later link once its keys can be fetched again", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    const opened: string[] = [];
    const real = openOnRig(r);
    const open: OpenInbox = async (args) => {
      const made = await real(args);
      if (made) {
        const first = made.openLink;
        made.openLink = async (fragment) => {
          const key = await first(fragment);
          opened.push(key);
          return key;
        };
      }
      return made;
    };
    const transport = switchable();
    mount(r, {}, { transport, openInbox: open });
    await accept(r);
    r.broker.offline = true;
    r.broker.keysWhileOffline = false;
    r.broker.offerKeys(swapped());
    act(() => {
      window.location.hash = `ib=${fragmentOf(swapped())}`;
    });
    await run(r);
    expect(opened).toEqual([]);
    r.broker.offline = false;
    transport.online = true;
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(opened).toHaveLength(1));
    expect(opened[0]).toContain(toHex(swapped().capabilityId));
  });

  it("says when the choice could not be saved, and calls nothing", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    mount(r, {
      persist: async () => {
        throw new Error("no");
      },
      store: Object.assign(r.client().store, {
        accept: () => Promise.reject(new Error("full")),
      }),
    });
    await userEvent.click(await screen.findByRole("button", SEND));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Couldn't save your choice. Try again.",
    );
    await run(r, HOUR);
    expect(r.broker.log.filter(({ method }) => method !== "keys")).toEqual([]);
  });

  it("stops sending on Pause and says so", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    r.broker.putAnswer = "failed";
    mount(r);
    await accept(r);
    await userEvent.click(screen.getByRole("button", { name: "Pause" }));
    await run(r);
    expect(body()).toBe(
      "Sending is paused. Nothing is sent from this tab until you resume. Keep this browser's data.",
    );
    const made = r.broker.log.length;
    await run(r, HOUR);
    expect(
      r.broker.log.slice(made).filter((call) => call.method !== "status"),
    ).toEqual([]);
  });

  it("does not say the tab can close while another tab's hold hides the room tone row", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    const locks = new FakeLocks();
    await stageThenStop(r, locks);
    await seedRoomTone(r.sink);
    const room = r.client({
      ...tabs(r, locks),
      hostReachable: { get: () => true, subscribe: () => () => {} },
    });
    await room.start();
    await r.settle();

    mount(r, tabs(r, locks));
    await run(r, HOUR);
    await waitFor(() => expect(screen.getByText("Take 1")).toBeVisible());
    expect(screen.queryByText("Room tone")).toBeNull();
    expect(body()).toBe(
      "This page can't confirm that everything on this device was sent. Keep this browser's data and keep this tab open.",
    );

    room.stop();
    await run(r, HOUR);
    await waitFor(() => expect(screen.getByText("Room tone")).toBeVisible());
    await waitFor(() => expect(body()).toMatch(CLOSE));
  });

  it("loads a good link that arrives after an unusable one", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    const open = vi.fn(openOnRig(r));
    mount(r, {}, { hash: "ib=unusable", openInbox: open });
    await waitFor(() => expect(open).toHaveBeenCalledTimes(1));
    expect(screen.queryByRole("button", SEND)).toBeNull();
    act(() => {
      window.location.hash = `ib=${fragmentOf(LINK)}`;
    });
    expect(await screen.findByRole("button", SEND)).toBeVisible();
  });

  it("tries a failed load again once the host answers", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    await seedRoomTone(r.sink);
    const real = openOnRig(r);
    const open = vi
      .fn(real)
      .mockRejectedValueOnce(new Error("the chunk is not there"));
    const transport = switchable();
    mount(r, {}, { openInbox: open, transport });
    await waitFor(() =>
      expect(status()).toBe("Waiting for host to come online"),
    );
    expect(screen.queryByRole("button", SEND)).toBeNull();
    transport.online = true;
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(open).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(status()).toBe(SHORT_SAVED));
    /* This page sends no room tone, so it cannot say the tab may close. */
    await waitFor(() =>
      expect(body()).toMatch(/can't confirm that everything/),
    );
    expect(body()).not.toMatch(CLOSE);
  });

  it("never counts its own page hold as another tab, over drops and returns", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    const locks = new FakeLocks();
    stubLocks(locks);
    let online = true;
    let drop = () => {};
    const transport: RecordUploadTransport = {
      status: () =>
        online ? Promise.resolve({ segments: [] }) : hostAway.status(),
      put: () =>
        new Promise((_, reject) => {
          drop = () => reject(new TypeError("offline"));
        }),
    };
    const earlier = r.client(tabs(r, locks));
    await openAndAccept(earlier);
    earlier.stop();
    let blamed = false;
    const seen = new MutationObserver(() => {
      blamed ||= /Another tab/.test(document.body.textContent ?? "");
    });
    seen.observe(document.body, {
      subtree: true,
      childList: true,
      characterData: true,
    });
    mount(r, tabs(r, locks), { transport });
    for (let turn = 0; turn < 3; turn += 1) {
      await waitFor(() => expect(status()).toMatch(/^Sending/));
      await waitFor(async () =>
        expect((await locks.held()).join()).toContain(":hostReachable:"),
      );
      await run(r, HOUR);
      online = false;
      drop();
      await waitFor(() => expect(screen.getByText("Take 1")).toBeVisible());
      await run(r, HOUR);
      online = true;
      await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    }
    seen.disconnect();
    expect(blamed).toBe(false);
  });

  it.each([
    ["is still loading", () => new Promise<never>(() => {})],
    ["cannot load", () => Promise.reject(new Error("no chunk"))],
    ["is not supported", () => Promise.resolve(null)],
  ])(
    "never says the tab can close over room tone while the client %s",
    async (_, open) => {
      const r = rig();
      await seedKeeper(r.sink);
      await seedRoomTone(r.sink);
      let claimed = false;
      const seen = new MutationObserver(() => {
        claimed ||= CLOSE.test(document.body.textContent ?? "");
      });
      seen.observe(document.body, {
        subtree: true,
        childList: true,
        characterData: true,
      });
      const transport = switchable();
      transport.online = true;
      mount(r, {}, { openInbox: open, transport });
      await waitFor(() => expect(status()).toBe(SHORT_SAVED));
      await run(r, HOUR);
      seen.disconnect();
      expect(claimed).toBe(false);
      expect(body()).toMatch(/can't confirm that everything/);
    },
  );

  it("leaves the file to the direct route when the host returns mid-send", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    r.broker.putAnswer = "failed";
    const transport = switchable();
    mount(r, {}, { transport });
    await accept(r);
    expect(status()).toBe("Uploading");
    expect(screen.getByRole("status")).toHaveTextContent("Take 1: Uploading");
    transport.online = true;
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(status()).toBe(SHORT_SAVED));
    const made = r.broker.log.length;
    await run(r, HOUR);
    expect(
      r.broker.log.slice(made).filter((call) => call.method !== "status"),
    ).toEqual([]);
    expect(screen.queryByText("Take 1")).toBeNull();
  });

  it.each([
    {
      claim: "everything this browser holds was sent",
      takes: [
        ...recoveryBootstrap.takes,
        { take_index: 1, recording_ms: 1000, stopped_wall_ms: 2000 },
      ],
    },
    { claim: "the tab can close", takes: recoveryBootstrap.takes },
  ])(
    "does not claim $claim beside a damaged segment the direct route left",
    async ({ takes }) => {
      const r = rig();
      await seedKeeper(r.sink);
      const damaged = await seedKeeper(r.sink, { segmentIndex: 1 });
      await r.sink.write(
        keeperMetaPath(damaged.wavPath),
        new TextEncoder().encode("{broken"),
      );
      const transport = switchable({ landed: false });
      mount(r, {}, { transport, bootstrap: { ...recoveryBootstrap, takes } });
      await accept(r);
      await run(r, HOUR);
      transport.online = true;
      await userEvent.click(screen.getByRole("button", { name: "Retry" }));
      await waitFor(() =>
        expect(body()).toMatch(
          /can't confirm that everything on this device was sent/,
        ),
      );
      await run(r, HOUR);
      expect(body()).toMatch(/Keep this browser's data/);
      expect(body()).not.toMatch(CLOSE);
      expect(body()).not.toMatch(/sent everything it holds/);
    },
  );

  it("holds another tab's inbox while a tab without the link sends direct", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    const locks = new FakeLocks();
    stubLocks(locks);
    const linked = mount(r, tabs(r, locks));
    await screen.findByRole("button", SEND);

    const real = switchable();
    real.online = true;
    let release = () => {};
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    let directPuts = 0;
    mount(r, tabs(r, locks), {
      hash: "",
      openInbox: vi.fn(),
      transport: {
        status: real.status,
        put: async (args) => {
          directPuts += 1;
          await gate;
          return real.put(args);
        },
      },
    });
    await waitFor(() => expect(directPuts).toBe(1));
    await waitFor(async () =>
      expect((await locks.held()).join()).toContain(":hostReachable:"),
    );

    await userEvent.click(within(linked.container).getByRole("button", SEND));
    await run(r, HOUR);
    expect(r.broker.log.filter((call) => call.method === "put")).toEqual([]);
    release();
  });

  it("says another tab is holding sending, and moves focus there", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    const locks = new FakeLocks();
    const room = r.client({
      ...tabs(r, locks),
      hostReachable: { get: () => true, subscribe: () => () => {} },
    });
    await room.start();
    await r.settle();

    mount(r, tabs(r, locks));
    await userEvent.click(await screen.findByRole("button", SEND));
    const heading = await screen.findByRole("heading", {
      name: "Recordings on this link",
    });
    await waitFor(() => expect(heading).toHaveFocus());
    const note = /Another tab for this recording is holding sending/;
    expect(within(heading.parentElement!).getByText(note)).toBeVisible();
    expect(screen.getByRole("status").textContent).toMatch(note);
    expect(within(heading.parentElement!).queryByRole("list")).toBeNull();

    room.stop();
    await run(r, HOUR);
    await waitFor(() => expect(screen.queryAllByText(note)).toHaveLength(0));
    expect(r.broker.envelopes.size).toBeGreaterThan(0);
  });

  it("does not ask to keep the tab beside a page that says it can close", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    mount(r);
    await userEvent.click(await screen.findByRole("button", SEND));
    await run(r, HOUR);
    await waitFor(() => expect(body()).toMatch(CLOSE));
    r.broker.offerKeys(swapped());
    act(() => {
      window.location.hash = `ib=${fragmentOf(swapped())}`;
    });
    await screen.findByText(/not the one you agreed to/);
    expect(body()).toMatch(CLOSE);
    expect(screen.queryByText(/Or keep this tab open/)).toBeNull();

    const live = () => screen.getByRole("status").textContent;
    expect(live()).toMatch(/send without waiting/);
    await userEvent.click(screen.getByRole("button", SEND));
    await waitFor(() => expect(screen.queryByRole("button", SEND)).toBeNull());
    expect(live()).not.toMatch(/send without waiting/);
  });

  it.each([
    ["a recording", (sink: ByteSink) => seedKeeper(sink, { seed: 9 })],
    ["room tone", (sink: ByteSink) => seedRoomTone(sink, 2400)],
  ])(
    "does not count the old upload of %s made again while another tab holds",
    async (_, recordAgain) => {
      const r = rig();
      await seedKeeper(r.sink);
      await seedRoomTone(r.sink);
      const locks = new FakeLocks();
      await stageThenStop(r, locks);
      await recordAgain(r.sink);
      const room = r.client({
        ...tabs(r, locks),
        hostReachable: { get: () => true, subscribe: () => () => {} },
      });
      await room.start();
      await r.settle();
      const staged = r.broker.envelopes.size;

      mount(r, tabs(r, locks));
      await run(r, HOUR);
      await waitFor(() =>
        expect(body()).toMatch(
          /can't confirm that everything on this device was sent/,
        ),
      );
      await run(r, HOUR);
      expect(body()).not.toMatch(CLOSE);
      expect(r.broker.envelopes.size).toBe(staged);

      room.stop();
      await run(r, HOUR);
      await waitFor(() => expect(body()).toMatch(CLOSE));
      expect(r.broker.envelopes.size).toBe(staged + 1);
    },
  );

  it("keeps the tab once a staged upload may have expired unheard", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    await stageThenStop(r, null);
    r.clock.advance(20 * 24 * HOUR);
    r.broker.offline = true;
    mount(r);
    await run(r, HOUR);
    await waitFor(() => expect(screen.getByText("Take 1")).toBeVisible());
    expect(body()).not.toMatch(CLOSE);
  });
});
