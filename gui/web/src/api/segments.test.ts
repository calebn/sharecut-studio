import { beforeEach, describe, expect, it, vi } from "vitest";
import { at, first } from "../test/at";
import { ApiError } from "../utils/apiError";
import { submitDocumentCommand } from "./documentEdits";
import { apiFetch, HOST_KEY } from "./http";
import {
  cancelSegmentImport,
  commitSegmentImport,
  type DamagedSegmentRow,
  downloadSegmentFile,
  insertSegment,
  isDamagedSegment,
  loadSegment,
  loadSegmentDrift,
  loadSegments,
  previewSegmentImport,
  previewSegmentInsert,
  previewSegmentUpdate,
  removeSegment,
  SEGMENT_INSERT_APPLIED_KEYS,
  SEGMENT_INSERT_PREVIEW_KEYS,
  type SegmentInsertApplied,
  type SegmentInsertPreview,
  type SegmentRow,
  saveSegment,
  segmentAudioUrl,
  segmentInsertRefusal,
  segmentSaveRefusal,
  stagedClipUrl,
  updateSegment,
} from "./segments";

vi.mock("./http", async (importOriginal) => ({
  ...(await importOriginal<typeof import("./http")>()),
  apiFetch: vi.fn(),
}));

vi.mock("./documentEdits", async (importOriginal) => ({
  ...(await importOriginal<typeof import("./documentEdits")>()),
  submitDocumentCommand: vi.fn(),
}));

const json = (body: unknown) =>
  new Response(JSON.stringify(body), { status: 200 });

beforeEach(() => {
  vi.mocked(apiFetch).mockReset();
  vi.mocked(submitDocumentCommand).mockReset();
});

describe("segment routes", () => {
  it("lists and tells a damaged row from a readable one", async () => {
    const damaged: DamagedSegmentRow = {
      id: "b-2",
      version: 1,
      damaged: true,
      problem: "changed",
      code: "segment_hash_mismatch",
    };
    const ok = { id: "a-1", versions: [1, 2] } as unknown as SegmentRow;
    vi.mocked(apiFetch).mockResolvedValue(json([ok, damaged]));
    const rows = await loadSegments();
    expect(first(vi.mocked(apiFetch).mock.calls)[0]).toBe(HOST_KEY);
    expect(first(vi.mocked(apiFetch).mock.calls)[1]).toEqual({
      host: "/api/segments",
    });
    expect(rows.map(isDamagedSegment)).toEqual([false, true]);
  });

  it("escapes the id when it loads or removes one", async () => {
    vi.mocked(apiFetch).mockResolvedValue(json({}));
    await loadSegment("a/b");
    await removeSegment("a/b");
    const calls = vi.mocked(apiFetch).mock.calls;
    expect(first(calls)[1]).toEqual({ host: "/api/segments/a%2Fb" });
    expect(at(calls, 1)[1]).toEqual({ host: "/api/segments/a%2Fb" });
    expect(at(calls, 1)[2]).toMatchObject({ method: "DELETE" });
  });

  it("loads drift for one project, escaping its path", async () => {
    vi.mocked(apiFetch).mockResolvedValue(json([]));
    expect(await loadSegmentDrift("/p/my ep&x.sharecut")).toEqual([]);
    const call = first(vi.mocked(apiFetch).mock.calls);
    expect(call[0]).toBe(HOST_KEY);
    expect(call[1]).toEqual({
      host: "/api/segments/drift?path=%2Fp%2Fmy%20ep%26x.sharecut",
    });
  });

  it("posts a save and returns the status", async () => {
    vi.mocked(apiFetch).mockResolvedValue(
      json({ status: "added", id: "a-1", version: 1 }),
    );
    const result = await saveSegment({
      path: "/p/ep.sharecut",
      name: "Intro",
      clip_ids: ["c1"],
    });
    expect(result).toEqual({ status: "added", id: "a-1", version: 1 });
    const init = first(vi.mocked(apiFetch).mock.calls)[2];
    expect(init?.method).toBe("POST");
    expect(JSON.parse(init?.body as string)).toEqual({
      path: "/p/ep.sharecut",
      name: "Intro",
      clip_ids: ["c1"],
    });
  });
});

