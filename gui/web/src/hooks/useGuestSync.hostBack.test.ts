import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { requestGuestDrainLazy } from "../services/offlineQueue/requestDrainLazy";
import { useDawStore } from "../state/dawStore";
import { noteGuestSignIn } from "../state/editHold";
import {
  noteReviewAnswer,
  noteReviewTransportFailure,
} from "../state/hostReach";
import { useLiveReviewSync } from "../state/liveReviewSync";
import { FakeWebSocket } from "../test/fakeWebSocket";
import { minimalProject } from "../test/fixtures";
import { rememberSharingPaused } from "../utils/pausedShares";
import { useGuestSync } from "./useGuestSync";

const store = vi.hoisted(() => ({ queue: vi.fn(), outbox: vi.fn() }));

vi.mock("../api", () => ({ loadProjectMeta: vi.fn(async () => ({})) }));
vi.mock("../api/project", () => ({ loadDocumentState: vi.fn() }));
vi.mock("../services/offlineQueue/offlineStore", () => ({
  mergeOfflineSnapshot: vi.fn(async () => undefined),
  loadCommandQueue: store.queue,
}));
vi.mock("../state/outboxStore", () => ({
  loadOutbox: store.outbox,
  setOutboxDrainRequester: vi.fn(),
}));
vi.mock("../services/offlineQueue/requestDrainLazy", () => ({
  requestGuestDrainLazy: vi.fn(),
  requestHostDrainLazy: vi.fn(),
}));

beforeEach(() => {
  vi.useFakeTimers();
  FakeWebSocket.reset();
  store.queue.mockReset();
  store.outbox.mockReset().mockResolvedValue([]);
  useDawStore.getState().hydrate("share:tok9", minimalProject());
  vi.stubGlobal("WebSocket", FakeWebSocket as unknown as typeof WebSocket);
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

async function hostLeavesAndReturns() {
  renderHook(() => useGuestSync("share:tok9", vi.fn(), vi.fn(), true));
  await act(async () => {
    await vi.advanceTimersByTimeAsync(0);
  });
  vi.mocked(requestGuestDrainLazy).mockClear();
  await act(async () => {
    noteReviewTransportFailure("tok9");
    noteReviewTransportFailure("tok9");
    noteReviewAnswer("tok9");
    await vi.advanceTimersByTimeAsync(0);
  });
}

it("sends what waited when the host answers again", async () => {
  store.queue.mockResolvedValue([{ command_id: "c1" }]);
  await hostLeavesAndReturns();
  expect(vi.mocked(requestGuestDrainLazy).mock.calls).toEqual([["tok9"]]);
});

it("starts no drain, so no Saving, when nothing waited", async () => {
  store.queue.mockResolvedValue([]);
  await hostLeavesAndReturns();
  expect(requestGuestDrainLazy).not.toHaveBeenCalled();
});

it("drains when the queue cannot be read, as the sanity timer would", async () => {
  store.queue.mockRejectedValue(new Error("idb"));
  await hostLeavesAndReturns();
  expect(vi.mocked(requestGuestDrainLazy).mock.calls).toEqual([["tok9"]]);
});

it("sends a kept comment when the host answers again, with no edit waiting", async () => {
  store.queue.mockResolvedValue([]);
  store.outbox.mockResolvedValue([{ id: "k1" }]);
  await hostLeavesAndReturns();
  expect(vi.mocked(requestGuestDrainLazy).mock.calls).toEqual([["tok9"]]);
});

it("tracks live WS offline/online status, keeps project intact on drop, and ignores code 3000 resync closes", async () => {
  store.queue.mockResolvedValue([]);
  const { result: sync } = renderHook(() => useLiveReviewSync("tok9"));
  renderHook(() => useGuestSync("share:tok9", vi.fn(), vi.fn(), true));
  await act(async () => {
    await vi.advanceTimersByTimeAsync(0);
  });
  expect(sync.current.wsConnected).toBe(true);
  const projectBefore = useDawStore.getState().project;

  // Intentional resync close (3000) does not flash offline; openPlaneSocket reconnects.
  const firstSock = FakeWebSocket.instances[0]!;
  await act(async () => {
    firstSock.onclose?.({ code: 3000 } as CloseEvent);
    await vi.advanceTimersByTimeAsync(2000);
  });
  expect(sync.current.wsConnected).toBe(true);

  // Unexpected network close (1006) on the active socket marks offline while keeping loaded project intact.
  const activeSock = FakeWebSocket.instances.at(-1)!;
  act(() => {
    noteReviewTransportFailure("tok9");
    noteReviewTransportFailure("tok9");
    activeSock.onclose?.({ code: 1006 } as CloseEvent);
  });
  expect(sync.current.wsConnected).toBe(false);
  expect(useDawStore.getState().project).toBe(projectBefore);

  // Reconnect restores wsConnected and clears hostReach away state.
  await act(async () => {
    await vi.advanceTimersByTimeAsync(5000);
  });
  expect(sync.current.wsConnected).toBe(true);
});

it("sends what waited when the host resumes a paused link, and when a sign-in is back", async () => {
  store.queue.mockResolvedValue([{ command_id: "c1" }]);
  renderHook(() => useGuestSync("share:tok9", vi.fn(), vi.fn(), true));
  for (const hold of [rememberSharingPaused, noteGuestSignIn]) {
    act(() => hold("tok9", true));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    vi.mocked(requestGuestDrainLazy).mockClear();
    await act(async () => {
      hold("tok9", false);
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(vi.mocked(requestGuestDrainLazy).mock.calls).toEqual([["tok9"]]);
  }
});
