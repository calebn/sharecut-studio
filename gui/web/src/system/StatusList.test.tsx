import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { describe, expect, it, vi } from "vitest";
import preview from "../../.storybook/preview";
import { at, first } from "../test/at";
import { StatusList } from "./StatusList";
import * as storyModule from "./StatusList.stories";
import { StatusRow } from "./StatusRow";

describe("StatusList", () => {
  it("is a named list with one item per row", () => {
    render(
      <StatusList label="Getting ready">
        <StatusRow state="done" title="Add audio" />
        <StatusRow state="running" title="Transcribe" progress={0.5} />
        <StatusRow state="queued" title="Clean and level" />
      </StatusList>,
    );
    const list = screen.getByRole("list", { name: "Getting ready" });
    expect(within(list).getAllByRole("listitem")).toHaveLength(3);
  });

  it("skips children that are false or null", () => {
    render(
      <StatusList label="Getting ready">
        {false}
        {null}
        <StatusRow state="done" title="Add audio" />
      </StatusList>,
    );
    expect(screen.getAllByRole("listitem")).toHaveLength(1);
  });

  it("skips 0 and empty-string children as well", () => {
    render(
      <StatusList label="Getting ready">
        {0}
        {""}
        <StatusRow state="done" title="Add audio" />
      </StatusList>,
    );
    expect(screen.getAllByRole("listitem")).toHaveLength(1);
  });

  it("names each row's state in text, not colour alone", () => {
    render(
      <StatusList label="Getting ready">
        <StatusRow state="needs-you" title="Line up tracks" />
        <StatusRow state="failed" title="Transcribe" />
      </StatusList>,
    );
    const items = screen.getAllByRole("listitem");
    const needs = first(items);
    const failed = at(items, 1);
    expect(within(needs).getByText("Needs you")).toBeInTheDocument();
    expect(within(failed).getByText("Failed")).toBeInTheDocument();
  });

  it("keeps the one action of a row as the only button of its item", async () => {
    const onAction = vi.fn();
    render(
      <StatusList label="Getting ready">
        <StatusRow
          state="failed"
          title="Transcribe"
          action={{ label: "Try again", onAction }}
        />
      </StatusList>,
    );
    const item = screen.getByRole("listitem");
    expect(within(item).getAllByRole("button")).toHaveLength(1);
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(onAction).toHaveBeenCalledOnce();
  });

  it("nests a list inside an expanded row", async () => {
    function Demo() {
      const [open, setOpen] = useState(false);
      return (
        <StatusList label="Getting ready">
          <StatusRow
            state="running"
            title="Transcribe"
            expanded={open}
            onToggle={() => setOpen(!open)}
          >
            <StatusList label="Transcribe tracks">
              <StatusRow state="done" title="Maya" density="inline" />
              <StatusRow state="running" title="Rosa" density="inline" />
            </StatusList>
          </StatusRow>
          <StatusRow state="queued" title="Clean and level" />
        </StatusList>
      );
    }
    render(<Demo />);
    expect(screen.getAllByRole("list")).toHaveLength(1);
    const toggle = screen.getByRole("button", { name: /Transcribe/ });
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    await userEvent.click(toggle);
    expect(toggle).toHaveAttribute("aria-expanded", "true");
    const inner = screen.getByRole("list", { name: "Transcribe tracks" });
    expect(within(inner).getAllByRole("listitem")).toHaveLength(2);
    expect(screen.getAllByRole("list")).toHaveLength(2);
  });
});

