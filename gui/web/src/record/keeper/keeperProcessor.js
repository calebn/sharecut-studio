class SharecutKeeperProcessor extends AudioWorkletProcessor {
  constructor() {
    super();
    // FIFO reply separates queued packets from those captured after a clock step.
    this.port.onmessage = ({ data }) => {
      if (Number.isSafeInteger(data?.fence))
        this.port.postMessage({ fence: data.fence });
    };
  }

  process(inputs) {
    const channel = inputs[0] && inputs[0][0];
    if (channel && channel.length) {
      this.port.postMessage({ pcm: channel.slice(), capturedAt: Date.now() });
    }
    return true;
  }
}
registerProcessor("sharecut-keeper", SharecutKeeperProcessor);
