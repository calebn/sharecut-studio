import { act, fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, onTestFinished, vi } from "vitest";
import { expectNoA11yViolations } from "../test/a11y";
import * as anchoredPanel from "../ui/useAnchoredPanel";
import { TrackHeader, type TrackHeaderProps } from "./TrackHeader";

vi.mock("../ui/useAnchoredPanel", async (importActual) => {
  const actual = await importActual<typeof anchoredPanel>();
  return { ...actual, useAnchoredPanel: vi.fn(actual.useAnchoredPanel) };
});

const LONG =
  "Dr. Alexandra Montgomery-Fitzgerald (host, studio mic) of the evening";

let epoch = 5_000_000;

function fakeClock() {
  vi.useFakeTimers();
  epoch += 100_000;
  vi.setSystemTime(epoch);
  const now = vi.spyOn(performance, "now").mockImplementation(() => Date.now());
  onTestFinished(() => {
    now.mockRestore();
    vi.useRealTimers();
  });
}

function stubClipped(clipped: boolean) {
  const width = vi
    .spyOn(HTMLElement.prototype, "scrollWidth", "get")
    .mockImplementation(function (this: HTMLElement) {
      return clipped && this.parentElement?.matches(".sys-track-main")
        ? 300
        : 0;
    });
  onTestFinished(() => width.mockRestore());
}

function focusVisible() {
  const original = Element.prototype.matches;
  const matches = vi
    .spyOn(Element.prototype, "matches")
    .mockImplementation(function (this: Element, selector: string) {
      return selector === ":focus-visible" || original.call(this, selector);
    });
  onTestFinished(() => matches.mockRestore());
}

const base: TrackHeaderProps = {
  id: "track-1",
  name: "Maya",
  colorIndex: 2,
  level: -3,
  onSelect: () => undefined,
  onMute: () => undefined,
  onSolo: () => undefined,
  onLevel: () => undefined,
};

function setup(over: Partial<TrackHeaderProps> = {}) {
  const handlers = {
    onSelect: vi.fn(),
    onMute: vi.fn(),
    onSolo: vi.fn(),
    onLevel: vi.fn(),
  };
  const view = render(<TrackHeader {...base} {...handlers} {...over} />);
  return { ...handlers, ...view };
}

const mute = () => screen.getByRole("button", { name: "Mute Maya" });
const solo = () => screen.getByRole("button", { name: "Solo Maya" });
const select = (name = "Maya") => screen.getByRole("button", { name });

