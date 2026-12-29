import { act, renderHook, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import * as api from "../../api";
import { useGroundedCopy } from "./useGroundedCopy";

const list = (status: string) => ({
  show_notes: [
    {
      id: "n1",
      kind: "bullet",
      at_sec: 4,
      clock: "0:04",
      text: "T",
      source_quote: null,
      status,
      grounding_issues: [],
      grounded: true,
      created_at: "",
      decided_at: null,
      author: "agent",
      removed: false,
    },
  ],
  clip_copy: [],
  link_callouts_detected: [],
  approved_clips: [],
  notes_pinned: false,
  intro_pinned: false,
});
it("a note rejected in another window stops being offered here", async () => {
  const load = vi
    .spyOn(api, "loadGroundedCopy")
    .mockResolvedValue(list("pending") as never);
  // The history head: a decision does not move it.
  const { result } = renderHook(() =>
    useGroundedCopy("/tmp/ep", { refreshKey: "head-1" }),
  );
  await waitFor(() => expect(result.current.load).toBe("ready"));
  load.mockResolvedValue(list("rejected") as never);
  act(() => {
    window.dispatchEvent(new Event("focus"));
  });
  await waitFor(() =>
    expect(result.current.data?.show_notes[0]?.status).toBe("rejected"),
  );
});
