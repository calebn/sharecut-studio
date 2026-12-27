import {
  act,
  fireEvent,
  render,
  renderHook,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Suspense } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { SessionTakes } from "../../api";
import { clearRegisteredCommands } from "../../commands/execute";
import { registerDawCommands } from "../../commands/register";
import { resetDocumentAuthority } from "../../document/authorityState";
import type { DocumentSnapshot } from "../../document/projectPatch";
import { ReviewStage } from "../../review/ReviewStage";
import { useDawStore } from "../../state/dawStore";
import { applyServerSnapshot } from "../../test/applyServerSnapshot";
import { at, first, recordAt } from "../../test/at";
import { deferred } from "../../test/deferred";
import {
  minimalProject,
  pendingEditView,
  sampleComment,
  sampleTrack,
  sessionSuggestionView,
} from "../../test/fixtures";
import { stubViewportShell } from "../../test/viewportShell";
import { wireSnapshot } from "../../test/wireWords";
import type { CombinedUtterance } from "../../types/project";
import { ReviewHost } from "./ReviewHost";
import { useReviewQueue } from "./useReviewQueue";

const wire = vi.hoisted(() => ({
  detail: vi.fn(),
  correct: vi.fn(),
  approve: vi.fn(),
  acceptSession: vi.fn(),
  sessionTakes: vi.fn(),
  resolveComment: vi.fn(),
}));
vi.mock("../../services/offlineQueue/offlineAttention", () => ({
  useOfflineAttention: () => ({
    pending: 0,
    conflicts: [],
    recoverySelection: null,
    status: "ready",
    loaded: true,
    settling: false,
  }),
  dismissAllConflicts: vi.fn(),
  refreshOfflineAttention: vi.fn(),
}));
vi.mock("../../comments/useCommentActions", async (original) => ({
  ...(await original<typeof import("../../comments/useCommentActions")>()),
  setCommentResolved: wire.resolveComment,
}));
vi.mock("../../api/project", async (original) => ({
  ...(await original<typeof import("../../api/project")>()),
  // The server sends each word once; the mocks are written seated.
  loadDocumentState: (...args: unknown[]) =>
    Promise.resolve(wire.detail(...args)).then(wireSnapshot),
}));
vi.mock("../../api", async (original) => ({
  ...(await original<typeof import("../../api")>()),
  loadTranscriptCheck: async () => null,
  correctTranscriptWord: wire.correct,
  approveEdits: wire.approve,
  acceptSessionSuggestionCommand: wire.acceptSession,
  loadSessionTakes: wire.sessionTakes,
}));

let path = "";
let runs = 0;
const words = [
  {
    text: "anchor",
    start: 1.5,
    end: 1.95,
    confidence: 0.95,
    word_index: 0,
    mappable: true,
    timeline_start: 1.5,
    timeline_end: 1.95,
  },
  {
    text: "cut",
    start: 2.6,
    end: 2.85,
    confidence: 0.4,
    unsure: true,
    word_index: 1,
    mappable: false,
    timeline_start: null,
    timeline_end: null,
  },
  {
    text: "valid",
    start: 3.6,
    end: 3.9,
    confidence: 0.4,
    unsure: true,
    word_index: 2,
    mappable: true,
    timeline_start: 2.6,
    timeline_end: 2.9,
  },
  {
    text: "tail",
    start: 4,
    end: 4.2,
    confidence: 0.95,
    word_index: 3,
    mappable: true,
    timeline_start: 3,
    timeline_end: 3.2,
  },
];
function project(ready = true, changed = false, rolled = !ready) {
  const base = minimalProject();
  return minimalProject({
    tracks: [sampleTrack({ id: "host" })],
    clips: {
      clip_count: 2,
      tracks: {
        host: [
          {
            id: "left",
            source_start: 0,
            source_end: changed ? 3 : rolled ? 2.5 : 2,
            timeline_start: 0,
            timeline_end: changed ? 3 : rolled ? 2.5 : 2,
          },
          {
            id: "right",
            source_start: changed ? 4 : rolled ? 3.5 : 3,
            source_end: 60,
            timeline_start: changed ? 3 : rolled ? 2.5 : 2,
            timeline_end: 59,
          },
        ].map((clip) => ({
          ...clip,
          track_id: "host",
          source_id: null,
          recording_key: null,
          source_duration_sec: 60,
          fade_in_ms: 0,
          fade_out_ms: 0,
          join_in_mode: "fade",
        })),
      },
    },
    meta: { ...base.meta, hydration: { transcript_words: ready } },
    pending_edits: [
      pendingEditView({
        id: "p1",
        label: "Proposal",
        track_id: "host",
        timeline_start: 1.5,
        timeline_end: 3.2,
        unsure_words: [1, 2].map((i) => ({
          track_id: "host",
          source_id: null,
          word_index: i,
          text: at(words, i).text,
          confidence: 0.4,
        })),
      }),
    ],
    transcript: {
      utterances: [
        {
          track_id: "host",
          speaker: "Host",
          text: "anchor cut valid tail",
          start: 1.5,
          end: 4.2,
          timeline_start: 1.5,
          timeline_end: 3.2,
          timeline_spans: [{ start: 1.5, end: 3.2 }],
          mappable: true,
          ...(ready
            ? {
                words: changed
                  ? words.map((w) =>
                      w.word_index === 1
                        ? {
                            ...w,
                            mappable: true,
                            timeline_start: 2.6,
                            timeline_end: 2.85,
                          }
                        : w.word_index === 2
                          ? {
                              ...w,
                              mappable: false,
                              timeline_start: null,
                              timeline_end: null,
                            }
                          : w,
                    )
                  : words,
              }
            : {}),
        },
      ],
    },
  });
}