describe("TrackHeader controls", () => {
  it("explains that an editable mute changes the mix for everyone", () => {
    const { rerender } = render(<TrackHeader {...base} />);
    expect(mute()).toHaveAccessibleDescription(
      "Mute. Mutes the track in the mix, for everyone",
    );
    rerender(<TrackHeader {...base} form="wide" />);
    expect(mute()).toHaveAccessibleDescription(
      "Mute. Mutes the track in the mix, for everyone",
    );
  });

  it("explains that a read-only listener mute affects only them", () => {
    const { rerender } = render(<TrackHeader {...base} readOnly />);
    expect(mute()).toHaveAccessibleDescription(
      "Mute. Mutes the track for you only",
    );
    rerender(<TrackHeader {...base} readOnly form="wide" />);
    expect(mute()).toHaveAccessibleDescription(
      "Mute. Mutes the track for you only",
    );
  });

  it("describes every mute state for editors and listeners", () => {
    const { rerender } = render(<TrackHeader {...base} />);
    const outcomes = [
      ["off", false, "Mute. Mutes the track in the mix, for everyone"],
      ["off", true, "Mute. Mutes the track for you only"],
      [
        "saved",
        false,
        "Unmute. Muted in the mix, for everyone and every export",
      ],
      [
        "saved",
        true,
        "Muted in the mix. Only the host and editors can unmute it",
      ],
      ["listen", false, "Unmute. Muted for you only"],
      ["listen", true, "Unmute. Muted for you only"],
      [
        "implied",
        false,
        "Mute. Not muted: silent because you soloed another track, and only you hear it that way",
      ],
      [
        "implied",
        true,
        "Mute. Not muted: silent because you soloed another track, and only you hear it that way",
      ],
    ] as const;

    for (const [state, readOnly, title] of outcomes) {
      rerender(<TrackHeader {...base} mute={state} readOnly={readOnly} />);
      expect(mute()).toHaveAccessibleDescription(title);
    }
  });

  it("names each control for its track and acts on a click", async () => {
    const user = userEvent.setup();
    const { onSelect, onMute, onSolo } = setup();
    await user.click(select());
    await user.click(mute());
    await user.click(solo());
    expect([onSelect, onMute, onSolo].map((f) => f.mock.calls)).toEqual([
      [["track-1", false]],
      [["track-1"]],
      [["track-1"]],
    ]);
    expect(
      screen.getByRole("spinbutton", { name: "Maya level" }),
    ).toHaveAttribute("aria-valuenow", "-3");
  });

  it("says when the select click is additive: Shift, Ctrl or Cmd", () => {
    const { onSelect } = setup();
    fireEvent.click(select(), { shiftKey: true });
    fireEvent.click(select(), { ctrlKey: true });
    fireEvent.click(select(), { metaKey: true });
    expect(onSelect.mock.calls).toEqual([
      ["track-1", true],
      ["track-1", true],
      ["track-1", true],
    ]);
  });

  it("pins mute and solo as toggles that say what they are", () => {
    const { rerender } = render(<TrackHeader {...base} />);
    expect(mute()).toHaveAttribute("aria-pressed", "false");
    expect(solo()).toHaveAttribute("aria-pressed", "false");
    rerender(<TrackHeader {...base} mute="listen" solo />);
    expect(mute()).toHaveAttribute("aria-pressed", "true");
    expect(mute()).toHaveAccessibleDescription("Unmute. Muted for you only");
    expect(solo()).toHaveAttribute("aria-pressed", "true");
    expect(solo()).toHaveAccessibleDescription("Unsolo. Soloed for you only");
  });

  it("does not press mute for an implied mute, and says why the track is silent", () => {
    render(<TrackHeader {...base} mute="implied" />);
    expect(mute()).toHaveAttribute("aria-pressed", "false");
    expect(mute()).toHaveAccessibleDescription(
      "Mute. Not muted: silent because you soloed another track, and only you hear it that way",
    );
    expect(select()).toHaveAccessibleDescription(
      "Silent while another track is soloed",
    );
  });

  it("lists everything that is set on the select button", () => {
    render(<TrackHeader {...base} mute="saved" solo rebuilding />);
    expect(select()).toHaveAccessibleDescription(
      "Muted in the mix. Soloed. Rebuilding",
    );
  });

  it("tells a phone header that a second press opens the details only when it does", () => {
    const { rerender } = render(
      <TrackHeader {...base} form="phone" selected pressAgain />,
    );
    expect(select()).toHaveAccessibleDescription(
      "Press again for track details",
    );
    rerender(<TrackHeader {...base} form="phone" selected />);
    expect(select()).not.toHaveAccessibleDescription();
    rerender(<TrackHeader {...base} form="phone" />);
    expect(select()).not.toHaveAccessibleDescription();
    rerender(<TrackHeader {...base} selected />);
    expect(select()).not.toHaveAccessibleDescription();
    rerender(<TrackHeader {...base} form="wide" selected />);
    expect(select()).not.toHaveAccessibleDescription();
  });

  it("speaks a clipped light and the reason a stem is out of date, and shows the reason as a tip", () => {
    render(
      <TrackHeader
        {...base}
        rebuilding
        clipped
        status="Stem out of date: trim changed"
      />,
    );
    expect(select()).toHaveAccessibleDescription(
      "Rebuilding. Clipped in playback. Stem out of date: trim changed",
    );
    expect(select()).not.toHaveAttribute("title");
    fakeClock();
    fireEvent.pointerEnter(select(), { pointerType: "mouse" });
    act(() => {
      vi.advanceTimersByTime(400);
    });
    const tip = screen.getByRole("tooltip");
    expect(tip).toHaveTextContent("Maya");
    expect(tip).toHaveTextContent("Stem out of date: trim changed");
    expect(document.querySelector(".sys-track")).toHaveAttribute(
      "data-clipped",
      "true",
    );
    expect(document.querySelector(".sys-track-badge")).not.toBeNull();
  });

  it("gives the default form a mix badge for a mute or solo and a plain badge for a clip", () => {
    const { rerender } = render(<TrackHeader {...base} mute="saved" />);
    expect(document.querySelector(".sys-track-badge--mix")).not.toBeNull();
    rerender(<TrackHeader {...base} solo />);
    expect(document.querySelector(".sys-track-badge--mix")).not.toBeNull();
    rerender(<TrackHeader {...base} mute="saved" solo clipped />);
    expect(document.querySelector(".sys-track-badge")).not.toBeNull();
    expect(document.querySelector(".sys-track-badge--mix")).toBeNull();
    rerender(<TrackHeader {...base} />);
    expect(document.querySelector(".sys-track-badge")).toBeNull();
  });

  it("has no mix badge in the wide form", () => {
    render(<TrackHeader {...base} form="wide" mute="saved" solo />);
    expect(document.querySelector(".sys-track-badge")).toBeNull();
  });

  it("commits a level typed in the field", async () => {
    const user = userEvent.setup();
    const { onLevel } = setup();
    screen.getByRole("spinbutton", { name: "Maya level" }).focus();
    await user.keyboard("{Enter}-6{Enter}");
    expect(onLevel.mock.calls).toEqual([["track-1", -6]]);
  });

  it("steps the level 0.5 dB with an arrow", async () => {
    const user = userEvent.setup();
    const { onLevel } = setup();
    screen.getByRole("spinbutton", { name: "Maya level" }).focus();
    await user.keyboard("{ArrowUp}");
    expect(onLevel.mock.calls).toEqual([["track-1", -2.5]]);
  });
});

