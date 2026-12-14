import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { describe, expect, it, vi } from "vitest";
import { at, first as firstItem } from "../../test/at";
import { type ChapterFocus, ChaptersList } from "./ChaptersList";
import { CHAPTERS, TOTAL } from "./deliverFixture";
import { type Chapter, retimeChapter, retitleChapter } from "./deliverLogic";

function setup(accept: boolean) {
  const onRetitle = vi.fn();
  function Host() {
    const [chapters, setChapters] = useState<readonly Chapter[]>(CHAPTERS);
    return (
      <ChaptersList
        chapters={chapters}
        total={TOTAL}
        onRetitle={(id, title) => {
          onRetitle(id, title);
          if (accept) setChapters(retitleChapter(chapters, id, title));
        }}
        onRetime={(id, at) => setChapters(retimeChapter(chapters, id, at))}
        onPlayFrom={vi.fn()}
        onRemove={vi.fn()}
        onAdd={vi.fn()}
      />
    );
  }
  render(<Host />);
  return { onRetitle, user: userEvent.setup() };
}

const first = () =>
  firstItem(screen.getAllByRole("textbox", { name: /^Title of/ }));

describe("ChaptersList title edit", () => {
  it("Escape puts the old title back, sends nothing and keeps focus", async () => {
    const { user, onRetitle } = setup(true);
    const was = (first() as HTMLInputElement).value;
    await user.click(first());
    await user.keyboard("zzz{Escape}");
    expect(first()).toHaveValue(was);
    expect(first()).toHaveFocus();
    await user.tab();
    expect(onRetitle).not.toHaveBeenCalled();
  });

  it("Enter commits once and the blur after it sends nothing more", async () => {
    const { user, onRetitle } = setup(true);
    await user.click(first());
    await user.keyboard("{End} two{Enter}");
    await user.tab();
    expect(onRetitle).toHaveBeenCalledTimes(1);
  });

  it("sends a title the parent rejected again on the next blur", async () => {
    const { user, onRetitle } = setup(false);
    await user.click(first());
    await user.keyboard("{End} two");
    await user.tab();
    await user.click(first());
    await user.tab();
    expect(onRetitle).toHaveBeenCalledTimes(2);
    expect(at(at(onRetitle.mock.calls, 1), 1)).toBe(
      at(firstItem(onRetitle.mock.calls), 1),
    );
  });

  it("commits a title being typed when another chapter is retimed past it, with no remount", async () => {
    const { user, onRetitle } = setup(true);
    const [a, b] = screen.getAllByRole("textbox", { name: /^Title of/ });
    expect(a).toBeDefined();
    if (!b) throw new Error("Expected second title textbox");
    await user.click(b);
    await user.keyboard(" draft");
    const time = firstItem(
      screen.getAllByRole("spinbutton", { name: /^Time of/ }),
    );
    await user.click(time);
    await user.keyboard("30:00{Enter}");
    expect(onRetitle).toHaveBeenCalledTimes(1);
    expect(
      screen
        .getAllByRole("textbox", { name: /^Title of/ })
        .some((el) => (el as HTMLInputElement).value.endsWith(" draft")),
    ).toBe(true);
  });
});

describe("ChaptersList external title change", () => {
  it("shows a title changed from outside while the row stays mounted", () => {
    const props = {
      total: TOTAL,
      onRetitle: vi.fn(),
      onRetime: vi.fn(),
      onPlayFrom: vi.fn(),
      onRemove: vi.fn(),
      onAdd: vi.fn(),
    };
    const { rerender } = render(
      <ChaptersList chapters={CHAPTERS} {...props} />,
    );
    const renamed = CHAPTERS.map((c, i) =>
      i === 0 ? { ...c, title: "Renamed elsewhere" } : c,
    );
    rerender(<ChaptersList chapters={renamed} {...props} />);
    expect(first()).toHaveValue("Renamed elsewhere");
    expect(props.onRetitle).not.toHaveBeenCalled();
  });
});

