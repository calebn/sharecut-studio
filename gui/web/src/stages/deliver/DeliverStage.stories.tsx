import type { Meta, StoryObj } from "@storybook/react-vite";
import { useState } from "react";
import { expect, fn, userEvent, within } from "storybook/test";
import { useDawStore } from "../../state/dawStore";
import {
  isolatedStoryParameters,
  viewportStoryParameters,
} from "../../storybook/storyLayout";
import { playInCanvas } from "../../storybook/storyPlay";
import { withModels } from "../../test/modelsStory";
import type { OutputId } from "../../types/stage";
import { isApplePlatform } from "../../utils/platform";
import { DeliverStage, type DeliverStageProps } from "./DeliverStage";
import {
  CHAPTERS,
  CLEAR_FACTS,
  CLIPS,
  DONE,
  exportedFilesOf,
  exportedState,
  FAILED,
  LINK,
  MEASURED_FACTS,
  NEEDS_MODEL,
  NEVER,
  OPEN_FACTS,
  PENDING_FACTS,
  REQUEST,
  RUNNING,
  SETTINGS,
  STALE,
  TOTAL,
} from "./deliverFixture";
import { type ListenFixture, listenOf } from "./listenFixture";

const MOD_E = isApplePlatform() ? "{Meta>}e{/Meta}" : "{Control>}e{/Control}";
const REOPENED_NOW_MS = Date.parse("2026-06-01T14:00:00Z");
const REOPENED_AT_ISO = "2026-06-01T12:00:00Z";
const FRESH_VIEW = useDawStore.getState().deliverView;

/** The stage's props, and the plain fields the host's Listen link row is built from. */
type StoryArgs = DeliverStageProps & {
  link?: ListenFixture;
  onRefreshMix?: () => void;
  open?: OutputId;
};

function Live({ link, onRefreshMix, open = "episode", ...props }: StoryArgs) {
  useState(() =>
    useDawStore.setState({
      deliverView: { ...FRESH_VIEW, open },
    }),
  );
  const [exportState, setExportState] = useState(props.exportState);
  const [files, setFiles] = useState(props.files);
  const [copy, setCopy] = useState<"idle" | "copied">("idle");
  const [url, setUrl] = useState(link?.url ?? null);
  return (
    <DeliverStage
      {...props}
      exportState={exportState}
      files={files}
      listen={listenOf({
        ...link,
        url,
        copyState: copy,
        onRefreshMix,
        onCopy: () => {
          setUrl(LINK);
          setCopy("copied");
        },
      })}
      onExport={(request) => {
        props.onExport(request);
        setExportState(exportedState(request));
        setFiles(exportedFilesOf(request, props.files?.access ?? "reveal"));
      }}
    />
  );
}

const meta: Meta<StoryArgs> = {
  title: "Stages/Deliver/Deliver",
  component: DeliverStage,
  tags: ["autodocs"],
  render: (args) => <Live {...args} />,
  decorators: [
    (Story) => (
      <div style={{ blockSize: "100dvh" }}>
        <Story />
      </div>
    ),
  ],
  args: {
    facts: CLEAR_FACTS,
    total: TOTAL,
    initialSettings: SETTINGS,
    initialChapters: CHAPTERS,
    initialClips: CLIPS,
    saveTo: "Field Notes/export",
    exportState: NEVER,
    files: {
      files: [],
      archive: null,
      access: "reveal",
      onReveal: fn(),
      onStarted: fn(),
    },
    clock: { time: "12:04", total: "52:00" },
    getPlayheadSec: () => 724,
    link: { url: null },
    listenFacts: { kind: "none" },
    toastMs: 600_000,
    onFix: fn(),
    onExport: fn(),
    onCancel: fn(),
    onChangeFolder: fn(),
    onRefreshMix: fn(),
    onPlayFrom: fn(),
    onPlayClip: fn(),
    onFindClips: fn(),
    onOpenClipInEdit: fn(),
    onRetry: fn(),
  },
  parameters: {
    ...viewportStoryParameters,
    docs: {
      ...viewportStoryParameters.docs,
      description: {
        component:
          "Deliver: on a tablet or desktop, a rail of Readiness and the outputs (Episode file, Chapters, Listen link, Show notes and feed, Clips) with Export in its foot, and the open output's bench beside it; on a phone, one column. Export is the only filled button until a file exists; then Reveal or Download takes over as the filled button and each file is a row with its own quiet Reveal (app) or Download (browser) action, and Copy link is the follow-up. Nothing in Readiness blocks Export. Mod+E (from anywhere in the app) exports. Presentational: the export job, the link and the data come in as props, and the buttons call back.\n\n**Motion.** Animations come later: the export progress uses `--motion-panel`, the copied label holds for 2 s.",
      },
    },
  },
};

