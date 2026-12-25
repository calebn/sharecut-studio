import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const desktop = vi.hoisted(() => ({ tauri: false }));
vi.mock("@tauri-apps/api/core", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@tauri-apps/api/core")>()),
  isTauri: () => desktop.tauri,
}));

vi.mock("../../services/offlineQueue/offlineStore", async (importOriginal) => ({
  ...(await importOriginal<
    typeof import("../../services/offlineQueue/offlineStore")
  >()),
  loadHostCommandQueue: async () => [],
  loadHostAttention: async () => ({ pending: 0, conflicts: [] }),
}));

import { clearRegisteredCommands, execute } from "../../commands/execute";
import { registerDawCommands } from "../../commands/register";
import {
  bench,
  foot,
  outputRow,
  seedDeliverView,
} from "../../stages/deliver/deliverWideFixture";
import { useDawStore } from "../../state/dawStore";
import { deferred } from "../../test/deferred";
import {
  EXPORT_MODEL_NEEDED,
  EXPORT_STARTED,
  fakeExportServer,
} from "../../test/fakeExportServer";
import { minimalProject, sampleTrack } from "../../test/fixtures";
import {
  modelStatus,
  registryRows,
  renderWithModels,
} from "../../test/renderWithModels";
import { stubViewportShell } from "../../test/viewportShell";
import { readDeliverOutput, writeDeliverOutput } from "../../utils/stagePref";
import { DeliverStage } from "./DeliverStage";
import { ExportFlowProvider } from "./exportFlow";
import { ShareFlowProvider } from "./shareFlow";

const PATH = "/tmp/ep/episode.sharecut";

let server: ReturnType<typeof fakeExportServer>;

function Stages() {
  const stage = useDawStore((s) => s.stage);
  return stage === "deliver" ? <DeliverStage /> : <p>another stage</p>;
}

function Host() {
  return (
    <ExportFlowProvider>
      <ShareFlowProvider>
        <Stages />
      </ShareFlowProvider>
    </ExportFlowProvider>
  );
}

const footExport = () => foot().getByRole("button", { name: "Export" });

async function ready() {
  await waitFor(() => expect(footExport()).toBeEnabled());
}

function asHost() {
  useDawStore
    .getState()
    .hydrate(PATH, minimalProject({ tracks: [sampleTrack()] }));
  useDawStore.setState({ stage: "deliver", guestMode: null });
}

