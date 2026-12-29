import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { describe, expect, it, vi } from "vitest";
import preview from "../../../.storybook/preview";
import type { DeliverExportStatus } from "../../api";
import { expectNoA11yViolations } from "../../test/a11y";
import {
  DONE,
  exportedFilesOf,
  FAILED,
  NEVER,
  PART_FILES,
  REQUEST,
  RUNNING,
  SETTINGS,
  STALE,
  TOTAL,
} from "./deliverFixture";
import type { EpisodeSettings, ExportState } from "./deliverLogic";
import { EpisodeFile } from "./EpisodeFile";
import * as storyModule from "./EpisodeFile.stories";

it.each([{ remaining: [] }, { remaining: ["mp3"] }])(
  "keeps a missing choice removable before exporting remaining $remaining",
  async ({ remaining }) => {
    const onExport = vi.fn();
    function Controlled() {
      const [settings, setSettings] = useState<EpisodeSettings>({
        ...SETTINGS,
        formats: ["opus", ...remaining],
      });
      return (
        <EpisodeFile
          settings={settings}
          total={TOTAL}
          exportState={NEVER}
          hasTranscriptSection={false}
          onSettings={setSettings}
          onExport={onExport}
          options={{
            formats: [{ id: "mp3", label: "MP3", bytesPerSecond: 16000 }],
            wavAlwaysWritten: true,
            range: false,
          }}
        />
      );
    }
    const { container } = render(<Controlled />);
    const missing = screen.getByRole("button", { name: "OPUS · unavailable" });
    expect(missing).toHaveAttribute("aria-pressed", "true");
    expect(missing).toHaveTextContent(/^OPUS · unavailable$/);
    expect(missing).toBeEnabled();
    expect(screen.getByRole("button", { name: "Export" })).toBeGated();
    expect(
      screen.getByText("Remove unavailable formats before exporting."),
    ).toBeVisible();
    await expectNoA11yViolations(container);
    await userEvent.click(missing);
    expect(
      screen.queryByRole("button", { name: "OPUS · unavailable" }),
    ).toBeNull();
    expect(screen.getByRole("button", { name: /^MP3/ })).toHaveAttribute(
      "aria-pressed",
      String(remaining.length > 0),
    );
    await userEvent.click(screen.getByRole("button", { name: "Export" }));
    expect(onExport).toHaveBeenCalledTimes(1);
  },
);

const renderAfter = (
  state: ExportState,
  access: "reveal" | "download",
  extra: {
    onReveal?: () => void;
    onStarted?: () => void;
    pendingCuts?: number;
    folder?: string | null;
    currency?: DeliverExportStatus["currency"];
  } = {},
) =>
  render(
    <EpisodeFile
      settings={SETTINGS}
      total={TOTAL}
      exportState={state}
      files={{
        ...exportedFilesOf(REQUEST, access),
        onReveal: extra.onReveal,
        onStarted: extra.onStarted,
        folder: extra.folder,
      }}
      pendingCuts={extra.pendingCuts}
      exportStatus={
        extra.currency
          ? {
              exporting: false,
              marker_only_exporting: false,
              currency: extra.currency,
            }
          : null
      }
      hasTranscriptSection={false}
      onSettings={() => {}}
      onExport={() => {}}
    />,
  );

it("makes Reveal in folder the primary after an export and keeps Export as a quiet again", async () => {
  const onReveal = vi.fn();
  renderAfter(DONE, "reveal", { onReveal });
  const reveal = screen.getByRole("button", { name: "Reveal in folder" });
  expect(reveal).toHaveClass("primary");
  const again = screen.getByRole("button", { name: "Export again" });
  expect(again).not.toHaveClass("primary");
  await userEvent.click(reveal);
  expect(onReveal).toHaveBeenCalledTimes(1);
  expect(onReveal.mock.calls[0]?.[0]).toMatchObject({ kind: "audio" });
});

it.each([
  { access: "download", role: "link", name: /^Download all/ },
  { access: "reveal", role: "button", name: "Reveal in folder" },
] as const)(
  "offers $access after a reload while the export is current",
  ({ access, role, name }) => {
    renderAfter(NEVER, access, { currency: "current" });
    expect(screen.getByRole(role, { name })).toHaveClass("primary");
    expect(
      screen.getByRole("button", { name: "Export again" }),
    ).not.toHaveClass("primary");
  },
);

