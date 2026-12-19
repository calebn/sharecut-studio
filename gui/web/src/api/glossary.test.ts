import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "../utils/apiError";
import {
  addGlossaryEntry,
  listGlossaryEntries,
  removeGlossaryEntry,
  suggestGlossaryEntry,
} from "./glossary";

const json = (body: unknown, status = 200, code?: string) =>
  new Response(JSON.stringify(body), {
    status,
    headers: {
      "Content-Type": "application/json",
      ...(code ? { "X-Sharecut-Error-Code": code } : {}),
    },
  });

const ENTRY = {
  id: "entry-1",
  match: "wazoo",
  replace: "Wazzu",
  match_type: "word",
  scope: "episode",
  added_at: "2026-01-01T00:00:00Z",
};

afterEach(() => vi.restoreAllMocks());

describe("word list client", () => {
  it("posts the suggestion pair with the project path and the abort signal", async () => {
    const fetch = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValue(
        json({ suggest: true, reason: null, entry: ENTRY, already: false }),
      );
    const controller = new AbortController();
    const reply = await suggestGlossaryEntry(
      "/tmp/ep",
      "wazoo",
      "Wazzu",
      controller.signal,
    );
    expect(reply.entry?.replace).toBe("Wazzu");
    const [url, init] = fetch.mock.calls[0]!;
    expect(url).toBe("/api/transcript/glossary/suggest");
    expect(init?.method).toBe("POST");
    expect(init?.signal).toBe(controller.signal);
    expect(JSON.parse(init?.body as string)).toEqual({
      path: "/tmp/ep",
      heard: "wazoo",
      corrected: "Wazzu",
    });
  });

  it("posts an add to the list route", async () => {
    const fetch = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValue(
        json({ added: true, already: false, entry: ENTRY, message: "ok" }),
      );
    expect((await addGlossaryEntry("/tmp/ep", "a b", "c d")).added).toBe(true);
    const [url, init] = fetch.mock.calls[0]!;
    expect(url).toBe("/api/transcript/glossary");
    expect(JSON.parse(init?.body as string)).toEqual({
      path: "/tmp/ep",
      heard: "a b",
      corrected: "c d",
    });
  });

  it("deletes an entry by its encoded id and path, and resolves removed false", async () => {
    const fetch = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValue(json({ removed: false, entry: null }));
    expect(await removeGlossaryEntry("/tmp/my ep", "a/b")).toEqual({
      removed: false,
      entry: null,
    });
    const [url, init] = fetch.mock.calls[0]!;
    expect(url).toBe("/api/transcript/glossary/a%2Fb?path=%2Ftmp%2Fmy%20ep");
    expect(init?.method).toBe("DELETE");
  });

  it("gets the list with the encoded path and the abort signal", async () => {
    const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(
      json({
        scope: "episode",
        entries: [{ ...ENTRY, active: true }],
        limit: 200,
      }),
    );
    const controller = new AbortController();
    const reply = await listGlossaryEntries("/tmp/my ep", controller.signal);
    expect(reply.entries).toHaveLength(1);
    expect(reply.limit).toBe(200);
    const [url, init] = fetch.mock.calls[0]!;
    expect(url).toBe("/api/transcript/glossary?path=%2Ftmp%2Fmy%20ep");
    expect(init?.method ?? "GET").toBe("GET");
    expect(init?.signal).toBe(controller.signal);
  });

  it("refuses share and recording keys without sending a request", async () => {
    const fetch = vi.spyOn(globalThis, "fetch");
    for (const key of ["share:abc", "record:abc"]) {
      await expect(suggestGlossaryEntry(key, "a", "b")).rejects.toThrow(
        "only available to the host",
      );
      await expect(addGlossaryEntry(key, "a", "b")).rejects.toThrow(
        "only available to the host",
      );
      await expect(removeGlossaryEntry(key, "id")).rejects.toThrow(
        "only available to the host",
      );
      await expect(listGlossaryEntries(key)).rejects.toThrow(
        "only available to the host",
      );
    }
    expect(fetch).not.toHaveBeenCalled();
  });

  it.each([
    [422, "glossary_not_learnable"],
    [409, "glossary_conflict"],
    [409, "glossary_full"],
    [503, "project_busy"],
  ])("passes the %i %s code through", async (status, code) => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      json({ detail: "no" }, status, code),
    );
    const failure = await addGlossaryEntry("/tmp/ep", "a", "b").catch(
      (e: unknown) => e,
    );
    expect(failure).toBeInstanceOf(ApiError);
    expect((failure as ApiError).code).toBe(code);
    expect((failure as ApiError).status).toBe(status);
  });
});
