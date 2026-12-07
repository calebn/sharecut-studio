import { act, fireEvent, render, screen, within } from "@testing-library/react";
import {
  afterEach,
  beforeEach,
  describe,
  expect,
  it,
  onTestFinished,
  vi,
} from "vitest";
import { clearRegisteredCommands } from "../../commands/execute";
import { registerDawCommands } from "../../commands/register";
import { ReviewQueue } from "../../review/ReviewQueue";
import {
  OPEN_REVIEW_ATTENTION_EVENT,
  REVIEW_ATTENTION_ID,
} from "../../review/reviewQueueModel";
import type { OfflineConflict } from "../../services/offlineQueue/offlineStore";
import { useDawStore } from "../../state/dawStore";
import { beginDocumentSend } from "../../state/documentSendOrder";
import {
  noteReviewAnswer,
  noteReviewTransportFailure,
} from "../../state/hostReach";
import { useDaw } from "../../state/useDaw";
import { reviewContent } from "../../storybook/reviewContent";
import { SaveIndicator } from "../../system/SaveIndicator";
import { minimalProject, offlineConflict } from "../../test/fixtures";
import { useReviewAttention } from "../hosts/useReviewAttention";
import { saveIndicatorOf } from "./useSaveIndicator";
import { RETRY_HOLD_MS, useSaveState } from "./useSaveState";

const offlineStore = vi.hoisted(() => {
  const state = {
    clearConflicts: vi.fn(),
    clearHostConflicts: vi.fn(),
    dismissConflicts: vi.fn(),
    dismissHostConflicts: vi.fn(),
    loadConflicts: vi.fn(),
    loadCommandQueue: vi.fn(),
    loadHostCommandCount: vi.fn(),
    loadHostConflicts: vi.fn(),
  };
  return {
    ...state,
    loadHostAttention: vi.fn(async (path: string) => {
      const [pending, conflicts] = await Promise.all([
        state.loadHostCommandCount(path),
        state.loadHostConflicts(path),
      ]);
      return { pending, conflicts };
    }),
    loadGuestAttention: vi.fn(async (token: string) => {
      const [queue, conflicts] = await Promise.all([
        state.loadCommandQueue(token),
        state.loadConflicts(token),
      ]);
      return { pending: queue.length, conflicts };
    }),
  };
});
const drain = vi.hoisted(() => ({ requestHostDrain: vi.fn() }));

vi.mock("../../services/offlineQueue/offlineStore", () => offlineStore);
vi.mock("../../services/offlineQueue/drainOfflineQueue", () => drain);

const PATH = "/tmp/save-state-1448.json";

/** The save state as the header shows it, plus what pressing it does. */
function SaveDot() {
  const { state, attention, retriesInPlace } = useSaveState();
  return (
    <>
      <span data-testid="attention" data-kind={attention.kind} />
      {state ? (
        <SaveIndicator
          {...saveIndicatorOf(state, attention, false, retriesInPlace)}
        />
      ) : null}
    </>
  );
}

/** The Review queue as the host sees it, for the Needs attention rows. */
function Rows() {
  const projectPath = useDaw((s) => s.projectPath);
  return (
    <ReviewQueue
      items={[]}
      content={reviewContent}
      selectedId={null}
      filter="all"
      attention={useReviewAttention(projectPath)}
      onFilter={vi.fn()}
      onSelect={vi.fn()}
    />
  );
}

function pressInPopover(name: string | RegExp) {
  fireEvent.click(document.querySelector<HTMLElement>(".sys-save-btn")!);
  fireEvent.click(
    within(screen.getByRole("dialog")).getByRole("button", { name }),
  );
}

const failedLight = () => screen.getByRole("button", { name: "Save failed" });

async function settle(ms = 0) {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}

function mountAttentionTarget() {
  const target = document.createElement("div");
  target.id = REVIEW_ATTENTION_ID;
  target.tabIndex = -1;
  document.body.append(target);
  return target;
}

beforeEach(() => {
  clearRegisteredCommands();
  registerDawCommands();
  vi.useFakeTimers();
  for (const mock of [
    ...Object.values(offlineStore),
    ...Object.values(drain),
  ]) {
    mock.mockReset();
  }
  offlineStore.loadHostCommandCount.mockResolvedValue(0);
  offlineStore.loadHostConflicts.mockResolvedValue([]);
  offlineStore.dismissHostConflicts.mockResolvedValue({
    pending: 0,
    conflicts: [],
  });
  offlineStore.loadConflicts.mockResolvedValue([]);
  offlineStore.loadCommandQueue.mockResolvedValue([]);
  drain.requestHostDrain.mockResolvedValue(undefined);
  useDawStore.getState().hydrate(PATH, minimalProject(), null);
});

