import { beforeEach, expect, it, vi } from "vitest";
import * as api from "../api";
import { applyDocumentSnapshot } from "../document/applyDocumentUpdate";
import { activateDocumentScope } from "../document/authorityState";
import { submitQueuedDocumentCommand } from "../services/commandQueue";
import { useDawStore } from "../state/dawStore";
import { clipRow, minimalProject, sampleTrack } from "../test/fixtures";
import { clearRegisteredCommands, execute } from "./execute";
import { registerDawCommands } from "./register";

vi.mock("../services/commandQueue", async (o) => ({
  ...(await o<typeof import("../services/commandQueue")>()),
  submitQueuedDocumentCommand: vi.fn(),
}));
vi.mock("../api", async (o) => ({
  ...(await o<typeof import("../api")>()),
  undoHistory: vi.fn(),
}));
const base = minimalProject();
const projectOf = (host: ReturnType<typeof clipRow>[], head: string) =>
  minimalProject({
    tracks: [sampleTrack({ id: "host" })],
    clips: { tracks: { host }, clip_count: host.length },
    history: {
      ...base.history,
      head_id: head as never,
      can_undo: true,
      can_redo: true,
    },
  });
const c1 = clipRow({ id: "c1", track_id: "host", timeline_end: 20 });
const before = projectOf([c1], "h0");
const after = projectOf(
  [
    clipRow({ id: "c1", track_id: "host", timeline_end: 10 }),
    clipRow({
      id: "c2",
      track_id: "host",
      timeline_start: 10,
      timeline_end: 20,
      source_start: 10,
      source_end: 20,
    }),
  ],
  "h1",
);
let seq = 1;
beforeEach(() => {
  seq += 1;
  activateDocumentScope("/tmp/ep");
  clearRegisteredCommands();
  registerDawCommands();
  useDawStore.setState({
    projectPath: "/tmp/ep",
    guestMode: null,
    shareCapabilities: null,
    project: before,
    stage: "edit",
    shellBreakpoint: "desktop",
    feedbackToast: null,
    playheadSec: 10,
    isPlaying: false,
    timelineFocused: true,
  });
  applyDocumentSnapshot({ server_seq: seq, project: before });
  useDawStore
    .getState()
    .setSelection({ kind: "clip", id: "c1", trackId: "host" }, null);
  vi.mocked(submitQueuedDocumentCommand)
    .mockReset()
    .mockImplementation(async () => {
      applyDocumentSnapshot({ server_seq: ++seq, project: after });
      return {
        history_head_id: "h1",
        split_outcome: {
          kind: "split",
          times: [10],
          pieces: [{ track_id: "host", clip_id: "c2" }],
        },
        command: { payload: { result: { operation: "split_clips_at" } } },
      } as never;
    });
  vi.mocked(api.undoHistory).mockImplementation(async () => {
    applyDocumentSnapshot({ server_seq: ++seq, project: before });
    return "h0" as never;
  });
});
async function splitThenUndo() {
  expect(await execute("edit.split", {})).toEqual({ status: "ok" });
  expect(useDawStore.getState().selection).toMatchObject({
    kind: "clip",
    id: "c2",
  });
  expect(await execute("history.undo", {})).toEqual({ status: "ok" });
  expect(useDawStore.getState().project?.clips.tracks.host).toHaveLength(1);
}
it("Undo of a split leaves nothing selected that is gone", async () => {
  await splitThenUndo();
  const sel = useDawStore.getState().selection;
  expect(sel === null || (sel.kind === "clip" && sel.id === "c1")).toBe(true);
});
it("Split, Undo, Split splits again at the same playhead", async () => {
  await splitThenUndo();
  expect(await execute("edit.split", {})).toEqual({ status: "ok" });
});
it("Split, Undo, Delete says something true", async () => {
  await splitThenUndo();
  const r = await execute("edit.delete", {});
  expect(r).not.toMatchObject({ reason: "Unknown clip" });
});