function restorationProject(restored: string | null, ready = true, offset = 0) {
  const result = project(ready);
  const leftEnd = restored === null ? 2 : 2.12;
  const rightStart = leftEnd + 0.2;
  result.clips.tracks.host = recordAt(result.clips.tracks, "host").map(
    (clip, index) =>
      index === 0
        ? {
            ...clip,
            source_end: leftEnd,
            timeline_start: offset,
            timeline_end: leftEnd + offset,
          }
        : {
            ...clip,
            source_start: rightStart,
            timeline_start: leftEnd + offset,
            timeline_end: 59.8 + offset,
          },
  );
  result.pending_edits = [];
  const word = (
    text: string,
    start: number,
    end: number,
    wordIndex: number,
    unsure = false,
  ) => {
    const shift = offset - (start >= rightStart ? 0.2 : 0);
    return {
      text,
      start,
      end,
      word_index: wordIndex,
      timing_target: {
        track_id: "host",
        source_id: null,
        word_index: wordIndex,
      },
      mappable: true,
      timeline_start: start + shift,
      timeline_end: end + shift,
      confidence: unsure ? 0.4 : 0.95,
      unsure,
    };
  };
  const active = [
    word("anchor", 1.5, 1.8, 0),
    ...(restored === null ? [] : [word(restored, 2.01, 2.1, 1, true)]),
    word("original", 2.33, 2.43, restored === null ? 1 : 2, true),
  ];
  const row: CombinedUtterance = {
    track_id: "host",
    source_id: null,
    speaker: "Host",
    start: 1.5,
    end: 2.43,
    text: active.map((w) => w.text).join(" "),
    timeline_start: 1.5 + offset,
    timeline_end: 2.23 + offset,
    timeline_spans: [{ start: 1.5 + offset, end: 2.23 + offset }],
    mappable: true,
    ...(ready ? { words: active } : {}),
  };
  result.transcript = { utterances: [row] };
  return result;
}

const interrupted = deferred<void>();
function App({ suspend = false }: { suspend?: boolean }) {
  const queue = useReviewQueue();
  if (suspend) throw interrupted.promise;
  return <ReviewStage {...queue.stageProps} />;
}
function HostApp() {
  return <ReviewHost />;
}
function publish(next: ReturnType<typeof project>, seq: number) {
  void act(() =>
    applyServerSnapshot({
      server_seq: seq,
      state_token: "test",
      project: next,
    }),
  );
}
beforeEach(() => {
  vi.clearAllMocks();
  wire.detail.mockReset();
  clearRegisteredCommands();
  registerDawCommands();
  path = `/tmp/review-hydration-${++runs}/episode.sharecut`;
  stubViewportShell("desktop");
  useDawStore.getState().hydrate(path, project());
  useDawStore.setState({
    stage: "review",
    guestMode: null,
    shellBreakpoint: "desktop",
  });
  resetDocumentAuthority(path);
  publish(project(), 1);
});
afterEach(() => resetDocumentAuthority());

