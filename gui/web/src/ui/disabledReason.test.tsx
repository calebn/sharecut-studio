import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { type ReactNode, useRef } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { registerDawCommands } from "../commands/register";
import { useDawStore } from "../state/dawStore";
import { DawProvider } from "../state/store";
import { ActionBar } from "../system/ActionBar";
import { RecordDock } from "../system/RecordDock";
import { expectNoA11yViolations } from "../test/a11y";
import { minimalProject } from "../test/fixtures";
import { bubble, withTooltips } from "../test/tooltip";
import { UNAVAILABLE_REASON } from "../utils/disabledReason";
import { Button } from "./Button";
import { CommandButton } from "./CommandButton";
import {
  BUSY_REASON,
  gateProps,
  isUnavailable,
  unavailableReason,
  useDisabledReasonNote,
} from "./disabledReason";
import { ToggleButton } from "./ToggleButton";

function Gated({ reason }: { reason: string | null | undefined }) {
  const { note, describedBy } = useDisabledReasonNote(reason);
  return (
    <div>
      {note}
      <Button disabledReason={reason ?? undefined} {...describedBy}>
        Cancel
      </Button>
    </div>
  );
}

describe("useDisabledReasonNote", () => {
  it("shows the reason as text and describes the control with it", async () => {
    const { container } = render(<Gated reason="Wait for the job to start." />);
    const note = screen.getByText("Wait for the job to start.");
    expect(note).toBeVisible();
    expect(screen.getByRole("button", { name: "Cancel" })).toHaveAttribute(
      "aria-describedby",
      note.id,
    );
    await expectNoA11yViolations(container);
  });

  it.each([null, undefined])("renders nothing for %s", (reason) => {
    const { container } = render(<Gated reason={reason} />);
    expect(container.querySelector(".export-dialog-note")).toBeNull();
    expect(screen.getByRole("button", { name: "Cancel" })).not.toHaveAttribute(
      "aria-describedby",
    );
  });

  it("uses the unavailable text for a blank reason, like the title does", () => {
    render(<Gated reason="  " />);
    expect(screen.getByText(UNAVAILABLE_REASON)).toBeVisible();
  });

  it("gives each note its own id", () => {
    render(
      <>
        <Gated reason="One." />
        <Gated reason="Two." />
      </>,
    );
    expect(screen.getByText("One.").id).not.toBe(screen.getByText("Two.").id);
  });
});

describe("unavailableReason and isUnavailable", () => {
  it.each([
    [null, undefined, false],
    [undefined, undefined, false],
    ["", UNAVAILABLE_REASON, true],
    ["   ", UNAVAILABLE_REASON, true],
    ["Wait for the job.", "Wait for the job.", true],
  ])("normalizes %j to %j (unavailable=%s)", (input, expected, unavailable) => {
    expect(unavailableReason(input)).toBe(expected);
    expect(isUnavailable(input)).toBe(unavailable);
    expect(gateProps(input, {})).toEqual(
      expected === undefined
        ? { onKeyDown: expect.any(Function) }
        : {
            "aria-disabled": true,
            onClick: expect.any(Function),
            onMouseDown: expect.any(Function),
            "data-tip": expected,
            "aria-describedby": expect.any(String),
          },
    );
  });
});

const REASON = "Pick a clip first.";

type Case = {
  name: string;
  reason?: string;
  draw: (reason: string | undefined, act: () => void) => ReactNode;
  acted?: () => boolean;
};

function Floating({ reason, act }: { reason?: string; act: () => void }) {
  const anchor = useRef<HTMLDivElement>(null);
  return (
    <div ref={anchor}>
      <ActionBar
        placement={{ form: "floating", anchorRef: anchor }}
        items={[{ id: "copy", disabledReason: reason }]}
        onVerb={act}
      />
    </div>
  );
}

const played = () => useDawStore.getState().isPlaying;

const command = (bare: boolean) => (reason?: string, act?: () => void) => (
  <DawProvider projectPath="/tmp/p.json" initialProject={minimalProject()}>
    <CommandButton
      bare={bare}
      commandId="transport.togglePlay"
      disabledReason={reason}
      onClick={act}
    >
      Play
    </CommandButton>
  </DawProvider>
);