describe("TrackHeader as a guest sees it", () => {
  it("keeps a mix mute on and the level fixed, but lets them solo", async () => {
    const user = userEvent.setup();
    const { onMute, onSolo } = setup({ readOnly: true, mute: "saved" });
    await user.click(mute());
    await user.click(solo());
    expect(mute()).toHaveAttribute("aria-disabled", "true");
    expect(mute()).toHaveAccessibleDescription(
      "Muted in the mix. Only the host and editors can unmute it",
    );
    expect(onMute).not.toHaveBeenCalled();
    expect(onSolo).toHaveBeenCalledTimes(1);
    expect(
      screen.getByRole("spinbutton", { name: "Maya level" }),
    ).toHaveAttribute("aria-readonly", "true");
  });

  it("can still mute a track for themselves", async () => {
    const user = userEvent.setup();
    const { onMute } = setup({ readOnly: true });
    await user.click(mute());
    expect(onMute).toHaveBeenCalledTimes(1);
  });
});

describe("TrackHeader forms", () => {
  it("is the avatar alone on a phone, still named, with the state as a badge", () => {
    const { container } = render(
      <TrackHeader {...base} form="phone" mute="saved" />,
    );
    expect(container.querySelector(".sys-track")).toHaveAttribute(
      "data-form",
      "phone",
    );
    expect(select()).toHaveAccessibleDescription("Muted in the mix");
    expect(screen.queryByRole("spinbutton")).toBeNull();
    expect(screen.queryByRole("button", { name: "Mute Maya" })).toBeNull();
    expect(container.querySelector(".sys-track-name")).toBeNull();
    expect(container.querySelector(".sys-track-badge")).not.toBeNull();
  });

  it("shows a headphones badge for a soloed phone track", () => {
    const { container } = render(<TrackHeader {...base} form="phone" solo />);
    expect(container.querySelector(".sys-track-badge svg")).not.toBeNull();
  });

  it("adds the meter in the wide form only", () => {
    const { container, rerender } = render(
      <TrackHeader {...base} form="wide" playing={0.4} />,
    );
    expect(container.querySelector(".sys-track-meter")).not.toBeNull();
    expect(
      container
        .querySelector<HTMLElement>(".sys-track")
        ?.style.getPropertyValue("--sys-track-level"),
    ).toBe("0.4");
    rerender(<TrackHeader {...base} form="default" />);
    expect(container.querySelector(".sys-track-meter")).toBeNull();
  });

  it("keeps the live level between 0 and 1", () => {
    const { container, rerender } = render(
      <TrackHeader {...base} playing={3} />,
    );
    const level = () =>
      container
        .querySelector<HTMLElement>(".sys-track")
        ?.style.getPropertyValue("--sys-track-level");
    expect(level()).toBe("1");
    rerender(<TrackHeader {...base} playing={-1} />);
    expect(level()).toBe("0");
  });

  it("marks a set track so its controls show without a hover", () => {
    const { container, rerender } = render(<TrackHeader {...base} level={0} />);
    const header = () => container.querySelector(".sys-track");
    expect(header()).not.toHaveAttribute("data-set");
    rerender(<TrackHeader {...base} level={0} solo />);
    expect(header()).toHaveAttribute("data-set", "true");
    rerender(<TrackHeader {...base} level={-3} />);
    expect(header()).toHaveAttribute("data-set", "true");
  });
});

describe("TrackHeader reordering", () => {
  it("moves the track with Shift and Up or Down, only with Shift, and keeps those keys from the window", async () => {
    const user = userEvent.setup();
    const onMove = vi.fn();
    const seen = vi.fn();
    const keymap = (event: KeyboardEvent) =>
      event.key.startsWith("Arrow") && seen(event.key);
    window.addEventListener("keydown", keymap);
    onTestFinished(() => window.removeEventListener("keydown", keymap));
    render(<TrackHeader {...base} onMove={onMove} />);
    select().focus();
    await user.keyboard(
      "{ArrowUp}{Shift>}{ArrowUp}{ArrowDown}{ArrowLeft}{/Shift}",
    );
    expect(onMove.mock.calls).toEqual([
      ["track-1", -1],
      ["track-1", 1],
    ]);
    expect(seen.mock.calls).toEqual([["ArrowUp"], ["ArrowLeft"]]);
  });

  it("is draggable only when the host takes the drag, from the header and not from its controls", () => {
    const onDragStart = vi.fn();
    const { container, rerender } = render(<TrackHeader {...base} />);
    const header = () => container.querySelector<HTMLElement>(".sys-track");
    expect(header()).not.toHaveAttribute("draggable");
    rerender(<TrackHeader {...base} onDragStart={onDragStart} />);
    expect(header()).toHaveAttribute("draggable", "true");
    fireEvent.pointerDown(select());
    fireEvent.dragStart(select());
    fireEvent.pointerDown(header() as HTMLElement);
    fireEvent.dragStart(header() as HTMLElement);
    expect(onDragStart.mock.calls.map(([id]) => id)).toEqual([
      "track-1",
      "track-1",
    ]);
    fireEvent.pointerDown(mute());
    const refused = fireEvent.dragStart(header() as HTMLElement);
    fireEvent.pointerDown(screen.getByRole("spinbutton"));
    fireEvent.dragStart(header() as HTMLElement);
    expect(refused).toBe(false);
    expect(onDragStart).toHaveBeenCalledTimes(2);
  });

  it("marks the lifted header and the drop line", () => {
    const { container, rerender } = render(
      <TrackHeader {...base} reorder="lifted" />,
    );
    const header = () => container.querySelector(".sys-track");
    expect(header()).toHaveAttribute("data-reorder", "lifted");
    rerender(<TrackHeader {...base} reorder="after" />);
    expect(header()).toHaveAttribute("data-reorder", "after");
  });
});

