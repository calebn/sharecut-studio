import { act, cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { StoragePanelResponse } from "../api/projectStorage";
import { useDawStore } from "../state/dawStore";
import { storagePanel } from "../test/storageFixtures";
import type { PipelineJobSnapshot } from "../types/pipeline";
import { toastCopy } from "../utils/toastCatalog";
import { StorageHost } from "./StorageHost";
import {
  followAutomaticCopies,
  followStorageRun,
  resetStorageRunsForTests,
  storageRunsState,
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

const PATH = "/episodes/one";
let panel: StoragePanelResponse;

function snapshot(
  change: Partial<PipelineJobSnapshot> = {},
): PipelineJobSnapshot {
  return {
    id: "auto-1",
    project_path: PATH,
    from_step: null,
    only_step: null,
    kind: "storage_sync",
    status: "running",
    automatic: true,
    current: 1,
    total: 4,
    message: "Copying 1 of 2 · 1 GB of 4 GB",
    error: null,
    elapsed_sec: 1,
    steps: [],
    ...change,
  };
}

const toast = () => useDawStore.getState().feedbackToast;

function follow() {
  const held: { done: (job: PipelineJobSnapshot) => void } = {
    done: () => {},
  };
  jobs.wait.mockImplementation(
    () =>
      new Promise((resolve) => {
        held.done = resolve;
      }),
  );
  followAutomaticCopies(PATH, [snapshot()]);
  return held;
}

beforeEach(() => {
  panel = storagePanel();
  sessionStorage.clear();
  jobs.wait.mockReset();
  jobs.wait.mockImplementation(() => new Promise(() => {}));
  vi.stubGlobal(
    "fetch",
    vi.fn(
      async () =>
        new Response(JSON.stringify(panel), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
    ),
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

describe("an automatic copy", () => {
  it("starts and succeeds without a toast", async () => {
    const held = follow();
    expect(jobs.wait).toHaveBeenCalledWith("auto-1", expect.anything());
    expect(toast()).toBeNull();

    await act(async () => {
      held.done(snapshot({ status: "ok", result: { total: 2, stored: 2 } }));
    });

    expect(toast()).toBeNull();
    expect(storageRunsState().runs.size).toBe(0);
  });

  it.each([
    ["stopped", { status: "cancelled" }],
    [
      "stopped for a recording",
      { status: "ok", result: { stopped_for_recording: true } },
    ],
  ] as const)("says nothing when it was %s", async (_name, change) => {
    const held = follow();
    await act(async () => {
      held.done(snapshot(change));
    });
    expect(toast()).toBeNull();
  });

  it("says once that it failed, however often the status repeats", async () => {
    const failed = snapshot({
      status: "ok",
      result: { total: 2, stored: 1, codes: ["storage_sync_upload_failed"] },
    });

    act(() => followAutomaticCopies(PATH, [failed]));
    expect(toast()).toMatchObject({
      message: "Copied 1 of 2 originals.",
      action: { label: "Open Storage" },
    });
    const id = toast()?.id;
    act(() => useDawStore.getState().dismissFeedbackToast(id as number));
    act(() => followAutomaticCopies(PATH, [failed]));

    expect(toast()).toBeNull();
  });

  const failure = () =>
    snapshot({
      id: "auto-failed",
      status: "ok",
      result: { total: 2, stored: 0, codes: ["storage_sync_head_failed"] },
    });

  it.each([
    [
      "a later automatic copy succeeded",
      { status: "ok", result: { total: 3, stored: 3 } },
    ],
    [
      "a later copy the person started succeeded",
      {
        automatic: undefined,
        status: "ok",
        result: { total: 3, stored: 3 },
      },
    ],
    ["a later copy is running", { status: "running" }],
  ] as const)("leaves an old failure unsaid when %s", (_name, later) => {
    followAutomaticCopies(PATH, [snapshot(later), failure()]);

    expect(toast()).toBeNull();
    expect(storageRunsState().outcomes.has(PATH)).toBe(false);
  });

  it.each([
    ["automatic", true],
    ["started by the person", undefined],
  ] as const)(
    "drops a failure from the sheet once a later %s copy succeeded",
    (_name, automatic) => {
      act(() => followAutomaticCopies(PATH, [failure()]));
      expect(storageRunsState().outcomes.get(PATH)?.failed).toBe(true);

      act(() =>
        followAutomaticCopies(PATH, [
          snapshot({
            automatic,
            status: "ok",
            result: { total: 3, stored: 3 },
          }),
          failure(),
        ]),
      );

      expect(storageRunsState().outcomes.has(PATH)).toBe(false);
    },
  );

  it.each([
    ["automatic", true],
    ["started by the person", undefined],
  ] as const)(
    "rereads the open sheet once for a finished %s copy it never saw running",
    async (_name, automatic) => {
      useDawStore.getState().setStorageSheetOpen(true);
      render(<StorageHost />);
      await screen.findByRole("dialog", { name: "Storage" });
      const done = snapshot({
        automatic,
        status: "ok",
        result: { total: 3, stored: 3 },
      });
      const reads = () => vi.mocked(fetch).mock.calls.length;
      const before = reads();

      await act(async () => followAutomaticCopies(PATH, [done]));
      const after = reads();
      await act(async () => followAutomaticCopies(PATH, [done]));

      expect(after).toBe(before + (automatic ? 1 : 0));
      expect(reads()).toBe(after);
      expect(toast()).toBeNull();
    },
  );

  it.each([
    ["succeeds", { status: "ok", result: { total: 2, stored: 2 } }],
    [
      "fails",
      {
        status: "ok",
        result: { total: 2, stored: 1, codes: ["storage_sync_upload_failed"] },
      },
    ],
  ] as const)(
    "keeps what Free up space said while it runs and after it %s",
    async (_name, change) => {
      const held = { done: (_job: PipelineJobSnapshot) => {} };
      jobs.wait.mockImplementation(
        () =>
          new Promise((resolve) => {
            held.done = resolve;
          }),
      );
      useDawStore.getState().setStorageSheetOpen(true);
      render(<StorageHost />);
      const dialog = await screen.findByRole("dialog", { name: "Storage" });
      act(() => followStorageRun(PATH, "free-1", "storage_release", "studio"));
      await act(async () => {
        held.done(
          snapshot({
            id: "free-1",
            kind: "storage_release",
            automatic: undefined,
            status: "ok",
            result: { released: 0, kept: 0 },
          }),
        );
      });
      const said = toastCopy("storage.nothingToFree");
      expect(within(dialog).getByText(said)).toBeInTheDocument();

      act(() => followAutomaticCopies(PATH, [snapshot()]));
      expect(within(dialog).getByText(said)).toBeInTheDocument();
      await act(async () => {
        held.done(snapshot(change));
      });

      expect(within(dialog).getByText(said)).toBeInTheDocument();
    },
  );

  it("ignores a copy the person started, and another episode's", () => {
    followAutomaticCopies(PATH, [
      snapshot({ automatic: undefined }),
      snapshot({ id: "other", project_path: "/episodes/two" }),
    ]);
    expect(jobs.wait).not.toHaveBeenCalled();
  });

  it("leaves Free up space, the mode rows and Remove usable in the open sheet", async () => {
    panel = storagePanel({
      job: {
        id: "auto-1",
        kind: "storage_sync",
        verify_only: false,
        automatic: true,
      },
    });
    useDawStore.getState().setStorageSheetOpen(true);
    render(<StorageHost />);
    const dialog = await screen.findByRole("dialog", { name: "Storage" });
    await within(dialog).findByRole("button", { name: "Stop" });

    expect(
      within(dialog).getByRole("button", { name: "Free up space…" }),
    ).toBeEnabled();
    expect(
      within(dialog).getByRole("radio", { name: "On this computer" }),
    ).not.toHaveAttribute("aria-disabled");
    expect(
      within(dialog).getByRole("button", { name: "Remove studio" }),
    ).toBeEnabled();
    act(() => useDawStore.getState().setStorageSheetOpen(false));
    expect(toast()).toBeNull();
  });

  it("is described by the bucket choice", async () => {
    useDawStore.getState().setStorageSheetOpen(true);
    render(<StorageHost />);
    expect(
      await screen.findByRole("radio", {
        name: "On this computer and in your bucket",
      }),
    ).toHaveAccessibleDescription(
      "Originals are copied to studio automatically. They stay here until you free up space.",
    );
  });
});