beforeEach(() => {
  localStorage.clear();
  desktop.tauri = false;
  server = fakeExportServer();
  stubViewportShell("desktop");
  clearRegisteredCommands();
  registerDawCommands();
  useDawStore.setState({ activityJob: null, jobFeedback: new Map() });
  asHost();
  seedDeliverView();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("the Episode row while the export folder loads", () => {
  it("never reads Never exported, and the default waits for the settled rows", async () => {
    useDawStore.getState().setDeliverView({ open: null });
    server.lastExportedAt = new Date(
      Date.now() - 2 * 3600 * 1000,
    ).toISOString();
    server.files = [
      {
        id: "ep.mp3",
        name: "ep.mp3",
        kind: "audio",
        label: "Listening file",
        bytes: 5_000_000,
        current: true,
      },
    ];
    const listing = deferred();
    server.holdFiles = listing.promise;
    render(<Host />);
    await waitFor(() => expect(server.fileRequests.length).toBeGreaterThan(0));
    const rail = screen.getByRole("navigation", { name: "Deliver outputs" });
    // The row says "Checking export settings" until those have loaded too.
    await within(rail).findByText("Checking the last export");
    expect(within(rail).queryByText(/Never exported/)).toBeNull();
    expect(useDawStore.getState().deliverView.open).toBeNull();
    server.holdFiles = null;
    listing.resolve();
    await within(rail).findByText(/^Exported /);
    await waitFor(() =>
      expect(useDawStore.getState().deliverView.open).not.toBeNull(),
    );
    const next = within(rail).queryByText("Next")?.closest("[data-output-row]");
    expect(useDawStore.getState().deliverView.open).toBe(
      next?.getAttribute("data-output-row") ?? "episode",
    );
  });
});

describe("Export opens the Episode bench", () => {
  it("opens Episode from the foot, keeps focus there and writes no stored pick", async () => {
    writeDeliverOutput(PATH, "chapters");
    seedDeliverView("chapters");
    render(<Host />);
    await ready();
    expect(bench().getByRole("heading", { name: "Chapters" })).toBeVisible();
    await userEvent.click(footExport());
    await waitFor(() => expect(server.exportRequests).toHaveLength(1));
    expect(useDawStore.getState().deliverView.open).toBe("episode");
    expect(
      await bench().findByRole("heading", { name: "Episode file" }),
    ).toBeVisible();
    expect(
      screen
        .getByRole("region", { name: "Export" })
        .contains(document.activeElement),
    ).toBe(true);
    expect(readDeliverOutput(PATH)).toBe("chapters");
  });

  it("shows the Model need row and takes focus when the export needs a model", async () => {
    seedDeliverView("chapters");
    renderWithModels(<Host />, { status: modelStatus(registryRows()) });
    await ready();
    await userEvent.click(footExport());
    await waitFor(() => expect(server.exportRequests).toHaveLength(1));
    await act(async () => server.settle(EXPORT_MODEL_NEEDED));
    expect(await bench().findByText("Needs noise reduction")).toBeVisible();
    await waitFor(() =>
      expect(
        bench()
          .getByRole("button", { name: "Get noise reduction" })
          .closest("section, div"),
      ).toContainElement(document.activeElement as HTMLElement),
    );
  });

  it("shows the failed cause with Try again, and the cancelled row with Export again", async () => {
    seedDeliverView("chapters");
    render(<Host />);
    await ready();
    await userEvent.click(footExport());
    await waitFor(() => expect(server.exportRequests).toHaveLength(1));
    await act(async () =>
      server.settle({
        ...EXPORT_STARTED,
        status: "error",
        error: "ffmpeg exited 1",
      }),
    );
    expect(await bench().findByText("ffmpeg exited 1")).toBeVisible();
    expect(bench().getByRole("button", { name: "Try again" })).toBeVisible();
  });

  it("shows the cancelled row with Export again", async () => {
    seedDeliverView("chapters");
    render(<Host />);
    await ready();
    await userEvent.click(footExport());
    await waitFor(() => expect(server.exportRequests).toHaveLength(1));
    await act(async () =>
      server.settle({ ...EXPORT_STARTED, status: "cancelled" }),
    );
    expect(await bench().findByText("Export cancelled")).toBeVisible();
    expect(bench().getByRole("button", { name: "Export again" })).toBeVisible();
  });

  it("opens the bench and focuses the row at once when Mod+E comes from elsewhere, with settings pending", async () => {
    server.holdConfig = new Promise(() => undefined);
    seedDeliverView("chapters");
    useDawStore.setState({ stage: "edit" });
    expect(await execute("export.deliverables", {})).toEqual({ status: "ok" });
    render(<Host />);
    await waitFor(() => expect(outputRow("episode")).toHaveFocus());
    expect(useDawStore.getState().deliverView.open).toBe("episode");
    expect(server.exportRequests).toEqual([]);
  });

  it("does not move focus on a later Mod+E after a request was dropped unserved", async () => {
    const config = deferred();
    server.holdConfig = config.promise;
    seedDeliverView("chapters");
    useDawStore.setState({ stage: "edit" });
    await execute("export.deliverables", {});
    render(<Host />);
    await waitFor(() => expect(outputRow("episode")).toHaveFocus());
    act(() => useDawStore.getState().setExportRequested(false));
    server.holdConfig = null;
    config.resolve();
    await ready();
    const chip = screen.getByRole("button", { name: /^FLAC/ });
    chip.focus();
    expect(await execute("export.deliverables", {})).toEqual({ status: "ok" });
    await waitFor(() => expect(server.exportRequests).toHaveLength(1));
    expect(chip).toHaveFocus();
  });
});
