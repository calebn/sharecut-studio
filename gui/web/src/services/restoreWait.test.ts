import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { apiFetch, HOST_KEY } from "../api/http";
import { useDawStore } from "../state/dawStore";
import { uiProjectInitial } from "../state/uiSlice";
import type { PipelineJobSnapshot } from "../types/pipeline";
import { withAbortTimeout } from "../utils/abortTimeout";
import { toastCopy } from "../utils/toastCatalog";

vi.mock("../api/pipeline", async (orig) => ({
  ...(await orig<typeof import("../api/pipeline")>()),
  waitForPipelineJob: vi.fn(),
  cancelPipelineRun: vi.fn(),
}));

import { cancelPipelineRun, waitForPipelineJob } from "../api/pipeline";
import "./restoreWait";

const wait = vi.mocked(waitForPipelineJob);
const cancel = vi.mocked(cancelPipelineRun);
const PATH = "/p/episode.sharecut";
const job = (status: string) =>
  ({
    id: "r1",
    kind: "storage_restore",
    status,
    project_path: PATH,
  }) as PipelineJobSnapshot;

const restoring = (jobId?: string) =>
  new Response("{}", {
    status: 503,
    headers: {
      "X-Sharecut-Error-Code": "source_restoring",
      "Retry-After": "2",
      ...(jobId ? { "X-Sharecut-Restore-Job": jobId } : {}),
    },
  });

const fetchMock = vi.fn<typeof fetch>();
const toast = () => useDawStore.getState().feedbackToast;

describe("waiting for freed originals", () => {
  beforeEach(() => {
    useDawStore.setState({
      ...uiProjectInitial(),
      projectPath: PATH,
      statusAnnouncement: "",
      feedbackToast: null,
    });
    fetchMock.mockReset();
    wait.mockReset();
    cancel.mockReset();
    vi.stubGlobal("fetch", fetchMock);
  });
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.useRealTimers();
  });

  it("stops waiting when the person switches project", async () => {
    fetchMock.mockResolvedValue(restoring("r1"));
    wait.mockImplementation(() => new Promise(() => {}));

    const reply = apiFetch(HOST_KEY, { host: "/api/range-audio" });
    const outcome = expect(reply).rejects.toMatchObject({ name: "AbortError" });
    await vi.waitFor(() => expect(toast()?.action).toBeTruthy());
    useDawStore.setState({ projectPath: "/other/episode.sharecut" });

    await outcome;
  });

  it("shows the job's progress with Cancel, then asks again when it ends", async () => {
    fetchMock
      .mockResolvedValueOnce(restoring("r1"))
      .mockResolvedValueOnce(new Response("ok"));
    let finish: (value: PipelineJobSnapshot) => void = () => {};
    wait.mockImplementation((_id, opts) => {
      opts?.onJob?.(job("running"));
      return new Promise((resolve) => {
        finish = resolve;
      });
    });

    const reply = apiFetch(HOST_KEY, { host: "/api/range-audio" });
    await vi.waitFor(() => expect(toast()?.progressJob?.id).toBe("r1"));
    expect(toast()?.action?.label).toBe("Cancel");
    expect(useDawStore.getState().activityJob?.kind).toBe("storage_restore");
    finish(job("ok"));

    await expect((await reply).text()).resolves.toBe("ok");
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(toast()).toBeNull();
  });

  it("does not spend the request's own timeout while waiting", async () => {
    vi.useFakeTimers();
    fetchMock
      .mockResolvedValueOnce(restoring("r1"))
      .mockResolvedValueOnce(new Response("ok"));
    let finish: (value: PipelineJobSnapshot) => void = () => {};
    wait.mockImplementation(
      () =>
        new Promise((resolve) => {
          finish = resolve;
        }),
    );

    const reply = withAbortTimeout(1000, "too slow", (signal) =>
      apiFetch(HOST_KEY, { host: "/api/boundary/audition" }, { signal }),
    );
    await vi.advanceTimersByTimeAsync(60_000);
    finish(job("ok"));

    await expect(reply).resolves.toMatchObject({ status: 200 });
  });

  it("cancels the job and does not ask again", async () => {
    fetchMock.mockResolvedValue(restoring("r1"));
    let finish: (value: PipelineJobSnapshot) => void = () => {};
    wait.mockImplementation(
      () =>
        new Promise((resolve) => {
          finish = resolve;
        }),
    );
    cancel.mockImplementation(async () => {
      finish(job("cancelled"));
      return job("cancelled");
    });

    const reply = apiFetch(HOST_KEY, { host: "/api/range-audio" });
    await vi.waitFor(() => expect(toast()?.action).toBeTruthy());
    void toast()?.action?.run();

    await expect(reply).rejects.toMatchObject({
      name: "AbortError",
      message: toastCopy("restore.stopped"),
    });
    expect(cancel).toHaveBeenCalledWith("r1");
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("surfaces why a failed restore failed from the retried request", async () => {
    fetchMock.mockResolvedValueOnce(restoring("r1")).mockResolvedValueOnce(
      new Response(JSON.stringify({ detail: "missing_remote" }), {
        status: 404,
        headers: { "X-Sharecut-Error-Code": "source_released" },
      }),
    );
    wait.mockResolvedValue(job("error"));

    await expect(
      apiFetch(HOST_KEY, { host: "/api/range-audio" }),
    ).rejects.toMatchObject({ code: "source_released" });
  });

  it("retries a guest after Retry-After until the recording is ready", async () => {
    useDawStore.setState({ projectPath: "share:tok" });
    vi.useFakeTimers();
    fetchMock
      .mockResolvedValueOnce(restoring())
      .mockResolvedValueOnce(restoring())
      .mockResolvedValueOnce(new Response("ok"));

    const reply = apiFetch("share:tok", { guest: "/daw/pending-preview" });
    await vi.advanceTimersByTimeAsync(4000);

    expect((await reply).status).toBe(200);
    expect(fetchMock).toHaveBeenCalledTimes(3);
    expect(wait).not.toHaveBeenCalled();
  });

  it("lets a guest stop waiting without cancelling the host's job", async () => {
    useDawStore.setState({ projectPath: "share:tok" });
    fetchMock.mockResolvedValue(restoring());

    const reply = apiFetch("share:tok", { guest: "/daw/pending-preview" });
    const outcome = expect(reply).rejects.toMatchObject({
      name: "AbortError",
      message: toastCopy("restore.waitStopped"),
    });
    await vi.waitFor(() => expect(toast()?.action).toBeTruthy());
    void toast()?.action?.run();

    await outcome;
    expect(cancel).not.toHaveBeenCalled();
  });

  it("waits for another job without offering to cancel it", async () => {
    vi.useFakeTimers();
    fetchMock
      .mockResolvedValueOnce(restoring())
      .mockResolvedValueOnce(new Response("ok"));

    const reply = apiFetch(HOST_KEY, { host: "/api/range-audio" });
    await vi.advanceTimersByTimeAsync(0);

    expect(toast()?.message).toBe(toastCopy("restore.hostQueued"));
    expect(toast()?.progressJob).toBeUndefined();
    await vi.advanceTimersByTimeAsync(2000);
    expect((await reply).status).toBe(200);
    expect(wait).not.toHaveBeenCalled();
    expect(cancel).not.toHaveBeenCalled();
    expect(toast()).toBeNull();
  });
});
