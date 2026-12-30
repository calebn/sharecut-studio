/** Chromium pulls no audio from a remote stream that only Web Audio reads; a muted element does. */
export function holdRemoteStream(stream: MediaStream): () => void {
  const element = new Audio();
  element.muted = true;
  element.srcObject = stream;
  void element.play()?.catch(() => undefined);
  return () => {
    element.pause();
    element.srcObject = null;
  };
}
