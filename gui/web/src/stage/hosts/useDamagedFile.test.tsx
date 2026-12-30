import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import * as api from "../../api";
import type { HostLoadKind } from "../../shellLoadFailure";
import { useDawStore } from "../../state/dawStore";
import { ApiError } from "../../utils/apiError";
import { LoadFailureCover } from "./HostBody";

vi.mock("../../api", async (original) => ({
  ...(await original<typeof api>()),
  loadDamagedFile: vi.fn(),
  restoreDamagedFile: vi.fn(),
}));

const load = vi.mocked(api.loadDamagedFile);
const restore = vi.mocked(api.restoreDamagedFile);
const PATH = "/tmp/rosa/episode.sharecut";

function show(kind: HostLoadKind = "damaged") {
  const onRetry = vi.fn();
  render(
    <LoadFailureCover
      stage="edit"
      failure={{
        source: "shell",
        cause: { audience: "host", kind },
        name: "Rosa",
        onRetry,
        onHome: vi.fn(),
      }}
    />,
  );
  return onRetry;
}

const button = () =>
  screen.findByRole("button", { name: "Restore from History" });

beforeEach(() => {
  vi.clearAllMocks();
  useDawStore.setState({ projectPath: PATH, statusAnnouncement: "" });
  load.mockResolvedValue({ restorable_at: new Date().toISOString() });
});

describe("a damaged project file", () => {
  it("comes back from History at a press, and the episode loads again", async () => {
    restore.mockResolvedValue({
      made_at: "",
      kept_as: "episode.sharecut.damaged-1",
      needs_sync: true,
    });
    const onRetry = show();
    await userEvent.click(await button());
    await waitFor(() => expect(onRetry).toHaveBeenCalledTimes(1));
    expect(restore).toHaveBeenCalledWith(PATH);
    expect(useDawStore.getState().statusAnnouncement).toContain(
      "as episode.sharecut.damaged-1. Some originals are only in your bucket",
    );
  });

  it("says when the last step was made", async () => {
    show();
    await button();
    expect(screen.getByRole("alert")).toHaveTextContent(
      `ShareCut can't read "Rosa" because its file is damaged. Its history can bring it back. Last step: just now.`,
    );
    expect(
      screen.getByRole("button", { name: "All projects" }),
    ).toBeInTheDocument();
  });

  it("says why it did not work, and can be pressed again", async () => {
    restore.mockRejectedValue(
      new ApiError("The disk is full.", "disk_full", 507),
    );
    const onRetry = show();
    await userEvent.click(await button());
    expect(await screen.findByRole("status")).not.toBeEmptyDOMElement();
    expect(onRetry).not.toHaveBeenCalled();
    expect(await button()).toBeEnabled();
  });

  it("loads the episode when its file can be read again", async () => {
    restore.mockRejectedValue(new ApiError("", "project_not_damaged", 409));
    const onRetry = show();
    await userEvent.click(await button());
    await waitFor(() => expect(onRetry).toHaveBeenCalledTimes(1));
    expect(useDawStore.getState().statusAnnouncement).toBe("");
  });

  it("keeps the words about a backup when History has nothing to read", async () => {
    load.mockResolvedValue({ restorable_at: null });
    show();
    await waitFor(() => expect(load).toHaveBeenCalled());
    expect(screen.getByRole("alert")).toHaveTextContent(
      "Restore the file from a backup",
    );
    expect(
      screen.getByRole("button", { name: "Try again" }),
    ).toBeInTheDocument();
  });

  it("is asked about only when the file is damaged", () => {
    show("missing");
    expect(load).not.toHaveBeenCalled();
  });
});