describe("segmentSaveRefusal", () => {
  it("names a save refusal code and ignores every other failure", () => {
    for (const code of [
      "segment_clip_too_short",
      "segment_render_unsupported",
      "segment_busy",
      "segment_write_failed",
      "segment_invalid",
      "segment_name_invalid",
      "segment_selection_empty",
    ])
      expect(segmentSaveRefusal(new ApiError("x", code, 400))).toBe(code);
    expect(segmentSaveRefusal(new ApiError("x", "other", 400))).toBeNull();
    expect(segmentSaveRefusal(new ApiError("x", null, 500))).toBeNull();
    expect(segmentSaveRefusal(new Error("x"))).toBeNull();
    expect(segmentSaveRefusal(undefined)).toBeNull();
  });
});

describe("segmentAudioUrl", () => {
  it("defaults to the first clip of the newest version", () => {
    expect(segmentAudioUrl("a-1")).toBe("/api/segments/a-1/audio?clip=0");
  });

  it("carries the clip and version and escapes the id", () => {
    expect(segmentAudioUrl("a/b", 2, 3)).toBe(
      "/api/segments/a%2Fb/audio?clip=2&version=3",
    );
  });
});

const applied: SegmentInsertApplied = {
  operation: "insert_segment",
  affected_tracks: ["host"],
  clip_count: 1,
  timeline_duration_sec: 12,
  segment_id: "a-1",
  segment_version: 2,
  at: 4,
  duration_sec: 2,
  tracks: { "0": "t1" },
};

const envelope = (result: unknown, head: string | null = "h-9") => ({
  ok: true,
  command: { type: "InsertSegment", payload: { result } },
  history_head_id: head,
});

const preview: SegmentInsertPreview = {
  dry_run: true,
  segment_id: "a-1",
  segment_version: 2,
  at: 4,
  duration_sec: 2,
  timeline_duration_before_sec: 8,
  timeline_duration_after_sec: 10,
  clips_moved: 1,
  clips_added: 2,
  clips_from_segment: 1,
  chapters_moved: [{ title: "Later", from: 6, to: 8 }],
  chapter_added: "Welcome",
  comments_moved: [{ id: "c1", from: 5, to: 7 }],
  pending_edits_moved: 0,
  tracks_added: ["t1"],
  tracks: { "0": "t1" },
  timeline_revision: "tl-0123456789abcdef",
};

