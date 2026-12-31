import { describe, expect, it, vi } from "vitest";
import { loadDocumentState } from "../api/project";
import { useDawStore } from "../state/dawStore";
import { enqueueInbound, pendingInboundCount } from "../sync/inboundQueue";
import { minimalProject, sampleComment } from "../test/fixtures";
import { DocumentCommand } from "../types/documentCommands.generated";
import {
  HISTORY_ROOT_ID,
  type ProjectView,
  parseHistoryEntryId,
} from "../types/project";
import { documentClientId } from "../utils/documentClient";
import { MAX_CONTENT_PX } from "../utils/timelineZoom.generated";
import {
  applyDocumentResult,
  applyDocumentSnapshot,
  mergeReturnedReply,
  pendingDocumentRecovery,
  recoverDocument,
  refreshDocumentDisplay,
} from "./applyDocumentUpdate";
import {
  documentAuthority,
  documentScope,
  resetDocumentAuthority,
} from "./authorityState";
import {
  noteDocumentFile,
  pollSnapshotAlreadyApplied,
  resetDocumentSeqForTests,
} from "./cursor";
import { beginDocumentDraft, finishDocumentDraft } from "./pendingDrafts";

vi.mock("../api/project", () => ({ loadDocumentState: vi.fn() }));

const track = (id: string) => ({
  id,
  label: id,
  role: "dialogue" as const,
  speaker: null,
  gain_db: 0,
  muted: false,
  duration_sec: 1,
  fx_count: 0,
  stem_is_fresh: true,
});

