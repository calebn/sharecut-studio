import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { noteGuestSignIn } from "../state/editHold";
import type { OutboxRow } from "../state/outboxStore";
import { sampleComment } from "../test/fixtures";
import { parseHistoryEntryId } from "../types/project";
import { addCommentReply, createComment, sendGuestPost } from "./comments";
import { subscribeLinkDoubt } from "./linkState";

const merged = vi.hoisted(() => ({
  comment: vi.fn(),
  reply: vi.fn(),
}));
vi.mock("../document/applyDocumentUpdate", () => ({
  mergeReturnedComment: merged.comment,
  mergeReturnedReply: merged.reply,
  mergeGuestActionDone: vi.fn(),
}));
const outbox = vi.hoisted(() => ({
  appendOutbox: vi.fn(async () => true),
  waiting: [] as unknown[],
}));
vi.mock("../state/outboxStore", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../state/outboxStore")>()),
  appendOutbox: outbox.appendOutbox,
  loadOutbox: async () => outbox.waiting,
  requestOutboxDrain: drain,
}));
const drain = vi.hoisted(() => vi.fn());
const reach = vi.hoisted(() => ({ cause: null as "host" | "device" | null }));
vi.mock("../state/hostReach", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../state/hostReach")>()),
  hostCauseNow: () => reach.cause,
}));

const KEY = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";
const commentRow: OutboxRow = {
  id: KEY,
  kind: "comment",
  body: "Hello",
  author: "Ana",
  created_at: 5,
  anchor: {
    timeline_start: 12,
    timeline_end: 14,
    timeline_spans: [{ start: 12, end: 14 }],
    track_ids: ["t1"],
    edit_decision_id: null,
  },
};
const replyRow: OutboxRow = {
  id: KEY,
  kind: "reply",
  body: "Thanks",
  author: "Ana",
  created_at: 6,
  parent_comment_id: "c1",
};

type Seen = { url: string; body: unknown };
let seen: Seen[];
let answer: () => Promise<Response>;

const json = (status: number, body: unknown, code?: string) =>
  new Response(JSON.stringify(body), {
    status,
    headers: code ? { "X-Sharecut-Error-Code": code } : {},
  });

beforeEach(() => {
  seen = [];
  reach.cause = null;
  merged.comment.mockReset();
  merged.reply.mockReset();
  outbox.appendOutbox.mockClear();
  outbox.waiting = [];
  drain.mockClear();
  answer = async () => json(200, { comment: sampleComment({ id: "g-s-1" }) });
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: string, init?: RequestInit) => {
      seen.push({
        url: input,
        body: typeof init?.body === "string" ? JSON.parse(init.body) : null,
      });
      return answer();
    }),
  );
});
afterEach(() => {
  vi.unstubAllGlobals();
  noteGuestSignIn("tok", false);
});