export default meta;
type Story = StoryObj<StoryArgs>;

const WIDE_BENCH_ONLY = {
  wideOnlyReason:
    "The rail and the open output's bench sit side by side only on a wide stage; below 50rem Deliver lists the outputs and opens one as its own page, so this story asserts the wide bench and foot.",
};

export const Ready: Story = {
  play: playInCanvas(async ({ canvasElement, args }) => {
    const view = within(canvasElement);
    await expect(view.getByText("Ready to export")).toBeInTheDocument();
    await expect(view.queryByRole("button", { name: /^Review \d/ })).toBeNull();
    canvasElement.querySelector<HTMLElement>(".dv-stage")?.focus();
    await userEvent.keyboard(MOD_E);
    await expect(args.onExport).not.toHaveBeenCalled();
    await userEvent.click(view.getByRole("button", { name: /^Export/ }));
    await expect(args.onExport).toHaveBeenCalledOnce();
    await expect(
      await view.findByRole("button", { name: /^Reveal field-notes\.mp3/ }),
    ).toBeInTheDocument();
    await expect(view.getByRole("button", { name: /^Export/ })).toBeEnabled();
  }),
};

export const ItemsOpen: Story = {
  args: { facts: OPEN_FACTS },
  play: playInCanvas(async ({ canvasElement, args }) => {
    const view = within(canvasElement);
    await expect(
      view.getByText("2 things left. You can still export."),
    ).toBeInTheDocument();
    await userEvent.click(
      view.getByRole("button", { name: "Resolve comments" }),
    );
    await expect(args.onFix).toHaveBeenCalledWith("review", "comments");
    await expect(view.getByRole("button", { name: /^Export/ })).toBeEnabled();
  }),
};

export const Exporting: Story = {
  args: { exportState: RUNNING },
  play: playInCanvas(async ({ canvasElement, args }) => {
    const view = within(canvasElement);
    await expect(view.getByRole("button", { name: /^Export/ })).toBeDisabled();
    await userEvent.click(view.getByRole("button", { name: "Cancel export" }));
    await expect(args.onCancel).toHaveBeenCalledOnce();
  }),
};

export const Exported: Story = {
  args: {
    exportState: DONE,
    files: { ...exportedFilesOf(REQUEST, "reveal"), onReveal: fn() },
    facts: MEASURED_FACTS,
    link: { url: null },
  },
  tags: ["wide-only"],
  parameters: WIDE_BENCH_ONLY,
  play: playInCanvas(async ({ canvasElement, args }) => {
    const view = within(canvasElement);
    await userEvent.click(
      view.getByRole("button", { name: /^Reveal field-notes\.mp3/ }),
    );
    await expect(args.files?.onReveal).toHaveBeenCalledOnce();
    await userEvent.click(
      view.getByRole("button", { name: /^Listen link ?,/ }),
    );
    await userEvent.click(
      view.getByRole("button", { name: "Copy listen link" }),
    );
    await expect(
      await view.findByRole("button", { name: "Copied listen link" }),
    ).toBeInTheDocument();
  }),
};

