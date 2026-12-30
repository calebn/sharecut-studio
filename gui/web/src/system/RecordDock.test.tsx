import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ComponentType } from "react";
import { act } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import preview from "../../.storybook/preview";
import { expectTip } from "../test/expectTip";
import { RecordDock } from "./RecordDock";
import * as stories from "./RecordDock.stories";

const record = { face: "idle", onStart: vi.fn(), onStop: vi.fn() } as const;
const names = () =>
  screen.getAllByRole("button").map((b) => b.getAttribute("aria-label"));

describe("RecordDock", () => {
  it("host: Mute, Comment, Record, Comments, More; Pause only while a take runs", () => {
    const { rerender } = render(<RecordDock seat="host" record={record} />);
    expect(names()).toEqual(["Mute", "Comment", "Record", "Comments", "More"]);
    rerender(<RecordDock seat="host" record={{ ...record, face: "live" }} />);
    expect(names()).toEqual([
      "Mute",
      "Comment",
      "Stop take",
      "Pause take",
      "Comments",
      "More",
    ]);
  });

  it("host: a paused take shows Stop beside Resume, in place of Pause", async () => {
    const onStop = vi.fn();
    render(
      <RecordDock
        seat="host"
        record={{ ...record, face: "paused" }}
        onStop={onStop}
      />,
    );
    expect(names()).toEqual([
      "Mute",
      "Comment",
      "Resume recording",
      "Stop take",
      "Comments",
      "More",
    ]);
    await userEvent.click(screen.getByRole("button", { name: "Stop take" }));
    expect(onStop).toHaveBeenCalledOnce();
  });

  describe("focus when the take changes under the focused button", () => {
    const dock = (
      face: "live" | "paused" | "saving",
      onStart: () => void = vi.fn(),
    ) => (
      <RecordDock
        seat="host"
        record={{
          face: face === "live" ? "live" : "paused",
          onStart,
          onStop: vi.fn(),
        }}
        dock={
          face === "saving"
            ? { kind: "status", text: "Saving · 0 of 2" }
            : undefined
        }
      />
    );
    const button = (name: string) => screen.getByRole("button", { name });

    // `pressOnce` drops the repeats, here as on the page.
    it("goes from Pause to Resume, where the same held Enter does nothing", async () => {
      const onStart = vi.fn();
      const { rerender } = render(dock("live"));
      button("Pause take").focus();
      rerender(dock("paused", onStart));
      expect(button("Resume recording")).toHaveFocus();
      expect(
        fireEvent.keyDown(button("Resume recording"), {
          key: "Enter",
          repeat: true,
        }),
      ).toBe(false);
      expect(onStart).not.toHaveBeenCalled();
      await userEvent.keyboard("{Enter}");
      expect(onStart).toHaveBeenCalledOnce();
    });

    it("goes to More once saving replaces the take's buttons", () => {
      const { rerender } = render(dock("paused"));
      button("Stop take").focus();
      rerender(dock("saving"));
      expect(button("More")).toHaveFocus();
    });

    it("goes to Leave room for a guest", () => {
      const { rerender } = render(<RecordDock seat="guest" />);
      button("Mute").focus();
      rerender(
        <RecordDock seat="guest" dock={{ kind: "status", text: "Saving" }} />,
      );
      expect(button("Leave room")).toHaveFocus();
    });

    it("leaves a pointer's press alone, so no ring appears", () => {
      const { rerender } = render(dock("live"));
      const pause = button("Pause take");
      const matches = pause.matches.bind(pause);
      vi.spyOn(pause, "matches").mockImplementation(
        (selector) => selector !== ":focus-visible" && matches(selector),
      );
      pause.focus();
      rerender(dock("paused"));
      expect(document.body).toHaveFocus();
    });
  });

  it("host: Stop on a paused take is disabled while a command is in flight", () => {
    render(
      <RecordDock
        seat="host"
        record={{ ...record, face: "paused", busy: true }}
        onStop={vi.fn()}
      />,
    );
    expect(screen.getByRole("button", { name: "Stop take" })).toBeGated();
  });

  it("guest: Mute is the 64 px primary, then Comment, Comments, Leave", () => {
    render(<RecordDock seat="guest" />);
    expect(names()).toEqual(["Mute", "Comment", "Comments", "Leave room"]);
    expect(screen.getByRole("button", { name: "Mute" })).toHaveClass(
      "sys-dock-btn--primary",
    );
  });

  it("producer: Comment is the primary; no Mute", () => {
    render(<RecordDock seat="producer" />);
    expect(names()).toEqual(["Comment", "Comments", "Leave room"]);
    expect(screen.getByRole("button", { name: "Comment" })).toHaveClass(
      "sys-dock-btn--primary",
    );
  });

  it("a muted guest sees Unmute pressed, and Mute calls back", async () => {
    const onMute = vi.fn();
    render(<RecordDock seat="guest" muted onMute={onMute} />);
    const button = screen.getByRole("button", { name: "Unmute" });
    await userEvent.click(button);
    expect(onMute).toHaveBeenCalledTimes(1);
  });

  it("counts unread comments in the name", () => {
    render(<RecordDock seat="guest" unreadNotes={3} />);
    expect(
      screen.getByRole("button", { name: "Comments, 3 unread" }),
    ).toBeInTheDocument();
  });

  it("a status line replaces the secondaries after Stop", () => {
    render(
      <RecordDock
        seat="guest"
        dock={{ kind: "status", text: "Saving · 64% · keep this page open" }}
      />,
    );
    expect(screen.getByText(/Saving · 64%/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Mute" })).toBeNull();
  });

  it("Done replaces Leave beside the status line", async () => {
    const onDone = vi.fn();
    render(
      <RecordDock
        seat="guest"
        dock={{
          kind: "done",
          text: "Saved to project. You can close this page.",
        }}
        onDone={onDone}
        onLeave={vi.fn()}
      />,
    );
    expect(screen.queryByRole("button", { name: "Leave room" })).toBeNull();
    expect(
      screen.getByRole("button", { name: "Comments" }),
    ).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Done" }));
    expect(onDone).toHaveBeenCalledOnce();
  });

  it("shows a lost take without a live region that mounts with its text", () => {
    const text = "Take 2 wasn't recorded on this device. Let Maya know.";
    render(<RecordDock seat="guest" dock={{ kind: "done", text }} />);
    expect(screen.getByText(text)).toBeInTheDocument();
    expect(screen.queryByRole("status")).toBeNull();
  });

  describe("a Leave with a warning", () => {
    afterEach(() => vi.useRealTimers());
    const warning = "Leaving stops recording here.";

    it("leaves on one press and shows the warning at rest", () => {
      const onLeave = vi.fn();
      render(
        <RecordDock
          seat="guest"
          dock={{ kind: "controls", leaveWarning: warning }}
          onLeave={onLeave}
        />,
      );
      const leave = screen.getByRole("button", { name: "Leave room" });
      expect(leave).not.toHaveAttribute("aria-disabled");
      expectTip(leave, warning);
      expect(leave).toHaveAccessibleDescription(warning);
      const note = document.getElementById(
        leave.getAttribute("aria-describedby") ?? "",
      );
      expect(note).toHaveAttribute("data-shown");
      act(() => leave.click());
      expect(onLeave).toHaveBeenCalledOnce();
    });

    it("reveals the warning on the first press and leaves on the second when asked to confirm", () => {
      vi.useFakeTimers();
      const onLeave = vi.fn();
      render(
        <RecordDock
          seat="guest"
          dock={{ kind: "controls", leaveWarning: warning, leaveConfirm: true }}
          onLeave={onLeave}
        />,
      );
      const leave = screen.getByRole("button", { name: "Leave room" });
      const note = document.getElementById(
        leave.getAttribute("aria-describedby") ?? "",
      );
      expect(leave).not.toHaveAttribute("aria-disabled");
      expect(leave).toHaveAccessibleDescription(warning);
      expect(note).not.toHaveAttribute("data-shown");
      act(() => leave.click());
      expect(onLeave).not.toHaveBeenCalled();
      expect(note).toHaveAttribute("data-shown");
      act(() => leave.click());
      expect(onLeave).toHaveBeenCalledOnce();
    });

    it("asks again once the warning has gone away", () => {
      vi.useFakeTimers();
      const onLeave = vi.fn();
      render(
        <RecordDock
          seat="guest"
          dock={{ kind: "controls", leaveWarning: warning, leaveConfirm: true }}
          onLeave={onLeave}
        />,
      );
      const leave = screen.getByRole("button", { name: "Leave room" });
      act(() => leave.click());
      act(() => {
        vi.advanceTimersByTime(6000);
      });
      act(() => leave.click());
      expect(onLeave).not.toHaveBeenCalled();
    });

    it("keeps the confirm window open until 5 s after the first press", () => {
      vi.useFakeTimers();
      const onLeave = vi.fn();
      render(
        <RecordDock
          seat="guest"
          dock={{ kind: "controls", leaveWarning: warning, leaveConfirm: true }}
          onLeave={onLeave}
        />,
      );
      const leave = screen.getByRole("button", { name: "Leave room" });
      act(() => leave.click());
      act(() => {
        vi.advanceTimersByTime(4900);
      });
      act(() => leave.click());
      expect(onLeave).toHaveBeenCalledOnce();
    });

    it("closes the confirm window once 5 s have passed", () => {
      vi.useFakeTimers();
      const onLeave = vi.fn();
      render(
        <RecordDock
          seat="guest"
          dock={{ kind: "controls", leaveWarning: warning, leaveConfirm: true }}
          onLeave={onLeave}
        />,
      );
      const leave = screen.getByRole("button", { name: "Leave room" });
      act(() => leave.click());
      act(() => {
        vi.advanceTimersByTime(5000);
      });
      act(() => leave.click());
      expect(onLeave).not.toHaveBeenCalled();
    });
  });

  describe("a held Leave", () => {
    afterEach(() => vi.useRealTimers());

    it("says why when pressed", () => {
      vi.useFakeTimers();
      const onLeave = vi.fn();
      render(
        <RecordDock
          seat="guest"
          dock={{
            kind: "controls",
            leaveHeld: "You can leave after this take.",
          }}
          onLeave={onLeave}
        />,
      );
      const leave = screen.getByRole("button", { name: "Leave room" });
      expect(leave).toHaveAttribute("aria-disabled", "true");
      expectTip(leave, "You can leave after this take.");
      const note = document.getElementById(
        leave.getAttribute("aria-describedby") ?? "",
      );
      expect(note).toHaveTextContent("You can leave after this take.");
      expect(note).not.toHaveAttribute("data-shown");
      act(() => leave.click());
      expect(onLeave).not.toHaveBeenCalled();
      expect(note).toHaveAttribute("data-shown");
      act(() => {
        vi.advanceTimersByTime(2000);
      });
      expect(note).not.toHaveAttribute("data-shown");
    });

    it("gives the reason as its description at rest", () => {
      render(
        <RecordDock
          seat="guest"
          dock={{ kind: "controls", leaveHeld: "Not yet." }}
        />,
      );
      const note = screen
        .getByRole("button", { name: "Leave room" })
        .getAttribute("aria-describedby");
      expect(document.getElementById(note ?? "")).toHaveTextContent("Not yet.");
    });

    it("holds Done for the same reason as Leave", () => {
      const onDone = vi.fn();
      render(
        <RecordDock
          seat="guest"
          dock={{
            kind: "done",
            text: "Saved to project. You can close this page.",
            leaveHeld: "Your recording is still finishing",
          }}
          onDone={onDone}
        />,
      );
      const done = screen.getByRole("button", { name: "Done" });
      expect(done).toHaveAttribute("aria-disabled", "true");
      expect(done).toHaveAccessibleDescription(
        "Your recording is still finishing",
      );
      expectTip(done, "Your recording is still finishing");
      act(() => done.click());
      expect(onDone).not.toHaveBeenCalled();
    });

    it("stays focusable", () => {
      render(
        <RecordDock
          seat="guest"
          dock={{ kind: "controls", leaveHeld: "Not yet." }}
        />,
      );
      expect(
        screen.getByRole("button", { name: "Leave room" }),
      ).not.toBeDisabled();
    });
  });

  describe("the spoken Leave line", () => {
    afterEach(() => vi.useRealTimers());
    const spoken = () =>
      document.querySelector('.sys-dock .sr-only[role="status"]');
    const held = "You can leave after this take.";
    const warning = "Leaving stops recording here.";

    it("speaks a held Leave's reason when it is pressed, and clears with the line", () => {
      vi.useFakeTimers();
      render(
        <RecordDock
          seat="guest"
          dock={{ kind: "controls", leaveHeld: held }}
        />,
      );
      expect(spoken()).toHaveTextContent("");
      act(() => screen.getByRole("button", { name: "Leave room" }).click());
      expect(spoken()).toHaveTextContent(held);
      act(() => {
        vi.advanceTimersByTime(2000);
      });
      expect(spoken()).toHaveTextContent("");
    });

    it("speaks the warning on a phone's first press, before the second press leaves", () => {
      vi.useFakeTimers();
      const onLeave = vi.fn();
      render(
        <RecordDock
          seat="guest"
          dock={{ kind: "controls", leaveWarning: warning, leaveConfirm: true }}
          onLeave={onLeave}
        />,
      );
      expect(spoken()).toHaveTextContent("");
      act(() => screen.getByRole("button", { name: "Leave room" }).click());
      expect(onLeave).not.toHaveBeenCalled();
      expect(spoken()).toHaveTextContent(warning);
    });

    it.each([
      ["a laptop", false],
      ["a phone", true],
    ])(
      "speaks the warning once when a held Leave opens, on %s",
      (_, leaveConfirm) => {
        vi.useFakeTimers();
        const onLeave = vi.fn();
        const { rerender } = render(
          <RecordDock
            seat="guest"
            dock={{ kind: "controls", leaveHeld: held }}
            onLeave={onLeave}
          />,
        );
        const status = spoken();
        expect(status).toHaveTextContent("");
        rerender(
          <RecordDock
            seat="guest"
            dock={{ kind: "controls", leaveWarning: warning, leaveConfirm }}
            onLeave={onLeave}
          />,
        );
        expect(spoken()).toBe(status);
        expect(status?.textContent).toBe(
          leaveConfirm ? `Leave is available. ${warning}` : warning,
        );
        if (leaveConfirm) {
          act(() => screen.getByRole("button", { name: "Leave room" }).click());
          expect(onLeave).not.toHaveBeenCalled();
          expect(spoken()).toBe(status);
          expect(status?.textContent).toBe(warning);
        }
      },
    );

    it("requires two enabled phone presses after the guest pressed held Leave", () => {
      vi.useFakeTimers();
      const onLeave = vi.fn();
      const { rerender } = render(
        <RecordDock
          seat="guest"
          dock={{ kind: "controls", leaveHeld: held }}
        />,
      );
      const leave = screen.getByRole("button", { name: "Leave room" });
      act(() => leave.click());
      expect(spoken()?.textContent).toBe(held);
      act(() => {
        vi.advanceTimersByTime(900);
      });
      rerender(
        <RecordDock
          seat="guest"
          dock={{ kind: "controls", leaveWarning: warning, leaveConfirm: true }}
          onLeave={onLeave}
        />,
      );

      const hint = document.querySelector(".sys-dock-hint");
      const warningAlreadyVisible = hint?.hasAttribute("data-shown");
      act(() => leave.click());
      expect(onLeave).not.toHaveBeenCalled();
      expect(warningAlreadyVisible).toBe(false);
      expect(hint).toHaveAttribute("data-shown");
      expect(spoken()?.textContent).toBe(warning);
      act(() => leave.click());
      expect(onLeave).toHaveBeenCalledTimes(1);
    });

    it("speaks the opening after a dock that had no Leave line became held, and clears it after 5 s", () => {
      vi.useFakeTimers();
      const { rerender } = render(<RecordDock seat="guest" />);
      rerender(
        <RecordDock
          seat="guest"
          dock={{ kind: "controls", leaveHeld: held }}
        />,
      );
      expect(spoken()).toHaveTextContent("");
      rerender(
        <RecordDock
          seat="guest"
          dock={{ kind: "controls", leaveWarning: warning }}
        />,
      );
      expect(spoken()).toHaveTextContent(warning);
      act(() => {
        vi.advanceTimersByTime(4900);
      });
      expect(spoken()).toHaveTextContent(warning);
      act(() => {
        vi.advanceTimersByTime(100);
      });
      expect(spoken()).toHaveTextContent("");
    });

    it("stops speaking the warning when Leave is held again", () => {
      const { rerender } = render(
        <RecordDock
          seat="guest"
          dock={{ kind: "controls", leaveHeld: held }}
        />,
      );
      rerender(
        <RecordDock
          seat="guest"
          dock={{ kind: "controls", leaveWarning: warning }}
        />,
      );
      rerender(
        <RecordDock
          seat="guest"
          dock={{ kind: "controls", leaveHeld: held }}
        />,
      );
      expect(spoken()).toHaveTextContent("");
    });

    it("stays quiet for a Leave that was open from the start", () => {
      render(
        <RecordDock
          seat="guest"
          dock={{ kind: "controls", leaveWarning: warning, leaveConfirm: true }}
        />,
      );
      expect(spoken()).toHaveTextContent("");
    });

    it("adds no status region to a dock with no Leave line", () => {
      render(<RecordDock seat="guest" />);
      expect(spoken()).toBeNull();
    });
  });

  it("hides Comment while the room waits, for every seat", () => {
    const { rerender } = render(
      <RecordDock seat="host" record={record} showComment={false} />,
    );
    expect(names()).toEqual(["Mute", "Record", "Comments", "More"]);
    rerender(<RecordDock seat="guest" showComment={false} />);
    expect(names()).toEqual(["Mute", "Comments", "Leave room"]);
    rerender(<RecordDock seat="producer" showComment={false} />);
    expect(names()).toEqual(["Comments", "Leave room"]);
  });

  it("a host seat without a record prop keeps the host controls but no Record or Pause", () => {
    render(<RecordDock seat="host" />);
    expect(names()).toEqual(["Mute", "Comment", "Comments", "More"]);
    expect(screen.queryByRole("button", { name: "Record" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Pause take" })).toBeNull();
  });

  describe("labelled phone dock", () => {
    const visibleWords = () =>
      [...document.querySelectorAll(".sys-dock-label")].map(
        (label) => label.textContent,
      );

    it("prints Mute, Comment and Leave under their discs, names unchanged", () => {
      render(<RecordDock seat="guest" labelled notes={false} />);
      expect(visibleWords()).toEqual(["Mute", "Comment", "Leave"]);
      expect(names()).toEqual(["Mute", "Comment", "Leave room"]);
      for (const label of document.querySelectorAll(".sys-dock-label")) {
        expect(label).toHaveAttribute("aria-hidden", "true");
        expect(label.closest("button")).not.toBeNull();
      }
      expect(document.querySelector(".sys-dock")).toHaveAttribute(
        "data-labelled",
      );
    });

    it("says Unmute when muted", () => {
      render(<RecordDock seat="guest" muted labelled notes={false} />);
      expect(visibleWords()).toEqual(["Unmute", "Comment", "Leave"]);
    });

    it("a producer's dock is Comment and Leave", () => {
      render(<RecordDock seat="producer" labelled notes={false} />);
      expect(visibleWords()).toEqual(["Comment", "Leave"]);
    });

    it("a held Leave keeps its word and its reason", () => {
      render(
        <RecordDock
          seat="guest"
          labelled
          notes={false}
          dock={{
            kind: "controls",
            leaveHeld: "You can leave after this take.",
          }}
        />,
      );
      const leave = screen.getByRole("button", { name: "Leave room" });
      expect(leave).toHaveAttribute("aria-disabled", "true");
      expect(leave).toHaveTextContent("Leave");
    });

    it("has no Comments toggle in controls, status or done mode", () => {
      const { rerender } = render(<RecordDock seat="guest" notes={false} />);
      const toggle = () => screen.queryByRole("button", { name: /^Comments/ });
      expect(toggle()).toBeNull();
      rerender(
        <RecordDock
          seat="guest"
          notes={false}
          dock={{ kind: "status", text: "Saving" }}
        />,
      );
      expect(toggle()).toBeNull();
      rerender(
        <RecordDock
          seat="guest"
          notes={false}
          dock={{ kind: "done", text: "Saved to project." }}
        />,
      );
      expect(toggle()).toBeNull();
      expect(screen.getByRole("button", { name: "Done" })).toBeVisible();
    });
  });

  describe("labelled host dock", () => {
    const visibleWords = () =>
      [...document.querySelectorAll(".sys-dock-label")].map(
        (label) => label.textContent,
      );
    const hintText = () =>
      document.querySelector(".sys-record-hint")?.textContent;

    it("idle: Mute, More under their discs and Record under the Record disc", () => {
      render(
        <RecordDock
          seat="host"
          record={record}
          labelled
          showComment={false}
          notes={false}
        />,
      );
      expect(visibleWords()).toEqual(["Mute", "More"]);
      expect(hintText()).toBe("Record");
    });

    it("live: Mute, Comment, Pause, More, with Hold to stop under the disc", () => {
      render(
        <RecordDock
          seat="host"
          record={{ ...record, face: "live" }}
          labelled
          notes={false}
        />,
      );
      expect(visibleWords()).toEqual(["Mute", "Comment", "Pause", "More"]);
      expect(hintText()).toBe("Hold to stop");
    });

    it("paused: Stop and Resume are worded, and Stop dims with its disc when busy", () => {
      render(
        <RecordDock
          seat="host"
          record={{ ...record, face: "paused", busy: true }}
          labelled
          notes={false}
        />,
      );
      expect(visibleWords()).toEqual(["Mute", "Comment", "Stop", "More"]);
      expect(hintText()).toBe("Resume");
      expect(screen.getByRole("button", { name: "Stop take" })).toBeGated();
    });

    it("keeps names unchanged and prints no Comments word", () => {
      render(<RecordDock seat="host" record={record} labelled />);
      expect(names()).toEqual([
        "Mute",
        "Comment",
        "Record",
        "Comments",
        "More",
      ]);
      expect(visibleWords()).not.toContain("Comments");
    });

    it("an unlabelled host dock prints no Record word and no Pause or More word", () => {
      render(<RecordDock seat="host" record={{ ...record, face: "live" }} />);
      expect(visibleWords()).toEqual([]);
      expect(hintText()).toBe("Hold to stop");
      cleanup();
      render(<RecordDock seat="host" record={record} />);
      expect(document.querySelector(".sys-record-hint")).toBeNull();
    });
  });

  describe("Record's visible reason", () => {
    const note = () => document.querySelector(".sys-dock-reason");
    const recordButton = () => screen.getByRole("button", { name: "Record" });

    it("prints an explicit reason and links the button to it", () => {
      render(
        <RecordDock
          seat="host"
          record={{ ...record, disabledReason: "Waiting for Ava to join" }}
          labelled
        />,
      );
      expect(note()).toHaveTextContent("Waiting for Ava to join");
      expect(recordButton()).toBeGated();
      expect(recordButton()).toHaveAttribute("aria-describedby", note()?.id);
    });

    it("prints it in an unlabelled dock too", () => {
      render(
        <RecordDock
          seat="host"
          record={{ ...record, disabledReason: "Waiting for Ava to join" }}
        />,
      );
      expect(note()).toHaveTextContent("Waiting for Ava to join");
    });

    it("prints and announces the busy reason until the command settles", () => {
      const { rerender } = render(<RecordDock seat="host" record={record} />);
      const status = screen.getByRole("status");
      expect(status).toBeEmptyDOMElement();

      rerender(
        <RecordDock seat="host" record={{ ...record, busy: true }} labelled />,
      );
      expect(note()).toBeVisible();
      expect(status).toHaveTextContent(
        "Wait for the current action to finish.",
      );
      expect(recordButton()).toBeGated();
      expect(recordButton()).toHaveAccessibleDescription(
        "Wait for the current action to finish.",
      );

      rerender(<RecordDock seat="host" record={record} />);
      expect(note()).toBeNull();
      expect(status).toBeEmptyDOMElement();
      expect(recordButton()).toBeEnabled();
      expect(recordButton()).not.toHaveAttribute("aria-describedby");
    });

    it("shares the busy reason between Resume and Stop in a paused take", async () => {
      const onStop = vi.fn();
      const paused = { ...record, face: "paused" as const };
      const { rerender } = render(
        <RecordDock
          seat="host"
          record={{ ...paused, busy: true }}
          onStop={onStop}
          labelled
        />,
      );
      const resume = screen.getByRole("button", { name: "Resume recording" });
      const stop = screen.getByRole("button", { name: "Stop take" });
      for (const button of [resume, stop]) {
        expect(button).toBeGated();
        expect(button).toHaveAttribute("aria-describedby", note()?.id);
        expect(button).toHaveAccessibleDescription(
          "Wait for the current action to finish.",
        );
      }
      await userEvent.click(stop);
      expect(onStop).not.toHaveBeenCalled();

      rerender(<RecordDock seat="host" record={paused} onStop={onStop} />);
      expect(resume).toBeEnabled();
      expect(stop).toBeEnabled();
      expect(stop).not.toHaveAccessibleDescription(
        "Wait for the current action to finish.",
      );
      await userEvent.click(stop);
      expect(onStop).toHaveBeenCalledOnce();
    });

    it("shows the explicit reason when busy too", () => {
      render(
        <RecordDock
          seat="host"
          record={{ ...record, busy: true, disabledReason: "Waiting for Ava" }}
        />,
      );
      expect(note()).toHaveTextContent("Waiting for Ava");
    });

    it("drops the note and the id when the reason clears", () => {
      const { rerender } = render(
        <RecordDock
          seat="host"
          record={{ ...record, disabledReason: "Waiting for Ava" }}
        />,
      );
      rerender(<RecordDock seat="host" record={record} />);
      expect(note()).toBeNull();
      expect(recordButton()).not.toHaveAttribute("aria-describedby");
    });
  });

  it("an unlabelled dock keeps its Comments toggle and prints no words", () => {
    render(<RecordDock seat="host" record={record} />);
    expect(
      screen.getByRole("button", { name: "Comments" }),
    ).toBeInTheDocument();
    expect(document.querySelector(".sys-dock-label")).toBeNull();
    expect(document.querySelector(".sys-dock")).not.toHaveAttribute(
      "data-labelled",
    );
  });
});

setProjectAnnotations(preview);

const {
  GuestSaved,
  GuestLeaveHeld,
  GuestLeaveAfterHostGone,
  GuestPhoneLabelled,
  ProducerPhoneLabelled,
} = composeStories(stories);

async function runStory(story: object) {
  const Story = story as ComponentType & {
    args: object;
    play?: (context: object) => unknown;
  };
  for (const arg of Object.values(Story.args))
    (arg as { mockClear?: () => void } | undefined)?.mockClear?.();
  const { container } = render(<Story />);
  await Story.play?.({ canvasElement: container, args: Story.args });
  return container;
}

const buttonNames = (root: HTMLElement) =>
  within(root)
    .getAllByRole("button")
    .map((button) => button.getAttribute("aria-label") ?? button.textContent);

describe("RecordDock stories", () => {
  it("swaps Leave room for Done once saved", async () => {
    const canvasElement = await runStory(GuestSaved);
    const canvas = within(canvasElement);
    expect(canvas.getByRole("button", { name: "Done" })).toBeInTheDocument();
    expect(canvas.queryByRole("button", { name: "Leave room" })).toBeNull();
  });

  it("holds Leave room during a take and says why", async () => {
    const canvasElement = await runStory(GuestLeaveHeld);
    const leave = within(canvasElement).getByRole("button", {
      name: "Leave room",
    });
    expect(leave).toHaveAttribute("aria-disabled", "true");
    expect(
      within(canvasElement).getByText("You can leave after this take.", {
        selector: ".sys-dock-hint",
      }),
    ).toBeVisible();
    expect(within(canvasElement).getByRole("status")).toHaveTextContent(
      "You can leave after this take.",
    );
  });

  it("lets a guest leave after the host has gone", async () => {
    const canvasElement = await runStory(GuestLeaveAfterHostGone);
    const leave = within(canvasElement).getByRole("button", {
      name: "Leave room",
    });
    expect(leave).not.toHaveAttribute("aria-disabled");
    expect(
      within(canvasElement).getByText(
        /^Leaving stops recording on this device/,
      ),
    ).toBeVisible();
  });

  it("labels the guest verbs on a phone", async () => {
    const canvasElement = await runStory(GuestPhoneLabelled);
    expect(buttonNames(canvasElement)).toEqual([
      "Mute",
      "Comment",
      "Leave room",
    ]);
    expect(within(canvasElement).getByText("Leave")).toBeVisible();
  });

  it("keeps two verbs for a phone producer", async () => {
    const canvasElement = await runStory(ProducerPhoneLabelled);
    expect(buttonNames(canvasElement)).toEqual(["Comment", "Leave room"]);
  });
});