describe("sendGuestPost", () => {
  it("sends a comment with its key and everything it was anchored to", async () => {
    const outcome = await sendGuestPost("tok", commentRow);
    expect(outcome).toMatchObject({ status: "sent" });
    expect(seen).toEqual([
      {
        url: "/api/review/tok/comments",
        body: {
          comment_id: KEY,
          body: "Hello",
          author: "Ana",
          timeline_start: 12,
          timeline_end: 14,
          edit_decision_id: null,
          track_ids: ["t1"],
          timeline_spans: [{ start: 12, end: 14 }],
        },
      },
    ]);
    expect(merged.comment).toHaveBeenCalledOnce();
  });

  it("sends a reply to the comment the server named, with its own key", async () => {
    answer = async () =>
      json(200, { comment_id: "c1", reply: { id: "g-s-1", body: "Thanks" } });
    const outcome = await sendGuestPost("tok", replyRow, "c 1");
    expect(outcome).toMatchObject({ status: "sent" });
    expect(seen[0]).toEqual({
      url: "/api/review/tok/comments/c%201/replies",
      body: { reply_id: KEY, body: "Thanks", author: "Ana" },
    });
    expect(merged.reply).toHaveBeenCalledWith("c1", expect.anything());
  });

  it("forwards returned reply time_mentions into mergeReturnedReply", async () => {
    const mentions = [
      {
        char_start: 0,
        char_end: 4,
        original_text: "0:10",
        reply_id: "g-s-1",
        timeline_sec: 10,
        audio_removed: false,
      },
    ];
    answer = async () =>
      json(200, {
        comment_id: "c1",
        reply: { id: "g-s-1", body: "0:10" },
        time_mentions: mentions,
      });
    const outcome = await sendGuestPost("tok", replyRow, "c1");
    expect(outcome).toMatchObject({ status: "sent" });
    expect(merged.reply).toHaveBeenCalledWith(
      "c1",
      { id: "g-s-1", body: "0:10" },
      mentions,
    );
  });

  it("does not send a reply whose comment has no server id yet", async () => {
    expect(await sendGuestPost("tok", replyRow)).toMatchObject({
      status: "retry",
      keep: true,
    });
    expect(seen).toEqual([]);
  });

  it.each([
    [
      "no network",
      () => Promise.reject(new TypeError("fetch failed")),
      "retry",
      true,
    ],
    ["the relay says 502", async () => json(502, {}), "retry", true],
    ["the relay says 504", async () => json(504, {}), "retry", true],
    ["a 503 from the relay", async () => json(503, {}), "retry", true],
    ["a busy host", async () => json(503, {}, "project_busy"), "retry", true],
    ["a rate limit", async () => json(429, {}), "retry", true],
    [
      "a sign-in that ran out",
      async () => json(401, {}, "authentication_required"),
      "retry",
      true,
    ],
    ["a request timeout", async () => json(408, {}), "retry", true],
    [
      "an answer that cannot be read",
      async () => new Response("<html>", { status: 200 }),
      "retry",
      true,
    ],
    [
      "a server error",
      async () => json(500, { detail: "boom" }),
      "retry",
      false,
    ],
    [
      "a link that is gone",
      async () => json(404, {}, "share_not_found"),
      "retry",
      false,
    ],
    [
      "a published version that is briefly missing",
      async () => json(404, {}, "review_version_not_found"),
      "retry",
      true,
    ],
    [
      "an unavailable pinned published version",
      async () => json(409, {}, "frozen_review_view_unavailable"),
      "retry",
      true,
    ],
    ["a 404 with no code", async () => json(404, {}), "refused", undefined],
    [
      "a link that no longer comments",
      async () => json(403, {}, "share_capability_required"),
      "refused",
      undefined,
    ],
    [
      "a body that is too long",
      async () => json(422, {}),
      "refused",
      undefined,
    ],
    [
      "a comment that is gone",
      async () => json(404, {}, "comment_not_found"),
      "refused",
      undefined,
    ],
  ])("treats %s as %s", async (_name, respond, status, keep) => {
    answer = respond as () => Promise<Response>;
    const outcome = await sendGuestPost("tok", commentRow);
    expect(outcome.status).toBe(status);
    if (outcome.status === "retry") expect(outcome.keep).toBe(keep);
  });

  it("gives up on a send that is not answered, and counts it as kept", async () => {
    vi.useFakeTimers();
    try {
      vi.mocked(fetch).mockImplementation(
        (_input, init) =>
          new Promise((_resolve, reject) => {
            init?.signal?.addEventListener("abort", () =>
              reject(init.signal?.reason),
            );
          }),
      );
      const pending = sendGuestPost("tok", commentRow);
      await vi.advanceTimersByTimeAsync(15_000);
      expect(await pending).toMatchObject({ status: "retry", keep: true });
    } finally {
      vi.useRealTimers();
    }
  });
});

describe("a guest's new comment", () => {
  const post = () =>
    createComment("share:tok", {
      body: "Hello",
      author: "Ana",
      timelineStart: 12,
      postKey: KEY,
    });

  it("is posted when the host answers", async () => {
    expect(await post()).toMatchObject({ id: "g-s-1" });
    expect(outbox.appendOutbox).not.toHaveBeenCalled();
  });

  it("is kept under the key it was sent with when the host does not answer", async () => {
    answer = () => Promise.reject(new TypeError("fetch failed"));
    expect(await post()).toEqual({ kept: true, id: KEY });
    expect(outbox.appendOutbox).toHaveBeenCalledWith(
      "tok",
      expect.objectContaining({ id: KEY, kind: "comment", body: "Hello" }),
    );
  });

  it("is kept at once, with no request, while the host is known to be away", async () => {
    reach.cause = "host";
    expect(await post()).toEqual({ kept: true, id: KEY });
    expect(seen).toEqual([]);
  });

  it("is kept with no more requests while the link asks for a sign-in", async () => {
    answer = async () => json(401, {}, "authentication_required");
    expect(await post()).toEqual({ kept: true, id: KEY });
    expect(await post()).toEqual({ kept: true, id: KEY });
    expect(seen).toHaveLength(1);
  });

  it("stays in the field with the host's words when it is refused", async () => {
    answer = async () =>
      json(403, { detail: "No comments here." }, "share_capability_required");
    await expect(post()).rejects.toMatchObject({
      status: 403,
      message: "No comments here.",
    });
    expect(outbox.appendOutbox).not.toHaveBeenCalled();
  });

  it("stays in the field after a server error, to be tried again under the same key", async () => {
    answer = async () => json(500, { detail: "boom" });
    await expect(post()).rejects.toMatchObject({ status: 500 });
    expect(outbox.appendOutbox).not.toHaveBeenCalled();
  });

  it("stays in the field when this browser cannot keep it", async () => {
    answer = () => Promise.reject(new TypeError("fetch failed"));
    outbox.appendOutbox.mockResolvedValueOnce(false);
    await expect(post()).rejects.toMatchObject({ code: "network_error" });
  });
});

