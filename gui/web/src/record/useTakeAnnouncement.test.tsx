import { renderHook } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { recordSnapshot } from "../test/fixtures";
import type { RecordSnapshot } from "./types";
import { type TakeListener, useTakeAnnouncement } from "./useTakeAnnouncement";

type Step = {
  snapshot: RecordSnapshot | null;
  listener?: TakeListener;
  here?: boolean;
  records?: boolean;
};

const at = (
  state: RecordSnapshot["state"],
  over: Partial<RecordSnapshot> = {},
) => recordSnapshot({ session_id: "room1", take_index: 0, state, ...over });

function watch(first: Step) {
  const { result, rerender } = renderHook(
    ({
      snapshot,
      listener = "guest",
      here = false,
      records = listener !== "producer",
    }: Step) => useTakeAnnouncement(snapshot, listener, here, records),
    { initialProps: first },
  );
  const texts: string[] = [];
  let seq = 0;
  return {
    device: () => result.current.deviceLine,
    line: () => result.current.line,
    /** The new lines of these renders. */
    said: (...steps: Step[]) => {
      texts.length = 0;
      for (const step of steps) {
        rerender(step);
        const { line } = result.current;
        if (line && line.seq !== seq) texts.push(line.text);
        seq = line?.seq ?? 0;
      }
      return [...texts];
    },
  };
}

describe("useTakeAnnouncement", () => {
  it.each([
    ["producer", ["Recording started"]],
    ["guest", []],
    ["host", []],
  ] as const)(
    "speaks each change of the take once to a %s",
    (listener, start) => {
      const { said, line } = watch({ snapshot: at("lobby"), listener });
      expect(said({ snapshot: at("recording"), listener })).toEqual(start);
      const round = [
        { snapshot: at("paused"), listener },
        { snapshot: at("paused"), listener },
        { snapshot: at("recording"), listener },
      ];
      const heard = ["Recording paused", "Recording resumed"];
      expect(said(...round, ...round)).toEqual([...heard, ...heard]);
      expect(said({ snapshot: at("stopped"), listener })).toEqual([
        "Recording stopped",
      ]);
      said({ snapshot: at("recording", { take_index: 1 }), listener });
      expect(line()?.text).toBe(start[0]);
    },
  );

  it("tells a host whose own mic is off that the take started", () => {
    const off = { listener: "host", records: false } as const;
    const { said } = watch({ snapshot: at("lobby"), ...off });
    expect(said({ snapshot: at("recording"), ...off })).toEqual([
      "Recording started",
    ]);
  });

  it("does not say that it records here while the take is paused", () => {
    const { device, said } = watch({ snapshot: at("lobby") });
    said({ snapshot: at("recording"), here: true });
    expect(device()).toBe(true);
    said({ snapshot: at("paused"), here: true });
    expect(device()).toBe(false);
  });

  it("does not speak the state it finds, or finds again after a reconnect", () => {
    const { said } = watch({ snapshot: null });
    expect(
      said(
        { snapshot: at("paused") },
        { snapshot: null },
        { snapshot: at("paused") },
      ),
    ).toEqual([]);
    expect(said({ snapshot: at("stopped", { session_id: "room2" }) })).toEqual(
      [],
    );
  });

  it("calls a take that began while the page was away started, not resumed", () => {
    const { said } = watch({ snapshot: at("paused"), listener: "producer" });
    expect(
      said({
        snapshot: at("recording", { take_index: 1 }),
        listener: "producer",
      }),
    ).toEqual(["Recording started"]);
  });

  it("says nothing to someone who isn't in the room, then or once they join", () => {
    const { said } = watch({ snapshot: at("recording"), listener: null });
    expect(
      said(
        { snapshot: at("paused"), listener: null },
        { snapshot: at("paused"), listener: "guest" },
      ),
    ).toEqual([]);
  });

  it("leaves a pause that the host's page explains to that note", () => {
    const { said } = watch({ snapshot: at("recording"), listener: "host" });
    const back = at("paused", {
      pause_reason: "host_reconnect",
      host_offline_gap_ms: 4000,
    });
    expect(said({ snapshot: back, listener: "host" })).toEqual([]);
  });

  it("keeps the device line out of a resume, and lets it speak after a fault or in the next take", () => {
    const { said, device } = watch({ snapshot: at("lobby") });
    said({ snapshot: at("recording"), here: true });
    expect(device()).toBe(true);
    said({ snapshot: at("paused"), here: true }, { snapshot: at("paused") });
    said(
      { snapshot: at("recording") },
      { snapshot: at("recording"), here: true },
    );
    expect(device()).toBe(false);
    // The keeper closes its file a moment after the pause arrives.
    said({ snapshot: at("paused"), here: true });
    expect(device()).toBe(false);
    said({ snapshot: at("paused") });
    said(
      { snapshot: at("recording") },
      { snapshot: at("recording"), here: true },
    );
    said(
      { snapshot: at("recording") },
      { snapshot: at("recording"), here: true },
    );
    expect(device()).toBe(true);
    said({ snapshot: at("paused") }, { snapshot: at("recording") });
    said({ snapshot: at("stopped") });
    said({ snapshot: at("recording", { take_index: 1 }), here: true });
    expect(device()).toBe(true);
  });
});
