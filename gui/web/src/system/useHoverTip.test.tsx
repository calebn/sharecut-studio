import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
} from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { HoverTip } from "./HoverTip";
import { useHoverTip } from "./useHoverTip";

function Probe({
  delayMs,
  label,
  drawn = true,
  onEscape,
}: {
  delayMs?: number;
  label: string;
  drawn?: boolean;
  onEscape?: () => void;
}) {
  const tip = useHoverTip<HTMLButtonElement>(
    delayMs === undefined ? undefined : { delayMs },
  );
  return (
    <div>
      <button
        type="button"
        ref={tip.setAnchor}
        {...tip.handlers}
        onPointerDown={() => tip.dismiss()}
      >
        {label}
        {tip.open && drawn ? (
          <HoverTip
            id={tip.id}
            anchor={tip.anchor}
            onDismiss={tip.dismiss}
            onShown={tip.onShown}
          >
            tip of {label}
          </HoverTip>
        ) : null}
      </button>
      <output aria-label={`${label} state`}>
        {tip.open ? "open" : "closed"}
      </output>
      {onEscape ? (
        <input
          aria-label={`${label} field`}
          onKeyDown={(event) => {
            if (event.key !== "Escape") return;
            event.preventDefault();
            event.stopPropagation();
            onEscape();
          }}
        />
      ) : null}
    </div>
  );
}

const native = (label: string, type: string, init: PointerEventInit = {}) =>
  screen
    .getByText(label, { selector: "button" })
    .dispatchEvent(
      new PointerEvent(type, { bubbles: true, pointerType: "mouse", ...init }),
    );

const state = (label: string) => screen.getByLabelText(`${label} state`);
const enter = (label: string) =>
  fireEvent.pointerEnter(screen.getByText(label), { pointerType: "mouse" });
const leave = (label: string) =>
  fireEvent.pointerLeave(screen.getByText(label));
const wait = (ms: number) => {
  act(() => {
    vi.advanceTimersByTime(ms);
  });
};

let clock = 1_000_000;

beforeEach(() => {
  vi.useFakeTimers();
  clock += 100_000;
  vi.setSystemTime(clock);
  vi.spyOn(performance, "now").mockImplementation(() => Date.now());
});