it.each(["edited", "needs_redoing", "unrecorded", "none"] as const)(
  "offers no download after a reload while the export is %s",
  (currency) => {
    renderAfter(NEVER, "download", { currency });
    expect(screen.queryByRole("link", { name: /^Download all/ })).toBeNull();
    expect(screen.getByRole("button", { name: "Export" })).toHaveClass(
      "primary",
    );
  },
);

it("keeps the file primary while an export runs again", () => {
  renderAfter(RUNNING, "reveal");
  expect(screen.getByRole("button", { name: "Reveal in folder" })).toHaveClass(
    "primary",
  );
  expect(screen.getByRole("button", { name: "Export again" })).toBeGated();
});

it("makes Download all the primary after a browser export and downloads the archive", async () => {
  const onStarted = vi.fn();
  renderAfter(DONE, "download", { onStarted });
  const link = screen.getByRole("link", { name: /^Download all 3 files/ });
  expect(link).toHaveClass("primary");
  expect(link).toHaveAttribute("download", "field-notes-export.zip");
  await userEvent.click(link);
  expect(onStarted).toHaveBeenCalledTimes(1);
  expect(screen.getByRole("button", { name: "Export again" })).not.toHaveClass(
    "primary",
  );
  expect(
    screen.getAllByRole("link", { name: /^Download field-notes/ }).length,
  ).toBeGreaterThan(1);
});

it("keeps Export the primary when the export is stale or never ran", () => {
  const { unmount } = renderAfter(STALE, "reveal");
  expect(screen.getByRole("button", { name: "Export" })).toHaveClass("primary");
  expect(screen.queryByRole("button", { name: "Reveal in folder" })).toBeNull();
  unmount();
  render(
    <EpisodeFile
      settings={SETTINGS}
      total={TOTAL}
      exportState={NEVER}
      hasTranscriptSection={false}
      onSettings={() => {}}
      onExport={() => {}}
    />,
  );
  expect(screen.getByRole("button", { name: "Export" })).toHaveClass("primary");
});

const BOUNCE = {
  id: "bounces/field-notes_0-3.wav",
  name: "field-notes_0-3.wav",
  kind: "bounce" as const,
  label: "Unmastered export",
  bytes: 1_200_000,
  current: true,
};

const renderWithBounce = (
  access: "reveal" | "download",
  withBounce: boolean,
  onReveal?: () => void,
) => {
  const base = exportedFilesOf(REQUEST, access);
  render(
    <EpisodeFile
      settings={SETTINGS}
      total={TOTAL}
      exportState={DONE}
      files={{
        ...base,
        onReveal,
        files: withBounce
          ? [
              ...base.files,
              {
                ...BOUNCE,
                href: access === "download" ? `#${BOUNCE.id}` : undefined,
              },
            ]
          : base.files,
      }}
      hasTranscriptSection={false}
      onSettings={() => {}}
      onExport={() => {}}
    />,
  );
};

it("lists a selection export under its own group with Download in the browser", () => {
  renderWithBounce("download", true);
  const group = screen
    .getByRole("heading", { name: "Exports of a selection" })
    .closest(".dv-file-group") as HTMLElement;
  expect(within(group).getByText("Unmastered export")).toBeVisible();
  expect(
    within(group).getByRole("link", { name: /^Download field-notes_0-3\.wav/ }),
  ).toHaveAttribute("download");
});

it("reveals a selection export in the desktop app", async () => {
  const onReveal = vi.fn();
  renderWithBounce("reveal", true, onReveal);
  await userEvent.click(
    screen.getByRole("button", { name: /^Reveal field-notes_0-3\.wav/ }),
  );
  expect(onReveal.mock.calls[0]?.[0]).toMatchObject({ kind: "bounce" });
});

it("shows no selection group when nothing was exported from a selection", () => {
  renderWithBounce("download", false);
  expect(
    screen.queryByRole("heading", { name: "Exports of a selection" }),
  ).toBeNull();
});

it.each([
  [2, "2 pending cuts are not in this export"],
  [1, "1 pending cut is not in this export"],
])(
  "names the %i undecided cuts missing beside the exported files",
  (n, text) => {
    renderAfter(DONE, "reveal", { pendingCuts: n });
    expect(screen.getByText(text)).toHaveClass("dv-note");
  },
);

