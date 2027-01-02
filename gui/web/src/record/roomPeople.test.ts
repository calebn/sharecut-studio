import { describe, expect, it } from "vitest";
import { recordParticipant, recordSnapshot } from "../test/fixtures";
import { roomPeople } from "./roomPeople";
import type { RecordParticipant } from "./types";

const host = recordParticipant({
  participant_id: "p_host",
  role: "host",
  display_name: "Hana",
  headphones_ack: false,
});
const maya = recordParticipant({
  participant_id: "p_maya",
  display_name: "Maya",
  headphones_ack: false,
});
const bo = recordParticipant({ participant_id: "p_bo", display_name: "Bo" });

const flagged = (
  participants: RecordParticipant[],
  options: Parameters<typeof roomPeople>[1],
) =>
  roomPeople(recordSnapshot({ participants }), options)
    .filter((person) => person.notWearingHeadphones)
    .map((person) => person.person.name);

describe("roomPeople with no you", () => {
  it("marks nobody as you when the viewer has no participant yet", () => {
    const people = roomPeople(recordSnapshot({ participants: [host, maya] }), {
      youId: null,
    });
    expect(people.map((person) => Boolean(person.you))).toEqual([false, false]);
    expect(people.map((person) => person.connection)).toEqual([
      undefined,
      undefined,
    ]);
  });
});

describe("roomPeople not wearing headphones", () => {
  it("marks a consented guest who said no, for the host", () => {
    expect(
      flagged([host, maya, bo], { youId: null, seesHeadphones: true }),
    ).toEqual(["Maya"]);
  });

  it("clears when the guest says they are wearing them", () => {
    const wearing = { ...maya, headphones_ack: true };
    expect(
      flagged([host, wearing], { youId: null, seesHeadphones: true }),
    ).toEqual([]);
  });

  it("shows nobody else's answer to another guest", () => {
    expect(flagged([host, maya, bo], { youId: "p_bo" })).toEqual([]);
  });

  it("shows a guest their own marker", () => {
    expect(flagged([host, maya, bo], { youId: "p_maya" })).toEqual(["Maya"]);
  });

  it("puts no marker before the guest has consented", () => {
    const joining = { ...maya, consented: null };
    expect(
      flagged([host, joining], { youId: null, seesHeadphones: true }),
    ).toEqual([]);
    expect(flagged([host, joining], { youId: "p_maya" })).toEqual([]);
  });

  it("puts no marker on a guest who left or declined", () => {
    const left = { ...maya, connected: false };
    const declined = { ...bo, headphones_ack: false, consented: false };
    expect(
      flagged([host, left, declined], { youId: null, seesHeadphones: true }),
    ).toEqual([]);
  });

  it("never marks the host or a producer", () => {
    const producer = recordParticipant({
      participant_id: "p_prod",
      role: "producer",
      display_name: "Rosa",
      headphones_ack: false,
    });
    expect(
      flagged([host, producer], { youId: null, seesHeadphones: true }),
    ).toEqual([]);
    expect(flagged([host, producer], { youId: "p_host" })).toEqual([]);
  });
});

describe("roomPeople reconnecting", () => {
  it("shows a held guest as a lost connection, and nobody else", () => {
    const held = { ...maya, reconnecting_since_wall_ms: 1_000 };
    const people = roomPeople(
      recordSnapshot({ participants: [host, held, bo] }),
      { youId: "p_host" },
    );
    expect(people.map((person) => person.connection)).toEqual([
      "good",
      "lost",
      undefined,
    ]);
    expect(people[1]?.presence).toBe("live");
  });

  it("shows Left, not lost, once the hold has ended", () => {
    const gone = { ...maya, connected: false, reconnecting_since_wall_ms: 1 };
    const [, person] = roomPeople(
      recordSnapshot({ participants: [host, gone] }),
      { youId: "p_host" },
    );
    expect(person?.presence).toBe("left");
    expect(person?.connection).toBeUndefined();
  });
});

