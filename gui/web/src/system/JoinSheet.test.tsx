import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useLayoutEffect, useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { expectNoA11yViolations } from "../test/a11y";
import { at } from "../test/at";
import { expectTip } from "../test/expectTip";
import { notesNaming } from "../test/readableText";
import { BUSY_REASON } from "../ui/disabledReason";
import { JoinSheet, type JoinSheetProps } from "./JoinSheet";

const MAYA = { name: "Maya Okafor", colorIndex: 0 };
const ROSA = { name: "Rosa Diaz", colorIndex: 4 };
const HERE: JoinSheetProps["here"] = [
  { person: MAYA, role: "host" },
  { person: ROSA, role: "producer" },
];

function Harness(props: Partial<JoinSheetProps>) {
  const [name, setName] = useState(props.name ?? "");
  return (
    <JoinSheet
      seat="guest"
      here={HERE}
      host="Maya Okafor"
      onJoin={vi.fn()}
      onDecline={vi.fn()}
      {...props}
      lookingIn={props.lookingIn ?? 0}
      name={name}
      onNameChange={setName}
    />
  );
}

const READY = {
  name: "Jon",
  mic: { status: "ready", input: "MacBook Mic", level: 0.3 },
  headphones: "on",
} as const;

const touchScreen = () =>
  vi.stubGlobal("matchMedia", (query: string) => ({
    matches: query === "(any-pointer: coarse)",
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  }));

afterEach(() => vi.unstubAllGlobals());

const primary = (name: string) => screen.getByRole("button", { name });

