import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { hostFetch } from "../api/documentTransport";
import {
  isHostRecordBusy,
  isHostRecordBusyNow,
  useRecordHostStore,
} from "../record";
import { useDawStore } from "../state/dawStore";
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
  useLevelProfileWarm(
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

function units() {
  return fetchWarm.mock.calls.map(([url, init]) => ({
    path: new URL(url, "http://localhost").searchParams.get("path"),
    ...JSON.parse(typeof init?.body === "string" ? init.body : "{}"),
  }));
}

describe("useLevelProfileWarm", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    fetchWarm.mockReset().mockImplementation(async () => reply());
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
    expect(fetchWarm).toHaveBeenCalledTimes(2);
    act(() => open(path, "changed"));
    await idle();
    await idle();
    expect(fetchWarm).toHaveBeenCalledTimes(4);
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
    expect(fetchWarm).toHaveBeenCalledTimes(1);
    act(() => useDawStore.setState({ isPlaying: true }));
    await act(async () => complete(reply()));
    await idle();
    expect(fetchWarm).toHaveBeenCalledTimes(1);
    act(() => useDawStore.setState({ isPlaying: false }));
    act(() => useRecordHostStore.setState({ startPending: true }));
    await idle();
    expect(fetchWarm).toHaveBeenCalledTimes(1);
    hook.rerender({ keeperBusy: true });
    act(() => useRecordHostStore.setState({ startPending: false }));
    await idle();
    expect(fetchWarm).toHaveBeenCalledTimes(1);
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
    expect(fetchWarm).toHaveBeenCalledTimes(1);
    await act(async () => complete(reply()));
    await idle();
    expect(units()).toEqual([
      { path, track_id: "host", sample_rate: 16000 },
      { path: "/tmp/other.sharecut", track_id: "host", sample_rate: 16000 },
    ]);
  });

  it("retries a deferred unit without launching the next rate", async () => {
    fetchWarm.mockResolvedValueOnce(reply("deferred"));
    renderHook(() => useWarm(true, false));
    await idle();
    await idle();
    expect(fetchWarm).toHaveBeenCalledTimes(1);
    await act(() => vi.advanceTimersByTimeAsync(PROFILE_WARM_RETRY_MS));
    await idle();
    expect(units().map((unit) => unit.sample_rate)).toEqual([
      16000, 16000, 8000,
    ]);
  });

  it("does not work for a guest or disabled host", async () => {
    renderHook(() => useWarm(false, false));
    await idle();
    expect(fetchWarm).not.toHaveBeenCalled();
  });
});
