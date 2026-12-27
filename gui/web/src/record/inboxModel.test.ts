import { describe, expect, it } from "vitest";
import {
  countsForBadge,
  deletedByLead,
  groupRows,
  inboxDate,
  inboxLines,
  lastCheckedLine,
  removedInboxLines,
} from "./inboxModel";
import {
  anyNeedsAttention,
  attentionCopy,
  canOfferLink,
  endedSessionsToDisplay,
  recoveryDetail,
  recoveryEvents,
  recoveryInstructions,
  sessionsOwingAudio,
  shownStatus,
} from "./recoveryModel";
import type {
  InboxItem,
  RecordSessionParticipant,
  RecordSessionSummary,
} from "./types";

const NOW = Date.parse("2026-12-24T12:00:00Z");
const LATER = "2027-01-02T12:00:00+00:00";

let envelope = 0;
function item(over: Partial<InboxItem> = {}): InboxItem {
  envelope += 1;
  return {
    envelope_id: `e${envelope}`,
    state: "waiting",
    reason: "queued",
    kind: "take",
    take_index: 0,
    session_id: "s1",
    sent_at: "2026-12-24T09:12:00+00:00",
    delete_by: LATER,
    duration_ms: 2_530_000,
    ...over,
  };
}

function person(
  over: Partial<RecordSessionParticipant> = {},
): RecordSessionParticipant {
  return {
    participant_id: "p_ava",
    display_name: "Ava",
    role: "guest",
    track_id: null,
    recovery_status: "incomplete",
    missing_takes: [0, 1],
    landed_takes: [],
    land_failed_takes: [],
    conflict_reason: null,
    recovery_link: null,
    ...over,
  };
}

function session(
  over: Partial<RecordSessionSummary> = {},
): RecordSessionSummary {
  return {
    session_id: "s1",
    number: 3,
    planned_number: 3,
    name: null,
    state: "ended",
    target_kind: "end",
    takes: [{ take_index: 0, recording_ms: 1 }],
    participants: [person()],
    landed: true,
    ended_at: "2026-12-24T10:00:00Z",
    ...over,
  };
}

const only = (who: Partial<RecordSessionParticipant>) => {
  const [line, ...rest] = inboxLines(person(who), NOW);
  expect(rest).toEqual([]);
  return line as NonNullable<typeof line>;
};

const one = (over: Partial<InboxItem>) => only({ inbox: [item(over)] });

const LINK =
  "Copy the recovery link and ask Ava to open it while ShareCut is open.";
const KEEP = "Ask Ava to keep their copy and send it to you.";

