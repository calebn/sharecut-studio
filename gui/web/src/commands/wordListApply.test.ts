import { beforeEach, describe, expect, it, vi } from "vitest";
import { submitDocumentCommand } from "../api";
import { useDawStore } from "../state/dawStore";
import { DocumentCommand } from "../types/documentCommands.generated";
import { ApiError } from "../utils/apiError";
import { applyWordList, UNDO_APPLY_NAME } from "./wordListApply";

vi.mock("../api", async (original) => ({
  ...(await original<typeof import("../api")>()),
  submitDocumentCommand: vi.fn(),
}));

const submit = vi.mocked(submitDocumentCommand);
const SCOPE = { projectPath: "/tmp/ep", projectEpoch: 1 };
const focusBack = () => null;
const OPTIONS = { returnFocus: focusBack, retry: async () => undefined };
const reply = (changed: number, head: string | null) => ({
  ok: true,
  history_head_id: head,
  command: { payload: { result: { changed } } },
});

const toast = () => useDawStore.getState().feedbackToast;

beforeEach(() => {
  vi.clearAllMocks();
  useDawStore.setState({
    projectPath: "/tmp/ep",
    projectEpoch: 1,
    feedbackToast: null,
  });
});

describe("applyWordList", () => {
  it("sends the command with no token and announces the places with an Undo for that step", async () => {
    submit.mockResolvedValue(reply(3, "h-7"));
    await expect(applyWordList(SCOPE, OPTIONS)).resolves.toBe("applied");
    expect(submit).toHaveBeenCalledWith(
      "/tmp/ep",
      DocumentCommand.ApplyWordList,
      {},
    );
    expect(toast()?.message).toBe("Applied the word list in 3 places.");
    expect(toast()?.undo).toBe("h-7");
    expect(toast()?.undoAriaLabel).toBe(UNDO_APPLY_NAME);
    expect(toast()?.returnFocus).toBe(focusBack);
  });

  it("says 1 place for one change", async () => {
    submit.mockResolvedValue(reply(1, "h-7"));
    await applyWordList(SCOPE, OPTIONS);
    expect(toast()?.message).toBe("Applied the word list in 1 place.");
  });

  it("offers no Undo when nothing changed", async () => {
    submit.mockResolvedValue(reply(0, null));
    await expect(applyWordList(SCOPE, OPTIONS)).resolves.toBe("nothing");
    expect(toast()?.message).toBe("Nothing to change in the transcript.");
    expect(toast()?.undo).toBeNull();
  });

  it("says it is queued when the send is held back", async () => {
    submit.mockResolvedValue({ ok: true, queued: true });
    await expect(applyWordList(SCOPE, OPTIONS)).resolves.toBe("queued");
    expect(toast()?.message).toBe("Apply queued. Still sending.");
    expect(toast()?.undo).toBeNull();
  });

  it("offers Try again when the episode is busy, and the retry sends again", async () => {
    const options = {
      returnFocus: focusBack,
      retry: async () => {
        await applyWordList(SCOPE, options);
      },
    };
    submit.mockRejectedValueOnce(new ApiError("busy", "project_busy", 503));
    await expect(applyWordList(SCOPE, options)).resolves.toBe("failed");
    expect(toast()?.message).toBe(
      "Couldn't apply the word list yet: the episode is busy.",
    );
    expect(toast()?.tone).toBe("error");
    expect(toast()?.action?.label).toBe("Try again");
    submit.mockResolvedValueOnce(reply(2, "h-7"));
    await toast()?.action?.run();
    expect(submit).toHaveBeenCalledTimes(2);
    expect(toast()?.message).toBe("Applied the word list in 2 places.");
  });

  it("names a running job without server text", async () => {
    submit.mockRejectedValue(new ApiError("server words", "job_running", 400));
    await applyWordList(SCOPE, OPTIONS);
    expect(toast()?.message).toBe(
      "Couldn't apply the word list: wait for the run or export to finish.",
    );
    expect(toast()?.action).toBeNull();
  });

  it("uses one plain line for any other failure", async () => {
    submit.mockRejectedValue(
      new ApiError("secret detail", "word_list_plan_stale", 409),
    );
    await applyWordList(SCOPE, OPTIONS);
    expect(toast()?.message).toBe("Couldn't apply the word list. Try again.");
    expect(toast()?.message).not.toContain("secret");
  });

  it("stays quiet when the episode changed while it was sending", async () => {
    submit.mockImplementation(async () => {
      useDawStore.setState({ projectEpoch: 2 });
      return reply(1, "h-7");
    });
    await applyWordList(SCOPE, OPTIONS);
    expect(toast()).toBeNull();
  });
});
