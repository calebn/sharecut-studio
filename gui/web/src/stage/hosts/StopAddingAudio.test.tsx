import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { expectNoA11yViolations } from "../../test/a11y";
import { expectTip } from "../../test/expectTip";
import { BUSY_REASON } from "../../ui/disabledReason";
import { StopAddingAudio, type StopAddingAudioProps } from "./StopAddingAudio";

function mount(over: Partial<StopAddingAudioProps> = {}) {
  const onStop = vi.fn();
  const props = {
    name: "Dara",
    audio: "can_refuse" as const,
    busy: false,
    onStop,
    ...over,
  };
  const view = render(<StopAddingAudio {...props} />);
  const update = (next: Partial<StopAddingAudioProps>) =>
    view.rerender(<StopAddingAudio {...props} {...next} />);
  return { ...view, onStop, update };
}

const ask = () =>
  screen.getByRole("button", { name: "Stop adding recordings from Dara" });

describe("StopAddingAudio", () => {
  it("asks first, and keeping returns focus to the button", async () => {
    const user = userEvent.setup();
    const { container, onStop } = mount();
    await expectNoA11yViolations(container);
    ask().focus();
    await user.keyboard("{Enter}");
    expect(
      screen.getByRole("group", {
        name: "Stop adding recordings from Dara? Audio still uploading or in temporary storage won't be added. Anything already in the episode, or already received from their page, stays, but their room tone is added only if a take of theirs is kept. You can't undo this.",
      }),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Keep adding" })).toHaveFocus();
    expect(screen.getByRole("button", { name: "Stop adding" })).toHaveClass(
      "danger",
    );
    await expectNoA11yViolations(container);
    await user.keyboard("{Enter}");
    expect(ask()).toHaveFocus();
    expect(onStop).not.toHaveBeenCalled();
  });

  it("moves focus to the sentence once the refusal shows", async () => {
    const user = userEvent.setup();
    const { container, onStop, update } = mount();
    await user.click(ask());
    await user.click(screen.getByRole("button", { name: "Stop adding" }));
    expect(onStop).toHaveBeenCalledOnce();
    update({ audio: "refused" });
    expect(
      screen.getByText(
        "ShareCut won't accept any more audio from Dara in this recording session.",
      ),
    ).toHaveFocus();
    expect(screen.queryByRole("button")).toBeNull();
    await expectNoA11yViolations(container);
  });

  it("takes no focus for a refusal made before", () => {
    mount({ audio: "refused" });
    expect(document.body).toHaveFocus();
  });

  it("cannot be asked while the row is busy", async () => {
    mount({ busy: true });
    await expectTip(ask(), BUSY_REASON);
  });
});
