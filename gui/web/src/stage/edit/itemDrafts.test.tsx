import { act, fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import * as api from "../../api";
import { useDawStore } from "../../state/dawStore";
import { collectUnsent } from "../../state/unsentText";
import {
  minimalProject,
  pendingEditView,
  sampleComment,
} from "../../test/fixtures";
import { CommentThread } from "./CommentThread";
import { PendingEditBody } from "./PendingEditBody";

vi.mock("../../api", async (original) => ({
  ...(await original<typeof import("../../api")>()),
  addCommentReply: vi.fn(async () => ({})),
}));

const edits = [pendingEditView({ id: "e1" }), pendingEditView({ id: "e2" })];
const open = (path: string) =>
  useDawStore.getState().hydrate(
    path,
    minimalProject({
      comments: ["a", "b"].map((id) => ({
        ...sampleComment(),
        id,
        replies: [],
      })),
      pending_edits: edits,
    }),
  );
const type = (text: string) =>
  fireEvent.change(screen.getByRole("textbox", { name: /reply|question/i }), {
    target: { value: text },
  });
const box = () => screen.getByRole("textbox", { name: /reply|question/i });

beforeEach(() => {
  vi.mocked(api.addCommentReply).mockClear();
  open("/tmp/ep");
});

it("keeps a reply after a look at another comment, until it is sent", async () => {
  const { rerender } = render(<CommentThread key="a" commentId="a" />);
  type("Cut this at 0:05");
  rerender(<CommentThread key="b" commentId="b" />);
  expect(box()).toHaveValue("");
  rerender(<CommentThread key="a" commentId="a" />);
  expect(box()).toHaveValue("Cut this at 0:05");
  expect(collectUnsent()).toEqual([
    { label: "Your reply", text: "Cut this at 0:05" },
  ]);
  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name: /^reply$/i }));
  });
  expect(api.addCommentReply).toHaveBeenCalledOnce();
  expect(box()).toHaveValue("");
  expect(collectUnsent()).toEqual([]);
});

it("keeps a question after a look at another suggestion", () => {
  const { rerender } = render(<PendingEditBody edit={edits[0]!} />);
  type("Why cut this?");
  rerender(<PendingEditBody edit={edits[1]!} />);
  expect(box()).toHaveValue("");
  rerender(<PendingEditBody edit={edits[0]!} />);
  expect(box()).toHaveValue("Why cut this?");
});

it("keeps drafts of different projects apart", () => {
  const { unmount } = render(<CommentThread commentId="a" />);
  type("For the first show");
  unmount();
  open("/tmp/ep2");
  render(<CommentThread commentId="a" />);
  expect(box()).toHaveValue("");
  expect(collectUnsent()).toEqual([]);
});
