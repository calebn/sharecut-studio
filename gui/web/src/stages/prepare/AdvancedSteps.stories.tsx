import type { Meta, StoryObj } from "@storybook/react-vite";
import { expect, fn, userEvent, waitFor, within } from "storybook/test";
import { viewportStoryParameters } from "../../storybook/storyLayout";
import { AdvancedSteps, type AdvancedStepsProps } from "./AdvancedSteps";
import { GROUPS, RUNNING } from "./advancedFixture";
import { useAdvancedDemo } from "./useAdvancedDemo";

const meta: Meta<typeof AdvancedSteps> = {
  title: "Stages/Prepare/AdvancedSteps",
  component: AdvancedSteps,
  tags: ["autodocs"],
  args: {
    groups: GROUPS,
    onSelect: fn(),
    onBack: fn(),
    onToggle: fn(),
    onParam: fn(),
    onReset: fn(),
    onRunFromHere: fn(),
    onCancel: fn(),
    onPersonal: fn(),
  },
  decorators: [
    (Story) => (
      <div
        style={{
          padding: "var(--space-5)",
          maxInlineSize: "25rem",
          background: "var(--color-bg-canvas)",
        }}
      >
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
          'The full step list behind Advanced, and one step\'s settings in the same panel at every width. Steps are grouped like the Getting ready rows and carry a plain name, their last result and, for optional steps, a switch named by the step. Only the steps the design maps are listed; the rest of the pipeline is left out. Choosing a step moves focus to its heading, and "Back to steps" (a visible button) returns focus to the row that opened it. Settings commit on change with no Apply. A number is a scrub field with a track: drag it, click to type, or use the arrow keys, Home and End, and it is read in plain units ("5 seconds"); its reset dot shows when the value is not the default. Language is a searchable picker over every language Whisper transcribes, with "Detect automatically" first; its reset dot is a real button, "Reset to default: Language". Help is a line that shows while a field has focus and is always read with it. While a step runs, a Status row with Cancel shows on top and the switches are disabled, with the reason written under it.\n\n**Motion.** The row arrow and the switch knob move with `--motion-hover`; the progress bar grows with `--motion-state`. Not implemented in this slice.',
      },
    },
  },
};

export default meta;
type Story = StoryObj<typeof AdvancedSteps>;

function Live({
  selected,
  ...props
}: AdvancedStepsProps & { selected?: string }) {
  const demo = useAdvancedDemo(
    props.groups,
    selected ?? props.selectedId,
    props,
  );
  return <AdvancedSteps {...props} {...demo} />;
}

const live =
  (selected?: string): Story["render"] =>
  (args) => <Live {...args} selected={selected} />;
const phone = { viewport: { value: "mobile360", isRotated: false } };

export const List: Story = {
  render: live(),
  play: async ({ args, canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(canvas.queryByRole("heading", { level: 2 })).toBeNull();
    await expect(
      canvas.getByRole("heading", { level: 3, name: "Clean and level" }),
    ).toBeVisible();
    const gaps = canvas.getByRole("switch", {
      name: "Fill gaps from the recorder's noise gate",
    });
    await expect(gaps).toBeChecked();
    await userEvent.click(gaps);
    await expect(args.onToggle).toHaveBeenCalledWith("fill-gaps", false);
    await expect(gaps).not.toBeChecked();
  },
};

export const StepSelected: Story = {
  render: live("align"),
  play: async ({ args, canvasElement }) => {
    const canvas = within(canvasElement);
    const field = canvas.getByRole("spinbutton", { name: "Largest move" });
    await expect(field).toHaveAttribute("aria-valuetext", "5 seconds");
    field.focus();
    await userEvent.keyboard("{ArrowUp}{ArrowUp}");
    await expect(field).toHaveAttribute("aria-valuetext", "7 seconds");
    await expect(args.onParam).toHaveBeenLastCalledWith("align", "max-move", 7);
    await userEvent.click(
      canvas.getByRole("button", { name: /^Reset Largest move/ }),
    );
    await expect(field).toHaveAttribute("aria-valuetext", "5 seconds");
    await userEvent.click(
      canvas.getByRole("button", { name: "Back to steps" }),
    );
    await waitFor(() =>
      expect(
        canvas.getByRole("button", { name: /^Line up tracks/ }),
      ).toHaveFocus(),
    );
    await userEvent.click(
      canvas.getByRole("button", { name: /^Line up tracks/ }),
    );
    await waitFor(() =>
      expect(
        canvas.getByRole("heading", { level: 2, name: "Line up tracks" }),
      ).toHaveFocus(),
    );
  },
};

export const StepRunning: Story = {
  args: { running: RUNNING },
  render: live(),
  play: async ({ args, canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(
      canvas.getByRole("progressbar", { name: "Line up tracks" }),
    ).toBeVisible();
    const gaps = canvas.getByRole("switch", {
      name: "Fill gaps from the recorder's noise gate",
    });
    await expect(gaps).toHaveAttribute("aria-disabled", "true");
    await expect(gaps).toHaveAccessibleDescription(
      "Steps cannot change while one is running.",
    );
    await userEvent.click(canvas.getByRole("button", { name: "Cancel" }));
    await expect(args.onCancel).toHaveBeenCalled();
  },
};

export const Phone: Story = {
  render: live(),
  globals: phone,
  play: async ({ canvasElement }) => {
    await expect(within(canvasElement).getAllByRole("switch")).toHaveLength(3);
  },
};

export const ScanForSounds: Story = {
  render: live("apply_sound_actions"),
  play: async ({ args, canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(
      canvas.getByText(
        "Off. Can take about 2½ minutes for 30 minutes of audio when analysis is needed.",
      ),
    ).toBeVisible();
    const project = canvas.getByRole("switch", { name: "Apply sound actions" });
    await userEvent.click(project);
    await expect(args.onToggle).toHaveBeenCalledWith(
      "apply_sound_actions",
      true,
    );
    const mine = canvas.getByRole("group", {
      name: "New projects start with this",
    });
    await expect(
      within(mine).getByRole("button", { name: "Off" }),
    ).toHaveAttribute("aria-pressed", "true");
    await userEvent.click(within(mine).getByRole("button", { name: "On" }));
    await expect(args.onPersonal).toHaveBeenCalledWith(
      "apply_sound_actions",
      true,
    );
    await expect(args.onToggle).toHaveBeenCalledTimes(1);
  },
};

export const PhoneScanForSounds: Story = {
  render: live("apply_sound_actions"),
  globals: phone,
  play: async ({ canvasElement }) => {
    await expect(
      within(canvasElement).getByRole("group", {
        name: "New projects start with this",
      }),
    ).toBeVisible();
  },
};

export const PhoneStep: Story = {
  render: live("transcribe"),
  globals: phone,
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const language = canvas.getByRole("combobox", { name: "Language" });
    await expect(language).toHaveValue("Detect automatically");
    await userEvent.click(language);
    await userEvent.keyboard("span");
    await userEvent.click(canvas.getByRole("option", { name: "Spanish" }));
    await expect(
      canvas.getByRole("button", { name: "Reset to default: Language" }),
    ).toBeVisible();
  },
};
