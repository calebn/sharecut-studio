class SharecutKeeperProcessor extends AudioWorkletProcessor {
  process(inputs) {
    const channel = inputs[0] && inputs[0][0];
    if (channel && channel.length) {
      this.port.postMessage({ pcm: channel.slice(), capturedAt: Date.now() });
    }
    return true;
  }
}
registerProcessor("sharecut-keeper", SharecutKeeperProcessor);
