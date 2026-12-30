import { beforeEach, describe, expect, it, vi } from "vitest";
import { loadDocumentState } from "../api/project";
import { useDawStore } from "../state/dawStore";
import { applyServerSnapshot } from "../test/applyServerSnapshot";
import { first } from "../test/at";
import { minimalProject, sampleTrack } from "../test/fixtures";
import { applyDocumentResult, recoverDocument } from "./applyDocumentUpdate";
import {
  activateDocumentScope,
  documentAuthority,
  resetDocumentAuthority,
} from "./authorityState";
import { currentDocumentSeq, pollSnapshotAlreadyApplied } from "./cursor";
import { beginDocumentDraft, finishDocumentDraft } from "./pendingDrafts";
import type { DocumentSnapshot } from "./projectPatch";

vi.mock("../api/project", () => ({ loadDocumentState: vi.fn() }));
vi.mock("./hydrateTranscriptDetail", () => ({
  scheduleTranscriptDetailHydrate: vi.fn(),
}));
function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => {
    resolve = done;
  });
  return { promise, resolve };
}
const token = "a".repeat(64);
const path = "/tmp/authority.json";
const initial = () =>
  minimalProject({
    project_path: path,
    tracks: [
      sampleTrack({ id: "a", label: "A" }),
      sampleTrack({ id: "b", label: "B" }),
    ],
  });