describe("TrackHeader host attributes", () => {
  it("passes anchors to the header and to Mute and Solo", () => {
    const { container } = setup({
      anchorProps: {
        header: { "data-presence-anchor": "track:track-1" },
        mute: { "data-presence-anchor": "track-mute:track-1" },
        solo: { "data-presence-anchor": "track-solo:track-1" },
      },
    });
    expect(container.querySelector(".sys-track")).toHaveAttribute(
      "data-presence-anchor",
      "track:track-1",
    );
    expect(mute()).toHaveAttribute(
      "data-presence-anchor",
      "track-mute:track-1",
    );
    expect(solo()).toHaveAttribute(
      "data-presence-anchor",
      "track-solo:track-1",
    );
  });
});

describe("TrackHeader name", () => {
  it("has the name as its only text, in every form", () => {
    for (const name of ["Maya", LONG]) {
      for (const form of ["default", "wide", "phone"] as const) {
        const { unmount } = render(
          <TrackHeader {...base} name={name} form={form} />,
        );
        const button = screen.getByRole("button", { name });
        expect(button.textContent).toBe(name);
        unmount();
      }
    }
  });

  it("draws the avatar letters from CSS, hidden from assistive tech", () => {
    setup();
    const avatar = document.querySelector(".sys-person-avatar");
    expect(avatar).toHaveAttribute("aria-hidden", "true");
    expect(avatar).toHaveAttribute("data-initials", "M");
    expect(avatar?.textContent).toBe("");
  });

  it("lays the name out by its own direction", () => {
    setup();
    expect(document.querySelector(".sys-track-name")).toHaveAttribute(
      "dir",
      "auto",
    );
  });
});

