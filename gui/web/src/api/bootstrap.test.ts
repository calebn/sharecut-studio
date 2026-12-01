import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  type BootstrapJobSnapshot,
  cancelBootstrap,
  fetchBootstrapJob,
  removeBootstrapModel,
  waitForBootstrapJob,
} from "./bootstrap";
import { JOB_STREAM_RECHECK_MS } from "./jobStream";

type Handler = ((ev: MessageEvent) => void) | null;
type ErrHandler = (() => void) | null;

class FakeEventSource {
  static instances: FakeEventSource[] = [];
  static readonly CLOSED = 2;
  onmessage: Handler = null;
  onerror: ErrHandler = null;
  closed = false;
  readyState = 0;
  url: string;

  constructor(url: string) {
    this.url = url;
    FakeEventSource.instances.push(this);
  }

  close() {
    this.closed = true;
    this.readyState = FakeEventSource.CLOSED;
  }

  emit(data: unknown) {
    this.onmessage?.({ data: JSON.stringify(data) } as MessageEvent);
  }

  emitError() {
    this.onerror?.();
  }
}

function okJob(id: string): BootstrapJobSnapshot {
  return {
    id,
    kind: "bootstrap",
    failed_components: [],
    components: ["whisper"],
    whisper_model: "small.en",
    status: "ok",
  };
}

