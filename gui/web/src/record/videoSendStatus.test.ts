import { describe, expect, it } from "vitest";
import type { SendEntry } from "./keeper/videoSendQueue";
import {
  asksBeforeLeave,
  NO_VIDEO_SEND,
  parkedVideoSend,
  VIDEO_SEND_UNKNOWN,
  type VideoSendSummary,
  videoAllowsClose,
  videoCover,
  videoDockLine,
  videoRoomPhase,
  videoSendSummary,
} from "./videoSendStatus";

let n = 0;
const base = (durable = true) => {
  n += 1;
  return { key: `0:${String(n)}`, take: 0, segment: n, durable };
};
const facts = { bytes: 100, durationSec: 2, sha256: "a".repeat(64) };
const open = (durable = true): SendEntry => ({
  ...base(durable),
  state: "open",
});
const queued = (storedBytes = 0, durable = true): SendEntry => ({
  ...base(durable),
  ...facts,
  state: "queued",
  storedBytes,
  reason: null,
});
const held = (
  reason: "no_bucket" | "no_direct" | "no_key" | "other" = "other",
  durable = true,
): SendEntry => ({
  ...base(durable),
  ...facts,
  state: "held",
  storedBytes: 0,
  reason,
});
const sent = (): SendEntry => ({
  ...base(),
  ...facts,
  state: "sent",
  landed: false,
  kept: false,
  device: "held",
});
const inHost = (
  device: "held" | "removed" | "fixed" = "held",
  kept = true,
): SendEntry => ({
  ...base(),
  ...facts,
  state: "sent",
  landed: true,
  kept,
  device,
});
const stopped = (code: string, durable = true): SendEntry => ({
  ...base(durable),
  state: "stopped",
  code,
});

const of = (
  entries: SendEntry[],
  paused: Parameters<typeof videoSendSummary>[1] = null,
  checking = false,
) => videoSendSummary({ entries, checking, readDisk: true }, paused);

describe("a sent piece the host could not add", () => {
  const unplaced = (): SendEntry => ({
    ...(sent() as SendEntry & { state: "sent" }),
    unplaced: true,
  });

  it("keeps the page from saying it may close", () => {
    const summary = of([unplaced()]);
    expect(summary.unplacedCount).toBe(1);
    expect(videoAllowsClose(summary)).toBe(false);
    expect(videoDockLine(summary, "Sam")).toBe(
      "Video not in the project yet · still on this device",
    );
    expect(
      videoCover(
        { children: "You can close this page." },
        summary,
        "Sam",
        false,
      ).children,
    ).toBe(
      "Some of your video was sent but isn't in the project yet. It is still on this device.",
    );
  });

  it("claims no device copy of a piece only the page held", () => {
    const entry = { ...unplaced(), durable: false };
    expect(of([entry]).unplacedCount).toBe(0);
  });
});

describe("a removed copy that the host no longer has", () => {
  const freed = (host?: "has" | "lost"): SendEntry => ({
    ...(sent() as SendEntry & { state: "sent" }),
    device: "removed",
    host,
  });
  const LOST =
    "Some of your video is no longer on Sam's computer as you sent it, and this device removed its copy to make room. Let Sam know.";
  const left = {
    children:
      "Your recording is saved to Sam's project. You can close this page.",
  };

  it("never reads as saved or says the page may close", () => {
    const summary = of([freed("lost")]);
    expect(videoAllowsClose(summary)).toBe(false);
    expect(videoRoomPhase({ kind: "saved" }, summary).kind).toBe(
      "recording-ended",
    );
    expect(videoDockLine(summary, "Sam")).toBe(
      "Some of your video is lost · let Sam know",
    );
    expect(videoCover(left, summary, "Sam", true).children).toBe(
      `Your audio is saved to Sam's project. ${LOST}`,
    );
  });

  it("is said beside video that is still unsent", () => {
    const summary = of([freed("lost"), held()]);
    expect(videoCover(left, summary, "Sam", true).children).toBe(
      `Your audio is saved to Sam's project. Some of your video is still on this device and hasn't been sent. ${LOST}`,
    );
  });

  it("is not ruled out until the host has been asked", () => {
    const summary = of([freed()]);
    expect(summary.phase).toBe("checking");
    expect(videoAllowsClose(summary)).toBe(false);
    expect(videoAllowsClose(of([freed("has")]))).toBe(true);
  });
});

