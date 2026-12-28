import * as fc from "fast-check";
import { describe, expect, it } from "vitest";
import { inboxRow, savedReceipt, uploadingReceipt } from "../test/inbox/rows";
import type { InboxItem, InboxSnapshot } from "./inbox/inbox";
import type { ReceiptPhase } from "./inbox/policy";
import { ROOM_TONE_TAKE_INDEX } from "./inbox/wire";
import { covers, nextHold, rowLabel, rowsFor, surfaceOf } from "./inboxSurface";
import type { LocalSegment } from "./upload/recoveryEvidence";
import type { RecoveryPhase } from "./upload/useRecoveryUpload";

const PHASES: RecoveryPhase[] = [
  "waiting-connection",
  "sending",
  "verifying",
  "saved",
  "paused",
  "host-offline",
  "different-browser",
  "unreadable-storage",
  "no-takes",
  "link-ended",
  "error",
];

const RECEIPTS: ReceiptPhase[] = [
  "uploading",
  "paused",
  "waiting_for_host",
  "saved",
  "not_accepted",
  "free_path",
  "expired",
  "withdrawn",
];

const file = fc.record({
  takeIndex: fc.constantFrom(0, 1, ROOM_TONE_TAKE_INDEX),
  segmentIndex: fc.constantFrom(0, 1),
});

const row = fc
  .record({
    file,
    phase: fc.constantFrom(
      "waiting_for_host" as const,
      "saved" as const,
      ...RECEIPTS,
    ),
    /* False: the file was recorded again since this row's upload was made. */
    current: fc.nat(5).map((n) => n > 0),
    lapsed: fc.nat(5).map((n) => n === 0),
  })
  .map(({ file, phase, current, lapsed }) =>
    inboxRow({
      ...file,
      current,
      lapsed,
      kind: file.takeIndex === ROOM_TONE_TAKE_INDEX ? "room_tone" : "keeper",
      receipt: { ...inboxRow().receipt, phase },
    }),
  );

function snapshotOf(
  items: InboxItem[],
  over: Partial<InboxSnapshot> = {},
): InboxSnapshot {
  return {
    items,
    needsAcceptance: null,
    leader: true,
    heldElsewhere: false,
    blocked: false,
    ...over,
  };
}

/** Written apart from `covers`, so the property does not check itself. */
function sent(rows: readonly InboxItem[], local: LocalSegment): boolean {
  const mine = rows.filter(
    (r) =>
      r.takeIndex === local.takeIndex && r.segmentIndex === local.segmentIndex,
  );
  return (
    mine.some((r) => r.current && !r.lapsed) &&
    mine.every((r) => ["waiting_for_host", "saved"].includes(r.receipt.phase))
  );
}

const CLOSE =
  /You can close this tab|Everything on this device|everything it holds/;

