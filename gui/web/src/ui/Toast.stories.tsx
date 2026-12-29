import type { Meta, StoryObj } from "@storybook/react-vite";
import { useState } from "react";
import { fn } from "storybook/test";
import { recordMobileViewport } from "../record/recordStoryDecorator";
import { Button } from "./Button";
import { BUSY_REASON } from "./disabledReason";
import { Toast, type ToastState } from "./Toast";

const MESSAGE = "Resolved comment at 00:12";

function ToastPreview({
  message = MESSAGE,
  ...args
}: {
  onUndo?: () => void;
  onDismiss: () => void;
  undoDisabledReason?: string;
  message?: string;
}) {
  const [toast, setToast] = useState<ToastState | null>({ id: 1, message });
  return (
    <main aria-label="Comments">
      <Button
        type="button"
        onClick={() =>
          setToast((current) => ({
            id: (current?.id ?? 0) + 1,
            message,
          }))
        }
      >
        Show toast
      </Button>
      <Toast
        {...args}
        toast={toast}
        onUndo={
          args.onUndo
            ? () => {
                setToast(null);
                args.onUndo?.();
              }
            : undefined
        }
        onDismiss={() => {
          setToast(null);
          args.onDismiss();
        }}
      />
    </main>
  );
}

const meta: Meta<typeof Toast> = {
  title: "Molecules/Toast",
  component: Toast,
  tags: ["autodocs"],
  args: { toast: null, onUndo: fn(), onDismiss: fn() },
  argTypes: { toast: { control: false } },
  render: (args) => <ToastPreview {...args} />,
};

export default meta;
type Story = StoryObj<typeof Toast>;

export const Shown: Story = {};

export const UndoAndDismiss: Story = {};

export const UndoUnavailable: Story = {
  args: { undoDisabledReason: BUSY_REASON },
};

export const UndoReadyAfterSave: Story = {
  args: { undoNote: "Undo ready after save" },
};

export const Phone: Story = {
  parameters: recordMobileViewport.parameters,
  globals: recordMobileViewport.globals,
};

export const WithoutUndo: Story = {
  render: (args) => (
    <ToastPreview onDismiss={args.onDismiss} message="Guest link copied" />
  ),
};
