import { composeStory, setProjectAnnotations } from "@storybook/react-vite";
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { userEvent as storyUser } from "storybook/test";
import { afterEach, describe, expect, it, vi } from "vitest";
import preview from "../../.storybook/preview";
import { type CssRule, cssRules } from "../test/cssRules";
import { expectTip } from "../test/expectTip";
import {
  dragInterrupts,
  pageInterrupts,
  pageRotations,
  resetViewport,
  trackInterruptSignals,
} from "../test/pageInterrupts";
import { FakeResizeObserver, stubResizeObserver } from "../test/resizeObserver";
import { systemCss } from "../test/systemCss";
import { UNAVAILABLE_REASON } from "../utils/disabledReason";
import { Player, type PlayerProps } from "./Player";
import * as stories from "./Player.stories";
import { TimeGoTo } from "./TimeGoTo";

const base: PlayerProps = {
  form: "bar",
  playing: false,
  time: "12:04",
  total: "52:10",
  onPlayPause: () => undefined,
};
const SOLO_DETAIL = "Solo Rosa. Other tracks are silent for you only.";
const SOLO_TWO = {
  label: "2 tracks",
  detail: "Solo Rosa and Sam. Other tracks are silent for you only.",
};
const chapters = [
  { title: "Cold open", time: "0:00", at: 0 },
  { title: "The long way round", time: "26:05", at: 0.5 },
];

