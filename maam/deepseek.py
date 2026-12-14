"""Private, single-endpoint DeepSeek Responses transport with no fallback."""
import http.client
import time
from urllib.error import HTTPError
from urllib.request import Request, build_opener

from .generation import NoRedirect
from .migration import canonical

ENDPOINT = "https://api.deepseek.com/responses"
TRANSPORT = "deepseek_responses"
MAX_RESPONSE_BYTES = 4 * 1024 * 1024


def _read_bounded(handle, deadline):
    if isinstance(handle, http.client.HTTPResponse):
        chunks = []
        total = 0
        while True:
            if handle.isclosed():
                break
            fp = getattr(handle, "fp", None)
            if fp is None:
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("provider_deadline_exceeded")
            sock = getattr(getattr(fp, "raw", None), "_sock", None)
            if sock is not None and hasattr(sock, "settimeout") and not getattr(sock, "_closed", False):
                sock.settimeout(remaining)
            chunk = handle.read1(min(65536, MAX_RESPONSE_BYTES + 1 - total))
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_RESPONSE_BYTES:
                raise OSError("provider_response_too_large")
            chunks.append(chunk)
        return b"".join(chunks)
    if time.monotonic() > deadline:
        raise TimeoutError("provider_deadline_exceeded")
    raw = handle.read(MAX_RESPONSE_BYTES + 1)
    if time.monotonic() > deadline:
        raise TimeoutError("provider_deadline_exceeded")
    if len(raw) > MAX_RESPONSE_BYTES:
        raise OSError("provider_response_too_large")
    return raw


def response(key, payload, timeout):
    if not isinstance(key, str) or not key:
        raise OSError("missing_credential")
    body = canonical(payload)
    if key.encode() in body or key[:20].encode() in body:
        raise OSError("credential_in_payload_blocked")
    deadline = time.monotonic() + timeout
    request = Request(ENDPOINT, data=body, method="POST", headers={
        "Authorization": "Bearer " + key, "Content-Type": "application/json"})
    try:
        handle = build_opener(NoRedirect()).open(request, timeout=timeout)
    except HTTPError as exc:
        code = exc.code
        exc.close()
        raise OSError(f"provider_http_{code}") from None
    except http.client.HTTPException:
        raise OSError("provider_http_protocol_error") from None
    with handle:
        if handle.code != 200:
            raise OSError(f"provider_http_{handle.code}")
        request_id = handle.headers.get("x-request-id")
        if request_id and (key in request_id or key[:20] in request_id):
            raise OSError("credential_echo_blocked")
        try:
            raw = _read_bounded(handle, deadline)
        except http.client.HTTPException:
            raise OSError("provider_http_protocol_error") from None
        if key.encode() in raw or key[:20].encode() in raw:
            raise OSError("credential_echo_blocked")
        return handle.code, request_id, raw


def input_allowance(payload, limit):
    """Reserve the full input limit; this is not a provider tokenizer count.

The byte screen leaves framing headroom, but is not a tokenizer guarantee.
Actual provider usage is checked afterward and any overrun stops the run.
"""
    size = len(canonical(payload))
    if size + 2048 > limit:
        raise OSError("input_payload_exceeds_local_byte_screen")
    return 200, None, canonical({"input_tokens": limit, "payload_bytes": size,
                                "method": "full_input_budget_reservation_not_token_count"})
