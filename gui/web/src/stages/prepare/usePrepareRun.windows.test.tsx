import { act, renderHook, waitFor } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import {
  loadPipelineConfig,
  putPipelineConfig,
  startPipelineRun,
} from "../../api";
import { usePipelineWorkingSet } from "../../hooks/usePipelineWorkingSet";
import { useDawStore } from "../../state/dawStore";
import { pipelineJobSnapshot } from "../../test/fixtures";
import { pipelineConfig } from "../../test/pipelineConfigFixture";
import { useCleanup } from "./useCleanup";
import { usePrepareRun } from "./usePrepareRun";

vi.mock("../../api", async (original) => ({
  ...(await original<typeof import("../../api")>()),
  loadPipelineConfig: vi.fn(),
  putPipelineConfig: vi.fn(),
  startPipelineRun: vi.fn(),
}));
const PATH = "/tmp/p/episode.sharecut";
let server = pipelineConfig({ config: { master: { integrated_lufs: -16 } } });

beforeEach(() => {
  server = pipelineConfig({ config: { master: { integrated_lufs: -16 } } });
  useDawStore.setState({
    projectPath: PATH,
    pipelineJob: null,
    activityJob: null,
  });
  vi.mocked(loadPipelineConfig).mockImplementation(async () =>
    structuredClone(server),
  );
  vi.mocked(putPipelineConfig).mockImplementation(async (_p, body) => {
    server = { ...server, ...(body as object) } as typeof server;
    return structuredClone(server);
  });
  // As routes/pipeline.py does with use_working_set: the run persists what it was sent.
  vi.mocked(startPipelineRun).mockImplementation(async (_p, o) => {
    if (o?.useWorkingSet && o.config)
      server = { ...server, config: o.config } as typeof server;
    return pipelineJobSnapshot({ id: "j1" });
  });
});

const openWindow = () =>
  renderHook(() => {
    const workingSet = usePipelineWorkingSet(PATH, true);
    const cleanup = useCleanup(workingSet);
    const run = usePrepareRun({
      projectPath: PATH,
      workingSet,
      transcribed: 1,
      untranscribed: 0,
      mediaKey: "k",
      ingestBusy: false,
      canRun: true,
      nameOf: (id) => id,
    });
    return { workingSet, cleanup, run };
  });

it("a run from a second window keeps the loudness saved in the first", async () => {
  const a = openWindow();
  const b = openWindow();
  await waitFor(() => expect(b.result.current.workingSet.cfg).not.toBeNull());
  await waitFor(() => expect(a.result.current.workingSet.cfg).not.toBeNull());
  await act(async () => {
    await a.result.current.workingSet.update((c) => ({
      config: { ...c.config, master: { integrated_lufs: -14 } },
    }));
  });
  expect(server.config.master).toEqual({ integrated_lufs: -14 });
  await act(async () => b.result.current.run.run("run"));
  expect(startPipelineRun).toHaveBeenCalledTimes(1);
  expect(server.config.master).toEqual({ integrated_lufs: -14 });
});

it("a run started while a change is being saved uses that change", async () => {
  const a = openWindow();
  await waitFor(() => expect(a.result.current.workingSet.cfg).not.toBeNull());
  vi.mocked(putPipelineConfig).mockReturnValue(new Promise(() => {}));
  await act(async () => {
    void a.result.current.workingSet.update((c) => ({
      config: { ...c.config, master: { integrated_lufs: -14 } },
    }));
  });
  await act(async () => a.result.current.run.run("run"));
  expect(server.config.master).toEqual({ integrated_lufs: -14 });
});

it("a run started while the second of two changes is being saved uses both", async () => {
  const a = openWindow();
  await waitFor(() => expect(a.result.current.workingSet.cfg).not.toBeNull());
  const { update } = a.result.current.workingSet;
  await act(async () => {
    const first = update((c) => ({
      config: { ...c.config, master: { integrated_lufs: -14 } },
    }));
    void update((c) => ({ config: { ...c.config, audio: { hpf: true } } }));
    await first;
    vi.mocked(putPipelineConfig).mockReturnValue(new Promise(() => {}));
  });
  await act(async () => a.result.current.run.run("run"));
  expect(server.config).toMatchObject({
    master: { integrated_lufs: -14 },
    audio: { hpf: true },
  });
});

it("starts with the settings on screen when they can't be read again", async () => {
  const a = openWindow();
  await waitFor(() => expect(a.result.current.workingSet.cfg).not.toBeNull());
  vi.mocked(loadPipelineConfig).mockRejectedValue(new Error("offline"));
  await act(async () => a.result.current.run.run("run"));
  expect(startPipelineRun).toHaveBeenCalledTimes(1);
  expect(a.result.current.run.startError).toBeNull();
});
