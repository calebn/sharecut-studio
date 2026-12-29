import type { Meta, StoryObj } from "@storybook/react-vite";
import { fn } from "storybook/test";
import {
  portaledOverlayParameters,
  viewportStoryParameters,
} from "../storybook/storyLayout";
import { MIXED_KIT, UNCHANGED_KIT, waitingKit } from "./fixtures";
import { KitImportPreview } from "./KitImportPreview";

const meta: Meta<typeof KitImportPreview> = {
  title: "Stages/Home/KitImportPreview",
  component: KitImportPreview,
  tags: ["autodocs"],
  args: {
    state: { phase: "preview", preview: waitingKit(), notice: null },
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
          "What a chosen or dropped kit file would do, shown before anything is added: the kit's name, one line for the outcome (Adds Show Kit, Adds as Show Kit v2, Already in your library), a count of its segments, and the segments in the order the kit applies them with their kind, length, where each goes and whether it is New, a New version or Already there. There is nothing to play. Add and Cancel sit in the footer; a kit that is entirely in the library has Close only. A busy library or a failed write keeps the file and says how many segments landed, and Add finishes the job. A file the service refuses shows its message and adds nothing. It is a centered card on a desktop and a bottom sheet on a phone.",
      },
    },
  },
};

export default meta;
type Story = StoryObj<typeof KitImportPreview>;

export const Adds: Story = {};

export const AddsAsNewVersion: Story = {
  args: {
    state: {
      phase: "preview",
      preview: waitingKit({ outcome: "new_version", version: 2 }),
      notice: null,
    },
  },
};

export const MixedEntries: Story = {
  args: { state: { phase: "preview", preview: MIXED_KIT, notice: null } },
};

export const AlreadyInLibrary: Story = {
  args: { state: { phase: "preview", preview: UNCHANGED_KIT, notice: null } },
};

export const Checking: Story = {
  args: { state: { phase: "uploading", fileName: "show-kit.sharecutkit" } },
};

export const Adding: Story = {
  args: { state: { phase: "committing", preview: MIXED_KIT } },
};

export const PartialRetry: Story = {
  args: {
    state: {
      phase: "preview",
      preview: MIXED_KIT,
      notice:
        "The segment library is being changed by another program. Added 1 of 2 segments. Choose Add to library to finish.",
    },
  },
};

export const BusyLibrary: Story = {
  args: {
    state: {
      phase: "preview",
      preview: waitingKit(),
      notice: "The segment library is being changed by another program.",
    },
  },
};

export const Refused: Story = {
  args: {
    state: {
      phase: "error",
      fileName: "show-kit.sharecutkit",
      message:
        "seg01__clip-01.flac does not match its hash in MANIFEST.sha256.",
    },
  },
};

export const TooLarge: Story = {
  args: {
    state: {
      phase: "error",
      fileName: "show-kit.sharecutkit",
      message: "That file is too large to import here.",
    },
  },
};

export const Phone: Story = {
  args: { state: { phase: "preview", preview: MIXED_KIT, notice: null } },
  globals: { viewport: { value: "mobile390", isRotated: false } },
};
