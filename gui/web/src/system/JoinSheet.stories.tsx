import type { Meta, StoryObj } from "@storybook/react-vite";
import { expect, fn, userEvent, waitFor, within } from "storybook/test";
import { isolatedStoryParameters } from "../storybook/storyLayout";
import { useArgState } from "../test/storyDialog";
import { JoinSheet, type JoinSheetProps } from "./JoinSheet";
import { RoomView } from "./RoomView";
import type { RoomPhase } from "./roomPhase";
import type { RoomPerson } from "./roomViewModel";

// Fixtures for every story below. Stubbed state only: nothing here is wired.
const MAYA = { name: "Maya Okafor", colorIndex: 0 };
const ANNEKE = { name: "Anneke de Vries", colorIndex: 1 };
const ROSA = { name: "Rosa Diaz", colorIndex: 2 };

const HOST: RoomPerson = {
  role: "host",
  person: MAYA,
  presence: "live",
  connection: "good",
  level: 0.4,
};
const ANNEKE_GUEST: RoomPerson = {
  role: "guest",
  person: ANNEKE,
  presence: "live",
  connection: "good",
  level: 0.1,
};
const ROSA_PRODUCER: RoomPerson = {
  role: "producer",
  person: ROSA,
  presence: "live",
};
const IN_ROOM = [HOST, ANNEKE_GUEST, ROSA_PRODUCER];

const WAITING: RoomPhase = { kind: "waiting", host: "Maya" };
const LIVE: RoomPhase = { kind: "live", take: 1, clockSec: 252 };

type StoryArgs = JoinSheetProps & {
  phase: RoomPhase;
  /** The room behind the sheet; the sheet itself follows the viewport. */
  roomWidth?: "desktop" | "phone";
};

const PHONE = { viewport: { value: "mobile360", isRotated: false } };

const MIC_READY = {
  status: "ready",
  input: "MacBook Pro Microphone",
  level: 0.35,
} as const;

/** The room the sheet opens over: the people already here, no seat of the viewer's own. */
function Join({ phase, roomWidth = "desktop", ...args }: StoryArgs) {
  const [name, setName] = useArgState(args.name);
  const [headphones, setHeadphones] = useArgState(args.headphones ?? "unset");
  return (
    <div style={{ blockSize: "44rem", inlineSize: "100%" }}>
      <RoomView
        lookingIn={0}
        seat={args.seat}
        title="Episode 14: the one about the mic"
        people={IN_ROOM}
        phase={phase}
        viewerWidth={roomWidth}
        notes={[]}
        selfId=""
        onSendNote={fn()}
      />
      <JoinSheet
        {...args}
        name={name}
        onNameChange={setName}
        headphones={headphones}
        onHeadphonesChange={setHeadphones}
      />
    </div>
  );
}

const meta: Meta<StoryArgs> = {
  title: "Stages/Record/JoinSheet",
  component: JoinSheet,
  tags: ["autodocs"],
  render: (args) => <Join {...args} />,
  args: {
    seat: "guest",
    here: IN_ROOM.map(({ person, role }) => ({ person, role })),
    host: "Maya Okafor",
    lookingIn: 0,
    name: "Jon",
    mic: { status: "idle" },
    headphones: "off",
    phase: WAITING,
    onNameChange: fn(),
    onHeadphonesChange: fn(),
    onMicAction: fn(),
    onJoin: fn(),
    onDecline: fn(),
  },
  parameters: {
    ...isolatedStoryParameters,
    docs: {
      ...isolatedStoryParameters.docs,
      description: {
        component:
          "The pre-join sheet over a live room: the title and a row of avatars say who is here, then rows that check themselves off (name, microphone, headphones, each a Status row), the consent line with a Details disclosure, one primary and Not now. The primary stays disabled and names the first row still to do. A producer sees one name row, the headphone glyph and \"You'll listen and comment. You won't be recorded.\" with Join to listen. One Dialog: a card from 600 px, a bottom sheet under it. The card is 400 wide, 96 from the top, with the room visible around it. The sheet rises from the bottom as tall as its rows, at most 88% of the screen, with the room's header showing above it. A press beside the sheet does nothing, and there is one Close. Presentational: the caller owns the name, the microphone and the join itself, and Not now, Escape and Close all decline.\n\n**Motion.** None yet. Later: a row's glyph turns into its check with `--motion-state`, the meter follows the live level, and the clip tick fades out after 2 s.",
      },
    },
  },
};

