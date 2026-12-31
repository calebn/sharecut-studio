import { act, renderHook } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeEach, expect, it, vi } from "vitest";
import { setTrackMetaCommand } from "../../api";
import { ModelsContext } from "../../models/useModels";
import { useDawStore } from "../../state/dawStore";
import { minimalProject, sampleTrack } from "../../test/fixtures";
import {
  modelStatus,
  modelsApi,
  registryRows,
} from "../../test/renderWithModels";
import type { TrackView } from "../../types/project";
import { utteranceSeekSec } from "../../utils/transcript";
import { startSoloSpanPreview } from "./soloSpanPreview";
import { usePrepareSources } from "./usePrepareSources";

vi.mock("../../api", async (o) => ({
  ...(await o<typeof import("../../api")>()),
  setTrackMetaCommand: vi.fn(),
}));
vi.mock("./soloSpanPreview", () => ({
  startSoloSpanPreview: vi.fn(() => ({ status: "ok", token: 1 })),
  stopSoloSpanPreview: vi.fn(),
}));
const PATH = "/tmp/p/episode.sharecut";
const api = modelsApi({ status: modelStatus(registryRows()) });
const wrapper = ({ children }: { children: ReactNode }) => (
  <ModelsContext.Provider value={api}>{children}</ModelsContext.Provider>
);
const setup = (tracks: TrackView[]) =>
  renderHook(
    (p: { tracks: TrackView[] }) =>
      usePrepareSources({
        projectPath: PATH,
        tracks: p.tracks,
        isPlaying: false,
        activityJob: null,
        canIngest: true,
        mayManage: true,
      }),
    { wrapper, initialProps: { tracks } },
  );

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(setTrackMetaCommand).mockResolvedValue({});
  useDawStore.setState({ projectPath: PATH, project: null, soloTracks: {} });
});

for (const typed of ["Maya", "Maya ", " Maya"]) {
  it(`typing ${JSON.stringify(typed)}, then Undo, shows the old name`, async () => {
    vi.useFakeTimers();
    try {
      const h = setup([sampleTrack({ id: "maya", speaker: "Guest" })]);
      act(() => h.result.current.actions.onName("maya", typed));
      await act(async () => {
        await vi.advanceTimersByTimeAsync(700);
      });
      const saved = vi.mocked(setTrackMetaCommand).mock.calls[0]![2] as {
        speaker: string;
      };
      expect(saved.speaker).toBe("Maya");
      h.rerender({
        tracks: [sampleTrack({ id: "maya", speaker: saved.speaker })],
      });
      h.rerender({ tracks: [sampleTrack({ id: "maya", speaker: "Guest" })] });
      expect(h.result.current.names.maya ?? "Guest").toBe("Guest");
    } finally {
      vi.useRealTimers();
    }
  });
}
it("keeps the space between two names when a save lands there", async () => {
  vi.useFakeTimers();
  try {
    const h = setup([sampleTrack({ id: "maya", speaker: "" })]);
    act(() => h.result.current.actions.onName("maya", "Mary"));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(700);
    });
    act(() => h.result.current.actions.onName("maya", "Mary "));
    h.rerender({ tracks: [sampleTrack({ id: "maya", speaker: "Mary" })] });
    expect(h.result.current.names.maya).toBe("Mary ");
  } finally {
    vi.useRealTimers();
  }
});
const nameIs = (speaker: string) => ({
  tracks: [sampleTrack({ id: "maya", speaker })],
});
it("bases a typed name on the one shown at the first key, then on its own last save", async () => {
  vi.useFakeTimers();
  const type = async (h: ReturnType<typeof setup>, name: string) => {
    act(() => h.result.current.actions.onName("maya", name));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(700);
    });
  };
  const seen = () => vi.mocked(setTrackMetaCommand).mock.lastCall?.[3]?.speaker;
  try {
    const h = setup(nameIs("Guest").tracks);
    act(() => h.result.current.actions.onName("maya", "M"));
    h.rerender(nameIs("Dr Ana"));
    vi.mocked(setTrackMetaCommand).mockRejectedValueOnce(new Error("renamed"));
    await type(h, "Mary");
    expect(seen()).toBe("Guest");
    await type(h, "Mary S");
    expect(seen()).toBe("Dr Ana");
    await type(h, "Mary Sue");
    expect(seen()).toBe("Mary S");
  } finally {
    vi.useRealTimers();
  }
});
it("shows the old name after Undo, though a space was typed since the save", async () => {
  vi.useFakeTimers();
  try {
    const h = setup(nameIs("Guest").tracks);
    act(() => h.result.current.actions.onName("maya", "Mary"));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(700);
    });
    h.rerender(nameIs("Mary"));
    act(() => h.result.current.actions.onName("maya", "Mary "));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(700);
    });
    h.rerender(nameIs("Guest"));
    expect(h.result.current.names.maya).toBeUndefined();
  } finally {
    vi.useRealTimers();
  }
});
it("keeps what is typed when an older save of its own lands", async () => {
  vi.useFakeTimers();
  try {
    const h = setup(nameIs("Mary").tracks);
    act(() => h.result.current.actions.onName("maya", "Mary S"));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(700);
    });
    act(() => h.result.current.actions.onName("maya", "Mary "));
    h.rerender(nameIs("Mary"));
    h.rerender(nameIs("Mary S"));
    expect(h.result.current.names.maya).toBe("Mary ");
  } finally {
    vi.useRealTimers();
  }
});
it("Hear voice plays a line that is still in the episode", () => {
  const u = (over: object) => ({
    id: "x",
    speaker: "Maya",
    track_id: "maya",
    text: "t",
    words: [],
    ...over,
  });
  const project = minimalProject({ tracks: [sampleTrack({ id: "maya" })] });
  const utterances = [
    u({
      id: "a",
      start: 300,
      end: 304,
      mappable: false,
      timeline_start: null,
      timeline_end: null,
    }),
    u({
      id: "b",
      start: 320,
      end: 330,
      mappable: true,
      timeline_start: 12,
      timeline_end: 22,
    }),
  ];
  useDawStore.setState({
    project: {
      ...project,
      transcript: { ...project.transcript, utterances },
    } as never,
  });
  expect(utteranceSeekSec(utterances[0] as never)).toBeNull();
  const h = setup([sampleTrack({ id: "maya" })]);
  act(() => h.result.current.actions.onHear("maya"));
  expect(vi.mocked(startSoloSpanPreview).mock.calls[0]![0].start).toBe(12);
});
