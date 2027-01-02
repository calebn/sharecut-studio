import { readFileSync } from "node:fs";
import { join } from "node:path";
import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import preview from "../../.storybook/preview";
import { expectNoA11yViolations } from "../test/a11y";
import { first } from "../test/at";
import { SRC_ROOT } from "../test/sourceFiles";
import { getByTip, queryByTip } from "../test/tipQueries";
import { ListenerAvatar, ListenerRow, RoomTile } from "./RoomTile";
import * as stories from "./RoomTile.stories";
import {
  clampLevel,
  clipCount,
  type RoomTileProps,
  roomTileLabel,
  savingFraction,
} from "./roomTileModel";

const MAYA = { name: "Maya Okafor", colorIndex: 0 };
const live = (rest: Partial<Extract<RoomTileProps, { presence: "live" }>>) =>
  ({ presence: "live", person: MAYA, ...rest }) as RoomTileProps;

describe("RoomTile states in words", () => {
  it.each([
    [{ presence: "joining", person: MAYA } as const, "Joining…"],
    [{ presence: "left", person: MAYA } as const, "Left"],
    [{ presence: "declined", person: MAYA } as const, "Declined"],
    [
      { presence: "cantRecord", person: MAYA } as const,
      "Can't record on this device",
    ],
    [live({ connection: "lost" }), "Reconnecting…"],
    [live({ saving: "saved" }), "Saved"],
    [live({ saving: "needs-finish" }), "Finish saving"],
    [live({ saving: "failed" }), "Couldn't save"],
    [live({ saving: { done: 2, total: 5 } }), "Saving 40%"],
  ])("prints the status for %j", (props, text) => {
    render(<RoomTile {...props} />);
    expect(screen.getByText(text)).toBeInTheDocument();
    expect(screen.getByRole("group")).toHaveAccessibleName(
      expect.stringContaining(text),
    );
  });

  it("names every live flag in the accessible name", () => {
    const label = roomTileLabel(
      live({ muted: true, connection: "weak", clipped: 3, alert: true }),
    );
    expect(label).toBe(
      "Maya Okafor, muted, Weak signal, clipped 3 times, needs attention",
    );
    expect(roomTileLabel(live({ speaking: true }))).toContain("speaking");
    expect(roomTileLabel(live({ clipped: 1 }))).toContain("clipped 1 time");
  });

  it("names a guest who is not wearing headphones, and draws the glyph", () => {
    const props = live({ notWearingHeadphones: true });
    expect(roomTileLabel(props)).toBe("Maya Okafor, not wearing headphones");
    expect(
      roomTileLabel(live({ muted: true, notWearingHeadphones: true })),
    ).toBe("Maya Okafor, muted, not wearing headphones");
    render(<RoomTile {...props} />);
    expect(
      getByTip(screen.getByRole("group"), "Not wearing headphones"),
    ).toBeInTheDocument();
    expect(roomTileLabel(live({}))).toBe("Maya Okafor");
  });

  it("names a guest whose link is out of date, and draws the glyph (#6557)", () => {
    const props = live({ staleLink: true });
    expect(roomTileLabel(props)).toBe(
      "Maya Okafor, can't hear the room, their link is out of date",
    );
    render(<RoomTile {...props} />);
    expect(
      getByTip(
        screen.getByRole("group"),
        "Can't hear the room: their link is out of date. Copy it from Invite and send it again.",
      ),
    ).toBeInTheDocument();
  });

  it("names a person whose page can't hear the room, says why, and draws the glyph (#6557)", () => {
    const browser = live({ cantHear: "unsupported" });
    expect(roomTileLabel(browser)).toBe(
      "Maya Okafor, can't hear the room, their browser can't encrypt live audio",
    );
    const { rerender } = render(<RoomTile {...browser} />);
    expect(
      getByTip(
        screen.getByRole("group"),
        "Can't hear the room: their browser can't encrypt live audio. Ask them to update it or switch to a current Chrome, Edge, Firefox or Safari.",
      ),
    ).toBeInTheDocument();
    const link = live({ cantHear: "no-link-keys" });
    expect(roomTileLabel(link)).toBe(
      "Maya Okafor, can't hear the room, their link is incomplete",
    );
    rerender(<RoomTile {...link} />);
    expect(
      getByTip(
        screen.getByRole("group"),
        "Can't hear the room: their link is incomplete. Copy it from Invite and send it again.",
      ),
    ).toBeInTheDocument();
    const refused = live({ cantHear: "encrypt-failed" });
    expect(roomTileLabel(refused)).toBe(
      "Maya Okafor, live audio or video stopped, their browser couldn't encrypt it",
    );
    rerender(<RoomTile {...refused} />);
    expect(
      getByTip(
        screen.getByRole("group"),
        "Live audio or video stopped: their browser couldn't encrypt it. Ask them to update it or switch to a current Chrome, Edge, Firefox or Safari.",
      ),
    ).toBeInTheDocument();
  });

  it("names the host after the name, live or away", () => {
    expect(roomTileLabel(live({ host: true }))).toBe("Maya Okafor, host");
    expect(
      roomTileLabel(live({ host: true, muted: true, speaking: false })),
    ).toBe("Maya Okafor, host, muted");
    expect(roomTileLabel({ presence: "left", person: MAYA, host: true })).toBe(
      "Maya Okafor, host, Left",
    );
    expect(roomTileLabel(live({ host: false }))).toBe("Maya Okafor");
  });

  it("badges the host with a hidden Record glyph and no one else", () => {
    const { container, rerender } = render(
      <RoomTile {...live({ host: true })} />,
    );
    const badge = container.querySelector(".sys-room-host");
    expect(badge).not.toBeNull();
    expect(badge).toHaveAttribute("aria-hidden", "true");
    expect(badge?.querySelector("svg")).not.toBeNull();
    expect(screen.getByRole("group")).toHaveAccessibleName("Maya Okafor, host");
    rerender(<RoomTile presence="declined" person={MAYA} host />);
    expect(container.querySelector(".sys-room-host")).not.toBeNull();
    rerender(<RoomTile {...live({})} />);
    expect(container.querySelector(".sys-room-host")).toBeNull();
  });

  it("rings the face in the person colour and dims the ring when away", () => {
    const css = readFileSync(
      join(SRC_ROOT, "styles/partials/system-record-tile.css"),
      "utf8",
    );
    const face = css.match(/\.sys-room-face\s*\{[^}]*\}/)?.[0] ?? "";
    expect(face).toMatch(/var\(--sys-room-ring, var\(--sys-person-color\)\)/);
    expect(face).not.toContain("--color-accent-muted");
    expect(css).toMatch(
      /\.sys-room-tile\[data-presence\]:not\(\[data-presence="live"\]\)\s*\.sys-room-face\s*\{[^}]*--sys-room-ring:\s*var\(--sys-room-dim\)/,
    );
    expect(css).toMatch(
      /\.sys-room-main:has\(> \.sys-room-status\)\s*\{\s*gap:\s*calc\(var\(--sys-ring-base\) \+ var\(--sys-ring-grow\)\);/,
    );
  });

  it("never announces speaking the tile does not show", () => {
    for (const rest of [
      { muted: true },
      { connection: "lost" as const },
      { saving: "saved" as const },
      { listener: true },
    ]) {
      expect(roomTileLabel(live({ speaking: true, ...rest }))).not.toContain(
        "speaking",
      );
    }
  });

  it("keeps a failed save in words over a lost connection", () => {
    render(<RoomTile {...live({ connection: "lost", saving: "failed" })} />);
    expect(screen.getByText("Couldn't save")).toBeInTheDocument();
    expect(screen.queryByText("Reconnecting…")).toBeNull();
    expect(screen.getByRole("group")).toHaveAccessibleName(
      "Maya Okafor, Reconnecting…, Couldn't save",
    );
    expect(
      roomTileLabel(
        live({ connection: "lost", saving: { done: 1, total: 2 } }),
      ),
    ).toBe("Maya Okafor, Reconnecting…, Saving 50%");
  });

  it("shows Declined with the mic-off glyph", () => {
    const { container } = render(
      <RoomTile presence="declined" person={MAYA} />,
    );
    expect(screen.getByText("Declined")).toBeInTheDocument();
    expect(container.querySelector(".sys-room-glyphs svg")).not.toBeNull();
  });

  it("shows a device that can't record with the mic-off glyph and keeps the tile", () => {
    const { container } = render(
      <RoomTile presence="cantRecord" person={MAYA} />,
    );
    expect(screen.getByText("Can't record on this device")).toBeInTheDocument();
    expect(container.querySelector(".sys-room-glyphs svg")).not.toBeNull();
    expect(
      container.querySelector('[data-presence="cantRecord"]'),
    ).not.toBeNull();
  });

  it("shows the signal beside the ear glyph only when a listener is weak or lost", () => {
    const { rerender } = render(<RoomTile {...live({ listener: true })} />);
    expect(getByTip(document.body, "Listening")).toBeInTheDocument();
    expect(queryByTip(document.body, "Good connection")).toBeNull();
    rerender(<RoomTile {...live({ listener: true, connection: "weak" })} />);
    expect(getByTip(document.body, "Listening")).toBeInTheDocument();
    expect(getByTip(document.body, "Weak signal")).toBeInTheDocument();
    rerender(<RoomTile {...live({ listener: true, connection: "lost" })} />);
    expect(getByTip(document.body, "Connection lost")).toBeInTheDocument();
  });

  it("normalises the clip count for badge and label", () => {
    expect(clipCount(2.9)).toBe(2);
    expect(clipCount(-3)).toBe(0);
    expect(clipCount(Number.NaN)).toBe(0);
    expect(clipCount(undefined)).toBe(0);
    const { container } = render(<RoomTile {...live({ clipped: 2.9 })} />);
    expect(container.querySelector(".sys-room-clip")).toHaveTextContent(
      "Clipped 2",
    );
    expect(roomTileLabel(live({ clipped: 2.9 }))).toContain("clipped 2 times");
    expect(roomTileLabel(live({ clipped: Number.NaN }))).toBe("Maya Okafor");
  });

  it("labels the glyphs and adds no live region", () => {
    const { container } = render(
      <RoomTile {...live({ muted: true, connection: "weak" })} />,
    );
    const group = screen.getByRole("group");
    expect(getByTip(group, "Muted")).toBeInTheDocument();
    expect(getByTip(group, "Weak signal")).toBeInTheDocument();
    expect(container.querySelector("[aria-live]")).toBeNull();
  });

  it("shows the clip count as a badge", () => {
    render(<RoomTile {...live({ clipped: 3 })} />);
    expect(screen.getByText("3")).toBeInTheDocument();
    expect(screen.getByText("Clipped")).toBeInTheDocument();
  });

  it("names the clips as times in the tile's accessible name", () => {
    render(<RoomTile {...live({ clipped: 3 })} />);
    expect(
      screen.getByRole("group", { name: /clipped 3 times/ }),
    ).toBeInTheDocument();
  });

  it("is an Invite button only as a placeholder", async () => {
    const onInvite = vi.fn();
    render(<RoomTile presence="placeholder" onInvite={onInvite} />);
    await userEvent.click(screen.getByRole("button", { name: "Invite" }));
    expect(onInvite).toHaveBeenCalledOnce();
  });
});

