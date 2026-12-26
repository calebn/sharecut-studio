import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { submitDocumentCommand } from "../../../api/documentEdits";
import { clearRegisteredCommands } from "../../../commands/execute";
import { registerDawCommands } from "../../../commands/register";
import { applyDocumentSnapshot } from "../../../document/applyDocumentUpdate";
import { resetDocumentSeqForTests } from "../../../document/cursor";
import { FeedbackToast } from "../../../feedback/FeedbackToast";
import { useDawKeymapListener } from "../../../keymap/listener";
import { useDawStore } from "../../../state/dawStore";
import { resetFeedbackRepeatForTests } from "../../../state/uiSlice";
import { first } from "../../../test/at";
import { clipRow } from "../../../test/fixtures";
import {
  scriptUtterance,
  scriptWord,
  seedScript,
} from "../../../test/scriptHostKit";
import { withTooltips } from "../../../test/tooltip";
import type {
  EditBoundaryView,
  HistoryEntryId,
  ProjectView,
} from "../../../types/project";
import { registerAfterCutNav } from "./afterCutNav";
import { resetQueuedCutsForTests } from "./cutHits";
import { registerCutToast } from "./cutToast";
import { ScriptHost } from "./ScriptHost";

vi.mock("../../../api/documentEdits", async (orig) => ({
  ...(await orig<typeof import("../../../api/documentEdits")>()),
  submitDocumentCommand: vi.fn(),
}));
vi.mock("../../../commands/seek", () => ({ seekTransport: vi.fn() }));

/** One speaker turn: words at timeline seconds, `offset` earlier in its recording. */
type Turn = {
  track: "host" | "guest";
  source?: string;
  offset?: number;
  words: [string, number][];
};
type Span = [start: number, end: number];

/** "you know" at `at` and half a second later. */
const youKnow = (at: number): [string, number][] => [
  ["you", at],
  ["know", at + 0.5],
];

/**
 * The server's view after ripple cuts, given as spans of the uncut timeline: cut
 * words leave the transcript for the join's preview, the words left are numbered
 * anew per recording and play earlier, the clips split around the cuts, and
 * recording times stay as they were.
 */
function serverView(turns: Turn[], cuts: Span[]): Partial<ProjectView> {
  const cutBefore = (at: number) =>
    cuts.reduce((sum, [a, b]) => sum + (b <= at ? b - a : 0), 0);
  const isCut = (at: number) => cuts.some(([a, b]) => at >= a && at < b);
  const next = new Map<string, number>();
  const utterances = turns.flatMap(({ track, source, offset = 0, words }) => {
    const lane = `${track} ${source ?? ""}`;
    const kept = words
      .filter(([, at]) => !isCut(at))
      .map(([text, at]) => {
        const index = next.get(lane) ?? 0;
        next.set(lane, index + 1);
        const timeline = at - cutBefore(at);
        return scriptWord(text, index, at - offset, {
          timeline_start: timeline,
          timeline_end: timeline + 0.4,
        });
      });
    if (kept.length === 0) return [];
    return [scriptUtterance(track, track, kept, { source_id: source ?? null })];
  });
  const boundaries: EditBoundaryView[] = cuts.map(([a, b], at) => ({
    id: `eb:${at}`,
    track_id: "host",
    left_clip_id: `left-${at}`,
    right_clip_id: `right-${at}`,
    timeline_join_sec: a - cutBefore(a),
    cutaway_source_start: a,
    cutaway_source_end: b,
    has_cutaway: true,
    cutaway_word_ids: turns[0]!.words
      .filter(([, start]) => start >= a && start < b)
      .map(([text, start], i) => ({
        track_id: "host",
        source_id: null,
        word_index: -1 - 10 * at - i,
        text,
        start,
        end: start + 0.4,
      })),
  }));
  return {
    transcript: { utterances },
    edit_boundaries: boundaries,
    clips: clipsAround(turns, cuts, cutBefore),
  };
}

