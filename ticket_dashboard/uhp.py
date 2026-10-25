"""Small bounded UHP 2026-10-19 HTTP client; no redirects or ambient proxies."""

import base64
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

from .analytics import decode_object


class ProtocolError(RuntimeError):
    pass


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def safe_id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,160}", value):
        raise ProtocolError("invalid protocol identifier")
    return value


class Client:
    def __init__(self, base_url, token, timeout=120):
        parts = urllib.parse.urlsplit(base_url)
        local = parts.hostname in {"localhost", "127.0.0.1", "::1"}
        if parts.scheme not in {"http", "https"} or (parts.scheme == "http" and not local):
            raise ValueError("endpoint requires HTTPS, except literal loopback hosts")
        if not parts.netloc or not parts.hostname or parts.username or parts.password or parts.query or parts.fragment or parts.path not in {"", "/", "/v1", "/v1/"}:
            raise ValueError("endpoint must be an origin, optionally ending in /v1")
        if not token or any(ord(ch) < 33 or ord(ch) > 126 for ch in token):
            raise ValueError("API key must be a nonempty printable token")
        if not 1 <= timeout <= 1800:
            raise ValueError("timeout must be between 1 and 1800 seconds")
        self.base = urllib.parse.urlunsplit((parts.scheme, parts.netloc, "/v1", "", ""))
        self.token, self.timeout = token, timeout
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())

    def request(self, method, path, payload=None, *, binary=False, key=None, timeout_override=None):
        headers = {"Authorization": "Bearer " + self.token, "UHP-Version": "2026-10-19", "Accept": "application/octet-stream" if binary else "application/json"}
        data = None
        if payload is not None:
            data = json.dumps(payload, allow_nan=False).encode()
            headers["Content-Type"] = "application/json"
        if key:
            headers["Idempotency-Key"] = key
        request = urllib.request.Request(self.base + path, data=data, headers=headers, method=method)
        try:
            with self.opener.open(request, timeout=self.timeout if timeout_override is None else max(0.001, timeout_override)) as response:
                if response.headers.get("UHP-Version") != "2026-10-19":
                    raise ProtocolError("server did not honor UHP 2026-10-19")
                raw = response.read(3_000_001)
                if len(raw) > 3_000_000:
                    raise ProtocolError("server artifact/response exceeds 3 MB")
        except urllib.error.HTTPError as exc:
            # Server bodies and URLs can contain credentials or untrusted instructions.
            raise ProtocolError(f"UHP request failed with HTTP {exc.code}") from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise ProtocolError("UHP transport failed or timed out") from None
        if binary:
            return raw
        try:
            return decode_object(raw)
        except ValueError as exc:
            raise ProtocolError("UHP response is not a bounded JSON object") from exc

    def discover(self):
        result = self.request("GET", "/uhp")
        versions = result.get("versions")
        if result.get("protocol") != "uhp" or not isinstance(versions, list) or "2026-10-19" not in versions:
            raise ProtocolError("endpoint does not support the required UHP version")
        capabilities = result.get("capabilities", {})
        if not isinstance(capabilities, dict) or any(capabilities.get(name) is not True for name in ("files_input", "files_output", "cancellation")):
            raise ProtocolError("endpoint lacks required file/cancellation capabilities")
        return result

    def cancel(self, response_id):
        return self.request("POST", "/responses/" + safe_id(response_id) + "/cancel", {}, timeout_override=min(5, self.timeout))

    def run(self, harness, model, prompt, filename, raw):
        safe_id(harness)
        if not isinstance(model, str) or not model or len(model) > 160:
            raise ValueError("model must be explicitly supplied")
        content = [
            {"type": "input_text", "text": prompt},
            {"type": "input_file", "filename": filename, "file_data": "data:application/octet-stream;base64," + base64.b64encode(raw).decode("ascii")},
        ]
        payload = {"input": [{"role": "user", "content": content}], "metadata": {"harness_id": harness}, "model": model, "stream": False, "background": True, "store": True, "timeout_seconds": self.timeout}
        deadline = time.monotonic() + self.timeout
        result = self.request("POST", "/responses", payload, key=str(uuid.uuid4()), timeout_override=self.timeout)
        response_id = safe_id(result.get("id"))
        try:
            while result.get("status") in {"queued", "in_progress"}:
                if time.monotonic() >= deadline:
                    raise ProtocolError("worker deadline exceeded")
                time.sleep(min(0.25, max(0, deadline - time.monotonic())))
                result = self.request("GET", "/responses/" + response_id, timeout_override=deadline-time.monotonic())
                if result.get("id") != response_id:
                    raise ProtocolError("worker response ID changed while polling")
            if result.get("status") != "completed":
                raise ProtocolError("worker did not complete successfully")
            metadata = result.get("metadata")
            if not isinstance(metadata, dict) or not metadata.get("session_id"):
                raise ProtocolError("worker did not report a session")
            safe_id(metadata["session_id"])
            if metadata.get("harness_id") != harness or result.get("model") != model or metadata.get("model_fallback"):
                raise ProtocolError("worker substituted or omitted the requested harness/model")
            if metadata.get("ignored_fields"):
                raise ProtocolError("worker ignored request fields")
            return result
        except (ProtocolError, KeyboardInterrupt):
            if result.get("status") in {"queued", "in_progress"}:
                try:
                    self.cancel(response_id)
                except ProtocolError:
                    pass
            raise

    def artifact(self, response, filename):
        candidates = []
        output = response.get("output")
        if not isinstance(output, list):
            raise ProtocolError("worker output must be an array")
        for item in output:
            if not isinstance(item, dict) or item.get("type") != "message":
                continue
            content = item.get("content")
            if not isinstance(content, list):
                raise ProtocolError("worker message content must be an array")
            for part in content:
                if not isinstance(part, dict):
                    continue
                annotations = part.get("annotations", [])
                if not isinstance(annotations, list):
                    raise ProtocolError("worker annotations must be an array")
                for annotation in annotations:
                    if isinstance(annotation, dict) and annotation.get("type") == "container_file_citation" and annotation.get("filename") == filename:
                        candidates.append(annotation)
        if len(candidates) != 1:
            raise ProtocolError("worker must cite exactly one artifact named " + filename)
        citation = candidates[0]
        # Never follow download_url supplied by a worker; construct same-origin path.
        container = safe_id(citation.get("container_id"))
        file_id = safe_id(citation.get("file_id"))
        return self.request("GET", "/containers/" + container + "/files/" + file_id + "/content", binary=True)
