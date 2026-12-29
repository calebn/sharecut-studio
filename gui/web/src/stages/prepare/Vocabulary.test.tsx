import { composeStory, setProjectAnnotations } from "@storybook/react-vite";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { userEvent as storyUser } from "storybook/test";
import { describe, expect, it, vi } from "vitest";
import preview from "../../../.storybook/preview";
import { NEAR_LIMIT_TERMS, SOME_TERMS, SPEAKER_NAMES } from "./prepareFixture";
import { Vocabulary, type VocabularyProps } from "./Vocabulary";
import * as stories from "./Vocabulary.stories";

function Held(props: Partial<VocabularyProps>) {
  const [terms, setTerms] = useState<readonly string[]>(props.terms ?? []);
  return (
    <Vocabulary
      speakers={SPEAKER_NAMES}
      {...props}
      terms={terms}
      onTermsChange={(next) => {
        setTerms(next);
        props.onTermsChange?.(next);
      }}
    />
  );
}

describe("Vocabulary", () => {
  it("names the section and leads with the speakers, which cannot be removed", () => {
    render(<Held terms={SOME_TERMS} />);
    expect(
      screen.getByRole("heading", { level: 2, name: "Help the transcriber" }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("listitem", { name: "Joss, speaker" }),
    ).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Remove Joss/ })).toBeNull();
    expect(
      screen.getByRole("button", { name: "Remove Quetzalcoatlus" }),
    ).toBeInTheDocument();
  });

  it("leaves out its own heading when Prepare draws one", () => {
    render(<Held heading={false} />);
    expect(screen.queryByRole("heading")).toBeNull();
  });

  it("shows no count until the limit is near, then says how many are left", () => {
    const { unmount } = render(<Held terms={SOME_TERMS} />);
    expect(screen.queryByText(/ left$/)).toBeNull();
    unmount();
    render(<Held terms={NEAR_LIMIT_TERMS} />);
    expect(screen.getByText("25 left")).toBeInTheDocument();
  });

  it("says plainly when the limit is reached and refuses the term", async () => {
    const user = userEvent.setup();
    const onTermsChange = vi.fn();
    render(<Held terms={NEAR_LIMIT_TERMS} onTermsChange={onTermsChange} />);
    await user.type(
      screen.getByRole("textbox", { name: "Names and terms" }),
      "Another very long term indeed{Enter}",
    );
    expect(
      screen.getAllByText("That is the limit. Remove a term to add more.")
        .length,
    ).toBeGreaterThan(0);
    expect(onTermsChange).not.toHaveBeenCalled();
  });

  it("counts the room that the show title takes", () => {
    render(<Held terms={NEAR_LIMIT_TERMS} reservedChars={10} />);
    expect(screen.getByText("13 left")).toBeInTheDocument();
  });

  it("offers Re-transcribe only after transcription has run", async () => {
    const user = userEvent.setup();
    const onRetranscribe = vi.fn();
    const { rerender } = render(
      <Vocabulary
        speakers={SPEAKER_NAMES}
        terms={[]}
        onTermsChange={vi.fn()}
        onRetranscribe={onRetranscribe}
      />,
    );
    expect(screen.queryByRole("button", { name: "Re-transcribe" })).toBeNull();
    rerender(
      <Vocabulary
        speakers={SPEAKER_NAMES}
        terms={[]}
        onTermsChange={vi.fn()}
        needsRetranscribe
        onRetranscribe={onRetranscribe}
      />,
    );
    expect(
      screen.getByText("Applies next time words are transcribed."),
    ).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Re-transcribe" }));
    expect(onRetranscribe).toHaveBeenCalledTimes(1);
  });
});

setProjectAnnotations(preview);

async function show(
  story: (typeof stories)[Exclude<keyof typeof stories, "default">],
) {
  const Story = composeStory({ ...story, play: undefined }, stories.default);
  const canvasElement = document.body.appendChild(
    document.createElement("div"),
  );
  await Story.run({ canvasElement });
  return {
    canvasElement,
    args: Story.args as NonNullable<typeof stories.default.args> &
      Record<string, unknown>,
  };
}

describe("Vocabulary stories", () => {
  it("empty story", async () => {
    const { args, canvasElement } = await show(stories.Empty);
    const canvas = within(canvasElement);
    expect(
      canvas.getByRole("heading", { level: 2, name: "Help the transcriber" }),
    ).toBeVisible();
    expect(
      canvas.getByRole("listitem", { name: "Maya Okafor, speaker" }),
    ).toBeVisible();
    const field = canvas.getByRole("textbox", { name: "Names and terms" });
    await storyUser.type(field, "Quetzalcoatlus{Enter}");
    expect(args.onTermsChange).toHaveBeenLastCalledWith(["Quetzalcoatlus"]);
    expect(canvas.queryByText(/ left$/)).toBeNull();
  });

  it("with chips story", async () => {
    const { canvasElement } = await show(stories.WithChips);
    const canvas = within(canvasElement);
    expect(
      canvas.getByRole("button", { name: "Remove Tessellate Systems" }),
    ).toBeVisible();
    expect(canvas.queryByRole("button", { name: /Remove Maya/ })).toBeNull();
  });

  it("near limit story", async () => {
    const { canvasElement } = await show(stories.NearLimit);
    const canvas = within(canvasElement);
    expect(canvas.getByText("25 left")).toBeVisible();
    const field = canvas.getByRole("textbox", { name: "Names and terms" });
    await storyUser.type(field, "Another very long term indeed{Enter}");
    expect(
      canvas.getAllByText("That is the limit. Remove a term to add more.")[0],
    ).toBeVisible();
  });

  it("after transcribe story", async () => {
    const { args, canvasElement } = await show(stories.AfterTranscribe);
    const canvas = within(canvasElement);
    expect(
      canvas.getByText("Applies next time words are transcribed."),
    ).toBeVisible();
    await storyUser.click(
      canvas.getByRole("button", { name: "Re-transcribe" }),
    );
    expect(args.onRetranscribe).toHaveBeenCalled();
  });

  it("phone story", async () => {
    const { canvasElement } = await show(stories.Phone);
    const canvas = within(canvasElement);
    expect(canvas.getByRole("button", { name: "Re-transcribe" })).toBeVisible();
  });
});
