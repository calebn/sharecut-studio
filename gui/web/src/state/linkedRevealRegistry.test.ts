import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { handScrollRegistry } from "./handScrollRegistry";
import { linkedRevealRegistry } from "./linkedRevealRegistry";
import type { DawStore, LinkedRevealRequest } from "./types";

const selection = { kind: "track", trackId: "t" } as const;

function request(revision: number, over = {}): LinkedRevealRequest {
  return {
    revision,
    subject: "selection",
    shownOn: [],
    force: false,
    selection,
    stage: "edit",
    seekSec: null,
    playheadSec: 0,
    ...over,
  };
}

function state(over: Partial<DawStore> = {}) {
  return {
    linkedReveal: request(1),
    projectEpoch: 1,
    stage: "edit",
    selection,
    followingClientId: null,
    isPlaying: false,
    playheadSec: 0,
    transcriptFollowPlayhead: false,
    timelineFollowPlayhead: false,
    ...over,
  } as Pick<
    DawStore,
    | "linkedReveal"
    | "projectEpoch"
    | "stage"
    | "selection"
    | "followingClientId"
    | "isPlaying"
    | "playheadSec"
    | "transcriptFollowPlayhead"
    | "timelineFollowPlayhead"
  >;
}

const take = (surface: "script" | "timeline", s: ReturnType<typeof state>) =>
  linkedRevealRegistry.take(surface, s, true, performance.now());

beforeEach(() => {
  linkedRevealRegistry.reset();
  handScrollRegistry.clear();
});

afterEach(() => {
  linkedRevealRegistry.reset();
  handScrollRegistry.clear();
});

describe("linkedRevealRegistry", () => {
  it("takes a request once", () => {
    const s = state();
    expect(take("script", s)).toBe(s.linkedReveal);
    expect(take("script", s)).toBeNull();
  });

  it("keeps what each surface has seen apart", () => {
    const s = state();
    expect(take("script", s)).toBe(s.linkedReveal);
    expect(take("timeline", s)).toBe(s.linkedReveal);
  });

  it("forgets what was seen when the project epoch changes", () => {
    const first = state({ linkedReveal: request(5) });
    expect(take("script", first)).toBe(first.linkedReveal);
    const next = state({ projectEpoch: 2, linkedReveal: request(1) });
    expect(take("script", next)).toBe(next.linkedReveal);
  });

  it("drops a request stamped for Edit while the store is on another stage", () => {
    const s = state({ stage: "review" });
    expect(take("script", s)).toBeNull();
    expect(
      linkedRevealRegistry.owed("script", state({ stage: "review" }), 0),
    ).toBe(false);
  });

  it("drops a request stamped for another stage while the store is on Edit", () => {
    const s = state({ linkedReveal: request(1, { stage: "review" }) });
    expect(take("script", s)).toBeNull();
  });

  it("drops a request the playhead has left while paused", () => {
    const s = state({ playheadSec: 250 });
    expect(linkedRevealRegistry.owed("timeline", s, 0)).toBe(false);
    expect(take("timeline", s)).toBeNull();
  });

  it("keeps a request owed while playback moves the playhead", () => {
    const s = state({ isPlaying: true, playheadSec: 3 });
    expect(take("script", s)).toBe(s.linkedReveal);
  });

  it("leaves a request pending until the surface is ready", () => {
    const s = state();
    expect(
      linkedRevealRegistry.take("script", s, false, performance.now()),
    ).toBeNull();
    expect(linkedRevealRegistry.owed("script", s, performance.now())).toBe(
      true,
    );
    expect(take("script", s)).toBe(s.linkedReveal);
  });

  it("reports a request consumed once every surface it is owed to has seen it", () => {
    const s = state();
    const held = s.linkedReveal as LinkedRevealRequest;
    expect(linkedRevealRegistry.consumed(held, 1)).toBe(false);
    take("script", s);
    expect(linkedRevealRegistry.consumed(held, 1)).toBe(false);
    take("timeline", s);
    expect(linkedRevealRegistry.consumed(held, 1)).toBe(true);
  });
});
