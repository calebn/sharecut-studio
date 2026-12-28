import type { Meta, StoryObj } from "@storybook/react-vite";
import { fn } from "storybook/test";
import { isolatedStoryParameters } from "../storybook/storyLayout";
import { DialogLauncher } from "../test/DialogLauncher";
import { openDialogByLauncher } from "../test/storyDialog";
import { AskDialogView } from "./AskDialogView";
import type { Answer, ConfirmQuestion } from "./ask";

const meta: Meta<typeof AskDialogView> = {
  title: "Organisms/AskDialog",
  component: AskDialogView,
  tags: ["autodocs"],
  parameters: isolatedStoryParameters,
  args: { onAnswer: fn() },
};

export default meta;
type Story = StoryObj<typeof AskDialogView>;

const REMOVE: ConfirmQuestion = {
  kind: "confirm",
  title: "Remove the Host track?",
  message: "Its clips leave the timeline.",
  keepLabel: "Keep track",
  actionLabel: "Remove track",
  danger: true,
};

function Launched({
  question,
  onAnswer,
}: {
  question: ConfirmQuestion;
  onAnswer: (answer: Answer) => void;
}) {
  return (
    <DialogLauncher label="Ask" initiallyOpen={false}>
      {(open, close) => (
        <AskDialogView
          question={open ? question : null}
          onAnswer={(answer) => {
            onAnswer(answer);
            close();
          }}
        />
      )}
    </DialogLauncher>
  );
}

export const Confirm: Story = {
  render: (args) => <Launched question={REMOVE} onAnswer={args.onAnswer} />,
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    await openDialogByLauncher(canvasElement, {
      launcherName: "Ask",
      dialogName: REMOVE.title,
    });
  },
};

const REMOVE_PERSON: ConfirmQuestion = {
  kind: "confirm",
  title: "Remove Dara from the room?",
  message:
    "They leave the room and can't rejoin with their link. What they recorded before this can still reach the project if they keep their page open; ticking the box below stops their audio that this computer hasn't received yet. Nothing they record after this will.",
  keepLabel: "Keep in room",
  actionLabel: "Remove",
  danger: true,
  option: {
    label: "Also stop adding recordings they already made",
    hint: "Audio still uploading or in temporary storage won't be added. Anything already in the episode, or already received from their page, stays, but their room tone is added only if a take of theirs is kept. You can't undo this.",
  },
};

export const ConfirmWithCheckbox: Story = {
  render: (args) => (
    <Launched question={REMOVE_PERSON} onAnswer={args.onAnswer} />
  ),
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    await openDialogByLauncher(canvasElement, {
      launcherName: "Ask",
      dialogName: REMOVE_PERSON.title,
    });
  },
};
