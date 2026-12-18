import json
import resource
import sys
import threading
from pathlib import Path

from podcast_mcp.config.runtime import ObjectStoreConfig
from podcast_mcp.services.media.streamed_download import download_object_to_file
from podcast_mcp.util.object_store import ObjectStoreClient

endpoint, key, size, sha, dest = sys.argv[1:6]
cfg = ObjectStoreConfig(endpoint, "auto", "fake-bucket", "fake-key", "fake-secret")


def current_bytes():
    try:
        with open("/proc/self/status") as status:
            for line in status:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) * 1024
    except OSError:
        pass
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak if sys.platform == "darwin" else peak * 1024


highest = [current_bytes()]
stop = threading.Event()


def sample():
    while not stop.wait(0.005):
        highest[0] = max(highest[0], current_bytes())


sampler = threading.Thread(target=sample, daemon=True)
sampler.start()

result = download_object_to_file(
    ObjectStoreClient(cfg),
    key,
    Path(dest),
    expected_size=int(size),
    expected_sha256=sha,
    max_bytes=1 << 40,
    ack=lambda _r: None,
    free_bytes=lambda _p: 1 << 60,
)
stop.set()
sampler.join()
print(json.dumps({"sha256": result.sha256, "peak_bytes": max(highest[0], current_bytes())}))
