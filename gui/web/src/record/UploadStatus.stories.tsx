import type { Meta, StoryObj } from "@storybook/react-vite";
import { fn } from "storybook/test";
import { isolatedStoryParameters } from "../storybook/storyLayout";
import { UploadStatus } from "./UploadStatus";
import type { RecordUploadProgress } from "./upload/useRecordUpload";

function progress(
  overrides: Partial<RecordUploadProgress> = {},
): RecordUploadProgress {
  return {
    acked: 2,
    total: 5,
    fileAck: false,
    takes: new Map(),
    remote: [],
    notRecorded: null,
    landed: false,
    landFailed: false,
    reclaimFailed: false,
    uploading: false,
    pending: false,
    recoverable: false,
    segments: [],
    error: null,
    ...overrides,
  };
}
const meta: Meta<typeof UploadStatus> = {
  title: "Templates/UploadStatus",
  component: UploadStatus,
  tags: ["autodocs"],
  parameters: isolatedStoryParameters,
  args: {
    stopped: true,
    progress: progress(),
    onResume: fn(),
    actions: {
      busy: false,
      downloaded: false,
      error: null,
      notice: null,
      download: fn(),
      recover: fn(),
    },
  },
};
export default meta;
type Story = StoryObj<typeof UploadStatus>;
export const Uploading: Story = {
  args: { progress: progress({ uploading: true, pending: true }) },
};
export const WaitingToLand: Story = {
  args: { progress: progress({ acked: 5, fileAck: true }) },
};
export const Landed: Story = {
  args: { progress: progress({ acked: 5, fileAck: true, landed: true }) },
};
export const LandFailed: Story = {
  args: { progress: progress({ acked: 5, fileAck: true, landFailed: true }) },
};
export const UploadFailed: Story = {
  args: {
    progress: progress({ error: "The upload connection was interrupted." }),
  },
};
export const PartialKeeper: Story = {
  args: {
    progress: progress({
      recoverable: true,
      segments: [],
      error: "A readable partial keeper was retained.",
    }),
  },
};
export const RecoveryBusy: Story = {
  args: {
    progress: progress({
      recoverable: true,
      segments: [],
      error: "A readable partial keeper was retained.",
    }),
    actions: {
      busy: true,
      downloaded: false,
      error: null,
      notice: null,
      download: fn(),
      recover: fn(),
    },
  },
};
export const RecoveryFailed: Story = {
  args: {
    progress: progress({
      recoverable: true,
      segments: [],
      error: "A readable partial keeper was retained.",
    }),
    actions: {
      busy: false,
      downloaded: false,
      error: "An incomplete PCM frame could not be recovered.",
      notice: null,
      download: fn(),
      recover: fn(),
    },
  },
};
export const ReclaimFailed: Story = {
  args: {
    progress: progress({
      acked: 5,
      fileAck: true,
      landed: true,
      reclaimFailed: true,
    }),
  },
};
export const FingerprintMismatch: Story = {
  args: {
    progress: progress({
      acked: 5,
      fileAck: true,
      landed: true,
      reclaimMismatch: true,
    }),
  },
};
