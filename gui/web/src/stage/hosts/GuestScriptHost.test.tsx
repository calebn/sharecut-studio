import { act, fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { SHORT_VIEWPORT_MQ } from "../../hooks/useShortViewport";
import { useDawStore } from "../../state/dawStore";
import { CENTER, NEAREST, probeScript } from "../../system/scriptScrollProbe";
import { first } from "../../test/at";
import {
  COMMENTER_CAPABILITIES,
  EDITOR_CAPABILITIES,
  minimalProject,
  VIEWER_CAPABILITIES,
} from "../../test/fixtures";
import { StoredGuestScriptHost } from "../../test/StoredGuestScriptHost";
import { drag, layout } from "../../test/scriptDrag";
import {
  scriptUtterances,
  seedScript,
  TWO_LANE_CLIPS,
} from "../../test/scriptHostKit";
import { stubViewportShell } from "../../test/viewportShell";
import type { CombinedUtterance } from "../../types/project";

const seekTransport = vi.hoisted(() => vi.fn());
vi.mock("../../commands/seek", () => ({ seekTransport }));
const scriptRenders = vi.hoisted(() => vi.fn());
vi.mock("../../stages/guest/GuestScript", async (original) => {
  const actual =
    await original<typeof import("../../stages/guest/GuestScript")>();
  return {
    GuestScript: (props: Parameters<typeof actual.GuestScript>[0]) => {
      scriptRenders();
      return actual.GuestScript(props);
    },
  };
});

const READING_WORD_FIELDS = [
  "text",
  "start",
  "end",
  "timeline_start",
  "timeline_end",
  "mappable",
  "word_index",
  "ignored",
] as const;

/** The words a Viewer receives: unsuppressed, cut to the server's eight READING fields. */
function readingCut(utterances: CombinedUtterance[]): CombinedUtterance[] {
  return utterances
    .filter((u) => !u.suppressed_only)
    .map((u) => ({
      ...u,
      words: (u.words ?? [])
        .filter((w) => !w.suppressed)
        .map((w) =>
          Object.fromEntries(
            READING_WORD_FIELDS.map((k) => [k, k === "ignored" ? false : w[k]]),
          ),
        ) as unknown as CombinedUtterance["words"],
    }));
}

const COMMENTER_UTTERANCES: CombinedUtterance[] = [
  {
    track_id: "t1",
    source_id: "s1",
    speaker: "Maya",
    start: 0,
    end: 0,
    text: "",
    words: [
      {
        text: "Welcome",
        start: 0,
        end: 0,
        timeline_start: 10,
        timeline_end: 10.5,
        mappable: true,
        word_index: 0,
        confidence: 0.9,
      },
      {
        text: "back",
        start: 0,
        end: 0,
        timeline_start: 11,
        timeline_end: 11.5,
        mappable: true,
        word_index: 1,
        confidence: 0.9,
      },
      {
        text: "cut",
        start: 0,
        end: 0,
        timeline_start: 12,
        mappable: true,
        word_index: 2,
        suppressed: true,
      },
    ],
  },
];
const UTTERANCES: CombinedUtterance[] = readingCut(COMMENTER_UTTERANCES);

function as(
  mode: "view" | "comment" | "edit" | null,
  playheadSec: number,
  utterances: CombinedUtterance[] = mode === "view"
    ? UTTERANCES
    : COMMENTER_UTTERANCES,
) {
  useDawStore
    .getState()
    .hydrate("share:abc", minimalProject({ transcript: { utterances } }));
  useDawStore.setState({
    guestMode: mode,
    playheadSec,
    shareCapabilities:
      mode === "edit"
        ? EDITOR_CAPABILITIES
        : mode === "comment"
          ? COMMENTER_CAPABILITIES
          : ["play", "view"],
  });
}

beforeEach(() => {
  stubViewportShell("desktop");
  seekTransport.mockClear();
  scriptRenders.mockClear();
});

describe("GuestScriptHost", () => {
  it("shows nothing to the host", () => {
    as(null, 0);
    const { container } = render(<StoredGuestScriptHost />);
    expect(container).toBeEmptyDOMElement();
  });

  it("shows nothing on a very short window, and returns when it grows", () => {
    as("view", 0);
    const listeners = new Set<() => void>();
    let short = true;
    vi.stubGlobal("matchMedia", (query: string) => ({
      get matches() {
        return short && query === SHORT_VIEWPORT_MQ;
      },
      media: query,
      addEventListener: (_: string, fn: () => void) => listeners.add(fn),
      removeEventListener: (_: string, fn: () => void) => listeners.delete(fn),
    }));
    const { container } = render(<StoredGuestScriptHost />);
    expect(container).toBeEmptyDOMElement();
    act(() => {
      short = false;
      listeners.forEach((fn) => fn());
    });
    expect(screen.getByText("Read only")).toBeInTheDocument();
  });

  it.each([
    ["view", "Read only"],
    ["comment", "You can comment and suggest edits"],
    ["edit", null],
  ] as const)("a %s link reads the heard words, labelled %j", (mode, label) => {
    as(mode, 0);
    render(<StoredGuestScriptHost />);
    if (label) expect(screen.getByText(label)).toBeInTheDocument();
    else expect(screen.queryByText(/Read only|suggest edits/)).toBeNull();
    expect(screen.getByRole("button", { name: "Welcome" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "back" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "cut" })).toBeNull();
  });

  it.each([
    [9, null],
    [10, "Welcome"],
    [11.2, "back"],
  ])("the playhead at %s marks %j", (playheadSec, playing) => {
    as("view", playheadSec);
    render(<StoredGuestScriptHost />);
    expect(
      document.querySelector(".sys-script-word[data-playing]")?.textContent ??
        null,
    ).toBe(playing);
  });

  it("seeks the transport to the clicked word's start", async () => {
    as("comment", 0);
    render(<StoredGuestScriptHost />);
    await userEvent.click(screen.getByRole("button", { name: "back" }));
    expect(seekTransport).toHaveBeenCalledExactlyOnceWith(11, {
      shownOn: ["script"],
    });
  });

  describe("selection", () => {
    const seed = (viewer: boolean) =>
      seedScript({
        projectPath: "share:abc",
        guestMode: viewer ? "view" : "comment",
        shareCapabilities: viewer
          ? VIEWER_CAPABILITIES
          : COMMENTER_CAPABILITIES,
        utterances: viewer
          ? readingCut(scriptUtterances())
          : scriptUtterances(),
        project: { clips: TWO_LANE_CLIPS },
      });
    const wordsOf = () =>
      useDawStore
        .getState()
        .project?.transcript?.utterances.flatMap((u) => u.words ?? []);

    beforeEach(() => layout());
    afterEach(() => {
      vi.restoreAllMocks();
      delete (document as { elementFromPoint?: unknown }).elementFromPoint;
    });

    it("gives a Viewer the eight reading fields on every word, none suppressed", () => {
      seed(true);
      const words = wordsOf() ?? [];
      expect(words.length).toBeGreaterThan(0);
      for (const w of words) {
        expect(Object.keys(w).sort()).toEqual([...READING_WORD_FIELDS].sort());
      }
      expect(words.map((w) => w.text)).not.toContain("mumble");
    });

    it("a Viewer's click and Shift+click seek and select nothing", async () => {
      seed(true);
      render(<StoredGuestScriptHost />);
      await userEvent.click(screen.getByRole("button", { name: "back" }));
      expect(seekTransport).toHaveBeenLastCalledWith(10.5, {
        shownOn: ["script"],
      });
      expect(useDawStore.getState().selection).toBeNull();
      fireEvent.click(screen.getByRole("button", { name: "show" }), {
        shiftKey: true,
        detail: 1,
      });
      expect(useDawStore.getState().selection).toBeNull();
      expect(document.querySelector("[data-selected]")).toBeNull();
      expect(document.querySelector(".sys-handle")).toBeNull();
      expect(screen.queryByLabelText("Selection actions")).toBeNull();
    });

    it("a Viewer's pointer drag across two words selects nothing and draws no grips or bar", () => {
      seed(true);
      render(<StoredGuestScriptHost />);
      drag(0, 3);
      expect(useDawStore.getState().selection).toBeNull();
      expect(document.querySelector("[data-selected]")).toBeNull();
      expect(document.querySelector(".sys-handle")).toBeNull();
      expect(screen.queryByLabelText("Selection actions")).toBeNull();
    });

    it("seeks to a focused word on Enter and still selects nothing", async () => {
      seed(true);
      render(<StoredGuestScriptHost />);
      screen.getByRole("button", { name: "back" }).focus();
      await userEvent.keyboard("{Enter}");
      expect(seekTransport).toHaveBeenLastCalledWith(10.5, {
        shownOn: ["script"],
      });
      expect(useDawStore.getState().selection).toBeNull();
    });

    it("a Commenter on the same words does select, with grips", () => {
      seed(false);
      render(<StoredGuestScriptHost />);
      drag(0, 3);
      expect(useDawStore.getState().selection).toMatchObject({
        kind: "transcriptRange",
        trackId: "host",
        startWordIndex: 0,
        endWordIndex: 3,
      });
      expect(document.querySelector(".sys-handle")).not.toBeNull();
    });
  });

  it("says so when there is no transcript", () => {
    useDawStore.getState().hydrate("share:abc", minimalProject());
    useDawStore.setState({ guestMode: "view" });
    render(<StoredGuestScriptHost />);
    expect(
      screen.getByRole("heading", { name: "Nothing to read yet" }),
    ).toBeInTheDocument();
  });

  it("says the words are not on the timeline when they are mappable but have no start", () => {
    as("view", 0, [
      {
        ...UTTERANCES[0],
        words: [{ text: "lost", start: 0, end: 0, mappable: true }],
      } as CombinedUtterance,
    ]);
    render(<StoredGuestScriptHost />);
    expect(
      screen.getByText(
        "The words of this version are not on the timeline yet.",
      ),
    ).toBeInTheDocument();
  });

  it("says every word was cut when the words are cut away by the server", () => {
    as("view", 0, [
      {
        ...UTTERANCES[0],
        words: [
          {
            text: "gone",
            start: 0,
            end: 0,
            mappable: false,
            timeline_start: null,
          },
        ],
      } as CombinedUtterance,
    ]);
    render(<StoredGuestScriptHost />);
    expect(
      screen.getByText("Every word of this version has been cut or ignored."),
    ).toBeInTheDocument();
    expect(
      screen.queryByText(
        "The words of this version are not on the timeline yet.",
      ),
    ).toBeNull();
  });

  it("says there are no word timings when the utterances carry no words", () => {
    as("view", 0, [
      { ...UTTERANCES[0], words: undefined } as CombinedUtterance,
    ]);
    render(<StoredGuestScriptHost />);
    expect(
      screen.getByText(
        "The transcript of this version has no word timings yet.",
      ),
    ).toBeInTheDocument();
  });

  it("says every word was cut when the transcript has no heard words", () => {
    as("view", 0, [
      {
        ...UTTERANCES[0],
        words: [{ text: "cut", start: 0, end: 0, suppressed: true }],
      } as CombinedUtterance,
    ]);
    render(<StoredGuestScriptHost />);
    expect(
      screen.getByText("Every word of this version has been cut or ignored."),
    ).toBeInTheDocument();
    expect(
      screen.queryByText("The host has not made a transcript of this version."),
    ).toBeNull();
  });

  it("says the host made no transcript for an empty one", () => {
    as("view", 0, []);
    render(<StoredGuestScriptHost />);
    expect(
      screen.getByText("The host has not made a transcript of this version."),
    ).toBeInTheDocument();
  });

  describe("overlapping speech", () => {
    const word = (text: string, at: number) => ({
      text,
      start: 0,
      end: 0,
      timeline_start: at,
      timeline_end: at + 1,
    });
    const OVERLAP: CombinedUtterance[] = [
      { ...first(UTTERANCES), words: [word("one", 10), word("two", 14)] },
      {
        ...first(UTTERANCES),
        track_id: "t2",
        speaker: "Anneke",
        words: [word("over", 12)],
      } as CombinedUtterance,
    ];

    it("marks the overlapped word while it is spoken", () => {
      as("view", 12.5, OVERLAP);
      render(<StoredGuestScriptHost />);
      expect(
        [...document.querySelectorAll(".sys-script-word[data-playing]")].map(
          (el) => el.textContent,
        ),
      ).toEqual(["over"]);
    });

    it("marks both words when two tracks speak at once", () => {
      as("view", 10.5, [
        ...OVERLAP,
        {
          ...OVERLAP[1],
          track_id: "t3",
          words: [word("with", 10.2)],
        } as CombinedUtterance,
      ]);
      render(<StoredGuestScriptHost />);
      expect(
        [...document.querySelectorAll(".sys-script-word[data-playing]")].map(
          (el) => el.textContent,
        ),
      ).toEqual(["one", "with"]);
    });

    it("seeks to the overlapped word's own start", async () => {
      as("comment", 0, OVERLAP);
      render(<StoredGuestScriptHost />);
      await userEvent.click(screen.getByRole("button", { name: "over" }));
      expect(seekTransport).toHaveBeenCalledExactlyOnceWith(12, {
        shownOn: ["script"],
      });
    });
  });

  it("wraps speaker colours after eight", () => {
    as(
      "view",
      0,
      Array.from({ length: 9 }, (_, i) => ({
        ...UTTERANCES[0],
        track_id: `t${i}`,
        speaker: `S${i}`,
        words: [
          {
            text: `w${i}`,
            start: 0,
            end: 0,
            timeline_start: i,
            timeline_end: i,
          },
        ],
      })) as CombinedUtterance[],
    );
    const { container } = render(<StoredGuestScriptHost />);
    const colors = [...container.querySelectorAll<HTMLElement>("[style]")]
      .map((el) => el.style.getPropertyValue("--sys-person-color"))
      .filter(Boolean);
    expect(colors).toContain("var(--color-presence-7)");
    expect(colors.at(-1)).toBe("var(--color-presence-0)");
  });

  it("colours each turn's margin by its speaker's colour index", () => {
    as(
      "view",
      0,
      ["Maya", "Anneke", "Maya"].map((speaker, i) => ({
        ...UTTERANCES[0],
        track_id: `t${i}`,
        speaker,
        words: [
          {
            text: `w${i}`,
            start: 0,
            end: 0,
            timeline_start: i + 1,
            timeline_end: i + 1.5,
          },
        ],
      })) as CombinedUtterance[],
    );
    const { container } = render(<StoredGuestScriptHost />);
    const margins = [
      ...container.querySelectorAll<HTMLElement>(".sys-script-margin"),
    ].map((el) => el.style.getPropertyValue("--sys-person-color"));
    expect(margins).toEqual([
      "var(--color-presence-0)",
      "var(--color-presence-1)",
      "var(--color-presence-0)",
    ]);
  });

  it("follows the store when its utterances change after mount", () => {
    as("view", 20.2);
    render(<StoredGuestScriptHost />);
    expect(screen.queryByRole("button", { name: "Later" })).toBeNull();
    expect(document.querySelector(".sys-script-word[data-playing]")).toBeNull();
    act(() => {
      useDawStore.getState().hydrate(
        "share:abc",
        minimalProject({
          transcript: {
            utterances: [
              ...UTTERANCES,
              {
                ...UTTERANCES[0],
                track_id: "t2",
                speaker: "Anneke",
                words: [
                  {
                    text: "Later",
                    start: 0,
                    end: 0,
                    timeline_start: 20,
                    timeline_end: 21,
                  },
                ],
              } as CombinedUtterance,
            ],
          },
        }),
      );
      useDawStore.setState({ guestMode: "view", playheadSec: 20.2 });
    });
    expect(screen.getByRole("button", { name: "Later" })).toBeInTheDocument();
    expect(
      document.querySelector(".sys-script-word[data-playing]")?.textContent,
    ).toBe("Later");
    expect(document.querySelectorAll(".sys-script-margin").length).toBe(2);
  });

  it("re-renders only when the playing word changes", () => {
    as("view", 10.1);
    render(<StoredGuestScriptHost />);
    const before = scriptRenders.mock.calls.length;
    act(() => useDawStore.setState({ playheadSec: 10.3 }));
    expect(scriptRenders).toHaveBeenCalledTimes(before);
    act(() => useDawStore.setState({ playheadSec: 11.1 }));
    expect(scriptRenders.mock.calls.length).toBeGreaterThan(before);
  });

  it("stops following on scroll and Back to playhead follows again", async () => {
    as("view", 11.2);
    render(<StoredGuestScriptHost />);
    const body = document.querySelector(".sys-script-body") as HTMLElement;
    const probe = probeScript(body);
    Object.defineProperty(body, "scrollHeight", {
      configurable: true,
      value: 10000,
    });
    body.scrollTop = 2000;
    fireEvent.wheel(body, { deltaY: 2000 });
    fireEvent.scroll(body);
    probe.clear();
    await userEvent.click(
      screen.getByRole("button", { name: /Back to playhead/ }),
    );
    expect(probe.calls[0]?.[1]).toBe(CENTER);
    probe.restore();
    expect(
      screen.queryByRole("button", { name: /Back to playhead/ }),
    ).toBeNull();
  });

  describe("following playback", () => {
    let probe: ReturnType<typeof probeScript>;
    const scrolledTo = () => probe.calls;
    const scrollAway = () => {
      const body = document.querySelector(".sys-script-body") as HTMLElement;
      Object.defineProperty(body, "scrollHeight", {
        configurable: true,
        value: 10000,
      });
      body.scrollTop = 2000;
      fireEvent.wheel(body, { deltaY: 2000 });
      fireEvent.scroll(body);
    };
    const moveTo = (playheadSec: number) =>
      act(() => useDawStore.setState({ playheadSec }));

    const mount = () => {
      render(<StoredGuestScriptHost />);
      probe = probeScript(
        document.querySelector(".sys-script-body") as HTMLElement,
      );
    };
    afterEach(() => probe?.restore());

    it("scrolls to the playing word when it changes", () => {
      as("view", 10.1);
      mount();
      probe.clear();
      moveTo(11.2);
      expect(scrolledTo()).toEqual([["back", NEAREST]]);
    });

    it("does not scroll once the guest scrolls away", () => {
      as("view", 10.1);
      mount();
      scrollAway();
      probe.clear();
      moveTo(11.2);
      expect(scrolledTo()).toEqual([]);
    });

    it("scrolls again after Back to playhead", async () => {
      as("view", 10.1);
      mount();
      scrollAway();
      await userEvent.click(
        screen.getByRole("button", { name: /Back to playhead/ }),
      );
      probe.clear();
      moveTo(11.2);
      expect(scrolledTo()).toEqual([["back", NEAREST]]);
    });

    it("offers Back to playhead in a pause and targets the last heard word", async () => {
      as("view", 10.1);
      mount();
      scrollAway();
      moveTo(10.8);
      probe.clear();
      await userEvent.click(
        screen.getByRole("button", { name: /Back to playhead/ }),
      );
      expect(scrolledTo()[0]).toEqual(["Welcome", CENTER]);
      expect(
        document.querySelector(".sys-script-word[data-playing]"),
      ).toBeNull();
    });

    it("does not scroll or offer Back to playhead when the playhead returns before the first word", () => {
      as("view", 11.2);
      mount();
      probe.clear();
      moveTo(5);
      expect(
        document.querySelector(".sys-script-word[data-playing]"),
      ).toBeNull();
      expect(scrolledTo()).toEqual([]);
      scrollAway();
      expect(
        screen.queryByRole("button", { name: /Back to playhead/ }),
      ).toBeNull();
    });
  });

  it("mounts only the bounded window for a 400-turn guest transcript and follows playhead cleanly", () => {
    const turns: CombinedUtterance[] = Array.from({ length: 400 }, (_, n) => {
      const start = n * 2;
      return {
        track_id: n % 2 === 0 ? "t1" : "t2",
        source_id: "s1",
        speaker: n % 2 === 0 ? "Maya" : "Anneke",
        start,
        end: start + 1.5,
        text: `w${n}`,
        words: [
          {
            text: `w${n}`,
            start,
            end: start + 0.8,
            timeline_start: start,
            timeline_end: start + 0.8,
            mappable: true,
            word_index: n,
            confidence: 0.95,
          },
        ],
      };
    });
    as("comment", 0, turns);
    render(<StoredGuestScriptHost />);
    const initialTurns = document.querySelectorAll(".sys-script-turn").length;
    expect(initialTurns).toBeLessThanOrEqual(150);
    expect(initialTurns).toBeGreaterThan(0);

    act(() => useDawStore.setState({ playheadSec: 700.4 }));
    expect(
      document.querySelectorAll(".sys-script-turn").length,
    ).toBeLessThanOrEqual(150);
    expect(
      document.querySelector(".sys-script-word[data-playing]")?.textContent,
    ).toBe("w350");
  });
});