describe("your own tile", () => {
  it("reads (you) and leads to Devices through one button", async () => {
    const onPress = vi.fn();
    render(<RoomTile {...live({ you: true, onPress })} />);
    const tile = screen.getByRole("group", { name: /^Maya Okafor, you/ });
    expect(within(tile).getByText("(you)")).toBeInTheDocument();
    expect(within(tile).getByText("Devices")).toBeInTheDocument();
    const buttons = within(tile).getAllByRole("button");
    expect(buttons.map((b) => b.getAttribute("aria-label"))).toEqual([
      "Devices",
    ]);
    await userEvent.click(first(buttons));
    expect(onPress).toHaveBeenCalledOnce();
  });

  it("hides the (you) and the Devices cue from assistive tech, the group name and button say them", () => {
    render(<RoomTile {...live({ you: true, onPress: vi.fn() })} />);
    expect(screen.getByText("(you)")).toHaveAttribute("aria-hidden", "true");
    expect(screen.getByText("Devices")).toHaveAttribute("aria-hidden", "true");
  });

  it("without a handler says (you) and shows no Devices cue", () => {
    render(<RoomTile {...live({ you: true })} />);
    expect(screen.getByText("(you)")).toBeInTheDocument();
    expect(screen.queryByText("Devices")).toBeNull();
  });

  it("another person's tile has neither", () => {
    render(<RoomTile {...live({ onPress: vi.fn() })} />);
    expect(screen.queryByText("(you)")).toBeNull();
    expect(screen.queryByText("Devices")).toBeNull();
  });

  it("is axe clean", async () => {
    const { container } = render(
      <RoomTile {...live({ you: true, onPress: vi.fn() })} />,
    );
    await expectNoA11yViolations(container);
  });
});