it("says it for browser downloads too", () => {
  renderAfter(DONE, "download", { pendingCuts: 2 });
  expect(
    screen.getByText("2 pending cuts are not in this export"),
  ).toBeVisible();
});

it("says it beside files that are out of date too", () => {
  renderAfter(STALE, "reveal", { pendingCuts: 3 });
  expect(
    screen.getByText("3 pending cuts are not in this export"),
  ).toBeVisible();
});

it("says it beside exported files found on disk when no export ran this session", () => {
  render(
    <EpisodeFile
      settings={SETTINGS}
      total={TOTAL}
      exportState={NEVER}
      files={exportedFilesOf(REQUEST, "reveal")}
      pendingCuts={2}
      hasTranscriptSection={false}
      onSettings={() => {}}
      onExport={() => {}}
    />,
  );
  expect(
    screen.getByText("2 pending cuts are not in this export"),
  ).toBeVisible();
});

it.each([
  ["running", RUNNING],
  ["failed", FAILED],
])("stays quiet while the export is %s", (_name, state) => {
  renderAfter(state, "reveal", { pendingCuts: 2 });
  expect(screen.queryByText(/not in this export/)).toBeNull();
});

it("stays quiet with no pending cuts or no exported files", () => {
  const { unmount } = renderAfter(DONE, "reveal", { pendingCuts: 0 });
  expect(screen.queryByText(/not in this export/)).toBeNull();
  unmount();
  render(
    <EpisodeFile
      settings={SETTINGS}
      total={TOTAL}
      exportState={NEVER}
      pendingCuts={2}
      hasTranscriptSection={false}
      onSettings={() => {}}
      onExport={() => {}}
    />,
  );
  expect(screen.queryByText(/not in this export/)).toBeNull();
});

const FOLDER = "Field Notes/export";

it("says where the files are under the exported files in the desktop app", () => {
  renderAfter(DONE, "reveal", { folder: FOLDER });
  const line = screen.getByText(/^Saved in/);
  expect(line).toHaveTextContent(`Saved in ${FOLDER}`);
  const lastFile = screen.getAllByText(/field-notes\.|\.wav/).at(-1) as Node;
  expect(
    lastFile.compareDocumentPosition(line) & Node.DOCUMENT_POSITION_FOLLOWING,
  ).toBeTruthy();
});

it("says where the files are under Previously exported files after a failed export", () => {
  renderAfter(FAILED, "reveal", { folder: FOLDER });
  const heading = screen.getByRole("heading", {
    name: "Previously exported files",
  });
  const line = screen.getByText(/^Saved in/);
  expect(line).toHaveTextContent(`Saved in ${FOLDER}`);
  expect(
    heading.compareDocumentPosition(line) & Node.DOCUMENT_POSITION_FOLLOWING,
  ).toBeTruthy();
});

it("names no folder in a browser", () => {
  renderAfter(DONE, "download", { folder: null });
  expect(screen.queryByText(/Saved in/)).toBeNull();
});

it("names no folder when no episode files are listed", () => {
  render(
    <EpisodeFile
      settings={SETTINGS}
      total={TOTAL}
      exportState={NEVER}
      files={{ access: "reveal", files: [], archive: null, folder: FOLDER }}
      hasTranscriptSection={false}
      onSettings={() => {}}
      onExport={() => {}}
    />,
  );
  expect(screen.queryByText(/Saved in/)).toBeNull();
});

it("names no folder when only saved clips are listed", () => {
  const clip = {
    id: "clips/cold-open_c1.wav",
    name: "cold-open_c1.wav",
    kind: "audio" as const,
    label: "Clip",
    bytes: 1000,
    current: true,
  };
  render(
    <EpisodeFile
      settings={SETTINGS}
      total={TOTAL}
      exportState={NEVER}
      files={{ access: "reveal", files: [clip], archive: null, folder: FOLDER }}
      pendingCuts={2}
      hasTranscriptSection={false}
      onSettings={() => {}}
      onExport={() => {}}
    />,
  );
  expect(screen.queryByText(/Saved in/)).toBeNull();
  expect(screen.queryByText(/pending cut/)).toBeNull();
});

