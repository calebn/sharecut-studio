import type { Meta, StoryObj } from "@storybook/react-vite";
import { expect, fn, userEvent, waitFor, within } from "storybook/test";
import {
  portaledOverlayParameters,
  viewportStoryParameters,
} from "../../storybook/storyLayout";
import { SetupCard } from "./SetupCard";

const meta: Meta<typeof SetupCard> = {
  title: "Stages/Home/SetupCard",
  component: SetupCard,
  tags: ["autodocs"],
  args: {
    state: "needed",
    sizeLabel: "about 2 GB",
    onGetReady: fn(),
    onChoose: fn(),
    onCancel: fn(),
    onRetry: fn(),
    onNotNow: fn(),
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
    ...portaledOverlayParameters,
    docs: {
      ...viewportStoryParameters.docs,
      description: {
        component:
          'The Setup card on Home, shown only while models are missing. Needed: "Get ready" starts the one download, "Choose…" opens Models, and "Not now" in the more menu hides it until the next launch; Home then keeps a "Show setup" line above Recent while an episode waits for setup. Downloading is one progress row with the bytes, the time left and an x icon to cancel (40 px); while the first status is on its way the card draws nothing for 300 ms and then static grey blocks, never a "Checking" box; the person can import or record meanwhile. A failed download says why in one plain sentence with "Try again" and "Choose…"; the check error says what happened with "Try again". Neither shows raw error text. The size comes from the caller as words ("about 2 GB"). On an iPhone the needed line says "Transcription runs on this iPhone" instead of naming a computer. Missing audio tools show one row with "Check again" and offer no download. A browser or source install also links the setup guide; the packaged desktop app says to download ShareCut Studio again and links nothing; an iPhone says to reinstall (or names the incompatible app build versions without a guide link).\n\n**Motion.** The card changes state in place with `--motion-hover` on the bar fill; dismissing leaves with `--motion-panel`.',
      },
    },
  },
};

export default meta;
type Story = StoryObj<typeof SetupCard>;

export const NeededOnPhone: Story = {
  args: { sizeLabel: "about 190 MB", onPhone: true },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(
      canvas.getByText(
        "Transcription runs on this iPhone. One download, about 190 MB.",
      ),
    ).toBeVisible();
  },
};

export const Needed: Story = {
  play: async ({ args, canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.click(canvas.getByRole("button", { name: "Get ready" }));
    await expect(args.onGetReady).toHaveBeenCalledOnce();
    await userEvent.click(canvas.getByRole("button", { name: "Choose…" }));
    await expect(args.onChoose).toHaveBeenCalledOnce();
    await userEvent.click(
      canvas.getByRole("button", { name: "More about setup" }),
    );
    const body = within(document.body);
    await userEvent.click(body.getByRole("menuitem", { name: "Not now" }));
    await expect(args.onNotNow).toHaveBeenCalledOnce();
    await waitFor(() => expect(body.queryByRole("menu")).toBeNull());
  },
};
export const Downloading: Story = {
  args: {
    state: "downloading",
    progress: 0.55,
    detail: "1.1 of 2.0 GB · about 3 min",
  },
  play: async ({ args, canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.click(
      canvas.getByRole("button", { name: "Cancel the download" }),
    );
    await expect(args.onCancel).toHaveBeenCalledOnce();
  },
};
export const Checking: Story = {
  args: { state: "checking", sizeLabel: "" },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(canvas.queryByText("Get ShareCut ready")).toBeNull();
    await expect(canvas.queryByText(/Checking/)).toBeNull();
  },
};
export const Failed: Story = {
  args: {
    state: "failed",
    detail: "The download server doesn't have the speech model.",
  },
};
export const CheckError: Story = { args: { state: "check-error" } };
export const ToolsUnsupported: Story = {
  args: {
    state: "tools-unsupported",
    sizeLabel: "",
    detail: "ShareCut can't process audio on this device yet.",
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(
      canvas.getByText("ShareCut can't process audio on this device yet."),
    ).toBeVisible();
    await expect(canvas.queryByRole("button")).toBeNull();
  },
};
export const ToolsMissing: Story = {
  args: { state: "tools-missing", sizeLabel: "" },
  play: async ({ args, canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(
      canvas.queryByRole("button", { name: "Get ready" }),
    ).toBeNull();
    await expect(
      canvas.getByRole("link", { name: "Setup guide for the audio tools" }),
    ).toHaveAttribute("href", expect.stringContaining("setup.md"));
    await expect(
      canvas.getByRole("link", { name: "Setup guide for the audio tools" }),
    ).toHaveClass("sys-text-btn");
    await userEvent.click(canvas.getByRole("button", { name: "Check again" }));
    await expect(args.onRetry).toHaveBeenCalledOnce();
  },
};

export const ToolsWrongVersion: Story = {
  args: {
    state: "tools-missing",
    sizeLabel: "",
    versionProblem: {
      kind: "unsupported",
      found: { ffmpeg: "8.0.1", ffprobe: null },
      needed: "9.0.2",
    },
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(
      canvas.getByText(
        "This computer has FFmpeg 8.0.1, but ShareCut needs 9.0.2 or a later 9.x.",
      ),
    ).toBeVisible();
    await expect(
      canvas.queryByText("Reinstall ShareCut Studio to restore them."),
    ).toBeNull();
    await expect(
      canvas.getByRole("link", { name: "Setup guide for the audio tools" }),
    ).toHaveAttribute("href", expect.stringContaining("setup.md"));
  },
};

export const ToolsWrongVersionPhone: Story = {
  args: {
    state: "tools-missing",
    sizeLabel: "",
    onPhone: true,
    versionProblem: {
      kind: "unsupported",
      found: { ffmpeg: "8.0.1", ffprobe: null },
      needed: "9.0.2",
    },
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(
      canvas.getByText("Audio tools need a compatible version."),
    ).toBeVisible();
    await expect(
      canvas.getByText(
        "This app build has FFmpeg 8.0.1, but ShareCut needs 9.0.2 or a later 9.x.",
      ),
    ).toBeVisible();
    await expect(canvas.queryByText(/computer/)).toBeNull();
    await expect(
      canvas.queryByText("Reinstall ShareCut Studio to restore them."),
    ).toBeNull();
    await expect(canvas.queryByRole("link")).toBeNull();
  },
};

export const ToolsMissingDesktop: Story = {
  args: { state: "tools-missing", sizeLabel: "", desktop: true },
  play: async ({ args, canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(
      canvas.getByText("ShareCut's audio tools are missing."),
    ).toBeVisible();
    await expect(
      canvas.getByText(/Download ShareCut Studio again from where you got it/),
    ).toBeVisible();
    await expect(canvas.queryByRole("link")).toBeNull();
    await userEvent.click(canvas.getByRole("button", { name: "Check again" }));
    await expect(args.onRetry).toHaveBeenCalledOnce();
  },
};

export const ToolsMissingPhone: Story = {
  args: { state: "tools-missing", sizeLabel: "", onPhone: true },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(
      canvas.getByText("Reinstall ShareCut Studio to restore them."),
    ).toBeVisible();
    await expect(canvas.queryByRole("link")).toBeNull();
  },
};

export const Phone: Story = {};
