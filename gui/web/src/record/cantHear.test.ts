import { describe, expect, it } from "vitest";
import {
  cantHearCopy,
  LIVE_KEYS_TEMPORARY_COPY,
  ROOM_ALERT_TEXT,
  roomAlertTitle,
  sortRoomAlerts,
  staleLinkCopy,
} from "../system/roomAlertModel";
import { recordParticipant, recordSnapshot } from "../test/fixtures";
import { roomAlerts } from "./roomAlerts";
import { cantHearGroups, cantHearIdGroups, roomPeople } from "./roomPeople";

const quiet = {
  state: "lobby" as const,
  captureHealth: null,
  keeperError: null,
  micLost: false,
  sinkError: null,
  uploadError: null,
  recoverable: false,
  monitorError: null,
  transportError: null,
  hydrateError: null,
  clipping: false,
  mutedSpeech: false,
};

const snapshot = recordSnapshot({
  participants: [
    recordParticipant({ participant_id: "p_host", role: "host" }),
    recordParticipant({ participant_id: "p_maya", display_name: "Maya" }),
    recordParticipant({ participant_id: "p_bo", display_name: "Bo" }),
    recordParticipant({
      participant_id: "p_rosa",
      display_name: "Rosa",
      role: "producer",
    }),
    recordParticipant({
      participant_id: "p_away",
      display_name: "Away",
      connected: false,
    }),
  ],
});

describe("people whose page can't hear the room (#6557)", () => {
  it("names them, says why and what the host does", () => {
    expect(cantHearCopy("unsupported", ["Maya"], true)).toBe(
      "Maya can't hear the room: their browser can't encrypt live audio. They can still record. Ask them to update it or switch to a current Chrome, Edge, Firefox or Safari.",
    );
    expect(cantHearCopy("unsupported", ["Maya", "Bo"], true)).toBe(
      "Maya and Bo can't hear the room: their browsers can't encrypt live audio. They can still record. Ask them to update or switch to a current Chrome, Edge, Firefox or Safari.",
    );
    // A producer only listens, so nothing about recording.
    expect(cantHearCopy("unsupported", ["Rosa"], false)).toBe(
      "Rosa can't hear the room: their browser can't encrypt live audio. Ask them to update it or switch to a current Chrome, Edge, Firefox or Safari.",
    );
    expect(cantHearCopy("no-link-keys", ["Maya"], true)).toBe(
      "Maya can't hear the room: their link is incomplete. Copy it from Invite and send it again.",
    );
    expect(cantHearCopy("no-link-keys", ["Maya", "Bo", "Ade"], true)).toBe(
      "Maya, Bo and Ade can't hear the room: their links are incomplete. Copy them from Invite and send them again.",
    );
  });

  it("says when someone's browser refused to encrypt once in the room", () => {
    expect(cantHearCopy("encrypt-failed", ["Maya"], true)).toBe(
      "Live audio or video with Maya stopped: their browser couldn't encrypt it. They can still record. Ask them to update it or switch to a current Chrome, Edge, Firefox or Safari.",
    );
    expect(cantHearCopy("encrypt-failed", ["Maya", "Bo"], true)).toBe(
      "Live audio or video with Maya and Bo stopped: their browsers couldn't encrypt it. They can still record. Ask them to update or switch to a current Chrome, Edge, Firefox or Safari.",
    );
    // A producer among them isn't recorded.
    expect(cantHearCopy("encrypt-failed", ["Maya", "Rosa"], false)).toBe(
      "Live audio or video with Maya and Rosa stopped: their browsers couldn't encrypt it. Ask them to update or switch to a current Chrome, Edge, Firefox or Safari.",
    );
  });

  it("groups them by reason, by name, leaving out the host and anyone not listed", () => {
    const people = roomPeople(snapshot, { youId: "p_host" });
    expect(
      cantHearGroups(people, {
        p_host: "unsupported",
        p_maya: "unsupported",
        p_rosa: "unsupported",
        p_bo: "no-link-keys",
        p_gone: "no-link-keys",
      }),
    ).toEqual([
      { reason: "no-link-keys", names: ["Bo"], recorded: true },
      { reason: "unsupported", names: ["Maya", "Rosa"], recorded: false },
    ]);
    expect(
      cantHearGroups(people, {
        p_maya: "encrypt-failed",
        p_rosa: "encrypt-failed",
        p_bo: "unsupported",
      }),
    ).toEqual([
      { reason: "unsupported", names: ["Bo"], recorded: true },
      { reason: "encrypt-failed", names: ["Maya", "Rosa"], recorded: false },
    ]);
    expect(cantHearGroups(people, {})).toEqual([]);
    expect(cantHearIdGroups({ p_maya: "unsupported" })).toEqual([
      { reason: "unsupported", names: ["p_maya"], recorded: true },
    ]);
  });

  it("marks their tile while it is live, and only the host's view", () => {
    const people = roomPeople(snapshot, {
      youId: "p_host",
      peerCantHear: {
        p_maya: "unsupported",
        p_bo: "no-link-keys",
        p_away: "unsupported",
        p_host: "unsupported",
      },
    });
    expect(
      people
        .filter((person) => person.cantHear)
        .map((person) => [person.person.name, person.cantHear]),
    ).toEqual([
      ["Maya", "unsupported"],
      ["Bo", "no-link-keys"],
    ]);
  });

  it("is a row per reason that needs the host, after a stale link and above the host's own keys row", () => {
    expect(roomAlerts({ ...quiet, cantHear: [] })).toEqual([]);
    const alerts = roomAlerts({
      ...quiet,
      monitorError: LIVE_KEYS_TEMPORARY_COPY,
      staleLinks: ["Ade"],
      cantHear: [
        { reason: "no-link-keys", names: ["Bo"], recorded: true },
        { reason: "unsupported", names: ["Maya"], recorded: true },
        { reason: "encrypt-failed", names: ["Rosa"], recorded: false },
      ],
    });
    const { top, rest } = sortRoomAlerts(alerts);
    expect(
      [top, ...rest].map((alert) => alert && roomAlertTitle(alert)),
    ).toEqual([
      staleLinkCopy(["Ade"]),
      cantHearCopy("no-link-keys", ["Bo"], true),
      cantHearCopy("unsupported", ["Maya"], true),
      cantHearCopy("encrypt-failed", ["Rosa"], false),
      LIVE_KEYS_TEMPORARY_COPY,
    ]);
    expect(ROOM_ALERT_TEXT["guest-cant-hear"].state).toBe("needs-you");
    expect(rest[0]?.subject).toBe("no-link-keys");
  });
});
