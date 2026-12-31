import { readFileSync } from "node:fs";
import { join } from "node:path";
import { act, renderHook, waitFor } from "@testing-library/react";
import { type ReactNode, useEffect, useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  type HostRoom,
  NO_HOST_CAMERA,
  type RecordSessionParticipant,
  useRecordHostStore,
} from "../../record";
import { HostRoomProvider } from "../../record/hostRoomContext";
import {
  markTranscriptCheckDone,
  resetTranscriptCheckCache,
  waiveTranscriptCheckStatus,
} from "../../review/transcriptCheckCache";
import { useDawStore } from "../../state/dawStore";
import { deferred } from "../../test/deferred";
import {
  minimalProject,
  pendingEditView,
  recordSnapshot,
  sampleComment,
  sessionSuggestionView,
} from "../../test/fixtures";
import { SRC_ROOT, srcRelative, walkTsFiles } from "../../test/sourceFiles";
import type {
  CombinedUtterance,
  TranscriptCheckStatus,
} from "../../types/project";
import { useRecordBadge, useStageBadges } from "./useStageBadges";

const room = (micLossNeedsAttention: boolean) =>
  ({
    micLossNeedsAttention,
    captureUnavailable: false,
    noAudioNeedsAttention: false,
  }) as HostRoom;

const wrap =
  (value: HostRoom) =>
  ({ children }: { children: ReactNode }) => (
    <HostRoomProvider value={value}>{children}</HostRoomProvider>
  );

describe("useStageBadges mic loss", () => {
  beforeEach(() => {
    useDawStore.setState({ stage: "edit", statusAnnouncement: "" });
  });

  it("badges Record and announces once when the mic stops on another stage", () => {
    const { result, rerender } = renderHook(() => useStageBadges(), {
      wrapper: wrap(room(true)),
    });
    expect(result.current.record).toEqual({ kind: "failed" });
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "Your mic stopped. Open Record to reconnect it.",
    );
    useDawStore.setState({ statusAnnouncement: "" });
    rerender();
    expect(useDawStore.getState().statusAnnouncement).toBe("");
  });

  it("stays quiet on the Record stage", () => {
    useDawStore.setState({ stage: "record" });
    const { result } = renderHook(() => useStageBadges(), {
      wrapper: wrap(room(true)),
    });
    expect(result.current.record).toBeUndefined();
    expect(useDawStore.getState().statusAnnouncement).toBe("");
  });
});

