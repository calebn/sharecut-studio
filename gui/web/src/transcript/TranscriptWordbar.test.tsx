import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  loadWordTimingContext,
  saveWordTiming,
  type WordTimingContext,
} from "../api/transcriptTiming";
import { execute } from "../commands/execute";
import { registerTranscriptWordCommands } from "../commands/transcriptWord";
import {
  currentDocumentSeq,
  resetDocumentSeqForTests,
} from "../document/cursor";
import { useDawStore } from "../state/dawStore";
import { expectNoA11yViolations } from "../test/a11y";
import { minimalProject } from "../test/fixtures";
import {
  dragInterrupts,
  pageRotations,
  resetViewport,
  trackInterruptSignals,
} from "../test/pageInterrupts";
import { WaveformLayer } from "../timeline/WaveformLayer";
import { TranscriptWordbar, WordRunWordbar } from "./TranscriptWordbar";

vi.mock("../api/transcriptTiming", () => ({
  loadWordTimingContext: vi.fn(),
  saveWordTiming: vi.fn(),
}));
vi.mock("../timeline/WaveformLayer", () => ({
  WaveformLayer: vi.fn(() => <div>Source waveform</div>),
}));
const target = { track_id: "host", source_id: "extra", word_index: 1 };
const word = {
  text: "hello",
  start: 2,
  end: 2.5,
  word_index: 1,
  timing_target: target,
};
function context(): WordTimingContext {
  return {
    target,
    expected_token: "token",
    word,
    neighbors: [
      { word_index: 0, text: "before", start: 1, end: 2 },
      { word_index: 1, text: "hello", start: 2, end: 2.5 },
      { word_index: 2, text: "after", start: 3, end: 4 },
    ],
    media: {
      ref: "source:extra",
      duration_sec: 10,
      sample_rate: 1000,
      cache_key: "media-key",
    },
    window: { start: 1, end: 4 },
    warnings: [],
    transcript_gate: false,
  };
}
function setup() {
  return render(<TranscriptWordbar word={word} trackId="host" wordIndex={1} />);
}
async function ready() {
  await screen.findByRole("spinbutton", { name: "Word start" });
}
const handle = (which: "start" | "end") =>
  screen.getByTestId(`handle-${which}`);
