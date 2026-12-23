import { act, fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { SystemIcon } from "../../system/SystemIcon";
import { first, at as indexAt } from "../../test/at";
import { LearnedWords } from "./LearnedWords";
import { PrepareView, type PrepareViewProps } from "./PrepareView";
import { prepareAnnouncement } from "./prepareAnnouncement";
import {
  FAILURE,
  IMPORTING_TAKES,
  NAMED_TAKES,
  ROWS,
  SECOND_SESSION,
  session,
  TAKES_WITH_NEW,
} from "./prepareFixture";
import type { SourceActions } from "./prepareTypes";

const actions: SourceActions = {
  onName: vi.fn(),
  onRemove: vi.fn(),
  onHear: vi.fn(),
  onSplit: vi.fn(),
  onCancelSplit: vi.fn(),
  onRetry: vi.fn(),
  onDetails: vi.fn(),
  onReplace: vi.fn(),
  onMerge: vi.fn(),
  onMove: vi.fn(),
  onReorder: vi.fn(),
  onDropAudio: vi.fn(),
};

function props(over: Partial<PrepareViewProps> = {}): PrepareViewProps {
  return {
    phase: "transcribing",
    sessions: [session({ status: "running", progress: 0.4 })],
    rows: ROWS.running,
    readySummary: "Getting ready: 2 of 3 done",
    cleanup: { tight: "medium", loudness: "podcast" },
    handoff: {
      label: "Review suggestions",
      stage: "review",
      disabledReason: "Still getting ready.",
    },
    sourceActions: actions,
    onCleanup: vi.fn(),
    onImport: vi.fn(),
    onRecord: vi.fn(),
    onAdvanced: vi.fn(),
    onRowAction: vi.fn(),
    onHandoff: vi.fn(),
    ...over,
  };
}

/** The stage is this wide, in CSS px (jsdom has no layout, so it reads 0 and the wide layout stands). */
function atWidth(width: number) {
  vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockReturnValue({
    width,
    height: 800,
    top: 0,
    left: 0,
    right: width,
    bottom: 800,
    x: 0,
    y: 0,
    toJSON: () => ({}),
  });
}
const PHONE_WIDTH = 360;
const SUMMARY = /Getting ready: 2 of 3 done/;

afterEach(() => {
  vi.restoreAllMocks();
});

function live(container: HTMLElement): string {
  return (
    container.querySelector(".sys-prepare > p[role='status']")?.textContent ??
    ""
  );
}

const DONE: Partial<PrepareViewProps> = {
  phase: "done",
  rows: ROWS.done,
  sessions: [session({ status: "done" })],
  handoff: { label: "Review 14 suggestions", stage: "review" },
};

describe("PrepareView selected-run summary state", () => {
  const omitted = [
    { id: "add", state: "done", title: "Add audio" },
    {
      id: "transcribe",
      state: "queued",
      title: "Transcribe",
      detail: "Not run this time",
      runDisposition: "omitted",
    },
    {
      id: "align",
      state: "queued",
      title: "Line up tracks",
      detail: "Not run this time",
      runDisposition: "omitted",
    },
  ] as const;

  it("announces selected completion globally while omitted rows remain neutral", () => {
    atWidth(PHONE_WIDTH);
    const { container } = render(
      <PrepareView
        {...props({
          phase: "done",
          rows: omitted,
          readySummary: "Getting ready: selected work finished",
        })}
      />,
    );
    expect(
      screen.getByRole("button", {
        name: /^Done.*Getting ready: selected work finished$/,
      }),
    ).toBeInTheDocument();
    const transcribe = within(
      container.querySelector(".sys-prepare-ready")! as HTMLElement,
    )
      .getByText("Transcribe")
      .closest(".sys-status")!;
    expect(transcribe.querySelector(".sr-only")).toHaveTextContent("Not yet");
  });

  it("announces stopped processing globally without inventing a failed operation", () => {
    atWidth(PHONE_WIDTH);
    render(
      <PrepareView
        {...props({
          phase: "failed",
          rows: omitted.map((row) => ({ ...row, runDisposition: undefined })),
          readySummary: "Getting ready: processing stopped",
          failure: { step: "Processing", cause: "The run was stopped." },
        })}
      />,
    );
    expect(
      screen.getByRole("button", {
        name: /^Failed.*Getting ready: processing stopped$/,
      }),
    ).toBeInTheDocument();
  });

  it("keeps live skipped rows without terminal disposition globally unsettled", () => {
    atWidth(PHONE_WIDTH);
    render(
      <PrepareView
        {...props({
          phase: "transcribing",
          rows: omitted.map((row) => ({ ...row, runDisposition: undefined })),
          readySummary: "Getting ready: current work",
        })}
      />,
    );
    expect(
      screen.getByRole("button", {
        name: /^Not yet.*Getting ready: current work$/,
      }),
    ).toBeInTheDocument();
  });

  it.each(["new-audio", "checking", "transcribing"] as const)(
    "does not borrow old omitted completion during %s",
    (phase) => {
      atWidth(PHONE_WIDTH);
      render(
        <PrepareView
          {...props({
            phase,
            rows: omitted,
            readySummary: "Getting ready: current work",
          })}
        />,
      );
      expect(
        screen.getByRole("button", {
          name: /^Not yet.*Getting ready: current work$/,
        }),
      ).toBeInTheDocument();
    },
  );

  it.each(["needs-you", "running", "failed"] as const)(
    "preserves %s row feedback ahead of selected completion",
    (state) => {
      atWidth(PHONE_WIDTH);
      const label =
        state === "needs-you"
          ? "Needs you"
          : state === "running"
            ? "Running"
            : "Failed";
      render(
        <PrepareView
          {...props({
            phase: "done",
            rows: [
              ...omitted,
              { id: "clean", state, title: "Clean and level" },
            ],
            readySummary: "Getting ready: current work",
          })}
        />,
      );
      expect(
        screen.getByRole("button", {
          name: new RegExp(`^${label}.*Getting ready: current work$`),
        }),
      ).toBeInTheDocument();
    },
  );
});

describe("PrepareView structure", () => {
  it("is a stage: h2 sections in one order, no h1 and no main", () => {
    const { container } = render(<PrepareView {...props()} />);
    expect(container.querySelector("h1, main")).toBeNull();
    expect(
      screen.getAllByRole("heading", { level: 2 }).map((h) => h.textContent),
    ).toEqual(["Sources", "Getting ready", "Help the transcriber"]);
    expect(
      screen.getByRole("heading", { level: 3, name: "Cleanup" }),
    ).toBeVisible();
  });

  it("keeps one DOM order: Sources, Getting ready, Help, Cleanup, then the hand-off", () => {
    render(<PrepareView {...props()} />);
    const order = [
      screen.getByRole("heading", { name: "Sources" }),
      screen.getByRole("heading", { name: "Getting ready" }),
      screen.getByRole("heading", { name: "Help the transcriber" }),
      screen.getByRole("heading", { name: "Cleanup" }),
      screen.getByRole("button", { name: /Review suggestions/ }),
    ];
    for (let at = 1; at < order.length; at += 1) {
      expect(
        indexAt(order, at - 1).compareDocumentPosition(indexAt(order, at)) &
          Node.DOCUMENT_POSITION_FOLLOWING,
      ).toBeTruthy();
    }
  });

  it("tabs through the stage in DOM order", async () => {
    const user = userEvent.setup();
    render(<PrepareView {...props({ rows: ROWS.queued })} />);
    const seen: string[] = [];
    for (let step = 0; step < 40; step += 1) {
      await user.tab();
      const name = document.activeElement?.textContent ?? "";
      seen.push(name);
      if (/Review suggestions/.test(name)) break;
    }
    const at = (pattern: RegExp) =>
      seen.findIndex((name) => pattern.test(name));
    expect(at(/Add audio|Import audio/)).toBeLessThan(at(/Advanced/));
    expect(at(/Advanced/)).toBeLessThan(at(/Light/));
    expect(at(/Light/)).toBeLessThan(at(/Podcast/));
    expect(at(/Podcast/)).toBeLessThan(at(/Review suggestions/));
  });

  it("shows only the two large tiles when empty", () => {
    render(
      <PrepareView {...props({ phase: "empty", sessions: [], rows: [] })} />,
    );
    expect(screen.getAllByRole("button")).toHaveLength(2);
    expect(screen.queryByRole("button", { name: /Review/ })).toBeNull();
  });

  it("numbers voices across sessions so cards are told apart", () => {
    render(
      <PrepareView
        {...props({
          sessions: [
            session({ sources: NAMED_TAKES.slice(0, 2) }),
            SECOND_SESSION,
          ],
        })}
      />,
    );
    expect(screen.getByRole("region", { name: "Voice 1, Maya" })).toBeVisible();
    expect(screen.getByRole("region", { name: "Voice 3, Maya" })).toBeVisible();
  });

  it("starts the phone summary open when a row needs you or failed", () => {
    atWidth(PHONE_WIDTH);
    render(
      <PrepareView
        {...props({
          rows: ROWS.needsModel,
          readySummary: "Transcribe needs a download",
        })}
      />,
    );
    expect(
      screen.getByRole("button", { name: /Transcribe needs a download/ }),
    ).toHaveAttribute("aria-expanded", "true");
  });

  it("opens and closes the phone summary", async () => {
    atWidth(PHONE_WIDTH);
    const user = userEvent.setup();
    render(<PrepareView {...props()} />);
    const summary = screen.getByRole("button", { name: SUMMARY });
    expect(summary).toHaveAttribute("aria-expanded", "false");
    await user.click(summary);
    expect(summary).toHaveAttribute("aria-expanded", "true");
    await user.keyboard("{Enter}");
    expect(summary).toHaveAttribute("aria-expanded", "false");
  });

  it("has no summary line at the three-column width, and the card stays in the middle", () => {
    atWidth(1200);
    render(<PrepareView {...props()} />);
    expect(screen.queryByRole("button", { name: SUMMARY })).toBeNull();
    expect(
      screen.getAllByRole("heading", { level: 2 }).map((h) => h.textContent),
    ).toEqual(["Sources", "Getting ready", "Help the transcriber"]);
  });

  it("puts the summary first on a phone, and the card opens in place under it", async () => {
    atWidth(PHONE_WIDTH);
    const user = userEvent.setup();
    const { container } = render(<PrepareView {...props()} />);
    const heading = screen.getByRole("heading", {
      level: 2,
      name: SUMMARY,
    });
    const summary = within(heading).getByRole("button");
    expect(
      screen.getAllByRole("heading", { level: 2 }).map((h) => h.textContent),
    ).toEqual([
      "RunningGetting ready: 2 of 3 done",
      "Sources",
      "Help the transcriber",
    ]);
    expect(
      container.querySelector(".sys-prepare-layout")?.firstElementChild,
    ).toBe(heading.closest("section"));
    expect(summary).toHaveAttribute("aria-expanded", "false");
    const body = () =>
      screen
        .getByRole("list", { name: "Getting ready" })
        .closest("[data-open]");
    expect(body()).toHaveAttribute("data-open", "false");
    await user.click(summary);
    expect(body()).toHaveAttribute("data-open", "true");
    expect(heading.closest("section")).toContainElement(body() as HTMLElement);
  });

  it("tabs from the phone summary to Sources, then on in DOM order", async () => {
    atWidth(PHONE_WIDTH);
    const user = userEvent.setup();
    render(<PrepareView {...props({ rows: ROWS.queued })} />);
    const seen: string[] = [];
    for (let step = 0; step < 40; step += 1) {
      await user.tab();
      const name = document.activeElement?.textContent ?? "";
      seen.push(name);
      if (/Review suggestions/.test(name)) break;
    }
    const at = (pattern: RegExp) =>
      seen.findIndex((name) => pattern.test(name));
    expect(at(SUMMARY)).toBe(0);
    expect(at(SUMMARY)).toBeLessThan(at(/Add audio|Import audio/));
    expect(at(/Add audio|Import audio/)).toBeLessThan(at(/Light/));
  });

  it("passes Cleanup and row choices on", async () => {
    const user = userEvent.setup();
    const onCleanup = vi.fn();
    render(<PrepareView {...props({ onCleanup })} />);
    await user.click(screen.getByRole("button", { name: "Tight" }));
    expect(onCleanup).toHaveBeenCalledWith({ tight: "tight" });
  });

  it("shows no Cleanup choice and takes no pick until the settings load", async () => {
    const onCleanup = vi.fn();
    render(
      <PrepareView
        {...props({
          onCleanup,
          cleanup: null,
          cleanupDisabledReason: "Loading saved settings",
        })}
      />,
    );
    const tight = screen.getByRole("button", { name: "Tight" });
    expect(tight).toBeDisabled();
    expect(tight).toHaveAttribute("aria-pressed", "false");
    const group = within(screen.getByRole("radiogroup", { name: "Loudness" }));
    for (const radio of group.getAllByRole("radio")) {
      expect(radio).toBeDisabled();
      expect(radio).not.toBeChecked();
    }
    expect(screen.getByText("Loading saved settings")).toBeVisible();
    await userEvent.click(tight);
    expect(onCleanup).not.toHaveBeenCalled();
  });
});

describe("PrepareView hand-off", () => {
  it("is the only hand-off, secondary and giving its reason until done", () => {
    render(
      <PrepareView {...props({ sessions: [session(), SECOND_SESSION] })} />,
    );
    const handoffs = screen.getAllByRole("button", { name: /Review/ });
    expect(handoffs).toHaveLength(1);
    expect(handoffs[0]).toHaveAttribute("aria-disabled", "true");
    expect(screen.getByText("Still getting ready.")).toBeVisible();
  });

  it("shows the Mod+Enter key hint, as that key takes it", () => {
    render(<PrepareView {...props()} />);
    expect(
      screen.getByRole("button", { name: /Review/ }).querySelector(".sys-keys"),
    ).toHaveTextContent(/↵$/);
  });

  it("becomes the one primary when done and takes a click", async () => {
    const user = userEvent.setup();
    const onHandoff = vi.fn();
    render(<PrepareView {...props({ ...DONE, onHandoff })} />);
    const button = screen.getByRole("button", {
      name: /Review 14 suggestions/,
    });
    expect(button).toHaveClass("primary");
    expect(document.querySelectorAll(".primary")).toHaveLength(1);
    await user.click(button);
    expect(onHandoff).toHaveBeenCalledOnce();
  });
});

describe("PrepareView live region", () => {
  it.each([
    ["transcribing", "Processing started."],
    ["waiting", "Processing starts when the other job finishes."],
    ["not-started", "Processing has not started. Run it when you are ready."],
  ] as const)(
    "does not claim ASR for the generic %s processing phase",
    (phase, text) => {
      expect(prepareAnnouncement({ phase, handoffLabel: "Review" })).toBe(text);
    },
  );

  it("speaks each phase's words once, changing only when the phase does", () => {
    const { container, rerender } = render(
      <PrepareView
        {...props({
          phase: "adding",
          addCount: 3,
          sessions: [session({ sources: IMPORTING_TAKES })],
          rows: ROWS.importing,
        })}
      />,
    );
    expect(live(container)).toBe("Adding 3 files.");
    rerender(
      <PrepareView
        {...props({ phase: "checking", addCount: 3, rows: ROWS.importing })}
      />,
    );
    expect(live(container)).toBe("3 files added. Checking audio.");
    rerender(<PrepareView {...props()} />);
    expect(live(container)).toBe("Processing started.");
  });

  it("does not change on progress, row or card changes within a phase", () => {
    const { container, rerender } = render(<PrepareView {...props()} />);
    const before = live(container);
    const node = container.querySelector(".sys-prepare > p[role='status']");
    const observe = vi.fn();
    const watcher = new MutationObserver(observe);
    if (node)
      watcher.observe(node, {
        childList: true,
        characterData: true,
        subtree: true,
      });
    for (const progress of [0.5, 0.7, 0.9]) {
      rerender(
        <PrepareView
          {...props({
            sessions: [session({ status: "running", progress })],
            rows: ROWS.running.map((row) =>
              row.state === "running" ? { ...row, progress } : row,
            ),
            readySummary: `Getting ready: ${Math.round(progress * 3)} of 3 done`,
          })}
        />,
      );
    }
    watcher.takeRecords();
    expect(live(container)).toBe(before);
    expect(observe).not.toHaveBeenCalled();
    watcher.disconnect();
  });

  it("says done with the hand-off words, and a failure with its cause", () => {
    const { container, rerender } = render(<PrepareView {...props(DONE)} />);
    expect(live(container)).toBe("Done. Review 14 suggestions.");
    rerender(
      <PrepareView
        {...props({
          phase: "failed",
          failure: FAILURE,
          rows: ROWS.failed,
        })}
      />,
    );
    expect(live(container)).toBe(
      "Transcribing failed. Try again. The computer ran out of memory.",
    );
    expect(within(container).queryByRole("alert")).toBeNull();
  });

  it("speaks the drop count with a fallback when the browser will not say", () => {
    const { container, rerender } = render(
      <PrepareView
        {...props({
          phase: "empty",
          sessions: [],
          rows: [],
          dropActive: true,
          dropCount: 3,
        })}
      />,
    );
    expect(live(container)).toBe("Drop to add 3 files.");
    rerender(
      <PrepareView {...props({ phase: "empty", sessions: [], rows: [] })} />,
    );
    rerender(
      <PrepareView
        {...props({ phase: "empty", sessions: [], rows: [], dropActive: true })}
      />,
    );
    expect(live(container)).toBe("Drop to add audio.");
  });

  it("labels the drop frame with the card whose audio a drop would replace", () => {
    const { container } = render(
      <PrepareView {...props({ dropActive: true, dropCount: 1 })} />,
    );
    expect(container.querySelector(".sys-drop-label")).toHaveTextContent(
      "Drop to add 1 file",
    );
    const card = within(container).getByRole("region", {
      name: "Voice 1, Maya",
    });
    const files = { types: ["Files"], files: [], dropEffect: "none" };
    fireEvent.dragEnter(card, { dataTransfer: files });
    expect(container.querySelector(".sys-drop-label")).toHaveTextContent(
      "Replace Maya's audio",
    );
    fireEvent.dragLeave(card, { dataTransfer: files });
    expect(container.querySelector(".sys-drop-label")).toHaveTextContent(
      "Drop to add 1 file",
    );
  });

  it("keeps the words of a phase while its counts change", () => {
    const { container, rerender } = render(
      <PrepareView
        {...props({ phase: "adding", addCount: 3, rows: ROWS.queued })}
      />,
    );
    expect(live(container)).toBe("Adding 3 files.");
    rerender(
      <PrepareView
        {...props({ phase: "adding", addCount: 4, rows: ROWS.queued })}
      />,
    );
    expect(live(container)).toBe("Adding 3 files.");
    rerender(
      <PrepareView
        {...props({ phase: "checking", addCount: 4, rows: ROWS.queued })}
      />,
    );
    expect(live(container)).toBe("4 files added. Checking audio.");
  });

  it("does not speak a changed suggestion count or drop count again", () => {
    const { container, rerender } = render(<PrepareView {...props(DONE)} />);
    rerender(
      <PrepareView
        {...props({
          ...DONE,
          handoff: { label: "Review 15 suggestions", stage: "review" },
        })}
      />,
    );
    expect(live(container)).toBe("Done. Review 14 suggestions.");
    const drop = { phase: "empty", sessions: [], rows: [] } as const;
    rerender(
      <PrepareView {...props({ ...drop, dropActive: true, dropCount: 3 })} />,
    );
    expect(live(container)).toBe("Drop to add 3 files.");
    rerender(
      <PrepareView {...props({ ...drop, dropActive: true, dropCount: 4 })} />,
    );
    expect(live(container)).toBe("Drop to add 3 files.");
  });

  it("goes quiet instead of repeating the phase when a drag is cancelled", () => {
    const { container, rerender } = render(<PrepareView {...props(DONE)} />);
    expect(live(container)).toBe("Done. Review 14 suggestions.");
    rerender(
      <PrepareView {...props({ ...DONE, dropActive: true, dropCount: 1 })} />,
    );
    expect(live(container)).toBe("Drop to add 1 file.");
    rerender(<PrepareView {...props(DONE)} />);
    expect(live(container)).toBe("");
    rerender(
      <PrepareView
        {...props({ ...DONE, phase: "transcribing", rows: ROWS.running })}
      />,
    );
    expect(live(container)).toBe("Processing started.");
  });

  it("has one polite status, and its text is a pure function of the phase", () => {
    expect(
      prepareAnnouncement({ phase: "needs-model", handoffLabel: "x" }),
    ).toBe("Transcribing needs a download first.");
    expect(prepareAnnouncement({ phase: "empty", handoffLabel: "x" })).toBe("");
    expect(
      prepareAnnouncement({ phase: "keep-fixes", handoffLabel: "x" }),
    ).toBe("You fixed words by hand. Keep my fixes or replace them.");
    expect(prepareAnnouncement({ phase: "waiting", handoffLabel: "x" })).toBe(
      "Processing starts when the other job finishes.",
    );
  });
});

const WORDS = [1, 2].map((n) => ({
  id: `w${n}`,
  match: `heard ${n}`,
  replace: `Fixed ${n}`,
  match_type: "word" as const,
  scope: "episode" as const,
  added_at: `2026-01-0${n}T00:00:00Z`,
  active: true,
}));

const learned = (rows: readonly (typeof WORDS)[number][]) => (
  <LearnedWords
    state={{ status: "ready", rows, limit: 200 }}
    onRemove={vi.fn()}
    onRetry={vi.fn()}
    onApply={vi.fn()}
    applying={false}
    pipelineBusy={false}
  />
);

describe("PrepareView word list", () => {
  it("places the word list between Names and terms and Cleanup", () => {
    render(<PrepareView {...props({ ...DONE, learned: learned(WORDS) })} />);
    const help = screen.getByRole("region", { name: "Help the transcriber" });
    const headings = within(help)
      .getAllByRole("heading")
      .map((one) => one.textContent);
    expect(headings).toEqual(["Help the transcriber", "Word list", "Cleanup"]);
    expect(within(help).getByRole("group", { name: "Word list" })).toBeTruthy();
  });

  it("leaves Help the transcriber alone when no word list is given", () => {
    render(<PrepareView {...props(DONE)} />);
    expect(screen.queryByRole("heading", { name: "Word list" })).toBeNull();
  });

  it("moves focus to the first Remove when a focused row goes away elsewhere", () => {
    const { rerender } = render(
      <PrepareView {...props({ ...DONE, learned: learned(WORDS) })} />,
    );
    screen.getByRole("button", { name: /Remove “heard 2/ }).focus();
    rerender(
      <PrepareView
        {...props({ ...DONE, learned: learned(WORDS.slice(0, 1)) })}
      />,
    );
    expect(document.activeElement).toBe(
      screen.getByRole("button", { name: /Remove “heard 1/ }),
    );
  });

  it("moves focus to the title when the last focused row goes away", () => {
    const { rerender } = render(
      <PrepareView
        {...props({ ...DONE, learned: learned(WORDS.slice(0, 1)) })}
      />,
    );
    screen.getByRole("button", { name: /Remove “heard 1/ }).focus();
    rerender(<PrepareView {...props({ ...DONE, learned: learned([]) })} />);
    expect(document.activeElement).toBe(
      screen.getByRole("heading", { name: "Word list" }),
    );
  });
});

describe("PrepareView focus", () => {
  it("puts focus on Keep my fixes when the question appears", async () => {
    const user = userEvent.setup();
    const { rerender } = render(<PrepareView {...props()} />);
    const advanced = screen.getByRole("button", { name: "Advanced" });
    await user.click(advanced);
    expect(advanced).toHaveFocus();
    rerender(<PrepareView {...props({ rows: ROWS.keepFixes })} />);
    expect(screen.getByRole("button", { name: "Keep my fixes" })).toHaveFocus();
    expect(screen.getByRole("button", { name: "Replace" })).not.toHaveFocus();
  });

  it("renders the Vocabulary field under Help the transcriber with the named speakers first", () => {
    render(
      <PrepareView
        {...props({
          terms: ["Quetzalcoatlus"],
          onTermsChange: vi.fn(),
          needsRetranscribe: true,
        })}
      />,
    );
    const help = screen.getByRole("region", { name: "Help the transcriber" });
    expect(
      within(help).getByRole("textbox", { name: "Names and terms" }),
    ).toBeInTheDocument();
    expect(
      within(help).getByRole("listitem", { name: "Maya, speaker" }),
    ).toBeInTheDocument();
    expect(
      within(help).getByRole("button", { name: "Re-transcribe" }),
    ).toBeInTheDocument();
    expect(
      screen.getAllByRole("heading", { name: "Help the transcriber" }),
    ).toHaveLength(1);
  });

  const named = (...ids: string[]) =>
    NAMED_TAKES.filter((take) => ids.includes(take.id));

  it("moves focus to the next card when the focused card is removed", () => {
    const { rerender } = render(
      <PrepareView
        {...props({
          sessions: [session({ sources: named("maya", "anneke", "joss") })],
        })}
      />,
    );
    screen.getByRole("button", { name: "Remove Anneke" }).focus();
    rerender(
      <PrepareView
        {...props({ sessions: [session({ sources: named("maya", "joss") })] })}
      />,
    );
    expect(document.activeElement).toBe(
      screen.getByRole("region", { name: "Voice 2, Joss" }),
    );
  });

  it("moves focus to the previous card when the last card is removed", () => {
    const { rerender } = render(
      <PrepareView
        {...props({
          sessions: [session({ sources: named("maya", "anneke") })],
        })}
      />,
    );
    screen.getByRole("button", { name: "Remove Anneke" }).focus();
    rerender(
      <PrepareView
        {...props({ sessions: [session({ sources: named("maya") })] })}
      />,
    );
    expect(document.activeElement).toBe(
      screen.getByRole("region", { name: "Voice 1, Maya" }),
    );
  });

  it("moves focus to the Import tile when the only card is removed", () => {
    const { rerender } = render(
      <PrepareView
        {...props({ sessions: [session({ sources: named("maya") })] })}
      />,
    );
    screen.getByRole("button", { name: "Remove Maya" }).focus();
    rerender(
      <PrepareView {...props({ sessions: [session({ sources: [] })] })} />,
    );
    expect(document.activeElement).toBe(
      screen.getByRole("button", { name: /Import audio/ }),
    );
  });

  it("reaches the Import tile when removing the last card empties the stage", () => {
    const { rerender } = render(
      <PrepareView
        {...props({ sessions: [session({ sources: named("maya") })] })}
      />,
    );
    screen.getByRole("button", { name: "Remove Maya" }).focus();
    rerender(
      <PrepareView {...props({ phase: "empty", sessions: [], rows: [] })} />,
    );
    expect(document.activeElement).toBe(
      screen.getByRole("button", { name: /Import audio/ }),
    );
  });

  it("opens the Getting ready summary when a row needs you after mount, and keeps a manual close", async () => {
    atWidth(PHONE_WIDTH);
    const user = userEvent.setup();
    const { rerender } = render(<PrepareView {...props()} />);
    const summary = screen.getByRole("button", { name: SUMMARY });
    expect(summary).toHaveAttribute("aria-expanded", "false");
    rerender(<PrepareView {...props({ rows: ROWS.failed })} />);
    expect(summary).toHaveAttribute("aria-expanded", "true");
    await user.click(summary);
    rerender(
      <PrepareView {...props({ rows: ROWS.failed, readySummary: "x" })} />,
    );
    expect(summary).toHaveAttribute("aria-expanded", "false");
  });

  describe("the phone summary before the run has started", () => {
    const idle = (over: Partial<PrepareViewProps> = {}) =>
      props({ phase: "not-started", rows: ROWS.notStarted, ...over });
    const list = () =>
      screen.getByRole("list", { name: "Getting ready", hidden: true });

    it("opens at mount so the Prepare audio button is in reach", () => {
      atWidth(PHONE_WIDTH);
      render(<PrepareView {...idle()} />);
      expect(screen.getByRole("button", { name: SUMMARY })).toHaveAttribute(
        "aria-expanded",
        "true",
      );
      expect(list().closest("[data-open]")?.getAttribute("data-open")).toBe(
        "true",
      );
      expect(
        screen.getByRole("button", { name: "Prepare audio, Transcribe" }),
      ).toBeInTheDocument();
    });

    it("stays shut when adding turns into not started, the auto-start edge", () => {
      atWidth(PHONE_WIDTH);
      const { rerender } = render(
        <PrepareView
          {...props({ phase: "adding", addCount: 3, rows: ROWS.importing })}
        />,
      );
      rerender(<PrepareView {...idle()} />);
      expect(screen.getByRole("button", { name: SUMMARY })).toHaveAttribute(
        "aria-expanded",
        "false",
      );
    });

    it("keeps a manual close within one visit", async () => {
      atWidth(PHONE_WIDTH);
      const user = userEvent.setup();
      const { rerender } = render(<PrepareView {...idle()} />);
      const summary = screen.getByRole("button", { name: SUMMARY });
      await user.click(summary);
      expect(summary).toHaveAttribute("aria-expanded", "false");
      rerender(<PrepareView {...idle({ readySummary: "Getting ready: x" })} />);
      expect(
        screen.getByRole("button", { name: /Getting ready: x/ }),
      ).toHaveAttribute("aria-expanded", "false");
    });

    it("reopens when the run then fails", async () => {
      atWidth(PHONE_WIDTH);
      const user = userEvent.setup();
      const { rerender } = render(<PrepareView {...idle()} />);
      await user.click(screen.getByRole("button", { name: SUMMARY }));
      rerender(<PrepareView {...props({ rows: ROWS.failed })} />);
      expect(screen.getByRole("button", { name: SUMMARY })).toHaveAttribute(
        "aria-expanded",
        "true",
      );
    });

    it("does not reopen a closed list when Prepare audio resolves within the same visit", async () => {
      atWidth(PHONE_WIDTH);
      const user = userEvent.setup();
      const { rerender } = render(<PrepareView {...idle()} />);
      await user.click(screen.getByRole("button", { name: SUMMARY }));
      rerender(<PrepareView {...props({ rows: ROWS.queued })} />);
      rerender(<PrepareView {...props({ rows: ROWS.running })} />);
      expect(screen.getByRole("button", { name: SUMMARY })).toHaveAttribute(
        "aria-expanded",
        "false",
      );
    });

    it("leaves a queued run with no Prepare audio button shut", () => {
      atWidth(PHONE_WIDTH);
      render(
        <PrepareView {...props({ phase: "not-started", rows: ROWS.queued })} />,
      );
      expect(screen.getByRole("button", { name: SUMMARY })).toHaveAttribute(
        "aria-expanded",
        "false",
      );
    });

    it("opens again on a remount, as a stage switch does", async () => {
      atWidth(PHONE_WIDTH);
      const user = userEvent.setup();
      const first = render(<PrepareView {...idle()} />);
      await user.click(screen.getByRole("button", { name: SUMMARY }));
      first.unmount();
      render(<PrepareView {...idle()} />);
      expect(screen.getByRole("button", { name: SUMMARY })).toHaveAttribute(
        "aria-expanded",
        "true",
      );
    });

    it("leaves a busy import shut, where no row offers Prepare audio", () => {
      atWidth(PHONE_WIDTH);
      const rows = ROWS.notStarted.map((row) => ({
        ...row,
        action: undefined,
      }));
      render(
        <PrepareView {...props({ phase: "adding", addCount: 3, rows })} />,
      );
      expect(screen.getByRole("button", { name: SUMMARY })).toHaveAttribute(
        "aria-expanded",
        "false",
      );
    });

    it("leaves a not-started run whose only actions are Skip shut", () => {
      atWidth(PHONE_WIDTH);
      const rows = ROWS.notStarted.map((row) =>
        row.id === "transcribe"
          ? { ...row, action: { label: "Skip", run: "skip" as const } }
          : row,
      );
      render(<PrepareView {...props({ phase: "not-started", rows })} />);
      expect(screen.getByRole("button", { name: SUMMARY })).toHaveAttribute(
        "aria-expanded",
        "false",
      );
    });

    it("leaves plan rows shut", () => {
      atWidth(PHONE_WIDTH);
      render(
        <PrepareView {...props({ phase: "new-audio", rows: ROWS.plan })} />,
      );
      expect(screen.getByRole("button", { name: SUMMARY })).toHaveAttribute(
        "aria-expanded",
        "false",
      );
    });

    it("has no summary at the wide layout, and Prepare audio is in the page", () => {
      atWidth(1200);
      render(<PrepareView {...idle()} />);
      expect(screen.queryByRole("button", { name: SUMMARY })).toBeNull();
      expect(
        screen.getByRole("button", { name: "Prepare audio, Transcribe" }),
      ).toBeInTheDocument();
    });
  });

  it("gives the Edit hand-off no new state while the run is not started", () => {
    const onHandoff = vi.fn();
    render(
      <PrepareView
        {...props({
          phase: "not-started",
          rows: ROWS.notStarted,
          handoff: { label: "Edit", stage: "edit" },
          onHandoff,
        })}
      />,
    );
    expect(screen.getByRole("button", { name: /^Edit/ })).toBeEnabled();
  });

  it("gives a name two sessions share a control name of its own", () => {
    render(
      <PrepareView
        {...props({
          sessions: [
            session({ sources: NAMED_TAKES.slice(0, 2) }),
            SECOND_SESSION,
          ],
        })}
      />,
    );
    const names = screen
      .getAllByRole("button")
      .map((button) => button.getAttribute("aria-label"))
      .filter((name) => name && /Maya|Anneke/.test(name));
    expect(names.length).toBeGreaterThan(4);
    expect(new Set(names).size).toBe(names.length);
    expect(
      screen.getByRole("button", { name: "Remove Maya, voice 1" }),
    ).toBeVisible();
    expect(
      screen.getByRole("button", { name: "Remove Maya, voice 3" }),
    ).toBeVisible();
    expect(screen.queryByText(/Another voice is also called/)).toBeNull();
    expect(
      screen.getByRole("button", {
        name: "Where this session goes: At the end, Session 2 · 2 Nov",
      }),
    ).toBeVisible();
  });

  it("says a name is shared only when one session has it twice", () => {
    render(
      <PrepareView
        {...props({
          sessions: [
            session({
              sources: [
                ...NAMED_TAKES.slice(0, 1),
                { ...first(NAMED_TAKES), id: "maya-b" },
              ],
            }),
            SECOND_SESSION,
          ],
        })}
      />,
    );
    expect(
      screen.getAllByText("Another voice is also called Maya."),
    ).toHaveLength(2);
    expect(
      screen.getByRole("button", { name: "Remove Maya, voice 3" }),
    ).toBeVisible();
  });

  it("leaves a name that only one voice has as it was", () => {
    render(
      <PrepareView
        {...props({
          sessions: [session({ sources: NAMED_TAKES.slice(0, 2) })],
        })}
      />,
    );
    expect(screen.getByRole("button", { name: "Remove Maya" })).toBeVisible();
    expect(screen.queryByText(/Another voice is also called/)).toBeNull();
  });

  it("returns focus to the session target control after Escape and a choice", async () => {
    const onTarget = vi.fn();
    render(
      <PrepareView
        {...props({ sessions: [session({ sources: [] })], onTarget })}
      />,
    );
    const chip = screen.getByRole("button", {
      name: /Where this session goes/,
    });
    await userEvent.click(chip);
    act(() => screen.getByRole("menuitemradio", { name: /Starts/ }).focus());
    await userEvent.keyboard("{Escape}");
    expect(document.activeElement).toBe(chip);
    await userEvent.click(chip);
    act(() => screen.getByRole("menuitemradio", { name: /Starts/ }).focus());
    await userEvent.keyboard("{Enter}");
    expect(onTarget).toHaveBeenCalled();
    expect(document.activeElement).toBe(chip);
  });

  it("moves focus to the next session when the session of the focused chip is removed", () => {
    const two = [session({ sources: NAMED_TAKES.slice(0, 2) }), SECOND_SESSION];
    const { rerender } = render(<PrepareView {...props({ sessions: two })} />);
    first(
      screen.getAllByRole("button", { name: /Where this session goes/ }),
    ).focus();
    rerender(<PrepareView {...props({ sessions: [indexAt(two, 1)] })} />);
    expect(document.activeElement).toBe(
      screen.getByRole("region", { name: "Session 2 · 2 Nov" }),
    );
  });
});

describe("PrepareView: audio added after a run", () => {
  const NEW: Partial<PrepareViewProps> = {
    phase: "new-audio",
    sessions: [session({ status: "new", sources: TAKES_WITH_NEW })],
    rows: ROWS.plan,
    readySummary: "Getting ready: new audio waiting",
    readyNote:
      "Priya’s audio is new. The other 3 tracks keep their transcripts.",
    handoff: { label: "Process new audio", stage: "prepare" },
  };

  it("shows the plan on the rows, with the line that explains it", () => {
    render(<PrepareView {...props(NEW)} />);
    expect(
      screen.getByText(
        "Priya’s audio is new. The other 3 tracks keep their transcripts.",
      ),
    ).toBeVisible();
    const list = screen.getByRole("list", { name: "Getting ready" });
    expect(within(list).getAllByText("Priya only · 3 kept")).toHaveLength(1);
    expect(within(list).getByText("All 4 tracks, Priya joins")).toBeVisible();
    expect(within(list).getByText("Whole episode")).toBeVisible();
  });

  it("marks the new Source card and the session", () => {
    render(<PrepareView {...props(NEW)} />);
    expect(screen.getByText("New audio waiting")).toBeVisible();
    expect(screen.getByText("New")).toBeVisible();
    expect(
      screen.getByText("14:11 of audio · not processed yet"),
    ).toBeVisible();
  });

  it("makes Process new audio the one primary hand-off, and runs it", async () => {
    const onHandoff = vi.fn();
    const { container } = render(
      <PrepareView {...props({ ...NEW, onHandoff })} />,
    );
    const button = screen.getByRole("button", { name: /Process new audio/ });
    expect(button).toHaveClass("primary");
    expect(button).not.toHaveAttribute("aria-disabled");
    await userEvent.click(button);
    expect(onHandoff).toHaveBeenCalledOnce();
    expect(live(container)).toBe(
      "New audio is waiting. Process new audio when you are ready.",
    );
  });

  it("skips and includes a row, named by the row", async () => {
    const onRowAction = vi.fn();
    const { rerender } = render(
      <PrepareView {...props({ ...NEW, onRowAction })} />,
    );
    await userEvent.click(
      screen.getByRole("button", { name: "Skip, Line up tracks" }),
    );
    expect(onRowAction).toHaveBeenCalledWith("align", "skip");
    rerender(
      <PrepareView
        {...props({ ...NEW, rows: ROWS.planSkipped, onRowAction })}
      />,
    );
    expect(screen.getByText(/^Skipped this time/)).toBeVisible();
    await userEvent.click(
      screen.getByRole("button", { name: "Include, Line up tracks" }),
    );
    expect(onRowAction).toHaveBeenCalledWith("align", "include");
  });

  it("announces a skip and an include, and keeps focus on the button", async () => {
    const { container } = render(<PrepareView {...props(NEW)} />);
    const note = () =>
      container.querySelector("[data-row-note]")?.textContent ?? "";
    expect(note()).toBe("");
    const skip = screen.getByRole("button", { name: "Skip, Transcribe" });
    await userEvent.click(skip);
    expect(note()).toBe("Transcribe skipped for this run");
    expect(skip).toHaveFocus();
    await userEvent.click(
      screen.getByRole("button", { name: "Skip, Clean and level" }),
    );
    expect(note()).toBe("Clean and level skipped for this run");
  });

  it("announces an include", async () => {
    const { container } = render(
      <PrepareView {...props({ ...NEW, rows: ROWS.planSkipped })} />,
    );
    await userEvent.click(
      screen.getByRole("button", { name: "Include, Line up tracks" }),
    );
    expect(container.querySelector("[data-row-note]")).toHaveTextContent(
      "Line up tracks included in this run",
    );
  });

  it.each([
    ["ready", NEW],
    ["working", {}],
  ])("has no more-ways-to-run menu while %s", (_name, extra) => {
    render(<PrepareView {...props(extra)} />);
    expect(
      screen.queryByRole("button", { name: "More ways to run" }),
    ).toBeNull();
    expect(
      screen.queryByRole("menuitem", { name: /Run everything again/ }),
    ).toBeNull();
  });

  it("holds only Advanced beside the handoff", () => {
    const { container } = render(<PrepareView {...props(NEW)} />);
    const tools = container.querySelector(".sys-prepare-tools");
    const buttons = within(tools as HTMLElement).getAllByRole("button");
    expect(buttons.map((b) => b.textContent)).toEqual(["Advanced"]);
  });

  it("says what the last run reused, in one line, and returns to Review", () => {
    const note = "Done in 1 min 12 s. Reused 3 of 4 transcripts.";
    render(
      <PrepareView
        {...props({
          ...DONE,
          rows: ROWS.reused,
          readyNote: note,
          handoff: { label: "Review 16 suggestions", stage: "review" },
        })}
      />,
    );
    expect(screen.getByText(note)).toBeVisible();
    expect(screen.getByText("1 new · 3 reused")).toBeVisible();
    expect(
      screen.getByRole("button", { name: /Review 16 suggestions/ }),
    ).toHaveClass("primary");
  });
});

describe("advisory recording checks", () => {
  it.each([360, 1440])(
    "keeps progress and pause reachable at %i px without gating handoff",
    async (width) => {
      atWidth(width);
      const onPause = vi.fn();
      const view = props({
        ...DONE,
        profilePreparation: {
          phase: "running",
          checked: 1,
          total: 4,
          unavailable: 0,
          onPause,
          onResume: vi.fn(),
          onRetry: vi.fn(),
        },
      });
      render(<PrepareView {...view} />);
      const bar = screen.getByRole("progressbar", {
        name: "Checking recordings for edits",
      });
      expect(bar).toHaveAttribute("aria-valuenow", "25");
      await userEvent.click(
        screen.getByRole("button", { name: "Pause recording checks" }),
      );
      expect(onPause).toHaveBeenCalledOnce();
      expect(
        screen.getByRole("button", { name: view.handoff.label }),
      ).not.toBeDisabled();
    },
  );

  it("shows incomplete checks with a retry rather than a successful progress bar", async () => {
    const onRetry = vi.fn();
    render(
      <PrepareView
        {...props({
          ...DONE,
          profilePreparation: {
            phase: "retry",
            checked: 1,
            total: 2,
            unavailable: 1,
            onPause: vi.fn(),
            onResume: vi.fn(),
            onRetry,
          },
        })}
      />,
    );
    expect(
      screen.getByText(/1 of 2 checks complete.*1 could not finish/),
    ).toBeVisible();
    expect(
      screen.queryByRole("progressbar", {
        name: "Checking recordings for edits",
      }),
    ).toBeNull();
    await userEvent.click(
      screen.getByRole("button", { name: "Retry recording checks" }),
    );
    expect(onRetry).toHaveBeenCalledOnce();
  });
});

describe("PrepareView loudness", () => {
  it("is one radio group that says where the chosen level suits", async () => {
    const onCleanup = vi.fn();
    render(<PrepareView {...props({ onCleanup })} />);
    const group = within(screen.getByRole("radiogroup", { name: "Loudness" }));
    expect(
      group.getByRole("radio", { name: "Podcast −16 LUFS" }),
    ).toBeChecked();
    expect(
      screen.getByText("Apple Podcasts and most podcast hosts"),
    ).toBeVisible();
    await userEvent.click(
      group.getByRole("radio", { name: "Broadcast −23 LUFS" }),
    );
    expect(onCleanup).toHaveBeenCalledWith({ loudness: "broadcast" });
  });
});

describe("advisory recording checks wording", () => {
  it.each([
    ["waiting", "Starts in a moment"],
    ["activity", "Waits while audio plays or other work runs"],
    ["retrying", "Trying again in a moment"],
  ] as const)("says in plain words why a %s check waits", (phase, note) => {
    render(
      <PrepareView
        {...props({
          ...DONE,
          profilePreparation: {
            phase,
            checked: 1,
            total: 4,
            unavailable: 0,
            onPause: vi.fn(),
            onResume: vi.fn(),
            onRetry: vi.fn(),
          },
        })}
      />,
    );
    expect(screen.getByText(`1 of 4 checks complete · ${note}`)).toBeVisible();
    expect(screen.queryByText(/idle/i)).toBeNull();
  });
});

describe("PrepareView hand-off icon", () => {
  it("shows the icon of the stage it hands off to, not of the run phase", () => {
    const edit = render(<SystemIcon name="stage-edit" />).container.innerHTML;
    render(
      <PrepareView
        {...props({ ...DONE, handoff: { label: "Edit", stage: "edit" } })}
      />,
    );
    const button = screen.getByRole("button", { name: "Edit" });
    expect(button.querySelector("svg")!.outerHTML).toBe(edit);
  });
});

describe("Split speakers entry placement", () => {
  const entry = <p>Split entry</p>;
  const follows = (a: Node, b: Node) =>
    Boolean(a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING);

  it("comes after Sources on a phone", () => {
    atWidth(PHONE_WIDTH);
    render(<PrepareView {...props({ ...DONE, splitSpeakers: entry })} />);
    const sources = screen.getByRole("region", { name: "Sources" });
    expect(follows(sources, screen.getByText("Split entry"))).toBe(true);
  });

  it("stays in Getting ready on a wide screen", () => {
    render(<PrepareView {...props({ ...DONE, splitSpeakers: entry })} />);
    expect(
      within(screen.getByRole("region", { name: "Getting ready" })).getByText(
        "Split entry",
      ),
    ).toBeVisible();
  });
});