describe("inboxModel", () => {
  it.each<[InboxItem["reason"], string, string | null]>([
    ["queued", "Take 1 is in temporary storage, waiting to be added.", null],
    [
      "take_open",
      "Take 1 is in temporary storage. It wasn't added because a take was recording at the last check.",
      null,
    ],
    [
      "refetch",
      "Take 1 is in temporary storage. It didn't download correctly, so it hasn't been added.",
      null,
    ],
    [
      "disk_full",
      "Take 1 is in temporary storage. This computer doesn't have enough free space for it.",
      "Free up some space so it can be added.",
    ],
    [
      "land_failed",
      "Take 1 arrived but couldn't be placed on the timeline.",
      LINK,
    ],
    [
      "landed_different",
      "Take 1 is in temporary storage. It wasn't added because this episode has different audio for the same take.",
      KEEP,
    ],
    [
      "no_key",
      "Take 1 is in temporary storage, but this computer can't open it.",
      LINK,
    ],
    [
      "record_damaged",
      "Take 1 is in temporary storage, but this computer can't open it.",
      LINK,
    ],
    [
      "upload_refused",
      "Take 1 is in temporary storage, but it couldn't be saved to this episode.",
      LINK,
    ],
    [
      "unknown_session",
      "A recording is in temporary storage, but its take isn't in this session.",
      KEEP,
    ],
    [
      "recovered",
      "Take 1 is in temporary storage. ShareCut can't confirm Ava agreed to this recording, so it wasn't added.",
      LINK,
    ],
    [
      "unverified",
      "A recording is in temporary storage. ShareCut can't confirm who sent it, so it wasn't added.",
      KEEP,
    ],
    [
      "unmatched",
      "A recording is in temporary storage, but ShareCut can't tell whose it is. It may belong to another episode.",
      KEEP,
    ],
    [
      "other",
      "Take 1 is in temporary storage, but it couldn't be added.",
      LINK,
    ],
    [
      "past_removal",
      "Take 1 is in temporary storage. It wasn't added because with it the take would run past what Ava had recorded when you removed them.",
      KEEP,
    ],
  ])("says %s for one take", (reason, text, next) => {
    const line = one({ reason });
    expect(line.text).toBe(text);
    expect(line.next).toBe(next);
    expect(line.usesLink).toBe(next === LINK);
    expect(deletedByLead(line)).toBe("Temporary copy deleted by");
  });

  it("says why room tone waits, and never offers the link for it", () => {
    const tone = { kind: "room_tone" as const, take_index: null };
    expect(one({ ...tone, reason: "first_take" }).text).toBe(
      "Room tone is in temporary storage. It can be added once a take from this session has arrived.",
    );
    expect(one({ ...tone, reason: "room_tone_exists" }).text).toBe(
      "Room tone is in temporary storage. It wasn't added because this track already has room tone.",
    );
    expect(one({ ...tone, reason: "landed_different" }).text).toBe(
      "Room tone is in temporary storage. It wasn't added because this episode has different room tone for Ava.",
    );
    const unnamed = groupRows(
      [],
      [item({ ...tone, reason: "first_take" })],
      NOW,
    );
    expect(unnamed[0]?.lines[0]?.text).toContain("a take from this session");
  });

  it("joins items with one reason, kind and date, counting a take once", () => {
    const line = only({
      inbox: [
        item({ take_index: 1 }),
        item({ take_index: 0 }),
        item({ take_index: 0 }),
      ],
    });
    expect(line.text).toBe(
      "Takes 1 and 2 are in temporary storage, waiting to be added.",
    );
    expect(deletedByLead(line)).toBe("Temporary copies deleted by");
    expect(only({ inbox: [item(), item()] }).text).toBe(
      "Take 1 is in temporary storage, waiting to be added.",
    );
    expect(
      only({
        inbox: [0, 1, 2].map((take_index) =>
          item({ take_index, reason: "refetch" }),
        ),
      }).text,
    ).toBe(
      "Takes 1, 2 and 3 are in temporary storage. They didn't download correctly, so they haven't been added.",
    );
    expect(
      inboxLines(
        person({
          inbox: [item(), item({ delete_by: "2027-01-03T12:00:00+00:00" })],
        }),
        NOW,
      ),
    ).toHaveLength(2);
  });

  it("says several held takes of a removed person in the plural", () => {
    const held = (take_index: number) =>
      item({ state: "needs_attention", reason: "past_removal", take_index });
    expect(only({ inbox: [held(1), held(0)] }).text).toBe(
      "Takes 1 and 2 are in temporary storage. They weren't added because with them the takes would run past what Ava had recorded when you removed them.",
    );
  });

  it("offers no next step for the host's own row and no link without a link button", () => {
    expect(
      only({ role: "host", inbox: [item({ reason: "other" })] }).next,
    ).toBe(null);
    expect(
      only({
        recovery_status: "received",
        missing_takes: [],
        inbox: [item({ reason: "other" })],
      }).next,
    ).toBe(KEEP);
  });

  it("puts attention first, then the soonest date, and drops past dates", () => {
    const lines = inboxLines(
      person({
        inbox: [
          item({ delete_by: "2026-12-25T00:00:00+00:00" }),
          item({ state: "needs_attention", reason: "other", take_index: 1 }),
          item({ delete_by: "2026-12-24T12:00:00+00:00", take_index: 1 }),
        ],
      }),
      NOW,
    );
    expect(lines.map((l) => l.attention)).toEqual([true, false]);
  });

  it("writes the date and time in the given zone", () => {
    expect(inboxDate("2027-01-09T14:05:00Z", "UTC")).toBe("Sat 9 Jan, 14:05");
    // Five past midnight is Saturday for one host and still Friday for another.
    expect(inboxDate("2027-01-09T00:05:00Z", "UTC")).toBe("Sat 9 Jan, 00:05");
    expect(inboxDate("2027-01-09T00:05:00Z", "America/New_York")).toBe(
      "Fri 8 Jan, 19:05",
    );
    expect(inboxDate("2027-03-28T01:30:00Z", "Europe/London")).toBe(
      "Sun 28 Mar, 02:30",
    );
    expect(inboxDate("2026-12-31T23:30:00Z", "Europe/Paris")).toBe(
      "Fri 1 Jan, 00:30",
    );
    expect(lastCheckedLine(LATER)).toBe(`Last checked ${inboxDate(LATER)}.`);
  });

  it("titles group rows by person, session, or when it was sent", () => {
    const rows = groupRows(
      [
        session({
          session_id: "s2",
          number: null,
          state: "open",
          participants: [person({ inbox: [item()] })],
        }),
        session({ name: "Pilot" }),
      ],
      [
        item({ session_id: "s1", reason: "unknown_session" }),
        item({
          session_id: null,
          state: "needs_attention",
          reason: "unmatched",
          kind: null,
          take_index: null,
        }),
      ],
      NOW,
    );
    expect(rows.map((row) => row.title)).toEqual([
      `Sent ${inboxDate("2026-12-24T09:12:00Z")} · 42:10 long`,
      "Ava, Session 3",
      `Pilot · Sent ${inboxDate("2026-12-24T09:12:00Z")} · 42:10 long`,
    ]);
    expect(rows[0]?.lines[0]?.next).toBe(
      "Ask your guests who sent it, and to keep their copy.",
    );
  });
});

