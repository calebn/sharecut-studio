import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { hostFetch } from "../api/documentTransport";
import {
  isHostRecordBusy,
  isHostRecordBusyNow,
  useRecordHostStore,
} from "../record";
import { useDawStore } from "../state/dawStore";
import { at, first } from "../test/at";
import { minimalProject, sampleTrack } from "../test/fixtures";
import {
  PROFILE_WARM_IDLE_MS,
  PROFILE_WARM_RETRY_MS,
  useLevelProfileWarm,
} from "./useLevelProfileWarm";

vi.mock("../api/documentTransport", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api/documentTransport")>()),
  hostFetch: vi.fn(),
}));

function useWarm(enabled: boolean, keeperBusy: boolean) {
  const recordingBusy = useRecordHostStore(isHostRecordBusy);
  return useLevelProfileWarm(
    enabled,
    keeperBusy || recordingBusy,
    isHostRecordBusyNow,
  );
}

const fetchWarm = vi.mocked(hostFetch);
const path = "/tmp/ep.sharecut";

function reply(status = "ready") {
  return new Response(JSON.stringify({ status }), { status: 200 });
}

function open(projectPath = path, seal = "one") {
  useDawStore.getState().hydrate(
    projectPath,
    minimalProject({
      tracks: [
        sampleTrack({ range_media_seal: seal }),
        sampleTrack({ id: "music", role: "music" }),
        sampleTrack({ id: "empty", media_path: null }),
      ],
    }),
  );
}

const idle = () => act(() => vi.advanceTimersByTimeAsync(PROFILE_WARM_IDLE_MS));

function requestBody(init?: RequestInit) {
  if (typeof init?.body !== "string")
    throw new Error("expected JSON request body");
  return JSON.parse(init.body);
}

function warmCalls() {
  return fetchWarm.mock.calls.filter(([url]) =>
    String(url).includes("/level-profile/warm"),
  );
}

function units() {
  return warmCalls().map(([url, init]) => {
    const { track_id, sample_rate } = JSON.parse(
      typeof init?.body === "string" ? init.body : "{}",
    );
    return {
      path: new URL(url, "http://localhost").searchParams.get("path"),
      track_id,
      sample_rate,
    };
  });
}