describe("TrackHeader name tip", () => {
  const long = () => select(LONG);
  const hover = (target: Element = long()) =>
    fireEvent.pointerEnter(target, { pointerType: "mouse" });
  const wait = (ms: number) => {
    act(() => {
      vi.advanceTimersByTime(ms);
    });
  };
  const timers = fakeClock;
  const muteOf = (name: string) =>
    screen.getByRole("button", { name: `Mute ${name}` });

  it("shows the full name of a cut name after 400 ms of hover", () => {
    stubClipped(true);
    timers();
    setup({ name: LONG });
    hover();
    wait(399);
    expect(screen.queryByRole("tooltip")).toBeNull();
    wait(1);
    const tip = screen.getByRole("tooltip");
    expect(tip.textContent).toBe(LONG);
    expect(tip.querySelector(".sys-tip-title")).toHaveAttribute("dir", "auto");
  });

  it("shows it at once on keyboard focus, and Escape closes it until blur", async () => {
    stubClipped(true);
    focusVisible();
    const user = userEvent.setup();
    setup({ name: LONG });
    await user.tab();
    expect(long()).toHaveFocus();
    expect(screen.getByRole("tooltip").textContent).toBe(LONG);
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("tooltip")).toBeNull();
    expect(long()).toHaveFocus();
  });

  it("closes when the pointer leaves", () => {
    stubClipped(true);
    timers();
    setup({ name: LONG });
    hover();
    wait(400);
    fireEvent.pointerLeave(long());
    expect(screen.queryByRole("tooltip")).toBeNull();
  });

  it("never opens on touch, with no press before it, and a tap still selects", () => {
    stubClipped(true);
    timers();
    const { onSelect } = setup({ name: LONG });
    fireEvent.pointerEnter(long(), { pointerType: "touch" });
    wait(600);
    expect(screen.queryByRole("tooltip")).toBeNull();
    fireEvent.click(long());
    expect(onSelect).toHaveBeenCalledWith("track-1", false);
  });

  it("is quiet for a name that fits", () => {
    stubClipped(false);
    timers();
    setup();
    hover(select());
    wait(1000);
    expect(screen.queryByRole("tooltip")).toBeNull();
  });

  it("names the track and gives its status when the name fits", () => {
    stubClipped(false);
    timers();
    setup({ status: "Stem out of date" });
    hover(select());
    wait(400);
    const tip = screen.getByRole("tooltip");
    expect(tip).toHaveTextContent("Maya");
    expect(tip).toHaveTextContent("Stem out of date");
  });

  it("treats an empty status as none: no tip, no description, no stray stop", () => {
    stubClipped(false);
    timers();
    const { rerender } = setup({ status: "" });
    hover(select());
    wait(1000);
    expect(screen.queryByRole("tooltip")).toBeNull();
    expect(select()).not.toHaveAttribute("aria-describedby");
    rerender(<TrackHeader {...base} status="" rebuilding />);
    expect(select()).toHaveAccessibleDescription("Rebuilding");
    expect(select().getAttribute("aria-describedby")).not.toBeNull();
    const facts = document.getElementById(
      select().getAttribute("aria-describedby") ?? "",
    );
    expect(facts?.textContent).toBe("Rebuilding");
  });

  it("does not open when the header is pressed during the delay", () => {
    stubClipped(true);
    timers();
    setup({ name: LONG });
    hover();
    wait(200);
    fireEvent.pointerDown(long());
    wait(1000);
    expect(screen.queryByRole("tooltip")).toBeNull();
  });

  it("opens after a press on Mute: hover at 400 ms, focus at once", async () => {
    stubClipped(true);
    focusVisible();
    timers();
    setup({ name: LONG });
    fireEvent.pointerDown(muteOf(LONG));
    fireEvent.click(muteOf(LONG));
    hover();
    wait(399);
    expect(screen.queryByRole("tooltip")).toBeNull();
    wait(1);
    expect(screen.getByRole("tooltip")).toBeInTheDocument();
    fireEvent.pointerLeave(long());
    vi.useRealTimers();
    const user = userEvent.setup();
    await user.click(muteOf(LONG));
    await user.tab({ shift: true });
    expect(long()).toHaveFocus();
    expect(screen.getByRole("tooltip")).toBeInTheDocument();
  });

  it("stays open under a press on the padding or the level, and closes on a press of the name", () => {
    stubClipped(true);
    timers();
    setup({ name: LONG });
    hover();
    wait(400);
    fireEvent.pointerDown(document.querySelector(".sys-track") as HTMLElement);
    expect(screen.getByRole("tooltip")).toBeInTheDocument();
    fireEvent.pointerDown(screen.getByRole("spinbutton"));
    expect(screen.getByRole("tooltip")).toBeInTheDocument();
    fireEvent.pointerDown(long());
    expect(screen.queryByRole("tooltip")).toBeNull();
  });

  it("selects the track and closes when the tip itself is pressed", () => {
    stubClipped(true);
    timers();
    const onDragStart = vi.fn();
    const { onSelect, onMute } = setup({ name: LONG, onDragStart });
    hover();
    wait(400);
    const tip = screen.getByRole("tooltip");
    fireEvent.pointerDown(tip);
    expect(screen.getByRole("tooltip")).toBeInTheDocument();
    fireEvent.click(tip);
    expect(onSelect.mock.calls).toEqual([["track-1", false]]);
    expect(onMute).not.toHaveBeenCalled();
    expect(screen.queryByRole("tooltip")).toBeNull();
  });

  it("hides while the header is being reordered", () => {
    stubClipped(true);
    timers();
    const { rerender } = setup({ name: LONG });
    hover();
    wait(400);
    expect(screen.getByRole("tooltip")).toBeInTheDocument();
    rerender(<TrackHeader {...base} name={LONG} reorder="lifted" />);
    expect(screen.queryByRole("tooltip")).toBeNull();
  });

  it("is not opened by Mute or Solo", () => {
    stubClipped(true);
    timers();
    setup({ name: LONG });
    hover(muteOf(LONG));
    hover(screen.getByRole("button", { name: `Solo ${LONG}` }));
    wait(1000);
    expect(screen.queryByRole("tooltip")).toBeNull();
  });

  it("is not part of the accessible name or description", () => {
    stubClipped(true);
    timers();
    setup({ name: LONG, status: "Stem out of date" });
    hover();
    wait(400);
    const tip = screen.getByRole("tooltip");
    expect(long().getAttribute("aria-describedby") ?? "").not.toContain(tip.id);
    expect(long()).toHaveAccessibleName(LONG);
    expect(long()).toHaveAccessibleDescription("Stem out of date");
  });

  it("still moves the track with Shift and an arrow while the tip is open", async () => {
    stubClipped(true);
    focusVisible();
    const onMove = vi.fn();
    const user = userEvent.setup();
    setup({ name: LONG, onMove });
    await user.tab();
    expect(screen.getByRole("tooltip")).toBeInTheDocument();
    await user.keyboard("{Shift>}{ArrowUp}{/Shift}");
    expect(onMove).toHaveBeenCalledWith("track-1", -1);
  });

  it("hangs level with the name button, beside the header's inline end", () => {
    stubClipped(true);
    timers();
    const panel = vi.mocked(anchoredPanel.useAnchoredPanel);
    panel.mockClear();
    setup({ name: LONG });
    const rect = (left: number, top: number, width: number, height: number) =>
      DOMRect.fromRect({ x: left, y: top, width, height });
    vi.spyOn(long(), "getBoundingClientRect").mockReturnValue(
      rect(4, 20, 100, 30),
    );
    const header = long().closest(".sys-track") as HTMLElement;
    vi.spyOn(header, "getBoundingClientRect").mockReturnValue(
      rect(0, 10, 168, 72),
    );
    hover();
    wait(400);
    const options = panel.mock.calls.at(-1)?.[1];
    expect(options?.prefer).toBe("inline-end");
    expect(options?.ref.current).toBe(select(LONG));
    expect(options?.rect?.()).toEqual({
      left: 0,
      right: 168,
      top: 20,
      bottom: 50,
    });
  });

  it("follows its track when the track moves while it is open", async () => {
    stubClipped(true);
    focusVisible();
    const user = userEvent.setup();
    const props = { ...base, name: LONG, onMove: vi.fn() };
    const view = render(<TrackHeader {...props} index={0} />);
    const at = (top: number) =>
      DOMRect.fromRect({ x: 4, y: top, width: 100, height: 30 });
    const button = vi
      .spyOn(long(), "getBoundingClientRect")
      .mockReturnValue(at(20));
    vi.spyOn(
      long().closest(".sys-track") as HTMLElement,
      "getBoundingClientRect",
    ).mockReturnValue(
      DOMRect.fromRect({ x: 0, y: 10, width: 168, height: 72 }),
    );
    await user.tab();
    const tip = screen.getByRole("tooltip");
    expect(tip.style.top).toBe("20px");
    await user.keyboard("{Shift>}{ArrowDown}{/Shift}");
    expect(props.onMove).toHaveBeenCalledWith("track-1", 1);
    button.mockReturnValue(at(250));
    view.rerender(<TrackHeader {...props} index={1} />);
    expect(screen.getByRole("tooltip")).toBe(tip);
    expect(tip.style.top).toBe("250px");
  });

  it("stays open while the pointer crosses its own header to the tip, and not after", () => {
    stubClipped(true);
    timers();
    setup({ name: LONG });
    hover();
    wait(400);
    fireEvent.pointerOut(long(), {
      pointerType: "mouse",
      relatedTarget: muteOf(LONG),
    });
    expect(screen.getByRole("tooltip")).toBeInTheDocument();
    fireEvent.pointerLeave(long().closest(".sys-track") as HTMLElement);
    expect(screen.queryByRole("tooltip")).toBeNull();
  });

  it("stays open while the pointer crosses the gap to the tip, and closes off that path or on a press there", () => {
    stubClipped(true);
    timers();
    setup({ name: LONG });
    const rect = (left: number, top: number, width: number, height: number) =>
      DOMRect.fromRect({ x: left, y: top, width, height });
    vi.spyOn(long(), "getBoundingClientRect").mockReturnValue(
      rect(4, 20, 100, 30),
    );
    const header = long().closest(".sys-track") as HTMLElement;
    vi.spyOn(header, "getBoundingClientRect").mockReturnValue(
      rect(0, 10, 168, 72),
    );
    const open = () => {
      hover();
      wait(400);
      vi.spyOn(
        screen.getByRole("tooltip"),
        "getBoundingClientRect",
      ).mockReturnValue(rect(176, 24, 300, 20));
    };
    const away = { pointerType: "mouse", clientX: 172 };
    open();
    fireEvent.pointerLeave(header, { ...away, clientY: 21 });
    fireEvent.pointerMove(document.body, { ...away, clientY: 48 });
    expect(screen.getByRole("tooltip")).toBeInTheDocument();
    fireEvent.pointerMove(document.body, { ...away, clientY: 60 });
    expect(screen.queryByRole("tooltip")).toBeNull();
    open();
    fireEvent.pointerLeave(header, { ...away, clientY: 30 });
    fireEvent.pointerDown(document.body, { ...away, clientY: 30 });
    expect(screen.queryByRole("tooltip")).toBeNull();
  });

  it("never opens from a name the pointer left for Mute before the delay", () => {
    stubClipped(true);
    timers();
    setup({ name: LONG });
    hover();
    wait(200);
    fireEvent.pointerOut(long(), {
      pointerType: "mouse",
      relatedTarget: muteOf(LONG),
    });
    wait(1000);
    expect(screen.queryByRole("tooltip")).toBeNull();
  });

  it("a press keeps it closed while the pointer rests on the name, through the blur the press causes", () => {
    stubClipped(true);
    timers();
    setup({
      name: LONG,
      onSelect: () => muteOf(LONG).focus(),
    });
    hover();
    wait(400);
    fireEvent.pointerDown(long());
    act(() => long().focus());
    fireEvent.click(long(), { detail: 1 });
    expect(muteOf(LONG)).toHaveFocus();
    wait(1500);
    expect(screen.queryByRole("tooltip")).toBeNull();
    fireEvent.pointerLeave(long());
    hover();
    wait(400);
    expect(screen.getByRole("tooltip")).toBeInTheDocument();
  });

  it("leaves no stale state after a press on the tip: the next hover and the next keyboard focus show it", async () => {
    stubClipped(true);
    timers();
    const { onSelect } = setup({ name: LONG });
    hover();
    wait(400);
    const tip = screen.getByRole("tooltip");
    fireEvent.pointerEnter(tip, { pointerType: "mouse" });
    fireEvent.click(tip, { detail: 1 });
    expect(onSelect).toHaveBeenCalledWith("track-1", false);
    expect(screen.queryByRole("tooltip")).toBeNull();
    hover();
    wait(400);
    expect(screen.getByRole("tooltip")).toBeInTheDocument();
    fireEvent.pointerLeave(long().closest(".sys-track") as HTMLElement);
    expect(screen.queryByRole("tooltip")).toBeNull();
    focusVisible();
    act(() => long().focus());
    expect(screen.getByRole("tooltip")).toBeInTheDocument();
  });

  it("shows the name over a phone header's avatar on keyboard focus", async () => {
    stubClipped(true);
    focusVisible();
    const user = userEvent.setup();
    setup({ form: "phone" });
    await user.tab();
    expect(screen.getByRole("tooltip")).toHaveTextContent("Maya");
  });

  it("has no axe violations with the tip open", async () => {
    stubClipped(true);
    focusVisible();
    const user = userEvent.setup();
    const { container } = setup({ name: LONG });
    await user.tab();
    expect(screen.getByRole("tooltip")).toBeInTheDocument();
    await expectNoA11yViolations(container);
  });
});