it.each([true, false])(
  "keeps the committed second target while Detail is pending, draft open=%s",
  async (open) => {
    const request = deferred<DocumentSnapshot>();
    wire.detail.mockReturnValueOnce(request.promise);
    render(<App />);
    await userEvent.click(screen.getByRole("button", { name: /Proposal/ }));
    if (open) {
      await userEvent.click(screen.getByRole("button", { name: "Fix text" }));
      await userEvent.type(
        screen.getByRole("textbox", { name: "Corrected text for “valid”" }),
        " draft",
      );
    }
    const before = screen.queryByRole("textbox", {
      name: "Corrected text for “valid”",
    });
    const shell = project(false);
    publish(shell, 2);
    expect(wire.detail).toHaveBeenCalledOnce();
    expect(
      screen.getByText("“valid”", { selector: ".sys-sugg-unsure" }),
    ).toBeInTheDocument();
    expect(
      screen.queryByText("“cut”", { selector: ".sys-sugg-unsure" }),
    ).not.toBeInTheDocument();
    if (open) {
      const input = screen.getByRole("textbox", {
        name: "Corrected text for “valid”",
      });
      expect(input).toBe(before);
      expect(input).toHaveValue("valid draft");
      expect(screen.getByRole("button", { name: "Save" })).toBeGated();
      fireEvent.submit(input.closest("form")!);
      expect(wire.correct).not.toHaveBeenCalled();
    }
    await act(async () =>
      request.resolve({
        server_seq: 2,
        state_token: "test",
        project: project(),
      }),
    );
    if (open)
      expect(
        screen.getByRole("textbox", { name: "Corrected text for “valid”" }),
      ).toHaveValue("valid draft");
    else
      expect(
        screen.queryByRole("textbox", { name: /Corrected text/ }),
      ).not.toBeInTheDocument();
  },
);

it("keeps a draft through failed Detail and normal retry", async () => {
  const request = deferred<DocumentSnapshot>();
  const retry = deferred<DocumentSnapshot>();
  wire.detail
    .mockReturnValueOnce(request.promise)
    .mockReturnValueOnce(retry.promise);
  render(<App />);
  await userEvent.click(screen.getByRole("button", { name: /Proposal/ }));
  await userEvent.click(screen.getByRole("button", { name: "Fix text" }));
  const input = screen.getByRole("textbox", {
    name: "Corrected text for “valid”",
  });
  await userEvent.type(input, " retained");
  publish(project(false), 2);
  await act(async () => request.reject(new Error("Detail unavailable")));
  expect(input).toHaveValue("valid retained");
  expect(screen.getByRole("button", { name: "Save" })).toBeGated();
  expect(screen.getAllByText("The transcript didn't load")).toHaveLength(1);
  await userEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(wire.detail).toHaveBeenCalledTimes(2);
  expect(screen.getByRole("button", { name: "Try again" })).toBeGated();
  await act(async () =>
    retry.resolve({
      server_seq: 2,
      state_token: "test",
      project: project(true, false, true),
    }),
  );
  expect(
    screen.getByRole("textbox", { name: "Corrected text for “valid”" }),
  ).toBe(input);
  expect(input).toHaveValue("valid retained");
  expect(screen.getByRole("button", { name: "Save" })).toBeEnabled();
  expect(wire.correct).not.toHaveBeenCalled();
});

it("retires the draft when authoritative Detail genuinely changes the target", async () => {
  const request = deferred<DocumentSnapshot>();
  wire.detail.mockReturnValueOnce(request.promise);
  render(<App />);
  await userEvent.click(screen.getByRole("button", { name: /Proposal/ }));
  await userEvent.click(screen.getByRole("button", { name: "Fix text" }));
  await userEvent.type(
    screen.getByRole("textbox", { name: /Corrected text/ }),
    " discard",
  );
  publish(project(false), 2);
  await act(async () =>
    request.resolve({
      server_seq: 2,
      state_token: "test",
      project: project(true, true),
    }),
  );
  expect(
    screen.queryByRole("textbox", { name: /Corrected text/ }),
  ).not.toBeInTheDocument();
  expect(
    screen.getByText("“cut”", { selector: ".sys-sugg-unsure" }),
  ).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Fix text" }));
  expect(screen.getByRole("textbox", { name: /Corrected text/ })).toHaveValue(
    "cut",
  );
});

