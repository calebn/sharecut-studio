import { beforeEach, describe, expect, it, vi } from "vitest";
import { endOverlayCopy, keepOverlayFile } from "../api";
import { cancelOverlayFileCopy, copyOverlayFile } from "./overlayFileCopy";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  endOverlayCopy: vi.fn(async () => undefined),
  keepOverlayFile: vi.fn(),
}));

const PATH = "/tmp/show.sharecut";
const KEPT = { ref: "a", media_path: "raw/overlays/a.mov", kind: "broll" };
const start = (signal = new AbortController().signal) =>
  copyOverlayFile(
    {
      projectPath: PATH,
      path: "/Users/ada/a.mov",
      kind: "broll",
      overlayId: null,
      sound: false,
    },
    signal,
  );
const sentId = () => vi.mocked(keepOverlayFile).mock.calls[0]?.[2];

describe("copyOverlayFile", () => {
  beforeEach(() => {
    vi.mocked(endOverlayCopy).mockReset().mockResolvedValue(undefined);
    vi.mocked(keepOverlayFile)
      .mockReset()
      .mockImplementation(
        (_path, _file, _copyId, signal) =>
          new Promise((_, reject) => {
            signal?.addEventListener("abort", () => reject(signal.reason));
          }),
      );
  });

  it.each([
    ["it is cancelled", () => cancelOverlayFileCopy(PATH)],
    [
      "the page goes, as for another show",
      () => window.dispatchEvent(new Event("pagehide")),
    ],
  ])("ends the copy on the host when %s", async (_when, end) => {
    const copy = start();
    end();
    await expect(copy).rejects.toThrow(/abort/i);
    expect(sentId()).toBeTruthy();
    expect(endOverlayCopy).toHaveBeenCalledExactlyOnceWith(sentId());
  });

  it("leaves a finished copy alone", async () => {
    vi.mocked(keepOverlayFile).mockResolvedValue(
      KEPT as Awaited<ReturnType<typeof keepOverlayFile>>,
    );
    await expect(start()).resolves.toMatchObject({ ref: "a" });
    window.dispatchEvent(new Event("pagehide"));
    expect(endOverlayCopy).not.toHaveBeenCalled();
  });
});
