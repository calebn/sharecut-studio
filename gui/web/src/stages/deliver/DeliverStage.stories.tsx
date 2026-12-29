import type { Meta, StoryObj } from "@storybook/react-vite";
import { useState } from "react";
import { fn, userEvent, within } from "storybook/test";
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

const MOD_E = isApplePlatform() ? "{Meta>}e{/Meta}" : "{Control>}e{/Control}";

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

export const Ready: Story = {
  play: playInCanvas(async ({ canvasElement }) => {
    const view = within(canvasElement);
    canvasElement.querySelector<HTMLElement>(".dv-stage")?.focus();
    await userEvent.keyboard(MOD_E);
    await userEvent.click(view.getByRole("button", { name: /^Export/ }));
    await view.findByRole("button", { name: /^Reveal field-notes\.mp3/ });
  }),
};

export const ItemsOpen: Story = {
  args: { facts: OPEN_FACTS },
};

export const Exporting: Story = {
  args: { exportState: RUNNING },
};

export const Exported: Story = {
  args: {
    exportState: DONE,
    files: { ...exportedFilesOf(REQUEST, "reveal"), onReveal: fn() },
    facts: MEASURED_FACTS,
    link: { url: null },
  },
  play: playInCanvas(async ({ canvasElement }) => {
    const view = within(canvasElement);
    await userEvent.click(
      view.getByRole("button", { name: /^Listen link ?,/ }),
    );
    await userEvent.click(
      view.getByRole("button", { name: "Copy listen link" }),
    );
  }),
};

export const ExportedWithPendingCuts: Story = {
  args: {
    exportState: DONE,
    files: exportedFilesOf(REQUEST, "reveal"),
    facts: PENDING_FACTS,
    link: { url: null },
  },
};

export const ExportedInBrowser: Story = {
  args: {
    exportState: DONE,
    files: exportedFilesOf(REQUEST, "download"),
    facts: MEASURED_FACTS,
  },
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
      measured: "Measured −16.1 LUFS, true peak −2.1 dB.",
    },
  },
  play: playInCanvas(async ({ canvasElement }) => {
    const view = within(canvasElement);
    await userEvent.click(
      view.getByRole("button", { name: /^Listen link ?,/ }),
    );
  }),
};

export const Stale: Story = {
  args: { exportState: STALE, link: { url: LINK } },
  play: playInCanvas(async ({ canvasElement }) => {
    const view = within(canvasElement);
    await userEvent.click(view.getByRole("button", { name: "Export again" }));
  }),
};

export const Failed: Story = {
  args: { exportState: FAILED },
  play: playInCanvas(async ({ canvasElement }) => {
    const view = within(canvasElement);
    await userEvent.click(
      view.getByRole("button", { name: /^Try again to export$/ }),
    );
  }),
};

export const EditedAfterExport: Story = {
  args: {
    exportState: DONE,
    files: exportedFilesOf(REQUEST, "reveal"),
    facts: MEASURED_FACTS,
  },
  play: playInCanvas(async ({ canvasElement }) => {
    await userEvent.click(
      within(canvasElement).getByRole("radio", { name: /^Streaming/ }),
    );
  }),
};

export const NeedsModel: Story = {
  args: { exportState: NEEDS_MODEL },
  decorators: [withModels],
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
};

export const Guest: Story = {
  args: { guest: true },
};

export const Phone: Story = {
  args: { layout: "phone" },
  parameters: isolatedStoryParameters,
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
};