function labelDelta(base: number, label: string): DocumentSnapshot {
  return {
    server_seq: base + 1,
    state_token: token,
    file_before: { mtime_ns: base + 1, size: 1 },
    file: { mtime_ns: base + 2, size: 1 },
    delta: {
      base_seq: base,
      base_token: token,
      projection: "tracks",
      audience: "host",
      operations: [
        {
          type: "rows",
          section: "tracks",
          parent: null,
          before_count: 2,
          splices: [],
          updates: [{ index: 0, set: { label }, unset: [] }],
        },
      ],
    },
  };
}
beforeEach(() => {
  vi.clearAllMocks();
  resetDocumentAuthority();
  useDawStore.getState().hydrate(path, initial());
  activateDocumentScope(path);
  applyServerSnapshot({
    server_seq: 0,
    state_token: token,
    project: initial(),
    file: { mtime_ns: 1, size: 1 },
  });
});
describe("one document authority", () => {
  it("applies HTTP before its WS echo exactly once and retains exact file provenance", () => {
    const snap = labelDelta(0, "Saved");
    applyDocumentResult({
      command: { command_id: "mine", server_seq: 1 },
      snapshot: snap,
    });
    const saved = documentAuthority.project;
    applyServerSnapshot(snap);
    expect(documentAuthority.project).toBe(saved);
    expect(currentDocumentSeq()).toBe(1);
    expect(
      pollSnapshotAlreadyApplied({ mtime_ns: 2, size: 1, server_seq: 1 }),
    ).toBe(true);
  });
  it("recovers once when own HTTP arrives ahead of its predecessor; newer frames only raise the required head", async () => {
    const request = deferred<DocumentSnapshot>();
    vi.mocked(loadDocumentState).mockReturnValue(request.promise);
    applyDocumentResult({
      command: { command_id: "mine", server_seq: 2 },
      snapshot: labelDelta(1, "Mine"),
    });
    applyServerSnapshot(labelDelta(2, "Peer"));
    expect(loadDocumentState).toHaveBeenCalledTimes(1);
    expect(currentDocumentSeq()).toBe(0);
    request.resolve({ server_seq: 3, project: initial() });
    await recoverDocument(3);
    expect(currentDocumentSeq()).toBe(3);
  });
  it("uses a retry replacement's current head while keeping the original command acknowledgment distinct", () => {
    const result = {
      server_seq: 1,
      command: { command_id: "retry", server_seq: 1 },
      snapshot: { server_seq: 4, project: initial() },
    };
    applyDocumentResult(result);
    expect(currentDocumentSeq()).toBe(4);
    expect(result.server_seq).toBe(1);
  });
  it("never applies positional updates to the optimistic reordered display", () => {
    beginDocumentDraft("reorder", "ReorderTrack", { track_id: "b", index: 0 });
    useDawStore.getState().setProject(initial());
    applyServerSnapshot(labelDelta(0, "Peer A"));
    expect(documentAuthority.project?.tracks.map((track) => track.id)).toEqual([
      "a",
      "b",
    ]);
    expect(
      useDawStore.getState().project?.tracks.map((track) => track.id),
    ).toEqual(["b", "a"]);
    expect(
      useDawStore.getState().project?.tracks.find((track) => track.id === "a")
        ?.label,
    ).toBe("Peer A");
    finishDocumentDraft("reorder");
    applyDocumentResult({
      command: { command_id: "reorder" },
      snapshot: {
        server_seq: 2,
        project: { ...initial(), tracks: [...initial().tracks].reverse() },
      },
    });
    const tracks = useDawStore.getState().project?.tracks;
    if (!tracks) throw new Error("Missing tracks");
    expect(first(tracks).id).toBe("b");
  });
  it("rejects late snapshot, detail and command replies after leaving and returning to the same project", async () => {
    const oldScope = activateDocumentScope(path);
    const request = deferred<DocumentSnapshot>();
    vi.mocked(loadDocumentState).mockReturnValue(request.promise);
    const pending = recoverDocument(2, oldScope);
    resetDocumentAuthority("/tmp/other.json");
    resetDocumentAuthority(path);
    applyServerSnapshot({ server_seq: 0, project: initial() });
    request.resolve({
      server_seq: 2,
      project: minimalProject({ project_path: path, tracks: [] }),
    });
    await pending;
    applyDocumentResult(
      { snapshot: { server_seq: 3, project: minimalProject({ tracks: [] }) } },
      oldScope,
    );
    applyServerSnapshot(
      { server_seq: 0, patch: { tracks: [] } },
      { scope: oldScope, hydrationSeq: 0 },
    );
    expect(useDawStore.getState().project?.tracks).toHaveLength(2);
    expect(currentDocumentSeq()).toBe(0);
  });
  it("collapses continuous mix drafts and preserves the latest value over a peer update", () => {
    for (let i = 0; i < 500; i++)
      beginDocumentDraft(`fader${i}`, "SetTrackFader", {
        track_id: "a",
        fader_db: -i / 100,
      });
    finishDocumentDraft("fader0");
    applyServerSnapshot(labelDelta(0, "Peer"));
    const authTracks = documentAuthority.project?.tracks;
    const storeTracks = useDawStore.getState().project?.tracks;
    if (!authTracks || !storeTracks) throw new Error("Missing tracks");
    expect(first(authTracks).fader_db).not.toBe(-4.99);
    expect(first(storeTracks).fader_db).toBe(-4.99);
  });
  it("invalidates a captured scope synchronously across actual store navigation before React effects run", () => {
    const oldScope = activateDocumentScope(path);
    useDawStore.getState().hydrate("/tmp/other.json", minimalProject());
    useDawStore.getState().hydrate(path, initial());
    applyDocumentResult(
      {
        snapshot: {
          server_seq: 3,
          state_token: token,
          project: minimalProject({ tracks: [] }),
        },
      },
      oldScope,
    );
    expect(useDawStore.getState().project?.tracks).toHaveLength(2);
    expect(currentDocumentSeq()).toBe(0);
  });
  it("moves a guest's words with the words op that rides beside the rows", () => {
    const row = {
      track_id: "a",
      source_id: null,
      speaker: "A",
      start: 0,
      end: 1,
      text: "Um.",
      mappable: true,
      timeline_start: 2,
      timeline_end: 3,
      timeline_spans: [{ start: 2, end: 3 }],
    };
    const recording = (rev: string, at: number) => ({
      track_id: "a",
      source_id: null,
      rev,
      clock: { kind: "clips", played: [[at, 0, 1, 1]], main: null },
    });
    applyServerSnapshot({
      server_seq: 1,
      state_token: token,
      file: { mtime_ns: 2, size: 1 },
      project: {
        ...initial(),
        meta: {
          ...initial().meta,
          hydration: { transcript_words: true, history_groups: false },
        },
        transcript: {
          utterances: [row],
          words: {
            detail: "reading",
            recordings: [{ ...recording("r1", 2), facts: [["Um.", 0, 1]] }],
            runs: [[[0, 0, 1]]],
          },
        },
      },
    } as unknown as DocumentSnapshot);
    applyServerSnapshot({
      server_seq: 2,
      state_token: token,
      file_before: { mtime_ns: 2, size: 1 },
      file: { mtime_ns: 3, size: 1 },
      delta: {
        base_seq: 1,
        base_token: token,
        projection: "shell",
        audience: "guest",
        operations: [
          {
            type: "rows",
            section: "utterances",
            parent: null,
            before_count: 1,
            splices: [],
            updates: [
              {
                index: 0,
                set: {
                  timeline_start: 0,
                  timeline_end: 1,
                  timeline_spans: [{ start: 0, end: 1 }],
                },
                unset: [],
              },
            ],
            row_encoding: "predecessor-spans",
          },
          {
            type: "words",
            section: "words",
            parent: null,
            detail: "reading",
            runs: [[[0, 0, 1]]],
            recordings: [
              { ...recording("r1", 0), base_rev: "r1", splices: [] },
            ],
          },
        ],
      },
    });
    const [moved] = documentAuthority.project?.transcript?.utterances ?? [];
    expect(moved?.words).toMatchObject([
      { text: "Um.", timeline_start: 0, timeline_end: 1, mappable: true },
    ]);
  });
});

