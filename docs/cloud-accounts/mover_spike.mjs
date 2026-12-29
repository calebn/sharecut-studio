export default {
  async queue(batch, env) {
    for (const msg of batch.messages) {
      const { url, key, offset, length, hash, out } = msg.body;
      const started = Date.now();
      let result;
      try {
        const obj = await env.R2.get(key, { range: { offset, length } });
        const fixed = new FixedLengthStream(length);
        let source = obj.body, digest = null;
        if (hash) {
          const [a, b] = source.tee();
          const ds = new crypto.DigestStream("SHA-256");
          digest = ds.digest;
          b.pipeTo(ds);
          source = a;
        }
        const piped = source.pipeTo(fixed.writable);
        const res = await fetch(url, { method: "PUT", body: fixed.readable });
        await piped;
        result = { status: res.status, etag: res.headers.get("etag"), ms: Date.now() - started };
        if (digest) result.sha256 = [...new Uint8Array(await digest)].map((x) => x.toString(16).padStart(2, "0")).join("");
      } catch (error) {
        result = { error: String(error).slice(0, 200), ms: Date.now() - started };
      }
      await env.R2.put(out, JSON.stringify(result));
      msg.ack();
    }
  },
};
