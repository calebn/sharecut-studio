import {
  act,
  createEvent,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { describe, expect, it, vi } from "vitest";
import { SourceCard, type SourceCardProps } from "./SourceCard";

function Card(props: Partial<SourceCardProps>) {
  const [name, setName] = useState(props.name ?? "");
  return (
    <SourceCard
      state="ready"
      index={2}
      fileName="track-2.wav"
      audioTime="5:11 of audio"
      onRemove={vi.fn()}
      {...props}
      name={name}
      onName={setName}
    />
  );
}

describe("SourceCard", () => {
  it("is a section whose controls are separate tab stops in order", async () => {
    render(<Card canSplit onMoveUp={vi.fn()} />);
    expect(screen.getByRole("region", { name: "Voice 2" })).toBeVisible();
    const order = [
      "Speaker name for voice 2",
      "Hear voice 2",
      "Split speakers for voice 2",
      "Remove voice 2",
      "More for voice 2",
    ];
    for (const label of order) {
      await userEvent.tab();
      expect(document.activeElement).toHaveAccessibleName(label);
    }
  });

  it("changes the Hear label from the index to the name", async () => {
    render(<Card />);
    expect(screen.getByRole("button", { name: /^Hear/ })).toHaveAccessibleName(
      "Hear voice 2",
    );
    await userEvent.type(screen.getByLabelText(/^Speaker name/), "Maya");
    expect(screen.getByRole("button", { name: /^Hear/ })).toHaveAccessibleName(
      "Hear Maya",
    );
    expect(screen.getByRole("region", { name: "Voice 2, Maya" })).toBeVisible();
  });

  it("keeps one Hear label while playing and presses it", () => {
    render(<Card name="Maya" playing />);
    const hear = screen.getByRole("button", { name: /^Hear/ });
    expect(hear).toHaveAccessibleName("Hear Maya");
    expect(hear).toHaveAttribute("aria-pressed", "true");
  });

  it("reads New · not processed yet for audio added after a run", () => {
    render(<Card name="Priya" state="new" audioTime="14:11 of audio" />);
    expect(screen.getByText("New")).toBeVisible();
    expect(
      screen.getByText("14:11 of audio · not processed yet"),
    ).toBeVisible();
    expect(screen.getByRole("button", { name: "Hear Priya" })).toBeVisible();
    expect(screen.queryByText("Ready")).toBeNull();
  });

  it("still says not processed yet when the length is not known", () => {
    render(<Card name="Priya" state="new" audioTime={undefined} />);
    expect(screen.getByText("Not processed yet")).toBeVisible();
  });

  it("omits aria-pressed from Hear while idle", () => {
    render(<Card name="Maya" playing={false} />);
    expect(screen.getByRole("button", { name: /^Hear/ })).not.toHaveAttribute(
      "aria-pressed",
    );
  });

  it("does not fill Split speakers with the accent", () => {
    render(<Card name="Maya" canSplit />);
    expect(
      screen.getByRole("button", { name: "Split speakers for Maya" }),
    ).not.toHaveClass("primary");
  });

  it("offers Replace audio and Merge from the More menu", async () => {
    const onMerge = vi.fn();
    const lanes = [
      { id: "ana", name: "Ana" },
      { id: "ben", name: "Ben" },
    ];
    render(<Card name="Maya" mergeInto={lanes} onMerge={onMerge} />);
    await userEvent.click(screen.getByRole("button", { name: /^More for/ }));
    expect(
      screen.getByRole("menuitem", { name: "Replace audio for Maya" }),
    ).toBeVisible();
    await userEvent.click(
      screen.getByRole("menuitem", { name: "Merge Maya into Ben" }),
    );
    expect(onMerge).toHaveBeenCalledWith("ben");
  });

  it("leaves Merge out of the More menu when nothing can merge", async () => {
    render(<Card name="Maya" />);
    await userEvent.click(screen.getByRole("button", { name: /^More for/ }));
    expect(
      screen.getByRole("menuitem", { name: "Replace audio for Maya" }),
    ).toBeVisible();
    expect(screen.queryByRole("menuitem", { name: /^Merge/ })).toBeNull();
  });

  it.each([
    ["uploading", "Uploading"],
    ["probing", "Checking file"],
    ["ready", "Ready"],
    ["needs-name", "Needs a name"],
    ["splitting", "Finding voices"],
  ] as const)("says %s in words", (state, text) => {
    render(<Card state={state} progress={0.3} />);
    expect(screen.getByText(text)).toBeVisible();
  });

  it("says the upload bar in words", () => {
    render(<Card state="uploading" progress={0.62} />);
    expect(screen.getByRole("progressbar")).toHaveAttribute(
      "aria-valuetext",
      "62 percent",
    );
  });

  it("reads voice time as audio, never a share", () => {
    render(<Card state="needs-name" />);
    expect(screen.getByText("5:11 of audio")).toBeVisible();
    expect(screen.queryByText(/share/i)).toBeNull();
  });

  it("shows the plain cause, Try again and Details when it failed", async () => {
    const onRetry = vi.fn();
    const onDetails = vi.fn();
    render(
      <Card
        state="failed"
        cause="This file has no audio in it."
        onRetry={onRetry}
        onDetails={onDetails}
      />,
    );
    expect(screen.getByText("This file has no audio in it.")).toBeVisible();
    await userEvent.click(screen.getByRole("button", { name: /^Try again/ }));
    await userEvent.click(screen.getByRole("button", { name: /^Details/ }));
    expect(onRetry).toHaveBeenCalled();
    expect(onDetails).toHaveBeenCalled();
    expect(screen.queryByRole("button", { name: /^Hear/ })).toBeNull();
    expect(
      screen.getByRole("button", { name: "Remove voice 2" }),
    ).toBeVisible();
  });

  it("hides the waveform from assistive tech", () => {
    const { container } = render(<Card />);
    expect(container.querySelector(".sys-source-wave")).toHaveAttribute(
      "aria-hidden",
      "true",
    );
  });

  it("says another voice has the same name", () => {
    render(<Card name="Sam" sameNameAs="Sam" />);
    expect(screen.getByText("Another voice is also called Sam.")).toBeVisible();
  });

  it("shows Split speakers only when the card can split", () => {
    const { rerender } = render(<Card />);
    expect(
      screen.queryByRole("button", { name: /^Split speakers/ }),
    ).toBeNull();
    rerender(<Card canSplit />);
    expect(
      screen.getByRole("button", { name: "Split speakers for voice 2" }),
    ).toBeVisible();
    rerender(<Card canSplit={false} />);
    expect(
      screen.queryByRole("button", { name: /^Split speakers/ }),
    ).toBeNull();
  });

  it("hides Split speakers while the card is splitting", () => {
    render(<Card state="splitting" canSplit />);
    expect(
      screen.queryByRole("button", { name: /^Split speakers/ }),
    ).toBeNull();
  });

  it("puts the card's name in Remove, Split speakers, Replace and Move", async () => {
    render(
      <Card name="Maya" canSplit onMoveUp={vi.fn()} onMoveDown={vi.fn()} />,
    );
    expect(screen.getByRole("button", { name: "Remove Maya" })).toBeVisible();
    expect(
      screen.getByRole("button", { name: "Split speakers for Maya" }),
    ).toBeVisible();
    await userEvent.click(
      screen.getByRole("button", { name: "More for Maya" }),
    );
    for (const name of [
      "Replace audio for Maya",
      "Move up for Maya",
      "Move down for Maya",
    ]) {
      expect(screen.getByRole("menuitem", { name })).toBeVisible();
    }
  });

  it("moves a card up and down from the More menu", async () => {
    const onMoveUp = vi.fn();
    const onMoveDown = vi.fn();
    render(<Card name="Maya" onMoveUp={onMoveUp} onMoveDown={onMoveDown} />);
    await userEvent.click(
      screen.getByRole("button", { name: "More for Maya" }),
    );
    await userEvent.click(screen.getByRole("menuitem", { name: /^Move up/ }));
    expect(onMoveUp).toHaveBeenCalledOnce();
    await userEvent.click(
      screen.getByRole("button", { name: "More for Maya" }),
    );
    await userEvent.click(screen.getByRole("menuitem", { name: /^Move down/ }));
    expect(onMoveDown).toHaveBeenCalledOnce();
  });

  it("leaves out Move at the ends of the session", async () => {
    render(<Card name="Maya" onMoveDown={vi.fn()} />);
    await userEvent.click(
      screen.getByRole("button", { name: "More for Maya" }),
    );
    expect(screen.queryByRole("menuitem", { name: /^Move up/ })).toBeNull();
    expect(screen.getByRole("menuitem", { name: /^Move down/ })).toBeVisible();
  });

  it("shows progress and Cancel while splitting, and no split controls", async () => {
    const onCancelSplit = vi.fn();
    render(
      <Card
        state="splitting"
        progress={0.4}
        splitDetail="Finding voices · 1 of 3"
        onCancelSplit={onCancelSplit}
        canSplit
      />,
    );
    expect(screen.getByText("Finding voices · 1 of 3")).toBeVisible();
    expect(
      screen.getByRole("progressbar", { name: "Finding voices" }),
    ).toHaveAttribute("aria-valuenow", "40");
    expect(screen.queryByRole("spinbutton")).toBeNull();
    expect(screen.queryByRole("button", { name: /^Split/ })).toBeNull();
    expect(screen.queryByRole("button", { name: /^More for/ })).toBeNull();
    await userEvent.click(
      screen.getByRole("button", { name: /^Cancel splitting/ }),
    );
    expect(onCancelSplit).toHaveBeenCalledOnce();
  });

  it.each([
    [-0.2, "0%", "0"],
    [1.4, "100%", "100"],
    [Number.NaN, "0%", "0"],
  ])("holds upload progress %s to 0..100", (progress, text, now) => {
    render(<Card state="uploading" progress={progress} />);
    expect(screen.getByText(text)).toBeVisible();
    expect(screen.getByRole("progressbar")).toHaveAttribute(
      "aria-valuenow",
      now,
    );
  });

  it("tells two cards with one name apart in every control name", async () => {
    render(
      <Card
        name="Sam"
        sameNameAs="Sam"
        mergeInto={[{ id: "sam", name: "Sam, voice 1" }]}
        onMerge={vi.fn()}
      />,
    );
    expect(screen.getByRole("button", { name: /^Hear/ })).toHaveAccessibleName(
      "Hear Sam, voice 2",
    );
    expect(
      screen.getByRole("button", { name: "Remove Sam, voice 2" }),
    ).toBeVisible();
    await userEvent.click(
      screen.getByRole("button", { name: "More for Sam, voice 2" }),
    );
    expect(
      screen.getByRole("menuitem", {
        name: "Merge Sam, voice 2 into Sam, voice 1",
      }),
    ).toBeVisible();
  });

  it("returns focus to the More button on Escape", async () => {
    render(<Card name="Sam" onMoveUp={vi.fn()} />);
    const more = screen.getByRole("button", { name: "More for Sam" });
    await userEvent.click(more);
    const first = await screen.findByRole("menuitem", {
      name: "Replace audio for Sam",
    });
    await waitFor(() =>
      expect(document.activeElement).toHaveAttribute("role", "menuitem"),
    );
    act(() => first.focus());
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("menu")).toBeNull();
    expect(document.activeElement).toBe(more);
  });

  it.each([
    ["with Enter", "{Enter}"],
    ["with a click", null],
  ])("returns focus to the More button after a choice %s", async (_, key) => {
    const onMoveUp = vi.fn();
    render(<Card name="Sam" onMoveUp={onMoveUp} />);
    const more = screen.getByRole("button", { name: "More for Sam" });
    await userEvent.click(more);
    const item = await screen.findByRole("menuitem", {
      name: "Move up for Sam",
    });
    await waitFor(() =>
      expect(document.activeElement).toHaveAttribute("role", "menuitem"),
    );
    if (key) {
      act(() => item.focus());
      await userEvent.keyboard(key);
    } else {
      await userEvent.click(item);
    }
    expect(onMoveUp).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole("menu")).toBeNull();
    expect(document.activeElement).toBe(more);
  });

  it("caps the speaker name at what the server accepts", () => {
    render(<Card />);
    expect(screen.getByLabelText(/^Speaker name/)).toHaveAttribute(
      "maxlength",
      "80",
    );
  });
});