describe("waitForBootstrapJob", () => {
  beforeEach(() => {
    FakeEventSource.instances = [];
    vi.stubGlobal("EventSource", FakeEventSource);
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("resolves when SSE reports status ok", async () => {
    const p = waitForBootstrapJob("job-1");
    const es = FakeEventSource.instances[0]!;
    es.emit({ type: "status", job: okJob("job-1") });
    await expect(p).resolves.toMatchObject({ id: "job-1", status: "ok" });
    expect(es.closed).toBe(true);
  });

  it("resolves a failed job with its failure and result intact", async () => {
    const p = waitForBootstrapJob("job-err");
    const es = FakeEventSource.instances[0]!;
    const failed: BootstrapJobSnapshot = {
      id: "job-err",
      kind: "bootstrap",
      failed_components: ["whisper"],
      components: ["whisper"],
      whisper_model: "small.en",
      status: "error",
      error: "The download server doesn't have Whisper.",
      failure: {
        kind: "http",
        status: 404,
        plain: "The download server doesn't have Whisper.",
      },
      download: { component: "whisper", bytes: 10, total: 100 },
      result: { results: { whisper: { ok: false } } },
    };
    es.emit({ type: "status", job: failed });
    await expect(p).resolves.toEqual(failed);
    expect(es.closed).toBe(true);
  });

  it("keeps a network failure's cause on the resolved job", async () => {
    const p = waitForBootstrapJob("job-net");
    const es = FakeEventSource.instances[0]!;
    const failed: BootstrapJobSnapshot = {
      id: "job-net",
      kind: "bootstrap",
      failed_components: ["rnnoise"],
      components: ["rnnoise"],
      whisper_model: "small.en",
      status: "error",
      error: "Couldn't reach the download server.",
      failure: {
        kind: "network",
        status: null,
        plain: "Couldn't reach the download server.",
        cause: "tls_verify",
      },
    };
    es.emit({ type: "status", job: failed });
    await expect(p).resolves.toMatchObject({
      failure: { cause: "tls_verify" },
    });
  });

  it("resolves a cancelled job", async () => {
    const p = waitForBootstrapJob("job-cancel");
    const es = FakeEventSource.instances[0]!;
    es.emit({
      type: "status",
      job: { ...okJob("job-cancel"), status: "cancelled" },
    });
    await expect(p).resolves.toMatchObject({
      id: "job-cancel",
      status: "cancelled",
    });
  });

  it("resolves a terminal error found by the status re-check", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(
        async () =>
          new Response(
            JSON.stringify({
              job: { ...okJob("job-late"), status: "error", error: "boom" },
            }),
            { status: 200, headers: { "Content-Type": "application/json" } },
          ),
      ),
    );
    const p = waitForBootstrapJob("job-late");
    FakeEventSource.instances[0]!.emitError();
    await expect(p).resolves.toMatchObject({
      id: "job-late",
      status: "error",
    });
  });

  it("rejects when the caller aborts the wait", async () => {
    const controller = new AbortController();
    const p = waitForBootstrapJob("job-abort", { signal: controller.signal });
    const es = FakeEventSource.instances[0]!;
    controller.abort();
    await expect(p).rejects.toMatchObject({ name: "AbortError" });
    expect(es.closed).toBe(true);
  });

  it("rejects at once when the signal is already aborted", async () => {
    const controller = new AbortController();
    controller.abort();
    await expect(
      waitForBootstrapJob("job-pre", { signal: controller.signal }),
    ).rejects.toMatchObject({ name: "AbortError" });
    expect(FakeEventSource.instances.every((es) => es.closed)).toBe(true);
  });

  it("re-checks status-job on EventSource error", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url =
        typeof input === "string"
          ? input
          : input instanceof URL
            ? input.href
            : input.url;
      expect(url).toContain("/api/bootstrap/status-job");
      return new Response(JSON.stringify({ job: okJob("job-poll") }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    });
    vi.stubGlobal("fetch", fetchMock);

    const p = waitForBootstrapJob("job-poll");
    const es = FakeEventSource.instances[0]!;
    es.emitError();
    await expect(p).resolves.toMatchObject({ id: "job-poll", status: "ok" });
    expect(fetchMock).toHaveBeenCalled();
  });

  it("rejects when the stream is closed and the job is still running", async () => {
    const fetchMock = vi.fn(async () => {
      return new Response(
        JSON.stringify({
          job: {
            id: "job-stuck",
            kind: "bootstrap",
            failed_components: [],
            components: ["whisper"],
            whisper_model: "small.en",
            status: "running",
          },
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    });
    vi.stubGlobal("fetch", fetchMock);

    const p = waitForBootstrapJob("job-stuck");
    const es = FakeEventSource.instances[0]!;
    es.close();
    es.emitError();
    await expect(p).rejects.toThrow(/Lost connection/);
  });

  it("rejects when the stream is CLOSED and status-job fails too", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response("bad gateway", { status: 502 })),
    );
    const p = waitForBootstrapJob("job-502");
    const es = FakeEventSource.instances[0]!;
    es.close();
    es.emitError();
    await expect(p).rejects.toThrow(/Lost connection/);
  });

  it("rejects when the slow re-check finds the host no longer knows the job", async () => {
    vi.useFakeTimers();
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => {
        return new Response(JSON.stringify({ job: null }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }),
    );
    const p = waitForBootstrapJob("job-gone");
    const assertion = expect(p).rejects.toThrow(/no longer known/);
    await vi.advanceTimersByTimeAsync(JOB_STREAM_RECHECK_MS);
    await assertion;
    expect(FakeEventSource.instances[0]!.closed).toBe(true);
  });

  it("ignores a non-terminal onerror re-check while the stream is still open", async () => {
    const fetchMock = vi.fn(async () => {
      return new Response(
        JSON.stringify({
          job: { ...okJob("job-err-open"), status: "running" },
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    });
    vi.stubGlobal("fetch", fetchMock);
    const onUpdate = vi.fn();
    const p = waitForBootstrapJob("job-err-open", { onUpdate });
    const es = FakeEventSource.instances[0]!;
    es.emitError();
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1));
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(onUpdate).not.toHaveBeenCalled();
    es.emit({ type: "status", job: okJob("job-err-open") });
    await expect(p).resolves.toMatchObject({
      id: "job-err-open",
      status: "ok",
    });
    expect(onUpdate).toHaveBeenCalledTimes(1);
  });

  it("resolves from the slow status re-check when the open stream goes silent", async () => {
    vi.useFakeTimers();
    const fetchMock = vi.fn(async () => {
      return new Response(JSON.stringify({ job: okJob("job-silent") }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    });
    vi.stubGlobal("fetch", fetchMock);
    const p = waitForBootstrapJob("job-silent");
    const es = FakeEventSource.instances[0]!;
    expect(fetchMock).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(JOB_STREAM_RECHECK_MS);
    await expect(p).resolves.toMatchObject({ id: "job-silent", status: "ok" });
    expect(es.closed).toBe(true);
    expect(vi.getTimerCount()).toBe(0);
  });

  it("ignores a non-terminal status re-check so SSE progress is not rolled back", async () => {
    vi.useFakeTimers();
    const fetchMock = vi.fn(async () => {
      return new Response(
        JSON.stringify({ job: { ...okJob("job-live"), status: "running" } }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    });
    vi.stubGlobal("fetch", fetchMock);
    const onUpdate = vi.fn();
    const p = waitForBootstrapJob("job-live", { onUpdate });
    const es = FakeEventSource.instances[0]!;
    await vi.advanceTimersByTimeAsync(JOB_STREAM_RECHECK_MS);
    await vi.advanceTimersByTimeAsync(0);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(onUpdate).not.toHaveBeenCalled();
    es.emit({ type: "status", job: okJob("job-live") });
    await expect(p).resolves.toMatchObject({ id: "job-live", status: "ok" });
    expect(onUpdate).toHaveBeenCalledTimes(1);
  });

  it("ignores a status re-check that lands after SSE settled the wait", async () => {
    vi.useFakeTimers();
    let release: (res: Response) => void = () => {};
    const fetchMock = vi.fn(
      () =>
        new Promise<Response>((resolve) => {
          release = resolve;
        }),
    );
    vi.stubGlobal("fetch", fetchMock);
    const onUpdate = vi.fn();
    const p = waitForBootstrapJob("job-race", { onUpdate });
    const es = FakeEventSource.instances[0]!;
    await vi.advanceTimersByTimeAsync(JOB_STREAM_RECHECK_MS);
    await vi.advanceTimersByTimeAsync(0);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    es.emit({ type: "status", job: okJob("job-race") });
    await expect(p).resolves.toMatchObject({ id: "job-race", status: "ok" });
    release(
      new Response(JSON.stringify({ job: okJob("job-race") }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );
    await vi.advanceTimersByTimeAsync(0);
    expect(onUpdate).toHaveBeenCalledTimes(1);
  });
});

describe("bootstrap requests", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("posts the job id to cancel and returns the snapshot", async () => {
    const fetchMock = vi.fn(
      async (_url: string, _init?: RequestInit) =>
        new Response(
          JSON.stringify({ job: { ...okJob("job-c"), status: "running" } }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
    );
    vi.stubGlobal("fetch", fetchMock);
    await expect(cancelBootstrap("job-c")).resolves.toMatchObject({
      id: "job-c",
    });
    const [url, init] = fetchMock.mock.calls[0]!;
    expect(url).toContain("/api/bootstrap/cancel");
    expect(init?.method).toBe("POST");
    expect(JSON.parse(init?.body as string)).toEqual({ job_id: "job-c" });
  });

  it("deletes one model, naming the Whisper size", async () => {
    const fetchMock = vi.fn(
      async (_url: string, _init?: RequestInit) =>
        new Response(
          JSON.stringify({ freed_bytes: 5, model: { id: "whisper" } }),
          {
            status: 200,
            headers: { "Content-Type": "application/json" },
          },
        ),
    );
    vi.stubGlobal("fetch", fetchMock);
    await expect(
      removeBootstrapModel("whisper", "small.en"),
    ).resolves.toMatchObject({
      freed_bytes: 5,
    });
    const [url, init] = fetchMock.mock.calls[0]!;
    expect(url).toContain(
      "/api/bootstrap/models/whisper?whisper_model=small.en",
    );
    expect(init?.method).toBe("DELETE");
    await removeBootstrapModel("rnnoise");
    expect(fetchMock.mock.calls[1]![0]).toMatch(
      /\/api\/bootstrap\/models\/rnnoise$/,
    );
  });

  it("asks status-job for the current job when no id is given", async () => {
    const fetchMock = vi.fn(
      async (_url: string) =>
        new Response(JSON.stringify({ job: null }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
    );
    vi.stubGlobal("fetch", fetchMock);
    await expect(fetchBootstrapJob()).resolves.toBeNull();
    expect(fetchMock.mock.calls[0]![0]).toMatch(
      /\/api\/bootstrap\/status-job$/,
    );
  });
});
