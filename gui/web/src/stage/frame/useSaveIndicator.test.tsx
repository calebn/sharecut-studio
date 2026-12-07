import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useDawStore } from "../../state/dawStore";
import { beginDocumentSend } from "../../state/documentSendOrder";
import { minimalProject } from "../../test/fixtures";
import { useSaveIndicator } from "./useSaveIndicator";

const offlineStore = vi.hoisted(() => ({
  loadHostCommandCount: vi.fn(async () => 0),
  loadHostConflicts: vi.fn(async () => []),
  loadHostAttention: vi.fn(async () => ({ pending: 0, conflicts: [] })),
  loadGuestAttention: vi.fn(async () => ({ pending: 0, conflicts: [] })),
  loadCommandQueue: vi.fn(async () => []),
  loadConflicts: vi.fn(async () => []),
  clearConflicts: vi.fn(),
  clearHostConflicts: vi.fn(),
  dismissConflicts: vi.fn(),
  dismissHostConflicts: vi.fn(),
}));
vi.mock("../../services/offlineQueue/offlineStore", () => offlineStore);
vi.mock("../../services/offlineQueue/drainOfflineQueue", () => ({
  requestHostDrain: vi.fn(),
}));

const sharing = vi.hoisted(() => ({
  shareOrSave: vi.fn(async () => ({ kind: "shared" as const })),
}));
vi.mock("../../utils/shareOrSave", () => sharing);

const fetched = vi.hoisted(() => ({
  downloadProjectFile: vi.fn(async () => ({
    blob: new Blob(["{}"]),
    filename: "episode.sharecut",
  })),
}));
vi.mock("../../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api")>()),
  ...fetched,
}));

const pinned = vi.hoisted(() => ({ on: false }));
vi.mock("./useSaveState", async (importOriginal) => {
  const actual = await importOriginal<typeof import("./useSaveState")>();
  return {
    ...actual,
    useSaveState: () => {
      const real = actual.useSaveState();
      return pinned.on ? { ...real, state: { kind: "saved" as const } } : real;
    },
  };
});

const PATH = "/tmp/save-indicator-5061.sharecut";

async function settle(ms = 0) {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}

beforeEach(() => {
  vi.useFakeTimers();
  useDawStore.getState().hydrate(PATH, minimalProject(), null);
});

afterEach(() => {
  pinned.on = false;
  vi.useRealTimers();
});

describe("useSaveIndicator", () => {
  it("gives a host a download and leaves out a time until a save has finished", async () => {
    const { result } = renderHook(() => useSaveIndicator());
    await settle();
    expect(result.current).toMatchObject({ state: "saved" });
    expect(result.current?.onDownload).toBeTypeOf("function");
    expect(result.current?.savedAtMs).toBeUndefined();
  });

  it("hands the download's abort signal to the share or save", async () => {
    const { result } = renderHook(() => useSaveIndicator());
    await settle();
    const controller = new AbortController();
    await act(async () => {
      await result.current?.onDownload?.(controller.signal);
    });
    expect(fetched.downloadProjectFile).toHaveBeenCalledWith(
      PATH,
      controller.signal,
    );
    expect(sharing.shareOrSave).toHaveBeenCalledWith(
      expect.objectContaining({ filename: "episode.sharecut" }),
      controller.signal,
    );
  });

  it("stamps the time a save finished, for Saved just now", async () => {
    vi.setSystemTime(1_000_000);
    const { result } = renderHook(() => useSaveIndicator());
    await settle();
    const send = beginDocumentSend(PATH, "c1");
    await settle();
    expect(result.current).toMatchObject({ state: "saving" });
    vi.setSystemTime(1_005_000);
    send.finish();
    await settle();
    expect(result.current).toMatchObject({
      state: "saved",
      savedAtMs: 1_005_000,
    });
    await settle(30_000);
    expect(result.current?.savedAtMs).toBe(1_005_000);
  });

  it("forgets the time when the project changes", async () => {
    vi.setSystemTime(1_000_000);
    const { result } = renderHook(() => useSaveIndicator());
    await settle();
    const send = beginDocumentSend(PATH, "c1");
    await settle();
    send.finish();
    await settle();
    expect(result.current?.savedAtMs).toBeDefined();
    act(() => {
      useDawStore
        .getState()
        .hydrate("/tmp/other-5061.sharecut", minimalProject(), null);
    });
    await settle();
    expect(result.current).toMatchObject({ state: "saved" });
    expect(result.current?.savedAtMs).toBeUndefined();
  });

  it("forgets the time when the project changes while the state stays saved", async () => {
    vi.setSystemTime(1_000_000);
    const { result } = renderHook(() => useSaveIndicator());
    await settle();
    const send = beginDocumentSend(PATH, "c1");
    await settle();
    send.finish();
    await settle();
    expect(result.current?.savedAtMs).toBeDefined();
    pinned.on = true;
    act(() => {
      useDawStore
        .getState()
        .hydrate("/tmp/other-5061.sharecut", minimalProject(), null);
    });
    expect(result.current).toMatchObject({ state: "saved" });
    expect(result.current?.savedAtMs).toBeUndefined();
    await settle();
    expect(result.current?.savedAtMs).toBeUndefined();
  });

  it("gives a recording key no download", async () => {
    useDawStore.getState().hydrate("record:room-5061", minimalProject(), null);
    const { result } = renderHook(() => useSaveIndicator());
    await settle();
    expect(result.current?.onDownload).toBeUndefined();
  });

  it("gives a share guest no download", async () => {
    useDawStore.getState().hydrate("share:tok-5061", minimalProject(), null);
    useDawStore.setState({
      guestMode: "comment",
      shareCapabilities: ["comment"],
    });
    const { result } = renderHook(() => useSaveIndicator());
    await settle();
    expect(result.current).toMatchObject({ state: "saved" });
    expect(result.current?.onDownload).toBeUndefined();
  });
});
