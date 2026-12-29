import type { Meta, StoryObj } from "@storybook/react-vite";
import type { ComponentProps } from "react";
import { fn, userEvent, within } from "storybook/test";
import { isolatedStoryParameters } from "../storybook/storyLayout";
import { DialogLauncher } from "../test/DialogLauncher";
import {
  localPanel,
  STUDIO_BUCKET,
  storagePanel,
} from "../test/storageFixtures";
import { openDialogByLauncher } from "../test/storyDialog";
import { StorageSheet } from "./StorageSheet";

const GB = 1024 * 1024 * 1024;

function Preview({
  initiallyOpen,
  ...args
}: ComponentProps<typeof StorageSheet> & { initiallyOpen: boolean }) {
  return (
    <DialogLauncher label="Open storage" initiallyOpen={initiallyOpen}>
      {(open, close) => (
        <StorageSheet
          {...args}
          open={open}
          onClose={() => {
            close();
            args.onClose();
          }}
        />
      )}
    </DialogLauncher>
  );
}

const meta: Meta<typeof StorageSheet> = {
  title: "Stages/Settings/StorageSheet",
  component: StorageSheet,
  tags: ["autodocs"],
  parameters: {
    ...isolatedStoryParameters,
    layout: "padded",
    docs: {
      ...isolatedStoryParameters.docs,
      description: {
        component:
          "Where an episode's originals are kept: on this computer, or also in your own bucket. Copy now, Check copies and Stop, Get originals back, and this computer's buckets (connect, check, replace a key, remove). Opened from Settings; a side sheet on desktop and tablet, a bottom sheet on the phone.",
      },
    },
  },
  args: {
    open: false,
    onClose: fn(),
    phone: false,
    panel: storagePanel(),
    failed: false,
    onRetry: fn(),
    onFree: fn(),
    run: null,
    outcome: null,
    spaceOutcome: null,
    busy: null,
    error: null,
    checked: null,
    note: null,
    onMode: fn(),
    onCopy: fn(),
    onStop: fn(),
    onFetch: fn(),
    onSave: fn(async () => null),
    onRemove: fn(),
    onCheck: fn(),
  },
  argTypes: { open: { control: false } },
  render: (args, context) => (
    <Preview {...args} initiallyOpen={context.viewMode === "story"} />
  ),
};

export default meta;
type Story = StoryObj<typeof StorageSheet>;

const PHONE = {
  args: { phone: true },
  globals: { viewport: { value: "mobile360", isRotated: false } },
};

const openStorage: NonNullable<Story["play"]> = async ({
  canvasElement,
  viewMode,
}) => {
  if (viewMode === "docs") return;
  await openDialogByLauncher(canvasElement, {
    launcherName: "Open storage",
    dialogName: "Storage",
  });
};

export const Loading: Story = {
  args: { panel: null },
  play: openStorage,
};

export const ReadFailed: Story = {
  args: { panel: null, failed: true },
  play: openStorage,
};

export const NeverConnected: Story = {
  args: { panel: localPanel() },
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    const sheet = await openDialogByLauncher(canvasElement, {
      launcherName: "Open storage",
      dialogName: "Storage",
    });
    await userEvent.click(
      within(sheet).getByRole("radio", {
        name: "On this computer and in your bucket",
      }),
    );
  },
};

export const SomeToCopy: Story = {
  play: openStorage,
};

export const AllCopied: Story = {
  args: {
    panel: storagePanel({
      files: {
        here: { count: 0, bytes: 0 },
        copied: { count: 6, bytes: 3 * GB },
        last_checked_at: "2026-12-23T14:02:00Z",
      },
    }),
  },
  play: openStorage,
};

export const Copying: Story = {
  args: {
    run: {
      kind: "storage_sync",
      verifyOnly: false,
      job: {
        id: "j",
        project_path: "/p",
        from_step: null,
        only_step: null,
        kind: "storage_sync",
        status: "running",
        current: 110,
        total: 410,
        message: "Copying 2 of 6 · 1.1 GB of 4.1 GB",
        error: null,
        elapsed_sec: 12,
        steps: [],
      },
    },
  },
  play: openStorage,
};

export const CopyFailed: Story = {
  args: {
    panel: storagePanel({
      files: {
        here: { count: 0, bytes: 0 },
        copied: { count: 5, bytes: 3 * GB },
        failed: { count: 1, bytes: GB },
      },
      problems: [
        {
          name: "host.wav",
          state: "failed",
          code: "storage_sync_upload_failed",
        },
      ],
    }),
  },
  play: openStorage,
};

