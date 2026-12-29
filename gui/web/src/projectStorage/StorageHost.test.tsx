import {
  act,
  cleanup,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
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
        "Couldn't use nas. Check the endpoint, region, bucket and key.",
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
    const run = {
      kind: "storage_sync" as const,
      bucket: "studio",
      verifyOnly: false,
    };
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
    ).toBe("Stopped copying because the recording room is in use.");
    expect(
      storageOutcome(
        { kind: "storage_restore", bucket: "studio", verifyOnly: false },
        snapshot({ status: "ok" }),
      ).text,
    ).toBe("Originals are back on this computer.");
  });
});

/** Follows one job for the open sheet and hands back the way to end it. */
function heldJob() {
  const held: { done: (job: PipelineJobSnapshot) => void } = {
    done: () => {},
  };
  jobs.wait.mockImplementation(
    () =>
      new Promise((resolve) => {
        held.done = resolve;
      }),
  );
  return held;
}

const gone = (count: number) => ({
  cloud_only: { count, bytes: 1024 },
});

async function openSheet() {
  open();
  render(<StorageHost />);
  return screen.findByRole("dialog", { name: "Storage" });
}

describe("removing a bucket", () => {
  const remove = () => screen.findByRole("button", { name: "Remove studio" });

  it.each(["storage_sync", "storage_restore"] as const)(
    "waits for a running %s job",
    async (kind) => {
      panel = storagePanel({
        job: { id: "job-1", kind, verify_only: false, automatic: false },
      });
      await openSheet();
      expect(await remove()).toBeGated();
      expect(await remove()).toHaveAccessibleDescription(
        "Wait for this to finish, or stop it.",
      );
    },
  );

  it("waits until originals only in it are back", async () => {
    panel = storagePanel({ files: gone(2) });
    await openSheet();
    expect(await remove()).toBeGated();
    expect(await remove()).toHaveAccessibleDescription(
      "Get 2 originals back first.",
    );
  });

  it("sends the open episode, so the host can check it too", async () => {
    const user = userEvent.setup();
    await openSheet();
    await user.click(await remove());
    await user.click(screen.getByRole("button", { name: "Remove" }));
    expect(calls.find((c) => c.method === "DELETE")?.url).toBe(
      "/api/storage/buckets/studio?path=%2Fepisodes%2Fone",
    );
  });
});

it("names the episode whose copy holds the slot", async () => {
  panel = storagePanel({ other_copy: "ep-12" });
  await openSheet();
  const copy = await screen.findByRole("button", { name: "Copy now" });
  expect(copy).toBeGated();
  expect(copy).toHaveAccessibleDescription(
    "A copy of ep-12 is running. Try again when it finishes.",
  );
});

describe("checking copies", () => {
  const check = (change: Partial<PipelineJobSnapshot>) =>
    storageOutcome(
      { kind: "storage_sync", bucket: "studio", verifyOnly: true },
      snapshot(change),
    ).text;

  it("says it checked, not copied", () => {
    expect(check({ status: "ok", result: { total: 6, stored: 6 } })).toBe(
      "Checked 6 originals.",
    );
    expect(check({ status: "ok", result: { total: 6, stored: 5 } })).toBe(
      "Checked 5 of 6 originals.",
    );
    expect(check({ status: "cancelled" })).toBe("Stopped checking.");
    expect(
      check({ status: "ok", result: { stopped_for_recording: true } }),
    ).toBe("Stopped checking because the recording room is in use.");
  });

  it("says the bucket couldn't be reached", () => {
    const result = {
      total: 6,
      stored: 0,
      codes: ["storage_sync_head_failed"],
    };
    expect(check({ status: "ok", result })).toBe(
      "Couldn't reach studio. Nothing changed.",
    );
  });

  it("shows a check as a check while it runs", async () => {
    panel = storagePanel({
      job: {
        id: "job-1",
        kind: "storage_sync",
        verify_only: true,
        automatic: false,
      },
    });
    await openSheet();
    expect(
      await screen.findByRole("progressbar", { name: "Check progress" }),
    ).toBeInTheDocument();
    act(() => useDawStore.getState().setStorageSheetOpen(false));
    expect(useDawStore.getState().feedbackToast?.message).toBe(
      "Checking copies",
    );
  });
});

