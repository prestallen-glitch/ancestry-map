#!/usr/bin/env python3
"""Minimal stdlib-only Chrome DevTools Protocol client.

Used to run ``fetch()`` calls *inside* the already signed-in FamilySearch tab
of the box's Chromium, so the browser's own session authenticates the request.
This module never reads, prints or stores cookies or passwords.
"""

from __future__ import annotations

import base64
import json
import os
import socket
import struct
import time
import urllib.parse
import urllib.request
from typing import Any


class CDPError(RuntimeError):
    pass


class WebSocket:
    def __init__(self, url: str, timeout: float = 60.0) -> None:
        parsed = urllib.parse.urlparse(url)
        self.sock = socket.create_connection((parsed.hostname, parsed.port or 80), timeout=timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        path = parsed.path + (f"?{parsed.query}" if parsed.query else "")
        req = (
            f"GET {path} HTTP/1.1\r\nHost: {parsed.hostname}:{parsed.port}\r\n"
            "Upgrade: websocket\r\nConnection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
        )
        self.sock.sendall(req.encode())
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise CDPError("WebSocket handshake failed")
            buf += chunk
        if b" 101 " not in buf.split(b"\r\n", 1)[0]:
            raise CDPError(f"WebSocket handshake rejected: {buf[:80]!r}")
        self._extra = buf.split(b"\r\n\r\n", 1)[1]

    def _read(self, n: int) -> bytes:
        data = b""
        if self._extra:
            data, self._extra = self._extra[:n], self._extra[n:]
        while len(data) < n:
            chunk = self.sock.recv(n - len(data))
            if not chunk:
                raise CDPError("WebSocket closed")
            data += chunk
        return data

    def send(self, text: str) -> None:
        payload = text.encode()
        header = bytearray([0x81])
        n = len(payload)
        if n < 126:
            header.append(0x80 | n)
        elif n < 65536:
            header.append(0x80 | 126)
            header += struct.pack(">H", n)
        else:
            header.append(0x80 | 127)
            header += struct.pack(">Q", n)
        mask = os.urandom(4)
        header += mask
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(bytes(header) + masked)

    def recv(self) -> str:
        message = b""
        while True:
            b1, b2 = self._read(2)
            fin, opcode = b1 & 0x80, b1 & 0x0F
            length = b2 & 0x7F
            if length == 126:
                length = struct.unpack(">H", self._read(2))[0]
            elif length == 127:
                length = struct.unpack(">Q", self._read(8))[0]
            data = self._read(length) if length else b""
            if opcode == 0x8:
                raise CDPError("WebSocket closed by browser")
            if opcode == 0x9:  # ping -> ignore
                continue
            if opcode in (0x0, 0x1, 0x2):
                message += data
                if fin:
                    return message.decode("utf-8", "replace")

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass


def discover_port() -> int:
    """Find the Chromium remote-debugging port (env override, else scan ps)."""
    env = os.environ.get("CHROME_CDP_PORT")
    if env:
        return int(env)
    import re
    import subprocess

    try:
        out = subprocess.run(["ps", "-eo", "args"], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return 9222
    for line in out.splitlines():
        if "chrome" in line and "--remote-debugging-port=" in line and "--type=" not in line:
            m = re.search(r"--remote-debugging-port=(\d+)", line)
            if m:
                return int(m.group(1))
    return 9222


def browser_available(port: int | None = None) -> bool:
    """True when a Chromium with remote debugging answers on 127.0.0.1 (local developer fallback)."""
    if os.environ.get("ANCESTRY_MAP_DISABLE_BROWSER") == "1":
        return False
    try:
        port = port or discover_port()
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=1.5) as resp:
            return resp.status == 200
    except Exception:  # noqa: BLE001
        return False


class FamilySearchBrowser:
    """Runs same-origin FamilySearch fetches inside a tab of the signed-in browser.

    A dedicated background tab is opened on www.familysearch.org (so it shares
    the browser's existing login) and closed again when done. Requests are made
    with ``fetch(..., {credentials: 'include'})`` from that page, so the
    browser itself attaches its session. No cookie, token or password is ever
    read, printed or written by this project.
    """

    HOME = "https://www.familysearch.org/en/tree/"

    def __init__(self, port: int | None = None) -> None:
        self.port = port or discover_port()
        self.base = f"http://127.0.0.1:{self.port}"
        self.ws: WebSocket | None = None
        self._id = 0
        self._target_id: str | None = None

    def _json(self, path: str, method: str = "GET") -> Any:
        req = urllib.request.Request(self.base + path, method=method)
        with urllib.request.urlopen(req, timeout=10) as resp:
            body = resp.read().decode() or "null"
        try:
            return json.loads(body)
        except json.JSONDecodeError:
            return body

    def __enter__(self) -> "FamilySearchBrowser":
        self.connect()
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def connect(self) -> None:
        try:
            target = self._json("/json/new?about:blank", method="PUT")
        except Exception as exc:  # noqa: BLE001
            raise CDPError(
                f"Cannot reach Chromium DevTools at {self.base} ({exc}). "
                "Make sure the signed-in Chromium is running, or set CHROME_CDP_PORT."
            ) from exc
        self._target_id = target.get("id")
        self.ws = WebSocket(target["webSocketDebuggerUrl"])
        self.call("Page.enable")
        self.call("Page.navigate", {"url": self.HOME})
        deadline = time.time() + 45
        while time.time() < deadline:
            try:
                state = self.evaluate("document.readyState + '|' + location.hostname + location.pathname")
            except CDPError:
                state = ""
            if state and state.startswith(("interactive|", "complete|")):
                host_path = state.split("|", 1)[1]
                if host_path.startswith("www.familysearch.org") and "/auth/" not in host_path and "ident" not in host_path:
                    return
                if host_path.startswith(("ident.familysearch.org", "www.familysearch.org/auth")) or "signin" in host_path:
                    raise CDPError(
                        "FamilySearch redirected to the sign-in page - the browser session is not signed in."
                    )
            time.sleep(0.5)
        raise CDPError("Timed out loading www.familysearch.org in the browser.")

    def close(self) -> None:
        if self.ws:
            self.ws.close()
            self.ws = None
        if self._target_id:
            try:
                self._json(f"/json/close/{self._target_id}")
            except Exception:  # noqa: BLE001
                pass
            self._target_id = None

    def call(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        assert self.ws is not None
        self._id += 1
        mid = self._id
        self.ws.send(json.dumps({"id": mid, "method": method, "params": params or {}}))
        while True:
            msg = json.loads(self.ws.recv())
            if msg.get("id") == mid:
                if "error" in msg:
                    raise CDPError(str(msg["error"]))
                return msg.get("result", {})

    def evaluate(self, expression: str) -> Any:
        res = self.call(
            "Runtime.evaluate",
            {"expression": expression, "awaitPromise": True, "returnByValue": True},
        )
        if res.get("exceptionDetails"):
            details = res["exceptionDetails"]
            raise CDPError(str(details.get("exception", {}).get("description", details))[:300])
        return res.get("result", {}).get("value")

    def fetch_many(self, paths: list[str], concurrency: int = 4) -> dict[str, dict[str, Any]]:
        """GET several same-origin paths in parallel; returns {path: {status, body}}."""
        js = (
            "(async()=>{const paths=" + json.dumps(paths) + ";const out={};let i=0;"
            "async function worker(){while(i<paths.length){const p=paths[i++];"
            "try{const r=await fetch(p,{credentials:'include',headers:{Accept:'application/json'}});"
            "out[p]={status:r.status,body:await r.text()};}catch(e){out[p]={status:0,body:String(e)};}}}"
            "await Promise.all(Array.from({length:" + str(max(1, concurrency)) + "},worker));return out;})()"
        )
        return self.evaluate(js) or {}
