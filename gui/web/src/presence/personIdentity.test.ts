import { readFileSync } from "node:fs";
import { join } from "node:path";
import { renderHook } from "@testing-library/react";
import { beforeEach, describe, expect, it } from "vitest";
import { useDawStore } from "../state/dawStore";
import { sessionClient, sessionRoster } from "../test/fixtures";
import { SRC_ROOT } from "../test/sourceFiles";
import type { SessionClient } from "../types/session";
import {
  identityOf,
  selectPersonIdentities,
  usePersonIdentity,
} from "./personIdentity";
import { personIdentitiesOf } from "./personNames";

const namesFixture = JSON.parse(
  readFileSync(
    join(SRC_ROOT, "../../../tests/fixtures/person_names.json"),
    "utf8",
  ),
) as {
  bases: {
    client_id: string;
    label: string | null;
    display_name: string | null;
    base: string;
  }[];
  rosters: {
    clients: { client_id: string; base: string; n: number }[];
    names: Record<string, string>;
    srNames: Record<string, string>;
  }[];
};

function namesOf(map: ReadonlyMap<string, { name: string }>) {
  return Object.fromEntries(
    [...map.entries()]
      .map(([id, p]) => [id, p.name] as const)
      .sort(([a], [b]) => a.localeCompare(b)),
  );
}

function guest(
  id: string,
  n: number | null,
  linkRole?: "viewer" | "commenter" | "editor",
  name = "Guest",
): SessionClient {
  return sessionClient({
    client_id: id,
    role: "viewer",
    label: name,
    seat: n === null ? undefined : { base: name, n },
    access: { kind: "guest", ...(linkRole ? { link_role: linkRole } : {}) },
    meta: { display_name: name, color_index: 1 },
  });
}

describe("personIdentity", () => {
  it("draws the server's seat: bare name for 1, a middot number after", () => {
    const people = personIdentitiesOf([
      guest("guest-a-1", 1, "editor"),
      guest("guest-b-1", 2, "commenter"),
      guest("guest-c-1", 3, "viewer"),
    ]);
    expect(
      ["guest-a-1", "guest-b-1", "guest-c-1"].map((id) => {
        const p = people.get(id);
        return [p?.name, p?.srName, p?.roleId, p?.roleLabel];
      }),
    ).toEqual([
      ["Guest", "Guest", "editor", "Editor"],
      ["Guest ·2", "Guest 2", "commenter", "Commenter"],
      ["Guest ·3", "Guest 3", "viewer", "Viewer"],
    ]);
  });

  it("names every person identically for two viewers holding the same roster", () => {
    const roster = [
      guest("guest-a-1", 2, "viewer"),
      guest("guest-a-3", 3, "viewer"),
      guest("guest-a-9", 1, "viewer"),
    ];
    const hostView = personIdentitiesOf(roster, "guest-a-1");
    const lateJoinerView = personIdentitiesOf([...roster].reverse());
    expect(namesOf(lateJoinerView)).toEqual(namesOf(hostView));
    expect(hostView.get("guest-a-9")?.name).toBe("Guest");
  });

  it.each(namesFixture.bases)(
    "draws the shared fixture base for $client_id $label $display_name",
    ({ client_id, label, display_name, base }) => {
      const client = sessionClient({
        client_id,
        label: label ?? undefined,
        meta: { display_name, color_index: 1 },
      });
      expect(personIdentitiesOf([client]).get(client_id)?.name).toBe(base);
    },
  );

  it.each(namesFixture.rosters)(
    "matches the shared server fixture",
    (roster) => {
      const people = personIdentitiesOf(
        roster.clients.map((c) =>
          sessionClient({
            client_id: c.client_id,
            label: c.base,
            seat: { base: c.base, n: c.n },
          }),
        ),
      );
      const names = Object.fromEntries(
        [...people.entries()].map(([id, p]) => [id, p.name]),
      );
      const srNames = Object.fromEntries(
        [...people.entries()].map(([id, p]) => [id, p.srName]),
      );
      expect(names).toEqual(roster.names);
      expect(srNames).toEqual(roster.srNames);
    },
  );

  it("falls back deterministically for a client without a seat, whatever the arrival order", () => {
    const seated = guest("guest-a-5", 1);
    const loose = [
      guest("guest-a-3", null),
      guest("guest-a-2", null),
      guest("guest-a-4", 1),
    ];
    const forward = personIdentitiesOf([seated, ...loose]);
    const backward = personIdentitiesOf([...loose, seated].reverse());
    expect(namesOf(forward)).toEqual(namesOf(backward));
    expect(new Set([...forward.values()].map((p) => p.name)).size).toBe(4);
  });

  it("re-numbers the later client id when two clients claim one seat", () => {
    const people = personIdentitiesOf([
      guest("guest-a-b", 1),
      guest("guest-a-a", 1),
    ]);
    expect([
      people.get("guest-a-a")?.name,
      people.get("guest-a-b")?.name,
    ]).toEqual(["Guest", "Guest ·2"]);
  });

  it("ignores a malformed seat", () => {
    const bad = sessionClient({
      client_id: "x",
      label: "Ada",
      meta: {},
      seat: { base: "", n: 0 },
    });
    expect(personIdentitiesOf([bad]).get("x")?.name).toBe("Ada");
  });

  it("names a link guest with no stripped role just Guest and says no role word", () => {
    const person = personIdentitiesOf([guest("guest-a-1", 1)]).get("guest-a-1");
    expect([person?.roleId, person?.roleLabel]).toEqual(["guest", null]);
  });

  it("keeps the role word when it differs from the name", () => {
    const person = personIdentitiesOf([
      guest("guest-a-1", 1, "viewer", "Rosa"),
    ]);
    expect(person.get("guest-a-1")?.roleLabel).toBe("Viewer");
    const same = personIdentitiesOf([
      guest("guest-a-2", 1, "viewer", "viewer"),
    ]);
    expect(same.get("guest-a-2")?.roleLabel).toBeNull();
    expect(same.get("guest-a-2")?.roleId).toBe("viewer");
  });

  it("labels the host, an AI assistant, and a client with no access with no repeated role word", () => {
    const people = personIdentitiesOf([
      sessionClient({
        client_id: "h",
        access: { kind: "host" },
        label: "Host",
        meta: { display_name: "Host" },
        seat: { base: "Host", n: 1 },
      }),
      sessionClient({
        client_id: "h2",
        access: { kind: "host" },
        meta: { display_name: "Caleb" },
      }),
      sessionClient({
        client_id: "ag",
        role: "agent",
        access: { kind: "agent" },
        meta: { display_name: "Agent" },
      }),
      sessionClient({
        client_id: "old",
        role: "viewer",
        meta: { display_name: "Older" },
      }),
    ]);
    expect([people.get("h")?.roleId, people.get("h")?.roleLabel]).toEqual([
      "host",
      null,
    ]);
    expect(people.get("h2")?.roleLabel).toBe("Host");
    expect([people.get("ag")?.roleId, people.get("ag")?.roleLabel]).toEqual([
      "agent",
      "AI assistant",
    ]);
    expect([people.get("old")?.roleId, people.get("old")?.roleLabel]).toEqual([
      null,
      null,
    ]);
  });

  it("never says Viewer for a person unless the link is a viewer link", () => {
    const people = personIdentitiesOf([
      sessionClient({
        client_id: "h",
        role: "viewer",
        access: { kind: "host" },
      }),
      guest("guest-a-1", 1, "commenter"),
      guest("guest-a-2", 2),
    ]);
    expect([...people.values()].map((p) => p.roleLabel)).not.toContain(
      "Viewer",
    );
  });

  it("calls the local client You", () => {
    const people = personIdentitiesOf(
      [guest("guest-a-1", 1, "editor"), guest("guest-a-2", 2, "viewer")],
      "guest-a-1",
    );
    expect(people.get("guest-a-1")?.roleLabel).toBe("You");
    expect(people.get("guest-a-1")?.roleId).toBe("editor");
    expect(people.get("guest-a-2")?.roleLabel).toBe("Viewer");
  });

  it("falls back to the client id for a name with nothing else", () => {
    const people = personIdentitiesOf([
      { client_id: "bare", role: "viewer" } as SessionClient,
    ]);
    expect(people.get("bare")?.name).toBe("bare");
  });

  it("reuses the previous identity objects and map when only a cursor moved", () => {
    const roster = [guest("guest-a-1", 1), guest("guest-a-2", 2)];
    const first = personIdentitiesOf(roster);
    const moved = roster.map((c) => ({
      ...c,
      meta: { ...c.meta, cursor: { t_sec: 4 } },
    }));
    expect(personIdentitiesOf(moved, undefined, first)).toBe(first);
    const renamed = [roster[0] as SessionClient, guest("guest-a-2", 3)];
    const next = personIdentitiesOf(renamed, undefined, first);
    expect(next).not.toBe(first);
    expect(next.get("guest-a-1")).toBe(first.get("guest-a-1"));
    expect(next.get("guest-a-2")?.name).toBe("Guest ·3");
  });
});

