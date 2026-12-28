import { act, renderHook } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { refuseRemovedAudio } from "../../api/refuseRemovedAudio";
import { useDawStore } from "../../state/dawStore";
import { useRecoveryRowActions } from "./useRecoveryRowActions";

vi.mock("../../api/refuseRemovedAudio", () => ({
  refuseRemovedAudio: vi.fn(),
}));

function actions() {
  const refresh = vi.fn();
  const setBusyKey = vi.fn();
  const { result } = renderHook(() =>
    useRecoveryRowActions({
      projectPath: "/p",
      busyKey: null,
      setBusyKey,
      setManualCopies: vi.fn(),
      refresh,
    }),
  );
  const stop = () =>
    act(() => result.current.stopAddingAudio("s1", "p_dara", "Dara"));
  return { stop, refresh, setBusyKey };
}

describe("stopping a removed guest's audio", () => {
  const announced = vi.fn();
  beforeEach(() => {
    announced.mockReset();
    vi.mocked(refuseRemovedAudio).mockReset();
    useDawStore.setState({ announceStatus: announced });
  });

  it("asks the server, rereads the list and announces it", async () => {
    const { stop, refresh, setBusyKey } = actions();
    await stop();
    expect(refuseRemovedAudio).toHaveBeenCalledWith("/p", "s1", "p_dara");
    expect(refresh).toHaveBeenCalledOnce();
    expect(announced).toHaveBeenCalledWith(
      "ShareCut won't accept any more audio from Dara in this recording session.",
      { toast: false },
    );
    expect(setBusyKey.mock.calls).toEqual([["s1:p_dara"], [null]]);
  });

  it("says it failed and claims nothing", async () => {
    vi.mocked(refuseRemovedAudio).mockRejectedValue(new Error("busy"));
    const { stop, refresh } = actions();
    await stop();
    expect(refresh).not.toHaveBeenCalled();
    expect(announced.mock.calls).toEqual([
      [
        "Couldn't confirm that recordings from Dara were stopped. Try again.",
        { tone: "error" },
      ],
    ]);
  });
});