it("names no folder beside a named target export's files", () => {
  const rows = { ...exportedFilesOf(REQUEST, "reveal"), folder: FOLDER };
  render(
    <EpisodeFile
      settings={SETTINGS}
      total={TOTAL}
      exportState={DONE}
      files={rows}
      namedFiles={{ label: "Spotify files", state: "ready", rows }}
      hasTranscriptSection={false}
      onSettings={() => {}}
      onExport={() => {}}
    />,
  );
  expect(screen.queryByText(/Saved in/)).toBeNull();
});

it("lists Parts in their own groups after the episode files and before the exports of a selection", () => {
  const base = exportedFilesOf(REQUEST, "reveal");
  const bounce = {
    id: "bounces/range.wav",
    name: "range.wav",
    kind: "bounce" as const,
    label: "Unmastered export",
    bytes: 10,
    current: true,
  };
  render(
    <EpisodeFile
      settings={SETTINGS}
      total={TOTAL}
      exportState={DONE}
      files={{ ...base, files: [...PART_FILES, ...base.files, bounce] }}
      hasTranscriptSection={false}
      onSettings={() => {}}
      onExport={() => {}}
    />,
  );
  const parts = screen.getByRole("group", { name: "Parts" });
  const episode = screen.getAllByRole("listitem")[0]!;
  const bounces = screen.getByRole("heading", {
    name: "Exports of a selection",
  });
  expect(
    episode.compareDocumentPosition(parts) & Node.DOCUMENT_POSITION_FOLLOWING,
  ).toBeTruthy();
  expect(
    parts.compareDocumentPosition(bounces) & Node.DOCUMENT_POSITION_FOLLOWING,
  ).toBeTruthy();
  expect(
    within(parts).getByRole("group", { name: "Part 1 · 12:00–24:30" }),
  ).toBeVisible();
  expect(within(parts).getAllByRole("listitem")).toHaveLength(4);
  expect(
    screen.getByRole("button", { name: "Reveal in folder" }),
  ).toBeVisible();
  expect(screen.getByRole("button", { name: "Export again" })).toBeVisible();
});

it("shows no Parts group without Part files", () => {
  renderAfter(DONE, "reveal");
  expect(screen.queryByRole("group", { name: "Parts" })).toBeNull();
});

it("keeps Export the primary and names the folder when only Parts exist after an export", () => {
  render(
    <EpisodeFile
      settings={SETTINGS}
      total={TOTAL}
      exportState={DONE}
      files={{
        access: "reveal",
        files: PART_FILES,
        archive: null,
        folder: "Field Notes/export",
      }}
      hasTranscriptSection={false}
      onSettings={() => {}}
      onExport={() => {}}
    />,
  );
  expect(screen.getByRole("button", { name: "Export" })).toHaveClass("primary");
  expect(screen.queryByRole("button", { name: "Reveal in folder" })).toBeNull();
  expect(screen.getByRole("group", { name: "Parts" })).toBeVisible();
  expect(screen.getByText("Field Notes/export")).toBeVisible();
});

setProjectAnnotations(preview);
const composed = composeStories(storyModule);

async function runStory(Story: {
  run: (options: { canvasElement: HTMLElement }) => Promise<void>;
}) {
  const canvasElement = document.body.appendChild(
    document.createElement("div"),
  );
  await Story.run({ canvasElement });
  return canvasElement;
}

describe("EpisodeFile stories", () => {
  it("offers the project's formats and says when loudness drops the captions", async () => {
    const view = within(await runStory(composed.WithProjectFormats));
    expect(view.getByRole("button", { name: "WAV" })).toBeGated();
    expect(view.getByRole("button", { name: /^M4A/ })).toBeVisible();
    const pick = async (name: RegExp | string) => {
      await userEvent.click(
        view.getByRole("button", { name: "Change loudness" }),
      );
      const group = within(view.getByRole("radiogroup", { name: "Loudness" }));
      await userEvent.click(group.getByRole("radio", { name }));
    };
    await pick(/^Broadcast/);
    expect(view.getByText("This export includes audio only.")).toBeVisible();
    await pick("Project default");
    expect(view.queryByRole("radiogroup", { name: "Loudness" })).toBeNull();
    expect(view.queryByRole("group", { name: "Range" })).toBeNull();
  });
});
