import { act, cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { StoragePanelResponse } from "../api/projectStorage";
import { useDawStore } from "../state/dawStore";
import { expectNoA11yViolations } from "../test/a11y";
import { stubIndexedDb } from "../test/fakeIndexedDb";
import {
  localPanel,
  STUDIO_BUCKET,
  storagePanel,
} from "../test/storageFixtures";
import type { PipelineJobSnapshot } from "../types/pipeline";
import { StorageHost } from "./StorageHost";
import {
  followStorageRun,
  resetStorageRunsForTests,
  storageOutcome,
} from "./storageRuns";

const jobs = vi.hoisted(() => ({
  wait: vi.fn(),
  cancel: vi.fn(async () => {}),
}));

vi.mock("../api", async (original) => ({
  ...(await original<typeof import("../api")>()),
  waitForPipelineJob: jobs.wait,
  cancelPipelineRun: jobs.cancel,
}));

const SENTINEL_ID = "AKIA-sentinel-id";
const SENTINEL_SECRET = "sentinel-secret-do-not-keep";
const PATH = "/episodes/one";

type Call = { url: string; method: string; body: string };
const calls: Call[] = [];
let panel: StoragePanelResponse;
let saveReply: () => Response;
let idbRows: Map<string, unknown>;

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });

function snapshot(
  change: Partial<PipelineJobSnapshot> = {},
): PipelineJobSnapshot {
  return {
    id: "job-1",
    project_path: PATH,
    from_step: null,
    only_step: null,
    kind: "storage_sync",
    status: "running",
    current: 1,
    total: 4,
    message: "Copying 2 of 6 · 1 GB of 4 GB",
    error: null,
    elapsed_sec: 1,
    steps: [],
    ...change,
  };
}

function open(): void {
  useDawStore.getState().setStorageSheetOpen(true);
}

beforeEach(() => {
  calls.length = 0;
  panel = storagePanel();
  saveReply = () => json({ status: "saved", name: "nas" });
  idbRows = new Map();
  stubIndexedDb(idbRows);
  localStorage.clear();
  sessionStorage.clear();
  jobs.wait.mockReset();
  jobs.wait.mockImplementation(() => new Promise(() => {}));
  jobs.cancel.mockClear();
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = input as string;
      calls.push({
        url,
        method: init?.method ?? "GET",
        body: (init?.body as string | undefined) ?? "",
      });
      if (url.startsWith("/api/project/storage?")) return json(panel);
      if (url === "/api/storage/buckets") return saveReply();
      return json({ job_id: "job-1", status: "queued" });
    }),
  );
  useDawStore.setState({
    project: {} as never,
    projectPath: PATH,
    guestMode: null,
    feedbackToast: null,
  });
});

afterEach(() => {
  cleanup();
  useDawStore.getState().setStorageSheetOpen(false);
  resetStorageRunsForTests();
  vi.unstubAllGlobals();
});

const storageCalls = () => calls.filter((c) => c.url.includes("storage"));

async function connect(user: ReturnType<typeof userEvent.setup>) {
  await user.click(
    await screen.findByRole("button", { name: "Connect a bucket" }),
  );
  const form = screen.getByRole("form", { name: "Connect a bucket" });
  await user.type(within(form).getByLabelText("Endpoint"), "https://nas.test");
  await user.type(within(form).getByLabelText("Bucket"), "nas");
  await user.type(within(form).getByLabelText("Access key ID"), SENTINEL_ID);
  await user.type(
    within(form).getByLabelText("Secret access key"),
    SENTINEL_SECRET,
  );
  await user.click(within(form).getByRole("button", { name: "Connect" }));
  return form;
}

/** Everything the browser keeps that a key could have leaked into. */
function browserState(): string {
  return [
    JSON.stringify(Object.entries(localStorage)),
    JSON.stringify(Object.entries(sessionStorage)),
    JSON.stringify([...idbRows]),
    JSON.stringify(useDawStore.getState()),
    document.body.innerHTML,
    ...[...document.querySelectorAll("input")].map((input) => input.value),
  ].join("\n");
}

