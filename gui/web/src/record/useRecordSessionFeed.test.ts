import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { sessionInboxItems } from "./inboxItems";
import { LIVE_POLL_MS } from "./recoveryModel";
import type { InboxItem, RecordSessionSummary } from "./types";

const loadHostRecordFeed = vi.fn();
vi.mock("../api", () => ({
  loadHostRecordFeed: (...args: unknown[]) => loadHostRecordFeed(...args),
}));

import { useRecordSessionFeed } from "./useRecordSessionFeed";

const NOW = Date.parse("2026-12-26T12:00:00Z");
const LATER = "2027-01-05T12:00:00+00:00";
const PAST = "2026-12-20T12:00:00+00:00";

const item = (over: Partial<InboxItem> = {}): InboxItem => ({
  envelope_id: "e1",
  state: "waiting",
  reason: "queued",
  kind: "take",
  take_index: 0,
  session_id: "s1",
  sent_at: "2026-12-26T11:00:00+00:00",
  delete_by: LATER,
  duration_ms: 1000,
  ...over,
});

/** An ended session whose one person, removed, owes nothing. */
const ended = (inbox: InboxItem[]): RecordSessionSummary => ({
  session_id: "s1",
  number: 1,
  planned_number: 1,
  name: null,
  state: "ended",
  target_kind: null,
  takes: [{ take_index: 0, recording_ms: 1000 }],
  participants: [],
  removed_people: [
    {
      participant_id: "p_dara",
      display_name: "Dara",
      recorded_until: [],
      video: null,
      inbox,
    },
  ],
  landed: true,
  ended_at: "2026-12-26T10:00:00Z",
});

const feed = (inbox: InboxItem[], inboxOther: InboxItem[] = []) => ({
  sessions: [ended(inbox)],
  inboxOther,
  inboxCheckedAt: null,
});

const mount = () => renderHook(() => useRecordSessionFeed("/p", true));
const wait = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));

beforeEach(() => {
  vi.useFakeTimers({ now: NOW });
  loadHostRecordFeed.mockReset();
});
afterEach(() => vi.useRealTimers());

describe("useRecordSessionFeed with recordings in temporary storage", () => {
  it("reads again until an ended session's line has gone", async () => {
    loadHostRecordFeed
      .mockResolvedValueOnce(feed([item()]))
      .mockResolvedValueOnce(
        feed([item({ state: "needs_attention", reason: "past_removal" })]),
      )
      .mockResolvedValue(feed([]));
    const { result, unmount } = mount();
    const reasons = () =>
      result.current.sessions.flatMap(sessionInboxItems).map((i) => i.reason);
    await wait(0);
    expect(reasons()).toEqual(["queued"]);
    await wait(LIVE_POLL_MS);
    expect(reasons()).toEqual(["past_removal"]);
    await wait(LIVE_POLL_MS);
    expect(reasons()).toEqual([]);
    await wait(LIVE_POLL_MS * 3);
    expect(loadHostRecordFeed).toHaveBeenCalledTimes(3);
    unmount();
  });

  it("reads again for a waiting recording nothing names", async () => {
    loadHostRecordFeed.mockResolvedValue(
      feed([], [item({ reason: "unchecked", session_id: null })]),
    );
    const { unmount } = mount();
    await wait(LIVE_POLL_MS);
    expect(loadHostRecordFeed).toHaveBeenCalledTimes(2);
    unmount();
  });

  it.each([
    ["items past their date", feed([item({ delete_by: PAST })])],
    [
      "an unmatched recording alone",
      feed([], [item({ state: "needs_attention", reason: "unmatched" })]),
    ],
  ])("does not poll for %s", async (_what, answer) => {
    loadHostRecordFeed.mockResolvedValue(answer);
    const { unmount } = mount();
    await wait(LIVE_POLL_MS * 3);
    expect(loadHostRecordFeed).toHaveBeenCalledTimes(1);
    unmount();
  });
});

describe("useRecordSessionFeed after a failed read", () => {
  it("tries again until a read succeeds, then stops if nothing is left", async () => {
    loadHostRecordFeed
      .mockRejectedValueOnce(new Error("down"))
      .mockResolvedValue(feed([]));
    const { result, unmount } = mount();
    await wait(0);
    expect(result.current.loaded).toBe(false);
    await wait(LIVE_POLL_MS);
    expect(result.current.loaded).toBe(true);
    await wait(LIVE_POLL_MS * 3);
    expect(loadHostRecordFeed).toHaveBeenCalledTimes(2);
    unmount();
  });
});
