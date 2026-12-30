import { useDawStore } from "../../state/dawStore";
import { DebleedJobAlert } from "./DebleedJobAlert";
import { FrameAlertSlot } from "./FrameAlerts";
import { HeldExportJobAlert } from "./HeldExportJobAlert";
import { HistoryPreviewBanner } from "./HistoryPreviewBanner";
import { JobModelBanner } from "./JobModelBanner";
import { KitOfferNotice } from "./KitOfferNotice";
import { LostVersionNotice } from "./LostVersionNotice";
import { OfflineAttentionAnnouncer } from "./OfflineAttentionAnnouncer";
import { OtherVersionNotice } from "./OtherVersionNotice";
import { SegmentDriftNotice } from "./SegmentDriftNotice";

/** The notices under the header, in one fixed order; the alert slot comes first. */
export function BannerStack({ guestShare = false }: { guestShare?: boolean }) {
  const historyOpen = useDawStore((s) => s.openSheet === "history");
  return (
    <>
      <FrameAlertSlot />
      {guestShare || historyOpen ? null : <HistoryPreviewBanner />}
      <OfflineAttentionAnnouncer />
      <JobModelBanner guestShare={guestShare} />
      {guestShare ? null : <DebleedJobAlert />}
      {guestShare ? null : <HeldExportJobAlert />}
      <LostVersionNotice guestShare={guestShare} />
      <OtherVersionNotice guestShare={guestShare} />
      <KitOfferNotice guestShare={guestShare} />
      <SegmentDriftNotice guestShare={guestShare} />
    </>
  );
}
