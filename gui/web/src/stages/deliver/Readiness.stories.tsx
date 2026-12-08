import type { Meta, StoryObj } from "@storybook/react-vite";
import { useState } from "react";
import { expect, fn, userEvent, within } from "storybook/test";
import { viewportStoryParameters } from "../../storybook/storyLayout";
import { CLEAR_FACTS, MEASURED_FACTS, OPEN_FACTS } from "./deliverFixture";
import { type ReadinessRow, readinessRows } from "./deliverLogic";
import { Readiness } from "./Readiness";

const meta: Meta<typeof Readiness> = {
  title: "Stages/Deliver/Readiness",
  component: Readiness,
  tags: ["autodocs"],
  args: { rows: readinessRows(CLEAR_FACTS), onFix: fn() },
  decorators: [
    (Story) => (
      <div style={{ padding: "var(--space-5)", maxInlineSize: "65rem" }}>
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
          "A Status list under a sentence that says how much is left. Two columns on desktop, one on phone. An open row has one fix that opens its stage with the item selected. Nothing here blocks Export.\n\n**Motion.** Animations come later: a row that clears fades its warning glyph into the check with `--motion-hover`.",
      },
    },
  },
};

export default meta;
type Story = StoryObj<typeof Readiness>;

export const AllClear: Story = {
  play: async ({ canvasElement }) => {
    await expect(
      within(canvasElement).getByText("Ready to export"),
    ).toBeInTheDocument();
    await expect(within(canvasElement).queryByRole("button")).toBeNull();
  },
};

export const ItemsOpen: Story = {
  args: { rows: readinessRows(OPEN_FACTS) },
  play: async ({ canvasElement, args }) => {
    const view = within(canvasElement);
    await userEvent.click(
      view.getByRole("button", { name: "Fix unsure words" }),
    );
    await expect(args.onFix).toHaveBeenCalledWith("review", "unsure-words");
  },
};

export const AfterExport: Story = {
  args: { rows: readinessRows(MEASURED_FACTS) },
  play: async ({ canvasElement }) => {
    await expect(
      within(canvasElement).getByText("−16.1 LUFS"),
    ).toBeInTheDocument();
  },
};

export const Loading: Story = { args: { state: "loading" } };

export const Phone: Story = {
  args: { rows: readinessRows(OPEN_FACTS) },
  decorators: [
    (Story) => (
      <div style={{ inlineSize: "22.5rem", maxInlineSize: "100%" }}>
        <Story />
      </div>
    ),
  ],
};

function RailHeader({ rows }: { rows: readonly ReadinessRow[] }) {
  const [open, setOpen] = useState<boolean | null>(null);
  return (
    <div style={{ maxInlineSize: "22.5rem" }}>
      <Readiness
        variant="rail"
        rows={rows}
        onFix={fn()}
        open={open}
        onToggle={setOpen}
      />
    </div>
  );
}

export const RailItemsOpen: Story = {
  render: () => <RailHeader rows={readinessRows(OPEN_FACTS)} />,
  parameters: {
    docs: {
      description: {
        story:
          "The Deliver rail header: the h2 holds a toggle. It opens by itself while a row needs you; once the person toggles it, their choice wins for the session. Closed, its rows and Fix buttons are not rendered.",
      },
    },
  },
  play: async ({ canvasElement }) => {
    const view = within(canvasElement);
    const toggle = within(view.getByRole("heading", { level: 2 })).getByRole(
      "button",
    );
    await expect(toggle).toHaveAttribute("aria-expanded", "true");
    await expect(
      view.getByRole("button", { name: "Resolve comments" }),
    ).toBeVisible();
    await userEvent.click(toggle);
    await expect(toggle).toHaveAttribute("aria-expanded", "false");
    await expect(
      view.queryByRole("button", { name: "Resolve comments" }),
    ).toBeNull();
  },
};

export const RailAllClear: Story = {
  render: () => <RailHeader rows={readinessRows(CLEAR_FACTS)} />,
  play: async ({ canvasElement }) => {
    const view = within(canvasElement);
    await expect(
      view.getByRole("button", { name: "Ready to export" }),
    ).toHaveAttribute("aria-expanded", "false");
    await expect(view.queryByRole("list")).toBeNull();
  },
};