describe("roomPeople for a device that can't record", () => {
  it("marks a consent-pending guest whose storage is blocked, and no one else", () => {
    const blocked = recordParticipant({
      participant_id: "p_ava",
      display_name: "Ava",
      consented: null,
      storage_blocked: true,
    });
    const pending = recordParticipant({
      participant_id: "p_jo",
      display_name: "Jo",
      consented: null,
    });
    const blockedProducer = recordParticipant({
      participant_id: "p_pro",
      role: "producer",
      display_name: "Pat",
      consented: null,
      storage_blocked: true,
    });
    const people = roomPeople(
      recordSnapshot({
        state: "lobby",
        participants: [host, blocked, pending, blockedProducer],
      }),
      { youId: "p_host" },
    );
    expect(people.map((person) => person.presence)).toEqual([
      "live",
      "cantRecord",
      "joining",
      "live",
    ]);
  });

  it("keeps a blocked guest who chose Not now marked while they are here", () => {
    const declined = (participant_id: string, connected: boolean) =>
      recordParticipant({
        participant_id,
        display_name: participant_id,
        consented: false,
        connected,
        storage_blocked: true,
      });
    const joined = recordParticipant({
      participant_id: "p_joined",
      display_name: "Jo",
      consented: true,
      storage_blocked: true,
    });
    const people = roomPeople(
      recordSnapshot({
        participants: [
          host,
          declined("p_here", true),
          declined("p_gone", false),
          joined,
        ],
      }),
      { youId: "p_host" },
    );
    expect(people.map((person) => person.presence)).toEqual([
      "live",
      "cantRecord",
      "declined",
      "live",
    ]);
  });
});

describe("roomPeople with two people of one name", () => {
  const first = recordParticipant({ participant_id: "a", display_name: "Ava" });
  const second = recordParticipant({
    participant_id: "b",
    display_name: "Ava",
    display_label: "Ava (2)",
  });

  it("names each by the label the server gave them", () => {
    const people = roomPeople(
      recordSnapshot({ participants: [first, second] }),
      { youId: "b" },
    );
    expect(people.map((person) => person.person.name)).toEqual([
      "Ava",
      "Ava (2)",
    ]);
  });

  it("marks only the number the server added", () => {
    const typed = recordParticipant({
      participant_id: "c",
      display_name: "Ava (1990)",
    });
    const people = roomPeople(
      recordSnapshot({ participants: [first, second, typed] }),
      { youId: "b" },
    );
    expect(people.map((person) => person.person.number)).toEqual([
      undefined,
      "(2)",
      undefined,
    ]);
  });
});

describe("roomPeople whose link is out of date (#6557)", () => {
  it("marks the live guests the host's monitor names, never you or someone away", () => {
    const away = recordParticipant({
      participant_id: "p_away",
      display_name: "Ade",
      connected: false,
    });
    const people = roomPeople(
      recordSnapshot({ participants: [host, maya, bo, away] }),
      { youId: "p_host", peerStaleLinks: ["p_maya", "p_host", "p_away"] },
    );
    expect(
      people.filter((person) => person.staleLink).map((p) => p.person.name),
    ).toEqual(["Maya"]);
  });
});

describe("roomPeople when a guest needs Finish saving", () => {
  it("marks connected guests with recovery_pending as needs-finish in a stopped room", () => {
    const recovering = recordParticipant({
      participant_id: "p_ava",
      display_name: "Ava",
      connected: true,
      recovery_pending: true,
    });
    const offline = recordParticipant({
      participant_id: "p_off",
      display_name: "Bo",
      connected: false,
      recovery_pending: true,
    });
    const stopped = roomPeople(
      recordSnapshot({
        state: "stopped",
        participants: [host, recovering, offline],
      }),
      { youId: "p_host" },
    );
    expect(stopped.map((person) => person.saving)).toEqual([
      null,
      "needs-finish",
      null,
    ]);
    const recording = roomPeople(
      recordSnapshot({
        state: "recording",
        participants: [host, recovering],
      }),
      { youId: "p_host" },
    );
    expect(recording[1]?.saving).toBeNull();
  });
});