describe("applyDocumentSnapshot", () => {
  it("orders delayed edits against editorial moves, including legacy snapshots", () => {
    resetDocumentSeqForTests();
    const initial = minimalProject();
    useDawStore.getState().hydrate("/tmp/p.json", initial);
    applyDocumentSnapshot({
      server_seq: 1,
      project: minimalProject({
        history: { ...initial.history, edit_head_id: HISTORY_ROOT_ID },
      }),
    });
    const cut = parseHistoryEntryId("cut")!;
    const historyAfterCut = {
      ...initial.history,
      head_id: cut,
      edit_head_id: cut,
    };
    const cutToken = "a".repeat(64);
    applyDocumentSnapshot({
      state_token: cutToken,
      server_seq: 2,
      project: minimalProject({ history: historyAfterCut }),
    });
    expect(documentAuthority.editHeadChangeSeq).toBe(2);

    const preview = parseHistoryEntryId("render-preview")!;
    applyDocumentSnapshot({
      server_seq: 3,
      delta: {
        audience: "host",
        projection: "shell",
        base_seq: 2,
        base_token: cutToken,
        operations: [
          {
            type: "replace",
            section: "history",
            parent: null,
            value: {
              cursor: 2,
              head_id: preview,
              edit_head_id: cut,
              can_undo: true,
              can_redo: false,
            },
          },
        ],
      },
    });
    expect(useDawStore.getState().project?.history).toMatchObject({
      head_id: preview,
      edit_head_id: cut,
    });
    expect(documentAuthority.editHeadChangeSeq).toBe(2);

    const nextPreview = parseHistoryEntryId("next-preview")!;
    const legacyHistory = { ...initial.history, head_id: nextPreview };
    applyDocumentSnapshot({
      server_seq: 4,
      project: minimalProject({ history: legacyHistory }),
    });
    expect(documentAuthority.editHeadChangeSeq).toBe(4);
    applyDocumentSnapshot({
      server_seq: 5,
      project: minimalProject({
        history: { ...legacyHistory, edit_head_id: cut },
      }),
    });
    expect(documentAuthority.editHeadChangeSeq).toBe(4);
  });

  it("applies a chained comments ExternalMutate without shell recovery", () => {
    resetDocumentSeqForTests();
    useDawStore.getState().hydrate("/tmp/p.json", minimalProject());
    applyDocumentSnapshot({
      server_seq: 1,
      state_token: "before",
      project: minimalProject(),
      file: { mtime_ns: 100, size: 5 },
    });

    applyDocumentSnapshot({
      server_seq: 2,
      state_token: "after-comment",
      comments: [
        {
          id: "comment-1",
          body: "hello",
          author: "viewer",
          created_at: "2026-10-02T00:00:00Z",
          updated_at: null,
          timeline_start: 1,
          timeline_end: null,
          track_ids: [],
          action_items: [],
          replies: [],
          resolved: false,
          resolved_at: null,
          resolved_by: null,
        },
      ],
      file_before: { mtime_ns: 100, size: 5 },
      file: { mtime_ns: 200, size: 6 },
    });

    expect(documentAuthority.seq).toBe(2);
    expect(documentAuthority.token).toBe("after-comment");
    expect(documentAuthority.file).toEqual({ mtime_ns: 200, size: 6 });
    expect(useDawStore.getState().project?.comments[0]?.body).toBe("hello");
    expect(
      pollSnapshotAlreadyApplied({ mtime_ns: 200, size: 6, server_seq: 2 }),
    ).toBe(true);
    expect(loadDocumentState).not.toHaveBeenCalled();
  });

  it("reclamps zoom to the new session length in the same update", () => {
    resetDocumentSeqForTests();
    useDawStore
      .getState()
      .hydrate("/tmp/p.json", minimalProject({ timeline_duration_sec: 60 }));
    useDawStore.setState({ zoomPxPerSec: 12000, scrollLeft: 0 });
    applyDocumentSnapshot({
      server_seq: 9,
      project: minimalProject({ timeline_duration_sec: 3600 }),
    });
    expect(useDawStore.getState().zoomPxPerSec).toBeLessThanOrEqual(
      MAX_CONTENT_PX / 3600 + 1e-9,
    );
  });

  it("merges a second non-echo apply at the same seq", () => {
    resetDocumentSeqForTests();
    const first = minimalProject({ tracks: [] });
    useDawStore.getState().hydrate("/tmp/p.json", first);
    applyDocumentSnapshot({
      server_seq: 3,
      project: minimalProject({ tracks: [track("a")] }),
    });
    expect(useDawStore.getState().project?.tracks).toHaveLength(1);
    applyDocumentSnapshot({
      server_seq: 3,
      project: minimalProject({ tracks: [track("b")] }),
    });
    expect(useDawStore.getState().project?.tracks[0]?.id).toBe("b");
  });

  it("skips a duplicate delta at the current seq", () => {
    resetDocumentSeqForTests();
    useDawStore
      .getState()
      .hydrate("/tmp/p.json", minimalProject({ tracks: [] }));
    applyDocumentSnapshot({
      server_seq: 3,
      project: minimalProject({ tracks: [track("a")] }),
    });
    applyDocumentSnapshot(
      {
        server_seq: 3,
        delta: { base_seq: 2, operations: [] },
      },
      { commandClientId: documentClientId() },
    );
    expect(useDawStore.getState().project?.tracks[0]?.id).toBe("a");
  });

  it("keeps the newer envelope by identity when a stale peer snapshot races an own HTTP apply", () => {
    resetDocumentSeqForTests();
    const env = (value: number) => ({
      track_id: "host",
      parameter: "volume",
      points: [{ id: "p1", time: 0, value }],
    });
    useDawStore
      .getState()
      .hydrate("/tmp/p.json", minimalProject({ envelopes: [env(1)] }));
    // The own HTTP command result lands first, at seq 5.
    applyDocumentSnapshot(
      { server_seq: 5, project: minimalProject({ envelopes: [env(1.5)] }) },
      { commandClientId: documentClientId() },
    );
    const newer = useDawStore.getState().project!.envelopes[0];
    expect(newer?.points[0]?.value).toBe(1.5);
    // A peer snapshot from before that command arrives late over WS.
    applyDocumentSnapshot(
      { server_seq: 4, project: minimalProject({ envelopes: [env(1)] }) },
      { commandClientId: "peer-client" },
    );
    expect(useDawStore.getState().project!.envelopes[0]).toBe(newer);
    // The WS echo of the own command at the same seq is skipped.
    applyDocumentSnapshot(
      { server_seq: 5, project: minimalProject({ envelopes: [env(1.5)] }) },
      { commandClientId: documentClientId() },
    );
    expect(useDawStore.getState().project!.envelopes[0]).toBe(newer);
    // A peer update at the current seq with equal content applies, and
    // reuseUnchanged keeps the envelope's identity.
    applyDocumentSnapshot(
      { server_seq: 5, project: minimalProject({ envelopes: [env(1.5)] }) },
      { commandClientId: "peer-client" },
    );
    expect(useDawStore.getState().project!.envelopes[0]).toBe(newer);
  });

  it("refetches shell when snapshot.resync is set", async () => {
    resetDocumentSeqForTests();
    useDawStore
      .getState()
      .hydrate("/tmp/p.json", minimalProject({ tracks: [track("stale")] }));
    const shell = minimalProject({ tracks: [track("fresh")] });
    vi.mocked(loadDocumentState).mockResolvedValue({
      server_seq: 6,
      project: shell,
    });
    applyDocumentSnapshot({ server_seq: 4, resync: true });
    await recoverDocument(4);
    expect(useDawStore.getState().project?.tracks[0]?.id).toBe("fresh");
  });

  it("recovers with phase=full in one read for a guest whose link reads transcript words", async () => {
    resetDocumentSeqForTests();
    const path = "share:tok";
    useDawStore
      .getState()
      .hydrate(
        path,
        minimalProject({ tracks: [track("stale")] }),
        "view",
        ["play", "view"],
        null,
        true,
      );
    vi.mocked(loadDocumentState).mockReset();
    const full = minimalProject({
      tracks: [track("fresh")],
      meta: {
        name: "Test Episode",
        workspace_dir: "",
        hydration: { transcript_words: true },
      },
    });
    vi.mocked(loadDocumentState).mockResolvedValue({
      server_seq: 6,
      state_token: "a".repeat(64),
      project: full,
    });
    applyDocumentSnapshot({ server_seq: 4, resync: true });
    await recoverDocument(4);
    expect(loadDocumentState).toHaveBeenCalledTimes(1);
    expect(loadDocumentState).toHaveBeenCalledWith(
      path,
      "full",
      expect.any(AbortSignal),
    );
    expect(useDawStore.getState().project?.tracks[0]?.id).toBe("fresh");
    expect(
      useDawStore.getState().project?.meta.hydration?.transcript_words,
    ).toBe(true);
  });

  it("recovers with phase=shell for a guest whose link does not read transcript words", async () => {
    resetDocumentSeqForTests();
    const path = "share:tok";
    useDawStore
      .getState()
      .hydrate(
        path,
        minimalProject({ tracks: [track("stale")] }),
        "view",
        ["play"],
        null,
        false,
      );
    vi.mocked(loadDocumentState).mockReset();
    const shell = minimalProject({
      tracks: [track("fresh")],
      meta: {
        name: "Test Episode",
        workspace_dir: "",
        hydration: { transcript_words: false },
      },
    });
    vi.mocked(loadDocumentState).mockResolvedValue({
      server_seq: 6,
      state_token: "b".repeat(64),
      project: shell,
    });
    applyDocumentSnapshot({ server_seq: 4, resync: true });
    await recoverDocument(4);
    expect(loadDocumentState).toHaveBeenCalledTimes(1);
    expect(loadDocumentState).toHaveBeenCalledWith(
      path,
      "shell",
      expect.any(AbortSignal),
    );
    expect(useDawStore.getState().project?.tracks[0]?.id).toBe("fresh");
  });
});

