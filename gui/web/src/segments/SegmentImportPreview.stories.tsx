import type { Meta, StoryObj } from "@storybook/react-vite";
import { fn } from "storybook/test";
import {
  portaledOverlayParameters,
  viewportStoryParameters,
} from "../storybook/storyLayout";
import { waiting } from "./fixtures";
import { SegmentImportPreview } from "./SegmentImportPreview";

const meta: Meta<typeof SegmentImportPreview> = {
  title: "Stages/Home/SegmentImportPreview",
  component: SegmentImportPreview,
  tags: ["autodocs"],
  args: {
    state: { phase: "preview", preview: waiting(), notice: null },
    onAdd: fn(),
    onCancel: fn(),
    onChooseAgain: fn(),
  },
  parameters: {
    ...viewportStoryParameters,
    ...portaledOverlayParameters,
    docs: {
      ...viewportStoryParameters.docs,
      description: {
        component:
          "What a chosen or dropped segment file would do, shown before anything is added to the library: the name, kind and length, a Play button that plays the waiting file's own audio, and one line for the outcome (Adds Intro, Adds as Intro v2, Already in your library). Add and Cancel sit in the footer; a file already in the library offers Show in library instead of Add. A file the service refuses shows its message in the card and adds nothing. It is a centered card on a desktop and a bottom sheet on a phone.",
      },
    },
  },
};

export default meta;
type Story = StoryObj<typeof SegmentImportPreview>;

export const Adds: Story = {};

export const AddsAsNewVersion: Story = {
  args: {
    state: {
      phase: "preview",
      preview: waiting({ outcome: "new_version", version: 2 }),
      notice: null,
    },
  },
};

export const AlreadyInLibrary: Story = {
  args: {
    state: {
      phase: "preview",
      preview: waiting({ outcome: "unchanged", existing_id: "intro-9f3a" }),
      notice: null,
    },
  },
};

export const Checking: Story = {
  args: { state: { phase: "uploading", fileName: "cold-open.sharecutseg" } },
};

export const Adding: Story = {
  args: { state: { phase: "committing", preview: waiting() } },
};

export const Refused: Story = {
  args: {
    state: {
      phase: "error",
      fileName: "cold-open.sharecutseg",
      message: "clip-01.flac does not match its hash in MANIFEST.sha256.",
    },
  },
};

export const BusyLibrary: Story = {
  args: {
    state: {
      phase: "preview",
      preview: waiting(),
      notice: "The segment library is being changed by another program.",
    },
  },
};

export const Phone: Story = {
  globals: { viewport: { value: "mobile390", isRotated: false } },
};