describe("SourceCard focus", () => {
  function Stage({ state }: { state: SourceCardProps["state"] }) {
    return (
      <SourceCard
        state={state}
        index={1}
        name=""
        onName={vi.fn()}
        fileName="a.wav"
        onRemove={vi.fn()}
        onSplit={vi.fn()}
        onCancelSplit={vi.fn()}
        onRetry={vi.fn()}
        progress={0.2}
        splitDetail="1 of 9"
      />
    );
  }

  it("calls onSplit once when Split speakers is pressed", async () => {
    const onSplit = vi.fn();
    render(
      <SourceCard
        state="ready"
        canSplit
        index={1}
        name=""
        onName={vi.fn()}
        fileName="a.wav"
        onRemove={vi.fn()}
        onSplit={onSplit}
        onCancelSplit={vi.fn()}
        onRetry={vi.fn()}
      />,
    );
    await userEvent.click(
      screen.getByRole("button", { name: "Split speakers for voice 1" }),
    );
    expect(onSplit).toHaveBeenCalledTimes(1);
  });

  it("stays in the card when splitting replaces the controls", async () => {
    const { rerender } = render(<Stage state="ready" />);
    const card = screen.getByRole("region", { name: "Voice 1" });
    screen.getByRole("button", { name: "Hear voice 1" }).focus();
    rerender(<Stage state="splitting" />);
    expect(document.activeElement).toBe(card);
  });

  it("stays in the card when Cancel splitting returns to ready", async () => {
    const { rerender } = render(<Stage state="splitting" />);
    const card = screen.getByRole("region", { name: "Voice 1" });
    screen.getByRole("button", { name: "Cancel splitting voice 1" }).focus();
    await userEvent.keyboard("{Enter}");
    rerender(<Stage state="ready" />);
    expect(document.activeElement).toBe(card);
  });

  it("stays in the card when Try again starts checking the file", async () => {
    const { rerender } = render(<Stage state="failed" />);
    const card = screen.getByRole("region", { name: "Voice 1" });
    screen.getByRole("button", { name: "Try again for voice 1" }).focus();
    await userEvent.keyboard("{Enter}");
    rerender(<Stage state="probing" />);
    expect(document.activeElement).toBe(card);
  });

  it("leaves focus alone when it is on a control that stays", () => {
    const { rerender } = render(<Stage state="ready" />);
    screen.getByRole("button", { name: "Remove voice 1" }).focus();
    rerender(<Stage state="splitting" />);
    expect(
      screen.getByRole("button", { name: "Remove voice 1" }),
    ).toHaveFocus();
  });

  describe("dropping audio on the card", () => {
    const wav = new File(["RIFF"], "take2.wav", { type: "audio/wav" });
    const dataTransfer = (files: File[]) => ({
      types: ["Files"],
      files,
      dropEffect: "none",
    });

    it("hands the audio over at once and lets the stage label the drop", () => {
      const onDropAudio = vi.fn();
      const onDropHover = vi.fn();
      render(
        <Card
          name="Maya"
          onDropAudio={onDropAudio}
          onDropHover={onDropHover}
        />,
      );
      const card = screen.getByRole("region", { name: "Voice 2, Maya" });
      fireEvent.dragEnter(card, { dataTransfer: dataTransfer([wav]) });
      expect(onDropHover).toHaveBeenLastCalledWith(true);
      expect(card).toHaveAttribute("data-drop-over", "true");
      const over = createEvent.dragOver(card, {
        dataTransfer: dataTransfer([wav]),
      });
      fireEvent(card, over);
      expect(over.defaultPrevented).toBe(true);
      const drop = createEvent.drop(card, {
        dataTransfer: dataTransfer([wav]),
      });
      fireEvent(card, drop);
      expect(drop.defaultPrevented).toBe(true);
      expect(onDropAudio).toHaveBeenCalledWith([wav]);
      expect(onDropHover).toHaveBeenLastCalledWith(false);
      expect(card).not.toHaveAttribute("data-drop-over");
    });

    it("hands every dropped file over, and ignores cards still checking their file", () => {
      const onDropAudio = vi.fn();
      const { rerender } = render(
        <Card name="Maya" onDropAudio={onDropAudio} />,
      );
      const text = new File(["x"], "notes.txt", { type: "text/plain" });
      fireEvent.drop(screen.getByRole("region", { name: "Voice 2, Maya" }), {
        dataTransfer: dataTransfer([text]),
      });
      expect(onDropAudio).toHaveBeenCalledWith([text]);
      onDropAudio.mockClear();
      rerender(<Card name="Maya" state="probing" onDropAudio={onDropAudio} />);
      const drop = createEvent.drop(
        screen.getByRole("region", { name: "Voice 2, Maya" }),
        { dataTransfer: dataTransfer([wav]) },
      );
      fireEvent(screen.getByRole("region", { name: "Voice 2, Maya" }), drop);
      expect(drop.defaultPrevented).toBe(false);
      expect(onDropAudio).not.toHaveBeenCalled();
    });

    it("clears the hover when the drag leaves the card", () => {
      const onDropHover = vi.fn();
      render(
        <Card name="Maya" onDropAudio={vi.fn()} onDropHover={onDropHover} />,
      );
      const card = screen.getByRole("region", { name: "Voice 2, Maya" });
      fireEvent.dragEnter(card, { dataTransfer: dataTransfer([wav]) });
      fireEvent.dragLeave(card, { dataTransfer: dataTransfer([wav]) });
      expect(onDropHover).toHaveBeenLastCalledWith(false);
    });
  });
});
