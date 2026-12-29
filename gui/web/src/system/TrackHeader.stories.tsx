import type { Meta, StoryObj } from "@storybook/react-vite";
import { fn, userEvent, within } from "storybook/test";
import { viewportStoryParameters } from "../storybook/storyLayout";
import { TrackHeader } from "./TrackHeader";

const meta: Meta<typeof TrackHeader> = {
  title: "System/TrackHeader",
  component: TrackHeader,
  tags: ["autodocs"],
  args: {
    id: "track-maya",
    name: "Maya Okafor",
    colorIndex: 0,
    level: 0,
    mute: "off",
    solo: false,
    onSelect: fn(),
    onMute: fn(),
    onSolo: fn(),
    onLevel: fn(),
    onMove: fn(),
  },
  decorators: [
    (Story) => (
      <div style={{ margin: "var(--space-5)" }}>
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
          "The left edge of a track (design-system element 16). Row one is the 28 px avatar in the track's colour with a ring that lights to the live level, and the name. Row two, shown on hover, on focus and whenever something is set, holds Mute (`volume-x`), Solo (`headphones`) and the level Scrub field. Muted shows a filled `volume-x` and greys the avatar and name; muted for you alone is dashed; a track silent only because another is soloed (an implied mute) is a dashed, unpressed Mute that says why; soloed shows a filled `headphones`. While the stem rebuilds the avatar's ring is hollow, and a `status` line gives the reason in the name's tip and in its spoken facts. A track that clipped in playback shows a danger ring and a badge until the host clears the light. The wide form (280 px) is the desktop mixer: the level and a meter are always shown. The phone form is a 56 px column with the avatar alone and a badge for what is set; a tap selects the track and the mix lives in the Mix sheet. Drag anywhere on the header except its controls to reorder, or press Shift with Up or Down on the select button; the column owns the drop line. Every callback takes the track's `id` first. A guest hears the mix but cannot change the level or a mix mute, and can still solo and mute for themselves. Under a coarse pointer row two is always shown below the name: Mute, Solo and the level, each a 44 px target, with the name on up to two lines and no reset dot on the level (a double tap resets it); a lane too short for two 44 px rows puts Mute and Solo beside the name and the level in the Mix sheet. A name cut by the column shows in full in a tip on hover and keyboard focus; the tip hangs beside the column level with the name, never over a header or its own Mute and Solo; it stays open while the pointer crosses the header onto it, a press on the name keeps it closed until the pointer leaves the name and through the focus the Inspector gives back, it follows its track when Shift with an arrow moves it, and Escape closes it once a held drag has taken its own Escape. Mute and Solo are 32 px on a desktop.\n\n**Motion.** None. Controls appear without easing.",
      },
    },
  },
};

export default meta;
type Story = StoryObj<typeof TrackHeader>;

const press = async (canvas: ReturnType<typeof within>, name: string) => {
  canvas.getByRole("button", { name: "Maya Okafor" }).focus();
  await userEvent.click(canvas.getByRole("button", { name }));
};

export const Default: Story = {
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    canvas.getByRole("button", { name: "Mute Maya Okafor" }).focus();
    await userEvent.keyboard("{Enter}");
    await press(canvas, "Solo Maya Okafor");
    await press(canvas, "Maya Okafor");
    canvas.getByRole("button", { name: "Maya Okafor" }).blur();
    await userEvent.tab();
    await new Promise((resolve) => requestAnimationFrame(resolve));
  },
};

const LONG_NAME = "Dr. Alexandra Montgomery-Fitzgerald (host, studio mic)";

const narrowColumn = (Story: () => React.JSX.Element) => (
  <div style={{ inlineSize: "10.5rem", margin: "var(--space-5)" }}>
    <Story />
  </div>
);

export const LongName: Story = {
  args: { name: LONG_NAME },
  decorators: [narrowColumn],
};

export const LongNameWithStatus: Story = {
  args: {
    name: LONG_NAME,
    rebuilding: true,
    status: "Stem out of date: trim changed",
  },
  decorators: [narrowColumn],
};

export const RightToLeftName: Story = {
  args: { name: "الدكتورة ألكسندرا مونتغمري فيتزجيرالد (المضيفة)" },
  decorators: [
    (Story) => (
      <div
        dir="rtl"
        style={{ inlineSize: "10.5rem", margin: "var(--space-5)" }}
      >
        <Story />
      </div>
    ),
  ],
};

export const Hover: Story = {
  play: async ({ canvasElement }) => {
    await userEvent.hover(
      within(canvasElement).getByRole("button", { name: "Maya Okafor" }),
    );
  },
};

export const Selected: Story = {
  args: { selected: true, level: -3 },
};

export const Muted: Story = {
  args: { mute: "saved" },
};

export const MutedForYou: Story = {
  args: { mute: "listen" },
};

export const Soloed: Story = {
  args: { solo: true },
};

export const ImpliedMute: Story = {
  args: { mute: "implied" },
};

export const Rebuilding: Story = {
  args: { rebuilding: true, playing: 0.4 },
};

export const StemOutOfDate: Story = {
  args: { rebuilding: true, status: "Stem out of date: trim changed" },
};

export const Clipped: Story = {
  args: { clipped: true, playing: 1 },
};

export const Playing: Story = {
  args: { playing: 0.65, level: -3 },
};

export const Wide: Story = {
  args: { form: "wide", playing: 0.55, level: -3, solo: true },
};

export const Phone: Story = {
  args: { form: "phone", mute: "saved" },
};

export const Reordering: Story = {
  args: { reorder: "lifted", onDragStart: fn(), onDragEnd: fn() },
  play: async ({ canvasElement }) => {
    within(canvasElement).getByRole("button", { name: "Maya Okafor" }).focus();
    await userEvent.keyboard("{Shift>}{ArrowDown}{/Shift}");
  },
};

export const DropLine: Story = {
  args: { reorder: "before" },
};

export const ReadOnly: Story = {
  args: { readOnly: true, mute: "saved", level: -3 },
};

export const ReadOnlyUnmuted: Story = {
  args: { readOnly: true, mute: "off", level: -3 },
};