it.each(["restored", "original"])(
  "drops the old draft when Roll restores %s at the selected ordinal",
  async (restored) => {
    const request = deferred<DocumentSnapshot>();
    wire.detail.mockReturnValueOnce(request.promise);
    publish(restorationProject(null), 2);
    render(<App />);
    const unsure = within(screen.getByRole("region", { name: "Unsure words" }));
    await userEvent.click(unsure.getByRole("button", { name: /original/ }));
    await userEvent.click(screen.getByRole("button", { name: "Fix text" }));
    const draft = screen.getByRole("textbox", {
      name: "Corrected text for “original”",
    });
    await userEvent.type(draft, " draft for B");

    publish(restorationProject(null, true, 5), 3);
    expect(
      screen.getByRole("textbox", { name: "Corrected text for “original”" }),
    ).toBe(draft);
    expect(draft).toHaveValue("original draft for B");

    publish(restorationProject(restored, false, 5), 4);
    expect(draft).toHaveValue("original draft for B");
    expect(screen.getByRole("button", { name: "Save" })).toBeGated();
    fireEvent.submit(draft.closest("form")!);
    expect(wire.correct).not.toHaveBeenCalled();
    await act(async () =>
      request.resolve({
        server_seq: 4,
        state_token: "test",
        project: restorationProject(restored, true, 5),
      }),
    );

    expect(
      unsure.getAllByRole("button", { name: /original|restored/ }),
    ).toHaveLength(2);
    expect(
      screen.getByText(`“${restored}”`, { selector: ".sys-sugg-unsure" }),
    ).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Save" })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Fix text" }));
    const fresh = screen.getByRole("textbox", {
      name: `Corrected text for “${restored}”`,
    });
    expect(fresh).toHaveValue(restored);
    await userEvent.clear(fresh);
    await userEvent.type(fresh, "fresh correction");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(wire.correct).toHaveBeenCalledExactlyOnceWith(
      path,
      "host",
      1,
      "fresh correction",
      restored,
      null,
    );
  },
);

it.each(["desktop", "phone"] as const)(
  "disables exact-word Open in Edit during pending and failed Detail on %s",
  async (shell) => {
    const request = deferred<DocumentSnapshot>();
    const retry = deferred<DocumentSnapshot>();
    wire.detail
      .mockReturnValueOnce(request.promise)
      .mockReturnValueOnce(retry.promise);
    stubViewportShell(shell);
    useDawStore.setState({ shellBreakpoint: shell });
    render(<App />);
    const open = () => screen.getByRole("button", { name: "Open in Edit" });
    const select = async (name: RegExp) => {
      if (shell === "phone")
        await userEvent.click(
          screen.getByRole("button", { name: "Filter the queue" }),
        );
      await userEvent.click(screen.getByRole("button", { name }));
    };
    await select(/valid/);
    expect(open()).toBeEnabled();
    publish(project(false), 2);
    expect.soft(open()).toBeGated();
    expect
      .soft(open())
      .toHaveAccessibleDescription(
        "The transcript is loading. Wait for the words to load.",
      );
    await select(/Proposal/);
    expect(open()).toBeEnabled();
    await select(/valid/);
    await act(async () => request.reject(new Error("Detail unavailable")));
    expect.soft(open()).toBeGated();
    expect
      .soft(open())
      .toHaveAccessibleDescription("The transcript didn't load. Try again.");

    await select(/Proposal/);
    expect(open()).toBeEnabled();
    await userEvent.click(open());
    expect(useDawStore.getState().selection).toMatchObject({
      kind: "pending",
      id: "p1",
    });
    act(() => useDawStore.setState({ stage: "review" }));
    await select(/valid/);
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect.soft(open()).toBeGated();
    await act(async () =>
      retry.resolve({
        server_seq: 2,
        state_token: "test",
        project: project(true, false, true),
      }),
    );
    expect(open()).toBeEnabled();
    await userEvent.click(open());
    expect(useDawStore.getState().selection).toMatchObject({
      kind: "transcriptRange",
      startWordIndex: 2,
      endWordIndex: 2,
    });
  },
);

