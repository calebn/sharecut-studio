import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { withFailedRun, withHeld } from "../stage/hosts/reviewHeld";
import { DecisionCard } from "../system/DecisionCard";
import { expectNoA11yViolations } from "../test/a11y";
import { pendingEditView } from "../test/fixtures";
import type { PipelineJobSnapshot } from "../types/pipeline";
import { ReviewQueue } from "./ReviewQueue";
import { reviewEntriesOf } from "./reviewItems";

const held = (over: Parameters<typeof pendingEditView>[0] = {}) =>
  pendingEditView({
    id: "cmd_1",
    type: "command",
    kind: "proposal",
    author: "agent:claude-code",
    label: "Silence the intro music",
    track_id: "",
    timeline_start: 12,
    timeline_end: 15,
    review_required: true,
    applied: false,
    command_type: "SetEnvelope",
    changes_since: 0,
    overrides_audio_checks: false,
    ...over,
  });

const entryOf = (over: Parameters<typeof held>[0] = {}) => {
  const [entry] = reviewEntriesOf([held(over)]);
  if (!entry) throw new Error("not listed");
  return entry;
};

describe("a held agent command in the Review Queue", () => {
  it("lists as a proposal credited to the agent", () => {
    const { item, content } = entryOf();
    expect(item.kind).toBe("proposal");
    expect(item.agent).toEqual({ slug: "claude-code", name: "Claude Code" });
    expect(content.card.title).toBe("Silence the intro music");
    expect(content.card.suggestedBy).toBe("Claude Code");
    expect(content.card.change).toEqual({ start: 12, end: 15 });
    expect(content.card.notes).toBeUndefined();
  });

  it("credits a native agent proposal the same way as a held command", () => {
    const { item, content } = entryOf({
      type: "remove",
      kind: "filler",
      command_type: undefined,
      changes_since: undefined,
    });
    expect(item.agent).toEqual({ slug: "claude-code", name: "Claude Code" });
    expect(content.card.suggestedBy).toBe("Claude Code");
  });

  it("names an unknown agent beside its slug", () => {
    expect(entryOf({ author: "agent:other-tool" }).item.agent).toEqual({
      slug: "other-tool",
      name: "AI assistant (other-tool)",
    });
  });

  it("reads the old bare agent author as the unnamed AI assistant", () => {
    const { item, content } = entryOf({ author: "agent" });
    expect(item.agent).toEqual({ slug: "agent", name: "AI assistant" });
    expect(content.card.suggestedBy).toBe("AI assistant");
  });

  it("warns when the episode changed since the proposal and when it overrides audio checks", () => {
    const { content } = entryOf({
      changes_since: 2,
      overrides_audio_checks: true,
    });
    expect(content.card.notes).toEqual([
      "The episode changed since this was proposed (2 edits).",
      "Overrides audio checks.",
    ]);
  });

  it("says the episode changed without a count when the count is unknown", () => {
    expect(entryOf({ changes_since: null }).content.card.notes).toEqual([
      "The episode changed since this was proposed.",
    ]);
  });

  it("lists every setting of a held pipeline run and says finished steps stay", () => {
    const { content } = entryOf({
      command_type: "RunPipeline",
      details: ["tighten.enabled = true", "align.max_offset_sec = 30"],
    });
    expect(content.card.notes).toEqual([
      "tighten.enabled = true",
      "align.max_offset_sec = 30",
      "Steps that finish stay if you stop it.",
    ]);
  });

  it("lists a held feed write's details without the pipeline run's stop note", () => {
    const { content } = entryOf({
      command_type: "WriteFeed",
      details: [
        "Writes ep12.feed.xml, replacing the one there if there is one.",
        "Uploads nothing.",
      ],
    });
    expect(content.card.notes).toEqual([
      "Writes ep12.feed.xml, replacing the one there if there is one.",
      "Uploads nothing.",
    ]);
  });

  it("lists the files a held transcript export replaces and writes", () => {
    const { content } = entryOf({
      command_type: "ExportTranscript",
      details: [
        "Replaces ep12.md.",
        "New: ep12.srt.",
        "Uses the episode as it is when you approve.",
      ],
    });
    expect(content.card.notes).toEqual([
      "Replaces ep12.md.",
      "New: ep12.srt.",
      "Uses the episode as it is when you approve.",
    ]);
  });

  it("lists the files a held audio export removes and adds", () => {
    const details = [
      "Replaces ep12.md.",
      "Removes ep12.chapters.json.",
      "New: ep12.wav.",
    ];
    const { content } = entryOf({ command_type: "ExportAudio", details });
    expect(content.card.notes).toEqual(details);
  });

  it("says once that a clip is gone when the card already lists it", () => {
    const gone =
      "A clip in this request no longer exists. Reject it and ask again.";
    const entry = entryOf({
      command_type: "ExportSocialClips",
      details: [gone],
    });
    const after = withHeld(entry, {
      reason: gone,
      range: "",
      code: "social_clip_not_found",
      retry: true,
    });
    expect(after.content.card.notes).toEqual([gone]);
  });

  it("says why a held run failed before it took its item, on that card only", () => {
    const job = {
      id: "j1",
      kind: "pipeline",
      status: "error",
      item_id: "cmd_1",
      error_code: "pipeline_run_changed",
    } as PipelineJobSnapshot;
    expect(withFailedRun(entryOf(), job).content.card.notes).toEqual([
      "The pipeline's steps changed since this was proposed. Reject it and ask again.",
    ]);
    const other = { ...job, item_id: "cmd_2" };
    expect(withFailedRun(entryOf(), other).content.card.notes).toBeUndefined();
  });

  it.each([
    ["align_accept_required", /lineup of the tracks isn't accepted yet/],
    ["transcript_refine_required", /transcript isn't checked yet/],
    ["actor_not_permitted", /replace words you fixed by hand/],
  ])("words a %s start check for the host", (code, copy) => {
    const job = {
      id: "j1",
      kind: "pipeline",
      status: "error",
      item_id: "cmd_1",
      error_code: code,
      error: "Engine text for operators.",
    } as PipelineJobSnapshot;
    const notes = withFailedRun(entryOf(), job).content.card.notes ?? [];
    expect(notes).toEqual([expect.stringMatching(copy)]);
  });

  it("renders the card with the author, the span, the notes and passes axe", async () => {
    const { content } = entryOf({
      changes_since: 1,
      overrides_audio_checks: true,
    });
    const { container } = render(
      <DecisionCard
        kind="proposal"
        verb="approve"
        keepLabel="Reject"
        onVerb={vi.fn()}
        onKeep={vi.fn()}
        title={content.card.title}
        time={content.card.time}
        suggestedBy={content.card.suggestedBy}
        notes={content.card.notes}
        change={content.card.change}
      />,
    );
    expect(screen.getByText("Silence the intro music")).toBeInTheDocument();
    expect(screen.getByText("Suggested by Claude Code")).toBeInTheDocument();
    expect(
      screen.getByText("The episode changed since this was proposed (1 edit)."),
    ).toBeInTheDocument();
    expect(screen.getByText("Overrides audio checks.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Approve/ })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Reject/ })).toBeInTheDocument();
    await expectNoA11yViolations(container);
  });

  it("offers Approve all by author in the group header", async () => {
    const entries = reviewEntriesOf([
      held({ id: "cmd_1" }),
      held({ id: "cmd_2", timeline_start: 20, timeline_end: 22 }),
      held({ id: "cmd_3", author: "agent:cursor" }),
    ]);
    const onBulkIds = vi.fn();
    render(
      <ReviewQueue
        items={entries.map((e) => e.item)}
        content={(item) => {
          const found = entries.find((e) => e.item.id === item.id);
          if (!found) throw new Error("unknown item");
          return found.content;
        }}
        selectedId={null}
        filter="all"
        onFilter={vi.fn()}
        onSelect={vi.fn()}
        onVerb={vi.fn()}
        onKeep={vi.fn()}
        onBulkIds={onBulkIds}
      />,
    );
    await userEvent.click(
      screen.getByRole("button", { name: "Approve all 2 from Claude Code" }),
    );
    expect(onBulkIds).toHaveBeenCalledWith(["edit:cmd_1", "edit:cmd_2"]);
    expect(
      screen.getByRole("button", { name: "Approve from Cursor" }),
    ).toBeInTheDocument();
  });

  it("keeps two unknown agents in separate approve-all batches", async () => {
    const entries = reviewEntriesOf([
      held({ id: "cmd_1", author: "agent:tool-a" }),
      held({ id: "cmd_2", author: "agent:tool-b", timeline_start: 20 }),
    ]);
    const onBulkIds = vi.fn();
    render(
      <ReviewQueue
        items={entries.map((e) => e.item)}
        content={(item) => {
          const found = entries.find((e) => e.item.id === item.id);
          if (!found) throw new Error("unknown item");
          return found.content;
        }}
        selectedId={null}
        filter="all"
        onFilter={vi.fn()}
        onSelect={vi.fn()}
        onVerb={vi.fn()}
        onKeep={vi.fn()}
        onBulkIds={onBulkIds}
      />,
    );
    expect(
      screen.getByRole("button", {
        name: "Approve from AI assistant (tool-a)",
      }),
    ).toBeInTheDocument();
    await userEvent.click(
      screen.getByRole("button", {
        name: "Approve from AI assistant (tool-b)",
      }),
    );
    expect(onBulkIds).toHaveBeenCalledWith(["edit:cmd_2"]);
  });

  it("renders span-less held commands as Unplaced without 0:00 or AbAudition while spanning commands keep audition", async () => {
    const entries = reviewEntriesOf([
      held({
        id: "cmd_spanless",
        command_type: "RunPipeline",
        label: "Run pipeline (tighten)",
        timeline_start: null,
        timeline_end: null,
        timeline_spans: [],
        mappable: false,
      }),
      held({
        id: "cmd_spanning",
        command_type: "MoveLaneSpan",
        label: "Move 12s to 15s",
        timeline_start: 12,
        timeline_end: 15,
        timeline_spans: [{ start: 12, end: 15 }],
        mappable: true,
      }),
    ]);

    const spanless = entries[0];
    const spanning = entries[1];
    expect(spanless?.item.at).toBe(Number.POSITIVE_INFINITY);
    expect(spanless?.content.row.time).toBe("Unplaced");
    expect(spanless?.content.card.time).toBe("Unplaced");
    expect(spanless?.content.card.change).toBeUndefined();

    expect(spanning?.item.at).toBe(12);
    expect(spanning?.content.row.time).toBe("0:12");
    expect(spanning?.content.card.change).toEqual({ start: 12, end: 15 });

    const { container, rerender } = render(
      <DecisionCard
        kind="proposal"
        verb="approve"
        keepLabel="Reject"
        onVerb={vi.fn()}
        onKeep={vi.fn()}
        title={spanless?.content.card.title ?? ""}
        time={spanless?.content.card.time ?? ""}
        suggestedBy={spanless?.content.card.suggestedBy}
        notes={spanless?.content.card.notes}
        change={spanless?.content.card.change}
        audition={{ side: "A", onSide: vi.fn() }}
      />,
    );
    expect(screen.getByText("Unplaced")).toBeInTheDocument();
    expect(screen.queryByText("0:00")).not.toBeInTheDocument();
    expect(
      screen.queryByRole("group", { name: "Audition" }),
    ).not.toBeInTheDocument();
    await expectNoA11yViolations(container);

    rerender(
      <DecisionCard
        kind="proposal"
        verb="approve"
        keepLabel="Reject"
        onVerb={vi.fn()}
        onKeep={vi.fn()}
        title={spanning?.content.card.title ?? ""}
        time={spanning?.content.card.time ?? ""}
        suggestedBy={spanning?.content.card.suggestedBy}
        notes={spanning?.content.card.notes}
        change={spanning?.content.card.change}
        audition={{ side: "A", onSide: vi.fn() }}
      />,
    );
    expect(screen.getByText("0:12")).toBeInTheDocument();
    expect(screen.getByRole("group", { name: "Audition" })).toBeInTheDocument();
    await expectNoA11yViolations(container);
  });
});
