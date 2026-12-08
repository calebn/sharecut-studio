import { act, cleanup, render } from "@testing-library/react";
import { useLayoutEffect } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { clearRegisteredCommands } from "../commands/execute";
import { registerDawCommands } from "../commands/register";
import { seekTransport } from "../commands/seek";
import { ScriptHost } from "../stage/edit/script/ScriptHost";
import { clipRow, sampleTrack } from "../test/fixtures";
import { stubRaf } from "../test/raf";
import { scriptUtterance, scriptWord, seedScript } from "../test/scriptHostKit";
import {
  FixedPlayheadRecenter,
  useFixedPlayheadScroll,
} from "../timeline/useFixedPlayheadScroll";
import { TimelineFollow } from "../timeline/useTimelineFollow";
import type { CombinedUtterance } from "../types/project";
import { useDawStore } from "./dawStore";
import { handScrollRegistry } from "./handScrollRegistry";
import { linkedRevealRegistry } from "./linkedRevealRegistry";
import { timelineViewportRegistry } from "./timelineViewportRegistry";
import type { DawStore } from "./types";

const ZOOM = 10;
const VIEWPORT = 400;
const TURNS = 400;

function transcript(): CombinedUtterance[] {
  return Array.from({ length: TURNS }, (_, n) => {
    const track = n % 2 === 0 ? "host" : "guest";
    const at = Math.floor(n / 2) * 2;
    return scriptUtterance(track, track === "host" ? "Maya" : "Anneke", [
      scriptWord(`a${n}`, at, n * 2),
      scriptWord(`b${n}`, at + 1, n * 2 + 1),
    ]);
  });
}

const frozen = () => {
  const s = useDawStore.getState();
  return {
    selection: s.selection,
    playheadSec: s.playheadSec,
    seeks: s.playheadSeekRevision,
    revision: s.linkedReveal?.revision ?? 0,
    request: s.linkedReveal,
    timelinePin: s.timelineFollowPlayhead,
    scriptPin: s.transcriptFollowPlayhead,
    zoom: s.zoomPxPerSec,
  };
};

