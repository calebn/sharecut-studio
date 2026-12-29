import { useEffect, useState } from "react";
import type { HostShareQrResponse } from "../../../types/shares";
import { Button, Dialog, InlineError } from "../../../ui";
import { errorMessage } from "../../../utils/apiError";

type Props = {
  open: boolean;
  onClose: () => void;
  token: string;
  roleLabel: string;
  fallbackUrl: string | null;
  onLoadQr: (token: string) => Promise<HostShareQrResponse>;
  onCopy: (url: string) => void;
};

type QrOutcome =
  | { token: string; kind: "loaded"; data: HostShareQrResponse }
  | { token: string; kind: "error"; message: string };

/** Accessible QR dialog showing a verified HTTPS QR code or truthful reachability/capacity error. */
export function ShareQrDialog({
  open,
  onClose,
  token,
  roleLabel,
  fallbackUrl,
  onLoadQr,
  onCopy,
}: Props) {
  const [outcome, setOutcome] = useState<QrOutcome | null>(null);

  useEffect(() => {
    if (!open) return;
    let cancelled = false;
    onLoadQr(token)
      .then((data) => {
        if (!cancelled) setOutcome({ token, kind: "loaded", data });
      })
      .catch((err: unknown) => {
        if (!cancelled) {
          setOutcome({
            token,
            kind: "error",
            message: errorMessage(err, "Could not verify this share link."),
          });
        }
      });
    return () => {
      cancelled = true;
    };
  }, [open, token, onLoadQr]);

  const current = outcome?.token === token ? outcome : null;
  const resolvedUrl =
    current?.kind === "loaded"
      ? (current.data.url ?? fallbackUrl)
      : fallbackUrl;
  const ready =
    current?.kind === "loaded" &&
    current.data.delivery.delivery_ready &&
    Boolean(current.data.svg);
  const svgDataUri =
    current?.kind === "loaded" && ready && current.data.svg
      ? `data:image/svg+xml;charset=utf-8,${encodeURIComponent(current.data.svg)}`
      : null;

  return (
    <Dialog
      open={open}
      onClose={onClose}
      title={`${roleLabel} QR code`}
      footer={
        resolvedUrl && ready ? (
          <Button variant="primary" onClick={() => onCopy(resolvedUrl)}>
            Copy link
          </Button>
        ) : undefined
      }
    >
      <div className="inv-qr-body">
        {current === null ? (
          <p className="inv-note" role="status">
            Checking link reachability and generating QR code…
          </p>
        ) : null}
        {current?.kind === "error" ? (
          <InlineError message={current.message} />
        ) : null}
        {current?.kind === "loaded" && svgDataUri ? (
          <>
            <div className="inv-qr-frame">
              <img
                src={svgDataUri}
                alt={`QR code for ${roleLabel} link`}
                className="inv-qr-image"
              />
            </div>
            <p className="inv-note" role="status">
              {current.data.delivery.message}
            </p>
            {current.data.delivery.hint ? (
              <p className="inv-note">{current.data.delivery.hint}</p>
            ) : null}
            {resolvedUrl ? <p className="inv-address">{resolvedUrl}</p> : null}
          </>
        ) : null}
        {current?.kind === "loaded" && !ready ? (
          <>
            <InlineError message={current.data.delivery.message} />
            {!current.data.delivery.message.includes(
              current.data.delivery.relay_capacity.summary,
            ) ? (
              <p className="inv-note">
                {current.data.delivery.relay_capacity.summary}
              </p>
            ) : null}
            {current.data.delivery.hint ? (
              <p className="inv-note">{current.data.delivery.hint}</p>
            ) : null}
          </>
        ) : null}
      </div>
    </Dialog>
  );
}