const CASES: [string, Case][] = [
  [
    "Button",
    {
      name: "Go",
      draw: (reason, act) => (
        <Button disabledReason={reason} onClick={act} onDoubleClick={act}>
          Go
        </Button>
      ),
    },
  ],
  [
    "ToggleButton",
    {
      name: "Loop",
      draw: (reason, act) => (
        <ToggleButton
          pressed={false}
          disabledReason={reason}
          onClick={act}
          onDoubleClick={act}
        >
          Loop
        </ToggleButton>
      ),
    },
  ],
  ["CommandButton", { name: "Play", draw: command(false), acted: played }],
  ["bare CommandButton", { name: "Play", draw: command(true), acted: played }],
  ...(["inline", "dock"] as const).map((form): [string, Case] => [
    `ActionBar ${form}`,
    {
      name: "Copy",
      draw: (reason, act) => (
        <ActionBar
          placement={{ form }}
          items={[{ id: "copy", disabledReason: reason }]}
          onVerb={act}
        />
      ),
    },
  ]),
  [
    "ActionBar floating",
    {
      name: "Copy",
      draw: (reason, act) => <Floating reason={reason} act={act} />,
    },
  ],
  [
    "ActionBar primary",
    {
      name: "Apply",
      draw: (reason, act) => (
        <ActionBar
          placement={{ form: "inline" }}
          items={[]}
          primary={{ id: "copy", label: "Apply", disabledReason: reason }}
          onVerb={act}
        />
      ),
    },
  ],
  [
    "ActionBar split chevron",
    {
      name: "Copy options",
      draw: (reason, act) => (
        <ActionBar
          placement={{ form: "inline" }}
          items={[
            {
              id: "copy",
              disabledReason: reason,
              split: { label: "Copy options", content: <p>Options</p> },
            },
          ]}
          onVerb={act}
        />
      ),
      acted: () => screen.queryByText("Options") !== null,
    },
  ],
  [
    "RecordDock Stop",
    {
      name: "Stop take",
      reason: BUSY_REASON,
      draw: (reason, act) => (
        <RecordDock
          seat="host"
          record={{
            face: "paused",
            busy: reason !== undefined,
            onStart: () => undefined,
            onStop: () => undefined,
          }}
          onStop={act}
        />
      ),
    },
  ],
];

describe("a gated control", () => {
  withTooltips();
  beforeEach(() => {
    registerDawCommands();
    useDawStore.getState().hydrate("/tmp/p.json", minimalProject());
    useDawStore.getState().setIsPlaying(false);
  });

  it.each(CASES)(
    "%s takes Tab focus, shows why, and nothing presses it",
    async (_, { name, reason = REASON, draw, acted }) => {
      const user = userEvent.setup();
      const act = vi.fn();
      const parent = vi.fn();
      const did = () => acted?.() ?? act.mock.calls.length > 0;
      const tree = (why?: string) => (
        <div role="presentation" onClick={parent}>
          {draw(why, act)}
        </div>
      );
      const view = render(tree(reason));
      const control = screen.getByRole("button", { name });
      for (let i = 0; i < 12 && document.activeElement !== control; i++) {
        await user.tab();
      }
      expect(control).toHaveFocus();
      expect(control).toBeGated(reason);
      expect(bubble()).toHaveTextContent(reason);

      await user.keyboard("{Enter}");
      await user.keyboard(" ");
      await user.click(control);
      await user.dblClick(control);
      expect(did()).toBe(false);
      expect(act).not.toHaveBeenCalled();
      expect(parent).not.toHaveBeenCalled();

      view.rerender(tree(undefined));
      expect(screen.getByRole("button", { name })).toBe(control);
      expect(control).not.toHaveAttribute("aria-disabled");
      await user.click(control);
      expect(did() || act.mock.calls.length > 0).toBe(true);
    },
  );

  it.each(CASES)(
    "%s refuses a repeat Enter while it is on",
    (_, { name, draw }) => {
      render(<>{draw(undefined, vi.fn())}</>);
      const control = screen.getByRole("button", { name });
      const key = { key: "Enter" };
      expect(fireEvent.keyDown(control, { ...key, repeat: true })).toBe(false);
      expect(fireEvent.keyDown(control, { ...key, repeat: false })).toBe(true);
    },
  );

  it("a gated submit never submits, by press or from a field", async () => {
    const user = userEvent.setup();
    const submit = vi.fn();
    const tree = (reason?: string) => (
      <form
        onSubmit={(event) => {
          event.preventDefault();
          submit();
        }}
      >
        <input aria-label="Name" />
        <Button type="submit" disabledReason={reason}>
          Save
        </Button>
      </form>
    );
    const view = render(tree("Add a name to save."));
    const save = screen.getByRole("button", { name: "Save" });
    await user.tab();
    await user.tab();
    expect(save).toHaveFocus();

    await user.keyboard("{Enter}");
    await user.keyboard(" ");
    await user.click(save);
    await user.type(screen.getByRole("textbox"), "a{Enter}");
    expect(submit).not.toHaveBeenCalled();

    view.rerender(tree(undefined));
    await user.type(screen.getByRole("textbox"), "{Enter}");
    expect(submit).toHaveBeenCalledOnce();
  });
});
