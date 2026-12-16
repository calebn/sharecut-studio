import { runPointerCommand } from "../../commands/pointer";
import type { ShareOptions } from "../../stages/deliver/shareLogic";
import { useCrampedSheet } from "../../stages/edit/useCrampedSheet";
import { useDawStore } from "../../state/dawStore";
import { Sheet } from "../../system/Sheet";
import type { InviteGroup } from "../../types/stage";
import type { DrawerDetent } from "../../ui/BottomSheet";
import {
  isCrampedAtLargeText,
  LARGE_TEXT_ROOT_PX,
} from "../../ui/crampedScreen";
import { rootFontPx } from "../../ui/rootFont";
import { useCommand } from "../../ui/useCommand";
import { shareOptionsOf } from "../hosts/deliverShare";
import { useShareFlow } from "../hosts/shareFlowContext";
import { InviteBody } from "./invite/InviteBody";

export const INVITE_TITLE = "Invite";

const isLargeText = () => rootFontPx() >= LARGE_TEXT_ROOT_PX;

type ViewProps = {
  options: ShareOptions;
  at?: InviteGroup | null;
  form: "anchored" | "side" | "centered" | "bottom";
  onClose: () => void;
  /** Dialog and bottom forms: whether the sheet is showing. Open by default. */
  open?: boolean;
  detent?: DrawerDetent | "fit";
  onDetentChange?: (detent: DrawerDetent) => void;
};

/** The Invite sheet: Link rows grouped Review links, Record links and Listen link. */
export function InviteSheetView({
  options,
  at,
  form,
  onClose,
  open,
  detent,
  onDetentChange,
}: ViewProps) {
  const largeText = useCrampedSheet(isLargeText);
  const crampedLarge = useCrampedSheet(isCrampedAtLargeText);
  const resolvedForm =
    (form === "bottom" && largeText) || (form === "centered" && crampedLarge)
      ? "takeover"
      : form;
  return (
    <Sheet
      form={resolvedForm}
      open={open}
      title={INVITE_TITLE}
      icon="user-plus"
      detent={detent}
      onDetentChange={onDetentChange}
      onClose={onClose}
    >
      <InviteBody options={options} at={at} />
    </Sheet>
  );
}

/** The Invite sheet on the host's links: lists them as it opens. */
export function InviteSheet({
  form,
  onClose,
  detent,
  onDetentChange,
}: Pick<ViewProps, "form" | "onClose" | "detent" | "onDetentChange">) {
  const flow = useShareFlow();
  const at = useDawStore((s) => s.inviteAt);
  const shareCmd = useCommand("share.manage");
  const stage = useDawStore((s) => s.stage);
  const recordCmd = useCommand("stage.record");
  const canOpenRecord = stage !== "record" && recordCmd.enabled;
  return (
    <InviteSheetView
      options={shareOptionsOf(flow, {
        blockedReason: shareCmd.whenReason,
        onOpenRecord: canOpenRecord
          ? () => runPointerCommand("stage.record")
          : undefined,
      })}
      at={at}
      form={form}
      onClose={onClose}
      detent={detent}
      onDetentChange={onDetentChange}
    />
  );
}