describe("applyDocumentResult", () => {
  it("records the result's file so the poll skips this client's own edit, before or after the WS echo", () => {
    resetDocumentSeqForTests();
    useDawStore.getState().hydrate("/tmp/p.json", minimalProject());
    noteDocumentFile({ project: {}, file: { mtime_ns: 100, size: 5 } });
    const snapshot = {
      server_seq: 2,
      project: minimalProject(),
      file_before: { mtime_ns: 100, size: 5 },
      file: { mtime_ns: 200, size: 6 },
    };
    applyDocumentResult({
      command: { client_id: documentClientId() },
      snapshot,
    });
    expect(
      pollSnapshotAlreadyApplied({ mtime_ns: 200, size: 6, server_seq: 2 }),
    ).toBe(true);
    // The WS echo of the same commit arrives afterwards.
    noteDocumentFile(snapshot);
    expect(
      pollSnapshotAlreadyApplied({ mtime_ns: 200, size: 6, server_seq: 2 }),
    ).toBe(true);
  });

  it("keeps an acknowledged command's draft while recovery drops its snapshot", () => {
    resetDocumentSeqForTests();
    const withMute = (muted: boolean) =>
      minimalProject({ tracks: [{ ...track("host"), muted }] });
    useDawStore.getState().hydrate("/tmp/p.json", withMute(false));
    applyDocumentSnapshot({ server_seq: 1, project: withMute(false) });
    beginDocumentDraft("c1", DocumentCommand.SetTrackMute, {
      track_id: "host",
      muted: true,
    });
    vi.mocked(loadDocumentState).mockReturnValue(new Promise(() => undefined));
    void recoverDocument(3);
    const muted = () => useDawStore.getState().project?.tracks[0]?.muted;

    applyDocumentResult({
      command: { command_id: "c1", client_id: documentClientId() },
      snapshot: { server_seq: 2, project: withMute(true) },
    });
    finishDocumentDraft("c1");
    refreshDocumentDisplay();
    expect(muted()).toBe(true);

    applyDocumentSnapshot({ server_seq: 3, project: withMute(true) });
    applyDocumentSnapshot({ server_seq: 4, project: withMute(false) });
    expect(muted()).toBe(false);
  });

  it("flushes any queued inbound frame before applying its own result", () => {
    resetDocumentSeqForTests();
    useDawStore.getState().hydrate("/tmp/p.json", minimalProject());
    const order: string[] = [];
    enqueueInbound(() => order.push("queued-peer-frame"));
    expect(pendingInboundCount()).toBe(1);
    applyDocumentResult({
      command: { client_id: documentClientId() },
      snapshot: { server_seq: 1, project: minimalProject() },
    });
    order.push("own-result-applied");
    expect(order).toEqual(["queued-peer-frame", "own-result-applied"]);
    expect(pendingInboundCount()).toBe(0);
  });
});

