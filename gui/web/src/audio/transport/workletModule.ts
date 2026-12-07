const loads = new WeakMap<BaseAudioContext, Map<string, Promise<void>>>();

export function loadWorkletModule(
  ctx: BaseAudioContext,
  url: string,
): Promise<void> {
  let byUrl = loads.get(ctx);
  const existing = byUrl?.get(url);
  if (existing) return existing;
  let load: Promise<void>;
  try {
    load = ctx.audioWorklet.addModule(url);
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
    if (entries.get(url) === load) entries.delete(url);
  });
  return load;
}