describe("TrackHeader name tip and Escape", () => {
  const timers = fakeClock;
  const keys = () => {
    const seen = vi.fn();
    const spy = (event: KeyboardEvent) => seen(event.key);
    window.addEventListener("keydown", spy);
    onTestFinished(() => window.removeEventListener("keydown", spy));
    return seen;
  };

  it("leaves Escape to the window when a focused short name draws no tip", async () => {
    focusVisible();
    stubClipped(false);
    const seen = keys();
    const user = userEvent.setup();
    setup();
    await user.tab();
    expect(select()).toHaveFocus();
    expect(screen.queryByRole("tooltip")).toBeNull();
    await user.keyboard("{Escape}");
    expect(seen).toHaveBeenCalledWith("Escape");
  });

  it("closes a hover-opened tip on Escape while focus is on Mute, and keeps the focus", async () => {
    stubClipped(true);
    timers();
    const seen = keys();
    setup({ name: LONG });
    const muted = screen.getByRole("button", { name: `Mute ${LONG}` });
    act(() => muted.focus());
    fireEvent.pointerEnter(select(LONG), { pointerType: "mouse" });
    act(() => {
      vi.advanceTimersByTime(400);
    });
    expect(screen.getByRole("tooltip")).toBeInTheDocument();
    fireEvent.keyDown(muted, { key: "Escape" });
    expect(screen.queryByRole("tooltip")).toBeNull();
    expect(muted).toHaveFocus();
    expect(seen).not.toHaveBeenCalled();
    fireEvent.keyDown(muted, { key: "Escape" });
    expect(seen).toHaveBeenCalledWith("Escape");
  });

  it("stays closed when the focus a press moved away is put back, even after the pointer left", async () => {
    focusVisible();
    stubClipped(true);
    const user = userEvent.setup();
    setup({
      name: LONG,
      onSelect: () =>
        screen.getByRole("button", { name: `Mute ${LONG}` }).focus(),
    });
    const muted = screen.getByRole("button", { name: `Mute ${LONG}` });
    fireEvent.pointerEnter(select(LONG), { pointerType: "mouse" });
    fireEvent.pointerDown(select(LONG), { pointerType: "mouse" });
    act(() => select(LONG).focus());
    fireEvent.pointerUp(select(LONG), { pointerType: "mouse" });
    expect(screen.queryByRole("tooltip")).toBeNull();
    fireEvent.click(select(LONG), { detail: 1 });
    expect(muted).toHaveFocus();
    fireEvent.pointerLeave(select(LONG).closest(".sys-track") as HTMLElement);
    fireEvent.keyDown(muted, { key: "Escape" });
    act(() => select(LONG).focus());
    expect(screen.queryByRole("tooltip")).toBeNull();
    await user.tab();
    await user.tab({ shift: true });
    expect(screen.getByRole("tooltip")).toBeInTheDocument();
  });

  it("opens when Tab brings back the focus a press moved away", async () => {
    focusVisible();
    stubClipped(true);
    const user = userEvent.setup();
    setup({
      name: LONG,
      onSelect: () =>
        screen.getByRole("button", { name: `Mute ${LONG}` }).focus(),
    });
    await user.tab();
    expect(screen.getByRole("tooltip")).toBeInTheDocument();
    await user.keyboard("{Enter}");
    expect(screen.queryByRole("tooltip")).toBeNull();
    fireEvent.keyDown(document.activeElement as Element, { key: "Escape" });
    act(() => select(LONG).focus());
    expect(screen.queryByRole("tooltip")).toBeNull();
    await user.keyboard("{Enter}");
    expect(select(LONG)).not.toHaveFocus();
    await user.tab({ shift: true });
    expect(select(LONG)).toHaveFocus();
    expect(screen.getByRole("tooltip")).toBeInTheDocument();
  });

  it("opens on keyboard focus after a press that left the focus where it was", async () => {
    focusVisible();
    stubClipped(true);
    const user = userEvent.setup();
    setup({ name: LONG });
    await user.tab();
    await user.keyboard("{Enter}");
    expect(select(LONG)).toHaveFocus();
    expect(screen.queryByRole("tooltip")).toBeNull();
    await user.tab();
    await user.tab({ shift: true });
    expect(screen.getByRole("tooltip")).toBeInTheDocument();
  });

  it("keeps a focused name's tip closed after Escape while the pointer rests on the tip", async () => {
    focusVisible();
    stubClipped(true);
    const user = userEvent.setup();
    setup({ name: LONG });
    await user.tab();
    fireEvent.pointerEnter(screen.getByRole("tooltip"), {
      pointerType: "mouse",
    });
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("tooltip")).toBeNull();
    expect(select(LONG)).toHaveFocus();
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("tooltip")).toBeNull();
  });

  it("keeps a focused name's tip closed after Escape while the pointer crosses the header", async () => {
    focusVisible();
    stubClipped(true);
    timers();
    setup({ name: LONG });
    act(() => select(LONG).focus());
    expect(screen.getByRole("tooltip")).toBeInTheDocument();
    fireEvent.keyDown(select(LONG), { key: "Escape" });
    fireEvent.pointerEnter(select(LONG), { pointerType: "mouse" });
    act(() => {
      vi.advanceTimersByTime(400);
    });
    expect(screen.queryByRole("tooltip")).toBeNull();
    fireEvent.pointerLeave(select(LONG).closest(".sys-track") as HTMLElement);
    expect(screen.queryByRole("tooltip")).toBeNull();
    act(() => select(LONG).blur());
    act(() => select(LONG).focus());
    expect(screen.getByRole("tooltip")).toBeInTheDocument();
  });

  it("shows the tip on the next keyboard focus after a tap moved the focus away", () => {
    focusVisible();
    stubClipped(true);
    setup({
      name: LONG,
      onSelect: () =>
        screen.getByRole("button", { name: `Mute ${LONG}` }).focus(),
    });
    fireEvent.pointerDown(select(LONG), { pointerType: "touch" });
    act(() => select(LONG).focus());
    fireEvent.click(select(LONG), { detail: 1 });
    expect(select(LONG)).not.toHaveFocus();
    act(() => select(LONG).focus());
    expect(screen.getByRole("tooltip")).toBeInTheDocument();
  });

  it("does not swallow Escape while the header is being reordered", async () => {
    focusVisible();
    stubClipped(true);
    const seen = keys();
    const user = userEvent.setup();
    setup({ name: LONG, reorder: "lifted" });
    await user.tab();
    expect(screen.queryByRole("tooltip")).toBeNull();
    await user.keyboard("{Escape}");
    expect(seen).toHaveBeenCalledWith("Escape");
  });
});