describe("StorageHost", () => {
  it("sends no storage request for a guest", async () => {
    useDawStore.setState({ guestMode: "review" as never });
    open();
    const { container } = render(<StorageHost />);
    await act(async () => {});
    expect(container).toBeEmptyDOMElement();
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(storageCalls()).toEqual([]);
  });

  it("sends no request while the sheet is closed", async () => {
    render(<StorageHost />);
    await act(async () => {});
    expect(storageCalls()).toEqual([]);
  });

  it("shows the sheet with no accessibility violations", async () => {
    open();
    render(<StorageHost />);
    const dialog = await screen.findByRole("dialog", { name: "Storage" });
    await within(dialog).findByText(/4 of 6 originals copied/);
    await expectNoA11yViolations(dialog);
  });

  it("keeps the key nowhere once the bucket is saved", async () => {
    const user = userEvent.setup();
    panel = localPanel();
    open();
    render(<StorageHost />);
    await connect(user);
    await screen.findByRole("button", { name: "Connect a bucket" });

    const sent = calls.filter((c) => c.body.includes(SENTINEL_SECRET));
    expect(sent.map((c) => [c.method, c.url])).toEqual([
      ["POST", "/api/storage/buckets"],
    ]);
    expect(browserState()).not.toContain(SENTINEL_SECRET);
    expect(browserState()).not.toContain(SENTINEL_ID);
  });

  it("keeps a refused key only in its two inputs", async () => {
    const user = userEvent.setup();
    panel = localPanel();
    saveReply = () =>
      new Response(JSON.stringify({ detail: "no" }), {
        status: 409,
        headers: { "X-Sharecut-Error-Code": "storage_check_failed" },
      });
    open();
    const view = render(<StorageHost />);
    const form = await connect(user);
    expect(
      await within(form).findByText(
        "Couldn't use nas. Check the endpoint, bucket and key.",
      ),
    ).toBeVisible();
    const secret =
      within(form).getByLabelText<HTMLInputElement>("Secret access key");
    expect(secret.value).toBe(SENTINEL_SECRET);
    expect(JSON.stringify(useDawStore.getState())).not.toContain(
      SENTINEL_SECRET,
    );
    expect(JSON.stringify([...idbRows])).not.toContain(SENTINEL_SECRET);
    expect(JSON.stringify(Object.entries(localStorage))).not.toContain(
      SENTINEL_SECRET,
    );

    view.unmount();
    expect(secret.value).toBe("");
  });

  it("reattaches to the running copy and shows no job toast while open", async () => {
    panel = storagePanel({
      job: {
        id: "job-1",
        kind: "storage_sync",
      },
    } as never);
    jobs.wait.mockImplementation(
      (_id: string, opts: { onJob: (job: PipelineJobSnapshot) => void }) => {
        opts.onJob(snapshot());
        return new Promise(() => {});
      },
    );
    open();
    render(<StorageHost />);
    expect(
      await screen.findByText("Copying 2 of 6 · 1 GB of 4 GB"),
    ).toBeVisible();
    expect(jobs.wait).toHaveBeenCalledWith("job-1", expect.anything());
    expect(useDawStore.getState().feedbackToast).toBeNull();

    await userEvent.click(screen.getByRole("button", { name: "Stop" }));
    expect(jobs.cancel).toHaveBeenCalledWith("job-1");

    act(() => useDawStore.getState().setStorageSheetOpen(false));
    expect(useDawStore.getState().feedbackToast).toMatchObject({
      message: "Copying originals",
      progressJob: { id: "job-1", projectPath: PATH },
    });
  });

  it("says how a copy ended when the sheet is closed", async () => {
    let done: (job: PipelineJobSnapshot) => void = () => {};
    jobs.wait.mockImplementation(
      () =>
        new Promise((resolve) => {
          done = resolve;
        }),
    );
    followStorageRun(PATH, "job-1", "storage_sync", STUDIO_BUCKET.name);
    await act(async () => {
      done(snapshot({ status: "ok", result: { total: 6, stored: 5 } }));
    });
    expect(useDawStore.getState().feedbackToast).toMatchObject({
      message: "Copied 5 of 6 originals.",
      action: { label: "Open Storage" },
    });
  });

  it("forgets how a copy ended once the sheet closes", async () => {
    let done: (job: PipelineJobSnapshot) => void = () => {};
    jobs.wait.mockImplementation(
      () =>
        new Promise((resolve) => {
          done = resolve;
        }),
    );
    panel = storagePanel({
      job: { id: "job-1", kind: "storage_sync" },
    } as never);
    open();
    render(<StorageHost />);
    await screen.findByRole("button", { name: "Stop" });
    panel = storagePanel();
    await act(async () => {
      done(snapshot({ status: "ok", result: { total: 6, stored: 6 } }));
    });
    const ending = "Copied 6 originals to studio.";
    expect(await screen.findByText(ending)).toBeVisible();

    act(() => useDawStore.getState().setStorageSheetOpen(false));
    act(() => open());
    await screen.findByText(/4 of 6 originals copied/);
    expect(screen.queryByText(ending)).toBeNull();
  });

  it("names the end of each kind of job", () => {
    const run = { kind: "storage_sync" as const, bucket: "studio" };
    const text = (change: Partial<PipelineJobSnapshot>) =>
      storageOutcome(run, snapshot(change)).text;
    expect(text({ status: "cancelled" })).toBe(
      "Stopped copying. Finished copies are kept.",
    );
    expect(text({ status: "ok", result: { total: 6, stored: 6 } })).toBe(
      "Copied 6 originals to studio.",
    );
    expect(
      text({ status: "ok", result: { stopped_for_recording: true } }),
    ).toBe("Stopped copying while you record.");
    expect(
      storageOutcome(
        { kind: "storage_restore", bucket: "studio" },
        snapshot({ status: "ok" }),
      ).text,
    ).toBe("Originals are back on this computer.");
  });
});