export const ExportedWithPendingCuts: Story = {
  args: {
    exportState: DONE,
    files: exportedFilesOf(REQUEST, "reveal"),
    facts: PENDING_FACTS,
    link: { url: null },
  },
  tags: ["wide-only"],
  parameters: WIDE_BENCH_ONLY,
  play: playInCanvas(async ({ canvasElement }) => {
    await expect(
      within(canvasElement).getByText("2 pending cuts are not in this export"),
    ).toBeVisible();
  }),
};

export const ExportedInBrowser: Story = {
  args: {
    exportState: DONE,
    files: exportedFilesOf(REQUEST, "download"),
    facts: MEASURED_FACTS,
  },
  tags: ["wide-only"],
  parameters: WIDE_BENCH_ONLY,
  play: playInCanvas(async ({ canvasElement }) => {
    const view = within(canvasElement);
    await expect(
      view.getByRole("link", { name: /^Download field-notes\.mp3/ }),
    ).toBeInTheDocument();
    await expect(
      view.getByRole("link", { name: /^Download all/ }),
    ).toBeInTheDocument();
  }),
};

export const ExportedWithUnconfirmedSettings: Story = {
  args: {
    ...ExportedInBrowser.args,
    files: exportedFilesOf({ ...REQUEST, clips: [] }, "download"),
    exportState: {
      ...DONE,
      phase: "done",
      settingsStatus: "unknown",
      summary: "Exported 2 files to export/",
      measured: "Measured −16.1 LUFS, true peak −2.1 dBTP.",
    },
  },
  tags: ["wide-only"],
  parameters: WIDE_BENCH_ONLY,
  play: playInCanvas(async ({ canvasElement }) => {
    const view = within(canvasElement);
    await expect(view.getByText("Exported 2 files to export/")).toBeVisible();
    await expect(
      view.getByText("Current export settings could not be checked."),
    ).toBeVisible();
    await expect(
      view.getByText("Measured −16.1 LUFS, true peak −2.1 dBTP."),
    ).toBeVisible();
    await expect(
      view.getByRole("link", { name: /^Download field-notes\.mp3/ }),
    ).toBeVisible();
    await expect(
      view.getByRole("link", { name: /^Download field-notes\.wav/ }),
    ).toBeVisible();
    await userEvent.click(
      view.getByRole("button", { name: /^Listen link ?,/ }),
    );
    await expect(
      view.getByRole("button", { name: "Copy listen link" }),
    ).toBeEnabled();
    await expect(canvasElement.querySelector("[data-highlight]")).toBeNull();
  }),
};

export const Stale: Story = {
  args: { exportState: STALE, link: { url: LINK } },
  tags: ["wide-only"],
  parameters: WIDE_BENCH_ONLY,
  play: playInCanvas(async ({ canvasElement, args }) => {
    const view = within(canvasElement);
    const bench = within(view.getByRole("region", { name: "Output" }));
    await expect(bench.getByText("Edited since export")).toBeInTheDocument();
    await userEvent.click(view.getByRole("button", { name: "Export again" }));
    await expect(args.onExport).toHaveBeenCalledOnce();
  }),
};

export const Failed: Story = {
  args: { exportState: FAILED },
  tags: ["wide-only"],
  parameters: WIDE_BENCH_ONLY,
  play: playInCanvas(async ({ canvasElement, args }) => {
    const view = within(canvasElement);
    await expect(view.getByText("Export failed")).toBeInTheDocument();
    await userEvent.click(
      view.getByRole("button", { name: /^Try again to export$/ }),
    );
    await expect(args.onExport).toHaveBeenCalledOnce();
  }),
};

