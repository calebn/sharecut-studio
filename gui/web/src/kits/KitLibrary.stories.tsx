import type { Meta, StoryObj } from "@storybook/react-vite";
import { fn } from "storybook/test";
import { LIBRARY } from "../segments/fixtures";
import { SegmentLibrarySheetView } from "../segments/SegmentLibrarySheet";
import {
  studioViewports,
  viewportStoryParameters,
} from "../storybook/storyLayout";
import { DialogLauncher } from "../test/DialogLauncher";
import { openDialogByLauncher } from "../test/storyDialog";
import {
  DAMAGED,
  HEALTHY,
  KITS,
  LONG_NAME,
  UNREADABLE,
  UNUSABLE,
} from "./fixtures";
import { KitLibrary } from "./KitLibrary";
import type { KitLibraryState } from "./useKitLibrary";

function state(over: Partial<KitLibraryState> = {}): KitLibraryState {
  return {
    rows: KITS,
    error: null,
    highlightId: null,
    reload: fn(),
    reveal: fn(),
    ...over,
  };
}

const meta: Meta<typeof KitLibrary> = {
  title: "Stages/Home/KitLibrary",
  component: KitLibrary,
  tags: ["autodocs"],
  args: { library: state() },
  parameters: {
    ...viewportStoryParameters,
    layout: "padded",
    viewport: { options: studioViewports },
    docs: {
      ...viewportStoryParameters.docs,
      description: {
        component:
          "The Kits section on Home, below the Segment library, and in the Segment library sheet. Each kit shows its name, version and how many segments it holds; More offers Export as file, which saves a .sharecutkit file, named by the studio from the kit id (<stem>.sharecutkit via export_stem(kit_id, 'kit'), or <id>.sharecutkit when it names none), or opens the share sheet on a phone. Export is offered only for a kit the studio says is usable. A kit that is not usable, because a segment is missing or cannot be read, stays listed with a warning chip, the studio's own words and a line that it cannot be exported yet, and has no More menu. A kit that cannot be read is listed with its id and problem, with no actions. Host only: guests never see it. Controls are 44 px.",
      },
    },
  },
};

export default meta;
type Story = StoryObj<typeof KitLibrary>;

export const Populated: Story = {};

export const Unusable: Story = {
  args: { library: state({ rows: [HEALTHY, UNUSABLE] }) },
};

export const Unreadable: Story = {
  args: { library: state({ rows: [HEALTHY, UNREADABLE] }) },
};

export const Damaged: Story = {
  args: { library: state({ rows: [HEALTHY, DAMAGED] }) },
};

export const Empty: Story = {
  args: { library: state({ rows: [] }) },
};

export const Loading: Story = {
  args: { library: state({ rows: null }) },
};

export const LoadFailed: Story = {
  args: {
    library: state({ rows: null, error: "The studio did not answer." }),
  },
};

export const LongNames: Story = {
  args: { library: state({ rows: [LONG_NAME, ...KITS] }) },
  globals: { viewport: { value: "mobile360", isRotated: false } },
};

export const Phone: Story = {
  globals: { viewport: { value: "mobile390", isRotated: false } },
};

export const PhoneUnusable: Story = {
  args: { library: state({ rows: [UNUSABLE, DAMAGED] }) },
  globals: { viewport: { value: "mobile390", isRotated: false } },
};

export const Sheet: Story = {
  parameters: { docs: { story: { inline: false, height: "40rem" } } },
  render: (args, context) => (
    <DialogLauncher
      label="Open segment library"
      initiallyOpen={context.viewMode === "story"}
    >
      {(open, close) => (
        <SegmentLibrarySheetView
          open={open}
          onClose={close}
          library={{
            rows: LIBRARY,
            error: null,
            highlightId: null,
            reload: fn(),
            reveal: fn(),
            remove: fn(async () => null),
          }}
          kits={args.library}
        />
      )}
    </DialogLauncher>
  ),
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    await openDialogByLauncher(canvasElement, {
      launcherName: "Open segment library",
      dialogName: "Segment library",
    });
  },
};

export const PhoneSheet: Story = {
  ...Sheet,
  globals: { viewport: { value: "mobile390", isRotated: false } },
};