export default meta;
type Story = StoryObj<StoryArgs>;

/** True once the element and every ancestor are fully opaque. */
const opaque = (element: Element | null): boolean => {
  for (let node = element; node; node = node.parentElement) {
    if (Number(getComputedStyle(node).opacity || 1) < 1) return false;
  }
  return true;
};

/**
 * The open sheet, once its ~150 ms fade-in has settled and its initial focus
 * has landed (it moves on the next frame and would steal typed keys):
 * toBeVisible reads opacity, which jsdom never animates but a real browser does.
 */
const sheet = async () => {
  const dialog = await within(document.body).findByRole("dialog", {
    name: "Maya, Anneke and Rosa are here",
  });
  // The fade is on the panel inside the dialog root, so check from there up.
  const panel = dialog.querySelector(".sys-join-dialog") ?? dialog;
  await waitFor(() => expect(opaque(panel)).toBe(true));
  await waitFor(() =>
    expect(dialog.contains(document.activeElement)).toBe(true),
  );
  return within(dialog);
};

const rowState = (step: string) =>
  document
    .querySelector(`[data-step="${step}"] .sys-status`)
    ?.getAttribute("data-state");

export const GuestPreMic: Story = {
  play: async ({ viewMode }) => {
    if (viewMode === "docs") return;
    const dialog = await sheet();
    await expect(
      dialog.getByRole("button", { name: "Join and record" }),
    ).toBeDisabled();
    await expect(dialog.getByText("Allow your microphone first")).toBeVisible();
    await expect(rowState("name")).toBe("done");
    await expect(rowState("mic")).toBe("queued");
    await expect(
      dialog.getByRole("button", { name: "Allow microphone" }),
    ).toBeVisible();
  },
};

export const GuestPrompting: Story = {
  args: { mic: { status: "prompting" } },
  play: async ({ viewMode }) => {
    if (viewMode === "docs") return;
    const dialog = await sheet();
    await expect(
      dialog.getAllByText("Waiting for your browser…")[0],
    ).toBeVisible();
    await expect(rowState("mic")).toBe("running");
    await expect(dialog.getByText("Answer your browser first")).toBeVisible();
  },
};

export const GuestPromptSlow: Story = {
  args: { mic: { status: "prompting", slow: true } },
  play: async ({ args, viewMode }) => {
    if (viewMode === "docs") return;
    const dialog = await sheet();
    await expect(rowState("mic")).toBe("needs-you");
    await expect(
      dialog.getAllByText(
        "Still waiting. Check your browser's permission prompt.",
      )[0],
    ).toBeVisible();
    await expect(dialog.getByText("Answer your browser first")).toBeVisible();
    await userEvent.click(
      dialog.getByRole("button", { name: "Retry microphone" }),
    );
    await expect(args.onMicAction).toHaveBeenCalledWith("retry");
  },
};

export const GuestDenied: Story = {
  args: { mic: { status: "denied" } },
  play: async ({ args, viewMode }) => {
    if (viewMode === "docs") return;
    const dialog = await sheet();
    await expect(dialog.getByText("Microphone blocked")).toBeVisible();
    await userEvent.click(
      dialog.getByRole("button", { name: "How to allow the microphone" }),
    );
    await expect(args.onMicAction).toHaveBeenCalledWith("how-to");
  },
};

export const GuestInputLost: Story = {
  args: { mic: { status: "lost" }, headphones: "on" },
  play: async ({ args, viewMode }) => {
    if (viewMode === "docs") return;
    const dialog = await sheet();
    await expect(rowState("mic")).toBe("failed");
    await userEvent.click(
      dialog.getByRole("button", { name: "Retry microphone" }),
    );
    await expect(args.onMicAction).toHaveBeenCalledWith("retry");
  },
};