describe("the host's video stops while another stage is open", () => {
  const live = {
    snapshot: recordSnapshot({ state: "recording", take_index: 1 }),
    state: "recording",
    capture: {},
    upload: { error: null, recoverable: false },
    hostSegments: [],
  } as unknown as HostRoom;
  const stop = (takeIndex: number) =>
    act(() =>
      useRecordHostStore.setState({
        hostVideo: {
          saving: false,
          stopped: { why: "disk_full", takeIndex },
          held: true,
          stuck: false,
        },
      }),
    );
  const said = () => useDawStore.getState().statusAnnouncement;

  beforeEach(() => {
    useDawStore.setState({ stage: "edit", statusAnnouncement: "" });
    useRecordHostStore.setState({ snapshot: live.snapshot });
  });

  afterEach(() => {
    useRecordHostStore.setState(useRecordHostStore.getInitialState(), true);
  });

  it("adds the needs-attention dot and says it once", () => {
    const { result, rerender } = renderHook(
      () => ({ stages: useStageBadges(), record: useRecordBadge() }),
      { wrapper: wrap(live) },
    );
    // A stop in the take before this one says nothing of this one.
    stop(0);
    expect(result.current.record).toMatchObject({ kind: "live", alert: false });
    expect(said()).toBe("");
    stop(1);
    expect(result.current.record).toMatchObject({ kind: "live", alert: true });
    expect(result.current.stages.record).toBeUndefined();
    expect(said()).toBe(
      "Your video isn't being recorded. Open Record to see why.",
    );
    useDawStore.setState({ statusAnnouncement: "" });
    rerender();
    expect(said()).toBe("");
  });

  it("does the same for a camera that went away", () => {
    const { result } = renderHook(
      () => ({ stages: useStageBadges(), record: useRecordBadge() }),
      { wrapper: wrap(live) },
    );
    act(() =>
      useRecordHostStore
        .getState()
        .setHostCamera({ ...NO_HOST_CAMERA, lost: true }),
    );
    expect(result.current.record).toMatchObject({ alert: true });
    expect(said()).toMatch(/^Your video isn't being recorded\./);
  });

  it("stays quiet on Record, whose Alert slot says why", () => {
    useDawStore.setState({ stage: "record" });
    renderHook(() => useStageBadges(), { wrapper: wrap(live) });
    stop(1);
    expect(said()).toBe("");
  });
});

describe("useStageBadges recovery needs_attention", () => {
  const needsAttentionSession = {
    session_id: "s1",
    number: 1,
    planned_number: 1,
    name: null,
    state: "ended" as const,
    target_kind: "end" as const,
    takes: [{ take_index: 0, recording_ms: 10_000 }],
    participants: [
      {
        participant_id: "p_ava",
        display_name: "Ava",
        role: "guest" as const,
        track_id: "t_ava",
        recovery_status: "needs_attention" as const,
        missing_takes: [0],
        landed_takes: [],
        land_failed_takes: [0],
        conflict_reason: "partial_already_placed" as const,
        recovery_link: null,
      },
    ],
    landed: true,
    ended_at: "2026-12-01T12:00:00Z",
  };

  beforeEach(() => {
    useDawStore.setState({
      stage: "edit",
      projectPath: "/tmp/ep.sharecut",
      statusAnnouncement: "",
    });
    useRecordHostStore.setState({
      recoverySessionsProject: "/tmp/ep.sharecut",
      recoverySessions: [needsAttentionSession],
    });
  });

  afterEach(() => {
    useRecordHostStore.setState({
      recoverySessionsProject: null,
      recoverySessions: [],
    });
  });

  it("shows a failed/attention badge on Record when a participant needs attention off-stage", () => {
    const { result } = renderHook(() => useStageBadges(), {
      wrapper: wrap(room(false)),
    });
    expect(result.current.record).toEqual({ kind: "failed" });
  });

  it("badges a stored recording that needs attention, never an unmatched one", () => {
    const item = (reason: "other" | "unmatched") => ({
      envelope_id: reason,
      state: "needs_attention" as const,
      reason,
      kind: null,
      take_index: null,
      session_id: null,
      sent_at: "2026-12-24T09:12:00+00:00",
      delete_by: "2999-01-09T14:05:00+00:00",
      duration_ms: 1,
    });
    const badges = () => renderHook(() => useStageBadges()).result;
    useDawStore.setState({ stage: "edit", projectPath: "/tmp/ep.sharecut" });
    const set = (reason: "other" | "unmatched") =>
      act(() =>
        useRecordHostStore
          .getState()
          .setRecoverySessions("/tmp/ep.sharecut", [], Date.now(), [
            item(reason),
          ]),
      );
    set("unmatched");
    const result = badges();
    expect(result.current.record).toBeUndefined();
    set("other");
    expect(result.current.record).toBeDefined();
  });

  it("drops the badge for a recording it cannot open once the take has arrived", () => {
    const person = (missing: number[]) => ({
      ...needsAttentionSession,
      participants: [
        {
          ...(needsAttentionSession
            .participants[0] as RecordSessionParticipant),
          recovery_status: missing.length
            ? ("incomplete" as const)
            : ("received" as const),
          missing_takes: missing,
          land_failed_takes: [],
          inbox: [
            {
              envelope_id: "a",
              state: "needs_attention" as const,
              reason: "no_key" as const,
              kind: "take" as const,
              take_index: 0,
              session_id: "s1",
              sent_at: "2026-12-24T09:12:00+00:00",
              delete_by: "2999-01-09T14:05:00+00:00",
              duration_ms: 1,
            },
          ],
        },
      ],
    });
    useDawStore.setState({ stage: "edit", projectPath: "/tmp/ep.sharecut" });
    const set = (missing: number[]) =>
      act(() =>
        useRecordHostStore
          .getState()
          .setRecoverySessions(
            "/tmp/ep.sharecut",
            [person(missing)],
            Date.now(),
          ),
      );
    set([0]);
    const { result } = renderHook(() => useStageBadges());
    expect(result.current.record).toBeDefined();
    set([]);
    expect(result.current.record).toBeUndefined();
  });

  it("hides the recovery badge when on Record or for another project", () => {
    useDawStore.setState({ stage: "record" });
    const onRecord = renderHook(() => useStageBadges(), {
      wrapper: wrap(room(false)),
    });
    expect(onRecord.result.current.record).toBeUndefined();

    useDawStore.setState({ stage: "edit", projectPath: "/tmp/other.sharecut" });
    const otherProject = renderHook(() => useStageBadges(), {
      wrapper: wrap(room(false)),
    });
    expect(otherProject.result.current.record).toBeUndefined();
  });
});

describe("useRecordBadge", () => {
  beforeEach(() => {
    useDawStore.setState({ stage: "edit" });
  });

  it("re-renders its reader only when the badge changes", () => {
    const renders = vi.fn();
    const waiting = (extra: object = {}) =>
      ({
        snapshot: {
          session_id: "s1",
          state: "lobby",
          take_index: -1,
          participants: [
            {
              participant_id: "a",
              role: "guest",
              display_name: "a",
              connected: true,
              consented: null,
            },
          ],
        },
        state: "lobby",
        capture: {},
        upload: { error: null, recoverable: false },
        hostSegments: [],
        ...extra,
      }) as unknown as HostRoom;
    let setRoom: (room: HostRoom) => void = () => {};
    function Switchable({ children }: { children: ReactNode }) {
      const [value, set] = useState(waiting());
      useEffect(() => {
        setRoom = set;
      }, [set]);
      return <HostRoomProvider value={value}>{children}</HostRoomProvider>;
    }
    const { result } = renderHook(
      () => {
        renders();
        return useRecordBadge();
      },
      { wrapper: Switchable },
    );
    expect(result.current).toEqual({ kind: "waiting", count: 1 });
    const before = renders.mock.calls.length;
    act(() => setRoom(waiting({ unrelated: 1 })));
    expect(renders).toHaveBeenCalledTimes(before);
    act(() => setRoom(waiting({ state: "paused" })));
    expect(result.current).toEqual({ kind: "paused", alert: false });
    expect(renders.mock.calls.length).toBeGreaterThan(before);
  });
});

describe("useRecordBadge mic", () => {
  const open = {
    snapshot: {
      session_id: "s1",
      state: "lobby",
      take_index: -1,
      participants: [],
    },
    state: "lobby",
    capture: {},
    upload: { error: null, recoverable: false },
    hostSegments: [],
    micLive: true,
  } as unknown as HostRoom;

  it("says Mic on away from Record and nothing on it", () => {
    useDawStore.setState({ stage: "edit" });
    const away = renderHook(() => useRecordBadge(), { wrapper: wrap(open) });
    expect(away.result.current).toEqual({ kind: "mic" });
    act(() =>
      useRecordHostStore
        .getState()
        .setHostCamera({ ...NO_HOST_CAMERA, on: true }),
    );
    expect(away.result.current).toEqual({ kind: "mic", camera: true });
    act(() => useRecordHostStore.getState().setHostCamera(NO_HOST_CAMERA));
    useDawStore.setState({ stage: "record" });
    const onRecord = renderHook(() => useRecordBadge(), {
      wrapper: wrap(open),
    });
    expect(onRecord.result.current).toEqual({ kind: "idle" });
  });
});

describe("useStageBadges pending cuts for a guest", () => {
  const join = (caps: string[]) => {
    useDawStore
      .getState()
      .hydrate(
        "share:tok",
        minimalProject({ pending_edits: [pendingEditView()] }),
        caps.includes("edit") ? "edit" : "comment",
        caps,
      );
  };

  it("counts an Editor's pending cuts, which the stubbed impact reports as zero", () => {
    join(["view", "comment", "edit"]);
    const { result } = renderHook(() => useStageBadges(), {
      wrapper: wrap(room(false)),
    });
    expect(result.current.review).toEqual({ kind: "needs-you", count: 1 });
  });

  it("counts what the queue lists, not every pending row", () => {
    useDawStore.getState().hydrate(
      "share:tok",
      minimalProject({
        pending_edits: [
          pendingEditView(),
          pendingEditView({ id: "p2", review_required: false }),
          pendingEditView({ id: "p3", applied: true }),
        ],
      }),
      "edit",
      ["view", "comment", "edit"],
    );
    const { result } = renderHook(() => useStageBadges(), {
      wrapper: wrap(room(false)),
    });
    expect(result.current.review).toEqual({ kind: "needs-you", count: 1 });
  });

  it("leaves an Editor's unsure-word cut out of the count, as the queue holds it for the host", () => {
    useDawStore.getState().hydrate(
      "share:tok",
      minimalProject({
        pending_edits: [
          pendingEditView(),
          pendingEditView({
            id: "p2",
            unsure_words: [
              {
                track_id: "t",
                source_id: null,
                word_index: 1,
                text: "maybe",
                confidence: 0.4,
              },
            ],
          }),
        ],
      }),
      "edit",
      ["view", "comment", "edit"],
    );
    const { result } = renderHook(() => useStageBadges(), {
      wrapper: wrap(room(false)),
    });
    expect(result.current.review).toEqual({ kind: "needs-you", count: 1 });
  });

  it("leaves a Commenter without the count", () => {
    join(["view", "comment"]);
    const { result } = renderHook(() => useStageBadges(), {
      wrapper: wrap(room(false)),
    });
    expect(result.current.review).toBeUndefined();
  });
});

describe("useStageBadges pickups", () => {
  const suggestions = [
    sessionSuggestionView(),
    sessionSuggestionView({ id: "ss-2" }),
  ];

  it("adds the host's staged record sessions to the Review badge", () => {
    useDawStore
      .getState()
      .hydrate(
        "/tmp/badge/episode.sharecut",
        minimalProject({ session_suggestions: suggestions }),
      );
    useDawStore.setState({ guestMode: null });
    const { result } = renderHook(() => useStageBadges(), {
      wrapper: wrap(room(false)),
    });
    expect(result.current.review).toEqual({ kind: "needs-you", count: 2 });
  });

  it("never counts them for a share session", () => {
    useDawStore
      .getState()
      .hydrate(
        "share:tok",
        minimalProject({ session_suggestions: suggestions }),
        "edit",
        ["view", "comment", "edit"],
      );
    const { result } = renderHook(() => useStageBadges(), {
      wrapper: wrap(room(false)),
    });
    expect(result.current.review).toBeUndefined();
  });
});

describe("muted-speech tap callers", () => {
  const callers = (name: string) =>
    walkTsFiles(SRC_ROOT)
      .filter((file) => !/\.test\.tsx?$/.test(file))
      .filter((file) =>
        new RegExp(`\\b${name}\\(`).test(readFileSync(file, "utf8")),
      )
      .map(srcRelative)
      .filter((file) => !file.endsWith(`${name}.ts`));

  it("taps the host mic from the badge only away from Record, and from RecordStage only on it", () => {
    expect(callers("useMutedSpeech").sort()).toEqual([
      "record/GuestRoomApp.tsx",
      "stage/frame/useStageBadges.ts",
      "stage/hosts/RecordStage.tsx",
    ]);
    const badge = readFileSync(
      join(SRC_ROOT, "stage/frame/useStageBadges.ts"),
      "utf8",
    );
    expect(badge).toContain("useMutedSpeech(away ? mic.stream : null");
  });
});

describe("useStageBadges transcript check and unsure words", () => {
  const HOST_PATH = "/tmp/badge-check/episode.sharecut";

  const checkPayload = (
    status: TranscriptCheckStatus["status"],
    over: Partial<TranscriptCheckStatus> = {},
  ): TranscriptCheckStatus => ({
    status,
    clear: status !== "pending",
    stale: false,
    mode: "require",
    fingerprint: "fp:1",
    source: "user",
    notes: "",
    updated_at: `${status}-at`,
    hint: null,
    low_confidence_words: 0,
    low_confidence_threshold: 0.7,
    ...over,
  });

  const unsureUtterances = (): CombinedUtterance[] => [
    {
      track_id: "host",
      speaker: "Host",
      start: 0,
      end: 10,
      text: "hello hamlet and uncle",
      mappable: true,
      words: [
        {
          text: "hello",
          start: 0,
          end: 0.4,
          word_index: 0,
          timeline_start: 0,
          timeline_end: 0.4,
          mappable: true,
          unsure: false,
        },
        {
          text: "hamlet",
          start: 1,
          end: 1.4,
          word_index: 1,
          timeline_start: 1,
          timeline_end: 1.4,
          mappable: true,
          unsure: true,
        },
        {
          text: "uncle",
          start: 2,
          end: 2.4,
          word_index: 2,
          timeline_start: 2,
          timeline_end: 2.4,
          mappable: true,
          unsure: true,
        },
      ],
    },
  ];

  /** A transcript with words and none unsure: the check has something to read. */
  const transcribed = () =>
    minimalProject({
      transcript: {
        utterances: unsureUtterances().map((u) => ({
          ...u,
          words: u.words?.map((w) => ({ ...w, unsure: false })),
        })),
      },
    });

  const stubCheckFetch = (
    responder: (
      url: string,
      init?: RequestInit,
    ) => Promise<Response> | Response,
  ) => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) =>
        responder(String(input instanceof Request ? input.url : input), init),
      ),
    );
  };

  beforeEach(() => {
    resetTranscriptCheckCache();
    useDawStore.setState({ stage: "edit", statusAnnouncement: "" });
  });

  afterEach(() => {
    resetTranscriptCheckCache();
    vi.unstubAllGlobals();
  });

  it("badges Review with 1 when host has an open transcript check and no other items", async () => {
    stubCheckFetch(
      () =>
        new Response(JSON.stringify(checkPayload("pending")), { status: 200 }),
    );
    useDawStore.getState().hydrate(HOST_PATH, transcribed());
    useDawStore.setState({ guestMode: null });

    const { result } = renderHook(() => useStageBadges(), {
      wrapper: wrap(room(false)),
    });

    await waitFor(() =>
      expect(result.current.review).toEqual({ kind: "needs-you", count: 1 }),
    );
  });

  it("shows no Review badge for a never-transcribed episode with a pending check", async () => {
    stubCheckFetch(
      () =>
        new Response(JSON.stringify(checkPayload("pending")), { status: 200 }),
    );
    useDawStore.getState().hydrate(HOST_PATH, minimalProject());
    useDawStore.setState({ guestMode: null });

    const { result } = renderHook(() => useStageBadges(), {
      wrapper: wrap(room(false)),
    });

    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 20));
    });
    expect(result.current.review).toBeUndefined();
  });

  it("counts host open check and unsure words without double-counting words covered by a pending cut", async () => {
    stubCheckFetch(
      () =>
        new Response(JSON.stringify(checkPayload("pending")), { status: 200 }),
    );
    useDawStore.getState().hydrate(
      HOST_PATH,
      minimalProject({
        edit_impact: {
          pending_review_count: 1,
          total_removed_sec: 0,
          by_track_sec: {},
        },
        pending_edits: [
          pendingEditView({
            id: "cut-over-hamlet",
            track_id: "host",
            unsure_words: [
              {
                track_id: "host",
                source_id: null,
                word_index: 1,
                text: "hamlet",
                confidence: 0.4,
              },
            ],
          }),
        ],
        transcript: { utterances: unsureUtterances() },
      }),
    );
    useDawStore.setState({ guestMode: null });

    const { result } = renderHook(() => useStageBadges(), {
      wrapper: wrap(room(false)),
    });

    // 1 pending cut + 2 deduplicated unsure words (hamlet, uncle) + 1 open check = 4.
    await waitFor(() =>
      expect(result.current.review).toEqual({ kind: "needs-you", count: 4 }),
    );
  });

  it("updates immediately when transcript check is marked done, waived, or undone", async () => {
    let serverStatus = checkPayload("pending");
    stubCheckFetch((url) => {
      if (url.includes("/refine/done")) {
        serverStatus = checkPayload("done");
        return new Response(JSON.stringify(serverStatus), { status: 200 });
      }
      if (url.includes("/refine/waive")) {
        serverStatus = checkPayload("waived");
        return new Response(JSON.stringify({ updated_at: "waived-at" }), {
          status: 200,
        });
      }
      return new Response(JSON.stringify(serverStatus), { status: 200 });
    });

    useDawStore.getState().hydrate(HOST_PATH, transcribed());
    useDawStore.setState({ guestMode: null });
    const epoch = useDawStore.getState().projectEpoch;

    const { result } = renderHook(() => useStageBadges(), {
      wrapper: wrap(room(false)),
    });

    await waitFor(() =>
      expect(result.current.review).toEqual({ kind: "needs-you", count: 1 }),
    );

    await act(async () => {
      await markTranscriptCheckDone(HOST_PATH, epoch, undefined, "fp:1");
    });
    expect(result.current.review).toBeUndefined();

    serverStatus = checkPayload("pending");
    act(() => {
      useDawStore.setState((state) => ({
        project: state.project && {
          ...state.project,
          history: { ...state.project.history, head_id: "undone" as never },
        },
      }));
    });
    await waitFor(() =>
      expect(result.current.review).toEqual({ kind: "needs-you", count: 1 }),
    );

    await act(async () => {
      await waiveTranscriptCheckStatus(HOST_PATH, epoch, "Cut anyway");
    });
    expect(result.current.review).toBeUndefined();
  });

  it("ignores a stale GET response that resolves after a newer check mutation", async () => {
    const slowGet = deferred<Response>();
    stubCheckFetch((url) => {
      if (url.includes("/refine/done")) {
        return new Response(JSON.stringify(checkPayload("done")), {
          status: 200,
        });
      }
      return slowGet.promise;
    });

    useDawStore.getState().hydrate(HOST_PATH, transcribed());
    useDawStore.setState({ guestMode: null });
    const epoch = useDawStore.getState().projectEpoch;

    const { result } = renderHook(() => useStageBadges(), {
      wrapper: wrap(room(false)),
    });

    await act(async () => {
      await markTranscriptCheckDone(HOST_PATH, epoch);
    });
    expect(result.current.review).toBeUndefined();

    await act(async () => {
      slowGet.resolve(
        new Response(JSON.stringify(checkPayload("pending")), { status: 200 }),
      );
      await slowGet.promise;
    });
    expect(result.current.review).toBeUndefined();
  });

  it("never includes host transcript check or unsure words on guest shares", async () => {
    const fetchSpy = vi.fn(
      async () =>
        new Response(JSON.stringify(checkPayload("pending")), { status: 200 }),
    );
    vi.stubGlobal("fetch", fetchSpy);

    useDawStore.getState().hydrate(
      "share:tok-guest",
      minimalProject({
        pending_edits: [pendingEditView()],
        transcript: { utterances: unsureUtterances() },
      }),
      "edit",
      ["view", "comment", "edit"],
    );

    const { result } = renderHook(() => useStageBadges(), {
      wrapper: wrap(room(false)),
    });

    await act(async () => {});
    expect(fetchSpy).not.toHaveBeenCalled();
    expect(result.current.review).toEqual({ kind: "needs-you", count: 1 });
  });

  it("waits until transcript words are hydrated before counting host unsure words", async () => {
    stubCheckFetch(
      () => new Response(JSON.stringify(checkPayload("done")), { status: 200 }),
    );
    useDawStore.getState().hydrate(
      HOST_PATH,
      minimalProject({
        meta: {
          name: "Test Episode",
          workspace_dir: "/tmp/test",
          hydration: { transcript_words: false },
        },
        pending_edits: [
          pendingEditView({
            id: "cut-over-hamlet",
            track_id: "host",
            unsure_words: [
              {
                track_id: "host",
                source_id: null,
                word_index: 1,
                text: "hamlet",
                confidence: 0.4,
              },
            ],
          }),
        ],
        transcript: { utterances: unsureUtterances() },
      }),
    );
    useDawStore.setState({ guestMode: null });

    const { result } = renderHook(() => useStageBadges(), {
      wrapper: wrap(room(false)),
    });

    await act(async () => {});
    expect(result.current.review).toBeUndefined();
  });
});

