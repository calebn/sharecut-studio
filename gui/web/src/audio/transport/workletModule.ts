const loads = new WeakMap<BaseAudioContext, Map<string, Promise<void>>>();
const failures = new WeakMap<BaseAudioContext, Map<string, number>>();

function retryUrl(ctx: BaseAudioContext, url: string): string {
  const n = failures.get(ctx)?.get(url) ?? 0;
  if (n === 0) return url;
  return `${url}${url.includes("?") ? "&" : "?"}retry=${n}`;
}

function noteFailure(ctx: BaseAudioContext, url: string): void {
  let byUrl = failures.get(ctx);
  if (!byUrl) {
    byUrl = new Map();
    failures.set(ctx, byUrl);
  }
  byUrl.set(url, (byUrl.get(url) ?? 0) + 1);
}

export function loadWorkletModule(
  ctx: BaseAudioContext,
  url: string,
): Promise<void> {
  let byUrl = loads.get(ctx);
  const existing = byUrl?.get(url);
  if (existing) return existing;
  let load: Promise<void>;
  try {
    load = ctx.audioWorklet.addModule(retryUrl(ctx, url));
  } catch (error) {
    return Promise.reject(error);
  }
  if (!byUrl) {
    byUrl = new Map();
    loads.set(ctx, byUrl);
  }
  const entries = byUrl;
  entries.set(url, load);
  void load.catch(() => {
    noteFailure(ctx, url);
    if (entries.get(url) === load) entries.delete(url);
  });
  return load;
}
