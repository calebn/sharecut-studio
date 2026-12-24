import type { Meta, StoryObj } from "@storybook/react-vite";
import { expect, fn, userEvent, within } from "storybook/test";
import { isolatedStoryParameters } from "../storybook/storyLayout";
import { inboxRow, savedReceipt, uploadingReceipt } from "../test/inbox/rows";
import { GuestInboxPanel } from "./GuestInboxPanel";
import { disclosureText, HINT_SEND_AGAIN } from "./inbox/receipt";
import { ROOM_TONE_TAKE_INDEX } from "./inbox/wire";

const consent = {
  linkKey: "link-1",
  keysChanged: false,
  disclosure: disclosureText("the host"),
};

const meta: Meta<typeof GuestInboxPanel> = {
  title: "Templates/Record · Guest inbox",
  component: GuestInboxPanel,
  parameters: { ...isolatedStoryParameters, layout: "padded" },
  args: {
    consent: null,
    rows: [],
    onAccept: fn(async () => {}),
    onSendAgain: fn(async () => {}),
  },
};

export default meta;
type Story = StoryObj<typeof GuestInboxPanel>;

export const Consent: Story = {
  args: { consent },
  play: async ({ canvasElement, args }) => {
    await userEvent.click(
      within(canvasElement).getByRole("button", {
        name: "Send to temporary storage",
      }),
    );
    await expect(args.onAccept).toHaveBeenCalledWith("link-1");
  },
};

export const LinkChanged: Story = {
  args: { consent: { ...consent, keysChanged: true } },
};

export const Uploading: Story = {
  args: {
    rows: [
      inboxRow({ receipt: uploadingReceipt }),
      inboxRow({
        takeIndex: ROOM_TONE_TAKE_INDEX,
        kind: "room_tone",
        attemptId: "attempt-tone",
      }),
    ],
  },
};

export const WaitingAndSaved: Story = {
  args: {
    rows: [
      inboxRow(),
      inboxRow({
        takeIndex: 1,
        attemptId: "attempt-2",
        receipt: savedReceipt,
      }),
    ],
  },
};

export const SendAgain: Story = {
  args: {
    rows: [
      inboxRow({
        receipt: {
          phase: "damaged",
          text: "This upload did not arrive intact",
          bytesStaged: 0,
          offersLocalSave: true,
          offersRetry: true,
          hint: HINT_SEND_AGAIN,
        },
      }),
    ],
  },
};

/** Nothing to list yet: another tab has to let go first. */
export const HeldElsewhere: Story = {
  args: { held: true },
};
