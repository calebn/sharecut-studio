import { beforeEach, describe, expect, it, vi } from "vitest";
import * as api from "../api";
import { refreshDocumentProject } from "../document/applyDocumentUpdate";
import { useDawStore } from "../state/dawStore";
import { deferred } from "../test/deferred";
import { clipRow, minimalProject, sampleTrack } from "../test/fixtures";
import { clearRegisteredCommands, execute } from "./execute";
import { registerDawCommands } from "./register";

vi.mock("../api", async (o) => ({
  ...(await o<typeof import("../api")>()),
  cancelStagedMediaBatch: vi.fn(),
  importMediaBatchCommand: vi.fn(),
  uploadMediaFile: vi.fn(),
}));
vi.mock("../document/applyDocumentUpdate", async (o) => ({
  ...(await o<typeof import("../document/applyDocumentUpdate")>()),
  refreshDocumentProject: vi.fn(),
}));

let chosen: File[] = [];
beforeEach(() => {
  vi.clearAllMocks();
  clearRegisteredCommands();
  registerDawCommands();
  vi.spyOn(HTMLInputElement.prototype, "click").mockImplementation(function (
    this: HTMLInputElement,
  ) {
    Object.defineProperty(this, "files", { value: chosen, configurable: true });
    this.dispatchEvent(new Event("change"));
  });
  vi.mocked(api.uploadMediaFile).mockImplementation(async (_p, file) => ({
    complete: true,
    upload_id: "u",
    stage_id: `b/${file.name}`,
    filename: file.name,
    bytes: 1,
    duration_sec: 1.5,
  }));
  vi.mocked(api.importMediaBatchCommand).mockImplementation(
    async (_p, payload) => {
      const s = useDawStore.getState();
      const have = s.project!.tracks;
      const added = payload.items
        .filter((i) => !have.some((t) => t.id === i.track_id))
        .map((i) =>
          sampleTrack({
            id: i.track_id!,
            label: i.track_id!,
            media_path: `raw/${i.track_id}.wav`,
          }),
        );
      s.setProject({ ...s.project!, tracks: [...have, ...added] });
      return { history_head_id: "h" };
    },
  );
  vi.mocked(refreshDocumentProject).mockImplementation(
    async () => useDawStore.getState().project!,
  );
  useDawStore
    .getState()
    .hydrate("/tmp/test/episode.sharecut", minimalProject({ tracks: [] }));
  useDawStore.setState({ guestMode: null, stage: "edit" });
});

const EMPTY = sampleTrack({ id: "empty", media_path: null, duration_sec: 0 });

const sentItems = () =>
  vi
    .mocked(api.importMediaBatchCommand)
    .mock.calls.map(([, payload]) => payload.items[0]);

describe("Import audio", () => {
  it("adds a track each time, though the last one is selected", async () => {
    chosen = [new File(["a"], "maya.wav", { type: "audio/wav" })];
    await execute("media.import", {});
    chosen = [new File(["b"], "joss.wav", { type: "audio/wav" })];
    await execute("media.import", {});
    expect(sentItems()).toEqual([
      expect.objectContaining({ track_id: "maya", replace_existing: false }),
      expect.objectContaining({ track_id: "joss", replace_existing: false }),
    ]);
  });

  it("fills the selected track when it has no audio yet", async () => {
    const s = useDawStore.getState();
    s.setProject({
      ...s.project!,
      tracks: [EMPTY],
    });
    s.setSelection({ kind: "track", trackId: "empty" }, null);
    chosen = [new File(["a"], "maya.wav", { type: "audio/wav" })];
    await execute("media.import", {});
    expect(sentItems()).toEqual([
      expect.objectContaining({ track_id: "empty" }),
    ]);
  });

  it("leaves the empty track alone while another file is on its way to it", async () => {
    const s = useDawStore.getState();
    s.setProject({ ...s.project!, tracks: [EMPTY] });
    s.setSelection({ kind: "track", trackId: "empty" }, null);
    const upload = deferred<void>();
    const finish = vi.mocked(api.uploadMediaFile).getMockImplementation()!;
    vi.mocked(api.uploadMediaFile).mockImplementationOnce(async (...args) => {
      await upload.promise;
      return finish(...args);
    });
    chosen = [new File(["a"], "maya.wav", { type: "audio/wav" })];
    const first = execute("media.import", {});
    await vi.waitFor(() => expect(api.uploadMediaFile).toHaveBeenCalledOnce());
    chosen = [new File(["b"], "joss.wav", { type: "audio/wav" })];
    await execute("media.import", {});
    upload.resolve();
    await first;
    expect(sentItems().map((item) => item?.track_id)).toEqual([
      "joss",
      "empty",
    ]);
  });

  it("adds a track on a share link, which is not told where a recording lies", async () => {
    useDawStore.getState().hydrate(
      "share:tok",
      minimalProject({
        tracks: [
          sampleTrack({
            id: "host",
            media_path: null,
            has_source_audio: true,
          }),
        ],
        clips: {
          clip_count: 1,
          tracks: { host: [clipRow({ id: "c1", track_id: "host" })] },
        },
      }),
      "editor",
      ["listen", "comment", "suggest", "edit"],
    );
    useDawStore
      .getState()
      .setSelection({ kind: "track", trackId: "host" }, null);
    chosen = [new File(["b"], "joss.wav", { type: "audio/wav" })];
    await execute("media.import", {});
    expect(sentItems()).toEqual([
      expect.objectContaining({ track_id: "joss", replace_existing: false }),
    ]);
  });

  it("replaces the audio of a track that is named", async () => {
    const s = useDawStore.getState();
    s.setProject({
      ...s.project!,
      tracks: [sampleTrack({ id: "host", media_path: "raw/host.wav" })],
    });
    chosen = [new File(["a"], "maya.wav", { type: "audio/wav" })];
    await execute("media.import", { trackId: "host" });
    expect(sentItems()).toEqual([
      expect.objectContaining({ track_id: "host", replace_existing: true }),
    ]);
  });
});
