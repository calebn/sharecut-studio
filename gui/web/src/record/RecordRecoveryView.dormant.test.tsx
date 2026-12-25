/** With no broker or no usable link the recovery page is the shipped one. */

import { readFileSync } from "node:fs";
import { act, cleanup, render } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { createFakeSyncOpfs } from "../test/fakeSyncOpfs";
import { importEdges, isTestOrStoryFile } from "../test/importGraph";
import { FakeBroker } from "../test/inbox/fakeBroker";
import { FakeClock } from "../test/inbox/fakeClock";
import { seedKeeper } from "../test/inbox/keeperRig";
import { hostAway, recoveryBootstrap } from "../test/inbox/recoveryPage";
import { fragmentOf, LINK } from "../test/inbox/rig";
import { SRC_ROOT, srcRelative, walkTsFiles } from "../test/sourceFiles";
import { inboxBroker } from "./inbox/brokerSource";
import { type ByteSink, MemorySink } from "./keeper/store";
import { RecordRecoveryView } from "./RecordRecoveryView";
import type { RecordUploadTransport } from "./upload/transport";
import type { OpenInbox } from "./useGuestInbox";

const GOOD = `ib=${fragmentOf(LINK)}`;

/** Sending never finishes, so the page stays on it. */
const sending: RecordUploadTransport = {
  status: async () => ({ segments: [] }),
  put: () => new Promise(() => {}),
};

const PAGES: Record<
  string,
  { transport: RecordUploadTransport; files: boolean; phase: string }
> = {
  "host-offline": { transport: hostAway, files: true, phase: "host-offline" },
  sending: { transport: sending, files: true, phase: "sending" },
  saved: { transport: hostAway, files: false, phase: "saved" },
};

const savedRows = [
  {
    take_index: 0,
    participant_id: recoveryBootstrap.participant_id,
    segment_index: 0,
    acked_parts: [0],
    file_ack: true,
    expected_parts: 1,
    landed: true,
    land_failed: false,
    file_sha256: null,
    byte_length: null,
  },
];

async function page(
  name: keyof typeof PAGES,
  props: { inboxBroker?: FakeBroker; openInbox?: OpenInbox; hash?: string },
): Promise<string> {
  const { transport, files, phase } = PAGES[name] as (typeof PAGES)[string];
  const { hash = "", ...rest } = props;
  window.location.hash = hash;
  const sink: ByteSink = new MemorySink();
  if (files) await seedKeeper(sink);
  const { container } = render(
    <RecordRecoveryView
      bootstrap={
        files
          ? recoveryBootstrap
          : {
              ...recoveryBootstrap,
              uploads: { session_id: "sess-1", segments: savedRows },
            }
      }
      token="recover-tok"
      uploadOptions={{
        sinkFactory: async () => sink,
        transport,
        offlinePollMs: 600_000,
      }}
      {...rest}
    />,
  );
  await vi.waitFor(() =>
    expect(
      container.querySelector(`.sys-recovery-status[data-phase="${phase}"]`),
    ).not.toBeNull(),
  );
  await act(() => new Promise((resolve) => setTimeout(resolve, 20)));
  const html = container.innerHTML.replace(/_r_\w+?_/g, "id");
  cleanup();
  return html;
}

afterEach(() => {
  vi.unstubAllGlobals();
  window.history.replaceState(null, "", window.location.pathname);
});

describe("the dormant recovery page", () => {
  it("has no broker to give", () => {
    expect(inboxBroker()).toBeNull();
  });

  it.each(Object.keys(PAGES))("is unchanged on %s", async (name) => {
    const broker = new FakeBroker(new FakeClock().now);
    const today = await page(name, {});
    const open = vi.fn<OpenInbox>();
    expect(await page(name, { hash: GOOD, openInbox: open })).toBe(today);
    for (const hash of ["", "other"]) {
      expect(
        await page(name, { inboxBroker: broker, openInbox: open, hash }),
      ).toBe(today);
    }
    expect(open).not.toHaveBeenCalled();

    /* This browser lacks what the inbox needs: the real loader says no. */
    expect(await page(name, { inboxBroker: broker, hash: GOOD })).toBe(today);

    /* It has it all, and the link is malformed. */
    const opened = vi.fn();
    const spawned = vi.fn();
    vi.stubGlobal("isSecureContext", true);
    vi.stubGlobal("indexedDB", { open: opened });
    vi.stubGlobal("Worker", spawned);
    vi.stubGlobal("navigator", {
      userAgent: window.navigator.userAgent,
      onLine: true,
      storage: { getDirectory: async () => createFakeSyncOpfs().root },
    });
    expect(
      await page(name, { inboxBroker: broker, hash: "ib=not-a-link" }),
    ).toBe(today);
    expect(opened).not.toHaveBeenCalled();
    expect(spawned).not.toHaveBeenCalled();
    expect(broker.log).toEqual([]);
  });

  it("takes no lock and opens no channel without a broker", async () => {
    const request = vi.fn(async () => {});
    const channel = vi.fn();
    vi.stubGlobal("navigator", {
      userAgent: window.navigator.userAgent,
      onLine: true,
      locks: { request, query: async () => ({ held: [] }) },
    });
    vi.stubGlobal("BroadcastChannel", channel);
    for (const name of Object.keys(PAGES)) await page(name, { hash: GOOD });
    expect(request).not.toHaveBeenCalled();
    expect(channel).not.toHaveBeenCalled();
  });

  it("loads no client code unless asked, and ships no fake", () => {
    const shipped = walkTsFiles(SRC_ROOT)
      .map((file) => [srcRelative(file), file] as const)
      .filter(([rel]) => !isTestOrStoryFile(rel));
    const edges = shipped.flatMap(([rel, file]) =>
      importEdges(rel.replace(/\.tsx?$/, ""), readFileSync(file, "utf8")),
    );
    expect(edges.filter((edge) => edge.to.startsWith("test/inbox"))).toEqual(
      [],
    );
    const seen = new Set<string>();
    const queue = ["record/RecordRecoveryView"];
    for (let from = queue.pop(); from; from = queue.pop()) {
      if (seen.has(from)) continue;
      seen.add(from);
      for (const edge of edges) {
        if (edge.from === from && edge.kind === "static") queue.push(edge.to);
      }
    }
    expect(seen).toContain("record/useGuestInbox");
    expect(seen).not.toContain("record/inbox/inbox");
    expect(seen).not.toContain("record/inbox/browserDeps");
    expect(seen).not.toContain("record/inbox/pageHold");
    expect(edges).toContainEqual({
      from: "record/useGuestInbox",
      to: "record/inbox/browserDeps",
      kind: "dynamic",
    });
  });
});
