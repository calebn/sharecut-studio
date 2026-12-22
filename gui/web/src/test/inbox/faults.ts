/** Fails the Nth call across every wrapped port, before or after its effect. */
export type Faults = {
  calls: number;
  at: number;
  when: "before" | "after";
  fired: boolean;
};

export function createFaults(
  at = 0,
  when: "before" | "after" = "before",
): Faults {
  return { calls: 0, at, when, fired: false };
}

/** `failure` is what the port does instead: throw, or answer with a value. */
export function withFaults<T extends object>(
  port: T,
  faults: Faults,
  names: readonly (keyof T & string)[],
  failure: (name: string) => unknown,
): T {
  const wrapped = Object.create(port) as T;
  for (const name of names) {
    const real = (port[name] as (...args: unknown[]) => Promise<unknown>).bind(
      port,
    );
    const call = async (...args: unknown[]) => {
      faults.calls += 1;
      if (faults.calls !== faults.at) return real(...args);
      faults.fired = true;
      if (faults.when === "after") await real(...args);
      return failure(name);
    };
    Object.defineProperty(wrapped, name, { value: call });
  }
  return wrapped;
}
