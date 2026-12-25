import {
  afterEach,
  beforeEach,
  describe,
  expect,
  it,
  type Mock,
  vi,
} from "vitest";
import { first } from "../test/at";
import { shareOrSave } from "./shareOrSave";

const FILE = { blob: new Blob(["zip"]), filename: "a.sharecutkit" };

function device(options: {
  coarse: boolean;
  canShare?: boolean;
  share?: (data: ShareData) => Promise<void>;
}) {
  vi.stubGlobal(
    "matchMedia",
    vi.fn(() => ({ matches: options.coarse })),
  );
  Object.assign(navigator, {
    canShare:
      options.canShare === undefined
        ? undefined
        : (data: ShareData) => canShare(data) ?? options.canShare,
    share: options.share,
  });
}

let clicked: string[];
let hrefs: string[];
let canShare: Mock<(data: ShareData) => boolean | undefined>;

beforeEach(() => {
  clicked = [];
  hrefs = [];
  canShare = vi.fn<(data: ShareData) => boolean | undefined>();
  URL.createObjectURL = vi.fn(() => "blob:x");
  URL.revokeObjectURL = vi.fn();
  vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (
    this: HTMLAnchorElement,
  ) {
    clicked.push(this.download);
    hrefs.push(this.href);
  });
});

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  Object.assign(navigator, { canShare: undefined, share: undefined });
});

