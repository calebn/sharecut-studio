import { act, render, renderHook, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { clearRegisteredCommands } from "../../../commands/execute";
import { registerDawCommands } from "../../../commands/register";
import { seekTransport } from "../../../commands/seek";
import { useDawStore } from "../../../state/dawStore";
import { handScrollRegistry } from "../../../state/handScrollRegistry";
import { linkedRevealRegistry } from "../../../state/linkedRevealRegistry";
import type { ScriptSelection } from "../../../system/scriptPieces";
import {
  scriptUtterance,
  scriptWord,
  seedScript,
} from "../../../test/scriptHostKit";
import { SessionBandLayer } from "../../../timeline/SessionBandLayer";
import type {
  CombinedUtterance,
  PendingEditView,
  Selection,
} from "../../../types/project";
import { ScriptHost } from "./ScriptHost";
import type { ScriptModel } from "./scriptModel";
import { useLinkedReveal } from "./useLinkedReveal";

const reveals = vi.hoisted(() => ({
  calls: [] as Array<[number, number]>,
  scrolls: [] as number[],
}));

vi.mock("../../../system/ScriptPane", async (original) => {
  const actual = await original<typeof import("../../../system/ScriptPane")>();
  const { forwardRef, useImperativeHandle, useRef } = await import("react");
  const drawn = (index: number) => {
    const text = `${index % 2 === 0 ? "a" : "b"}${Math.floor(index / 2)}`;
    return [
      ...document.querySelectorAll(".sys-script-word, .sys-script-run"),
    ].some((el) => (el.textContent ?? "").split(" ").includes(text));
  };
  return {
    ...actual,
    ScriptPane: forwardRef<
      import("../../../system/ScriptPane").ScriptPaneHandle,
      import("../../../system/ScriptPane").ScriptPaneProps
    >((props, ref) => {
      const inner =
        useRef<import("../../../system/ScriptPane").ScriptPaneHandle>(null);
      useImperativeHandle(
        ref,
        () => ({
          clearScrollIntent: () => inner.current?.clearScrollIntent(),
          focusFind: () => inner.current?.focusFind() ?? false,
          focusWord: (index) => inner.current?.focusWord(index) ?? false,
          wordStop: (index) => inner.current?.wordStop(index) ?? null,
          scrollToWord: (index, block) => {
            reveals.scrolls.push(index);
            return inner.current?.scrollToWord(index, block) ?? false;
          },
          revealWords: (first, last) => {
            if (!drawn(first) || !drawn(last)) return false;
            reveals.calls.push([first, last]);
            return true;
          },
        }),
        [],
      );
      return <actual.ScriptPane {...props} ref={inner} />;
    }),
  };
});

const TURNS = 400;

function longTranscript(): CombinedUtterance[] {
  return Array.from({ length: TURNS }, (_, n) => {
    const track = n % 2 === 0 ? "host" : "guest";
    const at = Math.floor(n / 2) * 2;
    return scriptUtterance(track, track === "host" ? "Maya" : "Anneke", [
      scriptWord(`a${n}`, at, n * 2),
      scriptWord(`b${n}`, at + 1, n * 2 + 1),
    ]);
  });
}

const hasWord = (text: string) =>
  [...document.querySelectorAll(".sys-script-word")].some(
    (el) => el.textContent === text,
  );

const far: Selection = {
  kind: "transcriptRange",
  trackId: "host",
  startWordIndex: 350,
  endWordIndex: 351,
};
const timeline = { shownOn: ["timeline"] } as const;
const select = (selection: Selection, reveal = timeline as never) =>
  act(() => useDawStore.getState().setSelection(selection, reveal));

beforeEach(() => {
  vi.useFakeTimers({
    toFake: ["setTimeout", "clearTimeout", "performance", "Date"],
  });
  reveals.calls = [];
  reveals.scrolls = [];
  clearRegisteredCommands();
  registerDawCommands();
  linkedRevealRegistry.reset();
  handScrollRegistry.clear();
  seedScript({
    utterances: longTranscript(),
    project: { timeline_duration_sec: 900 },
  });
  useDawStore.setState({
    stage: "edit",
    isPlaying: false,
    followingClientId: null,
    linkedReveal: null,
  });
});

afterEach(() => {
  vi.useRealTimers();
  useDawStore.setState({ isPlaying: false, followingClientId: null });
});

describe("useLinkedReveal", () => {
  it("replaces the window for a far range from the timeline and reveals its words", () => {
    render(<ScriptHost />);
    expect(hasWord("a350")).toBe(false);
    select(far);
    expect(hasWord("a350")).toBe(true);
    expect(reveals.calls).toEqual([[700, 701]]);
  });

  it("reveals the words once and not again on later renders", () => {
    render(<ScriptHost />);
    select(far);
    act(() => useDawStore.setState({ playheadSec: 3 }));
    act(() => useDawStore.getState().setTranscriptFollowPlayhead(false));
    expect(reveals.calls).toHaveLength(1);
  });

  it("does nothing for a request the Script made itself", () => {
    render(<ScriptHost />);
    select(far, { shownOn: ["script"] } as never);
    expect(reveals.calls).toEqual([]);
  });

  it("does nothing for an untagged selection", () => {
    render(<ScriptHost />);
    select(far, null as never);
    expect(reveals.calls).toEqual([]);
  });

  it("reveals for a request owed to both surfaces", () => {
    render(<ScriptHost />);
    select(far, { shownOn: [] } as never);
    expect(reveals.calls).toEqual([[700, 701]]);
  });

  it("leaves focus and the selection where they were", () => {
    render(<ScriptHost />);
    const active = document.activeElement;
    select(far);
    expect(document.activeElement).toBe(active);
    expect(useDawStore.getState().selection).toMatchObject(far as object);
  });

  it("drops the request within the hand-scroll window and does not defer it", () => {
    render(<ScriptHost />);
    handScrollRegistry.mark("script");
    vi.advanceTimersByTime(300);
    select(far);
    vi.advanceTimersByTime(2000);
    act(() => useDawStore.setState({ playheadSec: 4 }));
    expect(reveals.calls).toEqual([]);
  });

  it("reveals after the hand-scroll window and when forced inside it", () => {
    render(<ScriptHost />);
    handScrollRegistry.mark("script");
    vi.advanceTimersByTime(1000);
    select(far);
    expect(reveals.calls).toHaveLength(1);
    handScrollRegistry.mark("script");
    vi.advanceTimersByTime(300);
    select({ ...far, startWordIndex: 340, endWordIndex: 341 }, {
      shownOn: [],
      force: true,
    } as never);
    expect(reveals.calls).toHaveLength(2);
  });

  it("drops the request while playing with the pin on", () => {
    useDawStore.setState({ isPlaying: true, transcriptFollowPlayhead: true });
    render(<ScriptHost />);
    select(far);
    expect(reveals.calls).toEqual([]);
  });

  it("reveals while playing with the pin off", () => {
    useDawStore.setState({ isPlaying: true, transcriptFollowPlayhead: false });
    render(<ScriptHost />);
    select(far);
    expect(reveals.calls).toHaveLength(1);
  });

  it("reveals while paused and never changes the pin", () => {
    useDawStore.setState({ transcriptFollowPlayhead: false });
    const view = render(<ScriptHost />);
    select(far);
    expect(reveals.calls).toHaveLength(1);
    expect(useDawStore.getState().transcriptFollowPlayhead).toBe(false);
    view.unmount();
    useDawStore.setState({ transcriptFollowPlayhead: true });
    render(<ScriptHost />);
    select({ ...far, startWordIndex: 340, endWordIndex: 341 });
    expect(reveals.calls).toHaveLength(2);
    expect(useDawStore.getState().transcriptFollowPlayhead).toBe(true);
  });

  it("does nothing while following another person", () => {
    useDawStore.setState({ followingClientId: "leader" });
    render(<ScriptHost />);
    select(far);
    expect(reveals.calls).toEqual([]);
  });

  it("consumes a request made while unmounted once, on mount", () => {
    select(far);
    const view = render(<ScriptHost />);
    expect(reveals.calls).toEqual([[700, 701]]);
    view.unmount();
    render(<ScriptHost />);
    expect(reveals.calls).toHaveLength(1);
  });

  it("drops a request from another stage and one whose selection changed", () => {
    useDawStore.setState({ stage: "deliver" });
    select(far);
    useDawStore.setState({ stage: "edit" });
    render(<ScriptHost />);
    expect(reveals.calls).toEqual([]);
    select({ ...far, startWordIndex: 340, endWordIndex: 341 });
    useDawStore.getState().setSelection(far, null);
    expect(reveals.calls).toHaveLength(1);
  });

  it("does not reveal a clip selection, which has no words", () => {
    render(<ScriptHost />);
    act(() =>
      useDawStore.getState().selectClip("c1", "host", {}, timeline as never),
    );
    expect(reveals.calls).toEqual([]);
  });

  it("reveals the words a suggestion marks", () => {
    const suggestion = {
      id: "p1",
      track_id: "host",
      type: "remove",
      author: "share:abc",
      source_start: 700,
      source_end: 701.4,
      applied: false,
    } as unknown as PendingEditView;
    useDawStore.setState((s) => ({
      project: s.project && {
        ...s.project,
        pending_edits: [suggestion],
      },
    }));
    render(<ScriptHost />);
    select({ kind: "pending", id: "p1", trackId: "host" });
    expect(reveals.calls).toEqual([[700, 701]]);
  });

  it("reveals the playhead word for a seek made on the timeline", async () => {
    render(<ScriptHost />);
    await act(async () => {
      await seekTransport(700.1, timeline);
    });
    expect(reveals.calls).toEqual([[700, 700]]);
  });

  it("makes no reveal for a neutral seek", async () => {
    render(<ScriptHost />);
    await act(async () => {
      await seekTransport(700.1, null);
    });
    expect(reveals.calls).toEqual([]);
  });

  it("keeps the pinned follow effect from scrolling in the commit that carries a request", async () => {
    useDawStore.setState({ transcriptFollowPlayhead: true });
    render(<ScriptHost />);
    reveals.scrolls = [];
    await act(async () => {
      await seekTransport(700.1, timeline);
    });
    expect(reveals.calls).toEqual([[700, 700]]);
    expect(reveals.scrolls).not.toContain(700);
  });

  describe("a timeline click on an object with no Script words", () => {
    const chapter = { kind: "chapter", id: "Ch", time: 700.1 } as const;
    const click = async () => {
      await act(async () => {
        useDawStore.getState().setSelection(chapter, timeline as never);
        await seekTransport(700.1, timeline);
      });
    };

    it("reveals the word at the seek with the pin off and paused", async () => {
      useDawStore.setState({ transcriptFollowPlayhead: false });
      render(<ScriptHost />);
      await click();
      expect(reveals.calls).toEqual([[700, 700]]);
      expect(useDawStore.getState().transcriptFollowPlayhead).toBe(false);
    });

    it("reveals the word at the seek with the pin on and paused", async () => {
      useDawStore.setState({ transcriptFollowPlayhead: true });
      render(<ScriptHost />);
      reveals.scrolls = [];
      await click();
      expect(reveals.calls).toEqual([[700, 700]]);
      expect(reveals.scrolls).not.toContain(700);
      expect(useDawStore.getState().transcriptFollowPlayhead).toBe(true);
    });

    it("still follows a later neutral seek", async () => {
      useDawStore.setState({ transcriptFollowPlayhead: true });
      render(<ScriptHost />);
      await click();
      reveals.scrolls = [];
      await act(async () => {
        await seekTransport(100.1, null);
      });
      expect(reveals.scrolls).toEqual([100]);
    });

    it("does not reveal for a selection made with no seek", () => {
      render(<ScriptHost />);
      act(() =>
        useDawStore.getState().setSelection(chapter, timeline as never),
      );
      expect(reveals.calls).toEqual([]);
    });

    it("reveals the seek word of a request a person made from the timeline for a clip", async () => {
      render(<ScriptHost />);
      await act(async () => {
        useDawStore.getState().selectClip("c1", "host", {}, timeline as never);
        await seekTransport(700.1, timeline);
      });
      expect(reveals.calls).toEqual([[700, 700]]);
    });
  });
});

describe("a session band pressed on the timeline", () => {
  it("reveals the word at the band start on the Script", async () => {
    useDawStore.setState({ transcriptFollowPlayhead: true });
    const band = {
      sessionId: "s1",
      number: 1,
      label: "S1",
      title: "Session 1",
      start: 700.1,
      end: 710,
      clipIds: ["c1"],
      primary: { id: "c1", trackId: "host" },
    };
    render(
      <>
        <ScriptHost />
        <SessionBandLayer
          bands={[band]}
          start={0}
          width={1000}
          pxPerSecond={1}
        />
      </>,
    );
    reveals.scrolls = [];
    await act(async () => {
      screen.getByRole("button", { name: /^S1,/ }).click();
    });
    expect(useDawStore.getState().selection).toMatchObject({ kind: "clip" });
    expect(reveals.calls).toEqual([[700, 700]]);
    expect(reveals.scrolls).not.toContain(700);
  });
});

describe("useLinkedReveal while the Script is not ready", () => {
  const model = { turns: [] } as unknown as ScriptModel;
  const wordAt = (sec: number) => (sec > 0 ? 7 : undefined);
  const span = {
    kind: "words",
    anchor: 3,
    head: 4,
  } as unknown as ScriptSelection;

  it("leaves the request pending and consumes it once when the Script is ready", () => {
    const reveal = vi.fn(() => true);
    const view = renderHook(
      ({ ready }) =>
        useLinkedReveal(model, span, undefined, wordAt, ready, reveal),
      { initialProps: { ready: false } },
    );
    act(() =>
      useDawStore.getState().setSelection(far, { shownOn: ["timeline"] }),
    );
    expect(reveal).not.toHaveBeenCalled();
    view.rerender({ ready: true });
    expect(reveal).toHaveBeenCalledTimes(1);
    expect(reveal).toHaveBeenCalledWith(3, 4);
    view.rerender({ ready: true });
    expect(reveal).toHaveBeenCalledTimes(1);
  });

  it("resolves a selection with no Script words from the seek the request carries", () => {
    const reveal = vi.fn(() => true);
    renderHook(() =>
      useLinkedReveal(model, null, undefined, wordAt, true, reveal),
    );
    act(() => {
      useDawStore
        .getState()
        .setSelection(
          { kind: "chapter", id: "Ch", time: 40 },
          { shownOn: ["timeline"] },
        );
      useDawStore.setState((s) => ({
        linkedReveal: s.linkedReveal && { ...s.linkedReveal, seekSec: 40 },
      }));
    });
    expect(reveal).toHaveBeenCalledWith(7, 7);
  });
});
