"""Lightweight local webhook receiver for testing HMAC-signed detection alerts."""

from __future__ import annotations

import datetime
import hashlib
import hmac
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

DELIVERIES: list[dict[str, Any]] = []
LOCK = threading.Lock()
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "")
PORT = int(os.getenv("PORT", "8090"))


def _verify_signature(body: bytes, header_sig: str | None, secret: str) -> bool | None:
    if not secret:
        return None
    if not header_sig or not header_sig.startswith("sha256="):
        return False
    expected = "sha256=" + hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header_sig)


class WebhookHandler(BaseHTTPRequestHandler):
    def _send_json(self, status: int, payload: Any) -> None:
        raw = json.dumps(payload, indent=2).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        if self.path == "/health":
            self._send_json(200, {"status": "ok", "received": len(DELIVERIES)})
            return
        if self.path == "/deliveries":
            with LOCK:
                snapshot = list(DELIVERIES)
            self._send_json(200, {"count": len(snapshot), "deliveries": snapshot})
            return
        self._send_json(404, {"error": "not found"})

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length) if length > 0 else b""
        sig = self.headers.get("X-VideoDetector-Signature")
        sig_valid = _verify_signature(body, sig, WEBHOOK_SECRET)

        try:
            parsed: Any = json.loads(body.decode("utf-8")) if body else {}
        except json.JSONDecodeError:
            parsed = {"raw": body.decode("utf-8", errors="replace")}

        record = {
            "received_at": datetime.datetime.now(datetime.UTC).isoformat().replace("+00:00", "Z"),
            "path": self.path,
            "signature": sig,
            "signature_valid": sig_valid,
            "payload": parsed,
        }
        with LOCK:
            DELIVERIES.append(record)
            if len(DELIVERIES) > 200:
                DELIVERIES.pop(0)

        print(
            f"[mock-webhook] POST {self.path} event={parsed.get('event') if isinstance(parsed, dict) else 'raw'} "
            f"sig_valid={sig_valid}",
            flush=True,
        )
        self._send_json(200, {"received": True, "signature_valid": sig_valid})

    def log_message(self, format: str, *args: Any) -> None:
        # Keep stdout clean; do_POST prints concise lines.
        return


def main() -> None:
    server = ThreadingHTTPServer(("0.0.0.0", PORT), WebhookHandler)
    print(f"[mock-webhook] listening on http://0.0.0.0:{PORT}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
