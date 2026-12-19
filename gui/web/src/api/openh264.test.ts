import { afterEach, describe, expect, it, vi } from "vitest";
import { openH264Status } from "../test/openh264Fixtures";
import {
  disableOpenH264,
  enableOpenH264,
  fetchOpenH264Status,
  uninstallOpenH264,
} from "./openh264";

function reply(body: unknown, init?: ResponseInit) {
  return vi.spyOn(globalThis, "fetch").mockResolvedValue(
    new Response(JSON.stringify(body), {
      status: 200,
      headers: { "Content-Type": "application/json" },
      ...init,
    }),
  );
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe("OpenH264 adapter", () => {
  it("reads the status without caching and passes the signal", async () => {
    const status = openH264Status();
    const spy = reply(status);
    const controller = new AbortController();
    await expect(fetchOpenH264Status(controller.signal)).resolves.toEqual(
      status,
    );
    const [url, init] = spy.mock.calls[0]!;
    expect(url as string).toBe("/api/video/openh264/status");
    expect(init?.signal).toBe(controller.signal);
    expect(init?.cache).toBe("no-store");
  });

  it("refuses a status body of the wrong shape", async () => {
    reply({ view: null });
    await expect(fetchOpenH264Status()).rejects.toThrow(/unreadable/);
  });

  it.each([
    [
      "enable",
      () => enableOpenH264({ acknowledgedCiscoNotice: true }),
      { acknowledged_cisco_notice: true },
    ],
    [
      "enable",
      () => enableOpenH264({ acknowledgedCiscoNotice: false }),
      { acknowledged_cisco_notice: false },
    ],
    ["disable", () => disableOpenH264(), {}],
    ["uninstall", () => uninstallOpenH264(), {}],
  ])(
    "posts %s and returns the status in the reply",
    async (action, call, body) => {
      const status = openH264Status();
      const spy = reply({ status, action, downloaded_bytes: 0 });
      await expect(call()).resolves.toEqual(status);
      const [url, init] = spy.mock.calls[0]!;
      expect(url as string).toBe(`/api/video/openh264/${action}`);
      expect(init?.method).toBe("POST");
      expect(JSON.parse(init?.body as string)).toEqual(body);
    },
  );

  it("throws the coded host error for a refused change", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(
        JSON.stringify({ detail: "Cisco notice acknowledgment is required" }),
        {
          status: 409,
          headers: {
            "Content-Type": "application/json",
            "X-Sharecut-Error-Code": "openh264_consent_required",
          },
        },
      ),
    );
    await expect(
      enableOpenH264({ acknowledgedCiscoNotice: false }),
    ).rejects.toMatchObject({
      code: "openh264_consent_required",
      status: 409,
    });
  });

  it("refuses a reply with no readable status", async () => {
    reply({ action: "enable", downloaded_bytes: 0 });
    await expect(disableOpenH264()).rejects.toThrow(/unreadable/);
  });
});