describe("useStageBadges 60Hz playhead isolation", () => {
  it("does not re-scan comments or pending_edits on 60Hz playheadSec ticks", () => {
    let commentResolvedReads = 0;
    let pendingAppliedReads = 0;
    const baseComment = sampleComment({
      id: "c1",
      timeline_start: 10,
      timeline_end: 10,
      resolved: false,
    });
    const comments = [
      {
        ...baseComment,
        get resolved() {
          commentResolvedReads += 1;
          return false;
        },
      },
    ];
    const baseEdit = pendingEditView({ id: "p1", review_required: true });
    const pendingEdits = [
      {
        ...baseEdit,
        get applied() {
          pendingAppliedReads += 1;
          return false;
        },
      },
    ];

    useDawStore.getState().hydrate(
      "share:tok-perf",
      minimalProject({
        comments,
        pending_edits: pendingEdits,
      }),
      "edit",
      ["view", "comment", "edit"],
    );
    useDawStore.setState({ stage: "edit", playheadSec: 0 });

    let renders = 0;
    const { result } = renderHook(
      () => {
        renders += 1;
        return useStageBadges();
      },
      { wrapper: wrap(room(false)) },
    );

    expect(result.current.review).toEqual({ kind: "needs-you", count: 2 });
    const initialCommentReads = commentResolvedReads;
    const initialPendingReads = pendingAppliedReads;
    const initialRenders = renders;
    expect(initialCommentReads).toBeGreaterThan(0);
    expect(initialPendingReads).toBeGreaterThan(0);

    for (let i = 1; i <= 60; i += 1) {
      act(() => {
        useDawStore.getState().setPlayheadSec(i / 60, "playback");
      });
    }

    expect(commentResolvedReads).toBe(initialCommentReads);
    expect(pendingAppliedReads).toBe(initialPendingReads);
    expect(renders).toBe(initialRenders);
    expect(result.current.review).toEqual({ kind: "needs-you", count: 2 });
  });
});
