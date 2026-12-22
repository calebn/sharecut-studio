import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fetchCameraTimelines } from "../api";
import { useDawStore } from "../state/dawStore";
import { minimalProject } from "../test/fixtures";
import { cutTimeline } from "../test/videoMonitorFixtures";
import { useCameraTimelines, useShownFiles } from "./useCameraTimelines";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  fetchCameraTimelines: vi.fn(),
}));

const fetchMock = vi.mocked(fetchCameraTimelines);
const first = { "cam-a": cutTimeline() };
const second = { "cam-a": cutTimeline({ spans: [[0, 5, 0, 9, 1]] }) };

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
    expect(result.current).toEqual({ timelines: null, error: null });
    await waitFor(() => expect(result.current.timelines).toBe(first));

    let answer: (value: typeof second) => void = () => undefined;
    fetchMock.mockReturnValueOnce(
      new Promise((resolve) => {
        answer = resolve;
      }),
    );
    // A drag of the clip gain changes the clips many times.
    for (let tick = 0; tick < 20; tick += 1) editClips();
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
    expect(result.current.timelines).toBe(first);

    await act(async () => answer(second));
    expect(result.current.timelines).toEqual(second);
  });

  it("keeps the same camera objects when an edit moved nothing", async () => {
    const { result } = render();
    await waitFor(() => expect(result.current.timelines).toBe(first));
    const answer = Promise.resolve({ "cam-a": cutTimeline() });
    fetchMock.mockReturnValueOnce(answer);
    editClips();
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
    await act(async () => {
      await answer;
    });
    expect(result.current.timelines).toBe(first);
  });

  it("keeps the last answer when the next one fails", async () => {
    const { result } = render();
    await waitFor(() => expect(result.current.timelines).toBe(first));
    fetchMock.mockRejectedValueOnce(new Error("Host is busy."));
    editClips();
    await waitFor(() => expect(result.current.error).toBe("Host is busy."));
    expect(result.current.timelines).toBe(first);
  });

  it("drops the answer of another episode", async () => {
    const { result, rerender } = render();
    await waitFor(() => expect(result.current.timelines).toBe(first));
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
        error: "The camera timing was unreadable.",
      }),
    );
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
      return useShownFiles(first, () => useDawStore.getState().playheadSec);
    });
    const at = (playheadSec: number) =>
      act(() => useDawStore.setState({ playheadSec }));
    at(5);
    at(12);
    expect(result.current).toEqual({ "cam-a": "fp-cam-a" });
    expect(renders).toBe(1);
    at(21);
    expect(result.current).toEqual({ "cam-a": "fp-cam-a-2" });
    expect(renders).toBe(2);
  });
});
