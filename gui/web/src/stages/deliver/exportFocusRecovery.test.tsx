import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { useDawStore } from "../../state/dawStore";
import { expectNoA11yViolations } from "../../test/a11y";
import { defaultModelsWrapper } from "../../test/renderWithModels";
import { DeliverStage, type DeliverStageProps } from "./DeliverStage";
import {
  CHAPTERS,
  CLEAR_FACTS,
  CLIPS,
  DONE,
  exportedFilesOf,
  FAILED,
  NEVER,
  PART_FILES,
  REQUEST,
  RUNNING,
  SETTINGS,
  TOTAL,
} from "./deliverFixture";
import type { ExportState } from "./deliverLogic";
import { EpisodeFile } from "./EpisodeFile";
import { listenOf } from "./listenFixture";

function stageProps(extra: Partial<DeliverStageProps> = {}): DeliverStageProps {
  return {
    facts: CLEAR_FACTS,
    total: TOTAL,
    initialSettings: SETTINGS,
    initialChapters: CHAPTERS,
    initialClips: CLIPS,
    saveTo: "Field Notes/export",
    exportState: NEVER,
    clock: { time: "0:00", total: "52:00" },
    getPlayheadSec: () => 724,
    listen: listenOf({ url: null }),
    onFix: vi.fn(),
    onExport: vi.fn(),
    onCancel: vi.fn(),
    onChangeFolder: vi.fn(),
    onPlayFrom: vi.fn(),
    onPlayClip: vi.fn(),
    onFindClips: vi.fn(),
    onOpenClipInEdit: vi.fn(),
    exportOptions: {
      onExportAgain: vi.fn(),
    },
    ...extra,
  };
}

function renderStage(extra: Partial<DeliverStageProps> = {}) {
  const all = stageProps(extra);
  const view = render(<DeliverStage {...all} />, {
    wrapper: defaultModelsWrapper,
  });
  return {
    ...view,
    all,
    rerenderStage: (next: Partial<DeliverStageProps>) =>
      act(() => {
        view.rerender(<DeliverStage {...all} {...next} />);
      }),
  };
}

