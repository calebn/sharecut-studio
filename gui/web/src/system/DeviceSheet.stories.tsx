import type { Meta, StoryObj } from "@storybook/react-vite";
import { fn, userEvent, within } from "storybook/test";
import { isolatedStoryParameters } from "../storybook/storyLayout";
import { useArgState } from "../test/storyDialog";
import { DeviceSheet, type DeviceSheetProps } from "./DeviceSheet";
import type { DeviceMic, DeviceOutput } from "./deviceSheetModel";
import { RoomView } from "./RoomView";
import type { RoomPerson } from "./roomViewModel";

// Fixtures for every story below. Stubbed state only: nothing here is wired.
const ANNEKE = { name: "Anneke de Vries", colorIndex: 1 };
const MAYA = { name: "Maya Okafor", colorIndex: 0 };

const IN_ROOM: RoomPerson[] = [
  { role: "host", person: MAYA, presence: "live", connection: "good" },
  {
    id: "you",
    role: "guest",
    person: ANNEKE,
    you: true,
    presence: "live",
    connection: "good",
    level: 0.35,
  },
];

const MIC_READY = {
  status: "ready",
  input: "MacBook Pro Microphone",
  level: 0.35,
  devices: [
    { id: "builtin", label: "MacBook Pro Microphone" },
    { id: "usb", label: "Shure MV7" },
  ],
  inputId: "builtin",
} satisfies DeviceMic;

const OUTPUT_READY = {
  supported: true,
  devices: [
    { id: "builtin", label: "MacBook Pro Speakers" },
    { id: "headset", label: "Jabra Evolve2 Headset" },
  ],
  selectedId: "headset",
} satisfies DeviceOutput;

const TONE_IDLE = {
  state: "idle",
  label: "Record 1 minute of room tone",
} as const;

/** The room the sheet opens over, with the viewer's own tile in it. */
function Devices(args: DeviceSheetProps) {
  const [headphones, setHeadphones] = useArgState(args.headphones ?? "unset");
  return (
    <div style={{ blockSize: "44rem", inlineSize: "100%" }}>
      <RoomView
        lookingIn={0}
        seat="guest"
        title="Episode 14: the one about the mic"
        people={IN_ROOM}
        phase={{ kind: "waiting", host: "Maya" }}
        viewerWidth={args.viewerWidth === "phone" ? "phone" : "desktop"}
        notes={[]}
        selfId="p_anneke"
        onSendNote={fn()}
      />
      <DeviceSheet
        {...args}
        headphones={headphones}
        onHeadphonesChange={setHeadphones}
      />
    </div>
  );
}

const meta: Meta<DeviceSheetProps> = {
  title: "Stages/Record/DeviceSheet",
  component: DeviceSheet,
  tags: ["autodocs"],
  render: (args) => <Devices {...args} />,
  args: {
    viewerWidth: "desktop",
    mic: MIC_READY,
    tone: TONE_IDLE,
    onMicAction: fn(),
    onInputChange: fn(),
    onOutputChange: fn(),
    onRecordRoomTone: fn(),
    onClose: fn(),
  },
  parameters: {
    ...isolatedStoryParameters,
    docs: {
      ...isolatedStoryParameters.docs,
      description: {
        component:
          "Opened by pressing your own tile, or from the room's More menu. One Sheet over the live room: the microphone row (input menu when there is at least one input, a level meter with a clip tick, and the same states as the Join sheet's mic row), the headphone toggle where the seat has one, a Speaker menu only where the browser can route the room's audio (absent, not disabled, elsewhere), and Record room tone (1 minute, for someone who joined after the countdown). Every control applies as it changes, so there is no Apply. The input menu locks while a take is running, and room tone waits for the gap between takes. Desktop is a centred card; the phone is a bottom Sheet. Presentational: the caller owns the microphone, the meter and the room tone.",
      },
    },
  },
};

export default meta;
type Story = StoryObj<DeviceSheetProps>;

const sheet = async () => {
  const dialog = await within(document.body).findByRole("dialog", {
    name: "Devices",
  });

  return within(dialog);
};

