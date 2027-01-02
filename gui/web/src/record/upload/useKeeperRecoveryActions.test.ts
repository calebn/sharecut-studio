import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { deferred } from "../../test/deferred";
import { seedPendingKeeper } from "../../test/keepers";
import {
  keeperMetaComplete,
  keeperMetaPath,
  MemorySink,
} from "../keeper/store";
import * as recovery from "./recovery";
import {
  recoveryNotice,
  useKeeperRecoveryActions,
} from "./useKeeperRecoveryActions";

afterEach(() => vi.restoreAllMocks());

const ids = { sessionId: "room1", takeIndex: 0, participantId: "p_g" };

function renderActions(
  sink: MemorySink | null,
  overrides: {
    takeIndex?: number;
    recoverAllowed?: boolean;
    uploadAvailable?: boolean;
    onRecovered?: () => void;
    localSegments?: number | null;
    captureSettled?: boolean;
  } = {},
) {
  return renderHook(
    ({
      recoverAllowed,
      uploadAvailable,
      takeIndex,
      localSegments,
      captureSettled,
    }) =>
      useKeeperRecoveryActions({
        sink,
        sessionId: ids.sessionId,
        participantId: ids.participantId,
        takeIndex,
        recoverAllowed,
        uploadAvailable,
        localSegments,
        captureSettled,
        onRecovered: overrides.onRecovered ?? (() => undefined),
      }),
    {
      initialProps: {
        recoverAllowed: overrides.recoverAllowed ?? true,
        uploadAvailable: overrides.uploadAvailable ?? true,
        takeIndex: overrides.takeIndex ?? ids.takeIndex,
        localSegments:
          overrides.localSegments === undefined ? 1 : overrides.localSegments,
        captureSettled: overrides.captureSettled ?? true,
      },
    },
  );
}

function holdFirstKeeperRewrite(sink: MemorySink) {
  const started = deferred<void>();
  const release = deferred<void>();
  const rewriteHeader = sink.rewriteHeader.bind(sink);
  const rewrite = vi
    .spyOn(sink, "rewriteHeader")
    .mockImplementationOnce(async (path, header, byteLength) => {
      started.resolve();
      await release.promise;
      await rewriteHeader(path, header, byteLength);
    });
  return { started: started.promise, release: release.resolve, rewrite };
}

describe("recoveryNotice", () => {
  it("describes what was recovered", () => {
    expect(recoveryNotice({ recovered: 0, trimmed: 0 })).toMatch(
      /No partial recording/,
    );
    expect(recoveryNotice({ recovered: 1, trimmed: 0 })).toBe(
      "Recovered 1 partial segment. Saving to the project will resume.",
    );
    expect(recoveryNotice({ recovered: 2, trimmed: 1 })).toMatch(
      /2 partial segments.*trailing sample was dropped/,
    );
  });
});

describe("recoveryNotice with ended upload access", () => {
  it("keeps the zero-recovered notice independent of upload access", () => {
    expect(recoveryNotice({ recovered: 0, trimmed: 0 }, false)).toBe(
      "No partial recording needed recovery.",
    );
  });

  it("gives download advice and preserves trimmed-sample feedback", () => {
    expect(recoveryNotice({ recovered: 1, trimmed: 1 }, false)).toBe(
      "Recovered 1 partial segment. Download your full-quality recording to keep a copy. An incomplete trailing sample was dropped from the end.",
    );
  });
});

