import { describe, expect, it } from "vitest";
import { at, first } from "../test/at";
import type { SessionClient } from "../types/session";
import { personIdentitiesOf } from "./personNames";
import { presencePeople } from "./presencePeople";

const NOW = 1_000_000;
const client = (over: Partial<SessionClient> = {}): SessionClient => ({
  client_id: "maya",
  role: "editor",
  ...over,
});

function people(
  clients: readonly SessionClient[],
  durationSec: number,
  nowMs?: number,
) {
  return presencePeople(
    clients,
    personIdentitiesOf(clients),
    durationSec,
    nowMs,
  );
}

describe("presencePeople", () => {
  it("numbers two clients with the same name the way their cards do", () => {
    const named = people(
      [
        client({
          client_id: "b",
          seat: { base: "Guest", n: 2 },
          meta: { display_name: "Guest" },
        }),
        client({
          client_id: "a",
          seat: { base: "Guest", n: 1 },
          meta: { display_name: "Guest" },
        }),
      ],
      600,
      NOW,
    );
    expect(named.map((p) => [p.id, p.name])).toEqual([
      ["b", "Guest ·2"],
      ["a", "Guest"],
    ]);
  });

  it("names a client from its display name, then its label, then its id", () => {
    const named = people(
      [
        client({ label: "Label", meta: { display_name: "Maya Okafor" } }),
        client({ client_id: "b", label: "Anneke" }),
        client({ client_id: "c" }),
      ],
      600,
      NOW,
    );
    expect([first(named).name, at(named, 1).name, at(named, 2).name]).toEqual([
      "Maya Okafor",
      "Anneke",
      "c",
    ]);
  });

  it("takes the colour from meta and the first colour when there is none", () => {
    const named = people(
      [
        client({ meta: { color_index: 5 } }),
        client({ client_id: "b", meta: {} }),
      ],
      600,
      NOW,
    );
    expect([first(named).colorIndex, at(named, 1).colorIndex]).toEqual([5, 0]);
  });

  it("prefers a stamped transport, advanced to now, over the top-level playhead", () => {
    const person = first(
      people(
        [
          client({
            playhead_sec: 99,
            meta: {
              transport: {
                playing: true,
                playhead_sec: 10,
                rate: 1,
                stamped_ns: (NOW - 2000) * 1e6,
              },
            },
          }),
        ],
        600,
        NOW,
      ),
    );
    expect(person.playhead).toBe(12);
  });

  it("prefers an unstamped transport's playhead over the top-level one", () => {
    const person = first(
      people(
        [
          client({
            playhead_sec: 99,
            meta: { transport: { playing: false, playhead_sec: 40, rate: 1 } },
          }),
        ],
        600,
        NOW,
      ),
    );
    expect(person.playhead).toBe(40);
  });

  it("falls back to the top-level playhead, held to the episode", () => {
    const named = people(
      [
        client({ playhead_sec: 25.5 }),
        client({ client_id: "late", playhead_sec: 9000 }),
      ],
      600,
      NOW,
    );
    expect(named.map((p) => p.playhead)).toEqual([25.5, 600]);
  });

  it("has no playhead for a client that reports none", () => {
    const person = first(people([client()], 600, NOW));
    expect("playhead" in person).toBe(false);
  });

  it("has no playhead for a client who follows someone", () => {
    const person = first(
      people(
        [client({ playhead_sec: 25, meta: { following: "anneke" } })],
        600,
        NOW,
      ),
    );
    expect("playhead" in person).toBe(false);
  });
});
