import { render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  noteWaitingRangeEdit,
  resetWaitingRangeEditsForTests,
} from "../../../commands/waitingRangeEdits";
import { useDawStore } from "../../../state/dawStore";
import {
  scriptUtterance,
  scriptWord,
  seedScript,
} from "../../../test/scriptHostKit";
import { ScriptHost } from "./ScriptHost";

const attention = vi.hoisted(() => ({
  snapshot: {
    pending: 1,
    waitingPosts: 0,
    conflicts: [],
    recoverySelection: null,
    status: "ready",
    loaded: true,
    settling: false,
  },
}));

vi.mock("../../../services/offlineQueue/offlineAttention", () => ({
  useRoomToneWaitIds: () => new Set<string>(),
  refreshOfflineAttention: vi.fn(),
  queuedCommandIdsOf: () => ["c1"],
  attentionNow: () => attention.snapshot,
  useOfflineAttentionSelect: (
    _path: string,
    select: (snapshot: unknown, ids: string[]) => string,
  ) => select(attention.snapshot, ["c1"]),
}));

beforeEach(() => {
  resetWaitingRangeEditsForTests();
  seedScript({
    utterances: [
      scriptUtterance("host", "Maya", [
        scriptWord("a", 0, 10),
        scriptWord("glimpse", 1, 10.5),
        scriptWord("of", 2, 11),
      ]),
    ],
  });
  useDawStore.setState({ projectEpoch: 1 });
});

describe("ScriptHost words waiting to send", () => {
  it("marks the waiting word and no other", () => {
    const { unmount } = render(<ScriptHost />);
    const before = Array.from(
      document.querySelectorAll<HTMLElement>("[data-stop]"),
    ).map((el) => el.dataset.stop);
    unmount();
    noteWaitingRangeEdit("c1", {
      projectPath: "/tmp/ep",
      epoch: 1,
      verb: "cut",
      suggestion: false,
      keys: ["host::1"],
    });
    render(<ScriptHost />);
    const word = screen.getByRole("button", {
      name: "glimpse (cut, waiting to send)",
    });
    expect(word).toHaveAttribute("data-waiting", "cut");
    expect(document.querySelectorAll("[data-waiting]")).toHaveLength(1);
    const after = Array.from(
      document.querySelectorAll<HTMLElement>("[data-stop]"),
    ).map((el) => el.dataset.stop);
    expect(after).toEqual(before);
  });

  it("keeps a waiting word waiting inside a muted track's turn", () => {
    noteWaitingRangeEdit("c1", {
      projectPath: "/tmp/ep",
      epoch: 1,
      verb: "cut",
      suggestion: false,
      keys: ["host::1"],
    });
    useDawStore.setState({ viewerMute: { host: true } });
    render(<ScriptHost />);
    expect(
      screen.getByRole("button", { name: "glimpse (cut, waiting to send)" }),
    ).toHaveAttribute("data-waiting", "cut");
    expect(document.querySelectorAll("[data-track-muted]")).toHaveLength(1);
    useDawStore.setState({ viewerMute: {} });
  });
});
