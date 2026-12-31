// Spike worker: stream a B2 download to the caller, and show what a queue does
// after an invocation is killed. Holds no B2 key: the caller sends a presigned URL.
const B2_HOST = "sharecut-vault-dev.s3.us-east-005.backblazeb2.com";

export default {
  async fetch(request, env) {
    if (request.headers.get("x-spike-key") !== env.SPIKE_KEY) return new Response(null, { status: 404 });
    const target = new URL(request.headers.get("x-spike-target"));
    if (target.protocol !== "https:" || target.host !== B2_HOST) return new Response(null, { status: 400 });
    const range = request.headers.get("range");
    return fetch(target, { headers: range ? { range } : {} });
  },

  async queue(batch, env) {
    for (const msg of batch.messages) {
      if (msg.attempts === 1) for (;;); // exceed the CPU limit, so the runtime kills this attempt
      await env.R2.put(msg.body.out, JSON.stringify({ attempts: msg.attempts }));
      msg.ack();
    }
  },
};