export const GuestReady: Story = {
  args: { mic: MIC_READY, headphones: "on" },
  play: async ({ args, viewMode }) => {
    if (viewMode === "docs") return;
    const dialog = await sheet();
    await expect(rowState("name")).toBe("done");
    await expect(rowState("mic")).toBe("done");
    await expect(rowState("headphones")).toBe("done");
    await expect(
      dialog.getByText(/recorded in full quality on this device/),
    ).toBeVisible();
    const join = dialog.getByRole("button", { name: "Join and record" });
    await expect(join).toBeEnabled();
    await userEvent.click(join);
    await expect(args.onJoin).toHaveBeenCalledTimes(1);
  },
};

/**
 * A room whose live media is end-to-end encrypted, opened in a browser that
 * can't encrypt (#6557): a line before Join says they won't hear the room,
 * that they can still record, and which browsers would let them hear it.
 * Joining still records.
 */
export const GuestCantHearBrowser: Story = {
  args: { mic: MIC_READY, headphones: "on", liveLock: "unsupported" },
  play: async ({ args, viewMode }) => {
    if (viewMode === "docs") return;
    const dialog = await sheet();
    await expect(
      dialog.getByText(
        /You won't hear the room in this browser\. You can still record\./,
      ),
    ).toBeVisible();
    await userEvent.click(
      dialog.getByRole("button", { name: "Join and record" }),
    );
    await expect(args.onJoin).toHaveBeenCalledTimes(1);
  },
};

/** The same room from a link without its keys: ask the host for it again (#6557). */
export const GuestCantHearLink: Story = {
  args: { mic: MIC_READY, headphones: "on", liveLock: "no-link-keys" },
  play: async ({ viewMode }) => {
    if (viewMode === "docs") return;
    const dialog = await sheet();
    await expect(
      dialog.getByText(
        "This link is incomplete, so you won't hear the room. You can still record. Ask the host for the link again.",
      ),
    ).toBeVisible();
  },
};

export const GuestJoiningLiveTake: Story = {
  args: { mic: MIC_READY, headphones: "on", take: "recording" },
  play: async ({ viewMode }) => {
    if (viewMode === "docs") return;
    const dialog = await sheet();
    await expect(
      dialog.getByText(
        "Maya is already recording. You'll be recorded from the moment you join.",
      ),
    ).toBeVisible();
  },
};

export const GuestJoiningPausedTake: Story = {
  args: { mic: MIC_READY, headphones: "on", take: "paused" },
  play: async ({ viewMode }) => {
    if (viewMode === "docs") return;
    const dialog = await sheet();
    await expect(
      dialog.getByText(
        "The take is paused. You'll be recorded when it resumes.",
      ),
    ).toBeVisible();
  },
};

export const GuestPhoneJoiningLiveTake: Story = {
  args: {
    roomWidth: "phone",
    mic: MIC_READY,
    headphones: "on",
    take: "recording",
  },
  globals: PHONE,
};

export const GuestLookingIn: Story = {
  args: { mic: MIC_READY, headphones: "on", lookingIn: 1 },
  play: async ({ viewMode }) => {
    if (viewMode === "docs") return;
    const dialog = await sheet();
    await userEvent.click(dialog.getByRole("button", { name: "Details" }));
    await expect(
      dialog.getByText(/Someone with the producer link is looking in/),
    ).toBeVisible();
  },
};

export const GuestClippedDuringCheck: Story = {
  args: {
    mic: { ...MIC_READY, level: 1, clipped: true },
    headphones: "on",
  },
  play: async ({ viewMode }) => {
    if (viewMode === "docs") return;
    const dialog = await sheet();
    await expect(
      dialog.getByText("Too loud. Move back a little."),
    ).toBeVisible();
    await expect(
      dialog.getByRole("button", { name: "Join and record" }),
    ).toBeEnabled();
  },
};

export const GuestLowStorage: Story = {
  args: { mic: MIC_READY, headphones: "on", lowStorage: true },
  play: async ({ viewMode }) => {
    if (viewMode === "docs") return;
    const dialog = await sheet();
    await expect(
      dialog.getByText("Low space on this device. Close other tabs."),
    ).toBeVisible();
  },
};