export const ChangedSinceCopied: Story = {
  args: {
    panel: storagePanel({
      files: {
        here: { count: 0, bytes: 0 },
        copied: { count: 5, bytes: 3 * GB },
        changed: { count: 1, bytes: GB },
      },
    }),
  },
  play: openStorage,
};

export const RecordingRoomOpen: Story = {
  args: { panel: storagePanel({ recording_open: true }) },
  play: openStorage,
};

export const NoRecordings: Story = {
  args: {
    panel: storagePanel({
      files: {
        here: { count: 0, bytes: 0 },
        copied: { count: 0, bytes: 0 },
        outside: { count: 1, bytes: GB },
      },
    }),
  },
  play: openStorage,
};

export const OnlyInTheBucket: Story = {
  args: {
    panel: storagePanel({
      files: {
        here: { count: 0, bytes: 0 },
        copied: { count: 1, bytes: GB },
        cloud_only: { count: 5, bytes: 2.9 * GB },
      },
    }),
  },
  play: openStorage,
};

export const DiskTooShort: Story = {
  args: {
    panel: storagePanel({
      free_bytes: 1.1 * GB,
      files: { cloud_only: { count: 5, bytes: 2.9 * GB } },
    }),
  },
  play: openStorage,
};

export const BucketMissingHere: Story = {
  args: {
    panel: storagePanel({
      buckets: [],
      status: {
        effective_mode: "local",
        reason: "storage_profile_missing",
      },
    }),
  },
  play: openStorage,
};

export const KeyFileNotPrivate: Story = {
  args: {
    panel: storagePanel({
      secrets_file: "/home/mira/.config/podcast/storage-profile-secrets.json",
      status: {
        effective_mode: "local",
        reason: "storage_secrets_not_private",
      },
      buckets: [{ ...STUDIO_BUCKET, has_key: false }],
    }),
  },
  play: openStorage,
};

export const LanBrowser: Story = {
  args: { panel: storagePanel({ can_manage_keys: false }) },
  play: openStorage,
};

export const RemoveRefused: Story = {
  args: {
    error: {
      section: "buckets",
      text: "Some episodes have originals only in this bucket. Get them back first.",
      episodes: ["ep-11", "ep-12"],
    },
  },
  play: openStorage,
};

export const ConnectForm: Story = {
  args: { panel: localPanel() },
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    const sheet = await openDialogByLauncher(canvasElement, {
      launcherName: "Open storage",
      dialogName: "Storage",
    });
    await userEvent.click(
      within(sheet).getByRole("button", { name: "Connect a bucket" }),
    );
    await userEvent.type(
      within(sheet).getByLabelText("Endpoint"),
      "http://nas.local:9000",
    );
  },
};

export const AskingToFreeUp: Story = {
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    const sheet = await openDialogByLauncher(canvasElement, {
      launcherName: "Open storage",
      dialogName: "Storage",
    });
    await userEvent.click(
      within(sheet).getByRole("button", { name: "Free up space…" }),
    );
  },
};

export const FreeingUp: Story = {
  args: {
    run: {
      kind: "storage_release",
      verifyOnly: false,
      job: {
        id: "j",
        project_path: "/p",
        from_step: null,
        only_step: null,
        kind: "storage_release",
        status: "running",
        current: 110,
        total: 410,
        message: "Freeing 2 of 4 · 1.0 GB of 2.0 GB",
        error: null,
        elapsed_sec: 12,
        steps: [],
      },
    },
  },
  play: openStorage,
};

export const NothingCopiedToFree: Story = {
  args: {
    panel: storagePanel({
      freeable_count: 0,
      files: {
        here: { count: 6, bytes: 3.2 * GB },
        copied: { count: 0, bytes: 0 },
        freeable_bytes: 0,
      },
    }),
  },
  play: openStorage,
};

export const SomeToCopyPhone: Story = { ...PHONE, play: SomeToCopy.play };

export const NeverConnectedPhone: Story = {
  args: { ...PHONE.args, panel: localPanel() },
  globals: PHONE.globals,
  play: NeverConnected.play,
};

export const CopyFailedPhone: Story = {
  args: { ...PHONE.args, ...CopyFailed.args },
  globals: PHONE.globals,
  play: CopyFailed.play,
};

export const OnlyInTheBucketPhone: Story = {
  args: { ...PHONE.args, ...OnlyInTheBucket.args },
  globals: PHONE.globals,
  play: OnlyInTheBucket.play,
};

export const AskingToFreeUpPhone: Story = {
  args: PHONE.args,
  globals: PHONE.globals,
  play: AskingToFreeUp.play,
};