/** One clip per recording over the stretch its turns cover, split around the cuts. */
function clipsAround(
  turns: Turn[],
  cuts: Span[],
  cutBefore: (at: number) => number,
): ProjectView["clips"] {
  const lanes = new Map<string, Turn[]>();
  for (const turn of turns) {
    const key = `${turn.track} ${turn.source ?? ""}`;
    lanes.set(key, [...(lanes.get(key) ?? []), turn]);
  }
  const tracks: ProjectView["clips"]["tracks"] = {};
  let count = 0;
  for (const lane of lanes.values()) {
    const { track, source = null, offset = 0 } = lane[0]!;
    const times = lane.flatMap((t) => t.words.map(([, at]) => at));
    let from = Math.min(...times);
    const until = Math.max(...times) + 0.5;
    const ordered = [...cuts].sort((x, y) => x[0] - y[0]);
    for (const [a, b] of [...ordered, [until, until]]) {
      const to = Math.min(a!, until);
      if (to > from) {
        tracks[track] ??= [];
        tracks[track].push(
          clipRow({
            id: `${track}-${count++}`,
            track_id: track,
            source_id: source,
            source_start: from - offset,
            source_end: to - offset,
            timeline_start: from - cutBefore(from),
            timeline_end: to - cutBefore(from),
          }),
        );
      }
      from = Math.max(from, b!);
    }
  }
  return { clip_count: count, tracks };
}

let turns: Turn[] = [];
let cuts: Span[] = [];
let seq = 0;

function publish(history: { head: string; canRedo?: boolean }) {
  const { project } = useDawStore.getState();
  applyDocumentSnapshot({
    server_seq: ++seq,
    project: structuredClone({
      ...project!,
      ...serverView(turns, cuts),
      history: {
        ...project!.history!,
        head_id: history.head as HistoryEntryId,
        edit_head_id: history.head as HistoryEntryId,
        can_redo: history.canRedo ?? false,
      },
    }),
  });
}

function Harness() {
  useDawKeymapListener();
  return (
    <>
      <ScriptHost />
      <FeedbackToast />
    </>
  );
}

const state = () => useDawStore.getState();
const toast = () => state().feedbackToast?.message;
/** The recording and recording time of the selected match's first word. */
function selected() {
  const s = state().selection;
  if (s?.kind !== "transcriptRange") return null;
  const word = state()
    .project!.transcript!.utterances.filter(
      (u) =>
        u.track_id === s.trackId &&
        (u.source_id ?? null) === (s.sourceId ?? null),
    )
    .flatMap((u) => u.words!)
    .find((w) => w.word_index === s.startWordIndex);
  return [s.trackId, s.sourceId ?? null, word?.start];
}

async function mount(of: Turn[]) {
  turns = of;
  seedScript({ project: serverView(turns, []) });
  resetDocumentSeqForTests();
  applyDocumentSnapshot({
    server_seq: ++seq,
    project: structuredClone(state().project!),
  });
  const user = userEvent.setup();
  render(<Harness />);
  await user.click(
    first(await screen.findAllByRole("button", { name: "you" })),
  );
  return user;
}

/** Cut the host words `from`..`to` as numbered now, then let the server's view land. */
async function cut(
  user: ReturnType<typeof userEvent.setup>,
  from: number,
  to: number,
  span: Span,
) {
  const head = `h${cuts.length + 1}`;
  vi.mocked(submitDocumentCommand).mockResolvedValueOnce({
    type: "Applied",
    history_head_id: head,
  });
  act(() =>
    state().setSelection(
      {
        kind: "transcriptRange",
        trackId: "host",
        sourceId: null,
        startWordIndex: from,
        endWordIndex: to,
      },
      null,
    ),
  );
  await user.keyboard("{Backspace}");
  await waitFor(() => expect(state().rangeBusy).toBe(false));
  cuts = [...cuts, span];
  act(() => publish({ head }));
}

function tab() {
  const event = new KeyboardEvent("keydown", {
    key: "Tab",
    bubbles: true,
    cancelable: true,
  });
  act(() => {
    (document.activeElement ?? document.body).dispatchEvent(event);
  });
  return event;
}

/** Timeline intervals of the last command sent. */
function sentIntervals() {
  const [, , payload] = vi.mocked(submitDocumentCommand).mock.lastCall!;
  const { targets } = payload as {
    targets: { intervals: { start: number; end: number }[] }[];
  };
  return targets.flatMap((t) => t.intervals).map((i) => i.start);
}

