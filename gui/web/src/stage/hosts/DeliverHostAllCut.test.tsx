import { render, screen, waitFor } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";

vi.mock("../../services/offlineQueue/offlineStore", async (importOriginal) => ({
  ...(await importOriginal<
    typeof import("../../services/offlineQueue/offlineStore")
  >()),
  loadHostCommandQueue: async () => [],
  loadHostAttention: async () => ({ pending: 0, conflicts: [] }),
}));

import { clearRegisteredCommands } from "../../commands/execute";
import { registerDawCommands } from "../../commands/register";
import { seedDeliverView } from "../../stages/deliver/deliverWideFixture";
import { useDawStore } from "../../state/dawStore";
import { fakeExportServer } from "../../test/fakeExportServer";
import { minimalProject, sampleTrack } from "../../test/fixtures";
import { stubViewportShell } from "../../test/viewportShell";
import { DeliverStage } from "./DeliverStage";
import { ExportFlowProvider } from "./exportFlow";
import { ShareFlowProvider } from "./shareFlow";

beforeEach(() => {
  fakeExportServer();
  stubViewportShell("desktop");
  clearRegisteredCommands();
  registerDawCommands();
});

function open(emptied: boolean[]) {
  const tracks = emptied.map((timeline_empty, i) => ({
    ...sampleTrack({ id: `t${i}` }),
    has_source_audio: true,
    timeline_empty,
  }));
  useDawStore
    .getState()
    .hydrate(
      "/tmp/ep/episode.sharecut",
      minimalProject({ tracks, timeline_duration_sec: 2 }),
    );
  useDawStore.setState({
    stage: "deliver",
    guestMode: null,
    activityJob: null,
    jobFeedback: new Map(),
  });
  seedDeliverView();
  render(
    <ExportFlowProvider>
      <ShareFlowProvider>
        <DeliverStage />
      </ShareFlowProvider>
    </ExportFlowProvider>,
  );
}

const exportButton = () =>
  screen.getAllByRole("button", { name: "Export" })[0] as HTMLElement;

it("offers no export when everything in the episode is cut", async () => {
  open([true, true]);
  await waitFor(() =>
    expect(exportButton()).toBeGated("Everything is cut. Restore a cut first."),
  );
});

it("still exports when only one track was emptied", async () => {
  open([true, false]);
  await waitFor(() => expect(exportButton()).toBeEnabled());
});