describe("useLevelProfileWarm", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    fetchWarm
      .mockReset()
      .mockImplementation(async (url) =>
        reply(
          String(url).includes("/level-profile/cancel") ? "requested" : "ready",
        ),
      );
    useDawStore.setState({ guestMode: null });
    useRecordHostStore.setState({
      preRoll: null,
      snapshot: null,
      startPending: false,
      endingRoom: false,
    });
    open();
  });
  afterEach(() => vi.useRealTimers());

  it("prepares only the exact dialogue rates with no pending edits", async () => {
    renderHook(() => useWarm(true, false));
    expect(fetchWarm).not.toHaveBeenCalled();
    await idle();
    await idle();
    await idle();
    expect(units()).toEqual([
      { path, track_id: "host", sample_rate: 16000 },
      { path, track_id: "host", sample_rate: 8000 },
    ]);
  });

  it("does not restart a completed unit when mix changes; prepares changed media", async () => {
    renderHook(() => useWarm(true, false));
    await idle();
    await idle();
    act(() => {
      const project = useDawStore.getState().project!;
      useDawStore.setState({
        project: {
          ...project,
          tracks: project.tracks.map((t) => ({ ...t, gain_db: -5 })),
        },
      });
    });
    await idle();
    expect(warmCalls()).toHaveLength(2);
    act(() => open(path, "changed"));
    await idle();
    await idle();
    expect(warmCalls()).toHaveLength(4);
  });

  it("lets one outstanding unit finish and resumes only after playback and recording", async () => {
    let complete!: (response: Response) => void;
    fetchWarm.mockImplementationOnce(
      () =>
        new Promise<Response>((resolve) => {
          complete = resolve;
        }),
    );
    const hook = renderHook(({ keeperBusy }) => useWarm(true, keeperBusy), {
      initialProps: { keeperBusy: false },
    });
    await idle();
    expect(warmCalls()).toHaveLength(1);
    act(() => useDawStore.setState({ isPlaying: true }));
    await act(async () => complete(reply()));
    await idle();
    expect(warmCalls()).toHaveLength(1);
    act(() => useDawStore.setState({ isPlaying: false }));
    act(() => useRecordHostStore.setState({ startPending: true }));
    await idle();
    expect(warmCalls()).toHaveLength(1);
    hook.rerender({ keeperBusy: true });
    act(() => useRecordHostStore.setState({ startPending: false }));
    await idle();
    expect(warmCalls()).toHaveLength(1);
    hook.rerender({ keeperBusy: false });
    await idle();
    expect(units()).toEqual([
      { path, track_id: "host", sample_rate: 16000 },
      { path, track_id: "host", sample_rate: 8000 },
    ]);
  });

  it("does not overlap an outstanding request on a project switch", async () => {
    let complete!: (response: Response) => void;
    fetchWarm.mockImplementationOnce(
      () =>
        new Promise<Response>((resolve) => {
          complete = resolve;
        }),
    );
    renderHook(() => useWarm(true, false));
    await idle();
    act(() => open("/tmp/other.sharecut"));
    await idle();
    expect(warmCalls()).toHaveLength(1);
    await act(async () => complete(reply()));
    await idle();
    expect(units()).toEqual([
      { path, track_id: "host", sample_rate: 16000 },
      { path: "/tmp/other.sharecut", track_id: "host", sample_rate: 16000 },
    ]);
  });

  it("retries a deferred unit without launching the next rate", async () => {
    fetchWarm.mockResolvedValueOnce(reply("deferred"));
    const { result } = renderHook(() => useWarm(true, false));
    await idle();
    await idle();
    expect(warmCalls()).toHaveLength(1);
    expect(result.current?.phase).toBe("activity");
    await act(() => vi.advanceTimersByTimeAsync(PROFILE_WARM_RETRY_MS));
    await idle();
    expect(units().map((unit) => unit.sample_rate)).toEqual([
      16000, 16000, 8000,
    ]);
  });

  it.each([
    [
      "a server error",
      () => fetchWarm.mockResolvedValueOnce(new Response("", { status: 500 })),
    ],
    [
      "a network failure",
      () => fetchWarm.mockRejectedValueOnce(new TypeError("offline")),
    ],
    [
      "an answer it does not know",
      () => fetchWarm.mockResolvedValueOnce(reply("odd")),
    ],
  ] as const)(
    "says it is trying again after %s, then retries the same unit",
    async (_case, fail) => {
      fail();
      const { result } = renderHook(() => useWarm(true, false));
      await idle();
      await idle();
      expect(warmCalls()).toHaveLength(1);
      expect(result.current?.phase).toBe("retrying");
      act(() => useDawStore.setState({ isPlaying: true }));
      expect(result.current?.phase).toBe("activity");
      act(() => useDawStore.setState({ isPlaying: false }));
      expect(result.current?.phase).toBe("retrying");
      await act(() => vi.advanceTimersByTimeAsync(PROFILE_WARM_RETRY_MS));
      await idle();
      expect(units().map((unit) => unit.sample_rate)).toEqual([
        16000, 16000, 8000,
      ]);
    },
  );

  it("says a new check that runs before the failed one starts in a moment, not that it is trying again", async () => {
    fetchWarm.mockRejectedValueOnce(new TypeError("offline"));
    const { result } = renderHook(() => useWarm(true, false));
    await idle();
    await idle();
    expect(result.current?.phase).toBe("retrying");
    act(() =>
      useDawStore.getState().hydrate(
        path,
        minimalProject({
          tracks: [
            sampleTrack({ id: "cohost", range_media_seal: "two" }),
            sampleTrack({ range_media_seal: "one" }),
          ],
        }),
      ),
    );
    expect(result.current?.phase).toBe("waiting");
  });

  it("counts a check whose request keeps failing as one that could not finish", async () => {
    fetchWarm
      .mockResolvedValueOnce(reply("ready"))
      .mockRejectedValueOnce(new TypeError("offline"))
      .mockRejectedValueOnce(new TypeError("offline"))
      .mockRejectedValueOnce(new TypeError("offline"));
    const { result } = renderHook(() => useWarm(true, false));
    await idle();
    await idle();
    await act(() => vi.advanceTimersByTimeAsync(PROFILE_WARM_RETRY_MS));
    expect(result.current?.phase).toBe("retrying");
    await act(() => vi.advanceTimersByTimeAsync(PROFILE_WARM_RETRY_MS));
    expect(result.current).toMatchObject({
      phase: "retry",
      checked: 1,
      unavailable: 1,
    });
  });

  it("pauses after an active check and resumes only at an idle boundary", async () => {
    let complete!: (response: Response) => void;
    fetchWarm.mockImplementationOnce(
      () =>
        new Promise<Response>((resolve) => {
          complete = resolve;
        }),
    );
    const { result } = renderHook(() => useWarm(true, false));
    expect(result.current).toMatchObject({
      phase: "waiting",
      checked: 0,
      total: 2,
    });
    await idle();
    expect(result.current).toMatchObject({ phase: "running", checked: 0 });
    act(() => result.current?.onPause());
    expect(result.current?.phase).toBe("pausing");
    await act(async () => complete(reply()));
    expect(result.current).toMatchObject({ phase: "paused", checked: 1 });
    await idle();
    expect(warmCalls()).toHaveLength(1);
    act(() => useDawStore.setState({ isPlaying: true }));
    act(() => result.current?.onResume());
    expect(result.current?.phase).toBe("activity");
    await idle();
    expect(warmCalls()).toHaveLength(1);
    act(() => useDawStore.setState({ isPlaying: false }));
    await idle();
    expect(warmCalls()).toHaveLength(2);
    expect(result.current).toBeNull();
  });

  it("keeps pause for media changes and resets it for another project", async () => {
    const { result } = renderHook(() => useWarm(true, false));
    act(() => result.current?.onPause());
    act(() => open(path, "changed"));
    await idle();
    expect(result.current).toMatchObject({ phase: "paused", checked: 0 });
    expect(fetchWarm).not.toHaveBeenCalled();
    act(() => open("/tmp/other.sharecut"));
    expect(result.current?.phase).toBe("waiting");
    await idle();
    expect(result.current?.checked).toBe(1);
  });

  it("does not count unavailable or exhausted deferred work as prepared; retries only incomplete work", async () => {
    fetchWarm
      .mockResolvedValueOnce(reply("ready"))
      .mockResolvedValueOnce(reply("unavailable"));
    const { result } = renderHook(() => useWarm(true, false));
    await idle();
    await idle();
    expect(result.current).toMatchObject({
      phase: "retry",
      checked: 1,
      total: 2,
      unavailable: 1,
    });
    fetchWarm
      .mockResolvedValueOnce(reply("deferred"))
      .mockResolvedValueOnce(reply("deferred"))
      .mockResolvedValueOnce(reply("deferred"));
    act(() => result.current?.onRetry());
    await idle();
    await act(() => vi.advanceTimersByTimeAsync(PROFILE_WARM_RETRY_MS));
    await act(() => vi.advanceTimersByTimeAsync(PROFILE_WARM_RETRY_MS));
    expect(result.current).toMatchObject({
      phase: "retry",
      checked: 1,
      unavailable: 1,
    });
    act(() => result.current?.onRetry());
    await idle();
    expect(result.current).toBeNull();
    expect(units().map((unit) => unit.sample_rate)).toEqual([
      16000, 8000, 8000, 8000, 8000, 8000,
    ]);
  });

  it("does not credit an old request when the project changed", async () => {
    let complete!: (response: Response) => void;
    fetchWarm.mockImplementationOnce(
      () =>
        new Promise<Response>((resolve) => {
          complete = resolve;
        }),
    );
    const { result } = renderHook(() => useWarm(true, false));
    await idle();
    act(() => open("/tmp/other.sharecut"));
    act(() => result.current?.onPause());
    await act(async () => complete(reply()));
    expect(result.current).toMatchObject({ phase: "paused", checked: 0 });
    await idle();
    expect(warmCalls()).toHaveLength(1);
  });

  it("does not work for a guest or disabled host", async () => {
    renderHook(() => useWarm(false, false));
    await idle();
    expect(fetchWarm).not.toHaveBeenCalled();
  });

  it("pauses an active cancelled check without credit and resumes the same rate", async () => {
    let complete!: (response: Response) => void;
    fetchWarm.mockImplementationOnce(
      () =>
        new Promise<Response>((resolve) => {
          complete = resolve;
        }),
    );
    const { result } = renderHook(() => useWarm(true, false));
    await idle();
    const body = requestBody(first(warmCalls())[1]);
    act(() => result.current?.onPause());
    await act(async () => {});
    const cancellation = fetchWarm.mock.calls.find(([url]) =>
      String(url).includes("/level-profile/cancel"),
    );
    expect(cancellation).toBeDefined();
    expect(requestBody(cancellation?.[1])).toEqual({
      operation_id: body.operation_id,
    });
    await act(async () => complete(reply("cancelled")));
    expect(result.current).toMatchObject({
      phase: "paused",
      checked: 0,
      unavailable: 0,
    });
    await idle();
    expect(warmCalls()).toHaveLength(1);
    act(() => result.current?.onResume());
    await idle();
    expect(units().map((unit) => unit.sample_rate)).toEqual([16000, 16000]);
    expect(result.current).toMatchObject({ checked: 1 });
  });

  it("retries an early cancellation against the same operation until acknowledged", async () => {
    let complete!: (response: Response) => void;
    fetchWarm
      .mockImplementationOnce(
        () =>
          new Promise<Response>((resolve) => {
            complete = resolve;
          }),
      )
      .mockResolvedValueOnce(reply("inactive"));
    const { result } = renderHook(() => useWarm(true, false));
    await idle();
    const id = requestBody(first(warmCalls())[1]).operation_id;
    act(() => result.current?.onPause());
    await act(() => vi.advanceTimersByTimeAsync(100));
    const cancellations = fetchWarm.mock.calls.filter(([url]) =>
      String(url).includes("/level-profile/cancel"),
    );
    expect(cancellations).toHaveLength(2);
    for (const [, init] of cancellations) {
      expect(requestBody(init)).toEqual({ operation_id: id });
    }
    await act(async () => complete(reply("cancelled")));
    act(() => result.current?.onResume());
    await idle();
    expect(requestBody(at(warmCalls(), 1)[1]).operation_id).not.toBe(id);
  });
});
