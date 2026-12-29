import type { Meta, StoryObj } from "@storybook/react-vite";
import { type ComponentProps, useState } from "react";
import { fireEvent, fn, waitFor, within } from "storybook/test";
import { recordMobileViewport } from "../../record/recordStoryDecorator";
import { openDialogViaLauncher } from "../../storybook/openDialog";
import { isolatedStoryParameters } from "../../storybook/storyLayout";
import { Button } from "../../ui/Button";
import { HostMcpDialog } from "./HostMcpDialog";
import { COPY_FAILED_MESSAGE } from "./hostMcp";

const previewUrl = "http://127.0.0.1:8765/mcp";

/** An answer from the host, `seconds` after the last request. */
const usedAgo = (seconds: number) => ({
  mounted: true,
  last_request_at: "2026-01-01T00:00:00Z",
  age_seconds: seconds,
});

function HostMcpPreview({
  initiallyOpen,
  ...args
}: ComponentProps<typeof HostMcpDialog> & { initiallyOpen: boolean }) {
  const [open, setOpen] = useState(initiallyOpen);
  return (
    <>
      <Button type="button" onClick={() => setOpen(true)}>
        Open agent connection
      </Button>
      <HostMcpDialog
        {...args}
        open={open}
        onClose={() => {
          setOpen(false);
          args.onClose();
        }}
      />
    </>
  );
}

const meta: Meta<typeof HostMcpDialog> = {
  title: "Templates/HostMcpDialog",
  component: HostMcpDialog,
  tags: ["autodocs"],
  parameters: { ...isolatedStoryParameters, layout: "padded" },
  args: {
    open: false,
    onClose: fn(),
    hasProject: true,
    mcpUrl: previewUrl,
    activityPreview: {
      mounted: true,
      last_request_at: null,
      age_seconds: null,
    },
  },
  argTypes: { open: { control: false } },
  render: (args, context) => (
    <HostMcpPreview {...args} initiallyOpen={context.viewMode === "story"} />
  ),
};

export default meta;
type Story = StoryObj<typeof HostMcpDialog>;

export const Ready: Story = {
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    await openDialog(canvasElement);
  },
};

/** Swap the clipboard for the story (click with fireEvent: userEvent installs its own); the returned function puts the original back. */
function stubClipboard(writeText: () => Promise<void>): () => void {
  const original = Object.getOwnPropertyDescriptor(navigator, "clipboard");
  Object.defineProperty(navigator, "clipboard", {
    configurable: true,
    value: { writeText },
  });
  return () => {
    if (original) Object.defineProperty(navigator, "clipboard", original);
    else Reflect.deleteProperty(navigator, "clipboard");
  };
}

export const Copied: Story = {
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    const restore = stubClipboard(() => Promise.resolve());
    try {
      const dialog = await openDialog(canvasElement);
      const copyUrl = within(dialog).getByRole("button", {
        name: "Copy address",
      });
      await waitFor(() => {
        if (document.activeElement !== copyUrl) {
          throw new Error("Focus has not landed");
        }
      });
      await fireEvent.click(copyUrl);
      await within(dialog).findByRole("button", { name: "Copied" });
      // The confirmation reverts by itself; the story ends on the reverted button.
      await waitFor(
        () => {
          if (within(dialog).queryByText("Copied address") !== null) {
            throw new Error("Still confirming the copy");
          }
          within(dialog).getByRole("button", { name: "Copy address" });
        },
        { timeout: 3000 },
      );
    } finally {
      restore();
    }
  },
};

export const CopyFailed: Story = {
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    const restore = stubClipboard(() =>
      Promise.reject(new DOMException("denied", "NotAllowedError")),
    );
    try {
      const dialog = await openDialog(canvasElement);
      await fireEvent.click(
        within(dialog).getByRole("button", { name: "Copy JSON" }),
      );
      await within(dialog).findByText(COPY_FAILED_MESSAGE);
    } finally {
      restore();
    }
  },
};

export const NoEpisode: Story = {
  args: { hasProject: false },
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    await openDialog(canvasElement);
  },
};

export const Phone: Story = {
  parameters: recordMobileViewport.parameters,
  globals: recordMobileViewport.globals,
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    await openDialog(canvasElement);
  },
};

async function openDialog(canvasElement: HTMLElement) {
  const dialog = await openDialogViaLauncher(
    canvasElement,
    "Open agent connection",
    "Connect agent",
  );
  return dialog;
}

export const NeverUsed: Story = {
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    await openDialog(canvasElement);
  },
};

export const UsedJustNow: Story = {
  args: { activityPreview: usedAgo(4) },
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    await openDialog(canvasElement);
  },
};

export const UsedMinutesAgo: Story = {
  args: { activityPreview: usedAgo(185) },
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    await openDialog(canvasElement);
  },
};

export const LastUsedHoursAgo: Story = {
  args: { activityPreview: usedAgo(3 * 3600 + 40) },
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    await openDialog(canvasElement);
  },
};

export const Unavailable: Story = {
  args: {
    activityPreview: {
      mounted: false,
      last_request_at: null,
      age_seconds: null,
    },
  },
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    await openDialog(canvasElement);
  },
};

export const AddressLargeText: Story = {
  decorators: [
    (StoryFn) => {
      document.documentElement.style.fontSize = "32px";
      return <StoryFn />;
    },
  ],
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    try {
      await openDialog(canvasElement);
    } finally {
      document.documentElement.style.fontSize = "";
    }
  },
};

export const ConfigOpen: Story = {
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    const dialog = await openDialog(canvasElement);
    await fireEvent.click(within(dialog).getByText("Use a configuration file"));
  },
};

export const PhoneConfigOpen: Story = {
  parameters: recordMobileViewport.parameters,
  globals: recordMobileViewport.globals,
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    const dialog = await openDialog(canvasElement);
    await fireEvent.click(within(dialog).getByText("Use a configuration file"));
  },
};