describe("StatusList as a roving nav", () => {
  function Rail({ initial = "b" }: { initial?: string }) {
    const [open, setOpen] = useState(initial);
    const rows = [
      ["a", "Episode file", "Exported 2 h ago"],
      ["b", "Chapters", "5 chapters"],
      ["c", "Clips", "1 idea to decide"],
    ] as const;
    return (
      <>
        <button type="button">Before</button>
        <StatusList label="Deliver outputs" as="nav" roving={{ openKey: open }}>
          {rows.map(([id, title, detail]) => (
            <StatusRow
              key={id}
              state="done"
              title={title}
              detail={detail}
              current={open === id}
              onOpen={() => setOpen(id)}
              action={{
                label: `Verb ${id}`,
                onAction: () => {},
                tabIndex: open === id ? 0 : -1,
              }}
            />
          ))}
        </StatusList>
        <button type="button" onClick={() => setOpen("a")}>
          After
        </button>
      </>
    );
  }
  const control = (name: RegExp) => screen.getByRole("button", { name });

  it("names the nav, not the list", () => {
    render(<Rail />);
    const nav = screen.getByRole("navigation", { name: "Deliver outputs" });
    const list = within(nav).getByRole("list");
    expect(list).not.toHaveAttribute("aria-label");
  });

  it("moves with the arrows, Home and End between row controls, past the verbs", async () => {
    render(<Rail />);
    control(/^Chapters/).focus();
    await userEvent.keyboard("{ArrowDown}");
    expect(control(/^Clips/)).toHaveFocus();
    await userEvent.keyboard("{ArrowDown}");
    expect(control(/^Clips/)).toHaveFocus();
    await userEvent.keyboard("{Home}");
    expect(control(/^Episode file/)).toHaveFocus();
    await userEvent.keyboard("{End}");
    expect(control(/^Clips/)).toHaveFocus();
    await userEvent.keyboard("{ArrowUp}");
    expect(control(/^Chapters/)).toHaveFocus();
    screen.getByRole("button", { name: "Verb b" }).focus();
    await userEvent.keyboard("{ArrowUp}");
    expect(control(/^Episode file/)).toHaveFocus();
  });

  it("tabs to the current row and its verb only", async () => {
    render(<Rail />);
    screen.getByRole("button", { name: "Before" }).focus();
    await userEvent.tab();
    expect(control(/^Chapters/)).toHaveFocus();
    await userEvent.tab();
    expect(screen.getByRole("button", { name: "Verb b" })).toHaveFocus();
    await userEvent.tab();
    expect(screen.getByRole("button", { name: "After" })).toHaveFocus();
  });

  it("moves the verb's tab stop with the row the arrows reach (#6510 DA-02)", async () => {
    render(<Rail />);
    control(/^Chapters/).focus();
    await userEvent.keyboard("{ArrowDown}");
    await userEvent.tab();
    expect(screen.getByRole("button", { name: "Verb c" })).toHaveFocus();
    expect(screen.getByRole("button", { name: "Verb b" })).toHaveAttribute(
      "tabindex",
      "-1",
    );
  });

  it("reaches the first row's verb when no row is open (#6510 DA-02)", async () => {
    function Landing() {
      return (
        <>
          <button type="button">Before</button>
          <StatusList
            label="Deliver outputs"
            as="nav"
            roving={{ openKey: null }}
          >
            {(["a", "b"] as const).map((id) => (
              <StatusRow
                key={id}
                state="done"
                title={`Row ${id}`}
                onOpen={() => {}}
                action={{
                  label: `Verb ${id}`,
                  onAction: () => {},
                  tabIndex: -1,
                }}
              />
            ))}
          </StatusList>
        </>
      );
    }
    render(<Landing />);
    screen.getByRole("button", { name: "Before" }).focus();
    await userEvent.tab();
    expect(control(/^Row a/)).toHaveFocus();
    await userEvent.tab();
    expect(screen.getByRole("button", { name: "Verb a" })).toHaveFocus();
  });

  it("gives a verb that mounts while focus is inside its row's stop (#6510 DA-02)", async () => {
    function Late() {
      const [shown, setShown] = useState(false);
      return (
        <StatusList label="Deliver outputs" as="nav" roving={{ openKey: "a" }}>
          {(["a", "b"] as const).map((id) => (
            <StatusRow
              key={id}
              state="done"
              title={`Row ${id}`}
              current={id === "a"}
              onOpen={() => setShown(true)}
              action={
                id === "a" || shown
                  ? {
                      label: `Verb ${id}`,
                      onAction: () => {},
                      tabIndex: id === "a" ? 0 : -1,
                    }
                  : undefined
              }
            />
          ))}
        </StatusList>
      );
    }
    render(<Late />);
    control(/^Row a/).focus();
    await userEvent.keyboard("{ArrowDown}");
    expect(control(/^Row b/)).toHaveFocus();
    await userEvent.keyboard("{Enter}");
    expect(screen.getByRole("button", { name: "Verb b" })).toHaveAttribute(
      "tabindex",
      "0",
    );
    expect(screen.getByRole("button", { name: "Verb a" })).toHaveAttribute(
      "tabindex",
      "-1",
    );
  });

  it("hands the tab stop back to the open row when focus leaves", async () => {
    render(<Rail />);
    control(/^Chapters/).focus();
    await userEvent.keyboard("{End}");
    expect(control(/^Clips/)).toHaveAttribute("tabindex", "0");
    expect(control(/^Chapters/)).toHaveAttribute("tabindex", "-1");
    // The open row's verb no longer holds a stop of its own, so one step leaves.
    await userEvent.tab({ shift: true });
    expect(screen.getByRole("button", { name: "Before" })).toHaveFocus();
    expect(control(/^Chapters/)).toHaveAttribute("tabindex", "0");
    expect(control(/^Clips/)).toHaveAttribute("tabindex", "-1");
  });

  it("follows an open that changes from outside", async () => {
    render(<Rail />);
    await userEvent.click(screen.getByRole("button", { name: "After" }));
    expect(control(/^Episode file/)).toHaveAttribute("tabindex", "0");
    expect(
      screen
        .getAllByRole("button")
        .filter((b) => b.hasAttribute("data-row-control"))
        .map((b) => b.tabIndex),
    ).toEqual([0, -1, -1]);
  });

  it("rescues focus to a row control when the focused verb goes away", async () => {
    function Gone() {
      const [verb, setVerb] = useState(true);
      return (
        <StatusList label="Deliver outputs" as="nav" roving={{ openKey: "a" }}>
          <StatusRow
            state="done"
            title="Clips"
            current
            onOpen={() => {}}
            action={
              verb
                ? { label: "Find clips", onAction: () => setVerb(false) }
                : undefined
            }
          />
        </StatusList>
      );
    }
    render(<Gone />);
    await userEvent.click(screen.getByRole("button", { name: "Find clips" }));
    expect(screen.getByRole("button", { name: "Clips" })).toHaveFocus();
  });

  it("leaves a plain list as it was", () => {
    render(
      <StatusList label="Getting ready">
        <StatusRow state="done" title="Add audio" />
      </StatusList>,
    );
    expect(screen.queryByRole("navigation")).toBeNull();
    expect(screen.getByRole("list", { name: "Getting ready" })).toBeVisible();
  });
});