/** 300 px for the 1 s to 4 s window: 100 px a second. */
function sizeWaveform() {
  const frame = document.querySelector<HTMLElement>(".wordbar-waveform")!;
  frame.getBoundingClientRect = () =>
    ({
      left: 0,
      width: 300,
      right: 300,
      top: 0,
      bottom: 120,
      height: 120,
    }) as DOMRect;
}
beforeEach(() => {
  vi.clearAllMocks();
  resetDocumentSeqForTests();
  useDawStore.getState().hydrate(
    "/tmp/timing",
    minimalProject({
      transcript: {
        utterances: [
          {
            track_id: "host",
            speaker: "Host",
            start: 2,
            end: 2.5,
            text: "hello",
            words: [word],
          },
        ],
      },
    }),
  );
  useDawStore.setState({
    sourcePreview: null,
    playheadSec: 42,
    isPlaying: false,
  });
  vi.mocked(loadWordTimingContext).mockImplementation(
    async (_path, _target, shown) => ({ ...context(), word: shown }),
  );
  vi.mocked(saveWordTiming).mockResolvedValue({
    changed: true,
    server_seq: currentDocumentSeq(),
  });
  registerTranscriptWordCommands();
});
it("handle drags stay local until one release, with independent source viewport", async () => {
  setup();
  await ready();
  sizeWaveform();
  fireEvent.pointerDown(handle("start"), { pointerId: 1 });
  for (const clientX of [101, 102, 110, 120])
    fireEvent.pointerMove(handle("start"), { pointerId: 1, clientX });
  expect(saveWordTiming).not.toHaveBeenCalled();
  expect(loadWordTimingContext).toHaveBeenCalledTimes(1);
  fireEvent.pointerUp(handle("start"), { pointerId: 1 });
  await waitFor(() => expect(saveWordTiming).toHaveBeenCalledTimes(1));
  expect(saveWordTiming).toHaveBeenCalledWith(
    "/tmp/timing",
    expect.objectContaining({ target }),
    2.2,
    2.5,
  );
  expect(useDawStore.getState().playheadSec).toBe(42);
  expect(vi.mocked(WaveformLayer).mock.calls.at(-1)?.[0]).toMatchObject({
    mediaRef: "source:extra",
    mediaStartSec: 1,
    viewport: { scrollLeft: 0 },
  });
});
it("names the neighboring words as a group", async () => {
  setup();
  await ready();
  const group = screen.getByRole("group", { name: "Neighboring words" });
  expect(group).toHaveTextContent("before");
  expect(group).toHaveTextContent("after");
});
it("has Start and End Scrub fields and Hear, and no Apply, Cancel, number or range inputs", async () => {
  const view = setup();
  await ready();
  expect(screen.getByRole("spinbutton", { name: "Word end" })).toBeVisible();
  expect(screen.getByRole("button", { name: "Hear" })).toBeVisible();
  expect(screen.getAllByRole("button").map((b) => b.textContent)).toEqual([
    "Hear",
  ]);
  expect(view.container.querySelector('input[type="range"]')).toBeNull();
  expect(view.container.querySelector('input[type="number"]')).toBeNull();
  await expectNoA11yViolations(view.container);
});
it("a field commit saves on its own, and an invalid span writes nothing", async () => {
  setup();
  await ready();
  const end = screen.getByRole("spinbutton", { name: "Word end" });
  end.focus();
  fireEvent.keyDown(end, { key: "Enter" });
  fireEvent.change(document.activeElement as HTMLInputElement, {
    target: { value: "3.2" },
  });
  fireEvent.keyDown(document.activeElement as HTMLInputElement, {
    key: "Enter",
  });
  await waitFor(() => expect(saveWordTiming).toHaveBeenCalledTimes(1));
  expect(saveWordTiming).toHaveBeenCalledWith(
    "/tmp/timing",
    expect.objectContaining({ target }),
    2,
    3.2,
  );
});
it.each(["pointerCancel", "escape"])(
  "%s during a drag cancels without writing",
  async (action) => {
    setup();
    await ready();
    sizeWaveform();
    fireEvent.pointerDown(handle("start"), { pointerId: 1 });
    fireEvent.pointerMove(handle("start"), { pointerId: 1, clientX: 120 });
    expect(
      screen.getByRole("spinbutton", { name: "Word start" }),
    ).toHaveAttribute("aria-valuenow", "2.2");
    if (action === "escape")
      fireEvent.keyDown(handle("start"), { key: "Escape" });
    else fireEvent.pointerCancel(handle("start"), { pointerId: 1 });
    fireEvent.pointerUp(handle("start"), { pointerId: 1 });
    expect(
      screen.getByRole("spinbutton", { name: "Word start" }),
    ).toHaveAttribute("aria-valuenow", "2");
    expect(saveWordTiming).not.toHaveBeenCalled();
  },
);
describe("a page interrupt mid-drag", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    resetViewport();
  });
  const valueNow = () =>
    screen
      .getByRole("spinbutton", { name: "Word start" })
      .getAttribute("aria-valuenow");
  const drag = async () => {
    setup();
    await ready();
    sizeWaveform();
    fireEvent.pointerDown(handle("start"), { pointerId: 1 });
    fireEvent.pointerMove(handle("start"), { pointerId: 1, clientX: 120 });
    expect(valueNow()).toBe("2.2");
  };

  it.each(Object.entries(dragInterrupts))(
    "%s restores the saved bounds without writing, and a later release does nothing",
    async (_name, interrupt) => {
      await drag();
      interrupt();
      expect(valueNow()).toBe("2");
      fireEvent.pointerUp(handle("start"), { pointerId: 1 });
      expect(valueNow()).toBe("2");
      expect(saveWordTiming).not.toHaveBeenCalled();
    },
  );

  it("keeps the drag through a height-only resize", async () => {
    await drag();
    pageRotations.heightResize();
    expect(valueNow()).toBe("2.2");
    fireEvent.pointerUp(handle("start"), { pointerId: 1 });
    await waitFor(() => expect(saveWordTiming).toHaveBeenCalledTimes(1));
  });

  it("saves once on a normal release, and an interrupt after it reverts nothing", async () => {
    const tracked = trackInterruptSignals();
    await drag();
    fireEvent.pointerUp(handle("start"), { pointerId: 1 });
    dragInterrupts.blur();
    await waitFor(() => expect(saveWordTiming).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(valueNow()).toBe("2.2"));
    expect(tracked.registered()).toBeGreaterThan(0);
  });

  it("a release the busy guard refused leaves the context window and draft alone", async () => {
    let finish!: (value: { changed: true; server_seq: number }) => void;
    vi.mocked(saveWordTiming).mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          finish = resolve as typeof finish;
        }),
    );
    await drag();
    const mark = () =>
      document
        .querySelector<HTMLElement>('[data-boundary="start"]')
        ?.style.getPropertyValue("--wordbar-position");
    fireEvent.pointerUp(handle("start"), { pointerId: 1 });
    await waitFor(() => expect(saveWordTiming).toHaveBeenCalledTimes(1));
    const placed = mark();
    fireEvent.pointerMove(handle("start"), { pointerId: 1, clientX: 290 });
    fireEvent.pointerUp(handle("start"), { pointerId: 1 });
    expect(mark()).toBe(placed);
    expect(valueNow()).toBe("2.2");
    await act(async () =>
      finish({ changed: true, server_seq: currentDocumentSeq() }),
    );
    expect(saveWordTiming).toHaveBeenCalledTimes(1);
  });

  it("an interrupt after a release the busy guard refused does not revert the drag", async () => {
    let finish!: (value: { changed: true; server_seq: number }) => void;
    vi.mocked(saveWordTiming).mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          finish = resolve as typeof finish;
        }),
    );
    await drag();
    fireEvent.pointerUp(handle("start"), { pointerId: 1 });
    await waitFor(() => expect(saveWordTiming).toHaveBeenCalledTimes(1));
    fireEvent.pointerDown(handle("end"), { pointerId: 2 });
    fireEvent.pointerUp(handle("end"), { pointerId: 2 });
    dragInterrupts.blur();
    await act(async () =>
      finish({ changed: true, server_seq: currentDocumentSeq() }),
    );
    await waitFor(() => expect(valueNow()).toBe("2.2"));
    expect(saveWordTiming).toHaveBeenCalledTimes(1);
  });
});
it("Hear uses raw source identity without changing the global clock, and unmount releases ownership", async () => {
  const view = setup();
  await ready();
  fireEvent.click(screen.getByRole("button", { name: "Hear" }));
  expect(useDawStore.getState().sourcePreview).toMatchObject({
    media: {
      kind: "raw",
      trackId: "host",
      sourceId: "extra",
      cacheKey: "media-key",
    },
    startSec: 1.85,
    endSec: 2.65,
  });
  expect(useDawStore.getState().playheadSec).toBe(42);
  expect(screen.getByRole("button", { name: "Stop" })).toBeVisible();
  view.unmount();
  expect(useDawStore.getState().sourcePreview).toBeNull();
});
it("stale save requires reload and never silently retries", async () => {
  vi.mocked(saveWordTiming).mockRejectedValue(
    new Error("Recording changed. Reopen Adjust timing."),
  );
  setup();
  await ready();
  sizeWaveform();
  fireEvent.pointerDown(handle("start"), { pointerId: 1 });
  fireEvent.pointerMove(handle("start"), { pointerId: 1, clientX: 120 });
  fireEvent.pointerUp(handle("start"), { pointerId: 1 });
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "Recording changed",
  );
  expect(saveWordTiming).toHaveBeenCalledTimes(1);
  expect(screen.queryByRole("spinbutton")).not.toBeInTheDocument();
});
it("adjust timing selects the word and opens its Inspector, and needs a precise source word", async () => {
  useDawStore.setState({ selection: null, inspectorKey: null });
  await act(async () => {
    expect(
      await execute("transcript.adjustTiming", {
        trackId: "host",
        wordIndex: 1,
      }),
    ).toEqual({ status: "ok" });
  });
  expect(useDawStore.getState().selection).toMatchObject({
    kind: "transcriptRange",
    trackId: "host",
    startWordIndex: 1,
  });
  expect(useDawStore.getState().inspectorKey).not.toBeNull();
  expect(
    await execute("transcript.adjustTiming", {
      trackId: "missing",
      wordIndex: 1,
    }),
  ).toMatchObject({ status: "disabled" });
});
it("reports queued timing without showing a saved draft", async () => {
  vi.mocked(saveWordTiming).mockResolvedValue({ queued: true });
  setup();
  await ready();
  sizeWaveform();
  fireEvent.pointerDown(handle("start"), { pointerId: 1 });
  fireEvent.pointerMove(handle("start"), { pointerId: 1, clientX: 120 });
  fireEvent.pointerUp(handle("start"), { pointerId: 1 });
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "Timing is queued",
  );
});
it("remounts when null source identity changes to a recording literally named primary", async () => {
  const primary = { ...word, timing_target: { ...target, source_id: null } };
  const view = render(
    <TranscriptWordbar word={primary} trackId="host" wordIndex={1} />,
  );
  await ready();
  fireEvent.click(screen.getByRole("button", { name: "Hear" }));
  view.rerender(
    <TranscriptWordbar
      word={{ ...word, timing_target: { ...target, source_id: "primary" } }}
      trackId="host"
      wordIndex={1}
    />,
  );
  await waitFor(() => expect(loadWordTimingContext).toHaveBeenCalledTimes(2));
  expect(
    vi.mocked(loadWordTimingContext).mock.calls.at(-1)?.[1].source_id,
  ).toBe("primary");
  expect(useDawStore.getState().sourcePreview).toBeNull();
});

