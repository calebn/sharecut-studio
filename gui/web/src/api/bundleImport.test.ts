import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "../utils/apiError";
import { type BundleBase, stageBundle } from "./bundleImport";
import { apiFetch } from "./http";

vi.mock("./http", async (importOriginal) => ({
  ...(await importOriginal<typeof import("./http")>()),
  apiFetch: vi.fn(),
}));

beforeEach(() => {
  vi.mocked(apiFetch).mockReset();
});

const STAGING_PARTIAL = `${"a".repeat(32)}.partial`;

describe("stageBundle refusal filename replacement", () => {
  it.each<[BundleBase, string]>([
    ["/api/kits/import", "ep-$&.sharecutkit"],
    ["/api/kits/import", "ep-$$.sharecutkit"],
    ["/api/kits/import", "ep-$`.sharecutkit"],
    ["/api/kits/import", "ep-$'.sharecutkit"],
    ["/api/kits/import", "ep-$1.sharecutkit"],
    ["/api/kits/import", "mix-$&-$$-$`-$'-$1.sharecutkit"],
    ["/api/segments/import", "mix-$&-$$-$`-$'-$1.sharecutseg"],
  ])(
    "keeps special replacement sequences verbatim for %s (%s)",
    async (base, filename) => {
      const refusal = new ApiError(
        `Before ${STAGING_PARTIAL} is not a bundle.`,
        base === "/api/kits/import"
          ? "kit_bundle_invalid"
          : "segment_bundle_invalid",
        422,
        null,
        { detail: "bad" },
        5,
      );
      vi.mocked(apiFetch).mockRejectedValue(refusal);

      const failure: unknown = await stageBundle(
        base,
        new File(["x"], filename),
      ).catch((error: unknown) => error);

      expect(failure).toBeInstanceOf(ApiError);
      if (!(failure instanceof ApiError)) throw new Error("expected ApiError");
      expect(failure.message).toBe(`Before ${filename} is not a bundle.`);
      expect(failure.message).not.toContain(STAGING_PARTIAL);
      expect(failure.message).not.toContain(".partial");
      expect(failure).toMatchObject({
        code: refusal.code,
        status: 422,
        model: null,
        body: { detail: "bad" },
        retryAfterSec: 5,
      });
    },
  );
});
