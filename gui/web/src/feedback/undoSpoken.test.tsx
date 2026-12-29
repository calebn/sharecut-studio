import { act, render } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { undoHistory } from "../api";
import { documentScope, noteOwnCommandHead } from "../document/authorityState";

vi.mock("../api", async (o) => ({
  ...(await o<object>()),
  undoHistory: vi.fn(async () => "h1"),
  redoHistory: vi.fn(async () => "h3"),
}));
vi.mock("../commands/trackMix", () => ({
  flushPendingMix: vi.fn(async () => {}),
}));

import { clearRegisteredCommands, execute } from "../commands/execute";
import {
  _resetHistoryMovesForTests,
  registerHistoryCommands,
} from "../commands/history";
import {
  documentAuthority,
  resetDocumentAuthority,
} from "../document/authorityState";
import { useDawStore } from "../state/dawStore";
import { minimalProject } from "../test/fixtures";
import { FeedbackToast } from "./FeedbackToast";

const at = (head: string) => {
  const p = minimalProject();
  return {
    ...p,
    history: {
      ...p.history,
      head_id: head,
      can_undo: true,
      can_redo: true,
      entries: ["h0", "h2", "h3"].map((id, index) => ({
        index,
        id,
        label: "",
        current: id === head,
      })),
      groups: [
        { kind: "initial", operation: "initial", id: "h0" },
        {
          kind: "edit",
          operation: "remove_track",
          params: { track_label: "Maya" },
          after_id: "h2",
        },
        {
          kind: "edit",
          operation: "add_track",
          params: { track_label: "Lee" },
          after_id: "h3",
        },
      ],
    },
  } as never;
};
beforeEach(() => {
  clearRegisteredCommands();
  registerHistoryCommands();
  _resetHistoryMovesForTests();
  useDawStore.setState({
    projectPath: "/tmp/ep",
    project: at("h2"),
    feedbackToast: null,
    statusAnnouncement: "",
  });
  resetDocumentAuthority("/tmp/ep");
  documentAuthority.seq = 1;
});
for (const [move, to] of [
  ["undo", "h1"],
  ["redo", "h3"],
] as const)
  it(`${move} is spoken once the last edit's toast is gone`, async () => {
    render(<FeedbackToast />);
    const before = useDawStore.getState().statusAnnouncementSeq;
    await act(async () => {
      expect(await execute(`history.${move}`)).toEqual({ status: "ok" });
      useDawStore.setState({ project: at(to) });
    });
    await act(() => new Promise((r) => setTimeout(r, 50)));
    expect(useDawStore.getState().statusAnnouncementSeq).toBe(before + 1);
    expect(useDawStore.getState().statusAnnouncement).toMatch(
      move === "undo"
        ? /^Undone: Removed track Maya$/
        : /^Redone: Added track Lee$/,
    );
  });

it("undo right after an edit whose view has not arrived names that edit or none", async () => {
  noteOwnCommandHead(documentScope(), {
    head: "h3",
    seq: 2,
    displayedFrom: "h2",
  } as never);
  await act(async () => {
    expect(await execute("history.undo")).toEqual({ status: "ok" });
  });
  expect(vi.mocked(undoHistory).mock.calls.at(-1)?.[1]).toMatchObject({
    expectedHeadId: "h3",
  });
  expect(useDawStore.getState().statusAnnouncement).toBe(
    "Undone: Added track Lee",
  );
});
