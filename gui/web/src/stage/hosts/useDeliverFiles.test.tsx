import { renderHook, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({
  tauri: false,
  list: vi.fn(),
  guest: vi.fn(),
  reveal: vi.fn(),
  saveCopy: vi.fn(),
}));
vi.mock("@tauri-apps/api/core", () => ({ isTauri: () => mocks.tauri }));
vi.mock("../../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api")>()),
  listExportedFiles: mocks.list,
  readGuestExportedFiles: mocks.guest,
  revealExportedFile: mocks.reveal,
  saveExportedFileCopy: mocks.saveCopy,
}));

import { hostFileAccess } from "../../services/hostFileAccess";
import { useDawStore } from "../../state/dawStore";
import { ApiError } from "../../utils/apiError";
import { useDeliverFiles } from "./useDeliverFiles";

const PATH = "/tmp/ep/episode.sharecut";
const ENTRY = {
  id: "ep.mp3",
  name: "ep.mp3",
  kind: "audio",
  label: "Listening file",
  bytes: 5,
  current: true,
};

beforeEach(() => {
  mocks.tauri = false;
  mocks.list.mockReset().mockResolvedValue({
    files: [ENTRY],
    archive: null,
    folder: null,
    lastExportedAt: "2026-06-01T12:00:00Z",
  });
  mocks.guest.mockReset();
  mocks.reveal.mockReset().mockResolvedValue(undefined);
  mocks.saveCopy.mockReset().mockResolvedValue(true);
  useDawStore.setState({ statusMessage: null } as never);
});

describe("hostFileAccess", () => {
  it("reveals in the desktop app and downloads in a browser", () => {
    mocks.tauri = true;
    expect(hostFileAccess()).toBe("reveal");
    mocks.tauri = false;
    expect(hostFileAccess()).toBe("download");
  });
});

describe("useDeliverFiles", () => {
  it("reveals the file pressed through the host in the app", async () => {
    const { result } = renderHook(() =>
      useDeliverFiles(PATH, { access: "reveal" }),
    );
    await waitFor(() => expect(result.current.load).toBe("ready"));
    result.current.onReveal?.(result.current.files[0] as never);
    expect(mocks.reveal).toHaveBeenCalledWith(PATH, "ep.mp3");
  });

  it("gives downloads a link and says the download started", async () => {
    const announce = vi.fn();
    useDawStore.setState({ announceStatus: announce } as never);
    const { result } = renderHook(() =>
      useDeliverFiles(PATH, { access: "download" }),
    );
    await waitFor(() => expect(result.current.load).toBe("ready"));
    expect(result.current.files[0]?.href).toContain("/api/export/files/ep.mp3");
    result.current.onStarted?.();
    expect(announce).toHaveBeenCalledWith(
      "Download started. Check your downloads.",
      expect.anything(),
    );
  });

  it("passes on whether the host allows exports from the share link", async () => {
    mocks.guest.mockResolvedValue({
      inventory: { files: [ENTRY], archive: null },
      revision: "first",
      exporting: false,
      guestRender: false,
    });
    const { result } = renderHook(() =>
      useDeliverFiles("share:tok", {
        access: "download",
        watchGuestPublication: true,
      }),
    );
    await waitFor(() => expect(result.current.guestRender).toBe(false));
  });

  it("reads nothing for a null path", () => {
    renderHook(() => useDeliverFiles(null, { access: "download" }));
    expect(mocks.list).not.toHaveBeenCalled();
  });

  it("forwards lastExportedAt from the listing onto DeliverFiles", async () => {
    const { result } = renderHook(() =>
      useDeliverFiles(PATH, { access: "reveal" }),
    );
    await waitFor(() => expect(result.current.load).toBe("ready"));
    expect(result.current.lastExportedAt).toBe("2026-06-01T12:00:00Z");
  });

  it("announces save-copy outcomes via toastCatalog in desktop mode", async () => {
    const announce = vi.fn();
    useDawStore.setState({
      stage: "deliver",
      projectPath: PATH,
      projectEpoch: 1,
      announceStatus: announce,
    } as never);
    const { result } = renderHook(() =>
      useDeliverFiles(PATH, { access: "reveal" }),
    );
    await waitFor(() => expect(result.current.load).toBe("ready"));

    const file = result.current.files[0] as never;
    await result.current.onSaveCopy?.(file);
    expect(mocks.saveCopy).toHaveBeenCalledWith(PATH, "ep.mp3");
    expect(announce).toHaveBeenCalledWith("Export copy saved.", {});

    announce.mockClear();
    mocks.saveCopy.mockResolvedValueOnce(false);
    await result.current.onSaveCopy?.(file);
    expect(announce).not.toHaveBeenCalled();

    mocks.saveCopy.mockRejectedValueOnce(
      new ApiError("in export dir", "export_copy_in_export_dir", 409),
    );
    await result.current.onSaveCopy?.(file);
    expect(announce).toHaveBeenLastCalledWith(
      "Choose a folder outside this episode's export folder.",
      { tone: "error" },
    );

    mocks.saveCopy.mockRejectedValueOnce(
      new ApiError("no picker", "export_copy_no_picker", 409),
    );
    await result.current.onSaveCopy?.(file);
    expect(announce).toHaveBeenLastCalledWith(
      "This computer couldn't open a save dialog. Use Download in your browser.",
      { tone: "error" },
    );

    mocks.saveCopy.mockRejectedValueOnce(
      new ApiError("changed", "export_copy_changed", 409),
    );
    await result.current.onSaveCopy?.(file);
    expect(announce).toHaveBeenLastCalledWith(
      "That export changed. Refresh the file list and try again.",
      { tone: "error" },
    );

    mocks.saveCopy.mockRejectedValueOnce(
      new ApiError("failed", "export_copy_failed", 409),
    );
    await result.current.onSaveCopy?.(file);
    expect(announce).toHaveBeenLastCalledWith(
      "Studio couldn't save that copy. Choose another location or try again.",
      { tone: "error" },
    );
  });
});
