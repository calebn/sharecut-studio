import { act, cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { StoragePanelResponse } from "../api/projectStorage";
import { useDawStore } from "../state/dawStore";
import { expectNoA11yViolations } from "../test/a11y";
import { stubIndexedDb } from "../test/fakeIndexedDb";
import { storagePanel } from "../test/storageFixtures";
import type { PipelineJobSnapshot } from "../types/pipeline";
import { StorageHost } from "./StorageHost";
import { resetStorageRunsForTests, storageOutcome } from "./storageRuns";

const jobs = vi.hoisted(() => ({
  wait: vi.fn(),
  cancel: vi.fn(async () => {}),
}));

vi.mock("../api", async (original) => ({
  ...(await original<typeof import("../api")>()),
  waitForPipelineJob: jobs.wait,
  cancelPipelineRun: jobs.cancel,
}));

const GB = 1024 * 1024 * 1024;
const calls: { url: string; method: string }[] = [];
let panel: StoragePanelResponse;

beforeEach(() => {
  calls.length = 0;
  panel = storagePanel({ freeable_count: 4 });
  stubIndexedDb(new Map());
  jobs.wait.mockReset();
  jobs.wait.mockImplementation(() => new Promise(() => {}));
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = input as string;
      calls.push({ url, method: init?.method ?? "GET" });
      const body = url.startsWith("/api/project/storage?")
        ? panel
        : { job_id: "job-1" };
      return new Response(JSON.stringify(body), {
        headers: { "Content-Type": "application/json" },
      });
    }),
  );
  useDawStore.setState({
    project: {} as never,
    projectPath: "/episodes/one",
    guestMode: null,
    feedbackToast: null,
  });
  useDawStore.getState().setStorageSheetOpen(true);
});

afterEach(() => {
  cleanup();
  useDawStore.getState().setStorageSheetOpen(false);
  resetStorageRunsForTests();
  vi.unstubAllGlobals();
});

const freed = () => calls.filter((c) => c.url === "/api/project/storage/free");

async function space() {
  render(<StorageHost />);
  return screen.findByRole("region", { name: "Space on this computer" });
}

describe("Free up space", () => {
  it("says what the originals use and what can be freed", async () => {
    const section = await space();
    expect(section).toHaveTextContent(
      "Originals use 3.2 GB here. Up to 2.0 GB can be freed.",
    );
  });

  it("asks first, and Keep them here deletes nothing", async () => {
    const user = userEvent.setup();
    const section = await space();
    const ask = within(section).getByRole("button", { name: "Free up space…" });
    await user.click(ask);

    expect(
      within(section).getByRole("group", {
        name: "Delete 4 originals from this computer? Each copy in studio is checked first. Playing, exporting and processing fetch them back, so you'll need a connection. Some edit checks wait until you get them back.",
      }),
    ).toBeVisible();
    const keep = within(section).getByRole("button", {
      name: "Keep them here",
    });
    expect(keep).toHaveFocus();
    await expectNoA11yViolations(screen.getByRole("dialog"));

    await user.click(keep);
    expect(
      within(section).getByRole("button", { name: "Free up space…" }),
    ).toHaveFocus();
    expect(freed()).toEqual([]);
  });

  it("starts the job and keeps focus in the section", async () => {
    const user = userEvent.setup();
    const section = await space();
    await user.click(
      within(section).getByRole("button", { name: "Free up space…" }),
    );
    await user.click(
      within(section).getByRole("button", { name: "Free up 2.0 GB" }),
    );

    expect(freed().map((c) => c.method)).toEqual(["POST"]);
    expect(
      await within(section).findByRole("button", { name: "Stop" }),
    ).toBeVisible();
    expect(section).toContainElement(document.activeElement as HTMLElement);
    await user.click(within(section).getByRole("button", { name: "Stop" }));
    expect(jobs.cancel).toHaveBeenCalledWith("job-1");
  });

  it("says that a camera without previews stays for now", async () => {
    panel = storagePanel({
      freeable_count: 0,
      files: { freeable_bytes: 0, kept_for_picture: { count: 1, bytes: 9 } },
    });
    const section = await space();
    expect(section).toHaveTextContent(
      "1 video or picture file stays: overlays always do, cameras until their video is prepared.",
    );
  });

  it("offers nothing to free before anything is copied", async () => {
    panel = storagePanel({ freeable_count: 0, files: { freeable_bytes: 0 } });
    const section = await space();
    expect(section).toHaveTextContent(
      "Originals use 3.2 GB here. Only originals copied to your bucket can be freed.",
    );
    expect(
      within(section).queryByRole("button", { name: "Free up space…" }),
    ).toBeNull();
  });

  it("is not offered on a project that keeps originals only here", async () => {
    panel = storagePanel({
      freeable_count: 0,
      status: { stored_mode: "local", effective_mode: "local", target: null },
      files: { freeable_bytes: 0 },
    });
    render(<StorageHost />);
    await act(async () => {});
    expect(
      screen.queryByRole("region", { name: "Space on this computer" }),
    ).toBeNull();
  });
});

describe("how freeing ended", () => {
  const ended = (
    status: string,
    result: Record<string, unknown> | null,
    errorCode: string | null = null,
  ) =>
    storageOutcome(
      { kind: "storage_release", bucket: "studio", verifyOnly: false },
      {
        id: "job-1",
        status,
        result,
        error_code: errorCode,
      } as unknown as PipelineJobSnapshot,
    );
  const counts = (change: Record<string, unknown>) => ({
    released: 3,
    kept: 0,
    bytes_freed: 2.4 * GB,
    codes: [],
    stopped: false,
    ...change,
  });

  it.each([
    ["ok", counts({}), "Freed 2.4 GB.", false],
    [
      "ok",
      counts({ kept: 1, codes: ["storage_release_checksum_mismatch"] }),
      "Freed 2.4 GB. 1 original was kept because it couldn't be checked or deleted.",
      true,
    ],
    [
      "ok",
      counts({
        released: 0,
        kept: 2,
        bytes_freed: 0,
        codes: ["storage_release_head_failed"],
      }),
      "Couldn't reach studio. Nothing was deleted.",
      true,
    ],
    [
      "ok",
      counts({ kept: 1, codes: ["storage_release_render_busy"] }),
      "Freed 2.4 GB. Stopped because ShareCut stayed busy with this episode. The other files are still here.",
      true,
    ],
    [
      "ok",
      counts({
        released: 0,
        kept: 2,
        bytes_freed: 0,
        codes: ["storage_release_render_busy"],
      }),
      "Nothing was deleted. ShareCut stayed busy with this episode. Try again.",
      true,
    ],
    ["cancelled", counts({}), "Freed 2.4 GB.", false],
    [
      "cancelled",
      counts({ kept: 1, codes: ["storage_release_local_changed"] }),
      "Freed 2.4 GB. 1 original was kept because it couldn't be checked or deleted.",
      true,
    ],
    [
      "cancelled",
      counts({ stopped: true, bytes_freed: GB }),
      "Stopped. Freed 1.0 GB. The other files are still here.",
      false,
    ],
    [
      "cancelled",
      counts({ stopped: true, released: 0, bytes_freed: 0 }),
      "Stopped. Nothing was deleted.",
      false,
    ],
    ["cancelled", null, "Stopped. Nothing was deleted.", false],
  ])("a %s job says what happened (%#)", (status, result, text, partial) => {
    const outcome = ended(status, result);
    expect([outcome.text, outcome.partial]).toEqual([text, partial]);
  });
});