it.each(["path", "epoch"])(
  "does not retain a draft or target across a project %s change",
  async (change) => {
    render(<App />);
    await userEvent.click(screen.getByRole("button", { name: /Proposal/ }));
    await userEvent.click(screen.getByRole("button", { name: "Fix text" }));
    await userEvent.type(
      screen.getByRole("textbox", { name: /Corrected text/ }),
      " old project",
    );
    act(() => {
      if (change === "path")
        useDawStore.getState().hydrate(`${path}.other`, project(false));
      else
        useDawStore.setState((s) => ({
          project: project(false),
          projectEpoch: s.projectEpoch + 1,
        }));
    });
    expect(
      screen.queryByRole("textbox", { name: /Corrected text/ }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByText("“valid”", { selector: ".sys-sugg-unsure" }),
    ).not.toBeInTheDocument();
    expect(wire.correct).not.toHaveBeenCalled();
  },
);

it("does not publish the projection from an abandoned render", async () => {
  const request = deferred<DocumentSnapshot>();
  wire.detail.mockReturnValueOnce(request.promise);
  const view = render(
    <Suspense fallback={<p>Interrupted</p>}>
      <App />
    </Suspense>,
  );
  await userEvent.click(screen.getByRole("button", { name: /Proposal/ }));
  await userEvent.click(screen.getByRole("button", { name: "Fix text" }));
  await userEvent.type(
    screen.getByRole("textbox", { name: /Corrected text/ }),
    " committed",
  );
  act(() => {
    view.rerender(
      <Suspense fallback={<p>Interrupted</p>}>
        <App suspend />
      </Suspense>,
    );
    applyServerSnapshot({
      server_seq: 2,
      state_token: "test",
      project: project(true, true),
    });
  });
  expect(screen.getByText("Interrupted")).toBeInTheDocument();
  act(() => {
    applyServerSnapshot({
      server_seq: 3,
      state_token: "test",
      project: project(false),
    });
    view.rerender(
      <Suspense fallback={<p>Interrupted</p>}>
        <App />
      </Suspense>,
    );
  });
  expect(
    screen.getByRole("textbox", { name: "Corrected text for “valid”" }),
  ).toHaveValue("valid committed");
  await act(async () =>
    request.resolve({
      server_seq: 3,
      state_token: "test",
      project: project(true, false, true),
    }),
  );
  expect(screen.getByRole("button", { name: "Save" })).toBeEnabled();
});

it("replaces retained words with an authoritative empty result", async () => {
  const request = deferred<DocumentSnapshot>();
  wire.detail.mockReturnValueOnce(request.promise);
  render(<App />);
  publish(project(false), 2);
  const empty = project();
  empty.pending_edits = [];
  empty.transcript = { utterances: [] };
  await act(async () =>
    request.resolve({ server_seq: 2, state_token: "test", project: empty }),
  );
  expect(
    screen.queryByRole("region", { name: "Unsure words" }),
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: "Fix text" }),
  ).not.toBeInTheDocument();
});

it("rejects a stale word callback before the pending render commits", async () => {
  const request = deferred<DocumentSnapshot>();
  wire.detail.mockReturnValueOnce(request.promise);
  const view = renderHook(() => useReviewQueue());
  const decide = view.result.current.stageProps.onDecide;
  await act(async () => {
    applyServerSnapshot({
      server_seq: 2,
      state_token: "test",
      project: project(false),
    });
    await decide({ ids: ["word:host::2"], result: "applied", text: "unsafe" });
  });
  expect(wire.correct).not.toHaveBeenCalled();
  expect(
    view.result.current.stageProps.items.find(
      (item) => item.id === "word:host::2",
    )?.result,
  ).toBeUndefined();
});