describe("useKeeperRecoveryActions", () => {
  it("handles a pending-only keeper and refreshes after confirmation", async () => {
    const sink = new MemorySink();
    const path = await seedPendingKeeper(sink, ids);
    const meta = keeperMetaPath(path);
    const confirmed = await sink.read(meta);
    await sink.write(
      meta,
      new TextEncoder().encode(
        JSON.stringify({
          ...ids,
          segmentIndex: 0,
          waiting: true,
          sampleRate: 48000,
          samplesWritten: 0,
          wallMs: 0,
          joinOffsetMs: 0,
        }),
      ),
    );
    const { result, rerender } = renderActions(sink);
    await waitFor(() => expect(result.current.limited).toBe(true));
    expect(result.current.notice).toMatch(/waiting for room confirmation/);
    expect(result.current.download).toBeUndefined();
    expect(result.current.downloaded).toBe(false);
    if (!confirmed) throw new Error("missing seeded metadata");
    await sink.write(meta, confirmed);
    rerender({
      takeIndex: 0,
      localSegments: 2,
      captureSettled: true,
      recoverAllowed: true,
      uploadAvailable: true,
    });
    await waitFor(() => expect(result.current.limited).toBe(false));
    expect(result.current.download).toBeDefined();
  });
  it("clears stale download and waiting status on a denied rescan", async () => {
    const sink = new MemorySink();
    vi.spyOn(recovery, "keeperDownloadAvailability")
      .mockResolvedValueOnce({
        available: true,
        waiting: true,
        unavailable: false,
      })
      .mockRejectedValueOnce(new Error("access denied"));
    const { result, rerender } = renderActions(sink);
    await waitFor(() =>
      expect(result.current.notice).toContain("waiting for room confirmation"),
    );
    expect(result.current.download).toBeDefined();
    rerender({
      takeIndex: 0,
      localSegments: 2,
      captureSettled: true,
      recoverAllowed: true,
      uploadAvailable: true,
    });
    await waitFor(() =>
      expect(result.current.notice).toContain("couldn't be verified"),
    );
    expect(result.current.notice).not.toContain(
      "waiting for room confirmation",
    );
    expect(result.current.download).toBeUndefined();
  });
  it("exposes no actions until the sink and session are known", () => {
    const { result } = renderActions(null);
    expect(result.current.download).toBeUndefined();
    expect(result.current.recover).toBeUndefined();
  });

  it("recovers once, announces the result, and re-polls upload", async () => {
    const sink = new MemorySink();
    await seedPendingKeeper(sink, ids);
    const onRecovered = vi.fn();
    const run = vi.spyOn(recovery, "recoverLocalKeepers");
    const { result } = renderActions(sink, { onRecovered });
    act(() => {
      result.current.recover?.();
      // A second click during the run is ignored.
      result.current.recover?.();
    });
    expect(result.current.busy).toBe(true);
    await waitFor(() => expect(result.current.busy).toBe(false));
    expect(run).toHaveBeenCalledOnce();
    expect(result.current.notice).toBe(
      "Recovered 1 partial segment. Saving to the project will resume.",
    );
    expect(result.current.error).toBeNull();
    expect(onRecovered).toHaveBeenCalledOnce();
  });

  it("does nothing while the room is not stopped and settled", async () => {
    const sink = new MemorySink();
    await seedPendingKeeper(sink, ids);
    const run = vi.spyOn(recovery, "recoverLocalKeepers");
    const { result } = renderActions(sink, { recoverAllowed: false });
    act(() => result.current.recover?.());
    expect(run).not.toHaveBeenCalled();
    expect(result.current.busy).toBe(false);
  });

  it("checks the latest recording state before recovering another segment", async () => {
    const sink = new MemorySink();
    const first = await seedPendingKeeper(sink, ids);
    const second = await seedPendingKeeper(sink, { ...ids, segmentIndex: 1 });
    const held = holdFirstKeeperRewrite(sink);
    const { result, rerender } = renderActions(sink);

    act(() => result.current.recover?.());
    await held.started;
    try {
      rerender({
        recoverAllowed: false,
        uploadAvailable: true,
        takeIndex: ids.takeIndex,
        localSegments: 2,
        captureSettled: false,
      });
    } finally {
      await act(async () => held.release());
    }

    await waitFor(() => expect(result.current.busy).toBe(false));
    expect(result.current.error).toContain("Recording resumed");
    expect(held.rewrite.mock.calls.map(([path]) => path)).toEqual([first]);
    expect(keeperMetaComplete(await sink.read(keeperMetaPath(first)))).toBe(
      true,
    );
    expect(keeperMetaComplete(await sink.read(keeperMetaPath(second)))).toBe(
      false,
    );
  });

  it("calls the latest onRecovered after a run completes", async () => {
    const sink = new MemorySink();
    await seedPendingKeeper(sink, ids);
    const held = holdFirstKeeperRewrite(sink);
    const original = vi.fn<() => void>();
    const replacement = vi.fn<() => void>();
    const { result, rerender } = renderHook(
      (onRecovered) =>
        useKeeperRecoveryActions({
          ...ids,
          sink,
          recoverAllowed: true,
          localSegments: 1,
          captureSettled: true,
          onRecovered,
        }),
      { initialProps: original },
    );

    act(() => result.current.recover?.());
    await held.started;
    try {
      rerender(replacement);
    } finally {
      await act(async () => held.release());
    }

    await waitFor(() => expect(result.current.busy).toBe(false));
    expect(result.current.error).toBeNull();
    expect(original).not.toHaveBeenCalled();
    expect(replacement).toHaveBeenCalledOnce();
  });

  it("reports failures in its own error channel and clears them on retry", async () => {
    const sink = new MemorySink();
    await seedPendingKeeper(sink, ids);
    const onRecovered = vi.fn();
    sink.rewriteHeader = async () => {
      throw new Error("locked");
    };
    const { result } = renderActions(sink, { onRecovered });
    act(() => result.current.recover?.());
    await waitFor(() => expect(result.current.error).toMatch(/locked/));
    // Re-poll anyway: a partial run may have recovered other segments.
    expect(onRecovered).toHaveBeenCalledOnce();
    act(() => result.current.download?.());
    expect(result.current.error).toBeNull();
    await waitFor(() => expect(result.current.busy).toBe(false));
  });

  it("surfaces download failures without a success notice", async () => {
    const { result } = renderActions(new MemorySink());
    act(() => result.current.download?.());
    await waitFor(() =>
      expect(result.current.error).toMatch(
        /No full-quality recording is available/,
      ),
    );
    expect(result.current.notice).toBeNull();
  });

  it("ignores a result that arrives after unmount", async () => {
    const sink = new MemorySink();
    let finish: (value: recovery.KeeperRecoveryResult) => void = () =>
      undefined;
    vi.spyOn(recovery, "recoverLocalKeepers").mockImplementation(
      () =>
        new Promise((resolve) => {
          finish = resolve;
        }),
    );
    const onRecovered = vi.fn();
    const { result, unmount } = renderActions(sink, { onRecovered });
    act(() => result.current.recover?.());
    unmount();
    await act(async () => finish({ recovered: 1, trimmed: 0 }));
    expect(onRecovered).not.toHaveBeenCalled();
  });
  it("recovers local audio without promising an unavailable upload", async () => {
    const sink = new MemorySink();
    await seedPendingKeeper(sink, ids);
    const { result } = renderActions(sink, { uploadAvailable: false });
    act(() => result.current.recover?.());
    await waitFor(() => expect(result.current.busy).toBe(false));
    expect(result.current.notice).toBe(
      "Recovered 1 partial segment. Download your full-quality recording to keep a copy.",
    );
    expect(result.current.error).toBeNull();
  });

  it("uses ended upload access when it changes during recovery", async () => {
    const sink = new MemorySink();
    await seedPendingKeeper(sink, ids);
    const rewriteHeader = sink.rewriteHeader.bind(sink);
    let release: () => void = () => undefined;
    const pendingWrite = new Promise<void>((resolve) => {
      release = resolve;
    });
    let writing = false;
    sink.rewriteHeader = async (path, header, byteLength) => {
      writing = true;
      await pendingWrite;
      await rewriteHeader(path, header, byteLength);
    };
    const { result, rerender } = renderActions(sink);
    act(() => result.current.recover?.());
    await waitFor(() => expect(writing).toBe(true));
    rerender({
      recoverAllowed: true,
      uploadAvailable: false,
      takeIndex: ids.takeIndex,
      localSegments: 1,
      captureSettled: true,
    });
    await act(async () => release());
    await waitFor(() => expect(result.current.busy).toBe(false));
    expect(result.current.notice).toBe(
      "Recovered 1 partial segment. Download your full-quality recording to keep a copy.",
    );
  });

  it("names the action in flight, and nothing once idle", async () => {
    const sink = new MemorySink();
    await seedPendingKeeper(sink, ids);
    const { result } = renderActions(sink);
    expect(result.current.running).toBeNull();
    act(() => result.current.recover?.());
    expect(result.current.running).toBe("recover");
    await waitFor(() => expect(result.current.busy).toBe(false));
    expect(result.current.running).toBeNull();
    let finish: () => void = () => undefined;
    vi.spyOn(recovery, "downloadLocalKeepers").mockImplementationOnce(
      () =>
        new Promise<void>((resolve) => {
          finish = resolve;
        }),
    );
    act(() => result.current.download?.());
    expect(result.current.running).toBe("download");
    await waitFor(() =>
      expect(recovery.downloadLocalKeepers).toHaveBeenCalled(),
    );
    await act(async () => finish());
    await waitFor(() => expect(result.current.running).toBeNull());
  });

  it("a finished download sets downloaded, and the next run clears it", async () => {
    const sink = new MemorySink();
    await seedPendingKeeper(sink, ids);
    vi.spyOn(recovery, "downloadLocalKeepers").mockResolvedValue(undefined);
    const { result } = renderActions(sink);
    expect(result.current.downloaded).toBe(false);
    act(() => result.current.download?.());
    await waitFor(() => expect(result.current.downloaded).toBe(true));
    await waitFor(() => expect(result.current.busy).toBe(false));
    act(() => result.current.recover?.());
    expect(result.current.downloaded).toBe(false);
    await waitFor(() => expect(result.current.busy).toBe(false));
  });

  it("a partial download leaves downloaded false and reports what was lost", async () => {
    const sink = new MemorySink();
    await seedPendingKeeper(sink, ids);
    const loss =
      "Downloaded 2 full-quality recordings; 1 missing segment could not be exported.";
    vi.spyOn(recovery, "downloadLocalKeepers").mockRejectedValue(
      new Error(loss),
    );
    const { result } = renderActions(sink);
    act(() => result.current.download?.());
    await waitFor(() => expect(result.current.error).toBe(loss));
    expect(result.current.downloaded).toBe(false);
  });

  it("stops counting a download once a later take exists", async () => {
    const sink = new MemorySink();
    await seedPendingKeeper(sink, ids);
    vi.spyOn(recovery, "downloadLocalKeepers").mockResolvedValue(undefined);
    const { result, rerender } = renderActions(sink);
    act(() => result.current.download?.());
    await waitFor(() => expect(result.current.downloaded).toBe(true));
    rerender({
      recoverAllowed: true,
      uploadAvailable: true,
      takeIndex: ids.takeIndex + 1,
      localSegments: 1,
      captureSettled: true,
    });
    expect(result.current.downloaded).toBe(false);
  });

  it("keeps downloaded while a second download runs and drops it only if that run fails", async () => {
    const sink = new MemorySink();
    await seedPendingKeeper(sink, ids);
    const run = vi
      .spyOn(recovery, "downloadLocalKeepers")
      .mockResolvedValueOnce(undefined);
    const { result } = renderActions(sink);
    act(() => result.current.download?.());
    await waitFor(() => expect(result.current.downloaded).toBe(true));
    await waitFor(() => expect(result.current.busy).toBe(false));

    let fail: (reason: Error) => void = () => undefined;
    run.mockImplementationOnce(
      () =>
        new Promise<void>((_resolve, reject) => {
          fail = reject;
        }),
    );
    act(() => result.current.download?.());
    expect(result.current.busy).toBe(true);
    expect(result.current.downloaded).toBe(true);
    await waitFor(() => expect(run).toHaveBeenCalledTimes(2));
    await act(async () => fail(new Error("Disk full.")));
    await waitFor(() => expect(result.current.busy).toBe(false));
    expect(result.current.downloaded).toBe(false);
    expect(result.current.error).toBe("Disk full.");
  });

  describe("downloaded names the audio the zip held", () => {
    const held = {
      recoverAllowed: true,
      uploadAvailable: true,
      takeIndex: ids.takeIndex,
      captureSettled: true,
    };

    it("drops once the device holds a segment the zip lacks, even in the same take", async () => {
      const sink = new MemorySink();
      await seedPendingKeeper(sink, ids);
      vi.spyOn(recovery, "downloadLocalKeepers").mockResolvedValue(undefined);
      const { result, rerender } = renderActions(sink);
      act(() => result.current.download?.());
      await waitFor(() => expect(result.current.downloaded).toBe(true));
      rerender({ ...held, localSegments: 2 });
      expect(result.current.downloaded).toBe(false);
      rerender({ ...held, localSegments: 1 });
      expect(result.current.downloaded).toBe(true);
    });

    it("is false while capture is unsettled and while the device count is unknown", async () => {
      const sink = new MemorySink();
      await seedPendingKeeper(sink, ids);
      vi.spyOn(recovery, "downloadLocalKeepers").mockResolvedValue(undefined);
      const { result, rerender } = renderActions(sink);
      act(() => result.current.download?.());
      await waitFor(() => expect(result.current.downloaded).toBe(true));
      rerender({ ...held, localSegments: 1, captureSettled: false });
      expect(result.current.downloaded).toBe(false);
      rerender({ ...held, localSegments: null });
      expect(result.current.downloaded).toBe(false);
    });

    it("does not count a zip when a resume lands while it is being built", async () => {
      const sink = new MemorySink();
      await seedPendingKeeper(sink, ids);
      let release: () => void = () => undefined;
      vi.spyOn(recovery, "downloadLocalKeepers").mockImplementation(
        () =>
          new Promise<void>((resolve) => {
            release = resolve;
          }),
      );
      const { result, rerender } = renderActions(sink);
      act(() => result.current.download?.());
      await waitFor(() => expect(result.current.running).toBe("download"));
      await seedPendingKeeper(sink, { ...ids, segmentIndex: 1 });
      rerender({ ...held, recoverAllowed: false, localSegments: 2 });
      await act(async () => release());
      await waitFor(() => expect(result.current.busy).toBe(false));
      rerender({ ...held, localSegments: 2 });
      expect(result.current.downloaded).toBe(false);
    });

    it("does not count a download taken while a segment is still open", async () => {
      const sink = new MemorySink();
      await seedPendingKeeper(sink, ids);
      vi.spyOn(recovery, "downloadLocalKeepers").mockResolvedValue(undefined);
      const { result, rerender } = renderActions(sink, {
        recoverAllowed: false,
      });
      act(() => result.current.download?.());
      await waitFor(() => expect(result.current.busy).toBe(false));
      rerender({ ...held, localSegments: 1 });
      expect(result.current.downloaded).toBe(false);
    });

    it("does not count a download whose device scan threw", async () => {
      const sink = new MemorySink();
      await seedPendingKeeper(sink, ids);
      vi.spyOn(recovery, "scanLocalTakes").mockRejectedValue(new Error("io"));
      vi.spyOn(recovery, "downloadLocalKeepers").mockResolvedValue(undefined);
      const { result } = renderActions(sink);
      act(() => result.current.download?.());
      await waitFor(() => expect(result.current.busy).toBe(false));
      expect(result.current.downloaded).toBe(false);
    });
  });
});
