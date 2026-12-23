import { describe, expect, it } from "vitest";
import { ApiError } from "../utils/apiError";
import {
  GENERIC_FAILURE,
  holdingEpisodes,
  STORAGE_ERROR_COPY,
  storageCodeCopy,
} from "./storageCopy";

const SOURCES = import.meta.glob(
  [
    "../../../../src/podcast_mcp/services/**/storage*.py",
    "../../../../src/podcast_mcp/services/jobs/restore_job.py",
    "../../../../src/podcast_mcp/gui/routes/storage.py",
    "../../../../src/podcast_mcp/util/object_store.py",
  ],
  { query: "?raw", import: "default", eager: true },
) as Record<string, string>;

/** Per-file sync codes (`fileReason`) and the routes' catch-all, which reads as the generic line. */
const NOT_A_SHEET_LINE = /^storage_(sync_(?!running|local)|refused$)/;

describe("storage error copy", () => {
  it("has a line for every storage code the host can send", () => {
    const codes = new Set(
      Object.values(SOURCES).flatMap((source) =>
        [...source.matchAll(/code="(storage_[a-z_]+)"/g)].map((m) => m[1]!),
      ),
    );
    expect(codes.size).toBeGreaterThan(8);
    expect(
      [...codes].filter(
        (code) => !NOT_A_SHEET_LINE.test(code) && !STORAGE_ERROR_COPY[code],
      ),
    ).toEqual([]);
  });

  it("never shows the service's own message", () => {
    expect(storageCodeCopy("something_new")).toBe(GENERIC_FAILURE);
    expect(storageCodeCopy(null)).toBe(GENERIC_FAILURE);
  });

  it("names the episodes that keep a bucket", () => {
    const refused = new ApiError("no", "storage_released_sources", 409, null, {
      detail: { detail: "no", projects: ["ep-11"] },
    });
    expect(holdingEpisodes(refused)).toEqual(["ep-11"]);
    expect(holdingEpisodes(new Error("no"))).toEqual([]);
  });
});