describe("ChaptersList time scrub", () => {
  const props = {
    chapters: CHAPTERS,
    total: TOTAL,
    onRetitle: vi.fn(),
    onPlayFrom: vi.fn(),
    onRemove: vi.fn(),
    onAdd: vi.fn(),
  };
  const time = () =>
    screen.getByRole("spinbutton", { name: "Time of Cold open" });
  const drag = (to: number) => {
    fireEvent.pointerDown(time(), { clientX: 100, pointerId: 1, button: 0 });
    fireEvent.pointerMove(time(), { clientX: 110, pointerId: 1 });
    fireEvent.pointerMove(time(), { clientX: to, pointerId: 1 });
    fireEvent.pointerUp(time(), { pointerId: 1 });
  };

  it("snaps a drag to the nearest sentence start and retimes once", () => {
    const onRetime = vi.fn();
    render(
      <ChaptersList {...props} onRetime={onRetime} sentenceStarts={[5, 20]} />,
    );
    drag(230);
    expect(onRetime).toHaveBeenCalledTimes(1);
    expect(onRetime).toHaveBeenCalledWith("c1", 5);
  });

  it("moves freely without sentence starts", () => {
    const onRetime = vi.fn();
    render(<ChaptersList {...props} onRetime={onRetime} />);
    drag(230);
    expect(onRetime).toHaveBeenCalledWith("c1", 12);
  });

  it("shows the snapped time while the drag runs and sends nothing until it ends", () => {
    const onRetime = vi.fn();
    render(
      <ChaptersList {...props} onRetime={onRetime} sentenceStarts={[5, 20]} />,
    );
    fireEvent.pointerDown(time(), { clientX: 100, pointerId: 1, button: 0 });
    fireEvent.pointerMove(time(), { clientX: 110, pointerId: 1 });
    fireEvent.pointerMove(time(), { clientX: 230, pointerId: 1 });
    expect(time()).toHaveAttribute("aria-valuetext", "0:05.0");
    expect(onRetime).not.toHaveBeenCalled();
    fireEvent.pointerUp(time(), { pointerId: 1 });
  });

  it("does not snap a typed time or an arrow step", async () => {
    const onRetime = vi.fn();
    const user = userEvent.setup();
    render(
      <ChaptersList {...props} onRetime={onRetime} sentenceStarts={[5, 20]} />,
    );
    await user.click(time());
    await user.keyboard("7.5{Enter}");
    expect(onRetime).toHaveBeenLastCalledWith("c1", 7.5);
    fireEvent.keyDown(time(), { key: "ArrowUp" });
    expect(onRetime).toHaveBeenLastCalledWith("c1", 0.1);
  });

  it("Escape in the typed field sends nothing and keeps focus on the time", async () => {
    const onRetime = vi.fn();
    const user = userEvent.setup();
    render(
      <ChaptersList {...props} onRetime={onRetime} sentenceStarts={[5]} />,
    );
    await user.click(time());
    await user.keyboard("9{Escape}");
    expect(onRetime).not.toHaveBeenCalled();
    expect(time()).toHaveFocus();
  });
});

function Live({
  initial,
  sentenceStarts,
  focus,
  onRetitle = vi.fn(),
  onRetime = vi.fn(),
}: {
  initial: readonly Chapter[];
  sentenceStarts?: readonly number[];
  focus?: ChapterFocus | null;
  onRetitle?: (id: string, title: string) => undefined | false;
  onRetime?: (id: string, at: number) => void;
}) {
  const [chapters, setChapters] = useState<readonly Chapter[]>(initial);
  return (
    <ChaptersList
      chapters={chapters}
      total={TOTAL}
      sentenceStarts={sentenceStarts}
      focus={focus}
      onRetitle={(id, title) => {
        if (onRetitle(id, title) === false) return false;
        setChapters(retitleChapter(chapters, id, title));
        return undefined;
      }}
      onRetime={(id, at) => {
        onRetime(id, at);
        setChapters(retimeChapter(chapters, id, at));
      }}
      onPlayFrom={vi.fn()}
      onRemove={vi.fn()}
      onAdd={vi.fn()}
    />
  );
}

const timeOf = (name: string) =>
  screen.getByRole("spinbutton", { name: `Time of ${name}` });
const titleOf = (name: string) =>
  screen.getByRole("textbox", { name: `Title of ${name}` }) as HTMLInputElement;

