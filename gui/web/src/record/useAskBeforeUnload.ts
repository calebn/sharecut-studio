import { useLayoutEffect } from "react";

/** While `ask` holds, the browser asks before the page closes or reloads. */
export function useAskBeforeUnload(ask: boolean): void {
  useLayoutEffect(() => {
    if (!ask) {
      return;
    }
    const handleBeforeUnload = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = true;
    };
    window.addEventListener("beforeunload", handleBeforeUnload);
    return () => window.removeEventListener("beforeunload", handleBeforeUnload);
  }, [ask]);
}