it("observes only the matching recovery attempt without starting another request", async () => {
  const path = "/tmp/recovery-observer.sharecut";
  useDawStore.getState().hydrate(path, minimalProject());
  const scope = documentScope();
  let finish!: (value: {
    server_seq: number;
    project: ReturnType<typeof minimalProject>;
  }) => void;
  const snapshot = new Promise<{
    server_seq: number;
    project: ReturnType<typeof minimalProject>;
  }>((resolve) => {
    finish = resolve;
  });
  vi.mocked(loadDocumentState).mockClear();
  vi.mocked(loadDocumentState).mockReturnValueOnce(snapshot);
  expect(pendingDocumentRecovery(scope)).toBeNull();
  expect(loadDocumentState).not.toHaveBeenCalled();
  const attempt = recoverDocument(2, scope);
  expect(pendingDocumentRecovery(scope)).toBe(attempt);
  expect(loadDocumentState).toHaveBeenCalledTimes(1);
  resetDocumentAuthority(path);
  expect(pendingDocumentRecovery(scope)).toBeNull();
  expect(pendingDocumentRecovery(documentScope())).toBeNull();
  finish({ server_seq: 2, project: minimalProject() });
  expect(await attempt).toBeNull();
  expect(loadDocumentState).toHaveBeenCalledTimes(1);
});