export const GuestStorageBlocked: Story = {
  args: {
    mic: MIC_READY,
    headphones: "on",
    blocker: {
      text: "This browser can't keep a recording on this device.",
      action: { label: "Retry storage check" },
    },
    onBlockerAction: fn(),
  },
  play: async ({ args, viewMode }) => {
    if (viewMode === "docs") return;
    const dialog = await sheet();
    await expect(rowState("storage")).toBe("failed");
    await expect(
      dialog.getByRole("button", { name: "Join and record" }),
    ).toBeDisabled();
    await expect(dialog.getByText("Fix storage first")).toBeVisible();
    await userEvent.click(
      dialog.getByRole("button", { name: "Retry storage check" }),
    );
    await expect(args.onBlockerAction).toHaveBeenCalledTimes(1);
  },
};

export const GuestStaleInput: Story = {
  args: {
    mic: {
      ...MIC_READY,
      devices: [
        { id: "usb", label: "USB Condenser" },
        { id: "built-in", label: "MacBook Pro Microphone" },
      ],
      inputId: "",
    },
    micNotes: [
      "Your saved microphone isn't available, so the default input is in use.",
    ],
    headphones: "on",
    onInputChange: fn(),
  },
  play: async ({ args, viewMode }) => {
    if (viewMode === "docs") return;
    const dialog = await sheet();
    await expect(
      dialog.getByText(/saved microphone isn't available/),
    ).toBeVisible();
    await userEvent.click(
      dialog.getByRole("button", { name: "Input: Default" }),
    );
    await userEvent.click(
      await within(document.body).findByRole("menuitemradio", {
        name: "USB Condenser",
      }),
    );
    await expect(args.onInputChange).toHaveBeenCalledWith("usb");
  },
};

export const GuestRejoin: Story = {
  args: { mic: MIC_READY, headphones: "on" },
  play: async ({ viewMode }) => {
    if (viewMode === "docs") return;
    const dialog = await sheet();
    await waitFor(() =>
      expect(
        dialog.getByRole("button", { name: "Join and record" }),
      ).toHaveFocus(),
    );
  },
};

export const GuestJoining: Story = {
  args: { mic: MIC_READY, headphones: "on", joining: true, phase: LIVE },
  play: async ({ viewMode }) => {
    if (viewMode === "docs") return;
    const dialog = await sheet();
    const join = dialog.getByRole("button", { name: "Joining…" });
    await expect(join).toHaveAttribute("aria-disabled", "true");
    await expect(join).toHaveAttribute("aria-busy", "true");
  },
};

export const GuestPhone: Story = {
  args: { roomWidth: "phone", name: "" },
  globals: PHONE,
  play: async ({ viewMode }) => {
    if (viewMode === "docs") return;
    const dialog = await sheet();
    await expect(dialog.getByText("Add your name first")).toBeVisible();
    await userEvent.type(
      dialog.getByRole("textbox", { name: "Your name" }),
      "Jon",
    );
    await waitFor(() => expect(rowState("name")).toBe("done"));
    await expect(dialog.getByText("Allow your microphone first")).toBeVisible();
  },
};

export const GuestPhoneDenied: Story = {
  args: { roomWidth: "phone", mic: { status: "denied" } },
  globals: PHONE,
  play: async ({ viewMode }) => {
    if (viewMode === "docs") return;
    const dialog = await sheet();
    await waitFor(() =>
      expect(
        dialog.getByRole("button", { name: "How to allow the microphone" }),
      ).toHaveFocus(),
    );
    await expect(
      dialog.getByRole("button", { name: "Join and record" }),
    ).toBeDisabled();
    await expect(
      dialog.getByText("Unblock your microphone first"),
    ).toBeVisible();
  },
};

export const GuestReturnVisit: Story = {
  args: { roomWidth: "phone", name: "Ava Okafor" },
  globals: PHONE,
  play: async ({ viewMode }) => {
    if (viewMode === "docs") return;
    const dialog = await sheet();
    await expect(
      dialog.getByRole("textbox", { name: "Your name" }),
    ).toHaveValue("Ava Okafor");
    await waitFor(() =>
      expect(
        dialog.getByRole("button", { name: "Allow microphone" }),
      ).toHaveFocus(),
    );
  },
};

export const GuestPhoneReady: Story = {
  args: { roomWidth: "phone", mic: MIC_READY, headphones: "on" },
  globals: PHONE,
  play: async ({ viewMode }) => {
    if (viewMode === "docs") return;
    const dialog = await sheet();
    await expect(
      dialog.getByRole("button", { name: "Join and record" }),
    ).toBeEnabled();
  },
};

export const PhoneHeadphonesUnset: Story = {
  args: {
    roomWidth: "phone",
    mic: MIC_READY,
    headphones: "unset",
    headphonesRule: "choice",
  },
  globals: PHONE,
  play: async ({ viewMode }) => {
    if (viewMode === "docs") return;
    const dialog = await sheet();
    await expect(
      dialog.getByRole("button", { name: "I'm not wearing headphones" }),
    ).toHaveAttribute("aria-pressed", "false");
    await expect(
      dialog.getByRole("button", { name: "Join and record" }),
    ).toBeDisabled();
  },
};

export const PhoneNotWearingHeadphones: Story = {
  args: {
    roomWidth: "phone",
    mic: MIC_READY,
    headphones: "off",
    headphonesRule: "choice",
  },
  globals: PHONE,
  play: async ({ viewMode }) => {
    if (viewMode === "docs") return;
    const dialog = await sheet();
    await expect(
      dialog.getByText(/Others may hear their own echo/),
    ).toBeVisible();
    await expect(
      dialog.getByRole("button", { name: "Join and record" }),
    ).toBeEnabled();
  },
};

export const Producer: Story = {
  args: { seat: "producer", name: "Rosa Diaz" },
  play: async ({ args, viewMode }) => {
    if (viewMode === "docs") return;
    const dialog = await sheet();
    await expect(
      dialog.getByText("You'll listen and comment. You won't be recorded."),
    ).toBeVisible();
    await expect(dialog.queryByText("Microphone")).toBeNull();
    await userEvent.click(
      dialog.getByRole("button", { name: "Join to listen" }),
    );
    await expect(args.onJoin).toHaveBeenCalledTimes(1);
  },
};

/** A producer in a browser that can't encrypt the room's live media (#6557): nothing to listen to here. */
export const ProducerCantHear: Story = {
  args: { seat: "producer", name: "Rosa Diaz", liveLock: "unsupported" },
  play: async ({ viewMode }) => {
    if (viewMode === "docs") return;
    const dialog = await sheet();
    await expect(
      dialog.getByText(
        "You won't hear the room in this browser. To hear it, update this browser or switch to a current Chrome, Edge, Firefox or Safari.",
      ),
    ).toBeVisible();
  },
};

export const ProducerSeenByRoom: Story = {
  args: { seat: "producer", name: "Rosa Diaz", seenByRoom: true },
  play: async ({ viewMode }) => {
    if (viewMode === "docs") return;
    const dialog = await sheet();
    await expect(
      dialog.getByText("The room can see that someone is looking in."),
    ).toBeVisible();
  },
};

export const ProducerJoining: Story = {
  args: { seat: "producer", name: "Rosa Diaz", joining: true },
  play: async ({ viewMode }) => {
    if (viewMode === "docs") return;
    const dialog = await sheet();
    const join = dialog.getByRole("button", { name: "Joining…" });
    await expect(join).toHaveAttribute("aria-disabled", "true");
    await expect(join).toHaveAttribute("aria-busy", "true");
    await expect(dialog.getByRole("button", { name: "Not now" })).toBeEnabled();
  },
};

export const ProducerPhone: Story = {
  args: { seat: "producer", roomWidth: "phone", name: "" },
  globals: PHONE,
  play: async ({ viewMode }) => {
    if (viewMode === "docs") return;
    const dialog = await sheet();
    await expect(
      dialog.getByRole("button", { name: "Join to listen" }),
    ).toBeDisabled();
    await expect(dialog.getByText("Add your name first")).toBeVisible();
  },
};
