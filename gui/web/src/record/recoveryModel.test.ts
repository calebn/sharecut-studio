import { describe, expect, it } from "vitest";
import { first } from "../test/at";
import {
  anyNeedsAttention,
  attentionCopy,
  canOfferLink,
  conflictCause,
  endedSessionsToDisplay,
  isPlacementConflict,
  LATE_PLACEMENT_NOTE,
  owesAudio,
  RECOVERY_LABEL,
  receivedCopy,
  recoveryDetail,
  recoveryEvents,
  recoveryInstructions,
  sessionsOwingAudio,
  showsRecoveryStatus,
} from "./recoveryModel";
import type { RecordSessionParticipant, RecordSessionSummary } from "./types";

const person = (
  over: Partial<RecordSessionParticipant> = {},
): RecordSessionParticipant => ({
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
});

const session = (
  id: string,
  over: Partial<RecordSessionSummary> = {},
): RecordSessionSummary => ({
  session_id: id,
  number: 1,
  planned_number: 1,
  name: null,
  state: "ended",
  target_kind: "end",
  takes: [{ take_index: 0, recording_ms: 60_000 }],
  participants: [person()],
  landed: true,
  ended_at: "2026-12-01T12:00:00Z",
  ...over,
});

describe("recoveryModel", () => {
  it("maps every recovery status to its plain-language label", () => {
    expect(RECOVERY_LABEL).toEqual({
      incomplete: "Incomplete",
      sending: "Sending",
      received: "Received",
      needs_attention: "Needs attention",
    });
  });

  it("hides recovery status for producers with no takes and shows it for recorded or non-received people", () => {
    expect(
      showsRecoveryStatus(
        person({
          role: "producer",
          landed_takes: [],
          recovery_status: "received",
        }),
      ),
    ).toBe(false);
    expect(showsRecoveryStatus(person({ landed_takes: [0] }))).toBe(true);
    expect(
      showsRecoveryStatus(
        person({ landed_takes: [], recovery_status: "incomplete" }),
      ),
    ).toBe(true);
  });

  it("offers recovery links only to incomplete or sending guests", () => {
    expect(canOfferLink(person({ recovery_status: "incomplete" }))).toBe(true);
    expect(canOfferLink(person({ recovery_status: "sending" }))).toBe(true);
    expect(canOfferLink(person({ recovery_status: "received" }))).toBe(false);
    expect(canOfferLink(person({ recovery_status: "needs_attention" }))).toBe(
      false,
    );
    expect(
      canOfferLink(person({ role: "host", recovery_status: "incomplete" })),
    ).toBe(false);
    expect(
      canOfferLink(person({ role: "producer", recovery_status: "incomplete" })),
    ).toBe(false);
  });

  it("keeps ended sessions owing audio visible even after a newer session opens or ends", () => {
    const s1 = session("s1", {
      number: 1,
      participants: [
        person({
          recovery_status: "incomplete",
          missing_takes: [0],
          landed_takes: [],
        }),
      ],
    });
    const s2Ended = session("s2", { number: 2 });
    const s3Open = session("s3", {
      state: "open",
      number: null,
      planned_number: 3,
    });

    expect(owesAudio(first(s1.participants))).toBe(true);
    expect(
      sessionsOwingAudio([s1, s2Ended, s3Open]).map((s) => s.session_id),
    ).toEqual(["s1"]);
    expect(
      endedSessionsToDisplay([s1, s2Ended], false).map((s) => s.session_id),
    ).toEqual(["s1", "s2"]);
    expect(
      endedSessionsToDisplay([s1, s2Ended, s3Open], true).map(
        (s) => s.session_id,
      ),
    ).toEqual(["s1"]);
    expect(
      endedSessionsToDisplay([s2Ended, s3Open], true).map((s) => s.session_id),
    ).toEqual([]);
  });

  it("formats recovery details, conflict causes, placement guidance, and ready-to-send instructions", () => {
    expect(
      recoveryDetail(
        person({ recovery_status: "incomplete", missing_takes: [0, 1] }),
      ),
    ).toBe("2 takes not received yet.");
    expect(
      recoveryDetail(
        person({ recovery_status: "sending", missing_takes: [0] }),
      ),
    ).toContain("stay open");
    expect(recoveryDetail(person({ recovery_status: "received" }))).toBeNull();

    const partial = person({
      recovery_status: "needs_attention",
      conflict_reason: "partial_already_placed",
    });
    expect(isPlacementConflict(partial)).toBe(true);
    expect(conflictCause(partial)).toContain("already on the timeline");

    const closed = person({
      recovery_status: "needs_attention",
      conflict_reason: "suggestion_closed",
    });
    expect(isPlacementConflict(closed)).toBe(true);
    expect(conflictCause(closed)).toContain("already accepted or skipped");

    expect(LATE_PLACEMENT_NOTE).toContain("original timeline position");

    const msg = recoveryInstructions(
      "Ava",
      "https://share.example.test/rec/abc",
    );
    expect(msg).toContain("https://share.example.test/rec/abc");
    expect(msg).toContain("same browser");
    expect(msg).toContain("same device");
    expect(msg).toContain("keep the page open");
  });

  it("detects received and needs_attention transitions without double-firing on conflict resolution", () => {
    const before = [
      session("s1", {
        participants: [
          person({
            participant_id: "p_ava",
            display_name: "Ava",
            recovery_status: "sending",
            missing_takes: [0],
            landed_takes: [],
          }),
          person({
            participant_id: "p_ben",
            display_name: "Ben",
            recovery_status: "incomplete",
            missing_takes: [0],
            landed_takes: [],
          }),
          person({
            participant_id: "p_cal",
            display_name: "Cal",
            recovery_status: "needs_attention",
            land_failed_takes: [0],
            conflict_reason: "partial_already_placed",
          }),
        ],
      }),
    ];
    const after = [
      session("s1", {
        participants: [
          person({
            participant_id: "p_ava",
            display_name: "Ava",
            recovery_status: "received",
          }),
          person({
            participant_id: "p_ben",
            display_name: "Ben",
            recovery_status: "needs_attention",
            land_failed_takes: [0],
            conflict_reason: "partial_already_placed",
          }),
          person({
            participant_id: "p_cal",
            display_name: "Cal",
            recovery_status: "received",
          }),
        ],
      }),
    ];
    expect(recoveryEvents(before, after)).toEqual([
      {
        kind: "received",
        sessionId: "s1",
        participantId: "p_ava",
        name: "Ava",
      },
      {
        kind: "needs_attention",
        sessionId: "s1",
        participantId: "p_ben",
        name: "Ben",
      },
    ]);
    expect(receivedCopy("Ava")).toBe("Recording received from Ava.");
    expect(attentionCopy("Ben", false)).toBe(
      "Recording from Ben needs attention. Open Record to review it.",
    );
    expect(attentionCopy("Ben", true)).toBe(
      "Recording from Ben needs attention.",
    );
    expect(anyNeedsAttention(after)).toBe(true);
    expect(anyNeedsAttention([session("s2")])).toBe(false);
  });
});
