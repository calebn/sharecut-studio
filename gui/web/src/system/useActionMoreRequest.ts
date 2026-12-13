import { useEffect, useRef, useState } from "react";
import type { MenuTriggerProps } from "../ui";

export type MoreOnMount = {
  request: number;
  onHandled: (request: number) => void;
};

export function useActionMoreRequest(
  request: number | undefined,
  moreOnMount?: MoreOnMount,
) {
  const initialRequest = moreOnMount?.request;
  const onInitialRequestHandled = moreOnMount?.onHandled;
  const [open, setOpen] = useState(false);
  const initial = useRef(
    initialRequest === request && initialRequest !== undefined,
  );
  const moreTrigger = useRef<HTMLButtonElement | null>(null);
  const seen = useRef(request);
  useEffect(() => {
    if (initial.current) {
      initial.current = false;
      if (initialRequest !== undefined)
        onInitialRequestHandled?.(initialRequest);
      moreTrigger.current?.focus();
      setOpen(true);
    }
    if (request === seen.current) return;
    seen.current = request;
    setOpen(true);
  }, [request, initialRequest, onInitialRequestHandled]);
  const triggerProps = (trigger: MenuTriggerProps): MenuTriggerProps => {
    if (initialRequest !== request || initialRequest === undefined)
      return trigger;
    return {
      ...trigger,
      ref: (node) => {
        moreTrigger.current = node;
        trigger.ref(node);
      },
    };
  };
  return { open, setOpen, triggerProps };
}
