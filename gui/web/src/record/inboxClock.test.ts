import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type {
  InboxItem,
  RecordSessionParticipant,
  RecordSessionSummary,
} from "./types";

const loadHostRecordSessions = vi.fn();
vi.mock("../api", () => ({
  loadHostRecordSessions: (...args: unknown[]) =>
    loadHostRecordSessions(...args),
  loadHostRecordFeed: async (...args: unknown[]) => ({
    sessions: await loadHostRecordSessions(...args),
    inboxOther: [],
    inboxCheckedAt: null,
  }),
}));

import { inboxLines } from "./inboxModel";
import {
  anyNeedsAttention,
  canOfferLink,
  endedSessionsToDisplay,
  recoveryInstructions,
} from "./recoveryModel";
import { useLastEndedSession } from "./useLastEndedSession";

const START = Date.parse("2026-12-24T12:00:00Z");
const HOUR = 3_600_000;
const DAY = 24 * HOUR;

const item: InboxItem = {
  envelope_id: "e1",
  state: "needs_attention",
  reason: "landed_different",
  kind: "take",
  take_index: 0,
  session_id: "s1",
  sent_at: "2026-12-24T09:12:00+00:00",
  delete_by: new Date(START + HOUR).toISOString(),
  duration_ms: 1000,
};

const person: RecordSessionParticipant = {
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
  inbox: [item],
};

const session = (id: string, inbox: InboxItem[]): RecordSessionSummary => ({
  session_id: id,
  number: 1,
  planned_number: 1,
  name: null,
  state: "ended",
  target_kind: null,
  takes: [{ take_index: 0, recording_ms: 1000 }],
  participants: [{ ...person, inbox }],
  landed: true,
  ended_at: "2026-12-24T10:00:00Z",
});

/** An older session with only the stored item, and the newest one, which always has a card. */
const listed = [session("s1", [item]), session("s2", [])];

beforeEach(() => {
  vi.useFakeTimers({ now: START });
  loadHostRecordSessions.mockReset();
});
afterEach(() => {
  vi.useRealTimers();
});

const open = async () => {
  const hook = renderHook(() => useLastEndedSession("/p", true));
  await act(() => vi.advanceTimersByTimeAsync(0));
  const shown = () => {
    const { sessions, now } = hook.result.current;
    const who = sessions[0]?.participants[0];
    return {
      lines: who ? inboxLines(who, now).length : 0,
      badge: anyNeedsAttention(sessions, [], now),
      cards: endedSessionsToDisplay(sessions, true, now).length,
    };
  };
  return shown;
};

describe("a page left open past a deletion date", () => {
  it.each([
    ["the next read answers", false],
    ["the next read fails", true],
  ])("drops the line, the badge and the card when %s", async (_name, fails) => {
    loadHostRecordSessions.mockResolvedValue(listed);
    const shown = await open();
    expect(shown()).toEqual({ lines: 1, badge: true, cards: 1 });
    expect(loadHostRecordSessions).toHaveBeenCalledTimes(1);
    if (fails) {
      loadHostRecordSessions.mockRejectedValue(new Error("offline"));
    }

    await act(() => vi.advanceTimersByTimeAsync(HOUR));

    expect(shown()).toEqual({ lines: 0, badge: false, cards: 0 });
    expect(loadHostRecordSessions).toHaveBeenCalledTimes(2);
  });
});

describe("a deletion date further off than a timer can wait", () => {
  it("does not read the list again at once", async () => {
    const far = {
      ...item,
      delete_by: new Date(START + 30 * DAY).toISOString(),
    };
    loadHostRecordSessions.mockResolvedValue([session("s1", [far])]);
    await open();

    await act(() => vi.advanceTimersByTimeAsync(1000));

    expect(loadHostRecordSessions).toHaveBeenCalledTimes(1);
  });
});

describe("after the date", () => {
  const after = START + 2 * HOUR;
  const attention: RecordSessionParticipant = {
    ...person,
    recovery_status: "needs_attention",
    missing_takes: [0],
  };

  it("offers the link and words the message as with no item", () => {
    const none = { ...attention, inbox: [] };

    expect(canOfferLink(attention, START)).toBe(true);
    expect(canOfferLink(attention, after)).toBe(canOfferLink(none, after));
    expect(recoveryInstructions(attention, "u", after)).toBe(
      recoveryInstructions(none, "u", after),
    );
    expect(recoveryInstructions(attention, "u", START)).not.toBe(
      recoveryInstructions(none, "u", START),
    );
  });
});