describe("a guest delta that replaces history", () => {
  const guestHistoryDelta = (
    overlay: DocumentSnapshot["history"],
  ): DocumentSnapshot => ({
    server_seq: 1,
    state_token: token,
    file_before: { mtime_ns: 1, size: 1 },
    file: { mtime_ns: 2, size: 1 },
    history: overlay,
    delta: {
      base_seq: 0,
      base_token: token,
      projection: "shell",
      audience: "guest",
      operations: [
        {
          type: "replace",
          section: "history",
          parent: null,
          value: {
            cursor: 0,
            can_undo: false,
            can_redo: false,
            entries: [],
            groups: [],
            head_id: "after-edit",
          },
        },
      ],
    },
  });

  it("keeps the viewer's flags that ride beside it", () => {
    applyServerSnapshot(guestHistoryDelta({ can_undo: true, can_redo: false }));
    expect(documentAuthority.project?.history).toMatchObject({
      head_id: "after-edit",
      can_undo: true,
      can_redo: false,
    });
    expect(useDawStore.getState().project?.history.can_undo).toBe(true);
  });

  it("reads the delta's own flags when none ride beside it", () => {
    applyServerSnapshot(guestHistoryDelta(undefined));
    expect(documentAuthority.project?.history).toMatchObject({
      head_id: "after-edit",
      can_undo: false,
      can_redo: false,
    });
  });
});

describe("the settled transcript", () => {
  const shareKey = "share:settled";
  const row = {
    track_id: "a",
    speaker: "A",
    start: 0,
    end: 1,
    text: "Um.",
    mappable: true,
    timeline_start: 2,
    timeline_end: 3,
  };
  const word = {
    text: "Um.",
    start: 0,
    end: 1,
    timeline_start: 2,
    timeline_end: 3,
    word_index: 0,
  };
  const withWords = (complete: boolean) => ({
    ...initial(),
    meta: {
      ...initial().meta,
      hydration: { transcript_words: complete, history_groups: false },
    },
    transcript: {
      utterances: [complete ? { ...row, words: [word] } : row],
    },
  });
  const wordFreeShell = (base: number): DocumentSnapshot => ({
    server_seq: base + 1,
    state_token: token,
    file: { mtime_ns: base + 2, size: 1 },
    project: {
      ...withWords(false),
      transcript: {
        utterances: [{ ...row, ignored_word_indices: [base + 7] }],
      },
    },
  });
  const openShare = () => {
    useDawStore
      .getState()
      .hydrate(shareKey, initial(), "view", ["play", "view"], null, true);
    resetDocumentAuthority(shareKey);
    applyServerSnapshot({
      server_seq: 0,
      state_token: token,
      project: withWords(true),
      file: { mtime_ns: 1, size: 1 },
    });
  };

  it("is written by a commit that has every word", () => {
    openShare();
    expect(documentAuthority.settled?.utterances).toBe(
      documentAuthority.project?.transcript?.utterances,
    );
    expect(documentAuthority.settled?.grant).toBe(
      "share:settled|true|play,view",
    );
  });

  it("is kept across word-free commits while the project loses its words", () => {
    openShare();
    const settled = documentAuthority.settled;
    applyServerSnapshot(wordFreeShell(0));
    applyServerSnapshot(wordFreeShell(1));
    expect(
      documentAuthority.project?.transcript?.utterances[0]?.words,
    ).toBeUndefined();
    expect(documentAuthority.settled).toBe(settled);
  });

  it("is replaced by the detail that follows", () => {
    openShare();
    const before = documentAuthority.settled;
    applyServerSnapshot(wordFreeShell(0));
    applyServerSnapshot({
      server_seq: 1,
      state_token: token,
      project: withWords(true),
      file: { mtime_ns: 3, size: 1 },
    });
    expect(documentAuthority.settled).not.toBe(before);
    expect(documentAuthority.settled?.utterances[0]?.words).toMatchObject([
      word,
    ]);
  });

  it("is never written for a host session", () => {
    applyServerSnapshot({
      server_seq: 1,
      state_token: token,
      project: withWords(true),
      file: { mtime_ns: 2, size: 1 },
    });
    expect(documentAuthority.settled).toBeNull();
  });

  it("is cleared when the project or link changes", () => {
    openShare();
    resetDocumentAuthority("share:other");
    expect(documentAuthority.settled).toBeNull();
  });
});
