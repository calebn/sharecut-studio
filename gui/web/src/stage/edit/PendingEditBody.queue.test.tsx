import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { pendingEditBaseline } from "../../api/documentEdits";
import { executePointerCommand } from "../../commands/pointer";
import { registerDawCommands } from "../../commands/register";
import { QUEUED_NOTICE_POLL_MS } from "../../inspector/useQueuedReviewNotice";
import { useDawStore } from "../../state/dawStore";
import { expectNoA11yViolations } from "../../test/a11y";
import { expectTip } from "../../test/expectTip";
import { minimalProject, pendingEditView } from "../../test/fixtures";
import { decide } from "../../test/pendingDecision";
import { PENDING_REVIEW_QUEUED_MESSAGE } from "../../utils/pendingEditLabels";
import { PendingEditBody } from "./PendingEditBody";

const mocks = vi.hoisted(() => ({
  approveEdits: vi.fn(),
  applySuggestedActions: vi.fn(),
  updatePendingEdit: vi.fn(),
  loadHostCommandQueue: vi.fn(),
  loadHostConflicts: vi.fn(),
}));
vi.mock("../../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api")>()),
  approveEdits: mocks.approveEdits,
  applySuggestedActions: mocks.applySuggestedActions,
  updatePendingEdit: mocks.updatePendingEdit,
}));
vi.mock("../../services/offlineQueue/offlineStore", async (importOriginal) => ({
  ...(await importOriginal<
    typeof import("../../services/offlineQueue/offlineStore")
  >()),
  loadHostCommandQueue: mocks.loadHostCommandQueue,
  loadHostConflicts: mocks.loadHostConflicts,
}));

const edit = pendingEditView({
  id: "queued-cut",
  source_start: 10,
  source_end: 12,
  timeline_start: 10,
  timeline_end: 12,
  timebase: "source",
});
const command = {
  command_id: "queued-timing",
  client_id: "fixture-client",
  client_seq: 1,
  created_at: 0,
  type: "UpdatePendingEdit",
  payload: { id: edit.id, start: 10.01, end: 12.01 },
};
const clickUser = () =>
  userEvent.setup({ advanceTimers: (ms) => vi.advanceTimersByTime(ms) });

const pollQueue = () =>
  act(() => vi.advanceTimersByTimeAsync(QUEUED_NOTICE_POLL_MS));