describe("inboxModel copy", () => {
  it("keeps two unnamed recordings of one session apart", () => {
    const unverified = (sent_at: string) =>
      item({
        state: "needs_attention",
        reason: "unverified",
        kind: null,
        take_index: null,
        sent_at,
      });
    const rows = groupRows(
      [session()],
      [
        unverified("2026-12-24T09:12:00+00:00"),
        unverified("2026-12-24T11:30:00+00:00"),
      ],
      NOW,
    );

    expect(new Set(rows.map((row) => row.title)).size).toBe(2);
    for (const row of rows) {
      expect(row.title.startsWith("Session 3 · Sent ")).toBe(true);
    }
  });

  it("says an unchecked recording with no next step", () => {
    const rows = groupRows(
      [],
      [item({ reason: "unchecked", kind: null, take_index: null })],
      NOW,
    );

    expect(rows[0]?.lines[0]).toMatchObject({
      text: "A recording is in temporary storage. ShareCut couldn't check it because a take was recording.",
      next: null,
      attention: false,
    });
  });

  it("counts takes, not files, in the disk_full pronoun", () => {
    const full = (over: Partial<InboxItem>) =>
      item({ state: "needs_attention", reason: "disk_full", ...over });
    const tone = { kind: "room_tone" as const, take_index: null };

    expect(only({ inbox: [full({}), full({})] }).next).toBe(
      "Free up some space so it can be added.",
    );
    expect(only({ inbox: [full(tone), full(tone)] }).next).toBe(
      "Free up some space so it can be added.",
    );
    expect(only({ inbox: [full({}), full({ take_index: 1 })] }).next).toBe(
      "Free up some space so they can be added.",
    );
  });
});

