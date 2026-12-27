/** Takes a Web Lock without waiting and gives its release; null where there are no Web Locks. */
export function lockIfFree(
  name: string,
): Promise<(() => void) | "busy" | null> {
  const locks = typeof navigator === "undefined" ? null : navigator.locks;
  if (!locks) return Promise.resolve(null);
  return new Promise((resolve) => {
    void locks
      .request(name, { ifAvailable: true }, (lock) => {
        if (!lock) {
          resolve("busy");
          return;
        }
        return new Promise<void>((release) => resolve(() => release()));
      })
      .catch(() => resolve(null));
  });
}