describe("TrackHeader accessible name", () => {
  it("is the name alone for a clipped long name", () => {
    stubClipped(true);
    setup({ name: LONG });
    expect(select(LONG)).toHaveAccessibleName(LONG);
  });

  it("does not take a mute or solo badge into the phone form's name", () => {
    const { rerender } = render(
      <TrackHeader {...base} form="phone" mute="saved" />,
    );
    expect(document.querySelector(".sys-track-badge")).not.toBeNull();
    expect(select()).toHaveAccessibleName("Maya");
    rerender(<TrackHeader {...base} form="phone" solo />);
    expect(select()).toHaveAccessibleName("Maya");
    rerender(<TrackHeader {...base} form="phone" clipped />);
    expect(select()).toHaveAccessibleName("Maya");
  });
});

describe("TrackHeader accessibility", () => {
  it("has no axe violations in any state", async () => {
    for (const over of [
      {},
      { form: "wide", playing: 0.5, solo: true },
      { form: "phone", mute: "saved" },
      { mute: "implied", rebuilding: true, selected: true },
      { clipped: true, status: "Stem out of date" },
      { readOnly: true, mute: "saved" },
    ] satisfies Partial<TrackHeaderProps>[]) {
      const { container, unmount } = setup(over);
      await expectNoA11yViolations(container);
      unmount();
    }
  });

  it("names its track for focus lookup without the lane attribute a drop hit-test reads", () => {
    const { container } = setup({ id: "maya" });
    const root = container.querySelector(".sys-track");
    expect(root).toHaveAttribute("data-header-track-id", "maya");
    expect(root).not.toHaveAttribute("data-track-id");
  });
});
