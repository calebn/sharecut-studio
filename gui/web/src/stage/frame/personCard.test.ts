import { describe, expect, it } from "vitest";
import { personIdentitiesOf, unknownPerson } from "../../presence/personNames";
import { sessionClient } from "../../test/fixtures";
import type { SessionClient } from "../../types/session";
import {
  cardLabel,
  cardWhere,
  type PresenceViewer,
  personCard,
} from "./personCard";

const VIEWER: PresenceViewer = {
  stage: "edit",
  durationSec: 3600,
  caps: { guestShare: false, breakpoint: "desktop", role: "host" },
};

function guest(
  id: string,
  joined: number,
  linkRole?: "viewer" | "commenter" | "editor",
  extra: Partial<SessionClient> = {},
): SessionClient {
  return sessionClient({
    client_id: id,
    label: "Guest",
    seat: { base: "Guest", n: joined },
    access: { kind: "guest", ...(linkRole ? { link_role: linkRole } : {}) },
    meta: {
      display_name: "Guest",
      color_index: 1,
      ui: { tab: "impact" },
      transport: { playhead_sec: 23 * 60 + 14, playing: false, rate: 1 },
    },
    ...extra,
  });
}

const THREE = [
  guest("g1", 1, "editor"),
  guest("g2", 2, "viewer"),
  guest("g3", 3, "commenter"),
];

function card(id: string, following: string | null = null) {
  const people = personIdentitiesOf(THREE);
  const client = THREE.find((c) => c.client_id === id) as SessionClient;
  return personCard(client, people, VIEWER, following);
}

describe("personCard", () => {
  it("shows the link role of each guest, not the transport role", () => {
    expect(THREE.map((c) => card(c.client_id).roleLabel)).toEqual([
      "Editor",
      "Viewer",
      "Commenter",
    ]);
  });

  it("writes the card line with the role, stage and time", () => {
    expect(cardWhere(card("g3"))).toBe("Commenter · Review · 23:14");
  });

  it("names the face for a screen reader without the middot", () => {
    const g3 = card("g3");
    expect(g3.name).toBe("Guest ·3");
    expect(g3.srName).toBe("Guest 3");
    expect(cardLabel(g3)).toBe("Guest 3, Commenter, Review, 23:14");
  });

  it("names who someone follows the same two ways", () => {
    const follower = guest("g4", 4, "viewer", {
      meta: { display_name: "Guest", color_index: 2, following: "g2" },
    });
    const people = personIdentitiesOf([...THREE, follower]);
    const c = personCard(follower, people, VIEWER, null);
    expect(cardWhere(c)).toBe("Viewer · Following Guest ·2");
    expect(cardLabel(c)).toBe("Guest 4, Viewer, Following Guest 2");
  });

  it("leaves the role word out when the server sent no access", () => {
    const old = sessionClient({
      client_id: "old",
      role: "viewer",
      meta: { display_name: "Ada", color_index: 1 },
    });
    const c = personCard(old, personIdentitiesOf([old]), undefined, null);
    expect(c.roleLabel).toBeNull();
    expect(cardWhere(c)).toBe("");
    expect(cardLabel(c)).toBe("Ada");
  });

  it("calls a host Host and an assistant an AI assistant", () => {
    const host = sessionClient({
      client_id: "h",
      access: { kind: "host" },
      meta: { display_name: "Caleb", color_index: 1 },
    });
    const bot = sessionClient({
      client_id: "b",
      role: "agent",
      access: { kind: "agent" },
      meta: { display_name: "Agent", color_index: 2 },
    });
    const people = personIdentitiesOf([host, bot]);
    expect(personCard(host, people, undefined, null).roleLabel).toBe("Host");
    const robot = personCard(bot, people, undefined, null);
    expect(robot.roleLabel).toBe("AI assistant");
    expect(robot.agent).toBe(true);
  });

  it("leaves out a role word that repeats the name", () => {
    const plain = guest("g5", 5);
    const people = personIdentitiesOf([plain]);
    const c = personCard(plain, people, VIEWER, null);
    expect(c.roleLabel).toBeNull();
    expect(c.roleId).toBe("guest");
    expect(cardWhere(c)).toBe("Review · 23:14");
    expect(cardLabel(c)).toBe("Guest 5, Review, 23:14");
  });

  it("says someone, never a client id, when the leader has left", () => {
    const rider = guest("g4", 4, "viewer", {
      meta: {
        display_name: "Guest",
        color_index: 2,
        following: "guest-gone-tab",
      },
    });
    const c = personCard(rider, personIdentitiesOf([rider]), VIEWER, null);
    expect(cardWhere(c)).toBe("Viewer · Following someone");
    expect(cardLabel(c)).toBe("Guest 4, Viewer, Following someone");
    expect(`${c.parts.join()}${c.srParts.join()}`).not.toContain("guest-");
  });

  it("names a departed leader by the stored identity when one is given", () => {
    const rider = guest("g4", 4, "viewer", {
      meta: {
        display_name: "Guest",
        color_index: 2,
        following: "guest-gone-tab",
      },
    });
    const departed = {
      ...unknownPerson("guest-gone-tab"),
      name: "Guest ·3",
      srName: "Guest 3",
    };
    const c = personCard(
      rider,
      personIdentitiesOf([rider]),
      VIEWER,
      null,
      departed,
    );
    expect(cardWhere(c)).toBe("Viewer · Following Guest ·3");
    expect(cardLabel(c)).toBe("Guest 4, Viewer, Following Guest 3");
  });

  it("never shows the client id of a person the identity map lacks", () => {
    const stray = guest("guest-lost-tab", 1);
    const c = personCard(stray, new Map(), VIEWER, null);
    expect([c.name, c.srName]).toEqual(["Someone", "Someone"]);
  });

  it("marks the card being followed", () => {
    expect(card("g2", "g2").following).toBe(true);
    expect(card("g2", "g3").following).toBe(false);
  });
});
