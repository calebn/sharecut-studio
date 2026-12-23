import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { hostFetch } from "../api/documentTransport";
import { useDawStore } from "../state/dawStore";
import { deferred } from "../test/deferred";
import {
  minimalProject,
  pendingEditView,
  sessionSuggestionView,
  wavResponse,
} from "../test/fixtures";
import {
  playPendingPreview,
  playSessionPreview,
  releasePendingPreview,
  releaseSessionPreview,
} from "./pendingPreview";

vi.mock("../api/documentTransport", () => ({ hostFetch: vi.fn() }));

const PATH = "/tmp/preview-side.json";

describe("a preview whose render is in flight when the side flips", () => {
  let begin: ReturnType<typeof vi.fn>;

  beforeEach(() => {
    vi.mocked(hostFetch).mockReset();
    useDawStore.setState({ guestMode: null });
    useDawStore.getState().hydrate(
      PATH,
      minimalProject({
        pending_edits: [pendingEditView({ id: "cut" })],
        session_suggestions: [sessionSuggestionView()],
      }),
    );
    useDawStore.getState().setAuditionMode("mix");
    begin = vi.fn();
    useDawStore.setState({ beginSourcePreview: begin } as never);
    globalThis.URL.createObjectURL = vi.fn(() => "blob:preview");
    globalThis.URL.revokeObjectURL = vi.fn();
  });

  afterEach(() => {
    releasePendingPreview("cut");
    releaseSessionPreview("ss-1");
  });

  it("is superseded and never begins a source preview when the render lands after the side flipped", async () => {
    const render = deferred<Response>();
    vi.mocked(hostFetch).mockReturnValueOnce(render.promise);
    useDawStore.getState().setAuditionMode("raw");
    const outcome = playPendingPreview(PATH, "cut", "current", {
      padSec: 3,
      side: "A",
    });
    useDawStore.getState().setAuditionMode("mix");
    render.resolve(wavResponse(1));
    await expect(outcome).resolves.toEqual({ status: "superseded" });
    expect(begin).not.toHaveBeenCalled();
  });

  it("says where the file sits in the show, for the picture", async () => {
    const response = wavResponse(1);
    for (const [name, value] of [
      ["Mode", "current"],
      ["Start-Sec", "4.000"],
      ["End-Sec", "5.000"],
      ["Edit-Start-Sec", "4.200"],
      ["Edit-End-Sec", "4.500"],
      ["Suggested-At-Sec", "1.000"],
      ["Shift-Sec", "0.000"],
    ] as const)
      response.headers.set(`X-Preview-${name}`, value);
    vi.mocked(hostFetch).mockResolvedValueOnce(response);
    await playPendingPreview(PATH, "cut", "current");
    expect(begin).toHaveBeenCalledWith(
      expect.objectContaining({ places: [{ atSec: 0, showSec: 4 }] }),
    );
  });

  it("does the same for a pickup preview", async () => {
    const render = deferred<Response>();
    vi.mocked(hostFetch).mockReturnValueOnce(render.promise);
    useDawStore.getState().setAuditionMode("raw");
    const outcome = playSessionPreview(PATH, "ss-1", "current", {
      padSec: 4,
      side: "A",
    });
    useDawStore.getState().setAuditionMode("mix");
    render.resolve(wavResponse(1));
    await expect(outcome).resolves.toEqual({ status: "superseded" });
    expect(begin).not.toHaveBeenCalled();
  });

  it("an Edit preview, which passes no side, still plays after a flip", async () => {
    const render = deferred<Response>();
    vi.mocked(hostFetch).mockReturnValueOnce(render.promise);
    useDawStore.getState().setAuditionMode("raw");
    const outcome = playPendingPreview(PATH, "cut", "current", { padSec: 3 });
    useDawStore.getState().setAuditionMode("mix");
    render.resolve(wavResponse(1));
    await expect(outcome).resolves.toEqual({ status: "ok" });
    expect(begin).toHaveBeenCalledTimes(1);
  });

  it("still plays when the mode changed within the same side", async () => {
    const render = deferred<Response>();
    vi.mocked(hostFetch).mockReturnValueOnce(render.promise);
    const outcome = playPendingPreview(PATH, "cut", "suggested", {
      padSec: 3,
      side: "B",
    });
    useDawStore.getState().setAuditionMode("fx");
    render.resolve(wavResponse(1));
    await expect(outcome).resolves.toEqual({ status: "ok" });
    expect(begin).toHaveBeenCalledTimes(1);
  });
});
