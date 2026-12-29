import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import * as api from "../../api";
import { useDawStore } from "../../state/dawStore";
import { expectNoA11yViolations } from "../../test/a11y";
import type { GroundedCopyList } from "../../types/groundedCopy";
import { FeedSection } from "./FeedSection";
import { READY, serve } from "./feedFixture";
import { GroundedCopyTray } from "./GroundedCopyTray";
import { type GroundedCopyData, useGroundedCopy } from "./useGroundedCopy";

const SAMPLE_LIST: GroundedCopyList = {
  show_notes: [
    {
      id: "sn_good",
      kind: "bullet",
      at_sec: 4,
      clock: "0:04",
      text: "Tested 3 studio microphones and cut background noise by 40%.",
      source_quote:
        "tested three studio microphones and cut noise by 40 percent",
      status: "pending",
      grounding_issues: [],
      grounded: true,
      created_at: "2026-12-17T00:00:00Z",
      decided_at: null,
      author: "agent",
      removed: false,
    },
    {
      id: "sn_link",
      kind: "link_callout",
      at_sec: 60,
      clock: "1:00",
      text: "Acoustic checklist link at sharecut.studio/guide.",
      source_quote:
        "I will put a link in the show notes to sharecut.studio/guide",
      status: "pending",
      grounding_issues: [],
      grounded: true,
      created_at: "2026-12-17T00:00:00Z",
      decided_at: null,
      author: "agent",
      removed: false,
    },
    {
      id: "sn_bad",
      kind: "bullet",
      at_sec: 4,
      clock: "0:04",
      text: "Sponsored by FakeCorp with 99% off.",
      source_quote: null,
      status: "pending",
      grounding_issues: [
        {
          kind: "unsupported_number",
          token: "99%",
          message: "Number '99%' does not appear in the transcript.",
        },
        {
          kind: "unsupported_name",
          token: "FakeCorp",
          message:
            "Name or reference 'FakeCorp' is not supported by the transcript or roster.",
        },
      ],
      grounded: false,
      created_at: "2026-12-17T00:00:00Z",
      decided_at: null,
      author: "agent",
      removed: false,
    },
  ],
  clip_copy: [
    {
      id: "cc_pending",
      clip_id: "clip_approved",
      title: "How 3 studio microphones cut noise 40%",
      post: "Maya tested 3 studio microphones and cut background noise by 40%.",
      start_sec: 4,
      end_sec: 12,
      clock: "0:04-0:12",
      status: "pending",
      grounding_issues: [],
      grounded: true,
      created_at: "2026-12-17T00:00:00Z",
      decided_at: null,
      author: "agent",
    },
    {
      id: "cc_accepted",
      clip_id: "clip_done",
      title: "Noise floor checklist",
      post: "Check the studio noise checklist before hitting record.",
      start_sec: 20,
      end_sec: 32,
      clock: "0:20-0:32",
      status: "accepted",
      grounding_issues: [],
      grounded: true,
      created_at: "2026-12-17T00:00:00Z",
      decided_at: "2026-12-17T00:01:00Z",
      author: "agent",
    },
  ],
  link_callouts_detected: [],
  approved_clips: [],
  notes_pinned: true,
  intro_pinned: false,
};

function makeCopy(overrides: Partial<GroundedCopyData> = {}): GroundedCopyData {
  return {
    load: "ready",
    data: SAMPLE_LIST,
    busy: false,
    problem: null,
    accept: vi.fn(),
    reject: vi.fn(),
    recheck: vi.fn(),
    refresh: vi.fn(),
    dismissProblem: vi.fn(),
    ...overrides,
  };
}

function HookHarness({
  projectPath,
  onFeedUpdated,
}: {
  projectPath: string;
  onFeedUpdated: () => void;
}) {
  const copy = useGroundedCopy(projectPath, { onFeedUpdated });
  return (
    <GroundedCopyTray copy={copy} onCopyText={vi.fn()} onPlayAt={vi.fn()} />
  );
}

