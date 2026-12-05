import { act, renderHook } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { KitSaveRequest, KitSaveResult } from "../api";
import * as api from "../api/kits";
import { deferred } from "../test/deferred";
import { ApiError } from "../utils/apiError";
import { type KitSender, useKitSave } from "./useKitSave";

vi.mock("../api/kits", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api/kits")>()),
  saveKit: vi.fn(),
}));

const apiSaveKit = vi.mocked(api.saveKit);

const REQUEST: KitSaveRequest = {
  name: "Weekly",
  entries: [{ segment_id: "intro-9f3a", at: "start" }],
};

const RESULT: KitSaveResult = {
  status: "added",
  id: "weekly-1",
  version: 1,
};

beforeEach(() => {
  apiSaveKit.mockReset();
});

describe("useKitSave", () => {
  it("ignores a second save while one is in flight and resets saving on completion", async () => {
    const pending = deferred<KitSaveResult>();
    const send = vi.fn<KitSender>(() => pending.promise);
    const { result } = renderHook(() => useKitSave(send));

    expect(result.current.saving).toBe(false);
    expect(result.current.failure).toBeNull();
    expect(result.current.refusal).toBeNull();

    let firstPromise!: Promise<KitSaveResult | null>;
    act(() => {
      firstPromise = result.current.save(REQUEST);
    });
    expect(result.current.saving).toBe(true);

    let secondReply: KitSaveResult | null = RESULT;
    await act(async () => {
      secondReply = await result.current.save({
        ...REQUEST,
        name: "Other",
      });
    });
    expect(secondReply).toBeNull();
    expect(send).toHaveBeenCalledTimes(1);

    let firstReply: KitSaveResult | null = null;
    await act(async () => {
      pending.resolve(RESULT);
      firstReply = await firstPromise;
    });
    expect(firstReply).toEqual(RESULT);
    expect(result.current.saving).toBe(false);
    expect(result.current.failure).toBeNull();
    expect(result.current.refusal).toBeNull();
  });

  it("sets failure and refusal on error, resets saving, and clears them with clearFailure or the next save", async () => {
    const send = vi
      .fn<KitSender>()
      .mockRejectedValueOnce(new ApiError("bad name", "kit_name_invalid", 422))
      .mockResolvedValueOnce(RESULT);
    const { result } = renderHook(() => useKitSave(send));

    let failedReply: KitSaveResult | null = RESULT;
    await act(async () => {
      failedReply = await result.current.save(REQUEST);
    });
    expect(failedReply).toBeNull();
    expect(result.current.saving).toBe(false);
    expect(result.current.failure).toBe(
      "A kit name needs at least one letter, digit or symbol.",
    );
    expect(result.current.refusal).toBe("kit_name_invalid");

    act(() => {
      result.current.clearFailure();
    });
    expect(result.current.failure).toBeNull();
    expect(result.current.refusal).toBeNull();

    // Starting another save clears an earlier failure before awaiting the response.
    const sendRetry = vi
      .fn<KitSender>()
      .mockRejectedValueOnce(new ApiError("busy", "kit_busy", 409));
    const pending = deferred<KitSaveResult>();
    sendRetry.mockReturnValueOnce(pending.promise);
    const retryHook = renderHook(() => useKitSave(sendRetry));
    await act(async () => {
      await retryHook.result.current.save(REQUEST);
    });
    expect(retryHook.result.current.refusal).toBe("kit_busy");
    act(() => {
      void retryHook.result.current.save(REQUEST);
    });
    expect(retryHook.result.current.failure).toBeNull();
    expect(retryHook.result.current.refusal).toBeNull();
    await act(async () => {
      pending.resolve(RESULT);
    });
    expect(retryHook.result.current.saving).toBe(false);
  });

  it("suppresses state updates when unmounted while saving resolves or rejects", async () => {
    const errorSpy = vi.spyOn(console, "error").mockImplementation(() => {});

    const resolvePending = deferred<KitSaveResult>();
    const sendResolve = vi.fn<KitSender>(() => resolvePending.promise);
    const first = renderHook(() => useKitSave(sendResolve));
    let resolvedPromise!: Promise<KitSaveResult | null>;
    act(() => {
      resolvedPromise = first.result.current.save(REQUEST);
    });
    first.unmount();
    await act(async () => {
      resolvePending.resolve(RESULT);
      expect(await resolvedPromise).toEqual(RESULT);
    });
    expect(first.result.current.saving).toBe(true);

    const rejectPending = deferred<KitSaveResult>();
    const sendReject = vi.fn<KitSender>(() => rejectPending.promise);
    const second = renderHook(() => useKitSave(sendReject));
    let rejectedPromise!: Promise<KitSaveResult | null>;
    act(() => {
      rejectedPromise = second.result.current.save(REQUEST);
    });
    second.unmount();
    await act(async () => {
      rejectPending.reject(new ApiError("bad", "kit_busy", 409));
      expect(await rejectedPromise).toBeNull();
    });
    expect(second.result.current.saving).toBe(true);
    expect(second.result.current.failure).toBeNull();
    expect(second.result.current.refusal).toBeNull();
    expect(errorSpy).not.toHaveBeenCalled();

    errorSpy.mockRestore();
  });

  it("defaults to api saveKit when no sender is given", async () => {
    apiSaveKit.mockResolvedValueOnce(RESULT);
    const { result } = renderHook(() => useKitSave());
    await act(async () => {
      expect(await result.current.save(REQUEST)).toEqual(RESULT);
    });
    expect(apiSaveKit).toHaveBeenCalledWith(REQUEST);
  });
});