describe("linked reveal feedback loop", () => {
  let raf: ReturnType<typeof stubRaf>;
  let el: HTMLDivElement;
  let left: number;
  let writes: number[];

  beforeEach(() => {
    raf = stubRaf();
    left = 0;
    writes = [];
    el = document.createElement("div");
    Object.defineProperties(el, {
      clientWidth: { get: () => VIEWPORT, configurable: true },
      scrollWidth: { get: () => 9000, configurable: true },
      scrollLeft: {
        configurable: true,
        get: () => left,
        set: (value: number) => {
          left = Math.max(0, Math.min(value, 9000 - VIEWPORT));
          writes.push(left);
        },
      },
    });
    document.body.append(el);
    clearRegisteredCommands();
    registerDawCommands();
    linkedRevealRegistry.reset();
    handScrollRegistry.clear();
    const clip = (id: string, track: string, start: number) =>
      clipRow({
        id,
        track_id: track,
        source_id: null,
        source_start: start,
        source_end: start + 4,
        timeline_start: start,
        timeline_end: start + 4,
      });
    seedScript({
      utterances: transcript(),
      project: {
        timeline_duration_sec: 900,
        tracks: [
          sampleTrack({ id: "host", speaker: "Maya" }),
          sampleTrack({ id: "guest", speaker: "Anneke" }),
        ],
        clips: {
          tracks: { host: [clip("far", "host", 700)], guest: [] },
          clip_count: 1,
        },
      },
    });
    useDawStore.setState({
      stage: "edit",
      zoomPxPerSec: ZOOM,
      userZoomed: true,
      followingClientId: null,
      isPlaying: false,
      scrollLeft: 0,
      timelineFollowPlayhead: true,
      transcriptFollowPlayhead: true,
      linkedReveal: null,
    });
  });

  afterEach(() => {
    cleanup();
    raf.fire(0);
    el.remove();
    timelineViewportRegistry.clear();
    vi.unstubAllGlobals();
  });

  function Both({ fixedPlayhead = false }: { fixedPlayhead?: boolean }) {
    const zoomPxPerSec = useDawStore((s) => s.zoomPxPerSec);
    const scroll = useFixedPlayheadScroll({
      scrollRef: { current: el },
      fixedPlayhead,
      timeViewportPx: VIEWPORT,
      sessionSec: 900,
      zoomPxPerSec,
      followingClientId: null,
    });
    useLayoutEffect(() => {
      el.addEventListener("scroll", scroll.onScroll);
      return () => el.removeEventListener("scroll", scroll.onScroll);
    }, [scroll.onScroll]);
    return (
      <>
        <TimelineFollow binding={scroll.binding} sessionSec={900} />
        {fixedPlayhead ? (
          <FixedPlayheadRecenter binding={scroll.binding} />
        ) : null}
        <ScriptHost />
      </>
    );
  }

  const frames = (count: number) => {
    for (let i = 0; i < count; i += 1) {
      act(() => raf.fire(i * 16));
      act(() => {
        el.dispatchEvent(new Event("scroll"));
      });
    }
  };

  const written = (write: () => void) => {
    const picked: Array<DawStore["selection"]> = [];
    const off = useDawStore.subscribe((s, prev) => {
      if (s.selection !== prev.selection) picked.push(s.selection);
    });
    try {
      act(write);
    } finally {
      off();
    }
    return picked;
  };

  const settledAfter = (
    before: ReturnType<typeof frozen>,
    intended: Partial<ReturnType<typeof frozen>>,
  ) => {
    const now = frozen();
    expect(now).toEqual({ ...before, ...intended });
    return now;
  };

  it("changes nothing but scroll after a request made on the Script", () => {
    render(<Both />);
    const before = frozen();
    const picked = written(() =>
      useDawStore.getState().selectClip(
        "far",
        "host",
        {},
        {
          shownOn: ["script"],
        },
      ),
    );
    expect(picked).toHaveLength(1);
    const intended = {
      selection: picked[0],
      revision: before.revision + 1,
      request: useDawStore.getState().linkedReveal,
    };
    const settled = settledAfter(before, intended);
    expect(settled.selection).toBe(picked[0]);
    expect(writes.length).toBeGreaterThan(0);
    frames(10);
    expect(settledAfter(before, intended).selection).toBe(picked[0]);
    expect(handScrollRegistry.recent("timeline", performance.now())).toBe(
      false,
    );
  });

  it("changes nothing but scroll after a request made on the timeline", () => {
    render(<Both />);
    const before = frozen();
    const picked = written(() =>
      useDawStore.getState().setSelection(
        {
          kind: "transcriptRange",
          trackId: "host",
          startWordIndex: 350,
          endWordIndex: 351,
        },
        { shownOn: ["timeline"] },
      ),
    );
    expect(picked).toHaveLength(1);
    const intended = {
      selection: picked[0],
      revision: before.revision + 1,
      request: useDawStore.getState().linkedReveal,
    };
    expect(settledAfter(before, intended).selection).toBe(picked[0]);
    frames(10);
    expect(settledAfter(before, intended).selection).toBe(picked[0]);
    expect(handScrollRegistry.recent("script", performance.now())).toBe(false);
  });

  it("changes nothing but scroll after a seek made on either surface", async () => {
    render(<Both />);
    for (const shownOn of [["script"], ["timeline"]] as const) {
      const before = frozen();
      await act(async () => {
        await seekTransport(700.1, { shownOn });
      });
      const intended = {
        playheadSec: 700.1,
        seeks: before.seeks + 1,
        revision: before.revision + 1,
        request: useDawStore.getState().linkedReveal,
      };
      settledAfter(before, intended);
      frames(10);
      settledAfter(before, intended);
    }
  });

  it("changes nothing at all over 10 frames of an untagged selection", () => {
    render(<Both />);
    const before = frozen();
    const picked = written(() =>
      useDawStore.getState().selectClip("far", "host", {}, null),
    );
    const intended = { selection: picked[0] };
    expect(settledAfter(before, intended).selection).toBe(picked[0]);
    frames(10);
    expect(settledAfter(before, intended).selection).toBe(picked[0]);
    expect(writes).toEqual([]);
  });

  it("adds exactly one seek and no request when the phone lanes are drawn", async () => {
    act(() =>
      useDawStore.getState().selectClip(
        "far",
        "host",
        {},
        {
          shownOn: ["script"],
        },
      ),
    );
    const before = frozen();
    await act(async () => {
      render(<Both fixedPlayhead />);
    });
    const after = frozen();
    expect(after.seeks).toBe(before.seeks + 1);
    expect(after.playheadSec).toBe(700);
    expect(after.request).toBe(before.request);
    frames(10);
    expect(frozen()).toEqual(after);
  });
});