describe("level ring", () => {
  it("clamps to 0..1", () => {
    expect(clampLevel(-0.4)).toBe(0);
    expect(clampLevel(3)).toBe(1);
    expect(clampLevel(0.25)).toBe(0.25);
    expect(clampLevel(undefined)).toBe(0);
    expect(clampLevel(Number.NaN)).toBe(0);
  });

  it("sets the level as a custom property and stops it when muted", () => {
    const { container, rerender } = render(
      <RoomTile {...live({ level: 4 })} />,
    );
    const face = () =>
      container.querySelector<HTMLElement>(".sys-room-face") as HTMLElement;
    expect(face().style.getPropertyValue("--sys-room-level")).toBe("1");
    rerender(<RoomTile {...live({ level: 0.6, muted: true })} />);
    expect(face().style.getPropertyValue("--sys-room-level")).toBe("0");
  });

  it("marks speaking on the tile and adds a meter bar only to the self tile", () => {
    const { container, rerender } = render(
      <RoomTile {...live({ speaking: true })} />,
    );
    expect(container.querySelector("[data-speaking]")).not.toBeNull();
    expect(container.querySelector(".sys-room-meter")).toBeNull();
    rerender(<RoomTile {...live({ isMe: true, level: 0.5 })} />);
    expect(container.querySelector(".sys-room-meter")).not.toBeNull();
  });
});

