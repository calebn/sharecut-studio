import { beforeEach, describe, expect, it, vi } from "vitest";
import { redoHistory, undoHistory } from "../api";
import {
  documentAuthority,
  resetDocumentAuthority,
} from "../document/authorityState";
import { useDawStore } from "../state/dawStore";
import { minimalProject } from "../test/fixtures";
import type { HistoryEntryId } from "../types/project";
import { ApiError } from "../utils/apiError";
import { clearRegisteredCommands, execute } from "./execute";
import { _resetHistoryMovesForTests, registerHistoryCommands } from "./history";
import { registerHistoryUndone } from "./historyUndoneHost";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  undoHistory: vi.fn(async () => null),
  redoHistory: vi.fn(async () => null),
}));

vi.mock("./trackMix", () => ({ flushPendingMix: vi.fn(async () => {}) }));

const heard = vi.fn();

beforeEach(() => {
  clearRegisteredCommands();
  registerHistoryCommands();
  _resetHistoryMovesForTests();
  heard.mockReset();
  registerHistoryUndone(heard);
  vi.mocked(undoHistory).mockReset().mockResolvedValue(null);
  vi.mocked(redoHistory).mockReset().mockResolvedValue(null);
  const project = minimalProject();
  useDawStore.setState({
    projectPath: "/tmp/ep",
    project: {
      ...project,
      history: {
        ...project.history,
        head_id: "fix-head" as HistoryEntryId,
        can_undo: true,
        can_redo: true,
      },
    },
    feedbackToast: null,
  });
  resetDocumentAuthority("/tmp/ep");
  documentAuthority.seq = 1;
});

describe("history undo tells the word list", () => {
  it("names the head it undid after a successful undo", async () => {
    expect(await execute("history.undo")).toEqual({ status: "ok" });
    expect(heard).toHaveBeenCalledExactlyOnceWith("/tmp/ep", "fix-head");
  });

  it("stays quiet when the undo was refused", async () => {
    vi.mocked(undoHistory).mockRejectedValueOnce(
      new ApiError("Did not undo", "history_stale", 409),
    );
    await execute("history.undo");
    expect(heard).not.toHaveBeenCalled();
  });

  it("stays quiet when the undo failed", async () => {
    vi.mocked(undoHistory).mockRejectedValueOnce(new Error("down"));
    await execute("history.undo").catch(() => null);
    expect(heard).not.toHaveBeenCalled();
  });

  it("stays quiet on a redo", async () => {
    await execute("history.redo");
    expect(heard).not.toHaveBeenCalled();
  });

  it("survives a listener that throws", async () => {
    heard.mockImplementation(() => {
      throw new Error("boom");
    });
    expect(await execute("history.undo")).toEqual({ status: "ok" });
  });
});
