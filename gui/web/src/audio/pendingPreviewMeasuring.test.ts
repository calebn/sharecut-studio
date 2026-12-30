import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { hostFetch } from "../api/documentTransport";
import { useDawStore } from "../state/dawStore";
import { minimalProject, pendingEditView } from "../test/fixtures";
import {
  playPendingPreview,
  ROOM_TONE_GAVE_UP_REASON,
  ROOM_TONE_MEASURING_STATUS,
  releasePendingPreview,
} from "./pendingPreview";

vi.mock("../api/documentTransport", () => ({ hostFetch: vi.fn() }));

const PATH = "/tmp/measuring.json";

/** A 44-byte header and 0.5 s of 8 kHz mono silence. */
function wav(): Response {
  const frames = 4000;
  const buffer = new ArrayBuffer(44 + frames * 2);
  const view = new DataView(buffer);
  const text = (at: number, value: string) => {
    for (let i = 0; i < value.length; i++)
      view.setUint8(at + i, value.charCodeAt(i));
  };
  text(0, "RIFF");
  view.setUint32(4, 36 + frames * 2, true);
  text(8, "WAVE");
  text(12, "fmt ");
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true);
  view.setUint16(22, 1, true);
  view.setUint32(24, 8000, true);
  view.setUint32(28, 16000, true);
  view.setUint16(32, 2, true);
  view.setUint16(34, 16, true);
  text(36, "data");
  view.setUint32(40, frames * 2, true);
  return new Response(buffer, { headers: { "Content-Type": "audio/wav" } });
}

function measuring(): Response {
  return new Response(JSON.stringify({ detail: "Measuring room tone…" }), {
    status: 503,
    headers: {
      "Retry-After": "2",
      "X-Sharecut-Error-Code": "room_tone_measuring",
    },
  });
}

describe("playPendingPreview while room tone is measured (#4874)", () => {
  let announce: ReturnType<typeof vi.fn>;
  let begin: ReturnType<typeof vi.fn>;

  beforeEach(() => {
    vi.useFakeTimers();
    vi.mocked(hostFetch).mockReset();
    useDawStore.setState({ guestMode: null });
    useDawStore
      .getState()
      .hydrate(
        PATH,
        minimalProject({ pending_edits: [pendingEditView({ id: "cut" })] }),
      );
    announce = vi.fn();
    begin = vi.fn();
    useDawStore.setState({
      announceStatus: announce,
      beginSourcePreview: begin,
    } as never);
    globalThis.URL.createObjectURL = vi.fn(() => "blob:preview");
    globalThis.URL.revokeObjectURL = vi.fn();
  });

  afterEach(() => {
    releasePendingPreview("cut");
    vi.useRealTimers();
  });

  it("says it is measuring once, waits, and plays when the host is ready", async () => {
    vi.mocked(hostFetch)
      .mockResolvedValueOnce(measuring())
      .mockResolvedValueOnce(measuring())
      .mockResolvedValueOnce(wav());
    const outcome = playPendingPreview(PATH, "cut", "suggested");
    await vi.advanceTimersByTimeAsync(4_100);
    await expect(outcome).resolves.toEqual({ status: "ok" });
    expect(hostFetch).toHaveBeenCalledTimes(3);
    expect(announce).toHaveBeenCalledTimes(1);
    expect(announce).toHaveBeenCalledWith(ROOM_TONE_MEASURING_STATUS);
    expect(begin).toHaveBeenCalledTimes(1);
  });

  it("gives up with a clear reason after the wait cap", async () => {
    vi.mocked(hostFetch).mockImplementation(async () => measuring());
    const outcome = playPendingPreview(PATH, "cut", "suggested");
    const settled = vi.fn();
    void outcome.then(settled);
    // It keeps asking for three minutes, not less.
    await vi.advanceTimersByTimeAsync(175_000);
    expect(settled).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(6_000);
    await expect(outcome).resolves.toEqual({
      status: "disabled",
      reason: ROOM_TONE_GAVE_UP_REASON,
    });
    expect(begin).not.toHaveBeenCalled();
  });

  it("stops asking when another preview takes over", async () => {
    vi.mocked(hostFetch).mockImplementation(async () => measuring());
    const outcome = playPendingPreview(PATH, "cut", "suggested");
    await vi.advanceTimersByTimeAsync(10);
    releasePendingPreview("cut");
    await vi.advanceTimersByTimeAsync(10);
    await expect(outcome).resolves.toEqual({ status: "superseded" });
    expect(hostFetch).toHaveBeenCalledTimes(1);
  });

  it("still reports any other failure at once", async () => {
    vi.mocked(hostFetch).mockResolvedValueOnce(
      new Response(JSON.stringify({ detail: "Nope." }), { status: 500 }),
    );
    const outcome = await playPendingPreview(PATH, "cut", "suggested");
    expect(outcome.status).toBe("disabled");
    expect(hostFetch).toHaveBeenCalledTimes(1);
    expect(announce).not.toHaveBeenCalled();
  });

  it("refuses on Record before it makes a blob URL", async () => {
    useDawStore.setState({ stage: "record" });
    vi.mocked(hostFetch).mockResolvedValueOnce(wav());
    const outcome = await playPendingPreview(PATH, "cut", "suggested");
    expect(outcome).toEqual({
      status: "disabled",
      reason: "Record has no player.",
    });
    expect(globalThis.URL.createObjectURL).not.toHaveBeenCalled();
    expect(begin).not.toHaveBeenCalled();
  });
});