it("does not reconstruct raw pending targets on an initial word-free shell", () => {
  act(() => useDawStore.getState().hydrate(`${path}.new`, project(false)));
  const view = renderHook(() => useReviewQueue());
  const proposal = view.result.current.stageProps.items.find(
    (item) => item.id === "edit:p1",
  );
  expect(
    view.result.current.stageProps.items.filter(
      (item) => item.kind === "unsure-word",
    ),
  ).toHaveLength(0);
  expect(proposal?.unsure).toBe(true);
  if (!proposal) throw new Error("Expected proposal");
  expect(
    view.result.current.stageProps.content(proposal).card.unsure,
  ).toBeUndefined();
});

it("keeps Deliver secondary until a word-free queue is authoritatively ready", async () => {
  const request = deferred<DocumentSnapshot>();
  wire.detail.mockReturnValueOnce(request.promise);
  const shell = project(false);
  shell.pending_edits = [];
  useDawStore.getState().hydrate(path, shell);
  publish(shell, 2);
  render(<HostApp />);

  await waitFor(() => expect(wire.detail).toHaveBeenCalledOnce());
  const deliver = screen.getByRole("button", { name: /Deliver/ });
  expect(deliver).not.toHaveClass("primary");
  expect(screen.queryByText(/of \d+ decided/)).toBeNull();
  expect(screen.queryByText("Nothing to decide")).toBeNull();

  const ready = project(true);
  ready.pending_edits = [];
  ready.transcript = {
    ...ready.transcript!,
    utterances: ready.transcript!.utterances.map((utterance) => ({
      ...utterance,
      words: utterance.words?.map((word) => ({
        ...word,
        confidence: 0.95,
        unsure: false,
      })),
    })),
  };
  await act(async () =>
    request.resolve({
      server_seq: 2,
      state_token: "test",
      project: ready,
    }),
  );

  expect(await screen.findByText(/0 of 0 decided/)).toBeVisible();
  expect(screen.getAllByText("Nothing to decide")).toHaveLength(1);
  expect(deliver).toHaveClass("primary");
});

it.each(["pending", "failed"])(
  "drops a retained proposal word step while Detail is %s and preserves its editor identity",
  async (phase) => {
    const request = deferred<DocumentSnapshot>();
    wire.detail.mockReturnValueOnce(request.promise);
    const view = renderHook(() => useReviewQueue());
    const proposal = view.result.current.stageProps.items.find(
      (item) => item.id === "edit:p1",
    );
    if (!proposal) throw new Error("Expected proposal");
    const before = view.result.current.stageProps.content(proposal).card.unsure;
    expect(before?.step).toEqual({ index: 1, total: 1 });

    publish(project(false), 2);
    if (phase === "failed")
      await act(async () => request.reject(new Error("Detail unavailable")));

    const retained = view.result.current.stageProps.items.find(
      (item) => item.id === "edit:p1",
    );
    if (!retained) throw new Error("Expected retained proposal");
    const after = view.result.current.stageProps.content(retained).card.unsure;
    expect(after?.step).toBeUndefined();
    expect(after?.editorIdentity).toEqual(before?.editorIdentity);
    expect(after?.disabledReason).toBeTruthy();
  },
);

it("says why a word Hear cannot play when the project has no tracks", async () => {
  const request = deferred<DocumentSnapshot>();
  wire.detail.mockReturnValueOnce(request.promise);
  const view = renderHook(() => useReviewQueue());
  const begin = vi.fn();
  const announce = vi.fn();
  publish(project(false), 2);
  const loaded = project(true, false, true);
  loaded.tracks = [];
  await act(async () =>
    request.resolve({ server_seq: 2, state_token: "test", project: loaded }),
  );
  useDawStore.setState({ beginAudition: begin, announceStatus: announce });
  await act(async () => {
    await view.result.current.stageProps.onHear("word:host::2", "A");
  });
  expect(begin).not.toHaveBeenCalled();
  expect(announce).toHaveBeenCalledWith("Import audio to play.", {
    tone: "error",
  });
});

it("ends follow when a word Hear starts", async () => {
  const view = renderHook(() => useReviewQueue());
  useDawStore.setState({ followingClientId: "other" });
  await act(async () => {
    await view.result.current.stageProps.onHear("word:host::2", "A");
  });
  expect(useDawStore.getState().followingClientId).toBeNull();
});

