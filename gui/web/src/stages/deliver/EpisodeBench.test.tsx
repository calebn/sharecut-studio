import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createRef } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { useDawStore } from "../../state/dawStore";
import { expectNoA11yViolations } from "../../test/a11y";
import { DeliverSection } from "./DeliverSection";
import { DeliverBenchHeading } from "./deliverBenchHeading";
import {
  DONE,
  exportedFilesOf,
  FAILED,
  REQUEST,
  RUNNING,
  SETTINGS,
  TOTAL,
} from "./deliverFixture";
import type { ExportState } from "./deliverLogic";
import { EpisodeBench } from "./EpisodeBench";
import { EpisodeFile } from "./EpisodeFile";

const initialView = useDawStore.getState().deliverView;

beforeEach(() => {
  useDawStore.setState({ deliverView: initialView });
});

describe("DeliverSection bench heading", () => {
  it("keeps its plain h2 outside a bench", () => {
    render(<DeliverSection title="Chapters">body</DeliverSection>);
    const heading = screen.getByRole("heading", { level: 2, name: "Chapters" });
    expect(heading).not.toHaveAttribute("tabindex");
  });

  it("gives the bench its own h2 and steps nested sections down", () => {
    const bench = createRef<HTMLHeadingElement>();
    const own = createRef<HTMLHeadingElement>();
    render(
      <DeliverBenchHeading.Provider
        value={{ level: 2, ref: bench, title: "Show notes and feed" }}
      >
        <DeliverSection title="Podcast listing" headingRef={own}>
          <DeliverSection title="Transcript">inner</DeliverSection>
        </DeliverSection>
      </DeliverBenchHeading.Provider>,
    );
    const heading = screen.getByRole("heading", {
      level: 2,
      name: "Show notes and feed",
    });
    expect(heading).toHaveAttribute("tabindex", "-1");
    expect(bench.current).toBe(heading);
    expect(own.current).toBe(heading);
    expect(
      screen.getByRole("heading", { level: 3, name: "Transcript" }),
    ).not.toHaveAttribute("tabindex");
    expect(
      screen.queryByRole("heading", { name: "Podcast listing" }),
    ).toBeNull();
  });
});

const episodeProps = (exportState: ExportState) => ({
  settings: SETTINGS,
  total: TOTAL,
  exportState,
  files: exportedFilesOf(REQUEST),
  hasTranscriptSection: true,
  onSettings: vi.fn(),
  onExport: vi.fn(),
  onCancel: vi.fn(),
  options: { onExportAgain: vi.fn() },
});

describe("EpisodeFile in foot mode", () => {
  it("leaves Export and Cancel to the foot", () => {
    render(<EpisodeFile {...episodeProps(RUNNING)} foot />);
    expect(screen.queryByRole("button", { name: /^Export/ })).toBeNull();
    expect(screen.queryByRole("button", { name: /Cancel/ })).toBeNull();
    expect(screen.queryByRole("progressbar")).toBeNull();
    expect(screen.getByText(/You can leave this page/)).toBeVisible();
  });

  it("keeps the failure as the bench's cause line", () => {
    render(<EpisodeFile {...episodeProps(FAILED)} foot />);
    expect(screen.getByText("Export failed")).toBeVisible();
    expect(screen.queryByRole("button", { name: /^Export$/ })).toBeNull();
  });
});

describe("EpisodeBench", () => {
  function bench() {
    return (
      <DeliverBenchHeading.Provider value={{ level: 2, ref: createRef() }}>
        <EpisodeBench
          episode={episodeProps(DONE)}
          lastExport={{
            files: {
              ...exportedFilesOf(REQUEST),
              lastExportedAt: "2026-12-08T10:00:00Z",
            },
            nowMs: Date.parse("2026-12-08T12:00:00Z"),
          }}
          transcript={<DeliverSection title="Transcript">words</DeliverSection>}
          dawSession={
            <DeliverSection title="Editable DAW session">daw</DeliverSection>
          }
        />
      </DeliverBenchHeading.Provider>
    );
  }

  it("folds Transcript and the DAW session into rows kept in the store", async () => {
    const view = render(bench());
    expect(
      screen.getByRole("heading", { level: 2, name: "Episode file" }),
    ).toBeVisible();
    const transcript = screen.getByRole("button", { name: "Transcript" });
    expect(transcript).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByText("words")).toBeNull();
    await userEvent.click(transcript);
    expect(useDawStore.getState().deliverView.expanded).toEqual({
      transcript: true,
      daw: false,
    });
    expect(
      screen.getByRole("heading", { level: 3, name: "Transcript" }),
    ).toBeVisible();
    view.unmount();
    render(bench());
    expect(screen.getByRole("button", { name: "Transcript" })).toHaveAttribute(
      "aria-expanded",
      "true",
    );
    expect(
      screen.getByRole("button", { name: /Editable DAW session/ }),
    ).toHaveAttribute("aria-expanded", "false");
  });

  it("shows Last export as part of the Episode file, with no Export", async () => {
    const { container } = render(bench());
    const section = screen
      .getByRole("heading", { level: 2, name: "Episode file" })
      .closest("section") as HTMLElement;
    expect(
      within(section).getByRole("heading", { level: 3, name: "Last export" }),
    ).toBeVisible();
    expect(screen.queryByRole("button", { name: /^Export/ })).toBeNull();
    await expectNoA11yViolations(container);
  });
});