describe("ChaptersList chapter time as a clock", () => {
  it("shows the time as a clock with tenths and keeps the raw seconds", () => {
    render(<Live initial={CHAPTERS} />);
    const time = timeOf("The old mill");
    expect(time).toHaveTextContent(/^5:12\.4$/);
    expect(time).toHaveAttribute("aria-valuetext", "5:12.4");
    expect(time).toHaveAttribute("aria-valuenow", "312.4");
  });

  it("steps from a snapped millisecond start without rounding it away", () => {
    render(<Live initial={[{ id: "a", at: 12.347, title: "Intro" }]} />);
    fireEvent.keyDown(timeOf("Intro"), { key: "ArrowUp" });
    expect(timeOf("Intro")).toHaveAttribute("aria-valuenow", "12.447");
    expect(timeOf("Intro")).toHaveTextContent(/^0:12\.4$/);
  });

  it("steps a whole second with Shift", () => {
    render(<Live initial={[{ id: "a", at: 0, title: "Intro" }]} />);
    fireEvent.keyDown(timeOf("Intro"), { key: "ArrowUp", shiftKey: true });
    expect(timeOf("Intro")).toHaveTextContent(/^0:01\.0$/);
    expect(timeOf("Intro")).toHaveAttribute("aria-valuetext", "0:01.0");
  });

  it("leaves out a sentence start in another chapter's second when a drag snaps", () => {
    const onRetime = vi.fn();
    render(
      <Live
        initial={[
          { id: "a", at: 10, title: "One" },
          { id: "b", at: 20, title: "Two" },
        ]}
        sentenceStarts={[20.4, 25]}
        onRetime={onRetime}
      />,
    );
    const time = timeOf("One");
    fireEvent.pointerDown(time, { clientX: 100, pointerId: 1, button: 0 });
    fireEvent.pointerMove(time, { clientX: 110, pointerId: 1 });
    fireEvent.pointerMove(time, { clientX: 230, pointerId: 1 });
    fireEvent.pointerUp(time, { pointerId: 1 });
    expect(onRetime).toHaveBeenCalledTimes(1);
    expect(onRetime).toHaveBeenCalledWith("a", 25);
  });

  it("keeps a sentence start in the chapter's own second that a legacy chapter shares when a drag snaps", () => {
    const onRetime = vi.fn();
    render(
      <Live
        initial={[
          { id: "a", at: 12.1, title: "One" },
          { id: "b", at: 12.6, title: "Two" },
          { id: "c", at: 40, title: "Three" },
        ]}
        sentenceStarts={[12.4, 30]}
        onRetime={onRetime}
      />,
    );
    const time = timeOf("One");
    fireEvent.pointerDown(time, { clientX: 100, pointerId: 1, button: 0 });
    fireEvent.pointerMove(time, { clientX: 110, pointerId: 1 });
    fireEvent.pointerMove(time, { clientX: 120, pointerId: 1 });
    fireEvent.pointerUp(time, { pointerId: 1 });
    expect(onRetime).toHaveBeenCalledTimes(1);
    expect(onRetime).toHaveBeenCalledWith("a", 12.4);
  });

  it("does not retime when a typed time is committed unchanged", async () => {
    const user = userEvent.setup();
    const onRetime = vi.fn();
    render(
      <Live
        initial={[{ id: "a", at: 12.34567, title: "Intro" }]}
        onRetime={onRetime}
      />,
    );
    timeOf("Intro").focus();
    await user.keyboard("{Enter}");
    expect(screen.getByRole("textbox", { name: "Time of Intro" })).toHaveValue(
      "12.346",
    );
    await user.keyboard("{Enter}");
    expect(onRetime).not.toHaveBeenCalled();
    expect(timeOf("Intro")).toHaveAttribute("aria-valuenow", "12.34567");
  });
});

describe("ChaptersList title guards", () => {
  it("sends a blank title as empty and shows the old title when it is refused", async () => {
    const user = userEvent.setup();
    const onRetitle = vi.fn((): false => false);
    render(<Live initial={CHAPTERS} onRetitle={onRetitle} />);
    const title = titleOf("The old mill");
    await user.clear(title);
    await user.type(title, "   {Enter}");
    expect(onRetitle).toHaveBeenCalledWith("c2", "");
    expect(titleOf("The old mill")).toHaveValue("The old mill");
    expect(titleOf("The old mill")).toHaveFocus();
  });

  it("sends a title trimmed", async () => {
    const user = userEvent.setup();
    const onRetitle = vi.fn(() => undefined);
    render(<Live initial={CHAPTERS} onRetitle={onRetitle} />);
    const title = titleOf("The old mill");
    await user.clear(title);
    await user.type(title, "  Mill {Enter}");
    expect(onRetitle).toHaveBeenCalledWith("c2", "Mill");
    expect(titleOf("Mill")).toHaveValue("Mill");
  });

  it("shows a placeholder for a chapter whose stored title is blank", () => {
    render(
      <Live
        initial={[
          { id: "a", at: 0, title: "Intro" },
          { id: "b", at: 30, title: "" },
        ]}
      />,
    );
    expect(titleOf("chapter 2")).toHaveAttribute("placeholder", "Chapter 2");
    expect(titleOf("chapter 2")).toHaveValue("");
  });
});