describe("JoinSheet guest", () => {
  it("titles the sheet by who is here and lists the rows", () => {
    render(<Harness />);
    expect(
      screen.getByRole("dialog", { name: "Maya and Rosa are here" }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("textbox", { name: "Your name" }),
    ).toBeInTheDocument();
    expect(screen.getByText("Microphone")).toBeInTheDocument();
    expect(screen.getByText("Headphones")).toBeInTheDocument();
  });

  it("disables Join and record with the first unmet reason inline", () => {
    render(<Harness mic={{ status: "idle" }} name="Jon" />);
    const join = primary("Join and record");
    expect(join).toBeGated();
    expect(join).toHaveAccessibleDescription("Allow your microphone first");
    expect(screen.getByText("Allow your microphone first")).toBeVisible();
  });

  it("checks the name row off as you type and moves the reason on", async () => {
    render(<Harness />);
    expect(screen.getByText("Add your name first")).toBeInTheDocument();
    await userEvent.type(
      screen.getByRole("textbox", { name: "Your name" }),
      "Jon",
    );
    expect(screen.getByText("Allow your microphone first")).toBeInTheDocument();
  });

  it("enables and fires Join and record when every row is done", async () => {
    const onJoin = vi.fn();
    render(<Harness {...READY} onJoin={onJoin} />);
    await userEvent.click(primary("Join and record"));
    expect(onJoin).toHaveBeenCalledOnce();
  });

  it("joins on Enter in a ready name field", async () => {
    const onJoin = vi.fn();
    render(<Harness {...READY} onJoin={onJoin} />);
    await userEvent.type(
      screen.getByRole("textbox", { name: "Your name" }),
      "{Enter}",
    );
    expect(onJoin).toHaveBeenCalledOnce();
  });

  it("moves Enter on the name to the mic row when it is not done", async () => {
    const onJoin = vi.fn();
    render(<Harness name="Jon" mic={{ status: "idle" }} onJoin={onJoin} />);
    await userEvent.type(
      screen.getByRole("textbox", { name: "Your name" }),
      "{Enter}",
    );
    expect(onJoin).not.toHaveBeenCalled();
    expect(
      screen.getByRole("button", { name: "Allow microphone" }),
    ).toHaveFocus();
  });

  it("moves Enter on the name to the mic row itself while the browser is prompting", async () => {
    const onJoin = vi.fn();
    render(
      <Harness name="Jon" mic={{ status: "prompting" }} onJoin={onJoin} />,
    );
    await userEvent.type(
      screen.getByRole("textbox", { name: "Your name" }),
      "{Enter}",
    );
    expect(onJoin).not.toHaveBeenCalled();
    expect(document.querySelector('[data-step="mic"]')).toHaveFocus();
  });

  it.each([
    ["idle", "Allow microphone", "allow"],
    ["denied", "How to allow the microphone", "how-to"],
    ["lost", "Retry microphone", "retry"],
  ] as const)(
    "the %s mic row offers one action",
    async (status, name, kind) => {
      const onMicAction = vi.fn();
      render(<Harness {...READY} mic={{ status }} onMicAction={onMicAction} />);
      await userEvent.click(screen.getByRole("button", { name }));
      expect(onMicAction).toHaveBeenCalledWith(kind);
    },
  );

  it("puts the mic action under its label", () => {
    render(<Harness {...READY} mic={{ status: "idle" }} />);
    const allow = screen.getByRole("button", { name: "Allow microphone" });
    expect(allow.closest('[data-step="mic"] .sys-join-control')).not.toBeNull();
  });

  it("toggles the headphones row", async () => {
    const onHeadphonesChange = vi.fn();
    render(
      <Harness
        {...READY}
        headphones="off"
        onHeadphonesChange={onHeadphonesChange}
      />,
    );
    const toggle = screen.getByRole("button", {
      name: "I'm wearing headphones",
    });
    expect(toggle).toHaveAttribute("aria-pressed", "false");
    await userEvent.click(toggle);
    expect(onHeadphonesChange).toHaveBeenCalledWith("on");
  });

  it("says too loud and low space in the mic row's status region", () => {
    render(
      <Harness
        {...READY}
        lowStorage
        mic={{ status: "ready", input: "Mic", level: 1, clipped: true }}
      />,
    );
    const rows = document.querySelector('[data-step="mic"]') as HTMLElement;
    const region = rows.querySelector(".sys-join-notes");
    expect(region).toHaveTextContent("Too loud. Move back a little.");
    expect(region).toHaveTextContent("Low space on this device.");
    expect(rows.querySelector(".sys-join-clip")).toHaveAttribute("data-lit");
  });

  it("keeps the clip tick dark without a clip", () => {
    render(<Harness {...READY} />);
    expect(document.querySelector(".sys-join-clip")).not.toHaveAttribute(
      "data-lit",
    );
  });

  it("shows the consent line and a Details disclosure with the listeners", async () => {
    render(<Harness {...READY} />);
    expect(
      screen.getByText(/You'll be recorded in full quality on this device/),
    ).toBeInTheDocument();
    const details = screen.getByRole("button", { name: "Details" });
    expect(details).toHaveAttribute("aria-expanded", "false");
    await userEvent.click(details);
    expect(details).toHaveAttribute("aria-expanded", "true");
    expect(
      screen.getByText(/Your audio is saved on this device first/),
    ).toBeInTheDocument();
    expect(
      screen.getByText("Rosa is listening and won't be recorded"),
    ).toBeInTheDocument();
  });

  it("says in Details that live media goes through the media server, only in such a room (#6557)", async () => {
    const { rerender } = render(<Harness {...READY} mediaServer />);
    await userEvent.click(screen.getByRole("button", { name: "Details" }));
    expect(
      screen.getByText(
        /the room's live audio goes through Cloudflare, the media server .* room uses\. It's encrypted end to end, so Cloudflare can't hear it\. Your full-quality recording never goes through the media server\./,
      ),
    ).toBeInTheDocument();
    rerender(<Harness {...READY} />);
    expect(screen.queryByText(/through Cloudflare/)).toBeNull();
  });

  it("says before Join when this page won't hear the encrypted room, and still joins to record (#6557)", async () => {
    const onJoin = vi.fn();
    const { container, rerender } = render(
      <Harness {...READY} liveLock="unsupported" onJoin={onJoin} />,
    );
    const line = screen.getByText(
      "You won't hear the room in this browser. You can still record. To hear it, update this browser or switch to a current Chrome, Edge, Firefox or Safari.",
    );
    // In the footer, before the primary, outside Details.
    const join = primary("Join and record");
    expect(
      line.compareDocumentPosition(join) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
    expect(join).toBeEnabled();
    await userEvent.click(join);
    expect(onJoin).toHaveBeenCalledTimes(1);
    await expectNoA11yViolations(container);
    rerender(<Harness {...READY} liveLock="no-link-keys" onJoin={onJoin} />);
    expect(
      screen.getByText(
        "This link is incomplete, so you won't hear the room. You can still record. Ask the host for the link again.",
      ),
    ).toBeInTheDocument();
    rerender(<Harness {...READY} onJoin={onJoin} />);
    expect(screen.queryByText(/won't hear the room/)).toBeNull();
  });

  it("shows video-aware consent copy and Details when videoCapable is true and passes axe", async () => {
    const { container } = render(<Harness {...READY} videoCapable />);
    expect(
      screen.getByText(
        /Your audio and camera \(when on\) are recorded in full quality on this device/,
      ),
    ).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Details" }));
    expect(
      screen.getByText(
        /Your audio and camera video \(when your camera is on\) are saved on this device first/,
      ),
    ).toBeInTheDocument();
    expect(
      screen.getByText("Rosa is listening and won't be recorded"),
    ).toBeInTheDocument();
    await expectNoA11yViolations(container);
  });

  it.each([
    [
      0,
      "Rosa is listening and won't be recorded",
      "Someone with the producer link is looking in",
    ],
    [
      1,
      "Rosa is listening and won't be recorded. Someone with the producer link is looking in. They can see the room but can't hear it.",
      null,
    ],
    [
      2,
      "Rosa is listening and won't be recorded. 2 people with the producer link are looking in. They can see the room but can't hear it.",
      null,
    ],
  ])("words Details for %i looking in", async (lookingIn, text, absent) => {
    render(<Harness {...READY} lookingIn={lookingIn} />);
    await userEvent.click(screen.getByRole("button", { name: "Details" }));
    expect(screen.getByText(text)).toBeInTheDocument();
    if (absent) expect(screen.queryByText(new RegExp(absent))).toBeNull();
  });

  it("holds the primary in place with a busy state while joining", async () => {
    const onJoin = vi.fn();
    render(<Harness {...READY} joining onJoin={onJoin} />);
    const join = primary("Joining…");
    expect(join).toHaveAttribute("aria-disabled", "true");
    expect(join).toHaveAttribute("aria-busy", "true");
    await userEvent.click(join);
    expect(onJoin).not.toHaveBeenCalled();
  });

  it("names the row focus lands on for a touch screen", async () => {
    touchScreen();
    render(<Harness />);
    await waitFor(() =>
      expect(screen.getByRole("group", { name: "Your name" })).toHaveFocus(),
    );
  });

  it("ends each sentence of the microphone status line with one period", () => {
    const status = (mic: JoinSheetProps["mic"]) => {
      const { unmount } = render(<Harness name="Jon" mic={mic} />);
      const text = document.querySelector<HTMLElement>(
        '[data-step="mic"] p.sr-only[role="status"]',
      )?.textContent;
      unmount();
      return text;
    };
    expect(status({ status: "denied" })).toBe("Microphone blocked.");
    expect(status({ status: "lost", detail: "Microphone disconnected." })).toBe(
      "Your microphone isn't available. Microphone disconnected.",
    );
    expect(status({ status: "lost", detail: "Unplugged" })).toBe(
      "Your microphone isn't available. Unplugged.",
    );
  });

  it("keeps the consent sentence and Details in the pinned footer beside Join and record", () => {
    render(<Harness {...READY} />);
    const footer = document.querySelector(".command-palette-footer");
    expect(footer).toHaveTextContent("You'll be recorded in full quality");
    expect(
      within(footer as HTMLElement).getByRole("button", { name: "Details" }),
    ).toBeInTheDocument();
    expect(
      within(footer as HTMLElement).getByRole("button", {
        name: "Join and record",
      }),
    ).toBeInTheDocument();
  });

  it("holds Allow microphone busy while the browser asks", async () => {
    const onMicAction = vi.fn();
    render(
      <Harness
        name="Jon"
        mic={{ status: "prompting" }}
        onMicAction={onMicAction}
      />,
    );
    const allow = primary("Allow microphone");
    expect(allow).toHaveAttribute("aria-busy", "true");
    expect(allow).toHaveAttribute("aria-disabled", "true");
    expect(allow).not.toBeDisabled();
    expectTip(allow, BUSY_REASON);
    await userEvent.click(allow);
    expect(onMicAction).not.toHaveBeenCalled();
  });

  it("offers Retry after 10 seconds of silence and announces the note once", async () => {
    const onMicAction = vi.fn();
    const { rerender } = render(
      <Harness name="Jon" mic={{ status: "idle" }} onMicAction={onMicAction} />,
    );
    await waitFor(() => expect(primary("Allow microphone")).toHaveFocus());
    rerender(
      <Harness
        name="Jon"
        mic={{ status: "prompting" }}
        onMicAction={onMicAction}
      />,
    );
    rerender(
      <Harness
        name="Jon"
        mic={{ status: "prompting", slow: true }}
        onMicAction={onMicAction}
      />,
    );
    const retry = primary("Retry microphone");
    expect(retry).not.toHaveAttribute("aria-disabled");
    expect(retry).toHaveFocus();
    const mic = document.querySelector('[data-step="mic"]') as HTMLElement;
    const lines = within(mic)
      .getAllByRole("status")
      .map((node) => node.textContent)
      .filter(Boolean);
    expect(lines.filter((line) => line?.includes("Still waiting"))).toEqual([
      "Still waiting. Check your browser's permission prompt.",
    ]);
    await userEvent.click(retry);
    expect(onMicAction).toHaveBeenCalledWith("retry");
  });

  it("keeps focus on the mic action when the prompt is denied", async () => {
    const { rerender } = render(
      <Harness name="Jon" mic={{ status: "idle" }} />,
    );
    await waitFor(() => expect(primary("Allow microphone")).toHaveFocus());
    rerender(<Harness name="Jon" mic={{ status: "prompting" }} />);
    expect(primary("Allow microphone")).toHaveFocus();
    expect(primary("Allow microphone")).toHaveAttribute(
      "aria-disabled",
      "true",
    );
    rerender(<Harness name="Jon" mic={{ status: "denied" }} />);
    expect(primary("How to allow the microphone")).toHaveFocus();
    expect(
      within(document.querySelector('[data-step="mic"]') as HTMLElement)
        .getAllByRole("status")
        .some((node) => node.textContent?.includes("Microphone blocked")),
    ).toBe(true);
  });

  it("keeps focus on the mic action when the microphone is lost", async () => {
    const { rerender } = render(
      <Harness name="Jon" mic={{ status: "idle" }} />,
    );
    await waitFor(() => expect(primary("Allow microphone")).toHaveFocus());
    rerender(<Harness name="Jon" mic={{ status: "prompting" }} />);
    rerender(
      <Harness name="Jon" mic={{ status: "lost", detail: "Unplugged" }} />,
    );
    expect(primary("Retry microphone")).toHaveFocus();
    expect(
      within(document.querySelector('[data-step="mic"]') as HTMLElement)
        .getAllByRole("status")
        .some((node) => node.textContent?.includes("isn't available")),
    ).toBe(true);
  });

  it("declines from Not now, Close and Escape", async () => {
    const onDecline = vi.fn();
    render(<Harness {...READY} onDecline={onDecline} />);
    await userEvent.click(primary("Not now"));
    await userEvent.click(primary("Close"));
    await userEvent.keyboard("{Escape}");
    expect(onDecline).toHaveBeenCalledTimes(3);
  });

  it("has one Close and no Sheet height, Collapse or Expand control", () => {
    render(<Harness {...READY} />);
    expect(screen.getAllByRole("button", { name: /^Close/ })).toHaveLength(1);
    expect(screen.queryByRole("slider", { name: "Sheet height" })).toBeNull();
    expect(
      screen.queryByRole("button", { name: /^(Collapse|Expand)/ }),
    ).toBeNull();
  });

  it("does not decline on a press beside the sheet", async () => {
    const onDecline = vi.fn();
    render(<Harness {...READY} onDecline={onDecline} />);
    await userEvent.click(
      document.querySelector(".command-palette-scrim") as Element,
    );
    expect(onDecline).not.toHaveBeenCalled();
  });

  it("sets the name field's keyboard hints", () => {
    const { rerender } = render(<Harness name="Jon" />);
    const field = screen.getByRole("textbox", { name: "Your name" });
    expect(field).toHaveAttribute("enterkeyhint", "next");
    expect(field).toHaveAttribute("autocapitalize", "words");
    expect(field).toHaveAttribute("autocorrect", "off");
    expect(field).toHaveAttribute("spellcheck", "false");
    expect(field).toHaveAttribute("maxlength", "40");
    expect(field).toHaveAttribute("autocomplete", "name");
    rerender(<Harness {...READY} />);
    expect(screen.getByRole("textbox", { name: "Your name" })).toHaveAttribute(
      "enterkeyhint",
      "go",
    );
  });
});

describe("JoinSheet first focus", () => {
  it("places first focus in the mount commit, before any animation frame", () => {
    vi.stubGlobal("requestAnimationFrame", () => 1);
    vi.stubGlobal("cancelAnimationFrame", vi.fn());
    const { unmount } = render(<Harness />);
    expect(screen.getByRole("textbox", { name: "Your name" })).toHaveFocus();
    unmount();
    touchScreen();
    render(<Harness />);
    expect(document.querySelector('[data-step="name"]')).toHaveFocus();
  });

  it("opens on the name field, never on Close", async () => {
    render(<Harness />);
    await waitFor(() =>
      expect(screen.getByRole("textbox", { name: "Your name" })).toHaveFocus(),
    );
  });

  it("opens on the name row without focusing the field on a touch screen", async () => {
    touchScreen();
    render(<Harness />);
    await waitFor(() =>
      expect(document.querySelector('[data-step="name"]')).toHaveFocus(),
    );
    expect(
      screen.getByRole("textbox", { name: "Your name" }),
    ).not.toHaveFocus();
  });

  it("opens on Allow microphone when the name is already known", async () => {
    render(<Harness name="Jon" mic={{ status: "idle" }} />);
    expect(screen.getByRole("textbox", { name: "Your name" })).toHaveValue(
      "Jon",
    );
    await waitFor(() =>
      expect(
        screen.getByRole("button", { name: "Allow microphone" }),
      ).toHaveFocus(),
    );
  });

  it("opens on Join and record when every row is done", async () => {
    render(<Harness {...READY} />);
    await waitFor(() => expect(primary("Join and record")).toHaveFocus());
  });

  it("keeps the focused headphones button in view when a level warning arrives after the inputs", () => {
    const idle = { status: "idle" } as const;
    const ready = { status: "ready", input: "Mic", level: 0.2 } as const;
    const { rerender } = render(<Harness name="Jon" mic={idle} />);
    const body = document.querySelector<HTMLElement>(".command-palette-body");
    if (!body) throw new Error("no sheet body");
    body.style.overflowY = "auto";
    const rect = (bottom: number) => () => ({ bottom }) as DOMRect;
    body.getBoundingClientRect = rect(100);
    Object.defineProperty(body, "scrollHeight", { value: 500 });
    let scrollTop = 0;
    Object.defineProperty(body, "scrollTop", {
      get: () => scrollTop,
      set: (value: number) => {
        scrollTop = value;
      },
    });
    rerender(<Harness name="Jon" mic={ready} />);
    const headphones = screen.getByRole("button", {
      name: "I'm wearing headphones",
    });
    expect(headphones).toHaveFocus();
    headphones.style.outlineWidth = "0px";
    const devices = [{ id: "a", label: "Mic" }];
    headphones.getBoundingClientRect = rect(110);
    rerender(<Harness name="Jon" mic={{ ...ready, devices }} />);
    expect(scrollTop).toBe(10);
    headphones.getBoundingClientRect = rect(125);
    rerender(<Harness name="Jon" mic={{ ...ready, devices, clipped: true }} />);
    expect(scrollTop).toBe(35);
  });

  it("hands focus on when the pressed mic action unmounts and the next step does not change", async () => {
    vi.stubGlobal("requestAnimationFrame", () => 1);
    vi.stubGlobal("cancelAnimationFrame", vi.fn());
    const { rerender } = render(<Harness mic={{ status: "idle" }} />);
    const allow = primary("Allow microphone");
    allow.focus();
    rerender(<Harness mic={{ status: "prompting" }} />);
    expect(primary("Allow microphone")).toHaveFocus();
    rerender(<Harness mic={{ status: "ready", input: "Mic", level: 0.2 }} />);
    await waitFor(() =>
      expect(screen.getByRole("textbox", { name: "Your name" })).toHaveFocus(),
    );
  });

  it("hands focus to the storage row when Retry storage check unmounts and keeps it off the page", async () => {
    vi.stubGlobal("requestAnimationFrame", () => 1);
    vi.stubGlobal("cancelAnimationFrame", vi.fn());
    const retry = {
      text: "Can't save here.",
      action: { label: "Retry storage check" },
    };
    const { rerender } = render(<Harness {...READY} blocker={retry} />);
    primary("Retry storage check").focus();
    rerender(
      <Harness {...READY} blocker={{ text: "Checking this device…" }} />,
    );
    await waitFor(() =>
      expect(document.querySelector('[data-step="storage"]')).toHaveFocus(),
    );
  });

  it("does not take focus from a control the guest left connected", async () => {
    vi.stubGlobal("requestAnimationFrame", () => 1);
    vi.stubGlobal("cancelAnimationFrame", vi.fn());
    const { rerender } = render(<Harness mic={{ status: "idle" }} />);
    primary("Not now").focus();
    (document.activeElement as HTMLElement).blur();
    rerender(<Harness mic={{ status: "prompting" }} />);
    rerender(<Harness mic={{ status: "idle" }} />);
    expect(document.body).toHaveFocus();
  });

  it("moves focus from the waiting mic row to Join and record when the prompt resolves", async () => {
    const { rerender } = render(
      <Harness {...READY} mic={{ status: "prompting" }} />,
    );
    await waitFor(() =>
      expect(document.querySelector('[data-step="mic"]')).toHaveFocus(),
    );
    rerender(<Harness {...READY} />);
    await waitFor(() => expect(primary("Join and record")).toHaveFocus());
  });

  it("hands a later step to the name row, not the field, on a touch screen", async () => {
    touchScreen();
    const { rerender } = render(
      <Harness
        mic={{ status: "idle" }}
        blocker={{ text: "Checking this device…" }}
      />,
    );
    await waitFor(() =>
      expect(document.querySelector('[data-step="storage"]')).toHaveFocus(),
    );
    rerender(<Harness mic={{ status: "idle" }} />);
    await waitFor(() =>
      expect(document.querySelector('[data-step="name"]')).toHaveFocus(),
    );
    expect(
      screen.getByRole("textbox", { name: "Your name" }),
    ).not.toHaveFocus();
  });

  it("moves focus on when the storage row it waited on goes away", async () => {
    const { rerender } = render(
      <Harness {...READY} blocker={{ text: "Checking this device…" }} />,
    );
    await waitFor(() =>
      expect(document.querySelector('[data-step="storage"]')).toHaveFocus(),
    );
    rerender(<Harness {...READY} />);
    await waitFor(() => expect(primary("Join and record")).toHaveFocus());
  });

  it("keeps the name field focused when the guest starts typing before the sheet places focus", async () => {
    const frames: FrameRequestCallback[] = [];
    vi.stubGlobal("requestAnimationFrame", (callback: FrameRequestCallback) => {
      frames.push(callback);
      return frames.length;
    });
    vi.stubGlobal("cancelAnimationFrame", vi.fn());
    render(<Harness mic={{ status: "idle" }} />);
    const field = screen.getByRole("textbox", { name: "Your name" });
    await userEvent.type(field, "A");
    for (const frame of frames.splice(0)) frame(0);
    await userEvent.keyboard("va");
    expect(field).toHaveValue("Ava");
    expect(field).toHaveFocus();
  });

  it("lands the mount frame on the name row when the storage row goes away in the same commit", async () => {
    touchScreen();
    const frames: FrameRequestCallback[] = [];
    vi.stubGlobal("requestAnimationFrame", (callback: FrameRequestCallback) => {
      frames.push(callback);
      return frames.length;
    });
    vi.stubGlobal("cancelAnimationFrame", vi.fn());
    let armed = false;
    function GapProbe() {
      useLayoutEffect(() => {
        if (armed) for (const frame of frames.splice(0)) frame(0);
      });
      return null;
    }
    const sheet = (blocker?: JoinSheetProps["blocker"]) => (
      <>
        <Harness mic={{ status: "idle" }} blocker={blocker} />
        <GapProbe />
      </>
    );
    const { rerender } = render(sheet({ text: "Checking this device…" }));
    expect(frames.length).toBeGreaterThan(0);
    const close = screen.getByRole("button", { name: "Close" });
    const onCloseFocus = vi.fn();
    close.addEventListener("focusin", onCloseFocus);
    armed = true;
    rerender(sheet());
    await waitFor(() =>
      expect(document.querySelector('[data-step="name"]')).toHaveFocus(),
    );
    expect(onCloseFocus).not.toHaveBeenCalled();
    expect(close).not.toHaveFocus();
  });

  it("leaves focus in the name field while the guest types", async () => {
    render(<Harness mic={{ status: "idle" }} />);
    const field = screen.getByRole("textbox", { name: "Your name" });
    await userEvent.type(field, "Jon");
    expect(field).toHaveFocus();
  });
});

describe("JoinSheet input and storage", () => {
  const DEVICES = [
    { id: "usb", label: "USB Condenser" },
    { id: "built-in", label: "MacBook Mic" },
  ];
  const withDevices = (extra = {}) => ({
    status: "ready" as const,
    input: "MacBook Mic",
    level: 0.3,
    devices: DEVICES,
    ...extra,
  });

  it("picks an input and reports its id", async () => {
    const onInputChange = vi.fn();
    render(
      <Harness
        {...READY}
        mic={withDevices({ inputId: "built-in" })}
        onInputChange={onInputChange}
      />,
    );
    const chip = screen.getByRole("button", { name: "Input: MacBook Mic" });
    expect(chip).toHaveAttribute("aria-haspopup", "menu");
    await userEvent.click(chip);
    const menu = screen.getByRole("menu", { name: "Input" });
    const rows = within(menu).getAllByRole("menuitemradio");
    expect(rows.map((row) => row.textContent)).toEqual([
      "Default",
      "USB Condenser",
      "MacBook Mic",
    ]);
    expect(rows[2]).toHaveAttribute("aria-checked", "true");
    await userEvent.click(at(rows, 1));
    expect(onInputChange).toHaveBeenCalledWith("usb");
    expect(screen.queryByRole("menu")).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: /^Input:/ }));
    await userEvent.click(
      screen.getByRole("menuitemradio", { name: "Default" }),
    );
    expect(onInputChange).toHaveBeenLastCalledWith("");
  });

  it("locks the picker while a take runs and says why", () => {
    render(<Harness {...READY} mic={withDevices({ inputLocked: true })} />);
    expect(screen.getByRole("button", { name: /^Input:/ })).toBeGated();
    expect(
      screen.getByText("Can't change while a take is running."),
    ).toBeVisible();
  });

  it("shows no picker without devices or before the mic is ready", () => {
    const { rerender } = render(<Harness {...READY} />);
    expect(screen.queryByRole("button", { name: /^Input:/ })).toBeNull();
    rerender(<Harness {...READY} mic={{ status: "idle" }} />);
    expect(screen.queryByRole("button", { name: /^Input:/ })).toBeNull();
  });

  it("names the storage blocker first and offers its action", async () => {
    const onBlockerAction = vi.fn();
    render(
      <Harness
        {...READY}
        blocker={{
          text: "This browser can't save a recording here.",
          action: { label: "Retry storage check" },
        }}
        onBlockerAction={onBlockerAction}
      />,
    );
    expect(primary("Join and record")).toBeGated();
    expect(primary("Join and record")).toHaveAccessibleDescription(
      "Fix storage first",
    );
    const rows = [...document.querySelectorAll("[data-step]")];
    expect(rows[0]).toHaveAttribute("data-step", "storage");
    await userEvent.click(
      screen.getByRole("button", { name: "Retry storage check" }),
    );
    expect(onBlockerAction).toHaveBeenCalledOnce();
  });

  it("never promises a recording when the browser can't record", () => {
    const { rerender } = render(
      <Harness
        {...READY}
        blocker={{ text: "Use another browser.", unavailable: true }}
      />,
    );
    expect(primary("Join and record")).toBeGated();
    expect(screen.queryByText(/recorded in full quality/)).toBeNull();
    expect(screen.queryByRole("button", { name: "Details" })).toBeNull();
    expect(
      screen.getByText(/so you can't join from this browser/),
    ).toBeVisible();
    expect(screen.queryByText(/can see that/)).toBeNull();
    rerender(
      <Harness
        {...READY}
        blocker={{
          text: "Use another browser.",
          unavailable: true,
          seenBy: "Maya Okafor",
        }}
      />,
    );
    expect(
      screen.getByText("Maya can see that this browser can't record."),
    ).toBeVisible();
    const detail = document.querySelector(
      '[data-step="storage"] .sys-status-detail',
    );
    expect(detail).toHaveTextContent("Use another browser.");
  });

  it("waits on a storage check that has no action yet", () => {
    render(<Harness {...READY} blocker={{ text: "Checking this device…" }} />);
    expect(screen.getByText("Wait for the storage check first")).toBeVisible();
    expect(screen.queryByRole("button", { name: /storage/i })).toBeNull();
  });

  it("shows the lost microphone's detail and the caller's notes", () => {
    render(
      <Harness
        {...READY}
        mic={{ status: "lost", detail: "Microphone disconnected." }}
        micNotes={["Your saved microphone isn't available."]}
      />,
    );
    expect(screen.getByText("Microphone disconnected.")).toBeVisible();
    const region = document.querySelector('[data-step="mic"] .sys-join-notes');
    expect(region).toHaveTextContent("Your saved microphone isn't available.");
  });
});

describe("JoinSheet producer", () => {
  it("has one name row, the listen line and Join to listen", async () => {
    const onJoin = vi.fn();
    render(<Harness seat="producer" name="Rosa" onJoin={onJoin} />);
    expect(
      screen.getByText("You'll listen and comment. You won't be recorded."),
    ).toBeInTheDocument();
    expect(screen.queryByText("Microphone")).toBeNull();
    expect(screen.queryByText("Headphones")).toBeNull();
    expect(screen.queryByRole("button", { name: "Details" })).toBeNull();
    expect(notesNaming(document.body)).toEqual([]);
    await userEvent.click(primary("Join to listen"));
    expect(onJoin).toHaveBeenCalledOnce();
  });

  it("says before Join to listen when this page won't hear the encrypted room (#6557)", async () => {
    const LINE =
      "You won't hear the room in this browser. To hear it, update this browser or switch to a current Chrome, Edge, Firefox or Safari.";
    const { rerender } = render(
      <Harness seat="producer" name="Rosa" liveLock="unsupported" />,
    );
    expect(screen.getByText(LINE)).toBeVisible();
    expect(screen.getByRole("dialog")).toHaveAccessibleDescription(
      `You'll listen and comment. You won't be recorded. ${LINE}`,
    );
    expect(primary("Join to listen")).toBeEnabled();
    await expectNoA11yViolations(document.body);
    rerender(<Harness seat="producer" name="Rosa" liveLock="no-link-keys" />);
    expect(
      screen.getByText(
        "This link is incomplete, so you won't hear the room. Ask the host for the link again.",
      ),
    ).toBeVisible();
    expect(screen.queryByText(/You can still record/)).toBeNull();
  });

  it("says the room can see someone is looking in, as part of the dialog's description", async () => {
    const SEEN = "The room can see that someone is looking in.";
    const { rerender } = render(
      <Harness seat="producer" name="Rosa" seenByRoom />,
    );
    const dialog = screen.getByRole("dialog");
    expect(dialog).toHaveAccessibleDescription(
      `You'll listen and comment. You won't be recorded. ${SEEN}`,
    );
    expect(screen.getByText(SEEN)).toBeVisible();
    await expectNoA11yViolations(document.body);
    rerender(<Harness seat="producer" name="Rosa" />);
    expect(screen.queryByText(SEEN)).toBeNull();
    expect(screen.getByRole("dialog")).toHaveAccessibleDescription(
      "You'll listen and comment. You won't be recorded.",
    );
  });

  it("speaks the sentence once when it appears after the sheet opened, and not again", () => {
    const SEEN = "The room can see that someone is looking in.";
    const { rerender } = render(<Harness seat="producer" name="Rosa" />);
    const status = () =>
      document.querySelector('[aria-live="polite"]') as HTMLElement;
    expect(status()).toBeEmptyDOMElement();
    rerender(<Harness seat="producer" name="Rosa" seenByRoom />);
    expect(status()).toHaveTextContent(SEEN);
    expect(screen.getAllByText(SEEN)).toHaveLength(2);
    rerender(<Harness seat="producer" name="Rosa" seenByRoom />);
    expect(status()).toHaveTextContent(SEEN);
  });

  it("speaks the sentence once per open sheet, empties the region when it goes, and never refills it", async () => {
    const SEEN = "The room can see that someone is looking in.";
    const { rerender } = render(<Harness seat="producer" name="Rosa" />);
    const region = document.querySelector(
      '[aria-live="polite"]',
    ) as HTMLElement;
    expect(region).toBeEmptyDOMElement();
    rerender(<Harness seat="producer" name="Rosa" seenByRoom />);
    expect(region).toHaveTextContent(SEEN);
    rerender(<Harness seat="producer" name="Rosa" />);
    expect(region).toBeEmptyDOMElement();
    expect(screen.queryAllByText(SEEN)).toHaveLength(0);
    let changes = 0;
    const watch = new MutationObserver((records) => {
      changes += records.length;
    });
    watch.observe(region, {
      childList: true,
      subtree: true,
      characterData: true,
    });
    rerender(<Harness seat="producer" name="Rosa" seenByRoom />);
    expect(screen.getAllByText(SEEN)).toHaveLength(1);
    rerender(<Harness seat="producer" name="Rosa" />);
    rerender(<Harness seat="producer" name="Rosa" seenByRoom />);
    await Promise.resolve();
    watch.disconnect();
    expect(changes).toBe(0);
    expect(region).toBeEmptyDOMElement();
  });

  it("leaves the status empty when the sentence was there at open, so it is read once, as the description", () => {
    const SEEN = "The room can see that someone is looking in.";
    render(<Harness seat="producer" name="Rosa" seenByRoom />);
    expect(
      document.querySelector('[aria-live="polite"]'),
    ).toBeEmptyDOMElement();
    expect(screen.getAllByText(SEEN)).toHaveLength(1);
    expect(screen.getByRole("dialog")).toHaveAccessibleDescription(
      `You'll listen and comment. You won't be recorded. ${SEEN}`,
    );
  });

  it("never says it on the guest seat", () => {
    render(<Harness seenByRoom />);
    expect(
      screen.queryByText("The room can see that someone is looking in."),
    ).toBeNull();
  });

  it("waits for a name", () => {
    render(<Harness seat="producer" />);
    expect(primary("Join to listen")).toBeGated();
    expect(screen.getByText("Add your name first")).toBeVisible();
  });

  it("lets Not now, Close and Escape decline while joining", async () => {
    const onDecline = vi.fn();
    render(
      <Harness seat="producer" name="Rosa" joining onDecline={onDecline} />,
    );
    const notNow = screen.getByRole("button", { name: "Not now" });
    expect(notNow).toBeEnabled();
    await userEvent.click(notNow);
    await userEvent.click(screen.getByRole("button", { name: "Close" }));
    await userEvent.keyboard("{Escape}");
    expect(onDecline).toHaveBeenCalledTimes(3);
  });

  it("updates the mounted slow-Join status after four seconds on each attempt", async () => {
    vi.useFakeTimers();
    try {
      const { rerender } = render(
        <Harness seat="producer" name="Rosa" notice="Try again soon." />,
      );
      expect(screen.getByRole("alert")).toHaveTextContent("Try again soon.");
      const status = screen.getByRole("status");
      expect(status).toBeEmptyDOMElement();

      rerender(<Harness seat="producer" name="Rosa" joining />);
      await act(async () => {
        await vi.advanceTimersByTimeAsync(3999);
      });
      expect(screen.getByRole("status")).toBe(status);
      expect(status).toBeEmptyDOMElement();
      await act(async () => {
        await vi.advanceTimersByTimeAsync(1);
      });
      expect(screen.getByRole("status")).toBe(status);
      const warning =
        "Still connecting to the room. Choose Not now to stop trying.";
      expect(status).toHaveTextContent(warning);

      rerender(<Harness seat="producer" name="Rosa" />);
      expect(screen.getByRole("status")).toBe(status);
      expect(status).toBeEmptyDOMElement();
      rerender(<Harness seat="producer" name="Rosa" joining />);
      await act(async () => {
        await vi.advanceTimersByTimeAsync(3999);
      });
      expect(status).toBeEmptyDOMElement();
      await act(async () => {
        await vi.advanceTimersByTimeAsync(1);
      });
      expect(screen.getByRole("status")).toBe(status);
      expect(status).toHaveTextContent(warning);
    } finally {
      vi.useRealTimers();
    }
  });
});

const NOT_WEARING = "I'm not wearing headphones";
const NOTE =
  "Others may hear their own echo and be heard in your recording. Keep your volume low.";

function PhoneHarness({ onChange }: { onChange?: (choice: string) => void }) {
  const [headphones, setHeadphones] = useState<"unset" | "on" | "off">("unset");
  return (
    <Harness
      {...READY}
      headphones={headphones}
      headphonesRule="choice"
      onHeadphonesChange={(choice) => {
        setHeadphones(choice);
        onChange?.(choice);
      }}
    />
  );
}

describe("JoinSheet headphones on a phone", () => {
  it("offers two unpressed answers and holds Join until one is pressed", async () => {
    const { baseElement } = render(<PhoneHarness />);
    const group = screen.getByRole("group", { name: "Wearing headphones" });
    expect(within(group).getAllByRole("button")).toHaveLength(2);
    expect(
      within(group).getByRole("button", { name: "I'm wearing headphones" }),
    ).toHaveAttribute("aria-pressed", "false");
    expect(
      within(group).getByRole("button", { name: NOT_WEARING }),
    ).toHaveAttribute("aria-pressed", "false");
    expect(group.querySelector(".lucide-check")).toBeNull();
    expect(
      within(group)
        .getAllByRole("button")
        .map((button) => button.textContent),
    ).toEqual(["Wearing", "Not wearing"]);
    const join = primary("Join and record");
    expect(join).toBeGated();
    expect(join).toHaveAccessibleDescription(
      "Say if you're wearing headphones first",
    );
    expect(screen.queryByText(NOTE)).toBeNull();
    await expectNoA11yViolations(baseElement);
  });

  it("joins without headphones after the answer, with the warning shown", async () => {
    const onChange = vi.fn();
    render(<PhoneHarness onChange={onChange} />);
    await userEvent.click(primary(NOT_WEARING));
    expect(onChange).toHaveBeenCalledWith("off");
    expect(primary(NOT_WEARING)).toHaveAttribute("aria-pressed", "true");
    expect(primary(NOT_WEARING).querySelector(".lucide-check")).not.toBeNull();
    expect(
      primary("I'm wearing headphones").querySelector(".lucide-check"),
    ).toBeNull();
    expect(screen.getByText(NOTE)).toBeVisible();
    expect(primary("Join and record")).toBeEnabled();
  });

  it("marks only the pressed answer and announces the warning through the group", async () => {
    const { baseElement } = render(<PhoneHarness />);
    const group = screen.getByRole("group", { name: "Wearing headphones" });
    const status = group.nextElementSibling as HTMLElement;
    expect(status).toHaveAttribute("role", "status");
    expect(group).toHaveAttribute("aria-describedby", status.id);
    await userEvent.click(primary(NOT_WEARING));
    expect(status).toHaveTextContent(NOTE);
    expect(group).toHaveAccessibleDescription(NOTE);
    expect(primary("I'm wearing headphones")).toHaveAttribute(
      "aria-pressed",
      "false",
    );
    await expectNoA11yViolations(baseElement);
    await userEvent.click(primary("I'm wearing headphones"));
    expect(primary("I'm wearing headphones")).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    expect(primary(NOT_WEARING)).toHaveAttribute("aria-pressed", "false");
    expect(
      primary("I'm wearing headphones").querySelector(".lucide-check"),
    ).not.toBeNull();
    expect(primary(NOT_WEARING).querySelector(".lucide-check")).toBeNull();
    expect(status).toBeEmptyDOMElement();
  });

  it("drops the warning when the guest says they are wearing them", async () => {
    render(<PhoneHarness />);
    await userEvent.click(primary(NOT_WEARING));
    await userEvent.click(primary("I'm wearing headphones"));
    expect(screen.queryByText(NOTE)).toBeNull();
    expect(primary("Join and record")).toBeEnabled();
  });

  describe("scrolling the warning into view", () => {
    const original = Object.getOwnPropertyDescriptor(
      HTMLElement.prototype,
      "scrollIntoView",
    );
    const scrollIntoView = vi.fn();

    beforeEach(() => {
      scrollIntoView.mockClear();
      Object.defineProperty(HTMLElement.prototype, "scrollIntoView", {
        configurable: true,
        value: scrollIntoView,
      });
    });

    afterEach(() => {
      if (original) {
        Object.defineProperty(
          HTMLElement.prototype,
          "scrollIntoView",
          original,
        );
      } else {
        Reflect.deleteProperty(HTMLElement.prototype, "scrollIntoView");
      }
    });

    it("scrolls the warning into view when the guest chooses not wearing", async () => {
      render(<PhoneHarness />);
      expect(scrollIntoView).not.toHaveBeenCalled();
      await userEvent.click(primary(NOT_WEARING));
      expect(scrollIntoView).toHaveBeenCalledTimes(1);
      expect(scrollIntoView.mock.contexts[0]).toBe(
        screen.getByText(NOTE).closest('[role="status"]'),
      );
    });

    it("scrolls the warning into view when the sheet opens with not wearing chosen", () => {
      render(<Harness {...READY} headphones="off" headphonesRule="choice" />);
      expect(scrollIntoView).toHaveBeenCalledTimes(1);
      expect(scrollIntoView.mock.contexts[0]).toBe(
        screen.getByText(NOTE).closest('[role="status"]'),
      );
    });

    it("does not scroll when the guest says they are wearing headphones", async () => {
      render(<PhoneHarness />);
      await userEvent.click(primary("I'm wearing headphones"));
      expect(scrollIntoView).not.toHaveBeenCalled();
    });
  });

  it("keeps one toggle and the gate on a laptop", () => {
    render(<Harness {...READY} headphones="unset" />);
    expect(screen.queryByRole("button", { name: NOT_WEARING })).toBeNull();
    expect(
      screen.getByRole("button", { name: "I'm wearing headphones" }),
    ).toHaveAttribute("aria-pressed", "false");
    expect(primary("Join and record")).toBeGated();
    expect(primary("Join and record")).toHaveAccessibleDescription(
      "Put on headphones first",
    );
  });
});

describe("JoinSheet while a take is running", () => {
  const detailsText = async () => {
    await userEvent.click(screen.getByRole("button", { name: "Details" }));
    return document.querySelector(".sys-join-details")?.textContent;
  };

  it("announces the late line in a status region that was already mounted", () => {
    const { rerender } = render(<Harness {...READY} />);
    const region = screen
      .getAllByRole("status")
      .find((node) => node.parentElement?.className === "sys-join-lines");
    expect(region).toBeDefined();
    expect(region).toBeEmptyDOMElement();
    rerender(<Harness {...READY} take="recording" />);
    const after = screen
      .getAllByRole("status")
      .find((node) => node.parentElement?.className === "sys-join-lines");
    expect(after).toBe(region);
    expect(region?.textContent).toMatch(/recording/i);
  });

  it("adds the late line and the live Details while a take records", async () => {
    render(<Harness {...READY} take="recording" />);
    expect(
      screen.getByText(
        "Maya is already recording. You'll be recorded from the moment you join.",
      ),
    ).toBeInTheDocument();
    expect(await detailsText()).toContain(
      "Recording starts when you join and stops when the take ends.",
    );
  });

  it("says when a paused take will record them, and in the video wording too", async () => {
    render(<Harness {...READY} take="paused" videoCapable />);
    expect(
      screen.getByText(
        "The take is paused. You'll be recorded when it resumes.",
      ),
    ).toBeInTheDocument();
    expect(await detailsText()).toContain(
      "Recording starts when Maya resumes the take and stops when the take ends.",
    );
  });

  it("shows neither in the lobby", async () => {
    render(<Harness {...READY} />);
    expect(screen.queryByText(/is already recording/)).toBeNull();
    expect(screen.queryByText(/The take is paused/)).toBeNull();
    expect(await detailsText()).toContain(
      "Recording starts when Maya starts a take",
    );
  });

  it("updates the line when a take starts with the sheet open, keeping the typed name and focus", async () => {
    const { rerender } = render(<Harness mic={{ status: "idle" }} />);
    const name = screen.getByRole("textbox", { name: "Your name" });
    await userEvent.type(name, "Jon");
    expect(name).toHaveFocus();
    rerender(<Harness mic={{ status: "idle" }} take="recording" />);
    expect(
      screen.getByText(
        "Maya is already recording. You'll be recorded from the moment you join.",
      ),
    ).toBeInTheDocument();
    expect(screen.getByRole("textbox", { name: "Your name" })).toHaveValue(
      "Jon",
    );
    expect(screen.getByRole("textbox", { name: "Your name" })).toHaveFocus();
    rerender(<Harness mic={{ status: "idle" }} take="paused" />);
    expect(
      screen.getByText(
        "The take is paused. You'll be recorded when it resumes.",
      ),
    ).toBeInTheDocument();
    expect(screen.getByRole("textbox", { name: "Your name" })).toHaveFocus();
  });

  it("announces the line politely as a status", () => {
    render(<Harness {...READY} take="recording" />);
    const announced = screen
      .getAllByRole("status")
      .filter((node) => node.textContent?.includes("is already recording"));
    expect(announced).toHaveLength(1);
  });
});

describe("JoinSheet with a name already in the room", () => {
  const note = "Ava is already here. You'll show as Ava (2).";

  it("says so politely under the name field and still lets you join", async () => {
    const { container } = render(<Harness {...READY} nameNote={note} />);
    expect(
      screen.getByText(note).closest('[aria-live="polite"]'),
    ).not.toBeNull();
    expect(primary("Join and record")).toBeEnabled();
    await expectNoA11yViolations(container);
  });
});

describe("JoinSheet row states", () => {
  const rowState = (step: string) =>
    document
      .querySelector(`[data-step="${step}"] .sys-status`)
      ?.getAttribute("data-state");
  const mic = (value: JoinSheetProps["mic"]) => ({ name: "Jon", mic: value });

  it.each<[string, Partial<JoinSheetProps>, Record<string, string>]>([
    ["idle", mic({ status: "idle" }), { name: "done", mic: "queued" }],
    ["prompting", mic({ status: "prompting" }), { mic: "running" }],
    [
      "slow prompt",
      mic({ status: "prompting", slow: true }),
      { mic: "needs-you" },
    ],
    ["lost", mic({ status: "lost" }), { mic: "failed" }],
    ["ready", READY, { name: "done", mic: "done", headphones: "done" }],
    [
      "storage blocked",
      {
        ...READY,
        blocker: { text: "Can't save.", action: { label: "Retry" } },
      },
      { storage: "failed" },
    ],
  ])("marks the rows when %s", (_case, props, states) => {
    render(<Harness {...props} />);
    for (const [step, state] of Object.entries(states)) {
      expect(rowState(step), step).toBe(state);
    }
  });

  it("checks the name row off once a name is typed", async () => {
    render(<Harness />);
    await userEvent.type(
      screen.getByRole("textbox", { name: "Your name" }),
      "Jon",
    );
    expect(rowState("name")).toBe("done");
  });

  it.each([false, true])(
    "asks the guest to answer the browser first (slow: %s)",
    (slow) => {
      render(<Harness {...mic({ status: "prompting", slow })} />);
      expect(screen.getByText("Answer your browser first")).toBeVisible();
      if (!slow) {
        expect(
          screen.getAllByText("Waiting for your browser…")[0],
        ).toBeVisible();
      }
    },
  );

  it("opens a blocked microphone on its how-to action and names the reason", async () => {
    render(<Harness {...mic({ status: "denied" })} />);
    await waitFor(() =>
      expect(primary("How to allow the microphone")).toHaveFocus(),
    );
    expect(screen.getByText("Microphone blocked")).toBeVisible();
    expect(primary("Join and record")).toBeGated();
    expect(screen.getByText("Unblock your microphone first")).toBeVisible();
  });

  it("keeps Join and record enabled while the level clips", () => {
    render(
      <Harness
        {...READY}
        mic={{ status: "ready", input: "Mic", level: 1, clipped: true }}
      />,
    );
    expect(primary("Join and record")).toBeEnabled();
  });

  it("shows Default on the input chip when no saved input applies", async () => {
    const onInputChange = vi.fn();
    render(
      <Harness
        {...READY}
        mic={{
          status: "ready",
          input: "MacBook Mic",
          level: 0.3,
          devices: [{ id: "usb", label: "USB Condenser" }],
          inputId: "",
        }}
        onInputChange={onInputChange}
      />,
    );
    await userEvent.click(primary("Input: Default"));
    await userEvent.click(
      screen.getByRole("menuitemradio", { name: "USB Condenser" }),
    );
    expect(onInputChange).toHaveBeenCalledWith("usb");
  });

  it("marks a producer's Join busy while joining", () => {
    render(<Harness seat="producer" name="Rosa" joining />);
    expect(primary("Joining…")).toHaveAttribute("aria-disabled", "true");
    expect(primary("Joining…")).toHaveAttribute("aria-busy", "true");
  });
});
