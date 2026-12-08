import { beforeEach, describe, expect, it } from "vitest";
import { selectPersonIdentities } from "../presence/personIdentity";
import { minimalProject, sessionClient } from "../test/fixtures";
import type { SessionClient } from "../types/session";
import { useDawStore } from "./dawStore";

function guest(id: string, joined: number, linkRole = "viewer"): SessionClient {
  return sessionClient({
    client_id: id,
    label: "Guest",
    seat: { base: "Guest", n: joined },
    access: {
      kind: "guest",
      link_role: linkRole as "viewer" | "commenter" | "editor",
    },
    meta: { display_name: "Guest", color_index: 1 },
  });
}

const G1 = guest("g1", 1, "editor");
const G2 = guest("g2", 2);
const G3 = guest("g3", 3);
const THREE = [G1, G2, G3];

describe("presenceSlice follow announcements", () => {
  beforeEach(() => {
    useDawStore.getState().hydrate("/tmp/ep.project.json", minimalProject());
    useDawStore.getState().setSessionClients(THREE, 1);
  });

  it("announces the follow with the name a screen reader gets from the card", () => {
    useDawStore.getState().startFollow("g3");
    const card = selectPersonIdentities(useDawStore.getState()).get("g3");
    expect(card?.srName).toBe("Guest 3");
    expect(useDawStore.getState().statusAnnouncement).toBe("Following Guest 3");
    expect(useDawStore.getState().feedbackToast).toBeNull();
  });

  it("tells two clients both called Guest apart", () => {
    useDawStore.getState().startFollow("g2");
    expect(useDawStore.getState().statusAnnouncement).toBe("Following Guest 2");
    useDawStore.getState().stopFollow("local");
    useDawStore.getState().startFollow("g1");
    expect(useDawStore.getState().statusAnnouncement).toBe("Following Guest");
  });

  it("says who left even after the roster no longer has them", () => {
    useDawStore.getState().startFollow("g3");
    useDawStore.getState().setSessionClients([G1, G2], 2);
    useDawStore.getState().stopFollow("left");
    expect(useDawStore.getState().statusAnnouncement).toBe("Guest 3 left");
    expect(useDawStore.getState().followingClientId).toBeNull();
  });

  it("keeps Stopped following for a local stop", () => {
    useDawStore.getState().startFollow("g2");
    useDawStore.getState().stopFollow("local");
    expect(useDawStore.getState().statusAnnouncement).toBe("Stopped following");
  });
});

describe("presenceSlice roster identities", () => {
  beforeEach(() => {
    useDawStore.getState().hydrate("/tmp/ep.project.json", minimalProject());
  });

  it("draws the numbers the server sent, whatever the client saw before", () => {
    const store = useDawStore.getState();
    store.setSessionClients(THREE, 1);
    store.setSessionClients([G1, G3], 2);
    const names = () =>
      [...selectPersonIdentities(useDawStore.getState()).values()].map(
        (p) => p.name,
      );
    expect(names()).toEqual(["Guest", "Guest ·3"]);
    store.setSessionClients([G1, G3, guest("g0", 2)], 3);
    expect(selectPersonIdentities(useDawStore.getState()).get("g0")?.name).toBe(
      "Guest ·2",
    );
    store.applyPresenceDelta("g3", { label: "Guest" }, 3);
    expect(selectPersonIdentities(useDawStore.getState()).get("g3")?.name).toBe(
      "Guest ·3",
    );
  });

  it("follows a seat change that arrives in a delta", () => {
    const store = useDawStore.getState();
    store.setSessionClients(THREE, 1);
    store.applyPresenceDelta("g3", { seat: { base: "Guest", n: 4 } }, 1);
    expect(selectPersonIdentities(useDawStore.getState()).get("g3")?.name).toBe(
      "Guest ·4",
    );
  });

  it("refuses to follow a client the roster does not hold", () => {
    const store = useDawStore.getState();
    store.setSessionClients(THREE, 1);
    store.startFollow("guest-gone-tab");
    const state = useDawStore.getState();
    expect(state.followingClientId).toBeNull();
    expect(state.statusAnnouncement ?? "").not.toContain("guest-gone");
  });

  it("resets with the project", () => {
    useDawStore.getState().setSessionClients(THREE, 1);
    useDawStore.getState().hydrate("/tmp/other.project.json", minimalProject());
    expect(useDawStore.getState().followingSrName).toBeNull();
  });
});