it("does not offer a bucket a LAN browser cannot connect", async () => {
  panel = localPanel({ can_manage_keys: false });
  await openSheet();
  const radio = await screen.findByRole("radio", {
    name: "On this computer and in your bucket",
  });
  expect(radio).toHaveAttribute("aria-disabled", "true");
  expect(radio).toHaveAccessibleDescription(
    /Connect a bucket on the computer that runs ShareCut first\./,
  );
});

describe("a storage choice that is off for now", () => {
  const modes = () => storageCalls().filter((c) => c.url.endsWith("/mode"));
  const here = () => screen.findByRole("radio", { name: "On this computer" });
  const inBucket = () =>
    screen.findByRole("radio", { name: "On this computer and in your bucket" });

  it("takes focus and says why, and a tap or a key changes nothing", async () => {
    const user = userEvent.setup();
    panel = storagePanel({ files: { cloud_only: { count: 2, bytes: 1 } } });
    const dialog = await openSheet();
    // The dialog takes focus a frame after it opens: a click before then loses it.
    await waitFor(() =>
      expect(
        within(dialog).getByRole("button", { name: "Close" }),
      ).toHaveFocus(),
    );
    const blocked = await here();
    expect(blocked).not.toHaveAttribute("disabled");
    expect(blocked).toHaveAttribute("aria-disabled", "true");

    await user.click(blocked);
    expect(blocked).toHaveFocus();
    expect(blocked).toHaveAccessibleDescription(/Get 2 originals back first\./);
    expect(blocked).not.toBeChecked();
    expect(await inBucket()).toBeChecked();

    const current = await inBucket();
    act(() => current.focus());
    await user.keyboard("{ArrowUp}");
    expect(blocked).toHaveFocus();
    await user.keyboard(" ");
    expect(blocked).not.toBeChecked();
    expect(await inBucket()).toBeChecked();
    expect(modes()).toEqual([]);
    await expectNoA11yViolations(dialog);
  });

  it("can be picked anywhere on its row once nothing holds it", async () => {
    const user = userEvent.setup();
    await openSheet();
    expect(await here()).not.toHaveAttribute("aria-disabled");
    await user.click(
      screen.getByText("Originals stay on this computer.", { exact: false }),
    );
    expect(modes()).toHaveLength(1);
  });
});

it("fills the region the endpoint names", async () => {
  const user = userEvent.setup();
  panel = localPanel();
  await openSheet();
  await user.click(
    await screen.findByRole("button", { name: "Connect a bucket" }),
  );
  const form = screen.getByRole("form", { name: "Connect a bucket" });
  const endpoint = within(form).getByLabelText("Endpoint");
  const region = within(form).getByLabelText<HTMLInputElement>("Region");
  for (const [url, expected] of [
    ["https://id.r2.cloudflarestorage.com", "auto"],
    ["https://s3.eu-west-2.amazonaws.com", "eu-west-2"],
    ["https://s3.us-west-004.backblazeb2.com", "us-west-004"],
    ["https://s3.amazonaws.com", "us-east-1"],
  ] as const) {
    await user.clear(endpoint);
    await user.type(endpoint, url);
    expect(region.value).toBe(expected);
  }
  await user.clear(region);
  await user.type(region, "mine");
  await user.type(endpoint, "/");
  expect(region.value).toBe("mine");
});

