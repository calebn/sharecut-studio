import { afterEach, describe, expect, it, vi } from "vitest";
import { cachedFetchArrayBuffer } from "./chunkCache";
import type { ImmutableChunkRef } from "./proxyMath";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const ref: ImmutableChunkRef = {
  kind: "track",
  artifactId: "host",
  hash: "a".repeat(64),
  index: 0,
  url: "/x/0",
};

function stubFetch() {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response(new Uint8Array([1, 2, 3]))),
  );
}

describe("chunk fetch clone", () => {
  it("does not clone the response when the browser gives no cache", async () => {
    vi.stubGlobal("caches", {
      open: async () => {
        throw new Error("blocked");
      },
      delete: async () => true,
    });
    stubFetch();
    const clone = vi.spyOn(Response.prototype, "clone");
    const bytes = await cachedFetchArrayBuffer("share:gaps-no-cache", ref);
    expect([...new Uint8Array(bytes)]).toEqual([1, 2, 3]);
    expect(clone).not.toHaveBeenCalled();
  });

  it("clones the response once when a cache is open", async () => {
    const put = vi.fn(async () => undefined);
    vi.stubGlobal("caches", {
      open: async () => ({
        match: async () => undefined,
        put,
        keys: async () => [],
        delete: async () => true,
      }),
      delete: async () => true,
    });
    stubFetch();
    const clone = vi.spyOn(Response.prototype, "clone");
    await cachedFetchArrayBuffer("share:gaps-cache", ref);
    expect(clone).toHaveBeenCalledTimes(1);
    expect(put).toHaveBeenCalledTimes(1);
  });
});