describe("recoveryModel with temporary storage", () => {
  const attention = (over: Partial<InboxItem> = {}) =>
    item({ state: "needs_attention", reason: "other", ...over });

  it("leaves a take with an inbox line out of the detail", () => {
    expect(
      recoveryDetail(person({ inbox: [item()], absent_takes: [1] }), NOW),
    ).toBe("1 take not received yet.");
    expect(
      recoveryDetail(
        person({ held_takes: [1], inbox: [item({ take_index: 0 })] }),
        NOW,
      ),
    ).toBe(
      "1 take arrived but ShareCut hasn't finished adding it to the timeline.",
    );
    expect(
      recoveryDetail(person({ inbox: [item(), item({ take_index: 1 })] }), NOW),
    ).toBeNull();
    expect(
      recoveryDetail(person({ inbox: [], absent_takes: [0, 1] }), NOW),
    ).toBe("2 takes not received yet.");
  });

  it("keeps the link for a stored take beside one that needs attention", () => {
    const who = person({
      recovery_status: "needs_attention",
      missing_takes: [0],
      land_failed_takes: [1],
    });
    expect(canOfferLink(who, NOW)).toBe(false);
    expect(canOfferLink({ ...who, inbox: [item()] }, NOW)).toBe(true);
    expect(
      recoveryInstructions({ ...who, inbox: [item()] }, "u", NOW),
    ).toContain("your recording isn't saved in my project yet.");
  });

  it("shows a received-only session with an item without polling it", () => {
    const done = session({
      participants: [
        person({
          recovery_status: "received",
          missing_takes: [],
          inbox: [item({ delete_by: "2999-01-01T00:00:00Z" })],
        }),
      ],
    });
    const newer = session({
      session_id: "s2",
      participants: [person({ recovery_status: "received" })],
    });
    expect(endedSessionsToDisplay([done, newer], true, NOW)).toEqual([done]);
    expect(sessionsOwingAudio([done])).toEqual([]);
  });

  it("lights the badge and speaks once for new attention, never for unmatched", () => {
    const before = [session({ participants: [person()] })];
    const stored = attention();
    const after = [session({ participants: [person({ inbox: [stored] })] })];
    const unmatched = attention({ reason: "unmatched" });

    expect(countsForBadge(unmatched, null)).toBe(false);
    expect(anyNeedsAttention(before, [unmatched], NOW)).toBe(false);
    expect(anyNeedsAttention(after, [], NOW)).toBe(true);
    expect(recoveryEvents(before, before, [], [unmatched], NOW)).toEqual([]);
    expect(recoveryEvents(before, after, [], [], NOW)).toEqual([
      {
        kind: "needs_attention",
        sessionId: "s1",
        participantId: "p_ava",
        name: "Ava",
      },
    ]);
    expect(recoveryEvents(after, after, [], [], NOW)).toEqual([]);
    expect(
      recoveryEvents(before, after, [], [attention()], NOW).map((e) =>
        "name" in e ? e.name : null,
      ),
    ).toEqual([null]);
  });

  it("never lights the badge for an unreadable record that names no session", () => {
    const stored = attention({
      reason: "record_damaged",
      session_id: null,
      kind: null,
      take_index: null,
    });
    const before = [session({ participants: [person()] })];

    expect(countsForBadge(stored, null)).toBe(false);
    expect(anyNeedsAttention(before, [stored], NOW)).toBe(false);
    expect(recoveryEvents(before, before, [], [stored], NOW)).toEqual([]);
    expect(countsForBadge({ ...stored, session_id: "s1" }, null)).toBe(true);
  });

  it.each([null, 1])(
    "asks for audio a person owes as not recorded (take %s)",
    (take_index) => {
      const stored = attention({
        reason: "no_key",
        kind: take_index === null ? null : "take",
        take_index,
      });
      const who = person({
        recovery_status: "not_recorded",
        missing_takes: [],
        not_recorded_takes: [1],
        inbox: [stored],
      });

      expect(countsForBadge(stored, who)).toBe(true);
      expect(inboxLines(who, NOW)[0]?.attention).toBe(true);
      expect(shownStatus(who, NOW)).toBe("needs_attention");
    },
  );

  it.each(["no_key", "record_damaged"] as const)(
    "stops asking for %s audio once the person owes nothing it could be",
    (reason) => {
      const stored = attention({ reason, delete_by: LATER });
      const owing = person({ inbox: [stored] });
      const sent = person({
        recovery_status: "received",
        missing_takes: [],
        landed_takes: [0, 1],
        inbox: [stored],
      });
      const [line] = inboxLines(sent, NOW);

      expect(inboxLines(owing, NOW)[0]?.attention).toBe(true);
      expect(countsForBadge(stored, owing)).toBe(true);
      expect(line).toMatchObject({
        attention: false,
        usesLink: false,
        text: "A recording is in temporary storage, but this computer can't open it, so ShareCut can't tell if it's already in this episode.",
        next: "Check that Ava's takes are complete. If audio is missing, ask Ava to keep their copy and send it to you.",
      });
      expect(countsForBadge(stored, sent)).toBe(false);
      const after = [session({ participants: [sent] })];
      expect(anyNeedsAttention(after, [], NOW)).toBe(false);
      expect(
        recoveryEvents(
          [session({ participants: [person()] })],
          after,
          [],
          [],
          NOW,
        ).map((event) => event.kind),
      ).toEqual([]);
      expect(inboxLines({ ...sent, role: "host" }, NOW)[0]?.next).toBeNull();
    },
  );

  it("asks about a recording of an unknown take while anything is missing", () => {
    const stored = attention({
      reason: "no_key",
      kind: null,
      take_index: null,
    });

    expect(countsForBadge(stored, person())).toBe(true);
    expect(countsForBadge(stored, person({ missing_takes: [] }))).toBe(false);
  });

  it.each(["no_key", "record_damaged"] as const)(
    "words %s room tone as room tone, and asks for it until it is saved",
    (reason) => {
      const stored = attention({
        reason,
        kind: "room_tone",
        take_index: null,
        delete_by: LATER,
      });
      const done = person({
        recovery_status: "received",
        missing_takes: [],
        landed_takes: [0],
        inbox: [stored],
      });
      const saved = {
        ...done,
        room_tone: { state: "saved" as const, track_id: null },
      };

      expect(inboxLines(saved, NOW)[0]).toMatchObject({
        attention: false,
        usesLink: false,
        text: "Room tone is in temporary storage, but this computer can't open it, so ShareCut can't tell if it's already in this episode.",
        next: "Ask Ava to keep their copy and send it to you.",
      });
      expect(countsForBadge(stored, saved)).toBe(false);
      expect(inboxLines({ ...saved, role: "host" }, NOW)[0]?.next).toBeNull();

      expect(inboxLines(done, NOW)[0]).toMatchObject({
        attention: true,
        text: "Room tone is in temporary storage, but this computer can't open it.",
        next: "Ask Ava to keep their copy and send it to you.",
      });
      expect(countsForBadge(stored, done)).toBe(true);
    },
  );

  it("names nobody in the toast when nothing says whose it is", () => {
    expect(attentionCopy(null)).toBe(
      "A recording needs attention. Open Record to see it.",
    );
    expect(attentionCopy(null, true)).toBe("A recording needs attention.");
  });
});