describe("Deliver export keyboard focus recovery", () => {
  it("moves focus from Export to Cancel when running, even after a starting-disabled tick", () => {
    const { rerenderStage } = renderStage();
    const exportBtn = screen.getByRole("button", { name: /^Export$/ });
    exportBtn.focus();
    expect(document.activeElement).toBe(exportBtn);

    rerenderStage({
      exportState: {
        phase: "running",
        progress: null,
        detail: "Starting export…",
        cancelReason:
          "The export is still starting. Cancel once it has started.",
      },
    });
    const stage = document.querySelector(".dv-stage") as HTMLElement;
    expect(document.activeElement).toBe(stage);

    rerenderStage({ exportState: RUNNING });
    const cancelBtn = screen.getByRole("button", { name: "Cancel export" });
    expect(cancelBtn).toBeEnabled();
    expect(document.activeElement).toBe(cancelBtn);
  });

  it.each([
    {
      access: "reveal" as const,
      expectedRole: "button" as const,
      expectedName: "Reveal in folder",
    },
    {
      access: "download" as const,
      expectedRole: "link" as const,
      expectedName: /^Download all /,
    },
  ])(
    "moves focus from Cancel to $expectedName when export finishes ($access)",
    ({ access, expectedRole, expectedName }) => {
      const files = exportedFilesOf(REQUEST, access);
      const { rerenderStage } = renderStage({
        exportState: RUNNING,
        files,
      });
      const cancelBtn = screen.getByRole("button", { name: "Cancel export" });
      cancelBtn.focus();
      expect(document.activeElement).toBe(cancelBtn);

      rerenderStage({ exportState: DONE, files });
      expect(document.activeElement).toBe(
        screen.getByRole(expectedRole, { name: expectedName }),
      );
    },
  );

  it("moves focus from Cancel to Export when export finishes without an after primary", () => {
    const { rerenderStage } = renderStage({
      exportState: RUNNING,
    });
    const cancelBtn = screen.getByRole("button", { name: "Cancel export" });
    cancelBtn.focus();

    rerenderStage({ exportState: DONE });
    expect(document.activeElement).toBe(
      screen.getByRole("button", { name: /^Export$/ }),
    );
  });

  it("keeps focus in Export foot from Cancel to Try again to export (even with Episode file open) and runs onExportAgain", async () => {
    const user = userEvent.setup();
    const onExport = vi.fn();
    const onExportAgain = vi.fn();
    const { rerenderStage } = renderStage({
      exportState: RUNNING,
      onExport,
      exportOptions: { onExportAgain },
    });
    const exportFoot = screen.getByRole("region", { name: "Export" });
    const cancelBtn = screen.getByRole("button", { name: "Cancel export" });
    cancelBtn.focus();

    rerenderStage({ exportState: FAILED });
    const retryBtn = screen.getByRole("button", {
      name: "Try again to export",
    });
    expect(document.activeElement).toBe(retryBtn);
    expect(exportFoot.contains(retryBtn)).toBe(true);

    await user.click(retryBtn);
    expect(onExportAgain).toHaveBeenCalledOnce();
    expect(onExport).toHaveBeenCalledOnce();

    rerenderStage({ exportState: RUNNING });
    expect(document.activeElement).toBe(
      screen.getByRole("button", { name: "Cancel export" }),
    );
  });

  it("moves focus from Cancel to Try again to export when another bench is open", () => {
    const prev = useDawStore.getState().deliverView;
    try {
      const { rerenderStage } = renderStage({ exportState: RUNNING });
      act(() => useDawStore.getState().setDeliverView({ open: "chapters" }));
      const cancelBtn = screen.getByRole("button", { name: "Cancel export" });
      cancelBtn.focus();

      rerenderStage({ exportState: FAILED });
      const footRetry = screen.getByRole("button", {
        name: "Try again to export",
      });
      expect(document.activeElement).toBe(footRetry);
      expect(
        screen.getByRole("region", { name: "Export" }).contains(footRetry),
      ).toBe(true);
    } finally {
      act(() => useDawStore.getState().setDeliverView(prev));
    }
  });

  it("keeps focus in Export foot (Export / Reveal in folder) when cancelled", () => {
    const cancelled: ExportState = {
      phase: "cancelled",
      detail: "Export cancelled.",
    };
    const withFiles = renderStage({
      exportState: RUNNING,
      files: exportedFilesOf(REQUEST, "reveal"),
    });
    screen.getByRole("button", { name: "Cancel export" }).focus();
    withFiles.rerenderStage({ exportState: DONE });
    const revealBtn = screen.getByRole("button", {
      name: "Reveal in folder",
    });
    expect(document.activeElement).toBe(revealBtn);
    expect(
      screen.getByRole("region", { name: "Export" }).contains(revealBtn),
    ).toBe(true);
    withFiles.unmount();

    const noFiles = renderStage({
      exportState: RUNNING,
      exportOptions: undefined,
    });
    screen.getByRole("button", { name: "Cancel export" }).focus();
    noFiles.rerenderStage({ exportState: cancelled });
    const exportBtn = screen.getByRole("button", { name: /^Export$/ });
    expect(document.activeElement).toBe(exportBtn);
    expect(
      screen.getByRole("region", { name: "Export" }).contains(exportBtn),
    ).toBe(true);
  });

  it("renders one ExportButton in the phone dock and recovers focus across Export -> Cancel -> Reveal", () => {
    const files = exportedFilesOf(REQUEST, "reveal");
    const { container, rerenderStage } = renderStage({
      layout: "phone",
      files,
    });
    expect(container.querySelectorAll(".dv-export")).toHaveLength(1);
    expect(container.querySelector(".dv-dock .dv-export")).not.toBeNull();

    const exportBtn = screen.getByRole("button", { name: /^Export$/ });
    exportBtn.focus();
    rerenderStage({ exportState: RUNNING, files });
    expect(document.activeElement).toBe(
      screen.getByRole("button", { name: "Cancel export" }),
    );

    rerenderStage({ exportState: DONE, files });
    expect(document.activeElement).toBe(
      screen.getByRole("button", { name: "Reveal in folder" }),
    );
  });

  it("uses uppercase MP3 in the Parts large-file note and passes axe", async () => {
    const { container } = render(
      <EpisodeFile
        settings={SETTINGS}
        total={TOTAL}
        exportState={DONE}
        files={{
          access: "download",
          files: PART_FILES,
          archive: null,
        }}
        hasTranscriptSection={false}
        onSettings={() => {}}
        onExport={() => {}}
      />,
    );
    expect(
      screen.getByText("A Part is large. Use Wi-Fi, or choose the MP3."),
    ).toBeVisible();
    await expectNoA11yViolations(container);
  });
});