describe("getting originals back", () => {
  it("says why it failed, though the bucket can't be used", async () => {
    const held = heldJob();
    panel = storagePanel({
      files: gone(1),
      job: {
        id: "job-1",
        kind: "storage_restore",
        verify_only: false,
        automatic: false,
      },
    });
    await openSheet();
    await screen.findByRole("button", { name: "Stop" });
    panel = storagePanel({
      files: gone(1),
      secrets_file: "/keys.json",
      status: {
        effective_mode: "local",
        reason: "storage_secrets_not_private",
      },
    });
    await act(async () => {
      held.done(
        snapshot({
          kind: "storage_restore",
          status: "error",
          error_code: "source_released",
        }),
      );
    });
    expect(
      await screen.findByText(/Couldn't get every original back/),
    ).toBeVisible();
    const back = screen.getByRole("button", { name: "Get originals back" });
    expect(back).toBeGated();
    expect(back).toHaveAccessibleDescription(
      "Make the key file private first.",
    );
  });

  it("does not claim success while some are still in the bucket", () => {
    expect(
      storageOutcome(
        { kind: "storage_restore", bucket: "studio", verifyOnly: false },
        snapshot({ status: "ok", result: { remaining: 2 } }),
      ).text,
    ).toBe("2 originals are still only in studio.");
  });
});

it("offers the other bucket when the episode's isn't connected", async () => {
  panel = storagePanel({
    buckets: [{ ...STUDIO_BUCKET, name: "other" }],
    status: {
      effective_mode: "local",
      reason: "storage_profile_missing",
    },
    files: { missing: { count: 2, bytes: 1024 } },
  });
  await openSheet();
  const select = await screen.findByRole("combobox", { name: "Bucket" });
  expect(
    within(select).getByRole("option", { name: "studio (not connected)" }),
  ).toBeInTheDocument();
  expect(screen.queryByText(/can't be found/)).toBeNull();
});

it("says which name to reconnect when originals are only there", async () => {
  const user = userEvent.setup();
  panel = storagePanel({
    buckets: [{ ...STUDIO_BUCKET, name: "other" }],
    status: { effective_mode: "local", reason: "storage_profile_missing" },
  });
  const read = fetch;
  vi.stubGlobal("fetch", async (input: RequestInfo, init?: RequestInit) =>
    input === "/api/project/storage/mode"
      ? new Response(JSON.stringify({ detail: "no" }), {
          status: 409,
          headers: { "X-Sharecut-Error-Code": "storage_released_sources" },
        })
      : read(input, init),
  );
  await openSheet();
  await user.selectOptions(
    await screen.findByRole("combobox", { name: "Bucket" }),
    "other",
  );
  expect(
    await screen.findByText(
      "Some originals are only in studio. Connect it under that name and get them back first.",
    ),
  ).toBeVisible();
});

it("names the name, not the bucket, when the name is taken", async () => {
  const user = userEvent.setup();
  panel = localPanel();
  saveReply = () =>
    new Response(JSON.stringify({ detail: "no" }), {
      status: 409,
      headers: { "X-Sharecut-Error-Code": "storage_profile_exists" },
    });
  await openSheet();
  await user.click(
    await screen.findByRole("button", { name: "Connect a bucket" }),
  );
  const form = screen.getByRole("form", { name: "Connect a bucket" });
  await user.type(within(form).getByLabelText("Endpoint"), "https://nas.test");
  await user.type(within(form).getByLabelText("Bucket"), "shows");
  const name = within(form).getByLabelText("Name");
  await user.clear(name);
  await user.type(name, "backup");
  await user.type(within(form).getByLabelText("Access key ID"), "a");
  await user.type(within(form).getByLabelText("Secret access key"), "b");
  await user.click(within(form).getByRole("button", { name: "Connect" }));
  expect(
    await within(form).findByText(
      "You already have a bucket called backup. Choose another name.",
    ),
  ).toBeVisible();
});

describe("a transfer's progress line", () => {
  it.each([
    ["storage_sync", "Copying 2 of 6 · 1.1 GB of 4.1 GB", "Copying 2 of 6"],
    [
      "storage_restore",
      "Fetching original 1 of 2: a.wav, 1.0 of 4.0 MB",
      "Fetching original 1 of 2: a.wav",
    ],
  ] as const)(
    "shows the bytes of a %s job without announcing them",
    async (kind, message, spoken) => {
      panel = storagePanel({
        files: gone(1),
        job: { id: "job-1", kind, verify_only: false, automatic: false },
      });
      jobs.wait.mockImplementation(
        (_id: string, opts: { onJob: (job: PipelineJobSnapshot) => void }) => {
          opts.onJob(snapshot({ kind, message }));
          return new Promise(() => {});
        },
      );
      const dialog = await openSheet();
      const shown = await within(dialog).findByText(message);
      expect(shown.closest('[role="status"], [aria-live]')).toBeNull();
      expect(
        within(dialog)
          .getAllByRole("status")
          .map((node) => node.textContent),
      ).toContain(spoken);
    },
  );
});

it("says it is switching once the bucket has passed its check", async () => {
  const user = userEvent.setup();
  panel = localPanel();
  const read = fetch;
  vi.stubGlobal("fetch", (input: RequestInfo, init?: RequestInit) =>
    input === "/api/project/storage/mode"
      ? new Promise<Response>(() => {})
      : read(input, init),
  );
  await openSheet();
  await user.click(
    await screen.findByRole("radio", {
      name: "On this computer and in your bucket",
    }),
  );
  const form = screen.getByRole("form", { name: "Connect a bucket" });
  await user.type(within(form).getByLabelText("Endpoint"), "https://nas.test");
  await user.type(within(form).getByLabelText("Bucket"), "nas");
  await user.type(within(form).getByLabelText("Access key ID"), "a");
  await user.type(within(form).getByLabelText("Secret access key"), "b");
  await user.click(within(form).getByRole("button", { name: "Connect" }));
  expect(
    await within(form).findByText("Switching to your bucket…"),
  ).toBeVisible();
  expect(within(form).queryByText("Checking the bucket…")).toBeNull();
});

it("turns Copy now on once the recording room empties", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  try {
    panel = storagePanel({ recording_open: true });
    const dialog = await openSheet();
    const copy = () => within(dialog).getByRole("button", { name: "Copy now" });
    expect(copy()).toBeGated();

    panel = storagePanel();
    await act(() => vi.advanceTimersByTimeAsync(5000));

    expect(copy()).toBeEnabled();
    const reads = storageCalls().length;
    await act(() => vi.advanceTimersByTimeAsync(15_000));
    expect(storageCalls()).toHaveLength(reads);
  } finally {
    vi.useRealTimers();
  }
});

describe("a stored value this version cannot set", () => {
  const bucketChoice = () =>
    screen.findByRole("radio", { name: "On this computer and in your bucket" });
  const unsupported = () =>
    screen.queryByText(/asks for storage this version can't use/);

  it("shows a vault episode on a usable bucket as copying to it", async () => {
    panel = storagePanel({
      files: { cloud_only: { count: 1, bytes: 1024 } },
      status: { stored_mode: "vault", effective_mode: "vault" },
    });
    await openSheet();
    expect(await bucketChoice()).toBeChecked();
    expect(screen.getByRole("region", { name: "Copies" })).toBeVisible();
    expect(
      screen.getByRole("button", { name: "Free up space…" }),
    ).toBeEnabled();
    expect(
      screen.getByRole("button", { name: "Get originals back" }),
    ).not.toBeGated();
    expect(unsupported()).toBeNull();
  });

  it("asks for the missing bucket of a vault episode", async () => {
    panel = storagePanel({
      buckets: [],
      status: {
        stored_mode: "vault",
        effective_mode: "local",
        reason: "storage_profile_missing",
      },
    });
    await openSheet();
    expect(await bucketChoice()).toBeChecked();
    expect(
      screen.getAllByRole("button", { name: "Connect a bucket" }),
    ).toHaveLength(2);
    expect(screen.queryByRole("region", { name: "Copies" })).toBeNull();
    expect(unsupported()).toBeNull();
  });

  it.each(["hybrid", "vault"] as const)(
    "says hosted %s storage can't be used",
    async (stored_mode) => {
      panel = storagePanel({
        status: {
          stored_mode,
          effective_mode: "local",
          target: "hosted",
          byo_profile: null,
          reason: "storage_hosted_unavailable",
        },
      });
      await openSheet();
      expect(await bucketChoice()).not.toBeChecked();
      expect(unsupported()).toBeVisible();
      expect(screen.queryByRole("region", { name: "Copies" })).toBeNull();
      expect(
        screen.queryByRole("button", { name: "Free up space…" }),
      ).toBeNull();
    },
  );
});