describe("a guest's reply", () => {
  it.each([
    [
      "the host does not answer",
      () => Promise.reject(new TypeError("fetch failed")),
    ],
    [
      "the published version is unavailable",
      async () => json(409, {}, "frozen_review_view_unavailable"),
    ],
  ])("is kept for later when %s", async (_example, respond) => {
    answer = respond;
    const kept = await addCommentReply("share:tok", "c1", {
      timesHeadId: null,
      body: "Thanks",
      author: "Ana",
      postKey: KEY,
    });
    expect(kept).toEqual({ kept: true, id: KEY });
    expect(outbox.appendOutbox).toHaveBeenCalledWith(
      "tok",
      expect.objectContaining({ kind: "reply", parent_comment_id: "c1" }),
    );
  });

  it("says which show its times are from, also when it is sent later", async () => {
    const timesHeadId = parseHistoryEntryId("seen")!;
    answer = async () =>
      json(200, { comment_id: "c1", reply: { id: "g-s-1", body: "0:10" } });
    const reply = { body: "0:10", author: "Ana", timesHeadId };
    await addCommentReply("share:tok", "c1", reply);
    await sendGuestPost(
      "tok",
      { ...replyRow, times_head_id: timesHeadId },
      "c1",
    );
    expect(seen.map((sent) => sent.body)).toEqual([
      expect.objectContaining({ times_head_id: "seen" }),
      expect.objectContaining({ times_head_id: "seen" }),
    ]);
  });

  it("returns nothing once it is posted", async () => {
    answer = async () =>
      json(200, { comment_id: "c1", reply: { id: "g-s-1", body: "Thanks" } });
    expect(
      await addCommentReply("share:tok", "c1", {
        timesHeadId: null,
        body: "Thanks",
        author: "Ana",
      }),
    ).toBeUndefined();
  });
});

describe("a post made while older ones wait", () => {
  it("waits its turn behind them and asks for a pass, even when the host answers", async () => {
    outbox.waiting = [commentRow];
    const kept = await createComment("share:tok", {
      body: "Next",
      author: "Ana",
      timelineStart: 3,
    });
    expect(kept).toMatchObject({ kept: true });
    expect(seen).toEqual([]);
    expect(outbox.appendOutbox).toHaveBeenCalledOnce();
    expect(drain).toHaveBeenCalledWith("tok");
  });

  it("sends at once when nothing waits", async () => {
    await createComment("share:tok", {
      body: "Now",
      author: "Ana",
      timelineStart: 3,
    });
    expect(seen).toHaveLength(1);
    expect(drain).not.toHaveBeenCalled();
  });

  it("puts a reply behind a waiting comment too", async () => {
    outbox.waiting = [commentRow];
    const kept = await addCommentReply("share:tok", "c1", {
      timesHeadId: null,
      body: "Thanks",
      author: "Ana",
    });
    expect(kept).toMatchObject({ kept: true });
    expect(seen).toEqual([]);
  });
});

describe("an answer that landed without its post", () => {
  it("is kept to be sent again under the same key, not thrown as a type error", async () => {
    answer = async () => json(200, {});
    expect(await sendGuestPost("tok", commentRow)).toMatchObject({
      status: "retry",
      keep: true,
    });
    answer = async () => json(200, { comment_id: "c1" });
    expect(await sendGuestPost("tok", replyRow, "c1")).toMatchObject({
      status: "retry",
      keep: true,
    });
    expect(merged.comment).not.toHaveBeenCalled();
    expect(merged.reply).not.toHaveBeenCalled();
  });
});

describe("a post sent to a link that is gone", () => {
  it("is not kept, and puts the link in doubt so the cover hands the words back", async () => {
    const doubted: string[] = [];
    const stop = subscribeLinkDoubt((token) => doubted.push(token));
    answer = async () => json(404, { detail: "Gone" }, "share_not_found");
    expect(await sendGuestPost("tok", commentRow)).toMatchObject({
      status: "retry",
      keep: false,
    });
    stop();
    expect(doubted).toEqual(["tok"]);
  });
});
