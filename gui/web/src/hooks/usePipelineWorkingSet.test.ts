import { act, renderHook, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { loadPipelineConfig, putPipelineConfig } from "../api";
import { pipelineConfig } from "../test/pipelineConfigFixture";
import type { PipelineConfigResponse } from "../types/pipeline";
import { usePipelineWorkingSet } from "./usePipelineWorkingSet";

vi.mock("../api", () => ({
  loadPipelineConfig: vi.fn(),
  putPipelineConfig: vi.fn(),
}));

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (error: Error) => void;
  const promise = new Promise<T>((yes, no) => {
    resolve = yes;
    reject = no;
  });
  return { promise, resolve, reject };
}

beforeEach(() => {
  vi.mocked(loadPipelineConfig).mockReset();
  vi.mocked(putPipelineConfig).mockReset();
});

describe("pipeline working-set request ownership", () => {
  it("loads only while enabled and ignores the first same-path visit after reenable", async () => {
    const old = deferred<PipelineConfigResponse>();
    const fresh = deferred<PipelineConfigResponse>();
    vi.mocked(loadPipelineConfig)
      .mockReturnValueOnce(old.promise)
      .mockReturnValueOnce(fresh.promise);
    const hook = renderHook(
      ({ enabled }) => usePipelineWorkingSet("/a", enabled),
      { initialProps: { enabled: false } },
    );
    expect(loadPipelineConfig).not.toHaveBeenCalled();
    hook.rerender({ enabled: true });
    hook.rerender({ enabled: false });
    hook.rerender({ enabled: true });
    await act(async () => old.resolve(pipelineConfig({ unattended: true })));
    expect(hook.result.current.cfg).toBeNull();
    const expected = pipelineConfig();
    await act(async () => fresh.resolve(expected));
    expect(hook.result.current.cfg).toBe(expected);
  });

  it("ignores the discarded StrictMode read while the replay load is pending", async () => {
    const discarded = deferred<PipelineConfigResponse>();
    const replay = deferred<PipelineConfigResponse>();
    vi.mocked(loadPipelineConfig)
      .mockReturnValueOnce(discarded.promise)
      .mockReturnValueOnce(replay.promise);
    const hook = renderHook(() => usePipelineWorkingSet("/a", true), {
      reactStrictMode: true,
    });
    expect(loadPipelineConfig).toHaveBeenCalledTimes(2);

    await act(async () => discarded.reject(new Error("Discarded load")));
    expect(hook.result.current.cfg).toBeNull();
    expect(hook.result.current.loadError).toBeNull();

    const fresh = pipelineConfig({ enabled_steps: ["current"] });
    await act(async () => replay.resolve(fresh));
    expect(hook.result.current.cfg).toBe(fresh);
  });

  it("retires the in-flight read and disables saved callbacks on unmount", async () => {
    const initial = pipelineConfig();
    const pendingRead = deferred<PipelineConfigResponse>();
    vi.mocked(loadPipelineConfig)
      .mockResolvedValueOnce(initial)
      .mockReturnValueOnce(pendingRead.promise)
      .mockResolvedValue(initial);
    const hook = renderHook(() => usePipelineWorkingSet("/a", true));
    await waitFor(() => expect(hook.result.current.cfg).toBe(initial));
    const { fetchFresh, reload, update } = hook.result.current;
    let reading!: ReturnType<typeof fetchFresh>;
    act(() => {
      reading = fetchFresh();
    });
    expect(loadPipelineConfig).toHaveBeenCalledTimes(2);

    hook.unmount();
    pendingRead.resolve(pipelineConfig({ unattended: true }));
    await expect(reading).resolves.toBeNull();

    reload();
    await expect(fetchFresh()).resolves.toBeNull();
    const recipe = vi.fn(() => ({ unattended: true }));
    await expect(update(recipe)).resolves.toBe(false);
    expect(loadPipelineConfig).toHaveBeenCalledTimes(2);
    expect(putPipelineConfig).not.toHaveBeenCalled();
    expect(recipe).not.toHaveBeenCalled();
  });

  it("serializes same-event recipes and reads fresh settings before every save", async () => {
    const firstSave = deferred<PipelineConfigResponse>();
    const initial = pipelineConfig();
    const fresh1 = pipelineConfig({ enabled_steps: ["external-one"] });
    const saved1 = pipelineConfig({ ...fresh1, unattended: true });
    const fresh2 = pipelineConfig({
      ...saved1,
      enabled_steps: ["external-two"],
    });
    const saved2 = pipelineConfig({
      ...fresh2,
      enabled_steps: [...fresh2.enabled_steps, "mine"],
    });
    vi.mocked(loadPipelineConfig)
      .mockResolvedValueOnce(initial)
      .mockResolvedValueOnce(fresh1)
      .mockResolvedValueOnce(fresh2);
    vi.mocked(putPipelineConfig)
      .mockReturnValueOnce(firstSave.promise)
      .mockResolvedValueOnce(saved2);
    const hook = renderHook(() => usePipelineWorkingSet("/a", true));
    await waitFor(() => expect(hook.result.current.cfg).toBe(initial));
    let one!: Promise<boolean>;
    let two!: Promise<boolean>;
    act(() => {
      one = hook.result.current.update(() => ({ unattended: true }));
      two = hook.result.current.update((current) => ({
        enabled_steps: [...current.enabled_steps, "mine"],
      }));
    });
    await waitFor(() => expect(putPipelineConfig).toHaveBeenCalledTimes(1));
    expect(loadPipelineConfig).toHaveBeenCalledTimes(2);
    expect(hook.result.current.saving).toBe(true);
    await act(async () => {
      firstSave.resolve(saved1);
      await Promise.all([one, two]);
    });
    expect(putPipelineConfig).toHaveBeenNthCalledWith(1, "/a", {
      unattended: true,
    });
    expect(putPipelineConfig).toHaveBeenNthCalledWith(2, "/a", {
      enabled_steps: ["external-two", "mine"],
    });
    expect(hook.result.current.cfg).toBe(saved2);
    expect(hook.result.current.saving).toBe(false);
  });

  it("saves a change made before the first load and keeps later saves working", async () => {
    const firstLoad = deferred<PipelineConfigResponse>();
    const stale = pipelineConfig();
    const fresh = pipelineConfig({ enabled_steps: ["saved-elsewhere"] });
    const saved1 = pipelineConfig({ ...fresh, unattended: true });
    const saved2 = pipelineConfig({ ...saved1, enabled_steps: [] });
    vi.mocked(loadPipelineConfig)
      .mockReturnValueOnce(firstLoad.promise)
      .mockResolvedValueOnce(fresh)
      .mockResolvedValueOnce(saved1);
    vi.mocked(putPipelineConfig)
      .mockResolvedValueOnce(saved1)
      .mockResolvedValueOnce(saved2);
    const hook = renderHook(() => usePipelineWorkingSet("/a", true));
    let early!: Promise<boolean>;
    act(() => {
      early = hook.result.current.update(() => ({ unattended: true }));
    });
    await act(async () => {
      firstLoad.resolve(stale);
      await expect(early).resolves.toBe(true);
    });
    expect(putPipelineConfig).toHaveBeenNthCalledWith(1, "/a", {
      unattended: true,
    });
    expect(hook.result.current.cfg).toBe(saved1);
    await act(async () => {
      await expect(
        hook.result.current.update(() => ({ enabled_steps: [] })),
      ).resolves.toBe(true);
    });
    expect(hook.result.current.cfg).toBe(saved2);
    expect(hook.result.current.saving).toBe(false);
  });

  it("loads the settings again after a save made before the first load fails", async () => {
    const firstLoad = deferred<PipelineConfigResponse>();
    const later = pipelineConfig({ unattended: true });
    vi.mocked(loadPipelineConfig)
      .mockReturnValueOnce(firstLoad.promise)
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValueOnce(later);
    const hook = renderHook(() => usePipelineWorkingSet("/a", true));
    let early!: Promise<boolean>;
    act(() => {
      early = hook.result.current.update(() => ({ unattended: true }));
    });
    await act(async () => {
      await expect(early).rejects.toThrow("offline");
    });
    expect(hook.result.current.saveError).toBe("offline");
    await waitFor(() => expect(hook.result.current.cfg).toBe(later));
    expect(putPipelineConfig).not.toHaveBeenCalled();
  });

  it("reports a failed fresh read made before the first load as the load error", async () => {
    const firstLoad = deferred<PipelineConfigResponse>();
    const later = pipelineConfig({ unattended: true });
    vi.mocked(loadPipelineConfig)
      .mockReturnValueOnce(firstLoad.promise)
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValueOnce(later);
    const hook = renderHook(() => usePipelineWorkingSet("/a", true));
    await act(async () => {
      await expect(hook.result.current.fetchFresh()).rejects.toThrow("offline");
      firstLoad.resolve(pipelineConfig());
    });
    expect(hook.result.current.cfg).toBeNull();
    expect(hook.result.current.loadError).toBe("offline");
    act(() => hook.result.current.reload());
    await waitFor(() => expect(hook.result.current.cfg).toBe(later));
    expect(hook.result.current.loadError).toBeNull();
  });

  it("reload immediately retires queued commands before React rerenders", async () => {
    vi.mocked(loadPipelineConfig)
      .mockResolvedValueOnce(pipelineConfig())
      .mockReturnValueOnce(new Promise(() => {}));
    const hook = renderHook(() => usePipelineWorkingSet("/a", true));
    await waitFor(() => expect(hook.result.current.cfg).not.toBeNull());
    let pending!: Promise<boolean>;
    act(() => {
      pending = hook.result.current.update(() => ({ unattended: true }));
      hook.result.current.reload();
    });
    await act(async () => expect(await pending).toBe(false));
    expect(putPipelineConfig).not.toHaveBeenCalled();
    expect(hook.result.current.cfg).toBeNull();
    expect(hook.result.current.saving).toBe(false);
  });

  it("keeps a newer read authoritative when an older save finishes", async () => {
    const save = deferred<PipelineConfigResponse>();
    const initial = pipelineConfig();
    const newer = pipelineConfig({ enabled_steps: ["newer"] });
    const last = pipelineConfig({ enabled_steps: ["newer", "last"] });
    vi.mocked(loadPipelineConfig)
      .mockResolvedValueOnce(initial)
      .mockResolvedValueOnce(initial)
      .mockResolvedValueOnce(newer)
      .mockResolvedValueOnce(newer);
    vi.mocked(putPipelineConfig)
      .mockReturnValueOnce(save.promise)
      .mockResolvedValueOnce(last);
    const hook = renderHook(() => usePipelineWorkingSet("/a", true));
    await waitFor(() => expect(hook.result.current.cfg).toBe(initial));
    let pending!: Promise<boolean>;
    act(() => {
      pending = hook.result.current.update(() => ({ unattended: true }));
    });
    await waitFor(() => expect(putPipelineConfig).toHaveBeenCalledTimes(1));
    await act(async () => {
      expect(await hook.result.current.fetchFresh()).toBe(newer);
    });
    await act(async () => {
      save.resolve(pipelineConfig({ unattended: true }));
      expect(await pending).toBe(false);
    });
    expect(hook.result.current.cfg).toBe(newer);
    await act(async () => {
      await hook.result.current.update((current) => ({
        enabled_steps: [...current.enabled_steps, "last"],
      }));
    });
    expect(putPipelineConfig).toHaveBeenLastCalledWith("/a", {
      enabled_steps: ["newer", "last"],
    });
    expect(hook.result.current.cfg).toBe(last);
  });

  it("does not publish a retired save error or finally into a new project", async () => {
    const oldSave = deferred<PipelineConfigResponse>();
    const next = pipelineConfig({ enabled_steps: ["next"] });
    vi.mocked(loadPipelineConfig)
      .mockResolvedValueOnce(pipelineConfig())
      .mockResolvedValueOnce(pipelineConfig())
      .mockResolvedValueOnce(next);
    vi.mocked(putPipelineConfig).mockReturnValueOnce(oldSave.promise);
    const hook = renderHook(({ path }) => usePipelineWorkingSet(path, true), {
      initialProps: { path: "/a" },
    });
    await waitFor(() => expect(hook.result.current.cfg).not.toBeNull());
    let pending!: Promise<boolean>;
    act(() => {
      pending = hook.result.current.update(() => ({ unattended: true }));
    });
    await waitFor(() => expect(putPipelineConfig).toHaveBeenCalledTimes(1));
    hook.rerender({ path: "/b" });
    await waitFor(() => expect(hook.result.current.cfg).toBe(next));
    await act(async () => {
      oldSave.reject(new Error("old write"));
      expect(await pending).toBe(false);
    });
    expect(hook.result.current.cfg).toBe(next);
    expect(hook.result.current.saveError).toBeNull();
    expect(hook.result.current.saving).toBe(false);
  });

  it("recovers after a failed save without poisoning the serial queue", async () => {
    const initial = pipelineConfig();
    const saved = pipelineConfig({ unattended: true });
    vi.mocked(loadPipelineConfig).mockResolvedValue(initial);
    vi.mocked(putPipelineConfig)
      .mockRejectedValueOnce(new Error("write denied"))
      .mockResolvedValueOnce(saved);
    const hook = renderHook(() => usePipelineWorkingSet("/a", true));
    await waitFor(() => expect(hook.result.current.cfg).toBe(initial));
    await act(async () => {
      await expect(
        hook.result.current.update(() => ({ unattended: true })),
      ).rejects.toThrow("write denied");
    });
    expect(hook.result.current.cfg).toBe(initial);
    expect(hook.result.current.saveError).toBe("write denied");
    expect(hook.result.current.saving).toBe(false);
    await act(async () => {
      expect(
        await hook.result.current.update(() => ({ unattended: true })),
      ).toBe(true);
    });
    expect(hook.result.current.cfg).toBe(saved);
    expect(hook.result.current.saveError).toBeNull();
  });
  it("clears a load error when retrying and publishes the reloaded settings", async () => {
    const retry = deferred<PipelineConfigResponse>();
    const recovered = pipelineConfig({ enabled_steps: ["recovered"] });
    vi.mocked(loadPipelineConfig)
      .mockRejectedValueOnce(new Error("load unavailable"))
      .mockReturnValueOnce(retry.promise);
    const hook = renderHook(() => usePipelineWorkingSet("/a", true));
    await waitFor(() =>
      expect(hook.result.current.loadError).toBe("load unavailable"),
    );

    act(() => hook.result.current.reload());
    expect(hook.result.current.loadError).toBeNull();
    expect(hook.result.current.cfg).toBeNull();

    await act(async () => retry.resolve(recovered));
    expect(hook.result.current.cfg).toBe(recovered);
    expect(hook.result.current.loadError).toBeNull();
  });

  it("keeps the second reload when the first reload finishes last", async () => {
    const first = deferred<PipelineConfigResponse>();
    const second = deferred<PipelineConfigResponse>();
    const initial = pipelineConfig();
    const newer = pipelineConfig({ enabled_steps: ["newer"] });
    vi.mocked(loadPipelineConfig)
      .mockResolvedValueOnce(initial)
      .mockReturnValueOnce(first.promise)
      .mockReturnValueOnce(second.promise);
    const hook = renderHook(() => usePipelineWorkingSet("/a", true));
    await waitFor(() => expect(hook.result.current.cfg).toBe(initial));

    act(() => hook.result.current.reload());
    act(() => hook.result.current.reload());
    await act(async () => second.resolve(newer));
    expect(hook.result.current.cfg).toBe(newer);

    await act(async () =>
      first.resolve(pipelineConfig({ enabled_steps: ["older"] })),
    );
    expect(hook.result.current.cfg).toBe(newer);
    expect(hook.result.current.loadError).toBeNull();
  });

  it("retires a pending fresh read when a newer reload starts", async () => {
    const initial = pipelineConfig();
    const stale = deferred<PipelineConfigResponse>();
    const reloaded = pipelineConfig({ enabled_steps: ["reloaded"] });
    vi.mocked(loadPipelineConfig)
      .mockResolvedValueOnce(initial)
      .mockReturnValueOnce(stale.promise)
      .mockResolvedValueOnce(reloaded);
    const hook = renderHook(() => usePipelineWorkingSet("/a", true));
    await waitFor(() => expect(hook.result.current.cfg).toBe(initial));

    let reading!: Promise<PipelineConfigResponse | null>;
    act(() => {
      reading = hook.result.current.fetchFresh();
    });
    act(() => hook.result.current.reload());
    await waitFor(() => expect(hook.result.current.cfg).toBe(reloaded));

    await act(async () => {
      stale.resolve(pipelineConfig({ enabled_steps: ["stale"] }));
      await expect(reading).resolves.toBeNull();
    });
    expect(hook.result.current.cfg).toBe(reloaded);
  });

  it("accepts a fresh-read command in the same event as reload", async () => {
    const reload = deferred<PipelineConfigResponse>();
    const fresh = pipelineConfig({ enabled_steps: ["fresh-command"] });
    vi.mocked(loadPipelineConfig)
      .mockResolvedValueOnce(pipelineConfig())
      .mockReturnValueOnce(reload.promise)
      .mockResolvedValueOnce(fresh);
    const hook = renderHook(() => usePipelineWorkingSet("/a", true));
    await waitFor(() => expect(hook.result.current.cfg).not.toBeNull());
    let result!: Promise<PipelineConfigResponse | null>;
    act(() => {
      hook.result.current.reload();
      result = hook.result.current.fetchFresh();
    });
    await act(async () => expect(await result).toBe(fresh));
    await act(async () => reload.resolve(pipelineConfig({ unattended: true })));
    expect(hook.result.current.cfg).toBe(fresh);
    expect(loadPipelineConfig).toHaveBeenCalledTimes(3);
  });
});