describe("shareOrSave", () => {
  it("shares the file on a touch device that can share it", async () => {
    const share = vi.fn(async () => {});
    device({ coarse: true, canShare: true, share });
    expect(await shareOrSave(FILE)).toEqual({ kind: "shared" });
    expect(share).toHaveBeenCalledOnce();
    const [data] = first(share.mock.calls) as unknown as [{ files: File[] }];
    expect(data.files).toHaveLength(1);
    expect(first(data.files).name).toBe("a.sharecutkit");
    expect(first(data.files).type).toBe("application/zip");
    expect(clicked).toEqual([]);
  });

  it("shares the file with the type the server sent", async () => {
    const share = vi.fn(async () => {});
    device({ coarse: true, canShare: true, share });
    const kit = new Blob(["zip"], { type: "application/vnd.sharecut.kit+zip" });
    await shareOrSave({ blob: kit, filename: "a.sharecutkit" });
    const [data] = first(share.mock.calls) as unknown as [{ files: File[] }];
    expect(first(data.files).type).toBe("application/vnd.sharecut.kit+zip");
  });

  it("lets the caller's type win over the server's", async () => {
    const share = vi.fn(async () => {});
    device({ coarse: true, canShare: true, share });
    const blob = new Blob(["{}"], { type: "text/plain" });
    await shareOrSave({ blob, filename: "a.json", type: "application/json" });
    const [data] = first(share.mock.calls) as unknown as [{ files: File[] }];
    expect(first(data.files).type).toBe("application/json");
  });

  it("treats a closed share sheet as a cancel and saves nothing", async () => {
    device({
      coarse: true,
      canShare: true,
      share: async () => {
        throw new DOMException("closed", "AbortError");
      },
    });
    expect(await shareOrSave(FILE)).toEqual({ kind: "cancelled" });
    expect(clicked).toEqual([]);
  });

  it("downloads and says so when the share is refused", async () => {
    device({
      coarse: true,
      canShare: true,
      share: async () => {
        throw new DOMException("no gesture", "NotAllowedError");
      },
    });
    expect(await shareOrSave(FILE)).toEqual({
      kind: "downloaded",
      filename: "a.sharecutkit",
      afterShare: true,
    });
    expect(clicked).toEqual(["a.sharecutkit"]);
  });

  it("downloads without a share when the browser cannot share files", async () => {
    device({ coarse: true });
    expect(await shareOrSave(FILE)).toEqual({
      kind: "downloaded",
      filename: "a.sharecutkit",
      afterShare: false,
    });
  });

  it("downloads on a desktop even when sharing exists", async () => {
    const share = vi.fn(async () => {});
    device({ coarse: false, canShare: true, share });
    expect((await shareOrSave(FILE)).kind).toBe("downloaded");
    expect(share).not.toHaveBeenCalled();
  });

  it("revokes the object URL after a minute", async () => {
    vi.useFakeTimers();
    device({ coarse: false });
    await shareOrSave(FILE);
    expect(URL.revokeObjectURL).not.toHaveBeenCalled();
    vi.advanceTimersByTime(59_999);
    expect(URL.revokeObjectURL).not.toHaveBeenCalled();
    vi.advanceTimersByTime(1);
    expect(URL.revokeObjectURL).toHaveBeenCalledWith("blob:x");
  });

  it("keeps the object URL as long as the caller asks", async () => {
    vi.useFakeTimers();
    device({ coarse: false });
    await shareOrSave({ ...FILE, revokeAfterMs: 90_000 });
    vi.advanceTimersByTime(89_999);
    expect(URL.revokeObjectURL).not.toHaveBeenCalled();
    vi.advanceTimersByTime(1);
    expect(URL.revokeObjectURL).toHaveBeenCalledWith("blob:x");
  });

  it("asks canShare about, and shares, the same single file", async () => {
    const share = vi.fn(async (_data: ShareData) => {});
    device({ coarse: true, canShare: true, share });
    await shareOrSave(FILE);
    const asked = first(canShare.mock.calls)[0] as { files: File[] };
    const shared = first(share.mock.calls)[0];
    expect(Object.keys(shared)).toEqual(["files"]);
    expect(asked.files).toHaveLength(1);
    expect(first(asked.files).name).toBe("a.sharecutkit");
    expect(shared.files).toEqual(asked.files);
  });

  it("downloads through a hidden anchor on the object URL of the fetched file, then removes it", async () => {
    device({ coarse: false });
    await shareOrSave(FILE);
    expect(URL.createObjectURL).toHaveBeenCalledWith(FILE.blob);
    expect(hrefs).toEqual(["blob:x"]);
    expect(document.querySelector("a[download]")).toBeNull();
  });

  it("cancels without sharing or downloading when already aborted", async () => {
    const share = vi.fn(async () => {});
    device({ coarse: true, canShare: true, share });
    const controller = new AbortController();
    controller.abort();
    expect(await shareOrSave(FILE, controller.signal)).toEqual({
      kind: "cancelled",
    });
    expect(share).not.toHaveBeenCalled();
    expect(clicked).toEqual([]);
  });

  it("cancels without downloading when aborted while share is pending and fails", async () => {
    const controller = new AbortController();
    let rejectShare!: (error: unknown) => void;
    device({
      coarse: true,
      canShare: true,
      share: () =>
        new Promise<void>((_resolve, reject) => {
          rejectShare = reject;
        }),
    });
    const pending = shareOrSave(FILE, controller.signal);
    controller.abort();
    rejectShare(new DOMException("no gesture", "NotAllowedError"));
    expect(await pending).toEqual({ kind: "cancelled" });
    expect(clicked).toEqual([]);
  });

  it("returns cancelled when aborted before share resolves", async () => {
    const controller = new AbortController();
    let resolveShare!: () => void;
    device({
      coarse: true,
      canShare: true,
      share: () =>
        new Promise<void>((resolve) => {
          resolveShare = resolve;
        }),
    });
    const pending = shareOrSave(FILE, controller.signal);
    controller.abort();
    resolveShare();
    expect(await pending).toEqual({ kind: "cancelled" });
    expect(clicked).toEqual([]);
  });

  it("shares the file with the type the caller gives", async () => {
    const share = vi.fn(async (_data: ShareData) => {});
    device({ coarse: true, canShare: true, share });
    await shareOrSave({
      blob: new Blob(["{}"]),
      filename: "ep.sharecut",
      type: "application/json",
    });
    const asked = first(canShare.mock.calls)[0] as { files: File[] };
    expect(first(asked.files).type).toBe("application/json");
    expect(first(first(share.mock.calls)[0].files ?? []).type).toBe(
      "application/json",
    );
  });

  it("falls back to a download when the share sheet cannot take the type", async () => {
    const share = vi.fn(async () => {});
    device({ coarse: true, canShare: false, share });
    expect(
      await shareOrSave({
        blob: new Blob(["{}"]),
        filename: "ep.sharecut",
        type: "application/json",
      }),
    ).toEqual({
      kind: "downloaded",
      filename: "ep.sharecut",
      afterShare: false,
    });
    expect(share).not.toHaveBeenCalled();
  });
});
