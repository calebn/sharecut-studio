import { beforeEach, expect, it, vi } from "vitest";

vi.mock("../services/commandQueue", () => ({
  submitQueuedDocumentCommand: vi.fn(async () => ({})),
}));

import { submitQueuedDocumentCommand } from "../services/commandQueue";
import { useDawStore } from "../state/dawStore";
import { minimalProject } from "../test/fixtures";
import { parseHistoryEntryId } from "../types/project";
import { addChapter, deleteChapter, updateChapter } from "./chapterEdits";
import { setEnvelope, splitAtTime } from "./documentEdits";
import {
  addSocialClip,
  duplicateSegment,
  moveSegment,
  pasteSegment,
  updateSocialClip,
} from "./documentSegmentEdits";

const EP = "/tmp/ep";

beforeEach(() => {
  const project = minimalProject({ project_path: EP });
  useDawStore.setState({
    projectPath: EP,
    project: {
      ...project,
      history: { ...project.history, head_id: parseHistoryEntryId("seen")! },
    },
  });
});

it.each<[string, () => Promise<unknown>]>([
  ["splitAtTime", () => splitAtTime(EP, 5)],
  ["duplicateSegment", () => duplicateSegment(EP, 1, 2, 3)],
  ["moveSegment", () => moveSegment(EP, 1, 2, 3)],
  ["pasteSegment", () => pasteSegment(EP, 1, 2, [], "ripple")],
  ["setEnvelope", () => setEnvelope(EP, "host", [], [])],
  ["addChapter", () => addChapter(EP, 1, "One")],
  ["updateChapter", () => updateChapter(EP, 1, "One", 2, "Two")],
  ["deleteChapter", () => deleteChapter(EP, 1, "One")],
  ["addSocialClip", () => addSocialClip(EP, "host", 1, 2)],
  ["updateSocialClip", () => updateSocialClip(EP, "clip", 1, 2)],
])("%s says which show its times are from", async (_name, send) => {
  await send();
  expect(vi.mocked(submitQueuedDocumentCommand)).toHaveBeenLastCalledWith(
    EP,
    expect.any(String),
    expect.objectContaining({ times_head_id: "seen" }),
    expect.toBeOneOf([undefined, expect.anything()]),
  );
});