it.each(["pending", "failed"])(
  "does not use retained word coordinates for Hear or Open in Edit while %s",
  async (phase) => {
    const request = deferred<DocumentSnapshot>();
    wire.detail.mockReturnValueOnce(request.promise);
    const view = renderHook(() => useReviewQueue());
    const originalBegin = useDawStore.getState().beginAudition;
    const begin = vi.fn();
    useDawStore.setState({
      beginAudition: begin,
      playheadSec: 42,
      selection: null,
    });
    try {
      publish(project(false), 2);
      if (phase === "failed")
        await act(async () => request.reject(new Error("Detail unavailable")));
      await act(async () => {
        await view.result.current.stageProps.onHear("word:host::2", "A");
      });
      expect(begin).not.toHaveBeenCalled();
      await act(async () => {
        await view.result.current.stageProps.onOpenInEdit("word:host::2");
      });
      expect(useDawStore.getState().playheadSec).toBe(42);
      expect(useDawStore.getState().selection).toBeNull();
      expect(useDawStore.getState().stage).toBe("review");
      act(() => {
        void view.result.current.stageProps.onOpenInEdit("edit:p1");
      });
      expect(useDawStore.getState().selection).toMatchObject({
        kind: "pending",
        id: "p1",
      });
      if (phase === "pending") {
        const fresh = project(true, false, true);
        fresh.clips.tracks.host = recordAt(fresh.clips.tracks, "host").map(
          (clip) => ({
            ...clip,
            timeline_start: clip.timeline_start + 5.4,
            timeline_end: clip.timeline_end + 5.4,
          }),
        );
        fresh.transcript = {
          utterances: [
            {
              ...first(fresh.transcript!.utterances),
              timeline_start: 6.9,
              timeline_end: 8.6,
              timeline_spans: [{ start: 6.9, end: 8.6 }],
              words: words.map((word) => ({
                ...word,
                timeline_start:
                  word.timeline_start === null
                    ? null
                    : word.timeline_start + 5.4,
                timeline_end:
                  word.timeline_end === null ? null : word.timeline_end + 5.4,
              })),
            },
          ],
        };
        await act(async () =>
          request.resolve({
            server_seq: 2,
            state_token: "test",
            project: fresh,
          }),
        );
        await act(async () => {
          await view.result.current.stageProps.onHear("word:host::2", "A");
        });
        expect(begin).toHaveBeenCalledWith({ playheadSec: 6, untilSec: 10.3 });
        await act(async () => {
          await view.result.current.stageProps.onOpenInEdit("word:host::2");
        });
        expect(useDawStore.getState().playheadSec).toBe(8);
        expect(useDawStore.getState().selection).toMatchObject({
          kind: "transcriptRange",
          startWordIndex: 2,
          endWordIndex: 2,
        });
      }
    } finally {
      useDawStore.setState({ beginAudition: originalBegin });
    }
  },
);

it("releases a held cut when the same pending edit clears its unsure words", async () => {
  wire.approve.mockResolvedValueOnce({
    queued: false,
    count: 0,
    historyHead: null,
    held: [{ id: "p1", label: "Proposal", reason: "unsure_word" }],
  });
  const view = renderHook(() => useReviewQueue());
  const why = () => {
    const { items, content } = view.result.current.stageProps;
    const row = items.find((item) => item.id === "edit:p1");
    if (!row) throw new Error("Expected the pending proposal");
    return content(row).card.why;
  };
  const original = why();

  await act(async () => {
    await view.result.current.stageProps.onDecide({
      ids: ["edit:p1"],
      result: "applied",
    });
  });
  expect(wire.approve).toHaveBeenCalledOnce();
  expect(why()).toBe(
    "It has a word we're not sure of. Check the word first, then cut.",
  );

  const resolved = project();
  resolved.pending_edits = resolved.pending_edits?.map((edit) => ({
    ...edit,
    unsure_words: [],
  }));
  publish(resolved, 2);
  expect(why()).toEqual(original);

  publish(project(), 3);
  expect(why()).toEqual(original);
});

