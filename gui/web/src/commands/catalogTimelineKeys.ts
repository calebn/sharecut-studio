import type { CommandDef } from "./types";

export const TIMELINE_KEY_COMMANDS: Record<string, CommandDef> = {
  "timeline.focusNextHandle": {
    id: "timeline.focusNextHandle",
    category: "edit",
    label: "Next handle",
    keywords: ["handle", "trim", "fade", "edge", "clip", "suggestion"],
    when: "timelineItemFocused",
    notes: "] on a focused clip or suggestion: its handles in order",
  },
  "timeline.focusPreviousHandle": {
    id: "timeline.focusPreviousHandle",
    category: "edit",
    label: "Previous handle",
    keywords: ["handle", "trim", "fade", "edge", "clip", "suggestion"],
    when: "timelineItemFocused",
    notes: "[ on a focused clip or suggestion: its handles in reverse order",
  },
  "timeline.focusLaneBelow": {
    id: "timeline.focusLaneBelow",
    category: "edit",
    label: "Next lane",
    keywords: ["lane", "track", "down", "move focus"],
    when: "timelineItemFocused",
    notes: "ArrowDown on a focused clip or suggestion: the lane below",
  },
  "timeline.focusLaneAbove": {
    id: "timeline.focusLaneAbove",
    category: "edit",
    label: "Previous lane",
    keywords: ["lane", "track", "up", "move focus"],
    when: "timelineItemFocused",
    notes: "ArrowUp on a focused clip or suggestion: the lane above",
  },
  "timeline.focusLaterItem": {
    id: "timeline.focusLaterItem",
    category: "edit",
    label: "Jump ten items later",
    keywords: ["jump", "page", "ten", "lane", "skip", "down"],
    when: "timelineItemFocused",
    notes: "PageDown on a focused clip or suggestion",
  },
  "timeline.focusEarlierItem": {
    id: "timeline.focusEarlierItem",
    category: "edit",
    label: "Jump ten items earlier",
    keywords: ["jump", "page", "ten", "lane", "skip", "up"],
    when: "timelineItemFocused",
    notes: "PageUp on a focused clip or suggestion",
  },
};