describe("Player time field", () => {
  const goTo = () => screen.getByRole("button", { name: /Go to time/ });
  const field = () => screen.getByRole("textbox", { name: "Go to time" });
  const BAD = "Type a time like 12:04, 12m4s or 754.";

  it("names the bar's time Go to time when it can seek, and Expand player when it can expand", () => {
    const { rerender } = render(<Player {...base} onSeekTo={vi.fn()} />);
    expect(goTo()).toHaveAccessibleName("12:04. Go to time");
    expect(screen.queryByRole("button", { name: /Expand player/ })).toBeNull();
    rerender(<Player {...base} onExpand={vi.fn()} onSeekTo={vi.fn()} />);
    expect(
      screen.getByRole("button", { name: /Expand player/ }),
    ).toHaveAccessibleName("12:04. Expand player");
    expect(screen.queryByRole("button", { name: /Go to time/ })).toBeNull();
    expect(document.querySelector(".sys-player-expand")).toBeNull();
  });

  it("keeps Go to time on the time and hangs Expand player on a chevron when expandChevron is set", async () => {
    const onExpand = vi.fn();
    render(
      <Player {...base} onExpand={onExpand} expandChevron onSeekTo={vi.fn()} />,
    );
    expect(goTo()).toHaveAccessibleName("12:04. Go to time");
    const chevron = screen.getByRole("button", { name: "Expand player" });
    expect(chevron).toHaveClass("sys-player-expand");
    expect(chevron).toHaveAccessibleDescription("Expand player");
    await userEvent.click(chevron);
    expect(onExpand).toHaveBeenCalledOnce();
  });

  it("opens a focused textbox with the whole time selected", async () => {
    render(<Player {...base} duration={3130} onSeekTo={vi.fn()} />);
    await userEvent.click(goTo());
    const input = field() as HTMLInputElement;
    expect(input).toHaveFocus();
    expect(input.value).toBe("12:04.000");
    expect(input.selectionStart).toBe(0);
    expect(input.selectionEnd).toBe(input.value.length);
    expect(input).toHaveAttribute("enterkeyhint", "go");
    expect(input).toHaveAttribute("autocomplete", "off");
  });

  it.each([
    ["Enter", "{Enter}"],
    ["Space", " "],
  ])("opens from the keyboard with %s", async (_n, key) => {
    render(<Player {...base} duration={3130} onSeekTo={vi.fn()} />);
    goTo().focus();
    await userEvent.keyboard(key);
    expect(field()).toHaveFocus();
  });

  it.each([
    ["12m4s", 724],
    ["12:04", 724],
    ["754", 754],
  ])(
    "seeks to %s on Enter and returns focus to the time",
    async (text, sec) => {
      const onSeekTo = vi.fn();
      render(<Player {...base} duration={3130} onSeekTo={onSeekTo} />);
      await userEvent.click(goTo());
      await userEvent.keyboard(`${text}{Enter}`);
      expect(onSeekTo).toHaveBeenCalledExactlyOnceWith(sec);
      expect(screen.queryByRole("textbox", { name: "Go to time" })).toBeNull();
      expect(goTo()).toHaveFocus();
    },
  );

  it("closes on Escape with no seek, restores the time and returns focus", async () => {
    const onSeekTo = vi.fn();
    render(<Player {...base} duration={3130} onSeekTo={onSeekTo} />);
    await userEvent.click(goTo());
    await userEvent.keyboard("99{Escape}");
    expect(onSeekTo).not.toHaveBeenCalled();
    expect(screen.queryByRole("textbox", { name: "Go to time" })).toBeNull();
    expect(goTo()).toHaveAccessibleName("12:04 / 52:10. Go to time");
    expect(goTo()).toHaveFocus();
  });

  it("stops Escape from reaching listeners above the field", async () => {
    const above = vi.fn();
    render(
      <div role="presentation" onKeyDown={above}>
        <Player {...base} duration={3130} onSeekTo={vi.fn()} />
      </div>,
    );
    await userEvent.click(goTo());
    above.mockClear();
    const event = new KeyboardEvent("keydown", {
      key: "Escape",
      bubbles: true,
      cancelable: true,
    });
    act(() => {
      field().dispatchEvent(event);
    });
    expect(event.defaultPrevented).toBe(true);
    expect(above).not.toHaveBeenCalled();
  });

  it("closes on blur with no seek and leaves focus where it went", async () => {
    const onSeekTo = vi.fn();
    render(
      <>
        <button type="button">Elsewhere</button>
        <Player {...base} duration={3130} onSeekTo={onSeekTo} />
      </>,
    );
    await userEvent.click(goTo());
    await userEvent.type(field(), "5");
    await userEvent.click(screen.getByRole("button", { name: "Elsewhere" }));
    expect(onSeekTo).not.toHaveBeenCalled();
    expect(screen.queryByRole("textbox", { name: "Go to time" })).toBeNull();
    expect(screen.getByRole("button", { name: "Elsewhere" })).toHaveFocus();
  });

  it.each(["", "abc", "12:60", "-5", "1m90s"])(
    "keeps the field open and says so for %j",
    async (text) => {
      const onSeekTo = vi.fn();
      render(<Player {...base} duration={3130} onSeekTo={onSeekTo} />);
      await userEvent.click(goTo());
      await userEvent.keyboard("{Control>}a{/Control}{Backspace}");
      if (text) await userEvent.keyboard(text);
      await userEvent.keyboard("{Enter}");
      expect(onSeekTo).not.toHaveBeenCalled();
      expect(field()).toHaveAttribute("aria-invalid", "true");
      expect(field()).toHaveValue(text);
      expect(field()).toHaveFocus();
      expect(screen.getAllByText(BAD)).toHaveLength(1);
      expect(screen.getByRole("alert")).toHaveTextContent(BAD);
      expect(field()).toHaveAccessibleDescription(BAD);
    },
  );

  it("clears the error as soon as the text changes", async () => {
    render(<Player {...base} duration={3130} onSeekTo={vi.fn()} />);
    await userEvent.click(goTo());
    await userEvent.keyboard("abc{Enter}");
    expect(field()).toHaveAttribute("aria-invalid", "true");
    await userEvent.keyboard("d");
    expect(field()).not.toHaveAttribute("aria-invalid", "true");
  });

  it("announces a seek and a clamped seek in its own polite region, and an error once through the alert", async () => {
    const onSeekTo = vi.fn();
    render(<Player {...base} duration={3130} onSeekTo={onSeekTo} />);
    const region = () =>
      document.querySelector(
        "[aria-live=polite]:not([data-follow-detail])",
      ) as HTMLElement;
    await userEvent.click(goTo());
    await userEvent.keyboard("12m4s{Enter}");
    expect(region()).toHaveTextContent("Moved to 12:04.");
    await userEvent.click(goTo());
    await userEvent.keyboard("99:00{Enter}");
    expect(onSeekTo).toHaveBeenLastCalledWith(5940);
    expect(region()).toHaveTextContent("Moved to 52:10, the end.");
    await userEvent.click(goTo());
    await userEvent.keyboard("nope{Enter}");
    expect(region()).not.toHaveTextContent(BAD);
    expect(screen.getByRole("alert")).toHaveTextContent(BAD);
  });

  it.each([
    ["0:12.5", 4000, 12.5, "0:12.5"],
    ["0:12.3454", 4000, 12.3454, "0:12.345"],
    ["0:12.3456", 4000, 12.3456, "0:12.346"],
    ["0:59.9995", 4000, 59.9995, "1:00"],
    ["1:00:00.050", 4000, 3600.05, "1:00:00.05"],
    ["99:00", 3130.125, 5940, "52:10.125, the end"],
  ] as const)(
    "reports %s to the same millisecond precision as the Player clock",
    async (text, duration, requested, announced) => {
      const onSeekTo = vi.fn();
      render(<Player {...base} duration={duration} onSeekTo={onSeekTo} />);
      await userEvent.click(goTo());
      await userEvent.keyboard(`${text}{Enter}`);
      expect(onSeekTo).toHaveBeenCalledExactlyOnceWith(requested);
      expect(goTo()).toHaveFocus();
      expect(
        document.querySelector("[aria-live=polite]:not([data-follow-detail])"),
      ).toHaveTextContent(`Moved to ${announced}.`);
    },
  );

  it("announces an identical seek again by changing the region's text", async () => {
    render(<Player {...base} duration={3130} onSeekTo={vi.fn()} />);
    const region = () =>
      document.querySelector(
        "[aria-live=polite]:not([data-follow-detail])",
      ) as HTMLElement;
    const texts: (string | null)[] = [];
    for (let i = 0; i < 3; i += 1) {
      await userEvent.click(goTo());
      await userEvent.keyboard("12m5s{Enter}");
      texts.push(region().textContent);
    }
    expect(texts[0]).not.toBe(texts[1]);
    expect(texts[1]).not.toBe(texts[2]);
    for (const text of texts) expect(text).toMatch(/^Moved to 12:05\.\u00a0?$/);
  });

  it("remounts the error node on every invalid Enter so it is announced again", async () => {
    render(<Player {...base} duration={3130} onSeekTo={vi.fn()} />);
    await userEvent.click(goTo());
    await userEvent.keyboard("nope{Enter}");
    const first = screen.getByRole("alert");
    await userEvent.keyboard("{Enter}");
    expect(screen.getByRole("alert")).not.toBe(first);
    expect(field()).toHaveAccessibleDescription(BAD);
  });

  it("describes the field with the format hint until it has an error", async () => {
    render(<Player {...base} duration={3130} onSeekTo={vi.fn()} />);
    await userEvent.click(goTo());
    expect(field()).toHaveAccessibleDescription(BAD);
    expect(screen.queryByRole("alert")).toBeNull();
    expect(field()).toHaveAttribute("placeholder", "12:04");
  });

  it("does not seek on Enter over the untouched time, and closes with focus back", async () => {
    const onSeekTo = vi.fn();
    render(<Player {...base} duration={3130} onSeekTo={onSeekTo} />);
    await userEvent.click(goTo());
    await userEvent.keyboard("{Enter}");
    expect(onSeekTo).not.toHaveBeenCalled();
    expect(screen.queryByRole("textbox", { name: "Go to time" })).toBeNull();
    expect(goTo()).toHaveFocus();
  });

  it("ignores a key-repeat Enter and an Enter pressed during IME composition", async () => {
    const onSeekTo = vi.fn();
    render(<Player {...base} duration={3130} onSeekTo={onSeekTo} />);
    await userEvent.click(goTo());
    await userEvent.keyboard("{Control>}a{/Control}12m4s");
    fireEvent.keyDown(field(), { key: "Enter", repeat: true });
    fireEvent.keyDown(field(), { key: "Enter", isComposing: true });
    fireEvent.keyDown(field(), { key: "Enter", keyCode: 229 });
    expect(onSeekTo).not.toHaveBeenCalled();
    expect(field()).toBeInTheDocument();
    fireEvent.keyDown(field(), { key: "Enter" });
    expect(onSeekTo).toHaveBeenCalledExactlyOnceWith(724);
  });

  it("does not let a blur fired while Enter or Escape removes the field cancel the focus return", async () => {
    render(<Player {...base} duration={3130} onSeekTo={vi.fn()} />);
    for (const key of ["12m5s{Enter}", "{Escape}"]) {
      await userEvent.click(goTo());
      const input = field();
      const remove = input.remove.bind(input);
      input.remove = () => {
        fireEvent.blur(input);
        remove();
      };
      const parent = input.parentElement as HTMLElement;
      const removeChild = parent.removeChild.bind(parent);
      parent.removeChild = ((node: Node) => {
        if (node === input) fireEvent.blur(input);
        return removeChild(node);
      }) as typeof parent.removeChild;
      await userEvent.keyboard(key);
      expect(goTo()).toHaveFocus();
    }
  });

  it("leaves the typed text alone when the playhead time ticks", async () => {
    const { rerender } = render(
      <Player {...base} duration={3130} onSeekTo={vi.fn()} />,
    );
    await userEvent.click(goTo());
    await userEvent.keyboard("{Control>}a{/Control}12m");
    rerender(
      <Player {...base} time="12:05" duration={3130} onSeekTo={vi.fn()} />,
    );
    expect(field()).toHaveValue("12m");
    expect(field()).toHaveFocus();
  });

  it("closes without a seek when the Player unmounts while open", async () => {
    const onSeekTo = vi.fn();
    const { unmount } = render(
      <Player {...base} duration={3130} onSeekTo={onSeekTo} />,
    );
    await userEvent.click(goTo());
    unmount();
    expect(onSeekTo).not.toHaveBeenCalled();
  });

  it("is an inert button until the episode has a duration", async () => {
    const onSeekTo = vi.fn();
    render(<Player {...base} duration={0} onSeekTo={onSeekTo} />);
    await userEvent.click(goTo());
    expect(screen.queryByRole("textbox", { name: "Go to time" })).toBeNull();
    expect(onSeekTo).not.toHaveBeenCalled();
  });

  it("is disabled with a reason when there is nothing to play", async () => {
    render(
      <Player
        {...base}
        duration={3130}
        status="Import audio to play."
        playUnavailable
        onSeekTo={vi.fn()}
      />,
    );
    await userEvent.click(goTo());
    expect(screen.queryByRole("textbox", { name: "Go to time" })).toBeNull();
    const unavailable =
      goTo().hasAttribute("disabled") ||
      goTo().getAttribute("aria-disabled") === "true";
    expect(unavailable).toBe(true);
  });

  it("puts the field in the expanded readout, and a Go to time button there with onExpand too", async () => {
    const onSeekTo = vi.fn();
    render(
      <Player
        {...base}
        form="expanded"
        duration={3130}
        playhead={0.5}
        onSeek={vi.fn()}
        onSeekTo={onSeekTo}
        onExpand={vi.fn()}
      />,
    );
    expect(screen.queryByRole("button", { name: /Expand player/ })).toBeNull();
    await userEvent.click(goTo());
    await userEvent.keyboard("12:04{Enter}");
    expect(onSeekTo).toHaveBeenCalledExactlyOnceWith(724);
    expect(goTo()).toHaveFocus();
  });

  it("shows no time field in the expanded form without onSeekTo", () => {
    render(<Player {...base} form="expanded" duration={3130} />);
    expect(screen.queryByRole("button", { name: /Go to time/ })).toBeNull();
  });

  it("sizes every new field rule in rem and tokens, never px", () => {
    const css = systemCss().replace(/\s+/g, " ");
    const rules = css.match(
      /\.sys-player-time-(?:field|input|error)[^{]*\{[^}]*\}/g,
    );
    expect(rules?.length).toBeGreaterThanOrEqual(5);
    for (const rule of rules ?? []) {
      expect(rule).not.toMatch(/\d+(\.\d+)?px/);
    }
    expect(css).toMatch(/\.sys-player-time-input ?\{[^}]*inline-size: 8\.5rem/);
  });

  it("keeps the field's own border and leaves the shared danger rules on border-color", () => {
    const css = systemCss().replace(/\s+/g, " ");
    expect(css).toMatch(
      /\.sys-player-time-input\[aria-invalid="true"\] ?\{ border-color: var\(--color-danger\);/,
    );
    expect(css).not.toMatch(
      /box-shadow: inset 0 0 0 var\(--selection-outline-width\) var\(--color-danger\)/,
    );
  });
});

describe("Player", () => {
  it("seeks from the expanded overview strip, and not from the bar", () => {
    const onSeek = vi.fn();
    const { rerender } = render(
      <Player
        {...base}
        form="expanded"
        duration={3130}
        playhead={0.5}
        onSeek={onSeek}
      />,
    );
    fireEvent.keyDown(
      screen.getByRole("slider", { name: "Episode overview" }),
      {
        key: "End",
      },
    );
    expect(onSeek).toHaveBeenCalledWith(1);
    rerender(<Player {...base} form="bar" onSeek={onSeek} />);
    expect(screen.queryByRole("slider")).toBeNull();
  });

  it.each(["bar", "expanded"] as const)(
    "shows the status line and describes a disabled Play with it in the %s form",
    (form) => {
      render(
        <Player
          {...base}
          form={form}
          status="Import audio to play."
          playUnavailable
        />,
      );
      const play = screen.getByRole("button", { name: "Play" });
      expect(play).toHaveAttribute("aria-disabled", "true");
      expect(play).toHaveAccessibleDescription("Import audio to play.");
      expect(screen.getByText("Import audio to play.")).toBeVisible();
    },
  );

  it("announces Space on the Play button", () => {
    render(<Player {...base} />);
    expect(screen.getByRole("button", { name: "Play" })).toHaveAttribute(
      "aria-keyshortcuts",
      "Space",
    );
  });

  it("shows a mix status without disabling Play", () => {
    render(<Player {...base} status="Mix out of date" />);
    expect(screen.getByText("Mix out of date")).toBeVisible();
    expect(screen.getByRole("button", { name: "Play" })).not.toHaveAttribute(
      "aria-disabled",
    );
  });

  it.each(["bar", "expanded"] as const)(
    "shows the status text in the pill and gives it a hover title, in the %s form",
    (form) => {
      render(<Player {...base} form={form} status="Mix out of date" />);
      const pill = screen
        .getByText("Mix out of date")
        .closest(".sys-player-pill") as HTMLElement;
      expect(pill).toHaveTextContent("Mix out of date");
      expectTip(pill, "Mix out of date");
    },
  );

  it("shows the total duration under the expanded strip when the episode has one", () => {
    render(<Player {...base} form="expanded" total="52:10" duration={3130} />);
    expect(document.querySelector(".sys-player-total")).toHaveTextContent(
      "52:10",
    );
  });

  describe("speed button (#3816)", () => {
    const speed = (extra: Partial<NonNullable<PlayerProps["speed"]>> = {}) => ({
      rate: 1.5,
      next: 2,
      onCycle: vi.fn(),
      ...extra,
    });

    it.each([
      ["bar", ".sys-player-left"],
      ["expanded", ".sys-player-actions"],
      ["dock", ".sys-listen-dock-transport"],
    ] as const)(
      "is one button named with its speed, in the right place of the %s form",
      (form, holder) => {
        const props = speed();
        render(<Player {...base} form={form} speed={props} />);
        const button = screen.getByRole("button", {
          name: "Playback speed, 1.5×",
        });
        expect(button).toHaveTextContent("1.5×");
        expectTip(button, "Playback speed 1.5×. Next: 2×");
        expect(document.querySelector(holder)).toContainElement(button);
        expect(screen.queryByRole("status", { name: /Playback speed/ })).toBe(
          null,
        );
      },
    );

    it("sits first in the expanded actions row and between Play and Comment in the dock", () => {
      const { unmount } = render(
        <Player
          {...base}
          form="expanded"
          speed={speed()}
          hearMenu={{ mode: "mix", onMode: () => undefined }}
          onComment={() => undefined}
        />,
      );
      const actions = document.querySelector(".sys-player-actions");
      expect(actions?.firstElementChild).toBe(
        screen.getByRole("button", { name: /^Playback speed/ }),
      );
      unmount();
      render(
        <Player
          {...base}
          form="dock"
          speed={speed()}
          onComment={() => undefined}
          onChapters={() => undefined}
        />,
      );
      const names = Array.from(
        document.querySelectorAll(".sys-listen-dock-transport button"),
      ).map((el) => el.getAttribute("aria-label"));
      expect(
        screen.getByRole("button", { name: "Chapters" }),
      ).toHaveAccessibleDescription("Chapters");
      expect(names).toEqual([
        "Chapters",
        "Back 15 seconds",
        "Play",
        "Forward 15 seconds",
        "Playback speed, 1.5×",
        "Comment at 12:04",
      ]);
    });

    it("steps by a press and by Enter and Space", async () => {
      const props = speed();
      render(<Player {...base} form="expanded" speed={props} />);
      const button = screen.getByRole("button", { name: /^Playback speed/ });
      await userEvent.click(button);
      button.focus();
      await userEvent.keyboard("{Enter}");
      await userEvent.keyboard(" ");
      expect(props.onCycle).toHaveBeenCalledTimes(3);
    });

    it("shows a scan's rate and marks it", () => {
      render(
        <Player
          {...base}
          form="expanded"
          speed={speed({ rate: 4, scan: true })}
        />,
      );
      const button = screen.getByRole("button", { name: "Playback speed, 4×" });
      expect(button).toHaveAttribute("data-scan");
    });

    it.each(["bar", "expanded", "dock"] as const)(
      "stays focusable and gives its reason as text in the %s form",
      async (form) => {
        const props = speed({
          rate: 1,
          disabledReason: "Following Maya. Speed follows them.",
        });
        render(<Player {...base} form={form} speed={props} />);
        const button = screen.getByRole("button", {
          name: "Playback speed, 1×",
        });
        expect(button).toHaveAttribute("aria-disabled", "true");
        expect(button).not.toBeDisabled();
        expect(button).toHaveAccessibleDescription(
          "Following Maya. Speed follows them.",
        );
        expect(
          screen.getByText("Following Maya. Speed follows them."),
        ).toBeVisible();
        button.focus();
        expect(button).toHaveFocus();
        await userEvent.click(button);
        expect(props.onCycle).toHaveBeenCalledOnce();
      },
    );

    it("draws no button without a speed, and no pill ever", () => {
      render(<Player {...base} form="bar" />);
      expect(screen.queryByRole("button", { name: /^Playback speed/ })).toBe(
        null,
      );
      expect(document.querySelector(".sys-player-rate")).toBeNull();
    });

    it.each(["", "   "])(
      "normalizes blank speed disabledReason %j across title, note, and aria-describedby",
      (blank) => {
        const props = speed({ rate: 1, disabledReason: blank });
        render(<Player {...base} form="bar" speed={props} />);
        const button = screen.getByRole("button", {
          name: "Playback speed, 1×",
        });
        expect(button).toHaveAttribute("aria-disabled", "true");
        expectTip(button, UNAVAILABLE_REASON);
        const note = screen.getByText(UNAVAILABLE_REASON);
        expect(note).toBeVisible();
        expect(button).toHaveAttribute("aria-describedby", note.id);
      },
    );
  });

  it.each(["bar", "expanded", "dock"] as const)(
    "shows no total duration in the %s form until the episode has one",
    (form) => {
      const { rerender } = render(
        <Player
          {...base}
          form={form}
          time="00:00.000"
          total="00:00.000"
          duration={0}
          onSeekTo={vi.fn()}
        />,
      );
      const total = () => document.querySelector(".sys-player-total");
      expect(total()).toBeNull();
      if (form === "bar") {
        expect(
          screen.getByRole("button", { name: /Go to time/ }),
        ).toHaveAccessibleName("00:00.000. Go to time");
      }

      rerender(
        <Player {...base} form={form} duration={3130} onSeekTo={vi.fn()} />,
      );
      expect(total()).toHaveTextContent("52:10");
      if (form === "bar") {
        expect(
          screen.getByRole("button", { name: /Go to time/ }),
        ).toHaveAccessibleName("12:04 / 52:10. Go to time");
      }
    },
  );

  it("does not hide the total duration label on a narrow Player", () => {
    // A rule starts after a brace, a semicolon or a comment, however its
    // selector is wrapped.
    const css = systemCss().replace(/\s+/g, " ");
    const hides = (sel: string) =>
      new RegExp(`(^|[{};]|\\*/) ?${sel} ?\\{[^}]*display: ?none`);
    expect(css).toMatch(
      hides(
        "\\.sys-player:not\\(\\.sys-player--expanded\\) \\.sys-player-time \\.sys-player-total",
      ),
    );
    expect(css).not.toMatch(hides("\\.sys-player-total"));
    expect(css).not.toMatch(
      hides("\\.sys-player--expanded[^{,]*\\.sys-player-total"),
    );
  });

  it.each(["bar", "expanded"] as const)(
    "leaves Comment out where no handler is given, in the %s form",
    (form) => {
      const { rerender } = render(<Player {...base} form={form} />);
      expect(screen.queryByRole("button", { name: "Comment" })).toBeNull();
      rerender(<Player {...base} form={form} onComment={() => undefined} />);
      expect(
        screen.getByRole("button", { name: "Comment" }),
      ).toBeInTheDocument();
    },
  );

  it("switches A and B as a segmented control", async () => {
    const user = userEvent.setup();
    const onHearOriginal = vi.fn();
    const { rerender } = render(
      <Player {...base} onHearOriginal={onHearOriginal} />,
    );
    const pressed = () =>
      ["Original", "Edited"].map((name) =>
        screen.getByRole("button", { name }).getAttribute("aria-pressed"),
      );
    expect(screen.getByRole("group", { name: "Audition" })).toBeInTheDocument();
    expect(pressed()).toEqual(["false", "true"]);
    await user.click(screen.getByRole("button", { name: "Original" }));
    expect(onHearOriginal).toHaveBeenLastCalledWith(true);
    rerender(<Player {...base} hearOriginal onHearOriginal={onHearOriginal} />);
    expect(pressed()).toEqual(["true", "false"]);
    await user.click(screen.getByRole("button", { name: "Edited" }));
    expect(onHearOriginal).toHaveBeenLastCalledWith(false);
  });

  it("leaves A/B out for a guest", () => {
    render(<Player {...base} guest />);
    expect(screen.queryByRole("button", { name: "Original" })).toBeNull();
  });

  it("shows the audio error as a danger pill with Retry in both forms", async () => {
    const user = userEvent.setup();
    const onRetry = vi.fn();
    const { rerender } = render(
      <Player {...base} state="error" onRetry={onRetry} />,
    );
    expect(screen.getByText("Audio error").closest(".pill")).toHaveClass(
      "sys-pill--danger",
    );
    await user.click(screen.getByRole("button", { name: "Retry" }));
    rerender(
      <Player
        {...base}
        form="expanded"
        state="error"
        errorLabel="Audio failed to load"
        onRetry={onRetry}
      />,
    );
    expectTip(
      screen.getByText("Audio failed to load").closest(".pill"),
      "Audio failed to load",
    );
    await user.click(screen.getByRole("button", { name: "Retry" }));
    expect(onRetry).toHaveBeenCalledTimes(2);
  });

  it.each([false, true])(
    "identifies an audio error on the existing expansion target (chevron: %s)",
    (expandChevron) => {
      const { container } = render(
        <Player
          {...base}
          state="error"
          onExpand={vi.fn()}
          expandChevron={expandChevron}
          onSeekTo={vi.fn()}
        />,
      );
      const expand = screen.getByRole("button", {
        name: /Audio error.*Expand player/,
      });
      expect(expand).toContainElement(
        container.querySelector(".sys-player-error-mark"),
      );
    },
  );

  it("labels Comment and Retry in the expanded Player", () => {
    render(
      <Player
        {...base}
        form="expanded"
        state="error"
        onComment={vi.fn()}
        onRetry={vi.fn()}
      />,
    );
    for (const name of ["Comment", "Retry"])
      expect(screen.getByRole("button", { name }).textContent?.trim()).toBe(
        name,
      );
  });

  it("moves focus to the twin toggle when the audio error badge expands and Collapse folds it", async () => {
    const user = userEvent.setup();
    function Toggling() {
      const [form, setForm] = useState<PlayerProps["form"]>("bar");
      return (
        <Player
          {...base}
          form={form}
          state="error"
          onExpand={() => setForm("expanded")}
          onCollapse={() => setForm("bar")}
        />
      );
    }
    render(<Toggling />);
    const expand = () =>
      screen.getByRole("button", { name: /Audio error.*Expand player/ });
    await user.click(expand());
    const collapse = screen.getByRole("button", { name: "Collapse player" });
    expect(collapse).toHaveFocus();
    await user.keyboard("{Enter}");
    expect(expand()).toHaveFocus();
  });

  it("explains the length change from cuts in a tooltip", () => {
    const { container } = render(<Player {...base} cuts="−4 min 10 s" />);
    expectTip(
      container.querySelector(".sys-player-cuts"),
      "Length change from your cuts",
    );
  });

  it("gives each Status pill a tooltip, since a narrow bar shows only its glyph", () => {
    const { rerender } = render(
      <Player
        {...base}
        solo={{ label: "Rosa", detail: SOLO_DETAIL }}
        state="mix-updating"
      />,
    );
    expectTip(screen.getByText("Solo Rosa").closest(".pill"), SOLO_DETAIL);
    expectTip(
      screen.getByText("Updating mix").closest(".pill"),
      "Updating mix",
    );
    rerender(<Player {...base} state="error" />);
    expectTip(screen.getByText("Audio error").closest(".pill"), "Audio error");
  });

  it("tells a chapter row's index, and collapses with a named icon button", async () => {
    const user = userEvent.setup();
    const onChapter = vi.fn();
    const onCollapse = vi.fn();
    render(
      <Player
        {...base}
        form="expanded"
        title="Episode 14"
        chapters={chapters}
        chapter={0}
        onChapter={onChapter}
        onCollapse={onCollapse}
      />,
    );
    await user.click(
      screen.getByRole("button", { name: /The long way round/ }),
    );
    expect(onChapter).toHaveBeenCalledWith(1);
    expect(screen.getByRole("button", { name: /Cold open/ })).toHaveAttribute(
      "aria-current",
      "true",
    );
    expect(
      screen.getByRole("button", { name: /The long way round/ }),
    ).not.toHaveAttribute("aria-current");
    const collapse = screen.getByRole("button", { name: "Collapse player" });
    expect(collapse).toHaveAccessibleDescription("Collapse player");
    await user.click(collapse);
    expect(onCollapse).toHaveBeenCalledOnce();
  });

  it.each([
    ["bar", "bar"],
    ["expanded form", "expanded"],
  ] as const)(
    "names the skips in the %s and passes the signed seconds",
    async (_label, form) => {
      const user = userEvent.setup();
      const onSkip = vi.fn();
      render(<Player {...base} form={form} onSkip={onSkip} />);
      await user.click(screen.getByRole("button", { name: "Back 15 seconds" }));
      await user.click(
        screen.getByRole("button", { name: "Forward 15 seconds" }),
      );
      expect(onSkip.mock.calls).toEqual([[-15], [15]]);
      for (const name of ["Back 15 seconds", "Forward 15 seconds"]) {
        expect(
          screen.getByRole("button", { name }),
        ).toHaveAccessibleDescription(name);
      }
    },
  );

  it("marks Play with a shape and names the followed person in the Player", () => {
    const { container } = render(
      <Player {...base} following={{ name: "Rosa", colorIndex: 1 }} />,
    );
    expect(container.querySelector(".sys-play")).toHaveAttribute(
      "data-following",
    );
    expect(
      container.querySelector(".sys-player-follow-mark"),
    ).toBeInTheDocument();
    expect(container.querySelector(".sys-player-following")).toHaveTextContent(
      "Following Rosa",
    );
  });

  it("explains a partial follow in the pill tooltip and a status for screen readers", () => {
    render(
      <Player
        {...base}
        following={{
          name: "Rosa",
          colorIndex: 1,
          detail: "in Pipeline (host-only) · auditioning FX",
        }}
      />,
    );
    const pill = document.querySelector(".sys-player-following");
    expectTip(
      pill,
      "Following Rosa · in Pipeline (host-only) · auditioning FX",
    );
    expect(document.querySelector("[data-follow-detail]")).toHaveTextContent(
      "in Pipeline (host-only) · auditioning FX",
    );
    expect(pill).toHaveTextContent(
      "· in Pipeline (host-only) · auditioning FX",
    );
  });

  it("keeps one status region mounted so a detail that appears is announced", () => {
    const { rerender } = render(
      <Player {...base} following={{ name: "Rosa", colorIndex: 1 }} />,
    );
    const region = document.querySelector("[data-follow-detail]");
    expect(region).toHaveAttribute("aria-live", "polite");
    expect(region).toHaveTextContent("Following Rosa");
    rerender(
      <Player
        {...base}
        following={{ name: "Rosa", colorIndex: 1, detail: "auditioning FX" }}
      />,
    );
    expect(document.querySelector("[data-follow-detail]")).toBe(region);
    expect(region).toHaveTextContent("auditioning FX");
  });

  it("draws a numbered name and speaks it without the middot", () => {
    const { container } = render(
      <Player
        {...base}
        following={{
          name: "Guest ·3",
          srName: "Guest 3",
          colorIndex: 1,
          detail: "auditioning FX",
        }}
        onUnfollow={vi.fn()}
      />,
    );
    expect(container.querySelector(".sys-player-pill-text")).toHaveTextContent(
      "Following Guest ·3",
    );
    expect(document.querySelector("[data-follow-detail]")).toHaveTextContent(
      "auditioning FX",
    );
    expect(
      screen.getByRole("button", { name: "Stop following Guest 3" }),
    ).toBeTruthy();
  });

  it("hides the drawn pill text and speaks the number without the middot", () => {
    const { container } = render(
      <Player
        {...base}
        following={{ name: "Guest ·3", srName: "Guest 3", colorIndex: 1 }}
      />,
    );
    const pill = container.querySelector(".sys-player-following");
    expect(pill?.querySelector(".sys-player-pill-text")).toHaveAttribute(
      "aria-hidden",
      "true",
    );
    expect(pill?.querySelector(".sr-only")).toHaveTextContent(
      "Following Guest 3",
    );
    expect(pill?.querySelector(".sr-only")?.textContent).not.toContain("·");
  });

  it("announces the spoken name when the follow has no detail", () => {
    render(
      <Player
        {...base}
        following={{ name: "Guest ·3", srName: "Guest 3", colorIndex: 1 }}
      />,
    );
    expect(document.querySelector("[data-follow-detail]")).toHaveTextContent(
      "Following Guest 3",
    );
  });

  it("adds no status role to a Player that is not following", () => {
    render(<Player {...base} />);
    expect(screen.queryByRole("status")).toBeNull();
  });

  it("shows a named pill when the follow is complete without adding another Stop following button", () => {
    const { container } = render(
      <Player
        {...base}
        following={{ name: "Rosa", colorIndex: 1 }}
        onUnfollow={vi.fn()}
      />,
    );
    expectTip(
      container.querySelector(".sys-player-following"),
      "Following Rosa",
    );
    expect(screen.queryByRole("button", { name: /Stop following/ })).toBeNull();
  });

  describe("hear original", () => {
    afterEach(() => vi.restoreAllMocks());

    const press = (button: HTMLElement) =>
      fireEvent.pointerDown(button, { button: 0 });
    const releaseAfter = (button: HTMLElement, ms: number) => {
      const start = performance.now();
      vi.spyOn(performance, "now").mockReturnValue(start + ms);
      fireEvent.pointerUp(button);
    };

    it("hears the original on press and stays on after a quick release", () => {
      const onHearOriginal = vi.fn();
      render(<Player {...base} onHearOriginal={onHearOriginal} />);
      const a = screen.getByRole("button", { name: "Original" });
      press(a);
      expect(onHearOriginal).toHaveBeenLastCalledWith(true);
      releaseAfter(a, 20);
      expect(onHearOriginal).toHaveBeenCalledTimes(1);
    });

    it("goes back on release after a hold, and ignores the click that follows", () => {
      const onHearOriginal = vi.fn();
      render(<Player {...base} onHearOriginal={onHearOriginal} />);
      const a = screen.getByRole("button", { name: "Original" });
      press(a);
      releaseAfter(a, 600);
      expect(onHearOriginal.mock.calls).toEqual([[true], [false]]);
      fireEvent.click(a);
      expect(onHearOriginal).toHaveBeenCalledTimes(2);
    });

    it("leaves the original on when it was already on before the hold", () => {
      const onHearOriginal = vi.fn();
      render(<Player {...base} hearOriginal onHearOriginal={onHearOriginal} />);
      const a = screen.getByRole("button", { name: "Original" });
      press(a);
      releaseAfter(a, 600);
      expect(onHearOriginal).not.toHaveBeenCalled();
    });

    describe("an interrupt mid-hold", () => {
      afterEach(resetViewport);

      it.each(Object.entries(dragInterrupts))(
        "%s restores B and stops the hold",
        (_name, interrupt) => {
          const onHearOriginal = vi.fn();
          render(<Player {...base} onHearOriginal={onHearOriginal} />);
          const a = screen.getByRole("button", { name: "Original" });
          press(a);
          act(() => {
            interrupt();
          });
          expect(onHearOriginal.mock.calls).toEqual([[true], [false]]);
        },
      );

      it.each(Object.entries(dragInterrupts))(
        "%s while A was already on changes nothing",
        (_name, interrupt) => {
          const onHearOriginal = vi.fn();
          render(
            <Player {...base} hearOriginal onHearOriginal={onHearOriginal} />,
          );
          const a = screen.getByRole("button", { name: "Original" });
          press(a);
          act(() => {
            interrupt();
          });
          fireEvent.pointerUp(a);
          expect(onHearOriginal).not.toHaveBeenCalled();
        },
      );

      it.each(Object.entries(dragInterrupts))(
        "%s then the lifted finger's pointerup and click do not latch A again",
        (_name, interrupt) => {
          const onHearOriginal = vi.fn();
          render(<Player {...base} onHearOriginal={onHearOriginal} />);
          const a = screen.getByRole("button", { name: "Original" });
          press(a);
          act(() => {
            interrupt();
          });
          releaseAfter(a, 20);
          fireEvent.click(a);
          expect(onHearOriginal.mock.calls).toEqual([[true], [false]]);
        },
      );

      it("does not swallow an Enter click after an interrupted press", () => {
        const onHearOriginal = vi.fn();
        render(<Player {...base} onHearOriginal={onHearOriginal} />);
        const a = screen.getByRole("button", { name: "Original" });
        press(a);
        act(() => {
          pageInterrupts.blur();
        });
        fireEvent.keyDown(a, { key: "Enter" });
        fireEvent.click(a);
        expect(onHearOriginal.mock.calls).toEqual([[true], [false], [true]]);
      });

      it("swallows the click right after an interrupt once, then the next click latches A", () => {
        const onHearOriginal = vi.fn();
        render(<Player {...base} onHearOriginal={onHearOriginal} />);
        const a = screen.getByRole("button", { name: "Original" });
        press(a);
        act(() => {
          pageInterrupts.blur();
        });
        fireEvent.click(a);
        expect(onHearOriginal.mock.calls).toEqual([[true], [false]]);
        fireEvent.click(a);
        expect(onHearOriginal.mock.calls).toEqual([[true], [false], [true]]);
      });

      it("keeps the hold through a height-only resize", () => {
        const onHearOriginal = vi.fn();
        render(<Player {...base} onHearOriginal={onHearOriginal} />);
        const a = screen.getByRole("button", { name: "Original" });
        press(a);
        act(() => pageRotations.heightResize());
        expect(onHearOriginal.mock.calls).toEqual([[true]]);
        releaseAfter(a, 600);
        expect(onHearOriginal.mock.calls).toEqual([[true], [false]]);
      });

      it("keeps the hold when the page becomes visible again", () => {
        const onHearOriginal = vi.fn();
        render(<Player {...base} onHearOriginal={onHearOriginal} />);
        const a = screen.getByRole("button", { name: "Original" });
        press(a);
        vi.spyOn(document, "visibilityState", "get").mockReturnValue("visible");
        act(() => {
          document.dispatchEvent(new Event("visibilitychange"));
        });
        expect(onHearOriginal.mock.calls).toEqual([[true]]);
        releaseAfter(a, 600);
        expect(onHearOriginal.mock.calls).toEqual([[true], [false]]);
      });

      it("a fresh hold works after an interrupt", () => {
        const onHearOriginal = vi.fn();
        render(<Player {...base} onHearOriginal={onHearOriginal} />);
        const a = screen.getByRole("button", { name: "Original" });
        press(a);
        act(() => {
          pageInterrupts.pagehide();
        });
        fireEvent.pointerUp(a);
        fireEvent.click(a);
        press(a);
        releaseAfter(a, 600);
        expect(onHearOriginal.mock.calls).toEqual([
          [true],
          [false],
          [true],
          [false],
        ]);
      });

      it("leaves no interrupt listener behind after an interrupt or a release", () => {
        const signals = trackInterruptSignals();
        render(<Player {...base} onHearOriginal={vi.fn()} />);
        const a = screen.getByRole("button", { name: "Original" });
        press(a);
        expect(signals.live()).toBeGreaterThan(0);
        act(() => {
          pageInterrupts.blur();
        });
        expect(signals.live()).toBe(0);
        press(a);
        releaseAfter(a, 600);
        expect(signals.registered()).toBeGreaterThan(0);
        expect(signals.live()).toBe(0);
      });
    });
  });

  describe("hear menu", () => {
    it("opens on right-click and picks a mode", async () => {
      const user = userEvent.setup();
      const onMode = vi.fn();
      render(<Player {...base} hearMenu={{ mode: "mix", onMode }} />);
      fireEvent.contextMenu(screen.getByRole("group", { name: "Audition" }));
      const full = await screen.findByRole("menuitemradio", {
        name: "Full mix",
      });
      expect(full).toHaveAttribute("aria-checked", "true");
      await user.click(
        screen.getByRole("menuitemradio", { name: "Without mix processing" }),
      );
      expect(onMode).toHaveBeenCalledWith("edited");
      expect(screen.queryByRole("menu")).toBeNull();
    });

    it("opens from its button too, with the three modes in plain words", async () => {
      const user = userEvent.setup();
      render(
        <Player {...base} hearMenu={{ mode: "original", onMode: vi.fn() }} />,
      );
      await user.click(screen.getByRole("button", { name: "Hear options" }));
      expect(
        screen.getAllByRole("menuitemradio").map((row) => row.textContent),
      ).toEqual(["Full mix", "Without mix processing", "Original"]);
      expect(
        screen.getByRole("menuitemradio", { name: "Original" }),
      ).toHaveAttribute("aria-checked", "true");
    });

    it("tabs from B to its button, opens with Enter and gives focus back on Escape", async () => {
      const user = userEvent.setup();
      render(<Player {...base} hearMenu={{ mode: "mix", onMode: vi.fn() }} />);
      const trigger = screen.getByRole("button", { name: "Hear options" });
      screen.getByRole("button", { name: "Edited" }).focus();
      await user.tab();
      expect(trigger).toHaveFocus();
      await user.keyboard("{Enter}");
      expect(
        await screen.findByRole("menu", { name: "Hear" }),
      ).toBeInTheDocument();
      await user.keyboard("{Escape}");
      expect(screen.queryByRole("menu")).toBeNull();
      await waitFor(() => expect(trigger).toHaveFocus());
    });

    it("has no menu for a guest, who hears the mix only", () => {
      render(
        <Player {...base} guest hearMenu={{ mode: "mix", onMode: vi.fn() }} />,
      );
      expect(screen.queryByRole("button", { name: "Hear options" })).toBeNull();
      expect(screen.queryByRole("button", { name: "Edited" })).toBeNull();
    });

    it("names the edit hear mode in B's title, preserves editMode while original is active, and falls back when omitted", () => {
      const onMode = vi.fn();
      const { rerender } = render(<Player {...base} abKeys={{ b: "B" }} />);
      expectTip(
        screen.getByRole("button", { name: "Edited" }),
        "Hear the edit (B)",
      );
      rerender(
        <Player
          {...base}
          abKeys={{ b: "B" }}
          hearMenu={{ mode: "mix", onMode }}
        />,
      );
      expectTip(
        screen.getByRole("button", { name: "Edited" }),
        "Hear the edit — Full mix (B)",
      );
      rerender(
        <Player
          {...base}
          abKeys={{ b: "B" }}
          hearMenu={{ mode: "edited", onMode }}
        />,
      );
      expectTip(
        screen.getByRole("button", { name: "Edited" }),
        "Hear the edit — Without mix processing (B)",
      );
      rerender(
        <Player
          {...base}
          abKeys={{ b: "B" }}
          hearMenu={{ mode: "original", editMode: "edited", onMode }}
        />,
      );
      expectTip(
        screen.getByRole("button", { name: "Edited" }),
        "Hear the edit — Without mix processing (B)",
      );
      rerender(
        <Player
          {...base}
          abKeys={{ b: "B" }}
          hearMenu={{ mode: "original", editMode: "mix", onMode }}
        />,
      );
      expectTip(
        screen.getByRole("button", { name: "Edited" }),
        "Hear the edit — Full mix (B)",
      );
      rerender(
        <Player
          {...base}
          abKeys={{ b: "B" }}
          hearMenu={{ mode: "original", onMode }}
        />,
      );
      expectTip(
        screen.getByRole("button", { name: "Edited" }),
        "Hear the edit (B)",
      );
    });
  });

  it.each(["bar", "expanded"] as const)(
    "the %s form has a Comment button that fires with a handler",
    async (form) => {
      const user = userEvent.setup();
      const onComment = vi.fn();
      render(<Player {...base} form={form} onComment={onComment} />);
      await user.click(screen.getByRole("button", { name: "Comment" }));
      expect(onComment).toHaveBeenCalledOnce();
    },
  );

  it.each(["bar", "expanded"] as const)(
    "the %s form has no Comment button without a handler",
    (form) => {
      render(<Player {...base} form={form} />);
      expect(screen.queryByRole("button", { name: "Comment" })).toBeNull();
    },
  );

  it("shows Collapse player with a handler", () => {
    render(<Player {...base} form="expanded" onCollapse={() => undefined} />);
    expect(
      screen.getByRole("button", { name: "Collapse player" }),
    ).toBeInTheDocument();
  });

  it("shows no Collapse player without a handler", () => {
    render(<Player {...base} form="expanded" />);
    expect(
      screen.queryByRole("button", { name: "Collapse player" }),
    ).toBeNull();
  });

  describe("dock form", () => {
    const dock = {
      ...base,
      form: "dock" as const,
      time: "1:26",
      total: "52:10",
    };

    it("shows the scrubber, readout and transport with no expand control", () => {
      render(
        <Player
          {...dock}
          duration={3130}
          playhead={0.5}
          onSeek={vi.fn()}
          onComment={vi.fn()}
          onExpand={vi.fn()}
          onSeekTo={vi.fn()}
        />,
      );
      expect(
        screen.getByRole("slider", { name: "Episode overview" }),
      ).toBeVisible();
      expect(screen.queryByRole("button", { name: /Go to time/ })).toBeNull();
      expect(screen.queryByRole("textbox", { name: "Go to time" })).toBeNull();
      expect(screen.getByText("1:26")).toBeVisible();
      expect(screen.getByText("52:10")).toBeVisible();
      for (const name of [
        "Back 15 seconds",
        "Play",
        "Forward 15 seconds",
        "Comment at 1:26",
      ])
        expect(screen.getByRole("button", { name })).toBeVisible();
      expect(
        screen.queryByRole("button", { name: /Expand player/ }),
      ).toBeNull();
      expect(screen.getByText("Comment")).toBeVisible();
    });

    describe("dock reserve", () => {
      const property = "--player-dock-height";
      const root = document.documentElement;
      let height = 100;

      function measured() {
        stubResizeObserver({ reportOnObserve: true });
        vi.spyOn(window, "getComputedStyle").mockReturnValue({
          minBlockSize: "100px",
        } as CSSStyleDeclaration);
        vi.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(
          () => ({ height }) as DOMRect,
        );
      }

      afterEach(() => {
        vi.restoreAllMocks();
        vi.unstubAllGlobals();
        root.style.removeProperty(property);
        height = 100;
      });

      it("reserves the measured height once the dock outgrows its token", () => {
        height = 410;
        measured();
        render(<Player {...dock} onComment={vi.fn()} />);
        expect(root.style.getPropertyValue(property)).toBe("410px");
      });

      it("leaves the token alone while the dock fits it", () => {
        measured();
        render(<Player {...dock} onComment={vi.fn()} />);
        expect(root.style.getPropertyValue(property)).toBe("");
      });

      it("drops the reserve when the dock shrinks back, and on unmount", () => {
        height = 410;
        measured();
        const { container, unmount } = render(
          <Player {...dock} onComment={vi.fn()} />,
        );
        expect(root.style.getPropertyValue(property)).toBe("410px");
        height = 100;
        act(() =>
          FakeResizeObserver.of(
            container.querySelector(".sys-listen-dock")!,
          ).fire(),
        );
        expect(root.style.getPropertyValue(property)).toBe("");
        height = 300;
        act(() =>
          FakeResizeObserver.of(
            container.querySelector(".sys-listen-dock")!,
          ).fire(),
        );
        expect(root.style.getPropertyValue(property)).toBe("300px");
        unmount();
        expect(root.style.getPropertyValue(property)).toBe("");
      });
    });

    it("is a labelled region, so a screen reader can jump to it", () => {
      render(<Player {...dock} />);
      expect(screen.getByRole("region", { name: "Player" })).toBeVisible();
    });

    it("has no Comment button without a handler", () => {
      render(<Player {...dock} />);
      expect(screen.queryByRole("button", { name: /^Comment/ })).toBeNull();
    });

    it("shows the mix status as visible text, and the chapter when the mix is fine", () => {
      const { rerender } = render(
        <Player
          {...dock}
          status="Mix out of date"
          chapters={chapters}
          chapter={1}
        />,
      );
      expect(screen.getByText("Mix out of date")).toBeVisible();
      expect(screen.queryByText("The long way round")).toBeNull();
      rerender(<Player {...dock} chapters={chapters} chapter={1} />);
      expect(screen.getByText("The long way round")).toBeVisible();
    });

    it("offers Chapters only with a handler, and runs it", async () => {
      const onChapters = vi.fn();
      const { rerender } = render(<Player {...dock} />);
      expect(screen.queryByRole("button", { name: "Chapters" })).toBeNull();
      rerender(<Player {...dock} onChapters={onChapters} />);
      await userEvent.click(screen.getByRole("button", { name: "Chapters" }));
      expect(onChapters).toHaveBeenCalledTimes(1);
    });

    it("keeps a status button that explains the status", async () => {
      const onStatusInfo = vi.fn();
      render(
        <Player {...dock} status="No mix yet" onStatusInfo={onStatusInfo} />,
      );
      await userEvent.click(screen.getByRole("button", { name: "No mix yet" }));
      expect(onStatusInfo).toHaveBeenCalledTimes(1);
    });
  });

  it("keeps the bar's Comment in a folded phone frame for a guest only, as a 44 px target", () => {
    const { rerender } = render(
      <Player {...base} onComment={() => undefined} />,
    );
    expect(screen.getByRole("button", { name: "Comment" })).not.toHaveClass(
      "sys-player-comment--guest",
    );
    rerender(<Player {...base} guest onComment={() => undefined} />);
    const comment = screen.getByRole("button", { name: "Comment" });
    expect(comment).toHaveClass("sys-player-comment");
    expect(comment).toHaveClass("sys-player-comment--guest");
    const css = systemCss();
    expect(css).toMatch(
      /html\[data-frame-short\][^{]*\.sys-player-comment:not\(\.sys-player-comment--guest\)[^{]*\{[^}]*display:\s*none/,
    );
    expect(css).toMatch(
      /html\[data-frame-short\]:not\(\[data-shell="phone"\]\)\s*\.sys-player-comment--guest\s*\{[^}]*display:\s*none/,
    );
    expect(css).toMatch(
      /html\[data-frame-short\]\[data-shell="phone"\]\s*\.sys-player-comment--guest\s*\{[^}]*var\(--touch-min\)/,
    );
    expect(css).not.toMatch(
      /html\[data-frame-short\] \.sys-player-comment\s*\{/,
    );
  });
});

describe("TimeGoTo onOpenChange", () => {
  const goTo = () => screen.getByRole("button", { name: /Go to time/ });

  it("reports opening, a commit, Escape and blur as open then closed", async () => {
    const onOpenChange = vi.fn();
    render(
      <TimeGoTo
        time="12:04"
        duration={3130}
        onSeekTo={vi.fn()}
        onOpenChange={onOpenChange}
      />,
    );
    expect(onOpenChange).not.toHaveBeenCalled();
    await userEvent.click(goTo());
    expect(onOpenChange).toHaveBeenLastCalledWith(true);
    await userEvent.keyboard("{Escape}");
    expect(onOpenChange).toHaveBeenLastCalledWith(false);
    await userEvent.click(goTo());
    await userEvent.keyboard("5m{Enter}");
    expect(onOpenChange).toHaveBeenLastCalledWith(false);
    await userEvent.click(goTo());
    await userEvent.tab();
    expect(onOpenChange).toHaveBeenLastCalledWith(false);
    expect(onOpenChange.mock.calls.map(([open]) => open)).toEqual([
      true,
      false,
      true,
      false,
      true,
      false,
    ]);
  });

  it("reports closed when it unmounts while open", async () => {
    const onOpenChange = vi.fn();
    const { unmount } = render(
      <TimeGoTo
        time="12:04"
        duration={3130}
        onSeekTo={vi.fn()}
        onOpenChange={onOpenChange}
      />,
    );
    await userEvent.click(goTo());
    unmount();
    expect(onOpenChange).toHaveBeenLastCalledWith(false);
  });

  it("does not report on unmount when it was closed", () => {
    const onOpenChange = vi.fn();
    const { unmount } = render(
      <TimeGoTo
        time="12:04"
        duration={3130}
        onSeekTo={vi.fn()}
        onOpenChange={onOpenChange}
      />,
    );
    unmount();
    expect(onOpenChange).not.toHaveBeenCalled();
  });
});

describe("Player Solo pill", () => {
  const rosa = { label: "Rosa", detail: SOLO_DETAIL };

  it("shows Solo with the track and a Clear solo button that calls onClearSolo", async () => {
    const onClearSolo = vi.fn();
    render(<Player {...base} solo={rosa} onClearSolo={onClearSolo} />);
    expect(screen.getByText("Solo Rosa")).toBeInTheDocument();
    const clear = screen.getByRole("button", { name: "Clear solo" });
    expectTip(clear, "Clear solo");
    expect(clear).toHaveClass("sys-pill-x");
    await userEvent.click(clear);
    expect(onClearSolo).toHaveBeenCalledOnce();
  });

  it("puts the detail in the pill's tooltip", () => {
    render(<Player {...base} solo={SOLO_TWO} onClearSolo={vi.fn()} />);
    expectTip(
      screen.getByText("Solo 2 tracks").closest(".pill"),
      SOLO_TWO.detail,
    );
  });

  it("moves focus to Play when the clear button had focus", async () => {
    const onClearSolo = vi.fn();
    render(<Player {...base} solo={rosa} onClearSolo={onClearSolo} />);
    screen.getByRole("button", { name: "Clear solo" }).focus();
    await userEvent.keyboard("{Enter}");
    expect(onClearSolo).toHaveBeenCalledOnce();
    expect(document.querySelector(".sys-play-btn")).toHaveFocus();
  });

  it("moves focus to Play when the click never focused the clear button", () => {
    const onClearSolo = vi.fn();
    render(
      <>
        <button type="button">Elsewhere</button>
        <Player {...base} solo={rosa} onClearSolo={onClearSolo} />
      </>,
    );
    const clear = screen.getByRole("button", { name: "Clear solo" });
    expect(clear).not.toHaveFocus();
    fireEvent.click(clear);
    expect(onClearSolo).toHaveBeenCalledOnce();
    expect(document.querySelector(".sys-play-btn")).toHaveFocus();
  });

  it("moves focus to Play in the expanded form", () => {
    render(
      <Player {...base} form="expanded" solo={rosa} onClearSolo={vi.fn()} />,
    );
    fireEvent.click(screen.getByRole("button", { name: "Clear solo" }));
    expect(document.querySelector(".sys-play-btn")).toHaveFocus();
  });

  it("keeps the solo detail out of the reading flow and still describes Play with it", () => {
    render(<Player {...base} solo={rosa} onClearSolo={vi.fn()} />);
    const detail = screen.getAllByText(SOLO_DETAIL);
    expect(detail.every((el) => el.hasAttribute("hidden"))).toBe(true);
  });

  it("has no clear button without onClearSolo", () => {
    render(<Player {...base} solo={rosa} />);
    expect(screen.getByText("Solo Rosa")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Clear solo" })).toBeNull();
  });

  it("draws nothing for a guest", () => {
    render(<Player {...base} guest solo={rosa} onClearSolo={vi.fn()} />);
    expect(screen.queryByText("Solo Rosa")).toBeNull();
    expect(screen.queryByRole("button", { name: "Clear solo" })).toBeNull();
  });

  it("keeps Clear solo out of every fit, narrow and short-frame rule that drops Stop following", () => {
    const rules = cssRules(systemCss());
    const endsIn = (rule: CssRule, target: RegExp) =>
      rule.selectors.some((selector) => target.test(selector));
    const hides = (rule: CssRule) =>
      /display:\s*none|inline-size:\s*1px/.test(rule.body);
    const hidden = rules.filter(hides);
    expect(hidden.filter((r) => endsIn(r, /\.sys-player-solo$/))).toEqual([]);
    expect(
      hidden.filter((r) => endsIn(r, /\.sys-player-solo \.sys-pill-x$/)),
    ).toEqual([]);
    expect(
      hidden.filter((r) =>
        endsIn(r, /(?<!\.sys-player-following) \.sys-pill-x$|^\.sys-pill-x$/),
      ),
    ).toEqual([]);
    const followingX = hidden.filter((r) =>
      endsIn(r, /\.sys-player-following \.sys-pill-x$/),
    );
    expect(followingX.map((r) => r.context).sort()).toEqual(
      ["", "@container sys-player (max-width: 22rem)", ""].sort(),
    );
    expect(
      followingX.some((r) =>
        r.selectors.some(
          (x) => /data-fit-at-least~="8"/.test(x) && !/~="7"/.test(x),
        ),
      ),
    ).toBe(true);
    expect(
      followingX.some((r) =>
        r.selectors.some((x) => x.startsWith("html[data-frame-short]")),
      ),
    ).toBe(true);
    const soloText = hidden.filter((r) =>
      endsIn(r, /\.sys-player-solo \.sys-player-pill-text$/),
    );
    expect(soloText.length).toBeGreaterThanOrEqual(2);
  });

  it("sizes the pill x hit area in fixed CSS px so large text cannot push it off the screen", () => {
    const after = cssRules(systemCss())
      .filter((r) => r.selectors.some((x) => x.endsWith(".sys-pill-x::after")))
      .filter((r) => r.body.includes("position: absolute"));
    expect(after.length).toBeGreaterThanOrEqual(3);
    for (const rule of after) {
      expect(rule.body).toContain("var(--touch-fixed)");
      expect(rule.body).not.toContain("--touch-min");
    }
  });

  it("makes room for the Solo pill at the last fit level: a fixed 44 px Hear chevron, a small clock and no gaps", () => {
    const rules = cssRules(systemCss()).filter((r) =>
      r.selectors.some((x) => x.includes('[data-fit-at-least~="10"]')),
    );
    const bodyOf = (target: RegExp) =>
      rules
        .filter((r) => r.selectors.some((x) => target.test(x)))
        .map((r) => r.body)
        .join(" ");
    expect(bodyOf(/\.sys-player-hear-more$/)).toContain(
      "min-inline-size: var(--touch-fixed)",
    );
    expect(bodyOf(/\.sys-player-now$/)).toContain(
      "font-size: var(--font-size-micro)",
    );
    expect(bodyOf(/> \.sys-player$/)).toContain("column-gap: 0");
  });

  it("removes A and B at level 9 and Comment and Retry at level 10, not a level earlier", () => {
    const rules = cssRules(systemCss());
    const hiding = (target: RegExp) =>
      rules.filter(
        (r) =>
          r.body.includes("display: none") &&
          r.selectors.some((x) => target.test(x)),
      );
    const ab = hiding(/data-fit-at-least~="9"\] \.sys-player-ab$/);
    expect(ab.length).toBe(1);
    expect(
      rules.some(
        (r) =>
          r.body.includes("display: none") &&
          r.selectors.some((x) =>
            /(data-fit-at-least~="[1-8]"|data-fit="[1-9]")\][^,]*\.sys-player-ab$/.test(
              x,
            ),
          ),
      ),
    ).toBe(false);
    const send = hiding(
      /^\.sys-player-host\[data-fit="10"\] \.sys-player-right > \.sys-player-(comment|retry)$/,
    );
    expect(send.flatMap((r) => r.selectors).length).toBe(2);
    expect(
      rules.some((r) =>
        r.selectors.some(
          (x) =>
            /data-fit(-at-least~)?="?[1-9]"?\]/.test(x) &&
            /sys-player-retry/.test(x) &&
            r.body.includes("display: none"),
        ),
      ),
    ).toBe(false);
  });

  it("keeps Clear solo exposed beside the Solo pill's glyph", () => {
    render(<Player {...base} solo={rosa} onClearSolo={vi.fn()} />);
    const clear = screen.getByRole("button", { name: "Clear solo" });
    expect(clear.closest(".sys-player-solo")).not.toBeNull();
    expect(clear).not.toHaveAttribute("hidden");
  });

  it("describes Play with the solo detail", () => {
    render(<Player {...base} solo={rosa} onClearSolo={vi.fn()} />);
    expect(
      screen.getByRole("button", { name: /^Play/ }),
    ).toHaveAccessibleDescription(new RegExp(SOLO_DETAIL.replace(".", "\\.")));
  });

  it("describes Play with both the unavailable status and the solo detail", () => {
    render(
      <Player
        {...base}
        solo={rosa}
        status="Import audio to play."
        playUnavailable
        onClearSolo={vi.fn()}
      />,
    );
    const play = screen.getByRole("button", { name: /^Play/ });
    expect(play).toHaveAccessibleDescription(/Import audio to play\./);
    expect(play).toHaveAccessibleDescription(/Solo Rosa\./);
  });

  it("shows the whole pill and Clear solo in the expanded form", async () => {
    const onClearSolo = vi.fn();
    render(
      <Player
        {...base}
        form="expanded"
        solo={SOLO_TWO}
        onClearSolo={onClearSolo}
      />,
    );
    expect(screen.getByText("Solo 2 tracks")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Clear solo" }));
    expect(onClearSolo).toHaveBeenCalledOnce();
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

describe("Player stories", () => {
  it("hear original held story", async () => {
    const { args, canvasElement } = await show(stories.HearOriginalHeld);
    const canvas = within(canvasElement);
    const original = canvas.getByRole("button", { name: "Original" });
    expect(original).toHaveAttribute("aria-pressed", "true");
    expect(canvas.getByRole("button", { name: "Edited" })).toHaveAttribute(
      "aria-pressed",
      "false",
    );
    await storyUser.click(canvas.getByRole("button", { name: "Edited" }));
    expect(args.onHearOriginal).toHaveBeenCalledWith(false);
  });

  it("hear menu story", async () => {
    const { args, canvasElement } = await show(stories.HearMenu);
    const canvas = within(canvasElement);
    await storyUser.pointer({
      keys: "[MouseRight]",
      target: canvas.getByRole("group", { name: "Audition" }),
    });
    const body = within(document.body);
    expect(
      await body.findByRole("menuitemradio", { name: "Full mix" }),
    ).toHaveAttribute("aria-checked", "true");
    await storyUser.click(
      body.getByRole("menuitemradio", { name: "Original" }),
    );
    expect(args.hearMenu?.onMode).toHaveBeenCalledWith("original");
  });

  it("mix updating story", async () => {
    const { canvasElement } = await show(stories.MixUpdating);
    expect(within(canvasElement).getByText("Updating mix")).toBeVisible();
  });

  it("no mix story", async () => {
    const { canvasElement } = await show(stories.NoMix);
    expect(within(canvasElement).getByText("No mix yet")).toBeVisible();
  });

  it("play unavailable story", async () => {
    const { canvasElement } = await show(stories.PlayUnavailable);
    const canvas = within(canvasElement);
    expect(
      canvas.getByRole("button", { name: "Play" }),
    ).toHaveAccessibleDescription("Import audio to play.");
  });

  it("audio error story", async () => {
    const { args, canvasElement } = await show(stories.AudioError);
    const canvas = within(canvasElement);
    expect(canvas.getByText("Audio error")).toBeInTheDocument();
    await storyUser.click(canvas.getByRole("button", { name: "Retry" }));
    expect(args.onRetry).toHaveBeenCalledOnce();
  });

  it("soloed story", async () => {
    const { args, canvasElement } = await show(stories.Soloed);
    const canvas = within(canvasElement);
    expect(canvas.getByText("Solo Rosa")).toBeInTheDocument();
    await storyUser.click(canvas.getByRole("button", { name: "Clear solo" }));
    expect(args.onClearSolo).toHaveBeenCalledOnce();
  });

  it("following story", async () => {
    const { canvasElement } = await show(stories.Following);
    expect(canvasElement.querySelector(".sys-play")).toHaveAttribute(
      "data-following",
    );
    expect(
      canvasElement.querySelector(".sys-player-follow-mark"),
    ).toBeVisible();
    expect(
      canvasElement.querySelector(".sys-player-following"),
    ).toHaveTextContent("Following Rosa");
  });

  it("following partial story", async () => {
    const { canvasElement } = await show(stories.FollowingPartial);
    expect(
      canvasElement.querySelector(".sys-player-following"),
    ).toHaveAttribute(
      "data-tip",
      "Following Rosa · in Pipeline (host-only) · auditioning FX",
    );
  });

  it("following guest listening in mix story", async () => {
    const { canvasElement } = await show(stories.FollowingGuestListeningInMix);
    expect(
      canvasElement.querySelector(".sys-player-following"),
    ).toHaveAttribute(
      "data-tip",
      "Following Rosa · Listening in Mix · auditioning FX",
    );
  });

  it("phone story", async () => {
    const { canvasElement } = await show(stories.Phone);
    const canvas = within(canvasElement);
    await storyUser.click(canvas.getByRole("button", { name: "Play" }));
    expect(canvas.getByRole("button", { name: "Pause" })).toBeVisible();
  });

  it("expanded story", async () => {
    const { args, canvasElement } = await show(stories.Expanded);
    const canvas = within(canvasElement);
    expect(canvas.getByRole("list", { name: "Chapters" })).toBeVisible();
    await storyUser.click(
      canvas.getByRole("button", { name: /The long way round/ }),
    );
    expect(args.onChapter).toHaveBeenCalledWith(1);
    await storyUser.click(
      canvas.getByRole("button", { name: "Collapse player" }),
    );
    expect(canvas.queryByRole("list", { name: "Chapters" })).toBeNull();
    const expand = canvas.getByRole("button", { name: /Expand player/ });
    expect(expand).toHaveFocus();
    await storyUser.click(expand);
    expect(canvas.getByRole("list", { name: "Chapters" })).toBeVisible();
    expect(
      canvas.getByRole("button", { name: "Collapse player" }),
    ).toHaveFocus();
  });

  it("time input open story", async () => {
    const { args, canvasElement } = await show(stories.TimeInputOpen);
    const canvas = within(canvasElement);
    await storyUser.click(canvas.getByRole("button", { name: /Go to time/ }));
    const field = canvas.getByRole("textbox", { name: "Go to time" });
    expect(field).toHaveFocus();
    await storyUser.keyboard("12m4s{Enter}");
    expect(args.onSeekTo).toHaveBeenCalledWith(724);
  });

  it("expanded guest story", async () => {
    const { canvasElement } = await show(stories.ExpandedGuest);
    const canvas = within(canvasElement);
    expect(canvas.queryByRole("button", { name: "Original" })).toBeNull();
    expect(canvas.getByRole("button", { name: "Comment" })).toBeVisible();
  });

  it("expanded speed story", async () => {
    const { canvasElement } = await show(stories.ExpandedSpeed);
    const canvas = within(canvasElement);
    const button = canvas.getByRole("button", { name: "Playback speed, 1.5×" });
    expect(button).toBeVisible();
    expect(button).toHaveAttribute("data-tip", "Playback speed 1.5×. Next: 2×");
    await storyUser.click(button);
    expect(
      canvas.getByRole("button", { name: "Playback speed, 2×" }),
    ).toBeVisible();
    await storyUser.click(
      canvas.getByRole("button", { name: /^Playback speed/ }),
    );
    expect(
      canvas.getByRole("button", { name: "Playback speed, 1×" }),
    ).toBeVisible();
  });

  it("bar speed story", async () => {
    const { args, canvasElement } = await show(stories.BarSpeed);
    const canvas = within(canvasElement);
    await storyUser.click(
      canvas.getByRole("button", { name: "Playback speed, 1.5×" }),
    );
    expect(args.speed?.onCycle).toHaveBeenCalledOnce();
  });

  it("speed scan story", async () => {
    const { canvasElement } = await show(stories.SpeedScan);
    expect(
      within(canvasElement).getByRole("button", { name: "Playback speed, 4×" }),
    ).toHaveAttribute("data-scan");
  });

  it("speed following story", async () => {
    const { canvasElement } = await show(stories.SpeedFollowing);
    const canvas = within(canvasElement);
    const button = canvas.getByRole("button", { name: "Playback speed, 1×" });
    expect(button).toHaveAttribute("aria-disabled", "true");
    expect(button).toHaveAccessibleDescription(
      "Following Rosa. Speed follows them.",
    );
    expect(
      canvas.getByText("Following Rosa. Speed follows them."),
    ).toBeVisible();
  });

  it("speed live episode story", async () => {
    const { canvasElement } = await show(stories.SpeedLiveEpisode);
    const canvas = within(canvasElement);
    expect(
      canvas.getByRole("button", { name: "Playback speed, 1×" }),
    ).toHaveAttribute("aria-disabled", "true");
    expect(
      canvas.getByText("Playback speed isn't available in this browser."),
    ).toBeVisible();
  });

  it("expanded speed large text story", async () => {
    const { canvasElement } = await show(stories.ExpandedSpeedLargeText);
    expect(
      within(canvasElement).getByRole("button", {
        name: "Playback speed, 1.25×",
      }),
    ).toBeVisible();
  });

  it("expanded audio error story", async () => {
    const { args, canvasElement } = await show(stories.ExpandedAudioError);
    const canvas = within(canvasElement);
    expect(canvas.getByText("Audio error")).toBeInTheDocument();
    await storyUser.click(canvas.getByRole("button", { name: "Retry" }));
    expect(args.onRetry).toHaveBeenCalledOnce();
  });

  it("dock story", async () => {
    const { args, canvasElement } = await show(stories.Dock);
    const canvas = within(canvasElement);
    expect(
      canvas.getByRole("slider", { name: "Episode overview" }),
    ).toBeVisible();
    for (const name of [
      "Chapters",
      "Back 15 seconds",
      "Play",
      "Forward 15 seconds",
      "Playback speed, 1.5×",
      "Comment at 1:26",
    ])
      expect(canvas.getByRole("button", { name })).toBeVisible();
    expect(canvas.queryByRole("button", { name: "Original" })).toBeNull();
    await storyUser.click(canvas.getByRole("button", { name: "Chapters" }));
    expect(args.onChapters).toHaveBeenCalledOnce();
    await storyUser.click(
      canvas.getByRole("button", { name: "Comment at 1:26" }),
    );
    expect(args.onComment).toHaveBeenCalledOnce();
  });

  it("dock viewer story", async () => {
    const { args, canvasElement } = await show(stories.DockViewer);
    const canvas = within(canvasElement);
    expect(canvas.queryByRole("button", { name: /^Comment/ })).toBeNull();
    await storyUser.click(
      canvas.getByRole("button", { name: "Playback speed, 1.25×" }),
    );
    expect(args.speed?.onCycle).toHaveBeenCalledOnce();
  });

  it("dock following story", async () => {
    const { canvasElement } = await show(stories.DockFollowing);
    const canvas = within(canvasElement);
    expect(
      canvas.getByRole("button", { name: "Playback speed, 1×" }),
    ).toHaveAttribute("aria-disabled", "true");
  });

  it("dock folded story", async () => {
    const { canvasElement } = await show(stories.DockFolded);
    const canvas = within(canvasElement);
    expect(
      canvas.getByRole("slider", { name: "Episode overview" }),
    ).toBeVisible();
    expect(
      canvas.getByRole("button", { name: "Comment at 1:26" }),
    ).toBeVisible();
  });
});