describe("segment insert", () => {
  it("unwraps the applied result and the history head from the reply", async () => {
    vi.mocked(submitDocumentCommand).mockResolvedValue(envelope(applied));
    const result = await insertSegment("/p/ep.sharecut", {
      segment_id: "a-1",
      at: "end",
      version: 2,
    });
    expect(result).toEqual({
      queued: false,
      applied,
      historyHead: "h-9",
    });
    expect(submitDocumentCommand).toHaveBeenCalledWith(
      "/p/ep.sharecut",
      "InsertSegment",
      { segment_id: "a-1", at: "end", version: 2 },
      undefined,
    );
  });

  it("reports a queued reply without a result or a head", async () => {
    vi.mocked(submitDocumentCommand).mockResolvedValue({
      ok: true,
      queued: true,
      command_id: "c-1",
      client_seq: 3,
    });
    expect(await insertSegment("/p", { segment_id: "a-1", at: 3.5 })).toEqual({
      queued: true,
      historyHead: null,
    });
    expect(first(vi.mocked(submitDocumentCommand).mock.calls)[2]).toEqual({
      segment_id: "a-1",
      at: 3.5,
    });
  });

  it("forwards the command options including command_id", async () => {
    vi.mocked(submitDocumentCommand).mockResolvedValue(envelope(applied));
    await insertSegment(
      "/p",
      { segment_id: "a-1", at: 1 },
      {
        command_id: "cmd-7",
        refusalInline: "segment_timeline_changed",
      },
    );
    expect(first(vi.mocked(submitDocumentCommand).mock.calls)[3]).toEqual({
      command_id: "cmd-7",
      refusalInline: "segment_timeline_changed",
    });
  });

  it("refuses a reply that holds no insert result", async () => {
    vi.mocked(submitDocumentCommand).mockResolvedValue({ ok: true });
    await expect(
      insertSegment("/p", { segment_id: "a-1", at: 1 }),
    ).rejects.toThrow("missing its result");
    vi.mocked(submitDocumentCommand).mockResolvedValue(
      envelope({ operation: "insert_segment", at: "4" }),
    );
    await expect(
      insertSegment("/p", { segment_id: "a-1", at: 1 }),
    ).rejects.toThrow("malformed");
  });

  it("names a refusal code and ignores every other failure", async () => {
    vi.mocked(submitDocumentCommand).mockRejectedValue(
      new ApiError("no", "segment_hash_mismatch", 400),
    );
    const caught = await insertSegment("/p", {
      segment_id: "a-1",
      at: "start",
    }).catch((e: unknown) => e);
    expect(segmentInsertRefusal(caught)).toBe("segment_hash_mismatch");
    for (const code of [
      "segment_version_invalid",
      "segment_unreadable",
      "segment_busy",
    ])
      expect(segmentInsertRefusal(new ApiError("x", code, 400))).toBe(code);
    expect(segmentInsertRefusal(new ApiError("x", "other", 400))).toBeNull();
    expect(segmentInsertRefusal(new Error("x"))).toBeNull();
    expect(segmentInsertRefusal(null)).toBeNull();
  });

  it("previews through the read-only route, escaping every part", async () => {
    vi.mocked(apiFetch).mockResolvedValue(json(preview));
    const signal = new AbortController().signal;
    const result = await previewSegmentInsert(
      "/p/my ep&x.sharecut",
      { segment_id: "a/b", at: 4, version: 3 },
      signal,
    );
    expect(result).toEqual(preview);
    expect(Object.keys(result).sort()).toEqual(
      SEGMENT_INSERT_PREVIEW_KEYS.filter(
        (k) => k !== "placement" && k !== "chapter_skipped",
      ).sort(),
    );
    const call = first(vi.mocked(apiFetch).mock.calls);
    expect(call[0]).toBe(HOST_KEY);
    expect(call[1]).toEqual({
      host: "/api/segments/a%2Fb/insert-preview?path=%2Fp%2Fmy+ep%26x.sharecut&at=4&version=3",
    });
    expect(call[2]).toMatchObject({ signal });
    expect(submitDocumentCommand).not.toHaveBeenCalled();
  });

  it("rejects a preview with no usable timeline revision", async () => {
    vi.mocked(apiFetch).mockResolvedValue(
      json({ ...preview, timeline_revision: null }),
    );
    await expect(
      previewSegmentInsert("/p", { segment_id: "a-1", at: "end" }),
    ).rejects.toThrow("The segment preview is missing its timeline revision.");
  });

  it("previews the end of the episode on the newest version", async () => {
    vi.mocked(apiFetch).mockResolvedValue(json(preview));
    await previewSegmentInsert("/p", { segment_id: "a-1", at: "end" });
    expect(first(vi.mocked(apiFetch).mock.calls)[1]).toEqual({
      host: "/api/segments/a-1/insert-preview?path=%2Fp&at=end",
    });
  });

  it("lists exactly the keys of the applied fixture", () => {
    expect(Object.keys(applied).sort()).toEqual(
      SEGMENT_INSERT_APPLIED_KEYS.filter(
        (k) =>
          k !== "placement" && k !== "chapter_skipped" && k !== "chapter_added",
      ).sort(),
    );
  });

  it("lists chapter_skipped in both key lists", () => {
    expect(SEGMENT_INSERT_PREVIEW_KEYS).toContain("chapter_skipped");
    expect(SEGMENT_INSERT_APPLIED_KEYS).toContain("chapter_skipped");
  });

  it("keeps a chapter_skipped string and drops any other value", async () => {
    const skip = "Ad break gets no chapter. Intro already starts at 0:12";
    vi.mocked(submitDocumentCommand).mockResolvedValue(
      envelope({ ...applied, chapter_skipped: skip }),
    );
    expect(
      await insertSegment("/p", { segment_id: "a-1", at: 2 }),
    ).toMatchObject({ applied: { ...applied, chapter_skipped: skip } });
    for (const odd of [null, 3, { text: skip }]) {
      vi.mocked(submitDocumentCommand).mockResolvedValue(
        envelope({ ...applied, chapter_skipped: odd }),
      );
      const outcome = await insertSegment("/p", { segment_id: "a-1", at: 2 });
      expect(outcome.queued).toBe(false);
      if (!outcome.queued)
        expect("chapter_skipped" in outcome.applied).toBe(false);
    }
  });

  it("keeps only a string chapter_added from the applied receipt", async () => {
    for (const value of ["Actual title", null, 3, { title: "Wrong" }]) {
      vi.mocked(submitDocumentCommand).mockResolvedValue(
        envelope({ ...applied, chapter_added: value }),
      );
      const outcome = await insertSegment("/p", { segment_id: "a-1", at: 2 });
      expect(outcome.queued).toBe(false);
      if (!outcome.queued) {
        if (typeof value === "string")
          expect(outcome.applied.chapter_added).toBe(value);
        else expect("chapter_added" in outcome.applied).toBe(false);
      }
    }
    expect(SEGMENT_INSERT_APPLIED_KEYS).toContain("chapter_added");
  });

  it("forwards placement only when the request carries it", async () => {
    vi.mocked(submitDocumentCommand).mockResolvedValue(envelope(applied));
    await insertSegment("/p", { segment_id: "a-1", at: 2, version: 1 });
    expect(vi.mocked(submitDocumentCommand).mock.calls.at(-1)?.[2]).toEqual({
      segment_id: "a-1",
      at: 2,
      version: 1,
    });
    vi.mocked(apiFetch).mockResolvedValue(json(preview));
    await previewSegmentInsert("/p", { segment_id: "a-1", at: 2 });
    expect(vi.mocked(apiFetch).mock.calls.at(-1)?.[1]).toEqual({
      host: "/api/segments/a-1/insert-preview?path=%2Fp&at=2",
    });
  });

  it("recognises both placement refusal codes", () => {
    for (const code of [
      "segment_placement_unsupported",
      "segment_placement_invalid",
    ])
      expect(segmentInsertRefusal(new ApiError("x", code, 400))).toBe(code);
  });

  it("sends and previews the own-lane placement, and keeps it in the applied result", async () => {
    vi.mocked(submitDocumentCommand).mockResolvedValue(
      envelope({ ...applied, placement: "own_lane" }),
    );
    const result = await insertSegment("/p", {
      segment_id: "a-1",
      at: 2,
      placement: "own_lane",
    });
    expect(result).toMatchObject({
      queued: false,
      applied: { ...applied, placement: "own_lane" },
    });
    expect(submitDocumentCommand).toHaveBeenCalledWith(
      "/p",
      "InsertSegment",
      { segment_id: "a-1", at: 2, placement: "own_lane" },
      undefined,
    );
    vi.mocked(apiFetch).mockResolvedValue(json(preview));
    await previewSegmentInsert("/p", {
      segment_id: "a-1",
      at: 2,
      placement: "own_lane",
    });
    expect(vi.mocked(apiFetch).mock.calls.at(-1)?.[1]).toEqual({
      host: "/api/segments/a-1/insert-preview?path=%2Fp&at=2&placement=own_lane",
    });
  });
});