const threeInOneTurn: Turn[] = [
  {
    track: "host",
    words: [
      ...youKnow(10),
      ["so", 11],
      ...youKnow(12),
      ["and", 13],
      ...youKnow(14),
    ],
  },
];

beforeEach(() => {
  vi.stubGlobal(
    "IntersectionObserver",
    class {
      observe() {}
      disconnect() {}
    },
  );
  vi.resetAllMocks();
  clearRegisteredCommands();
  registerDawCommands();
  registerCutToast();
  registerAfterCutNav();
  resetQueuedCutsForTests();
  resetFeedbackRepeatForTests();
  cuts = [];
  useDawStore.setState({
    stage: "edit",
    projectEpoch: 1,
    rangeBusy: false,
    shellBreakpoint: "desktop",
    feedbackToast: null,
    afterCut: null,
    scriptCollapsed: false,
    editSurface: "text",
  });
});

afterEach(() => {
  vi.unstubAllGlobals();
});

withTooltips();

describe("after a ripple cut renumbers the transcript", () => {
  it("Tab goes to the next match, not the one after", async () => {
    const user = await mount(threeInOneTurn);
    await cut(user, 0, 1, [10, 11]);
    tab();
    expect(selected()).toEqual(["host", null, 12]);
    expect(state().statusAnnouncement).toBe('"you know", 1 of 2');
  });

  it("Tab starts from where the cut was", async () => {
    const user = await mount(threeInOneTurn);
    await cut(user, 3, 4, [12, 13]);
    tab();
    expect(selected()).toEqual(["host", null, 14]);
    tab();
    expect(selected()).toEqual(["host", null, 10]);
  });

  it("Cut all cuts every match the toast counted, where each now plays", async () => {
    const user = await mount(threeInOneTurn);
    await cut(user, 0, 1, [10, 11]);
    expect(toast()).toContain("2 more like it");
    await user.click(screen.getByRole("button", { name: "Cut all" }));
    await waitFor(() => expect(submitDocumentCommand).toHaveBeenCalledTimes(2));
    expect(sentIntervals()).toEqual([11, 13]);
  });

  it("Tab takes another speaker's match before a later one of the same speaker", async () => {
    const user = await mount([
      { track: "host", words: [["so", 9], ...youKnow(10)] },
      { track: "guest", words: youKnow(11) },
      { track: "host", words: youKnow(14) },
    ]);
    await cut(user, 1, 2, [10, 11]);
    tab();
    expect(selected()).toEqual(["guest", null, 11]);
  });

  it("counts right after several cuts", async () => {
    const user = await mount([
      {
        track: "host",
        words: [
          ...youKnow(10),
          ...youKnow(11),
          ...youKnow(12),
          ...youKnow(13),
          ...youKnow(14),
        ],
      },
    ]);
    await cut(user, 0, 1, [10, 11]);
    expect(toast()).toContain("4 more like it");
    await cut(user, 0, 1, [11, 12]);
    expect(toast()).toContain("3 more like it");
    await cut(user, 2, 3, [13, 14]);
    expect(toast()).toContain("2 more like it");
    tab();
    expect(selected()).toEqual(["host", null, 14]);
  });

  it("keeps a match from another take recorded at the same times", async () => {
    const user = await mount([
      { track: "host", words: youKnow(10) },
      { track: "host", source: "take-2", offset: 20, words: youKnow(30) },
    ]);
    await cut(user, 0, 1, [10, 11]);
    expect(toast()).toContain("1 more like it");
    tab();
    expect(selected()).toEqual(["host", "take-2", 10]);
  });

  it("after Undo leaves Tab alone, and the next cut counts the words that came back", async () => {
    const user = await mount(threeInOneTurn);
    const before = state().project!.history!.head_id!;
    await cut(user, 0, 1, [10, 11]);
    cuts = [];
    act(() => publish({ head: before, canRedo: true }));
    expect(tab().defaultPrevented).toBe(false);
    await cut(user, 3, 4, [12, 13]);
    expect(toast()).toContain("2 more like it");
  });
});
