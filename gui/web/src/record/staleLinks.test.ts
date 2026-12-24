import { describe, expect, it } from "vitest";
import {
  LIVE_KEYS_TEMPORARY_COPY,
  ROOM_ALERT_TEXT,
  roomAlertTitle,
  sortRoomAlerts,
  staleLinkCopy,
} from "../system/roomAlertModel";
import { recordParticipant, recordSnapshot } from "../test/fixtures";
import { roomAlerts } from "./roomAlerts";
import { roomPeople, staleLinkNames } from "./roomPeople";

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

describe("guests whose link is out of date (#6557)", () => {
  it("names them and says what the host does", () => {
    expect(staleLinkCopy(["Maya"])).toBe(
      "Maya can't hear the room: their link is out of date. Copy it from Invite and send it again.",
    );
    expect(staleLinkCopy(["Maya", "Bo", "Ade"])).toBe(
      "Maya, Bo and Ade can't hear the room: their links are out of date. Copy them from Invite and send them again.",
    );
    expect(staleLinkCopy(["Maya", "Bo", "Ade", "Cy", "Di"])).toMatch(
      /^Maya, Bo and 3 others can't hear the room/,
    );
  });

  it("finds their names whether or not their tile is live", () => {
    const people = roomPeople(
      recordSnapshot({
        participants: [
          recordParticipant({ participant_id: "p_host", role: "host" }),
          recordParticipant({ participant_id: "p_maya", display_name: "Maya" }),
          recordParticipant({
            participant_id: "p_bo",
            display_name: "Bo",
            consented: null,
          }),
        ],
      }),
      { youId: "p_host" },
    );
    expect(
      staleLinkNames(people, ["p_host", "p_bo", "p_maya", "p_gone"]),
    ).toEqual(["Maya", "Bo"]);
    expect(staleLinkNames(people, [])).toEqual([]);
  });

  it("is a row that needs the host, ranked above the host's own keys row", () => {
    expect(roomAlerts({ ...quiet, staleLinks: [] })).toEqual([]);
    const alerts = roomAlerts({
      ...quiet,
      monitorError: LIVE_KEYS_TEMPORARY_COPY,
      staleLinks: ["Maya"],
    });
    const { top, rest } = sortRoomAlerts(alerts);
    expect(
      [top, ...rest].map((alert) => alert && roomAlertTitle(alert)),
    ).toEqual([staleLinkCopy(["Maya"]), LIVE_KEYS_TEMPORARY_COPY]);
    expect(top && ROOM_ALERT_TEXT[top.kind].state).toBe("needs-you");
  });
});