describe("segment file routes", () => {
  it("sends the chosen file as the raw body, not a form", async () => {
    const waiting = { token: "a".repeat(32), name: "Cold open" };
    vi.mocked(apiFetch).mockResolvedValue(json(waiting));
    const file = new File(["zip"], "cold.sharecutseg");
    const controller = new AbortController();

    const preview = await previewSegmentImport(file, controller.signal);

    expect(preview).toEqual(waiting);
    const [key, route, init] = first(vi.mocked(apiFetch).mock.calls);
    expect(key).toBe(HOST_KEY);
    expect(route).toEqual({ host: "/api/segments/import/preview" });
    expect(init?.method).toBe("POST");
    expect(init?.body).toBe(file);
    expect(init?.headers).toEqual({
      "Content-Type": "application/octet-stream",
    });
    expect(init?.signal).toBe(controller.signal);
  });

  it("names the chosen file, not the staging file, in a refusal", async () => {
    vi.mocked(apiFetch).mockRejectedValue(
      new ApiError(
        "0123456789abcdef0123456789abcdef.partial is not a segment bundle.",
        "segment_invalid",
        422,
      ),
    );
    await expect(
      previewSegmentImport(new File(["x"], "odd.sharecutseg")),
    ).rejects.toMatchObject({
      message: "odd.sharecutseg is not a segment bundle.",
      code: "segment_invalid",
    });
  });

  it("commits and cancels by token", async () => {
    vi.mocked(apiFetch).mockResolvedValue(
      json({ status: "added", id: "a-1", version: 1 }),
    );
    await expect(commitSegmentImport("tok")).resolves.toEqual({
      status: "added",
      id: "a-1",
      version: 1,
    });
    expect(first(vi.mocked(apiFetch).mock.calls)[1]).toEqual({
      host: "/api/segments/import",
    });
    expect(first(vi.mocked(apiFetch).mock.calls)[2]?.body).toBe(
      '{"token":"tok"}',
    );

    await cancelSegmentImport("tok");
    expect(at(vi.mocked(apiFetch).mock.calls, 1)[1]).toEqual({
      host: "/api/segments/import/tok",
    });
    expect(at(vi.mocked(apiFetch).mock.calls, 1)[2]?.method).toBe("DELETE");
  });

  it("addresses a staged clip like a library clip", () => {
    expect(stagedClipUrl("tok", 2)).toBe(
      "/api/segments/import/tok/audio?clip=2",
    );
  });

  it("downloads the file whole and names it from the server's file name", async () => {
    vi.mocked(apiFetch).mockResolvedValue(
      new Response("zip", {
        headers: {
          "content-disposition": 'attachment; filename="cold-open.sharecutseg"',
        },
      }),
    );
    const { blob, filename } = await downloadSegmentFile("cold-open-1a2b3c4d");
    expect(filename).toBe("cold-open.sharecutseg");
    expect(await blob.text()).toBe("zip");
    expect(first(vi.mocked(apiFetch).mock.calls)[1]).toEqual({
      host: "/api/segments/cold-open-1a2b3c4d/export",
    });
  });

  it("falls back to the id when the server names no file", async () => {
    vi.mocked(apiFetch).mockResolvedValue(new Response("zip"));
    expect((await downloadSegmentFile("a-1")).filename).toBe("a-1.sharecutseg");
  });
});

