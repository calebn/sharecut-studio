import { act, render } from "@testing-library/react";
import { beforeEach, describe, expect, it } from "vitest";
import { useDawStore } from "../state/dawStore";
import { minimalProject } from "../test/fixtures";
import type {
  AgentReviewChanged,
  AgentReviewMode,
  ProjectView,
} from "../types/project";
import {
  clearAgentReviewSentHere,
  markAgentReviewSentHere,
  useAgentReviewNotice,
} from "./useAgentReviewNotice";

const PATH = "/Users/ada/Episodes/ep-12/episode.sharecut";

function Probe() {
  useAgentReviewNotice();
  return null;
}

function show(mode?: AgentReviewMode, changed?: AgentReviewChanged) {
  const project = minimalProject();
  const view: ProjectView = {
    ...project,
    meta: {
      ...project.meta,
      ...(mode ? { agent_review: mode } : {}),
      ...(changed ? { agent_review_changed: changed } : {}),
    },
  };
  act(() => {
    useDawStore.setState({ project: view, projectPath: PATH });
  });
}

const toast = () => useDawStore.getState().feedbackToast?.message ?? null;

beforeEach(() => {
  clearAgentReviewSentHere();
  useDawStore.setState({
    project: null,
    projectPath: "",
    guestMode: null,
    feedbackToast: null,
  });
});

describe("the cross-surface notice", () => {
  it("says nothing for the first view, whatever the value", () => {
    render(<Probe />);
    show("off");
    expect(toast()).toBeNull();
  });

  it("names a change from the command line", () => {
    render(<Probe />);
    show("required");
    show("off", {
      at: "2026-12-18T14:02:00+00:00",
      actor_kind: "host_person",
      surface: "cli",
    });
    expect(toast()).toBe(
      "AI assistants can now apply edits without asking. Changed from the command line.",
    );
  });

  it("names a change from Studio or another app and the way back", () => {
    render(<Probe />);
    show("off");
    show("required", {
      at: "2026-12-18T14:03:00+00:00",
      actor_kind: "host_person",
      surface: "studio",
    });
    expect(toast()).toBe(
      "AI assistants now wait for your review again. Changed from Studio or another app.",
    );
  });

  it("reacts to a change adopted from the project file, with no journal row", () => {
    render(<Probe />);
    show("required");
    show("off", { at: null, actor_kind: "unknown", surface: "file" });
    expect(toast()).toBe(
      "AI assistants can now apply edits without asking. Changed outside ShareCut.",
    );
  });

  it("consumes its own change seen first after a reload, so a later one from elsewhere speaks", () => {
    render(<Probe />);
    show("required");
    markAgentReviewSentHere(PATH, "off");
    show(undefined);
    show("off");
    show("required", { at: null, actor_kind: "unknown", surface: "file" });
    show("off", { at: null, actor_kind: "unknown", surface: "file" });
    expect(toast()).toBe(
      "AI assistants can now apply edits without asking. Changed outside ShareCut.",
    );
  });

  it("stays silent for the change this window sent", () => {
    render(<Probe />);
    show("required");
    markAgentReviewSentHere(PATH, "off");
    show("off", {
      at: "2026-12-18T14:02:00+00:00",
      actor_kind: "host_person",
      surface: "studio",
    });
    expect(toast()).toBeNull();
  });

  it("speaks for a later change from elsewhere after its own was consumed", () => {
    render(<Probe />);
    show("required");
    markAgentReviewSentHere(PATH, "off");
    show("off");
    show("required", { at: null, actor_kind: "unknown", surface: "file" });
    expect(toast()).toContain("wait for your review again");
  });

  it("stays silent for a guest, whose view has no value, and for an unchanged value", () => {
    render(<Probe />);
    show(undefined);
    show(undefined);
    show("required");
    show("required", { at: null, actor_kind: "unknown", surface: "file" });
    expect(toast()).toBeNull();
  });

  it("does not compare values across two episodes", () => {
    render(<Probe />);
    show("required");
    act(() => {
      useDawStore.setState({ projectPath: "/elsewhere/episode.sharecut" });
    });
    show("off");
    act(() => {
      const project = useDawStore.getState().project as ProjectView;
      useDawStore.setState({
        projectPath: "/other/episode.sharecut",
        project: {
          ...project,
          meta: { ...project.meta, agent_review: "required" },
        },
      });
    });
    expect(toast()).toBeNull();
  });
});
