/** Fails the Nth call of one port method, before or after its effect. */
export type Faults = {
  name: string;
  at: number;
  when: "before" | "after";
  calls: number;
  fired: boolean;
};

export function createFaults(
  name: string,
  at: number,
  when: "before" | "after",
): Faults {
  return { name, at, when, calls: 0, fired: false };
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
      if (name !== faults.name) return real(...args);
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