describe("ChaptersList focus", () => {
  const focusOn = (
    id: string,
    part: "title" | "time",
    select: boolean,
  ): ChapterFocus => ({ id, part, select });

  it("selects the whole title when asked to", () => {
    render(<Live initial={CHAPTERS} focus={focusOn("c2", "title", true)} />);
    const title = titleOf("The old mill");
    expect(title).toHaveFocus();
    expect(title.selectionStart).toBe(0);
    expect(title.selectionEnd).toBe("The old mill".length);
  });

  it("puts the caret at the end of the title without a selection", () => {
    render(<Live initial={CHAPTERS} focus={focusOn("c2", "title", false)} />);
    const title = titleOf("The old mill");
    expect(title).toHaveFocus();
    expect(title.selectionStart).toBe("The old mill".length);
    expect(title.selectionEnd).toBe("The old mill".length);
  });

  it("focuses the time", () => {
    render(<Live initial={CHAPTERS} focus={focusOn("c3", "time", false)} />);
    expect(timeOf("What the river wanted")).toHaveFocus();
  });

  it("focuses again on a later request with the same id", () => {
    const { rerender } = render(
      <Live initial={CHAPTERS} focus={focusOn("c2", "time", false)} />,
    );
    timeOf("Cold open").focus();
    rerender(<Live initial={CHAPTERS} focus={focusOn("c2", "time", false)} />);
    expect(timeOf("The old mill")).toHaveFocus();
  });

  it("does not focus again on a re-render that carries no new request", () => {
    const { rerender } = render(
      <Live initial={CHAPTERS} focus={focusOn("c2", "time", false)} />,
    );
    const asked = focusOn("c2", "time", false);
    rerender(<Live initial={CHAPTERS} focus={asked} />);
    timeOf("Cold open").focus();
    rerender(<Live initial={CHAPTERS} focus={asked} />);
    expect(timeOf("Cold open")).toHaveFocus();
  });

  it("does nothing for an id that is not in the list", () => {
    render(<Live initial={CHAPTERS} focus={focusOn("gone", "title", true)} />);
    expect(document.body).toHaveFocus();
  });

  it("reports each focus request once it is used", () => {
    const onFocused = vi.fn();
    const props = {
      chapters: CHAPTERS,
      total: TOTAL,
      onRetitle: vi.fn(),
      onRetime: vi.fn(),
      onPlayFrom: vi.fn(),
      onRemove: vi.fn(),
      onAdd: vi.fn(),
      onFocused,
    };
    const { rerender } = render(
      <ChaptersList {...props} focus={focusOn("c2", "time", false)} />,
    );
    expect(onFocused).toHaveBeenCalledOnce();
    rerender(<ChaptersList {...props} focus={null} />);
    expect(onFocused).toHaveBeenCalledOnce();
  });

  it("treats invisible-only chapters as untitled in accessible names and resets trailing invisible chars", async () => {
    const user = userEvent.setup();
    const onRetitle = vi.fn();
    render(
      <ChaptersList
        chapters={[
          { id: "c1", at: 0, title: "Intro" },
          { id: "c2", at: 60, title: "\u200b\u2060\u00ad" },
        ]}
        total={TOTAL}
        onRetitle={onRetitle}
        onRetime={vi.fn()}
        onPlayFrom={vi.fn()}
        onRemove={vi.fn()}
        onAdd={vi.fn()}
      />,
    );
    expect(
      screen.getByRole("spinbutton", { name: "Time of chapter 2" }),
    ).toBeInTheDocument();
    const introField = screen.getByRole("textbox", { name: "Title of Intro" });
    await user.click(introField);
    await user.paste("\u200b");
    expect(introField).toHaveValue("Intro\u200b");
    await user.keyboard("{Enter}");
    expect(introField).toHaveValue("Intro");
    expect(onRetitle).not.toHaveBeenCalled();
  });
});