describe("saving ring", () => {
  it("fills by saved share and tolerates an empty total", () => {
    expect(savingFraction(1, 4)).toBe(0.25);
    expect(savingFraction(9, 4)).toBe(1);
    expect(savingFraction(1, 0)).toBe(0);
  });

  it("shows neutral saving text and no numeric ring before the denominator is known", () => {
    const { container } = render(<RoomTile {...live({ saving: "saving" })} />);
    expect(screen.getByText("Saving", { exact: true })).toBeInTheDocument();
    expect(screen.getByRole("group")).toHaveAccessibleName(
      "Maya Okafor, Saving",
    );
    expect(container.querySelector(".sys-room-saving")).toBeNull();
  });

  it("draws no fill arc at zero, so there is no dot", () => {
    const { container } = render(
      <RoomTile {...live({ saving: { done: 0, total: 4 } })} />,
    );
    expect(container.querySelector(".sys-room-saving-fill")).toBeNull();
    expect(container.querySelector(".sys-room-saving-track")).not.toBeNull();
  });

  it("draws the fill, a check when saved and an exclamation when failed", () => {
    const { container, rerender } = render(
      <RoomTile {...live({ saving: { done: 1, total: 4 } })} />,
    );
    expect(
      container
        .querySelector(".sys-room-saving-fill")
        ?.getAttribute("stroke-dasharray"),
    ).toBe("0.25 1");
    rerender(<RoomTile {...live({ saving: "saved" })} />);
    expect(
      container.querySelector(".sys-room-saving-mark--success"),
    ).not.toBeNull();
    rerender(<RoomTile {...live({ saving: "failed" })} />);
    expect(
      container.querySelector(".sys-room-saving-mark--warning"),
    ).toHaveTextContent("!");
    rerender(<RoomTile {...live({ saving: "not-recorded" })} />);
    expect(container.querySelector(".sys-room-saving--danger")).not.toBeNull();
    expect(
      container.querySelector(".sys-room-saving-mark--danger"),
    ).toHaveTextContent("!");
  });
});