export const Ready: Story = {
  args: { headphones: "on" },
  play: async ({ viewMode }) => {
    if (viewMode === "docs") return;
    const dialog = await sheet();

    await userEvent.click(dialog.getByRole("button", { name: /^Input:/ }));
    await userEvent.click(
      await within(document.body).findByRole("menuitemradio", {
        name: "Shure MV7",
      }),
    );

    await userEvent.click(
      dialog.getByRole("button", { name: "Record 1 minute of room tone" }),
    );
  },
};

export const Denied: Story = {
  args: { mic: { status: "denied" } },
  play: async ({ viewMode }) => {
    if (viewMode === "docs") return;
    const dialog = await sheet();

    await userEvent.click(
      dialog.getByRole("button", { name: "How to allow the microphone" }),
    );
  },
};

export const PromptSlow: Story = {
  args: { mic: { status: "prompting", slow: true } },
  play: async ({ viewMode }) => {
    if (viewMode === "docs") return;
    const dialog = await sheet();

    await userEvent.click(
      dialog.getByRole("button", { name: "Retry microphone" }),
    );
  },
};

export const InputLost: Story = {
  args: { mic: { status: "lost", detail: "Microphone disconnected." } },
  play: async ({ viewMode }) => {
    if (viewMode === "docs") return;
    const dialog = await sheet();

    await userEvent.click(
      dialog.getByRole("button", { name: "Retry microphone" }),
    );
  },
};

export const NoInput: Story = {
  args: { mic: { status: "none" } },
  play: async ({ viewMode }) => {
    if (viewMode === "docs") return;
    const dialog = await sheet();

    await userEvent.click(
      dialog.getByRole("button", { name: "Retry microphone" }),
    );
  },
};

export const RoomToneTooLoud: Story = {
  args: {
    tone: {
      state: "too-loud",
      label: "Record 1 minute of room tone",
      message: "Too loud: is something playing?",
    },
  },
};

export const RoomToneTooShort: Story = {
  args: {
    tone: {
      state: "too-short",
      label: "Record 1 minute of room tone",
      message: "Too short, record at least 10 seconds",
    },
  },
};

export const RoomToneCapturing: Story = {
  args: {
    tone: {
      state: "capturing",
      label: "Record 1 minute of room tone",
      message: "Stay quiet · 0:42",
      progress: 0.3,
    },
    onEndRoomToneEarly: fn(),
    onCancelRoomTone: fn(),
  },
  play: async ({ viewMode }) => {
    if (viewMode === "docs") return;
    const dialog = await sheet();

    await userEvent.click(dialog.getByRole("button", { name: "End early" }));

    await userEvent.click(dialog.getByRole("button", { name: "Cancel" }));
  },
};

export const Phone: Story = {
  args: { viewerWidth: "phone", headphones: "on" },
  globals: { viewport: { value: "mobile360", isRotated: false } },
  play: async ({ viewMode }) => {
    if (viewMode === "docs") return;
    const dialog = await sheet();
    await userEvent.click(dialog.getByRole("button", { name: /^Input:/ }));
    await dialog.findByRole("menu", { name: "Input" });
  },
};

export const PhoneNotWearingHeadphones: Story = {
  args: {
    viewerWidth: "phone",
    headphones: "off",
    headphonesRule: "choice",
  },
  globals: { viewport: { value: "mobile360", isRotated: false } },
};

export const WithSpeaker: Story = {
  args: { output: OUTPUT_READY },
  play: async ({ viewMode }) => {
    if (viewMode === "docs") return;
    const dialog = await sheet();
    const menu = dialog.getByRole("combobox", { name: "Speaker" });

    await userEvent.selectOptions(menu, "builtin");
  },
};

export const SpeakerFellBack: Story = {
  args: {
    output: {
      ...OUTPUT_READY,
      selectedId: "",
      error: "Couldn't switch speakers. Using the default.",
    },
  },
};

export const NoSpeakerMenu: Story = {
  args: { output: { ...OUTPUT_READY, supported: false } },
};