describe("videoSendSummary", () => {
  it.each<[string, SendEntry[], boolean, "all" | "some" | "none"]>([
    ["nothing", [], false, "all"],
    ["all kept", [inHost(), inHost("fixed")], true, "all"],
    ["one not kept", [inHost(), inHost("held", false)], false, "all"],
    ["one still queued", [inHost("removed"), queued()], false, "none"],
    ["one copy removed", [inHost("removed"), inHost()], true, "some"],
    ["every copy removed", [inHost("removed")], true, "none"],
  ])("reads %s", (_, entries, inProject, deviceCopy) => {
    expect(of(entries)).toMatchObject({ inProject, deviceCopy });
  });

  it.each<[string, SendEntry[], boolean]>([
    ["unsent on disk", [held("other")], true],
    ["unsent on the page", [held("other", false)], false],
    ["discarded", [stopped("discarded")], false],
    ["sent", [sent()], false],
  ])("knows video is on the device: %s", (_, entries, onDevice) => {
    expect(of(entries).onDevice).toBe(onDevice);
  });

  it("is none without an uploader or anything to send", () => {
    expect(videoSendSummary(null, null)).toEqual(NO_VIDEO_SEND);
    expect(of([])).toMatchObject({ phase: "none", unsentCount: 0 });
  });

  it.each<[string, SendEntry[], Parameters<typeof of>[1], string, string?]>([
    ["queued", [queued(), held(), sent()], null, "sending"],
    ["open", [open(), sent()], null, "sending", "open"],
    ["open while offline", [open()], "offline", "sending", "open"],
    [
      "open beside held",
      [open(), held("no_bucket")],
      null,
      "held",
      "no_bucket",
    ],
    [
      "open beside unreadable",
      [open(), stopped("unreadable")],
      null,
      "stopped",
    ],
    [
      "open beside discarded",
      [open(), stopped("discarded")],
      null,
      "sending",
      "open",
    ],
    ["offline", [queued(), held()], "offline", "waiting", "offline"],
    ["audio", [queued()], "high_priority_active", "waiting", "audio"],
    ["a full video slot", [queued()], "concurrency_full", "sending"],
    ["held", [held(), stopped("unreadable"), sent()], null, "held", "other"],
    ["no bucket", [held(), held("no_bucket")], null, "held", "no_bucket"],
    ["no direct path", [held(), held("no_direct")], null, "held", "no_direct"],
    ["no room key", [held(), held("no_key")], null, "held", "no_key"],
    ["held offline", [held()], "offline", "held", "other"],
    ["stopped", [stopped("unreadable"), sent()], null, "stopped"],
    [
      "discarded",
      [stopped("discarded"), stopped("take_discarded"), sent()],
      null,
      "stopped",
      "discarded",
    ],
    [
      "discarded and unreadable",
      [stopped("discarded"), stopped("unreadable")],
      null,
      "stopped",
    ],
    ["sent", [sent()], null, "sent"],
  ])("reads %s", (_, entries, paused, phase, reason) => {
    expect(of(entries, paused)).toMatchObject({
      phase,
      reason: reason ?? null,
    });
  });

  it("reads checking in place of all clear, never in place of unsent video", () => {
    for (const entries of [[], [sent()], [stopped("discarded")]]) {
      expect(of(entries, null, true).phase).toBe("checking");
    }
    expect(of([queued(), sent()], "offline", true).phase).toBe("waiting");
    expect(of([held()], null, true).phase).toBe("held");
  });

  it("totals bytes without open or stopped segments and caps at 99", () => {
    expect(
      of([sent(), queued(50), held(), open(), stopped("x")]),
    ).toMatchObject({
      totalBytes: 300,
      sentBytes: 150,
      percent: 50,
      unsentCount: 4,
    });
    expect(of([sent(), queued(1)])).toMatchObject({ percent: 50 });
    expect(of([queued(100)])).toMatchObject({ percent: 99 });
    expect(of([open()])).toMatchObject({ percent: 0, totalBytes: 0 });
  });

  it("is page only while anything unsent is not on the device", () => {
    expect(of([queued(0, false)]).pageOnly).toBe(true);
    expect(of([open(false)]).pageOnly).toBe(true);
    expect(of([stopped("unreadable", false)]).pageOnly).toBe(true);
    expect(of([stopped("discarded", false)]).pageOnly).toBe(false);
    expect(of([queued(), sent()]).pageOnly).toBe(false);
  });

  it("parks unsent video as held, and page-only video as gone", () => {
    expect(parkedVideoSend(of([queued()]))).toMatchObject({
      phase: "held",
      reason: null,
    });
    expect(parkedVideoSend(of([held("no_bucket")]))).toMatchObject({
      phase: "held",
      reason: "no_bucket",
    });
    expect(parkedVideoSend(of([held("no_direct")]))).toMatchObject({
      phase: "held",
      reason: null,
    });
    expect(parkedVideoSend(of([queued(0, false)]))).toMatchObject({
      phase: "held",
      reason: "gone",
    });
    for (const entries of [[sent()], [stopped("discarded")], []]) {
      expect(parkedVideoSend(of(entries))).toEqual(of(entries));
    }
    const checking = of([], null, true);
    expect(parkedVideoSend(checking)).toEqual(checking);
  });
});

const summaries = {
  none: NO_VIDEO_SEND,
  checking: of([], null, true),
  sending: of([sent(), queued()]),
  waiting: of([queued()], "offline"),
  held: of([held()]),
  stopped: of([stopped("unreadable")]),
  discarded: of([stopped("discarded")]),
  sent: of([sent()]),
  pageOnly: of([held("other", false)]),
} satisfies Record<string, VideoSendSummary>;
type Name = keyof typeof summaries;
const names = Object.keys(summaries) as Name[];
const where = (test: (name: Name) => boolean) => names.filter(test);