export const EditedAfterExport: Story = {
  args: {
    exportState: DONE,
    files: exportedFilesOf(REQUEST, "reveal"),
    facts: MEASURED_FACTS,
  },
  tags: ["wide-only"],
  parameters: WIDE_BENCH_ONLY,
  play: playInCanvas(async ({ canvasElement }) => {
    const view = within(canvasElement);
    await expect(
      view.getByRole("button", { name: /^Export again$/ }),
    ).toBeEnabled();
    const bench = within(view.getByRole("region", { name: "Output" }));
    await expect(bench.getByText("Exported")).toBeInTheDocument();
    await userEvent.click(view.getByRole("button", { name: /^Streaming/ }));
    await expect(bench.getByText("Export is out of date")).toBeInTheDocument();
    await expect(view.getByRole("button", { name: /^Export$/ })).toBeEnabled();
    await expect(
      view.getByRole("button", { name: /^Reveal field-notes\.mp3/ }),
    ).toBeEnabled();
  }),
};

export const NeedsModel: Story = {
  args: { exportState: NEEDS_MODEL },
  decorators: [withModels],
  tags: ["wide-only"],
  parameters: WIDE_BENCH_ONLY,
  play: playInCanvas(async ({ canvasElement }) => {
    const view = within(canvasElement);
    await expect(
      view.getByRole("button", { name: "Get the transcription model" }),
    ).toBeEnabled();
    await expect(view.getByRole("button", { name: /^Export/ })).toBeDisabled();
  }),
};

export const NoMix: Story = {
  args: {
    link: { url: null, noMix: true },
    facts: { ...CLEAR_FACTS, mixUpToDate: false },
  },
};

export const Loading: Story = { args: { state: "loading" } };

export const LoadError: Story = {
  name: "Error",
  args: { state: "error" },
  play: playInCanvas(async ({ canvasElement, args }) => {
    await userEvent.click(
      within(canvasElement).getByRole("button", { name: "Try again" }),
    );
    await expect(args.onRetry).toHaveBeenCalledOnce();
  }),
};

export const Guest: Story = {
  args: { guest: true },
  play: playInCanvas(async ({ canvasElement }) => {
    const view = within(canvasElement);
    await expect(
      view.getByText("Only the host can deliver"),
    ).toBeInTheDocument();
    await expect(view.queryByRole("button", { name: /^Export/ })).toBeNull();
  }),
};

export const Phone: Story = {
  args: { layout: "phone" },
  parameters: isolatedStoryParameters,
  play: playInCanvas(async ({ canvasElement }) => {
    await expect(
      within(canvasElement).getAllByRole("button", { name: /^Export/ }),
    ).toHaveLength(1);
  }),
};

export const PhoneExported: Story = {
  args: {
    layout: "phone",
    exportState: DONE,
    files: exportedFilesOf(REQUEST, "download"),
    facts: MEASURED_FACTS,
    link: { url: LINK },
  },
  parameters: isolatedStoryParameters,
};

export const ReopenedExported: Story = {
  args: {
    exportState: NEVER,
    files: {
      ...exportedFilesOf(REQUEST, "reveal"),
      lastExportedAt: REOPENED_AT_ISO,
      onReveal: fn(),
    },
    lastExportNowMs: REOPENED_NOW_MS,
    facts: MEASURED_FACTS,
    link: { url: null },
  },
  tags: ["wide-only"],
  parameters: WIDE_BENCH_ONLY,
  play: playInCanvas(async ({ canvasElement, args }) => {
    const view = within(canvasElement);
    const section = view.getByRole("region", { name: "Last export" });
    const inSection = within(section);
    await expect(
      inSection.getByRole("heading", { name: "Last export" }),
    ).toBeInTheDocument();
    await expect(
      inSection.getByText("Last export 2 h ago"),
    ).toBeInTheDocument();
    await userEvent.click(
      inSection.getByRole("button", {
        name: "Reveal last export, field-notes.mp3",
      }),
    );
    await expect(args.files?.onReveal).toHaveBeenCalledOnce();
  }),
};