describe("surfaceOf says a tab can close only on evidence", () => {
  it("has a waiting or saved row for every local file first", async () => {
    let claimed = 0;
    let savedCaveat = 0;
    await fc.assert(
      fc.property(
        fc.constantFrom(...PHASES),
        fc.boolean(),
        fc.array(row, { maxLength: 4 }),
        fc.uniqueArray(file, {
          maxLength: 3,
          selector: (f) => `${f.takeIndex}/${f.segmentIndex}`,
        }),
        fc.boolean(),
        (phase, hold, items, local, blocked) => {
          const surface = surfaceOf({
            phase,
            hold,
            snapshot: snapshotOf(items, { blocked }),
            localSegments: local,
            savedLead: "Lead.",
          });
          const words = `${surface?.statusLine} ${surface?.body}`;
          if (CLOSE.test(words)) {
            claimed += 1;
            expect(blocked).toBe(false);
            expect(local.every((f) => sent(items, f))).toBe(true);
            if (!local.length) {
              expect(items.some((r) => r.lapsed)).toBe(false);
            }
          }
          /* Null on the saved page means today's "You can close this tab". */
          if (phase === "saved" && local.some((f) => !sent(items, f))) {
            savedCaveat += 1;
            expect(surface?.body).not.toMatch(CLOSE);
            expect(surface).not.toBeNull();
          }
        },
      ),
      { numRuns: 5000, seed: 5268 },
    );
    expect(claimed).toBeGreaterThan(20);
    expect(savedCaveat).toBeGreaterThan(20);
  });

  const offline = (items: InboxItem[], localSegments: LocalSegment[]) =>
    surfaceOf({
      phase: "host-offline",
      hold: false,
      snapshot: snapshotOf(items),
      localSegments,
      savedLead: "Lead.",
    });
  const first = { takeIndex: 0, segmentIndex: 0 };

  it("keeps the tab for an unlisted file beside a released saved row", () => {
    const surface = offline(
      [inboxRow({ receipt: savedReceipt })],
      [{ takeIndex: 1, segmentIndex: 0 }],
    );
    expect(surface?.body).toContain("can't confirm that everything");
    expect(surface?.body).not.toMatch(CLOSE);
  });

  it("needs every row of one file to be waiting or saved", () => {
    const rows = [inboxRow(), inboxRow({ receipt: uploadingReceipt })];
    expect(covers(rows, [first])).toBe(false);
    expect(offline(rows, [first])?.statusLine).toBe("Uploading");
    expect(offline([inboxRow(), inboxRow()], [first])?.body).toContain(
      "You can close this tab",
    );
  });

  it.each([
    ["was recorded again since its upload", { current: false }],
    ["may have expired in storage", { lapsed: true }],
  ])("keeps the tab while the row's file %s", (_, over) => {
    const surface = offline([inboxRow(over)], [first]);
    expect(surface?.body).toContain("can't confirm that everything");
    expect(surface?.body).not.toMatch(CLOSE);
  });

  it("keeps the tab while a room tone file has no row", () => {
    const tone = { takeIndex: ROOM_TONE_TAKE_INDEX, segmentIndex: 0 };
    const surface = offline([inboxRow()], [first, tone]);
    expect(surface?.body).toContain("can't confirm that everything");
  });
});

describe("nextHold", () => {
  it("releases with the host away and keeps its value while asking", () => {
    expect(nextHold(true, "host-offline", true)).toBe(false);
    expect(nextHold(false, "waiting-connection", true)).toBe(false);
    expect(nextHold(true, "waiting-connection", false)).toBe(true);
    for (const phase of ["sending", "verifying", "paused"] as const) {
      expect(nextHold(false, phase, false)).toBe(true);
    }
  });

  it("lets a resting tab hold only while it is visible", () => {
    for (const phase of ["saved", "error", "link-ended"] as const) {
      expect(nextHold(false, phase, true)).toBe(true);
      expect(nextHold(true, phase, false)).toBe(false);
    }
  });
});

describe("rows", () => {
  const tone = inboxRow({
    takeIndex: ROOM_TONE_TAKE_INDEX,
    kind: "room_tone",
  });
  const second = inboxRow({ takeIndex: 1, segmentIndex: 1 });

  it("drops what would contradict the direct route's headline", () => {
    const rows = [inboxRow(), tone];
    expect(rowsFor("saved", rows)).toEqual([tone]);
    expect(rowsFor("sending", rows)).toEqual([tone]);
    expect(rowsFor("host-offline", rows)).toEqual(rows);
    const moving = inboxRow({ receipt: uploadingReceipt });
    for (const phase of ["sending", "verifying", "paused"] as const) {
      expect(rowsFor(phase, [moving])).toEqual([]);
    }
    expect(rowsFor("host-offline", [moving])).toEqual([moving]);
  });

  it("names takes, parts and room tone", () => {
    expect(rowLabel(inboxRow(), [inboxRow()])).toBe("Take 1");
    expect(rowLabel(second, [second])).toBe("Take 2, part 2");
    const parts = [inboxRow(), inboxRow({ segmentIndex: 1 })];
    expect(rowLabel(parts[0] as InboxItem, parts)).toBe("Take 1, part 1");
    expect(rowLabel(tone, [tone])).toBe("Room tone");
  });
});