describe("personIdentity in the store", () => {
  beforeEach(() => {
    useDawStore.setState({
      sessionClients: sessionRoster([]),
      localClientId: null,
    });
  });

  it("memoises per roster and reuses identities across a cursor-only delta", () => {
    useDawStore.setState({
      sessionClients: sessionRoster([guest("guest-a-1", 1, "viewer")]),
    });
    const first = selectPersonIdentities(useDawStore.getState());
    expect(selectPersonIdentities(useDawStore.getState())).toBe(first);
    useDawStore.setState({
      sessionClients: sessionRoster([
        guest("guest-a-1", 1, "viewer"),
        guest("guest-a-2", 2, "editor"),
      ]),
    });
    const next = selectPersonIdentities(useDawStore.getState());
    expect(next).not.toBe(first);
    expect(next.get("guest-a-2")?.name).toBe("Guest ·2");
    useDawStore.setState({
      sessionClients: sessionRoster([
        sessionClient({
          ...guest("guest-a-1", 1, "viewer"),
          meta: { display_name: "Guest", color_index: 1, cursor: { t_sec: 9 } },
        }),
        guest("guest-a-2", 2, "editor"),
      ]),
    });
    expect(selectPersonIdentities(useDawStore.getState())).toBe(next);
  });

  it("answers identityOf for a client the roster no longer has", () => {
    const person = identityOf(useDawStore.getState(), "gone");
    expect([person.name, person.srName, person.roleLabel]).toEqual([
      "Someone",
      "Someone",
      null,
    ]);
    expect(person.name).not.toContain("gone");
  });

  it("serves usePersonIdentity from the store", () => {
    useDawStore.setState({
      sessionClients: sessionRoster([
        guest("guest-a-1", 1, "editor"),
        guest("guest-a-2", 2, "commenter"),
      ]),
    });
    const { result } = renderHook(() => usePersonIdentity("guest-a-2"));
    expect(result.current.name).toBe("Guest ·2");
    expect(result.current.roleLabel).toBe("Commenter");
  });
});