describe("pending timing queue settlement", () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  beforeEach(() => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    registerDawCommands();
    mocks.approveEdits.mockReset().mockResolvedValue({
      queued: true,
      count: null,
      historyHead: null,
    });
    mocks.loadHostCommandQueue.mockReset().mockResolvedValue([]);
    mocks.loadHostConflicts.mockReset().mockResolvedValue([]);
    mocks.updatePendingEdit
      .mockReset()
      .mockResolvedValue({ queued: true, commandId: command.command_id });
    useDawStore
      .getState()
      .hydrate("/tmp/p.json", minimalProject({ pending_edits: [edit] }));
    useDawStore
      .getState()
      .setSelection(
        { kind: "pending", id: edit.id, trackId: edit.track_id },
        null,
      );
  });

  async function commitField(
    user: ReturnType<typeof clickUser>,
    label: string,
    text: string,
  ) {
    const box = screen.getByRole("spinbutton", { name: label });
    await waitFor(() => expect(box).not.toHaveAttribute("aria-readonly"));
    box.focus();
    await user.keyboard("{Enter}");
    const input = screen.getByRole("textbox", { name: label });
    await user.clear(input);
    await user.type(input, `${text}{Enter}`);
  }

  it("says an approval that is still sending is not done yet", async () => {
    const { container } = render(<PendingEditBody edit={edit} />);
    await waitFor(() =>
      expect(screen.queryByText("Checking queued timing…")).toBeNull(),
    );
    mocks.loadHostCommandQueue.mockResolvedValue([
      { ...command, type: "ApproveEdits", payload: { ids: [edit.id] } },
    ]);
    await decide("cut");
    expect(await screen.findByRole("status")).toHaveTextContent(
      "Still sending.",
    );
    expect(screen.queryByRole("alert")).toBeNull();
    await expectNoA11yViolations(container);
  });

  it("clears Still sending once the queued approval leaves the queue", async () => {
    render(<PendingEditBody edit={edit} />);
    await waitFor(() =>
      expect(screen.queryByText("Checking queued timing…")).toBeNull(),
    );
    mocks.loadHostCommandQueue.mockResolvedValue([
      { ...command, type: "ApproveEdits", payload: { ids: [edit.id] } },
    ]);
    await decide("cut");
    expect(await screen.findByRole("status")).toHaveTextContent(
      "Still sending.",
    );
    mocks.loadHostCommandQueue.mockResolvedValue([]);
    await pollQueue();
    await waitFor(() =>
      expect(screen.getByRole("status")).toBeEmptyDOMElement(),
    );
  });

  it.each([{ rejected: false }, { rejected: true }])(
    "settles unchanged bounds with $rejected rejection",
    async ({ rejected }) => {
      const user = clickUser();
      render(<PendingEditBody edit={edit} />);
      const start = screen.getByRole("spinbutton", { name: "Source start" });
      mocks.loadHostCommandQueue.mockResolvedValue([command]);
      await commitField(user, "Source start", "10.01");
      expect(await screen.findByRole("status")).toHaveTextContent(
        "Still sending.",
      );
      expect(start).toHaveAttribute("aria-readonly", "true");
      expect(start).toHaveAttribute("aria-valuetext", "10.010000 s");
      mocks.loadHostCommandQueue.mockResolvedValue([]);
      mocks.loadHostConflicts.mockResolvedValue(
        rejected ? [{ command, reason: "stale" }] : [],
      );
      await pollQueue();
      await waitFor(() => {
        expect(screen.getByRole("status")).toBeEmptyDOMElement();
        expect(start).not.toHaveAttribute("aria-readonly");
        expect(start).toHaveAttribute(
          "aria-valuetext",
          rejected ? "10.010000 s" : "10.000000 s",
        );
        expect(
          screen.getByRole("spinbutton", { name: "Source end" }),
        ).toHaveAttribute("aria-valuetext", "12.000000 s");
      });
    },
  );

  it("preserves later typing when a queued no-op is acknowledged", async () => {
    const user = clickUser();
    render(<PendingEditBody edit={edit} />);
    mocks.loadHostCommandQueue.mockResolvedValue([command]);
    await commitField(user, "Source start", "10.01");
    expect(await screen.findByRole("status")).toHaveTextContent(
      "Still sending.",
    );
    mocks.loadHostCommandQueue.mockResolvedValue([]);
    await pollQueue();
    await waitFor(() =>
      expect(screen.getByRole("status")).toBeEmptyDOMElement(),
    );
    await commitField(user, "Source start", "10.02");
    expect(mocks.updatePendingEdit).toHaveBeenCalledTimes(2);
    expect(mocks.updatePendingEdit).toHaveBeenLastCalledWith(
      "/tmp/p.json",
      edit.id,
      10.02,
      12,
      true,
      undefined,
      pendingEditBaseline(edit),
    );
  });

  it("blocks approval after remount until this edit's durable timing command drains", async () => {
    mocks.loadHostCommandQueue.mockResolvedValue([command]);
    const first = render(<PendingEditBody edit={edit} />);
    await act(async () => {});
    first.unmount();
    render(<PendingEditBody edit={edit} />);
    await act(async () => {});
    expect(
      screen.getByRole("spinbutton", { name: "Source start" }),
    ).toHaveAttribute("aria-readonly", "true");
    await act(async () => {
      expect(await executePointerCommand("edit.delete")).toEqual({
        status: "disabled",
        reason: "Wait for the current action to finish.",
      });
    });
    expect(mocks.approveEdits).not.toHaveBeenCalled();
    mocks.loadHostCommandQueue.mockResolvedValue([]);
    await pollQueue();
    await waitFor(() =>
      expect(
        screen.getByRole("spinbutton", { name: "Source start" }),
      ).not.toHaveAttribute("aria-readonly"),
    );
    await decide("cut");
    expect(mocks.approveEdits).toHaveBeenCalledTimes(1);
  });

  it("links the specific checking and queued messages to both timing fields", async () => {
    mocks.loadHostCommandQueue.mockResolvedValue([command]);
    render(<PendingEditBody edit={edit} />);
    const fields = [
      screen.getByRole("spinbutton", { name: "Source start" }),
      screen.getByRole("spinbutton", { name: "Source end" }),
    ];
    for (const field of fields) {
      expect(field).toHaveAccessibleDescription("Checking queued timing…");
    }
    await waitFor(() => {
      for (const field of fields) {
        expect(field).toHaveAccessibleDescription(
          PENDING_REVIEW_QUEUED_MESSAGE,
        );
      }
    });
    expect(screen.getByRole("status")).toHaveTextContent(
      PENDING_REVIEW_QUEUED_MESSAGE,
    );
    expect(screen.getAllByRole("status")).toHaveLength(1);
    mocks.loadHostCommandQueue.mockResolvedValue([]);
    await pollQueue();
    await waitFor(() => {
      for (const field of fields) {
        expect(field).not.toHaveAccessibleDescription();
        expect(field).not.toHaveAttribute("aria-readonly");
      }
    });
    expect(screen.getByRole("status")).toBeEmptyDOMElement();
  });

  it("disables Cut and Keep while this edit's timing is queued", async () => {
    mocks.loadHostCommandQueue.mockResolvedValue([command]);
    render(<PendingEditBody edit={edit} />);
    await waitFor(() =>
      expectTip(
        screen.getByRole("button", { name: "Keep" }),
        "Wait for the current action to finish.",
      ),
    );
    expect(screen.getByRole("button", { name: "Cut" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Keep" })).toBeDisabled();
  });

  it("blocks a shorten or lower Cut from the bar while this edit's timing is queued", async () => {
    const shorten = { ...edit, suggested_action: "shorten" as const };
    useDawStore
      .getState()
      .hydrate("/tmp/p.json", minimalProject({ pending_edits: [shorten] }));
    useDawStore.getState().setSelection(
      {
        kind: "pending",
        id: shorten.id,
        trackId: shorten.track_id,
      },
      null,
    );
    mocks.loadHostCommandQueue.mockResolvedValue([command]);
    render(<PendingEditBody edit={shorten} />);
    await act(async () => {});
    await act(async () => {
      expect(await executePointerCommand("edit.delete")).toEqual({
        status: "disabled",
        reason: "Wait for the current action to finish.",
      });
    });
    expect(mocks.applySuggestedActions).not.toHaveBeenCalled();
  });
});