afterEach(() => {
  vi.useRealTimers();
  clearRegisteredCommands();
});

describe("useSaveState", () => {
  it("shows nothing until the queue has been read, then Saved", async () => {
    render(<SaveDot />);
    expect(screen.queryByRole("status")).toBeNull();
    await settle();
    expect(screen.getByRole("status")).toHaveTextContent("Saved");
  });

  it("stays Saved when the only refusal is an Undo with nothing to undo", async () => {
    offlineStore.loadHostConflicts.mockResolvedValue([
      offlineConflict({
        command: { type: "UndoHistory" },
        reason: "Nothing to undo",
      }),
    ]);
    render(<SaveDot />);
    await settle();
    expect(screen.getByRole("status")).toHaveTextContent("Saved");
  });

  it("reads Saving while a send is in flight and Saved once it ends", async () => {
    render(<SaveDot />);
    await settle();
    let send!: ReturnType<typeof beginDocumentSend>;
    act(() => {
      send = beginDocumentSend(PATH, "cmd-1");
    });
    expect(screen.getByRole("status")).toHaveTextContent("Saving");
    act(() => send.finish());
    await settle();
    expect(screen.getByRole("status")).toHaveTextContent("Saved");
  });

  it("never reads Saved between a failed send and the queue read that follows it", async () => {
    render(<SaveDot />);
    await settle();
    let send!: ReturnType<typeof beginDocumentSend>;
    act(() => {
      send = beginDocumentSend(PATH, "cmd-late");
    });
    let release!: (count: number) => void;
    offlineStore.loadHostCommandCount.mockReturnValue(
      new Promise<number>((resolve) => {
        release = resolve;
      }),
    );
    act(() => send.finish());
    expect(screen.getByRole("status")).toHaveTextContent("Saving");
    await settle(500);
    expect(screen.getByRole("status")).not.toHaveTextContent("Saved");
    await act(async () => {
      release(1);
    });
    await settle();
    expect(screen.getByRole("status")).toHaveTextContent("1 waiting");
    expect(screen.queryByText("Saved")).toBeNull();
  });

  it("reads the queue as soon as a send ends, not at the next poll", async () => {
    render(<SaveDot />);
    await settle();
    let send!: ReturnType<typeof beginDocumentSend>;
    act(() => {
      send = beginDocumentSend(PATH, "cmd-2");
    });
    offlineStore.loadHostCommandCount.mockResolvedValue(1);
    act(() => send.finish());
    await settle();
    expect(screen.getByRole("status")).toHaveTextContent("1 waiting");
  });

  it("stays saved on a refused edit and the Needs attention rows give the reason", async () => {
    offlineStore.loadHostConflicts.mockResolvedValue([
      offlineConflict({ reason: "The clip moved" }),
    ]);
    render(
      <>
        <SaveDot />
        <Rows />
      </>,
    );
    await settle();
    expect(screen.getByRole("status")).toHaveTextContent("Saved");
    expect(
      screen.getByRole("group", { name: /Needs attention/ }),
    ).toHaveTextContent("The clip moved");
  });

  it("opens Review and moves focus to Needs attention when a failed save's Retry is pressed", async () => {
    const blocking = {
      ...offlineConflict({ reason: "The project file is missing." }),
      blocksSave: true,
    } as OfflineConflict;
    offlineStore.loadHostConflicts.mockResolvedValue([blocking]);
    const target = mountAttentionTarget();
    render(<SaveDot />);
    await settle();
    expect(screen.getByTestId("attention")).toHaveAttribute(
      "data-kind",
      "button",
    );
    pressInPopover("Open Needs attention");
    await settle();
    expect(useDawStore.getState().stage).toBe("review");
    expect(target).toHaveFocus();
    expect(drain.requestHostDrain).not.toHaveBeenCalled();
    target.remove();
  });

  describe("when the server's answer to the last edit is not known", () => {
    const unknownRetry = offlineConflict({
      kind: "unknown",
      reason:
        "The server may have applied this edit. Retrying will reuse the same command.",
      recovery: "retry-same-command",
      command: { command_id: "cmd-unknown", type: "RenameProject" },
    });

    it("sends the kept edit again from Retry and stays on the stage", async () => {
      offlineStore.loadHostCommandCount.mockResolvedValue(1);
      offlineStore.loadHostConflicts.mockResolvedValue([unknownRetry]);
      const target = mountAttentionTarget();
      onTestFinished(() => target.remove());
      useDawStore.setState({ stage: "edit" });
      render(<SaveDot />);
      await settle();
      expect(useDawStore.getState().stage).toBe("edit");
      pressInPopover("Retry");
      await settle();
      expect(drain.requestHostDrain).toHaveBeenCalledWith(PATH);
      expect(useDawStore.getState().stage).toBe("edit");
      expect(target).not.toHaveFocus();
    });

    it("says the kept sentence in the popover, not in an alert", async () => {
      offlineStore.loadHostCommandCount.mockResolvedValue(1);
      offlineStore.loadHostConflicts.mockResolvedValue([unknownRetry]);
      render(<SaveDot />);
      await settle();
      expect(screen.queryByRole("alert")).toBeNull();
      fireEvent.click(failedLight());
      expect(screen.getByRole("dialog")).toHaveTextContent(
        "We can't tell if your last change was saved. It is kept on this device. Retry sends it again.",
      );
    });

    it("holds Saving for a moment after Retry, ignores more clicks, then shows the real state", async () => {
      offlineStore.loadHostCommandCount.mockResolvedValue(1);
      offlineStore.loadHostConflicts.mockResolvedValue([unknownRetry]);
      render(<SaveDot />);
      await settle();
      pressInPopover("Retry");
      await settle();
      expect(drain.requestHostDrain).toHaveBeenCalledTimes(1);
      expect(screen.getByRole("status")).toHaveTextContent("Saving");
      expect(screen.getByRole("button", { name: "Saving" })).toHaveFocus();
      await settle(RETRY_HOLD_MS - 100);
      expect(screen.getByRole("status")).toHaveTextContent("Saving");
      await settle(150);
      expect(failedLight()).toBeInTheDocument();
      expect(drain.requestHostDrain).toHaveBeenCalledTimes(1);
    });

    it("keeps Saving until the hold ends even when the queue is already clear", async () => {
      offlineStore.loadHostCommandCount.mockResolvedValue(1);
      offlineStore.loadHostConflicts.mockResolvedValue([unknownRetry]);
      render(<SaveDot />);
      await settle();
      pressInPopover("Retry");
      offlineStore.loadHostCommandCount.mockResolvedValue(0);
      offlineStore.loadHostConflicts.mockResolvedValue([]);
      await settle(RETRY_HOLD_MS - 100);
      expect(document.querySelector(".sys-save")).toHaveTextContent("Saving");
      await settle(2500);
      expect(document.querySelector(".sys-save")).toHaveTextContent("Saved");
    });

    it("does not claim the kept edit is resent when Retry opens Review", async () => {
      offlineStore.loadHostCommandCount.mockResolvedValue(0);
      offlineStore.loadHostConflicts.mockResolvedValue([
        offlineConflict({
          kind: "unknown",
          reason: "Undo may have applied.",
          recovery: "inspect-history",
          command: { command_id: "cmd-undo", type: "Undo" },
        }),
      ]);
      render(<SaveDot />);
      await settle();
      expect(failedLight()).toBeInTheDocument();
      fireEvent.click(failedLight());
      expect(screen.getByRole("dialog")).not.toHaveTextContent(
        "Retry sends it again",
      );
      expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
    });

    it("keeps the Project can't be saved light for a blocked save", async () => {
      offlineStore.loadHostConflicts.mockResolvedValue([
        {
          ...offlineConflict({ reason: "The project file is missing." }),
          blocksSave: true,
        } as OfflineConflict,
      ]);
      render(<SaveDot />);
      await settle();
      expect(screen.queryByRole("alert")).toBeNull();
      fireEvent.click(
        screen.getByRole("button", { name: "Project can't be saved" }),
      );
      expect(screen.getByRole("dialog")).toHaveTextContent(
        "The project file is missing.",
      );
    });
  });

  it("asks a phone Review stage to open its queue while the group is not mounted yet", async () => {
    const blocking = {
      ...offlineConflict({ reason: "The project file is missing." }),
      blocksSave: true,
    } as OfflineConflict;
    offlineStore.loadHostConflicts.mockResolvedValue([blocking]);
    const asked = vi.fn();
    window.addEventListener(OPEN_REVIEW_ATTENTION_EVENT, asked);
    render(<SaveDot />);
    await settle();
    pressInPopover("Open Needs attention");
    await settle(100);
    expect(asked).toHaveBeenCalled();
    const target = mountAttentionTarget();
    await settle(100);
    expect(target).toHaveFocus();
    target.remove();
    window.removeEventListener(OPEN_REVIEW_ATTENTION_EVENT, asked);
  });

  it("fails on unreadable saved edits and its Retry reads the queue again", async () => {
    offlineStore.loadHostCommandCount.mockRejectedValueOnce(new Error("idb"));
    const target = mountAttentionTarget();
    onTestFinished(() => target.remove());
    useDawStore.setState({ stage: "edit" });
    render(
      <>
        <SaveDot />
        <Rows />
      </>,
    );
    await settle();
    expect(failedLight()).toBeInTheDocument();
    expect(screen.getByTestId("attention")).toHaveAttribute(
      "data-kind",
      "button",
    );
    offlineStore.loadHostCommandCount.mockClear();
    offlineStore.loadHostCommandCount.mockResolvedValue(0);
    pressInPopover("Retry");
    await settle();
    expect(offlineStore.loadHostCommandCount).toHaveBeenCalledWith(PATH);
    expect(target).not.toHaveFocus();
    expect(useDawStore.getState().stage).toBe("edit");
    target.remove();
    expect(drain.requestHostDrain).not.toHaveBeenCalled();
    expect(document.querySelector(".sys-save")).toHaveTextContent("Saved");
    expect(
      screen.queryByRole("group", { name: /Needs attention/ }),
    ).not.toBeInTheDocument();
  });

  it("reveals dismissed History as inspect-only and keeps its queue reservation", async () => {
    const history = offlineConflict({
      kind: "unknown",
      reason: "Undo may have been applied.",
      recovery: "inspect-history",
      command: { command_id: "undo-1", type: "UndoHistory" },
    });
    offlineStore.loadHostCommandCount.mockResolvedValue(1);
    offlineStore.loadHostConflicts.mockResolvedValue([history]);
    offlineStore.dismissHostConflicts.mockResolvedValue({
      pending: 1,
      conflicts: [{ ...history, dismissed: true }],
    });
    const tree = (
      <>
        <SaveDot />
        <Rows />
      </>
    );
    const rendered = render(tree);
    await settle();

    fireEvent.click(screen.getByRole("button", { name: "Dismiss all" }));
    await settle();
    expect(
      screen.getByRole("group", { name: /Needs attention/ }),
    ).toHaveAccessibleName(/1 pending/);
    rendered.unmount();
    offlineStore.loadHostConflicts.mockResolvedValue([
      { ...history, dismissed: true },
    ]);
    render(tree);
    await settle();
    expect(
      screen.getByRole("group", { name: /Needs attention/ }),
    ).toHaveAccessibleName(/1 pending/);
    pressInPopover("Open Needs attention");

    const rows = screen.getByRole("group", { name: /Needs attention/ });
    await settle();
    expect(rows).toHaveFocus();
    expect(useDawStore.getState().stage).toBe("review");
    expect(
      screen.queryByRole("button", { name: "Dismiss all" }),
    ).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Inspect History" }));
    expect(useDawStore.getState().openSheet).toBe("history");
    expect(drain.requestHostDrain).not.toHaveBeenCalled();
  });

  it("focuses the Needs attention rows that a dismissed History outcome brings back", async () => {
    const history = offlineConflict({
      kind: "unknown",
      reason: "Undo may have been applied.",
      recovery: "inspect-history",
      command: { command_id: "undo-2", type: "UndoHistory" },
    });
    offlineStore.loadHostConflicts.mockResolvedValue([
      { ...history, dismissed: true },
    ]);
    render(
      <>
        <SaveDot />
        <Rows />
      </>,
    );
    await settle();
    expect(
      screen.queryByRole("group", { name: /Needs attention/ }),
    ).not.toBeInTheDocument();

    pressInPopover("Open Needs attention");
    await settle();

    const rows = screen.getByRole("group", { name: /Needs attention/ });
    expect(rows).toHaveFocus();
    expect(
      screen.getByRole("button", { name: "Inspect History" }),
    ).toBeInTheDocument();
  });

  describe("as a share guest", () => {
    const queued = (n: number) =>
      Array.from({ length: n }, (_, i) => ({ command_id: `q${i}` }));

    function hydrateGuest(shareCapabilities: string[] | null) {
      useDawStore.getState().hydrate("share:tok-1448", minimalProject(), null);
      useDawStore.setState({ guestMode: "comment", shareCapabilities });
    }

    it("shows Saved once the guest queue has been read, without reading a host queue", async () => {
      hydrateGuest(["comment"]);
      render(<SaveDot />);
      expect(screen.queryByRole("status")).toBeNull();
      await settle();
      expect(screen.getByRole("status")).toHaveTextContent("Saved");
      expect(offlineStore.loadCommandQueue).toHaveBeenCalledWith("tok-1448");
      expect(offlineStore.loadHostCommandCount).not.toHaveBeenCalled();
    });

    it("describes queued guest edits as waiting to send", async () => {
      hydrateGuest(["comment"]);
      offlineStore.loadCommandQueue.mockResolvedValue(queued(2));
      render(<SaveDot />);
      await settle();
      expect(screen.getByRole("status")).toHaveTextContent("2 waiting to send");
    });

    it("turns to Retry when the saved edits cannot be read", async () => {
      hydrateGuest(["comment"]);
      offlineStore.loadCommandQueue.mockRejectedValue(new Error("idb"));
      render(<SaveDot />);
      await settle();
      expect(failedLight()).toBeInTheDocument();
      offlineStore.loadCommandQueue.mockClear();
      offlineStore.loadCommandQueue.mockResolvedValue([]);
      pressInPopover("Retry");
      await settle();
      expect(offlineStore.loadCommandQueue).toHaveBeenCalledWith("tok-1448");
      expect(screen.getByRole("status")).toHaveTextContent("Saved");
    });

    it("opens Review and focuses the Needs attention group when a guest's blocked save is pressed", async () => {
      hydrateGuest(["comment"]);
      const blocking = {
        ...offlineConflict({ reason: "The project file is missing." }),
        blocksSave: true,
      } as OfflineConflict;
      offlineStore.loadConflicts.mockResolvedValue([blocking]);
      const target = mountAttentionTarget();
      render(<SaveDot />);
      await settle();
      expect(screen.getByTestId("attention")).toHaveAttribute(
        "data-kind",
        "button",
      );
      pressInPopover("Open Needs attention");
      await settle();
      expect(useDawStore.getState().stage).toBe("review");
      expect(target).toHaveFocus();
      expect(drain.requestHostDrain).not.toHaveBeenCalled();
      target.remove();
    });

    it("says it is a saved copy, with the waiting count, when the host cannot be reached", async () => {
      hydrateGuest(null);
      offlineStore.loadCommandQueue.mockResolvedValue(queued(1));
      render(<SaveDot />);
      await settle();
      expect(
        screen.getByRole("button", { name: /^Saved copy/ }),
      ).toHaveTextContent("Saved copy · 1 waiting");
      fireEvent.click(screen.getByRole("button", { name: /^Saved copy/ }));
      expect(screen.getByRole("dialog")).toHaveTextContent(
        "Showing a saved copy because the host can't be reached. It is read-only.",
      );
    });

    describe("when the host stops answering", () => {
      const goAway = () =>
        act(() => {
          noteReviewTransportFailure("tok-1448");
          noteReviewTransportFailure("tok-1448");
        });

      it("says so with the waiting count, one sentence, and no Saving while a poll is in flight", async () => {
        hydrateGuest(["comment"]);
        offlineStore.loadCommandQueue.mockResolvedValue(queued(2));
        render(<SaveDot />);
        await settle();
        goAway();
        expect(
          screen.getByRole("button", { name: /^Can't reach the host/ }),
        ).toHaveTextContent("Can't reach the host · 2 waiting");
        expect(screen.getByRole("status")).toHaveTextContent(
          "Can't reach the host, 2 waiting to send. This page keeps trying.",
        );
        const end = beginDocumentSend("share:tok-1448", "c1");
        await settle();
        expect(screen.getAllByRole("status")).toHaveLength(1);
        expect(screen.getByRole("status")).not.toHaveTextContent("Saving");
        end.finish();
      });

      it("returns to Saved when the host answers", async () => {
        hydrateGuest(["comment"]);
        render(<SaveDot />);
        await settle();
        goAway();
        expect(screen.getByRole("status")).toHaveTextContent(
          "Can't reach the host",
        );
        act(() => noteReviewAnswer("tok-1448"));
        expect(screen.getByRole("status")).toHaveTextContent(/^Saved$/);
      });

      it("keeps saying it is a saved copy on the copy", async () => {
        hydrateGuest(null);
        render(<SaveDot />);
        await settle();
        goAway();
        expect(screen.getByRole("status")).toHaveTextContent("Saved copy");
      });

      it("says nothing about a host project", async () => {
        render(<SaveDot />);
        await settle();
        act(() => {
          noteReviewTransportFailure("tok-1448");
          noteReviewTransportFailure("tok-1448");
        });
        expect(screen.getByRole("status")).toHaveTextContent(/^Saved$/);
      });
    });
  });
});