it("drops a removed session's confirmation and take details before its id returns", async () => {
  const staged = project();
  staged.session_suggestions = [
    sessionSuggestionView({
      kind: "replace",
      at_sec: null,
      from_sec: 1,
      to_sec: 2,
      take_count: 2,
      take_indexes: [0, 1],
    }),
  ];
  const nextDetails = deferred<SessionTakes>();
  wire.sessionTakes
    .mockResolvedValueOnce({
      suggestion_id: "ss-1",
      kind: "replace",
      selectable: true,
      selected_take: null,
      default_take: 1,
      takes: [
        {
          take_index: 1,
          duration_s: 1,
          word_count: 3,
          speech_text: null,
          chosen: false,
          default: true,
          acceptable: true,
          refusal: null,
        },
      ],
    } satisfies SessionTakes)
    .mockReturnValueOnce(nextDetails.promise);
  wire.acceptSession.mockResolvedValueOnce({
    needs_confirmation: { message: "Confirm", speech: { tracks: [] } },
  });

  publish(staged, 2);
  const view = renderHook(() => useReviewQueue());
  const content = () => {
    const props = view.result.current.stageProps;
    const row = props.items.find((item) => item.id === "session:ss-1");
    return row ? props.content(row) : undefined;
  };

  act(() => view.result.current.stageProps.onSelect("session:ss-1"));
  await waitFor(() =>
    expect(content()?.takes?.takes[1]?.words).toBe("3 words"),
  );
  await act(async () => {
    await view.result.current.stageProps.onDecide({
      ids: ["session:ss-1"],
      result: "applied",
    });
  });
  expect(content()?.confirm?.message).toBe(
    "This also removes speech from another track.",
  );

  publish({ ...staged, session_suggestions: [] }, 3);
  expect(content()).toBeUndefined();
  publish(staged, 4);
  act(() => view.result.current.stageProps.onSelect("session:ss-1"));

  expect(wire.sessionTakes).toHaveBeenCalledTimes(2);
  expect(content()?.confirm).toBeUndefined();
  expect(content()?.takes?.takes[1]?.words).toBeUndefined();
});

it("restores the earlier optimistic Reopen when a subsequent Resolve fails", async () => {
  const response = deferred<void>();
  wire.resolveComment
    .mockResolvedValueOnce(undefined)
    .mockReturnValueOnce(response.promise);
  publish({ ...project(), comments: [sampleComment({ resolved: true })] }, 2);
  const view = renderHook(() => useReviewQueue());
  const comment = () => {
    const item = view.result.current.stageProps.items.find(
      (row) => row.id === "comment:c1",
    );
    if (!item) throw new Error("Expected the comment");
    return item;
  };

  expect(comment().result).toBe("applied");
  render(view.result.current.stageProps.thread?.(comment()));
  await userEvent.click(screen.getByRole("button", { name: "Reopen" }));
  expect(wire.resolveComment).toHaveBeenNthCalledWith(
    1,
    "c1",
    false,
    expect.any(String),
  );
  expect(comment().result).toBeUndefined();

  act(() => view.result.current.stageProps.onResolve("comment:c1"));
  expect(wire.resolveComment).toHaveBeenNthCalledWith(
    2,
    "c1",
    true,
    expect.any(String),
  );
  expect(comment().result).toBe("applied");
  await act(async () => response.reject(new Error("Resolve failed")));
  expect(comment().result).toBeUndefined();
});

it("announces droppedChapterTitles on Review approval", async () => {
  const previousAnnounce = useDawStore.getState().announceStatus;
  const announce = vi.fn();
  useDawStore.setState({ announceStatus: announce });
  wire.approve.mockResolvedValueOnce({
    queued: false,
    count: 1,
    historyHead: "a1b2c3d4e5f6",
    held: [],
    droppedChapterTitles: ["Intro"],
  });
  const view = renderHook(() => useReviewQueue());
  try {
    await act(async () => {
      await view.result.current.stageProps.onDecide({
        ids: ["edit:p1"],
        result: "applied",
      });
    });
    expect(announce).toHaveBeenCalledWith(
      expect.any(String),
      expect.objectContaining({
        undo: "a1b2c3d4e5f6",
        droppedChapterTitles: ["Intro"],
      }),
    );
  } finally {
    useDawStore.setState({ announceStatus: previousAnnounce });
  }
});