describe("a word run", () => {
  const runTarget = { ...target, word_index: 0, end_word_index: 2 };
  const run = {
    target: runTarget,
    word: { text: "before hello after", start: 1, end: 4 },
  };
  beforeEach(() => {
    vi.mocked(loadWordTimingContext).mockImplementation(
      async (_path, shownTarget, shown) => ({
        ...context(),
        target: shownTarget,
        word: { ...shown, ignored: false },
        window: { start: 0, end: 5 },
      }),
    );
  });
  async function runReady() {
    render(<WordRunWordbar run={run} />);
    await screen.findByRole("spinbutton", { name: "Run start" });
  }

  it("loads the run as one word and saves both outer edges in one change", async () => {
    await runReady();
    expect(loadWordTimingContext).toHaveBeenCalledWith(
      "/tmp/timing",
      runTarget,
      run.word,
    );
    expect(
      screen.getByRole("region", { name: "Word run timing" }),
    ).toBeTruthy();
    expect(screen.getByRole("spinbutton", { name: "Run end" })).toBeTruthy();
    // 300 px for the 0 s to 5 s window: 60 px a second.
    const frame = document.querySelector<HTMLElement>(".wordbar-waveform")!;
    frame.getBoundingClientRect = () =>
      ({
        left: 0,
        width: 300,
        right: 300,
        top: 0,
        bottom: 120,
        height: 120,
      }) as DOMRect;
    fireEvent.pointerDown(handle("end"), { pointerId: 1 });
    fireEvent.pointerMove(handle("end"), { pointerId: 1, clientX: 270 });
    fireEvent.pointerUp(handle("end"), { pointerId: 1 });
    await waitFor(() => expect(saveWordTiming).toHaveBeenCalledTimes(1));
    expect(saveWordTiming).toHaveBeenCalledWith(
      "/tmp/timing",
      expect.objectContaining({ target: runTarget }),
      1,
      4.5,
    );
  });

  it("stops a dragged edge short of the run's inner words", async () => {
    await runReady();
    const frame = document.querySelector<HTMLElement>(".wordbar-waveform")!;
    frame.getBoundingClientRect = () =>
      ({
        left: 0,
        width: 300,
        right: 300,
        top: 0,
        bottom: 120,
        height: 120,
      }) as DOMRect;
    // Dragging the start to 3 s would pass the first word's end (2 s).
    fireEvent.pointerDown(handle("start"), { pointerId: 1 });
    fireEvent.pointerMove(handle("start"), { pointerId: 1, clientX: 180 });
    fireEvent.pointerUp(handle("start"), { pointerId: 1 });
    await waitFor(() => expect(saveWordTiming).toHaveBeenCalledTimes(1));
    expect(saveWordTiming).toHaveBeenCalledWith(
      "/tmp/timing",
      expect.anything(),
      1.999,
      4,
    );
  });
  it("moves the end of a run whose first word has no length", async () => {
    vi.mocked(loadWordTimingContext).mockImplementation(
      async (_path, shownTarget, shown) => ({
        ...context(),
        target: shownTarget,
        word: { ...shown, ignored: false },
        neighbors: [
          { word_index: 0, text: "before", start: 1, end: 1 },
          { word_index: 1, text: "hello", start: 2, end: 2.5 },
          { word_index: 2, text: "after", start: 3, end: 4 },
        ],
        window: { start: 0, end: 5 },
      }),
    );
    await runReady();
    const frame = document.querySelector<HTMLElement>(".wordbar-waveform")!;
    frame.getBoundingClientRect = () =>
      ({
        left: 0,
        width: 300,
        right: 300,
        top: 0,
        bottom: 120,
        height: 120,
      }) as DOMRect;
    fireEvent.pointerDown(handle("end"), { pointerId: 1 });
    fireEvent.pointerMove(handle("end"), { pointerId: 1, clientX: 270 });
    fireEvent.pointerUp(handle("end"), { pointerId: 1 });
    await waitFor(() => expect(saveWordTiming).toHaveBeenCalledTimes(1));
    expect(saveWordTiming).toHaveBeenCalledWith(
      "/tmp/timing",
      expect.anything(),
      1,
      4.5,
    );
  });

  it("keeps a dragged run within the length the Wordbar times", async () => {
    vi.mocked(loadWordTimingContext).mockImplementation(
      async (_path, shownTarget, shown) => ({
        ...context(),
        target: shownTarget,
        word: { ...shown, ignored: false },
        window: { start: 0, end: 15 },
        media: { ...context().media, duration_sec: 20 },
      }),
    );
    await runReady();
    const frame = document.querySelector<HTMLElement>(".wordbar-waveform")!;
    frame.getBoundingClientRect = () =>
      ({
        left: 0,
        width: 300,
        right: 300,
        top: 0,
        bottom: 120,
        height: 120,
      }) as DOMRect;
    // 20 px a second: 280 px is 14 s, past the 1 s start plus 10 s.
    fireEvent.pointerDown(handle("end"), { pointerId: 1 });
    fireEvent.pointerMove(handle("end"), { pointerId: 1, clientX: 280 });
    fireEvent.pointerUp(handle("end"), { pointerId: 1 });
    await waitFor(() => expect(saveWordTiming).toHaveBeenCalledTimes(1));
    expect(saveWordTiming).toHaveBeenCalledWith(
      "/tmp/timing",
      expect.anything(),
      1,
      11,
    );
  });
});
