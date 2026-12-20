import { beforeEach, describe, expect, it, vi } from "vitest";
import { submitDocumentCommand } from "../api";
import { useDawStore } from "../state/dawStore";
import { minimalProject } from "../test/fixtures";
import { DocumentCommand } from "../types/documentCommands.generated";
import { clearRegisteredCommands, execute } from "./execute";
import { _resetSingleFlightsForTests } from "./register";
import { registerApplyWordListCommand } from "./transcriptApplyWordList";

vi.mock("../api", async (original) => ({
  ...(await original<typeof import("../api")>()),
  submitDocumentCommand: vi.fn(),
}));

const submit = vi.mocked(submitDocumentCommand);
const applied = (changed: number, head: string | null) => ({
  ok: true,
  history_head_id: head,
  command: { payload: { result: { changed } } },
});

beforeEach(() => {
  vi.clearAllMocks();
  _resetSingleFlightsForTests();
  clearRegisteredCommands();
  registerApplyWordListCommand();
  useDawStore.getState().hydrate("/tmp/ep", minimalProject());
  useDawStore.setState({
    projectEpoch: 1,
    pipelineJob: null,
    feedbackToast: null,
  });
});

describe("transcript.applyWordList", () => {
  it("offers Undo on the toast for the step the apply left", async () => {
    submit.mockResolvedValue(applied(2, "h-apply"));
    await expect(execute("transcript.applyWordList")).resolves.toEqual({
      status: "ok",
    });
    expect(submit).toHaveBeenCalledWith(
      "/tmp/ep",
      DocumentCommand.ApplyWordList,
      {},
    );
    expect(useDawStore.getState().feedbackToast).toMatchObject({
      message: "Applied the word list in 2 places.",
      undo: "h-apply",
    });
  });

  it("is host only and sends nothing for a share key", async () => {
    useDawStore.getState().hydrate("share:abc", minimalProject());
    const result = await execute("transcript.applyWordList");
    expect(result.status).toBe("disabled");
    expect(submit).not.toHaveBeenCalled();
  });

  it("waits for a running pipeline and says why", async () => {
    useDawStore.setState({
      pipelineJob: { id: "j", kind: "pipeline", status: "running" } as never,
    });
    await expect(execute("transcript.applyWordList")).resolves.toEqual({
      status: "disabled",
      reason: "You can apply the word list when the run finishes.",
    });
    expect(submit).not.toHaveBeenCalled();
  });

  it("drops a second press while one is in flight", async () => {
    let release!: (value: Record<string, unknown>) => void;
    submit.mockReturnValueOnce(
      new Promise((resolve) => {
        release = resolve;
      }),
    );
    const first = execute("transcript.applyWordList");
    const second = await execute("transcript.applyWordList");
    expect(second.status).toBe("disabled");
    release(applied(0, null));
    await first;
    expect(submit).toHaveBeenCalledTimes(1);
  });
});