setProjectAnnotations(preview);
const composed = composeStories({
  ...storyModule,
  Rail: { ...storyModule.Rail, play: undefined },
});

async function runStory(Story: {
  run: (options: { canvasElement: HTMLElement }) => Promise<void>;
}) {
  const canvasElement = document.body.appendChild(
    document.createElement("div"),
  );
  await Story.run({ canvasElement });
  return canvasElement;
}

describe("StatusList Deliver rail", () => {
  it("names each row control, roves to it and opens it", async () => {
    const canvas = within(await runStory(composed.Rail));
    const nav = canvas.getByRole("navigation", { name: "Deliver outputs" });
    const episode = within(nav).getByRole("button", {
      name: /^Episode file\s*,\s+Exported 2 h ago$/,
    });
    expect(episode).toHaveAttribute("aria-current", "true");
    episode.focus();
    await userEvent.keyboard("{End}");
    expect(within(nav).getByRole("button", { name: /^Clips/ })).toHaveFocus();
    await userEvent.keyboard("{ArrowUp}");
    const listen = within(nav).getByRole("button", { name: /^Listen link/ });
    expect(listen).toHaveFocus();
    expect(within(nav).getByText("Next")).toBeVisible();
    expect(listen).toHaveAccessibleDescription(", suggested next");
    await userEvent.keyboard("{Enter}");
    expect(listen).toHaveAttribute("aria-current", "true");
    expect(episode).not.toHaveAttribute("aria-current");
  });
});