describe("selected segment update adapter", () => {
  const preview = {
    dry_run: true as const,
    clip_id: "selected",
    track_id: "track",
    segment_id: "intro",
    segment_name: "Intro",
    installed_version: 1,
    target_version: 2,
    installed_content_sha256: "a".repeat(64),
    target_content_sha256: "b".repeat(64),
    timeline_start: 1,
    duration_sec: 2,
    revision: "exact-revision",
  };

  it("previews the exact selected clip and refuses an unexpected returned occurrence", async () => {
    vi.mocked(apiFetch)
      .mockResolvedValueOnce(json(preview))
      .mockResolvedValueOnce(json({ ...preview, clip_id: "other" }));
    expect(await previewSegmentUpdate("/p", "selected", 2)).toEqual(preview);
    expect(apiFetch).toHaveBeenCalledWith(
      HOST_KEY,
      {
        host: "/api/segments/updates/preview?path=%2Fp&clip_id=selected&version=2",
      },
      { signal: undefined },
    );
    expect(submitDocumentCommand).not.toHaveBeenCalled();
    await expect(previewSegmentUpdate("/p", "selected", 2)).rejects.toThrow(
      /selected clip/,
    );
  });

  it("applies the exact preview revision through one existing document command", async () => {
    vi.mocked(submitDocumentCommand).mockResolvedValue({
      command: {
        payload: {
          result: {
            operation: "update_segment",
            clip_id: "selected",
            target_version: 2,
          },
        },
      },
      history_head_id: "h1",
    });
    await expect(
      updateSegment("/p", preview, { command_id: "one" }),
    ).resolves.toMatchObject({ queued: false });
    expect(submitDocumentCommand).toHaveBeenCalledWith(
      "/p",
      "UpdateSegment",
      {
        clip_id: "selected",
        version: 2,
        expected_revision: "exact-revision",
      },
      { command_id: "one" },
    );
    vi.mocked(submitDocumentCommand).mockResolvedValue({ queued: true });
    await expect(updateSegment("/p", preview)).resolves.toEqual({
      queued: true,
      historyHead: null,
    });
  });
});