describe("GroundedCopyTray", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    useDawStore.setState({ announceStatus: vi.fn() });
  });

  it("renders timestamped bullets, link callouts, grounding flags, clip copy, and pinned notice cleanly", async () => {
    const user = userEvent.setup();
    const copy = makeCopy();
    const onPlayAt = vi.fn();
    const onCopyText = vi.fn();
    const { container } = render(
      <GroundedCopyTray
        copy={copy}
        onPlayAt={onPlayAt}
        onCopyText={onCopyText}
      />,
    );

    expect(
      screen.getByText(
        /Your show notes are pinned\. Accepting bullets saves them/i,
      ),
    ).toBeInTheDocument();
    expect(screen.getByText("Link callout")).toBeInTheDocument();
    expect(
      screen.getByText("Number '99%' does not appear in the transcript."),
    ).toBeInTheDocument();

    // Timestamp jumps/plays at the bullet's exact second.
    await user.click(screen.getByRole("button", { name: "Play from 1:00" }));
    expect(onPlayAt).toHaveBeenCalledWith(60);

    // Ungrounded bullet's Accept button is disabled with explanation and does not trigger accept.
    const badCard = screen
      .getByText("Sponsored by FakeCorp with 99% off.")
      .closest("li");
    expect(badCard).not.toBeNull();
    const badAccept = within(badCard as HTMLElement).getByRole("button", {
      name: "Accept",
    });
    expect(badAccept).toBeGated();
    await user.click(badAccept);
    expect(copy.accept).not.toHaveBeenCalled();

    // Rejecting the ungrounded bullet works.
    await user.click(
      within(badCard as HTMLElement).getByRole("button", { name: "Reject" }),
    );
    expect(copy.reject).toHaveBeenCalledWith(["sn_bad"]);

    // Accept all grounded batches all grounded pending bullets + clip copy.
    await user.click(
      screen.getByRole("button", { name: "Accept all grounded (3)" }),
    );
    expect(copy.accept).toHaveBeenCalledWith([
      "sn_good",
      "sn_link",
      "cc_pending",
    ]);

    // Check grounding button triggers recheck.
    await user.click(screen.getByRole("button", { name: "Check grounding" }));
    expect(copy.recheck).toHaveBeenCalledTimes(1);

    // Accepted clip copy offers one-click Copy post.
    await user.click(screen.getByRole("button", { name: "Copy post" }));
    expect(onCopyText).toHaveBeenCalledWith(
      "Noise floor checklist\n\nCheck the studio noise checklist before hitting record.",
      "clip copy",
    );

    await expectNoA11yViolations(container);
  });

  it("hides the grounded copy tray for non-host links in FeedSection", () => {
    const copy = makeCopy();
    const served = serve(READY);
    const { rerender } = render(
      <FeedSection
        view={served.view}
        itemXml={served.itemXml}
        access="editor"
        onAction={vi.fn()}
        onOpenSource={vi.fn()}
        groundedCopy={copy}
      />,
    );
    expect(
      screen.queryByRole("heading", {
        name: "Proposed show notes and clip copy",
      }),
    ).not.toBeInTheDocument();

    rerender(
      <FeedSection
        view={served.view}
        itemXml={served.itemXml}
        access="host"
        onAction={vi.fn()}
        onOpenSource={vi.fn()}
        groundedCopy={copy}
      />,
    );
    expect(
      screen.getByRole("heading", {
        name: "Proposed show notes and clip copy",
      }),
    ).toBeInTheDocument();
  });

  it("loads proposals via useGroundedCopy, accepts them, and refreshes the feed listing", async () => {
    const user = userEvent.setup();
    const afterAccept: GroundedCopyList = {
      ...SAMPLE_LIST,
      show_notes: SAMPLE_LIST.show_notes.map((n) =>
        n.id === "sn_good" ? { ...n, status: "accepted" } : n,
      ),
    };
    vi.spyOn(api, "loadGroundedCopy").mockResolvedValue(SAMPLE_LIST);
    const decideSpy = vi.spyOn(api, "decideGroundedCopy").mockResolvedValue({
      decision: {
        accepted_ids: ["sn_good"],
        rejected_ids: [],
        notes_pinned: true,
        intro_pinned: false,
        feed_notes_html: "<p>Notes</p>",
      },
      groundedCopy: afterAccept,
      feed: serve(READY),
    });
    const onFeedUpdated = vi.fn();

    render(<HookHarness projectPath="/tmp/ep" onFeedUpdated={onFeedUpdated} />);

    const goodCard = (
      await screen.findByText(
        "Tested 3 studio microphones and cut background noise by 40%.",
      )
    ).closest("li");
    expect(goodCard).not.toBeNull();
    await user.click(
      within(goodCard as HTMLElement).getByRole("button", { name: "Accept" }),
    );

    await waitFor(() => {
      expect(decideSpy).toHaveBeenCalledWith("/tmp/ep", {
        accept_ids: ["sn_good"],
      });
      expect(onFeedUpdated).toHaveBeenCalledTimes(1);
    });
    expect(screen.getByText("Reviewed show notes (1)")).toBeInTheDocument();
  });

  it("shows accepted Highlights and Links mentioned in FeedListing when unpinned, and keeps pinned notes intact", () => {
    const acceptedList: GroundedCopyList = {
      ...SAMPLE_LIST,
      show_notes: SAMPLE_LIST.show_notes.map((n) =>
        n.id === "sn_good" || n.id === "sn_link"
          ? { ...n, status: "accepted" }
          : n,
      ),
      notes_pinned: false,
    };
    const copy = makeCopy({ data: acceptedList });
    const unpinned = serve(READY);
    const { rerender } = render(
      <FeedSection
        view={unpinned.view}
        itemXml={unpinned.itemXml}
        access="host"
        onAction={vi.fn()}
        onOpenSource={vi.fn()}
        groundedCopy={copy}
      />,
    );
    const listing = screen.getByRole("article", {
      name: "How it will look in a podcast app",
    });
    expect(within(listing).getByText("Highlights")).toBeInTheDocument();
    expect(within(listing).getByText("Links mentioned")).toBeInTheDocument();
    expect(
      within(listing).getByText(
        "Tested 3 studio microphones and cut background noise by 40%.",
      ),
    ).toBeInTheDocument();
    expect(
      within(listing).getByText(
        "Acoustic checklist link at sharecut.studio/guide.",
      ),
    ).toBeInTheDocument();

    // When item.notes is pinned, FeedListing keeps the pinned notes text untouched.
    const pinnedView = {
      ...unpinned.view,
      item: {
        ...unpinned.view.item,
        "item.notes": {
          value: "Host custom pinned show notes.",
          source: {
            kind: "pinned" as const,
            by: "person" as const,
            drifted: true,
          },
        },
      },
    };
    rerender(
      <FeedSection
        view={pinnedView}
        itemXml={unpinned.itemXml}
        access="host"
        onAction={vi.fn()}
        onOpenSource={vi.fn()}
        groundedCopy={copy}
      />,
    );
    expect(
      within(listing).getByText("Host custom pinned show notes."),
    ).toBeInTheDocument();
    expect(within(listing).queryByText("Highlights")).not.toBeInTheDocument();
    expect(
      within(listing).queryByText("Links mentioned"),
    ).not.toBeInTheDocument();
  });

  it("leaves an accepted note out of FeedListing once its passage is cut, and says so in the tray", () => {
    const note = SAMPLE_LIST.show_notes[0];
    if (!note) throw new Error("no sample note");
    const feed = serve(READY);
    render(
      <FeedSection
        view={feed.view}
        itemXml={feed.itemXml}
        access="host"
        onAction={vi.fn()}
        onOpenSource={vi.fn()}
        groundedCopy={makeCopy({
          data: {
            ...SAMPLE_LIST,
            show_notes: [
              { ...note, status: "accepted", removed: true },
              { ...note, id: "sn_kept", text: "Kept.", status: "accepted" },
            ],
          },
        })}
      />,
    );
    const listing = screen.getByRole("article", {
      name: "How it will look in a podcast app",
    });
    expect(within(listing).getByText("Kept.")).toBeInTheDocument();
    expect(within(listing).queryByText(note.text)).not.toBeInTheDocument();
    expect(screen.getAllByText("Passage cut")).toHaveLength(1);
  });

  it("shows an accepted note whose words were cut since, and takes it out on request", async () => {
    const [note] = SAMPLE_LIST.show_notes;
    if (!note) throw new Error("Expected a note");
    const issue = {
      kind: "unsupported_claim" as const,
      token: "microphones",
      message: "Claim terms (microphones) are not supported.",
    };
    const copy = makeCopy({
      data: {
        ...SAMPLE_LIST,
        show_notes: [
          {
            ...note,
            status: "accepted",
            grounded: false,
            grounding_issues: [issue],
          },
          { ...note, id: "sn_kept", text: "Kept.", status: "accepted" },
        ],
        clip_copy: [],
      },
    });
    render(<GroundedCopyTray copy={copy} onCopyText={vi.fn()} />);
    expect(
      screen.getByText("Accepted, but not in the transcript"),
    ).toBeVisible();
    expect(screen.getByText(issue.message)).toBeVisible();
    expect(screen.getByText("Reviewed show notes (1)")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Accept" })).toBeNull();
    await userEvent.click(
      screen.getByRole("button", { name: "Remove from notes" }),
    );
    expect(copy.reject).toHaveBeenCalledWith([note.id]);
  });

  it("excludes ambiguous duplicate clip_id proposals from Accept all grounded", async () => {
    const user = userEvent.setup();
    const copy = makeCopy({
      data: {
        ...SAMPLE_LIST,
        clip_copy: [
          SAMPLE_LIST.clip_copy[0]!,
          {
            ...SAMPLE_LIST.clip_copy[0]!,
            id: "cc_pending_alt",
            title: "Alternate title for same clip",
          },
        ],
      },
    });
    render(
      <GroundedCopyTray copy={copy} onPlayAt={vi.fn()} onCopyText={vi.fn()} />,
    );
    // Only the 2 grounded show notes are unambiguous; the 2 competing clip_approved options stay individual.
    await user.click(
      screen.getByRole("button", { name: "Accept all grounded (2)" }),
    );
    expect(copy.accept).toHaveBeenCalledWith(["sn_good", "sn_link"]);
  });

  it("recovers from load failure on Try again, clears state on path switch, and announces visible feedback", async () => {
    const user = userEvent.setup();
    const announce = vi.fn();
    useDawStore.setState({ announceStatus: announce });

    const loadSpy = vi
      .spyOn(api, "loadGroundedCopy")
      .mockRejectedValueOnce(new Error("Temporary error"))
      .mockResolvedValueOnce(SAMPLE_LIST)
      .mockResolvedValueOnce({
        ...SAMPLE_LIST,
        show_notes: [],
        clip_copy: [],
      });
    const recheckSpy = vi.spyOn(api, "recheckGroundedCopy").mockResolvedValue({
      checked: { show_notes: [], clip_copy: [], ungrounded_count: 0 },
      groundedCopy: SAMPLE_LIST,
    });

    const { rerender } = render(
      <HookHarness projectPath="/tmp/ep-a" onFeedUpdated={vi.fn()} />,
    );

    expect(
      await screen.findByText("Could not load proposed show notes"),
    ).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Try again" }));
    expect(
      await screen.findByText(
        "Tested 3 studio microphones and cut background noise by 40%.",
      ),
    ).toBeInTheDocument();
    expect(
      screen.queryByText("Could not load proposed show notes"),
    ).not.toBeInTheDocument();

    // Check grounding emits visible status feedback (no { toast: false }).
    await user.click(screen.getByRole("button", { name: "Check grounding" }));
    await waitFor(() => expect(recheckSpy).toHaveBeenCalledTimes(1));
    expect(announce).toHaveBeenCalledWith(
      "All proposals match the transcript.",
    );

    // Switching projects immediately hides project A proposals.
    rerender(<HookHarness projectPath="/tmp/ep-b" onFeedUpdated={vi.fn()} />);
    expect(
      screen.queryByText(
        "Tested 3 studio microphones and cut background noise by 40%.",
      ),
    ).not.toBeInTheDocument();
    await waitFor(() => expect(loadSpy).toHaveBeenCalledTimes(3));
  });
});
