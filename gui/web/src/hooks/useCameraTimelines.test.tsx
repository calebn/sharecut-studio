import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fetchCameraTimelines } from "../api";
import { useDawStore } from "../state/dawStore";
import { minimalProject } from "../test/fixtures";
import { programView } from "../test/programFixtures";
import { cutTimeline, showTimelines } from "../test/videoMonitorFixtures";
import {
  useCameraTimelines,
  useShownFiles,
  useShownPicture,
} from "./useCameraTimelines";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  fetchCameraTimelines: vi.fn(),
}));

const fetchMock = vi.mocked(fetchCameraTimelines);
const first = showTimelines({ "cam-a": cutTimeline() }, [[0, 30, "cam-a", []]]);
const second = showTimelines(
  { "cam-a": cutTimeline({ spans: [[0, 5, 0, 9, 1]] }) },
  [[0, 5, null, []]],
);

const render = (projectPath = "/ep", enabled = true) =>
  renderHook(
    (props: { path: string }) => useCameraTimelines(enabled, props.path, 0),
    { initialProps: { path: projectPath } },
  );

const editClips = () =>
  act(() => {
    const project = useDawStore.getState().project;
    useDawStore.setState({
      project: project && { ...project, clips: { ...project.clips } },
    });
  });

describe("useCameraTimelines", () => {
  beforeEach(() => {
    fetchMock.mockReset().mockResolvedValue(first);
    useDawStore.setState({ project: minimalProject() });
  });
  afterEach(() => useDawStore.setState({ project: null }));

  it("asks again after a clip edit and keeps the last answer until then", async () => {
    const { result } = render();
    expect(result.current).toEqual({
      timelines: null,
      picture: null,
      show: null,
      error: null,
    });
    await waitFor(() => expect(result.current.timelines).toBe(first.cameras));

    let answer: (value: typeof second) => void = () => undefined;
    fetchMock.mockReturnValueOnce(
      new Promise((resolve) => {
        answer = resolve;
      }),
    );
    // A drag of the clip gain changes the clips many times.
    for (let tick = 0; tick < 20; tick += 1) editClips();
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
    expect(result.current.timelines).toBe(first.cameras);

    await act(async () => answer(second));
    expect(result.current).toMatchObject({
      timelines: second.cameras,
      picture: second.picture,
    });
  });

  it("keeps the same camera objects when an edit moved nothing", async () => {
    const { result } = render();
    await waitFor(() => expect(result.current.timelines).toBe(first.cameras));
    const answer = Promise.resolve(showTimelines({ "cam-a": cutTimeline() }));
    fetchMock.mockReturnValueOnce(answer);
    editClips();
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
    await act(async () => {
      await answer;
    });
    expect(result.current.timelines).toBe(first.cameras);
  });

  it("keeps the last answer when the next one fails", async () => {
    const { result } = render();
    await waitFor(() => expect(result.current.timelines).toBe(first.cameras));
    fetchMock.mockRejectedValueOnce(new Error("Host is busy."));
    editClips();
    await waitFor(() => expect(result.current.error).toBe("Host is busy."));
    expect(result.current.timelines).toBe(first.cameras);
  });

  it("drops the answer of another episode", async () => {
    const { result, rerender } = render();
    await waitFor(() => expect(result.current.timelines).toBe(first.cameras));
    fetchMock.mockReturnValueOnce(new Promise(() => undefined));
    rerender({ path: "/other" });
    expect(result.current.timelines).toBeNull();
  });

  it("says why there is no picture when the host cannot answer", async () => {
    fetchMock.mockRejectedValue(new Error("The camera timing was unreadable."));
    const { result } = render();
    await waitFor(() =>
      expect(result.current).toEqual({
        timelines: null,
        picture: null,
        show: null,
        error: "The camera timing was unreadable.",
      }),
    );
  });

  it("reads once for two places that ask after the same edit", async () => {
    const picture = render();
    const timeline = render();
    await waitFor(() =>
      expect(timeline.result.current.timelines).toBe(first.cameras),
    );
    expect(picture.result.current.timelines).toBe(first.cameras);
    expect(fetchMock).toHaveBeenCalledTimes(1);

    // One of them goes away while the next read is under way.
    let signal: AbortSignal | undefined;
    let answer: (value: typeof second) => void = () => undefined;
    fetchMock.mockImplementationOnce((_path, readSignal) => {
      signal = readSignal;
      return new Promise((resolve) => {
        answer = resolve;
      });
    });
    editClips();
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
    picture.unmount();
    expect(signal?.aborted).toBe(false);
    await act(async () => answer(second));
    expect(timeline.result.current.timelines).toEqual(second.cameras);
  });

  it("stops a read that nobody waits for", async () => {
    fetchMock.mockReturnValueOnce(new Promise(() => undefined));
    const { unmount } = render();
    const signal = fetchMock.mock.calls[0]?.[1];
    unmount();
    expect(signal?.aborted).toBe(true);
    render();
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it("asks nothing while it is off", () => {
    render("/ep", false);
    expect(fetchMock).not.toHaveBeenCalled();
  });
});

describe("useShownFiles", () => {
  afterEach(() => useDawStore.setState({ playheadSec: 0 }));

  it("renders again only when a camera moves on to another file", () => {
    let renders = 0;
    const { result } = renderHook(() => {
      renders += 1;
      return useShownFiles(
        first.cameras,
        () => useDawStore.getState().playheadSec,
      );
    });
    const at = (playheadSec: number) =>
      act(() => useDawStore.setState({ playheadSec }));
    at(5);
    at(12);
    expect(result.current).toEqual({
      "cam-a": { now: "fp-cam-a", next: "fp-cam-a-2" },
    });
    expect(renders).toBe(1);
    at(21);
    expect(result.current).toEqual({
      "cam-a": { now: "fp-cam-a-2", next: null },
    });
    expect(renders).toBe(2);
  });
});

describe("useShownPicture", () => {
  afterEach(() => useDawStore.setState({ playheadSec: 0 }));

  it("renders again only at a cut", () => {
    const program = programView();
    const show = showTimelines({}, [
      [0, 10, "camA", []],
      [10, 20, "camB", ["camA"]],
    ]);
    let renders = 0;
    const { result } = renderHook(() => {
      renders += 1;
      return useShownPicture(
        program,
        show,
        () => useDawStore.getState().playheadSec,
      );
    });
    const at = (playheadSec: number) =>
      act(() => useDawStore.setState({ playheadSec }));
    at(5);
    at(9.9);
    expect(result.current?.cameras).toEqual(["camA"]);
    expect(renders).toBe(1);
    at(10);
    at(15);
    expect(result.current?.cameras).toEqual(["camB", "camA"]);
    expect(renders).toBe(2);
  });
});
