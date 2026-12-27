import { useState } from "react";
import { LiveRoomVideo, type LiveRoomVideoProps } from "./LiveRoomVideo";

/** `LiveRoomVideo` with its open state, for stories and tests. */
export function LiveRoomVideoHost(
  props: Omit<LiveRoomVideoProps, "open" | "onOpenChange">,
) {
  const [open, setOpen] = useState(false);
  return <LiveRoomVideo {...props} open={open} onOpenChange={setOpen} />;
}
