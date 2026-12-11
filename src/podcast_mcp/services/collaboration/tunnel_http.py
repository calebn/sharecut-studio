from collections.abc import Mapping


def stream_headers_for_delivery(
    headers: dict[str, str], status: int, method: str
) -> Mapping[str, str]:
    """Keep length only when it describes the decoded bytes being streamed."""
    known_length = (
        headers.get("content-encoding", "").lower() in ("", "identity")
        and status == 200
        and method == "GET"
    )
    return {
        key: value
        for key, value in headers.items()
        if key.lower() != "content-encoding" and (key.lower() != "content-length" or known_length)
    }