it("does not restart a failed attempt when its recovery phase remains active", async () => {
  useDawStore
    .getState()
    .hydrate("/tmp/failed-recovery-observer.sharecut", minimalProject());
  const scope = documentScope();
  vi.mocked(loadDocumentState).mockClear();
  vi.mocked(loadDocumentState).mockRejectedValueOnce(
    new Error("Recovery unavailable"),
  );
  const attempt = recoverDocument(2, scope);
  expect(pendingDocumentRecovery(scope)).toBe(attempt);
  await expect(attempt).rejects.toThrow("Recovery unavailable");
  await vi.waitFor(() => expect(pendingDocumentRecovery(scope)).toBeNull());
  expect(documentAuthority.phase.kind).toBe("recovering");
  expect(loadDocumentState).toHaveBeenCalledTimes(1);
});

it("merges returned reply time_mentions without duplicating existing ones", () => {
  useDawStore.getState().hydrate(
    "/tmp/merge-reply-mentions.sharecut",
    minimalProject({
      comments: [sampleComment({ id: "c1", replies: [], time_mentions: [] })],
    }),
  );
  const reply = { id: "r1", author: "Ana", body: "Hear 0:12", created_at: "" };
  const mention = {
    char_start: 5,
    char_end: 9,
    original_text: "0:12",
    reply_id: "r1",
    timeline_sec: 12,
    audio_removed: false,
  };
  mergeReturnedReply("c1", reply, [mention]);
  mergeReturnedReply("c1", reply, [mention]);
  const updated = useDawStore.getState().project?.comments[0];
  expect(updated?.replies).toHaveLength(1);
  expect(updated?.time_mentions).toEqual([mention]);
});

describe("transcript words on the wire", () => {
  const clock = { kind: "fixed", times: [[0, 1]] };
  const transcript = (rev: string) => ({
    utterances: [{ track_id: "host", start: 0, end: 1, text: "Um." }],
    words: {
      detail: "full",
      runs: [[[0, 0, 1]]],
      recordings: [
        {
          track_id: "host",
          source_id: null,
          rev,
          clock,
          facts: [["Um.", 0, 1, null, 0]],
        },
      ],
    },
  });
  const wired = () =>
    ({
      ...minimalProject(),
      transcript: transcript("r1"),
    }) as unknown as ProjectView;

  it("reloads when a words op names facts this client does not hold", async () => {
    resetDocumentAuthority("/tmp/words.json");
    useDawStore.getState().hydrate("/tmp/words.json", minimalProject());
    applyDocumentSnapshot({
      server_seq: 1,
      state_token: "a".repeat(64),
      project: wired(),
    });
    const load = vi.mocked(loadDocumentState);
    load.mockResolvedValue({ server_seq: 2, project: wired() });

    applyDocumentSnapshot({
      server_seq: 2,
      state_token: "b".repeat(64),
      delta: {
        audience: "host",
        projection: "detail",
        base_seq: 1,
        base_token: "a".repeat(64),
        operations: [
          {
            type: "words",
            section: "words",
            parent: null,
            runs: [[[0, 0, 1]]],
            recordings: [
              {
                track_id: "host",
                source_id: null,
                rev: "r3",
                clock,
                base_rev: "r2",
                splices: [],
              },
            ],
          },
        ],
      },
    });
    await pendingDocumentRecovery(documentScope());

    expect(load).toHaveBeenCalled();
    expect(
      useDawStore.getState().project?.transcript?.utterances[0]?.words?.[0]
        ?.text,
    ).toBe("Um.");
  });

  it("throws for a first load it cannot seat instead of loading again", () => {
    resetDocumentAuthority("/tmp/words.json");
    useDawStore.getState().hydrate("/tmp/words.json", minimalProject());
    const bad = wired();
    (bad.transcript as unknown as { words: { runs: unknown[] } }).words.runs =
      [];
    vi.mocked(loadDocumentState).mockClear();

    expect(() =>
      applyDocumentSnapshot({ server_seq: 1, project: bad }),
    ).toThrow(/Invalid transcript words/);
    expect(loadDocumentState).not.toHaveBeenCalled();
  });
});