describe("listener row", () => {
  it("is 28 px avatars with an ear glyph and the name in text", () => {
    const { container } = render(
      <ListenerRow>
        <ListenerAvatar person={MAYA} label="You" />
        <ListenerAvatar person={{ name: "Jon", colorIndex: 2 }} />
      </ListenerRow>,
    );
    expect(screen.getByRole("list", { name: "Listening" })).toBeInTheDocument();
    expect(screen.getByText("You, listening")).toBeInTheDocument();
    expect(screen.getByText("Jon, listening")).toBeInTheDocument();
    expect(container.querySelectorAll(".sys-person-avatar--28")).toHaveLength(
      2,
    );
    expect(container.querySelectorAll(".sys-room-listener-glyph")).toHaveLength(
      2,
    );
  });
});

describe("RoomTile countdown numeral", () => {
  it("draws the numeral hidden from assistive tech and leaves the tile's name alone", () => {
    const { container } = render(<RoomTile {...live({ numeral: 3 })} />);
    const numeral = container.querySelector(".sys-room-numeral");
    expect(numeral?.textContent).toBe("3");
    expect(numeral).toHaveAttribute("aria-hidden", "true");
    // over the avatar disc only, so the name and meter keep their contrast
    expect(numeral?.parentElement).toHaveClass("sys-room-face");
    expect(
      screen.getByRole("group", { name: roomTileLabel(live({})) }),
    ).toBeInTheDocument();
  });

  it("draws it on a person who has not joined too, and nothing without a numeral", () => {
    const away = render(
      <RoomTile presence="joining" person={MAYA} numeral={1} />,
    );
    expect(away.container.querySelector(".sys-room-numeral")?.textContent).toBe(
      "1",
    );
    const plain = render(<RoomTile {...live({})} />);
    expect(plain.container.querySelector(".sys-room-numeral")).toBeNull();
  });
});

setProjectAnnotations(preview);

afterEach(() => {
  for (const canvas of document.querySelectorAll("[data-story-canvas]"))
    canvas.remove();
});

async function show(story: {
  run: (options: { canvasElement: HTMLElement }) => Promise<void>;
}) {
  const canvasElement = document.body.appendChild(
    document.createElement("div"),
  );
  canvasElement.dataset.storyCanvas = "";
  await story.run({ canvasElement });
  return canvasElement;
}

const tileStories = composeStories(stories);

describe("RoomTile stories", () => {
  it("names a live person and their good connection", async () => {
    await show(tileStories.Live);
    expect(screen.getByText("Maya Okafor")).toBeVisible();
    expect(getByTip(document.body, "Good connection")).toBeInTheDocument();
  });

  it("names a speaking host", async () => {
    await show(tileStories.HostSpeaking);
    expect(
      screen.getByRole("group", { name: "Maya Okafor, host, speaking" }),
    ).toBeVisible();
  });
});
