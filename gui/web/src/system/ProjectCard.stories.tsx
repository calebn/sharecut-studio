import type { Meta, StoryObj } from "@storybook/react-vite";
import { expect, fn, userEvent, within } from "storybook/test";
import { viewportStoryParameters } from "../storybook/storyLayout";
import { ProjectCardList } from "./ProjectCard";
import { MISSING, MISSING_LONG, PROJECTS } from "./projectCardFixtures";

const meta: Meta<typeof ProjectCardList> = {
  title: "System/ProjectCard",
  component: ProjectCardList,
  tags: ["autodocs"],
  args: {
    projects: PROJECTS,
    label: "Recent episodes",
    onOpen: fn(),
    onFind: fn(),
    actions: { onReveal: fn(), onDuplicate: fn(), onRemove: fn() },
  },
  decorators: [
    (Story) => (
      <div style={{ padding: "var(--space-5)" }}>
        <Story />
      </div>
    ),
  ],
  parameters: {
    ...viewportStoryParameters,
    docs: {
      ...viewportStoryParameters.docs,
      description: {
        component:
          'One recent project. The card is one button named by the project, with its meta and stage chip as the description; the chip says where it opens. The first card carries the accent ring that Enter continues from (visual only). Arrows, Home and End move between cards with one tab stop. A card whose folder moved shows "Folder moved" with Remove from list and Find… in a row under the text (a moved row has no swipe).\n\n**Motion.** Hover changes the border and fill with `--motion-hover`.',
      },
    },
  },
};

export default meta;
type Story = StoryObj<typeof ProjectCardList>;

export const Cards: Story = {
  play: async ({ args, canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.click(
      canvas.getByRole("button", { name: /^The garden episode/ }),
    );
    await expect(args.onOpen).toHaveBeenCalledWith("garden", "prepare");
  },
};
const firstProject = PROJECTS[0];
if (!firstProject) throw new Error("Expected first project fixture");

export const Rows: Story = { args: { variant: "row" } };
export const FolderMoved: Story = {
  args: { projects: [firstProject, MISSING] },
  play: async ({ args, canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.click(canvas.getByRole("button", { name: /^Find/ }));
    await expect(args.onFind).toHaveBeenCalledWith("moved");
    await expect(args.onOpen).not.toHaveBeenCalled();
  },
};
export const FolderMovedRemoves: Story = {
  args: { projects: [firstProject, MISSING] },
  play: async ({ args, canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.click(
      canvas.getByRole("button", { name: `Remove from list, ${MISSING.name}` }),
    );
    await expect(args.actions?.onRemove).toHaveBeenCalledWith("moved");
    await expect(args.onOpen).not.toHaveBeenCalled();
  },
};
/** The worst case for the card's action band: a two-line name. */
export const FolderMovedLongName: Story = {
  args: { projects: [firstProject, MISSING_LONG] },
};
export const RowsFolderMoved: Story = {
  args: { variant: "row", projects: [firstProject, MISSING] },
};
export const RowsFolderMovedLongName: Story = {
  args: { variant: "row", projects: [firstProject, MISSING_LONG] },
  globals: { viewport: { value: "mobile390", isRotated: false } },
};