describe("video send rules", () => {
  it("overrides only the saved room phase", () => {
    const saved = { kind: "saved" } as const;
    const kinds = Object.fromEntries(
      names.map((name) => [name, videoRoomPhase(saved, summaries[name]).kind]),
    );
    expect(kinds).toEqual({
      none: "saved",
      checking: "recording-ended",
      sending: "saving",
      waiting: "saving",
      held: "recording-ended",
      stopped: "recording-ended",
      discarded: "saved",
      sent: "saved",
      pageOnly: "recording-ended",
    });
    expect(videoRoomPhase(saved, summaries.sending)).toEqual({
      kind: "saving",
      savedPeople: 0,
      totalPeople: 1,
      percent: 50,
    });
    const waiting = { kind: "waiting" } as const;
    expect(videoRoomPhase(waiting, summaries.sending)).toBe(waiting);
  });

  it("asks before leaving and allows Done to close", () => {
    expect(where((name) => asksBeforeLeave(summaries[name]))).toEqual([
      "sending",
      "waiting",
      "held",
      "pageOnly",
    ]);
    expect(where((name) => videoAllowsClose(summaries[name]))).toEqual([
      "none",
      "discarded",
      "sent",
    ]);
    expect(asksBeforeLeave(parkedVideoSend(summaries.pageOnly))).toBe(false);
    expect(asksBeforeLeave(of([held("no_bucket")]))).toBe(false);
    expect(asksBeforeLeave(of([held("no_direct")]))).toBe(true);
    expect(asksBeforeLeave(of([held("no_key")]))).toBe(true);
  });

  it.each<[string, VideoSendSummary, string | undefined]>([
    ["sending", summaries.sending, "Saving video · 50% · keep this page open"],
    [
      "waiting offline",
      summaries.waiting,
      "Video not sent yet · keep this page open",
    ],
    [
      "waiting for audio",
      of([queued()], "high_priority_active"),
      "Saving video · 0% · keep this page open",
    ],
    ["held", summaries.held, "Video not sent yet · keep this page open"],
    [
      "no direct path",
      of([held("no_direct")]),
      "Video not sent yet · keep this page open",
    ],
    [
      "held on the page only",
      summaries.pageOnly,
      "Video only on this page · keep it open",
    ],
    [
      "no bucket",
      of([held("no_bucket")]),
      "Video not sent · still on this device",
    ],
    [
      "no bucket on the page only",
      of([held("no_bucket", false)]),
      "Video only on this page · keep it open",
    ],
    ["stopped", summaries.stopped, "Video couldn't be sent · let Hana know"],
    [
      "stopped on the page only",
      of([stopped("too_large", false)]),
      "Video only on this page · let Hana know",
    ],
    ["gone", parkedVideoSend(summaries.pageOnly), undefined],
    ["checking", summaries.checking, undefined],
    ["discarded", summaries.discarded, undefined],
    ["sent", summaries.sent, undefined],
    ["none", summaries.none, undefined],
  ])("words the dock line: %s", (_, video, line) => {
    expect(videoDockLine(video, "Hana")).toBe(line);
  });

  it("names the host plainly when the room has no host name", () => {
    expect(videoDockLine(summaries.stopped, "")).toBe(
      "Video couldn't be sent · let the host know",
    );
  });

  it("never lets a cover say the page can close over unsent video", () => {
    const cover = {
      title: "You left the room",
      children: "You can close this page.",
    };
    const saved = {
      title: "You left the room",
      children:
        "Your recording is saved to Sam's project. You can close this page.",
    };
    for (const name of ["none", "sent", "discarded"] as const) {
      expect(videoCover(saved, summaries[name], "Sam", true)).toBe(saved);
    }
    expect(videoCover(saved, summaries.held, "Sam", true)).toEqual({
      title: "You left the room",
      children:
        "Your audio is saved to Sam's project. Some of your video is still on this device and hasn't been sent.",
    });
    expect(videoCover(saved, summaries.pageOnly, "Sam", true).children).toBe(
      "Your audio is saved to Sam's project. Some of your video wasn't sent and is gone.",
    );
    expect(videoCover(cover, summaries.stopped, "Sam", false).children).toBe(
      "Some of your video is still on this device and hasn't been sent.",
    );
    expect(videoCover(saved, summaries.checking, "Sam", true).children).toBe(
      "Your recording is saved to Sam's project. We couldn't check whether all your video was sent.",
    );
  });

  it("says video is unchecked, not that the page can close, before any report", () => {
    const bare = {
      title: "You left the room",
      children: "You can close this page.",
    };
    expect(videoAllowsClose(VIDEO_SEND_UNKNOWN)).toBe(false);
    expect(asksBeforeLeave(VIDEO_SEND_UNKNOWN)).toBe(false);
    expect(videoCover(bare, VIDEO_SEND_UNKNOWN, "Sam", true).children).toBe(
      "We couldn't check whether all your video was sent.",
    );
  });
});
