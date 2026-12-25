import { useAgentRunFailure } from "../../hooks/useAgentRunFailure";
import { useDebleedJobFeedback } from "../../hooks/useDebleedJob";
import { useJobStatusAnnouncement } from "../../hooks/useJobStatusAnnouncement";
import { useMixUpdateAnnouncement } from "../../hooks/useMixUpdateAnnouncement";
import { useDaw } from "../../state/useDaw";
import { StatusLiveRegion } from "../../ui/StatusLiveRegion";
import { useLateWordFailure } from "./useLateWordFailure";

/** The frame's single polite live region, with the job announcements and the late word failures that feed it. */
export function StatusLive() {
  const { message, seq } = useDaw((s) => ({
    message: s.statusAnnouncement,
    seq: s.statusAnnouncementSeq,
  }));
  useJobStatusAnnouncement();
  useAgentRunFailure();
  useDebleedJobFeedback();
  useMixUpdateAnnouncement();
  useLateWordFailure();
  return <StatusLiveRegion message={message} seq={seq} />;
}