describe("inboxModel for someone the host removed", () => {
  const gone = (inbox: InboxItem[]) => ({
    participant_id: "p_dara",
    display_name: "Dara",
    recorded_until: [],
    video: null,
    inbox,
  });
  const held = (over: Partial<InboxItem> = {}) =>
    item({ state: "needs_attention", reason: "past_removal", ...over });
  const removedSession = (state: "open" | "ended", inbox: InboxItem[]) =>
    session({
      state,
      participants: [],
      removed_people: [gone(inbox)],
    });

  it("asks them for their copy and never offers a recovery link", () => {
    for (const reason of ["past_removal", "other", "land_failed"] as const) {
      const [line] = removedInboxLines(gone([held({ reason })]), NOW);
      expect(line?.next).toBe(
        "Ask Dara to keep their copy and send it to you.",
      );
      expect(line?.usesLink).toBe(false);
    }
  });

  it("keeps a refused person's row in an open room, after the rows with lines", () => {
    const open = session({
      state: "open",
      participants: [],
      removed_people: [
        {
          ...gone([]),
          participant_id: "p_noor",
          display_name: "Noor",
          audio: "refused",
        },
        { ...gone([held()]), audio: "can_refuse" },
        { ...gone([]), participant_id: "p_sam", audio: "can_refuse" },
      ],
    });
    expect(
      groupRows([open], [], NOW).map((row) => [
        row.removed?.name,
        row.removed?.audio,
        row.lines.length,
      ]),
    ).toEqual([
      ["Dara", "can_refuse", 1],
      ["Noor", "refused", 0],
    ]);
  });

  it("says their room tone is added only with a take of theirs", () => {
    const [line] = removedInboxLines(
      gone([
        item({ reason: "first_take", kind: "room_tone", take_index: null }),
      ]),
      NOW,
    );
    expect(line?.text).toBe(
      "Room tone is in temporary storage. It's added only if a take of Dara's is added.",
    );
    expect(line?.next).toBeNull();
  });

  it("does not promise the room tone beside a take that was held", () => {
    const lines = removedInboxLines(
      gone([
        item({
          envelope_id: "bed",
          reason: "first_take",
          kind: "room_tone",
          take_index: null,
        }),
        held({ envelope_id: "take" }),
      ]),
      NOW,
    );
    expect(lines.map((line) => line.text)).toEqual([
      "Take 1 is in temporary storage. It wasn't added because with it the take would run past what Dara had recorded when you removed them.",
      "Room tone is in temporary storage. It's added only if a take of Dara's is added.",
    ]);
  });

  it("names their row in an open room and lights the badge for it", () => {
    const open = [removedSession("open", [held()])];
    expect(groupRows(open, [], NOW).map((row) => row.title)).toEqual([
      "Dara (removed), Session 3",
    ]);
    expect(anyNeedsAttention(open, [], NOW)).toBe(true);
  });

  it("keeps an ended session on the stage for their item", () => {
    const ended = removedSession("ended", [held()]);
    const later = session({ session_id: "s2", participants: [] });
    expect(endedSessionsToDisplay([ended, later], true, NOW)).toEqual([ended]);
  });
});