afterEach(() => {
  cleanup();
  vi.advanceTimersByTime(1000);
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe("useHoverTip delay", () => {
  it("opens at 400 ms and not before", () => {
    render(<Probe delayMs={400} label="a" />);
    enter("a");
    wait(399);
    expect(state("a")).toHaveTextContent("closed");
    wait(1);
    expect(state("a")).toHaveTextContent("open");
  });

  it("never opens when the pointer leaves first", () => {
    render(<Probe delayMs={400} label="a" />);
    enter("a");
    wait(200);
    leave("a");
    wait(1000);
    expect(state("a")).toHaveTextContent("closed");
  });

  it("opens at once on keyboard focus", () => {
    render(<Probe delayMs={400} label="a" />);
    const button = screen.getByText("a");
    vi.spyOn(button, "matches").mockReturnValue(true);
    fireEvent.focus(button);
    expect(state("a")).toHaveTextContent("open");
  });

  it("skips the delay within 300 ms of another delayed tip closing", () => {
    render(
      <>
        <Probe delayMs={400} label="a" />
        <Probe delayMs={400} label="b" />
      </>,
    );
    enter("a");
    wait(400);
    expect(state("a")).toHaveTextContent("open");
    leave("a");
    wait(200);
    enter("b");
    expect(state("b")).toHaveTextContent("open");
  });

  it("waits the full delay again after 300 ms", () => {
    render(
      <>
        <Probe delayMs={400} label="a" />
        <Probe delayMs={400} label="b" />
      </>,
    );
    enter("a");
    wait(400);
    leave("a");
    wait(300);
    enter("b");
    expect(state("b")).toHaveTextContent("closed");
    wait(400);
    expect(state("b")).toHaveTextContent("open");
  });

  it("cancels a pending open on dismiss and stays closed until leave", () => {
    render(<Probe delayMs={400} label="a" />);
    enter("a");
    wait(200);
    fireEvent.pointerDown(screen.getByText("a"));
    wait(1000);
    expect(state("a")).toHaveTextContent("closed");
    leave("a");
    enter("a");
    wait(400);
    expect(state("a")).toHaveTextContent("open");
  });

  it("does not warm the next tip after a focus-opened tip closes", () => {
    render(
      <>
        <Probe delayMs={400} label="a" />
        <Probe delayMs={400} label="b" />
      </>,
    );
    const a = screen.getByText("a", { selector: "button" });
    vi.spyOn(a, "matches").mockReturnValue(true);
    fireEvent.focus(a);
    expect(state("a")).toHaveTextContent("open");
    fireEvent.blur(a);
    enter("b");
    expect(state("b")).toHaveTextContent("closed");
  });

  it("does not warm the next tip after an open that drew nothing", () => {
    render(
      <>
        <Probe delayMs={400} label="a" drawn={false} />
        <Probe delayMs={400} label="b" />
      </>,
    );
    enter("a");
    wait(400);
    expect(state("a")).toHaveTextContent("open");
    leave("a");
    enter("b");
    expect(state("b")).toHaveTextContent("closed");
  });

  it("does not warm the next tip after a press dismissed the tip", () => {
    render(
      <>
        <Probe delayMs={400} label="a" />
        <Probe delayMs={400} label="b" />
      </>,
    );
    enter("a");
    wait(400);
    fireEvent.pointerDown(screen.getByText("a", { selector: "button" }));
    leave("a");
    enter("b");
    expect(state("b")).toHaveTextContent("closed");
  });

  it("does not warm the next tip after Escape dismissed the tip", () => {
    render(
      <>
        <Probe delayMs={400} label="a" />
        <Probe delayMs={400} label="b" />
      </>,
    );
    enter("a");
    wait(400);
    fireEvent.keyDown(document.body, { key: "Escape" });
    expect(state("a")).toHaveTextContent("closed");
    leave("a");
    enter("b");
    expect(state("b")).toHaveTextContent("closed");
  });

  it("opens the next tip at once when it is entered in the same task as the leave", () => {
    render(
      <>
        <Probe delayMs={400} label="a" />
        <Probe delayMs={400} label="b" />
      </>,
    );
    enter("a");
    wait(400);
    act(() => {
      native("a", "pointerout");
      native("b", "pointerover");
    });
    expect(state("b")).toHaveTextContent("open");
  });

  it("opens the next tip at once without act between the leave and the enter", async () => {
    render(
      <>
        <Probe delayMs={400} label="a" />
        <Probe delayMs={400} label="b" />
      </>,
    );
    enter("a");
    wait(400);
    native("a", "pointerout");
    native("b", "pointerover");
    await vi.waitFor(() => expect(state("b")).toHaveTextContent("open"), {
      timeout: 100,
      interval: 1,
    });
  });

  it("closes a drawn tip on a document Escape", () => {
    render(<Probe delayMs={400} label="a" />);
    enter("a");
    wait(400);
    expect(screen.getByRole("tooltip")).toBeInTheDocument();
    fireEvent.keyDown(document.body, { key: "Escape" });
    expect(screen.queryByRole("tooltip")).toBeNull();
  });

  it("opens at once without a delay option", () => {
    render(<Probe label="a" />);
    enter("a");
    expect(state("a")).toHaveTextContent("open");
  });

  it("does not open on touch", () => {
    render(<Probe delayMs={400} label="a" />);
    fireEvent.pointerEnter(screen.getByText("a"), { pointerType: "touch" });
    wait(1000);
    expect(state("a")).toHaveTextContent("closed");
  });
});

describe("HoverTip Escape and one tip at a time", () => {
  const field = (label: string) => screen.getByLabelText(`${label} field`);

  it("leaves Escape to a focused control that takes it, then closes on the next", () => {
    const onEscape = vi.fn();
    render(<Probe label="a" onEscape={onEscape} />);
    enter("a");
    act(() => field("a").focus());
    fireEvent.keyDown(field("a"), { key: "Escape" });
    expect(onEscape).toHaveBeenCalledOnce();
    expect(state("a")).toHaveTextContent("open");
    fireEvent.keyDown(document.body, { key: "Escape" });
    expect(state("a")).toHaveTextContent("closed");
  });

  it("leaves Escape to a gesture the pointer is holding, even with focus on the trigger", () => {
    const onEscape = vi.fn();
    render(<Probe label="a" />);
    const trigger = screen.getByText("a", { selector: "button" });
    enter("a");
    act(() => trigger.focus());
    const gesture = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      event.preventDefault();
      event.stopPropagation();
      onEscape();
    };
    trigger.onkeydown = gesture;
    fireEvent.pointerDown(document.body);
    fireEvent.keyDown(trigger, { key: "Escape" });
    expect(onEscape).toHaveBeenCalledOnce();
    expect(state("a")).toHaveTextContent("open");
    fireEvent.pointerUp(document.body);
    trigger.onkeydown = null;
    fireEvent.keyDown(trigger, { key: "Escape" });
    expect(onEscape).toHaveBeenCalledOnce();
    expect(state("a")).toHaveTextContent("closed");
  });

  it("draws one tip at a time: a hover closes a focused tip, which stays closed while it keeps the focus", () => {
    render(
      <>
        <Probe label="a" />
        <Probe label="b" />
      </>,
    );
    const a = screen.getByText("a", { selector: "button" });
    vi.spyOn(a, "matches").mockReturnValue(true);
    fireEvent.focus(a);
    expect(screen.getByRole("tooltip")).toHaveTextContent("tip of a");
    enter("b");
    expect(screen.getAllByRole("tooltip")).toHaveLength(1);
    expect(screen.getByRole("tooltip")).toHaveTextContent("tip of b");
    leave("b");
    expect(screen.queryByRole("tooltip")).toBeNull();
    expect(state("a")).toHaveTextContent("closed");
  });

  it("reopens a tip another tip closed on the next keyboard focus, with the pointer still on it", () => {
    render(
      <>
        <Probe label="a" />
        <Probe label="b" />
      </>,
    );
    const a = screen.getByText("a", { selector: "button" });
    const b = screen.getByText("b", { selector: "button" });
    vi.spyOn(a, "matches").mockReturnValue(true);
    vi.spyOn(b, "matches").mockReturnValue(true);
    fireEvent.pointerEnter(a, { pointerType: "mouse" });
    fireEvent.focus(b);
    expect(screen.getByRole("tooltip")).toHaveTextContent("tip of b");
    fireEvent.blur(b);
    fireEvent.focus(a);
    expect(screen.getByRole("tooltip")).toHaveTextContent("tip of a");
  });
});
