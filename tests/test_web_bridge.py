"""Integration tests for the HTTP + WebSocket-to-TCP bridge (src/web_bridge.py)."""

import asyncio
import base64
import json
import os
import socket
import struct
import sys
import tempfile
import threading
import time
import unittest
import urllib.request

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src")))

LOG_DIR = tempfile.mkdtemp(prefix="peerwire_web_test_")
os.environ.setdefault("LOG_FILE", os.path.join(LOG_DIR, "server.log"))
DB_PATH = os.path.join(LOG_DIR, "peerwire_test.db")

from protocol import (
    MSG_DIRECT,
    MSG_DISCONNECT,
    MSG_DM_HISTORY,
    MSG_FRIEND_LIST,
    MSG_FRIEND_REQUEST,
    MSG_FRIEND_RESPOND,
    MSG_REGISTER,
    recv_message,
    send_message,
)  # noqa: E402
from server import PeerWireServer  # noqa: E402
from web_bridge import WebToTCPBridge  # noqa: E402


def ws_send_masked(sock: socket.socket, text: str) -> None:
    """Sends a masked client-to-server RFC 6455 text frame."""
    payload = text.encode("utf-8")
    mask = b"\x12\x34\x56\x78"
    n = len(payload)
    if n < 126:
        hdr = struct.pack("!BB", 0x81, 0x80 | n)
    else:
        hdr = struct.pack("!BBH", 0x81, 0x80 | 126, n)
    masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
    sock.sendall(hdr + mask + masked)


def ws_recv_text(sock: socket.socket) -> str:
    """Reads one unmasked server-to-client RFC 6455 text frame."""
    hdr = sock.recv(2)
    while len(hdr) < 2:
        hdr += sock.recv(2 - len(hdr))
    length = hdr[1] & 0x7F
    if length == 126:
        ext = sock.recv(2)
        while len(ext) < 2:
            ext += sock.recv(2 - len(ext))
        (length,) = struct.unpack("!H", ext)
    data = bytearray()
    while len(data) < length:
        chunk = sock.recv(length - len(data))
        if not chunk:
            break
        data.extend(chunk)
    return bytes(data).decode("utf-8")


class TestWebToTCPBridge(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tcp_port = 5199
        cls.web_port = 8199
        cls.server = PeerWireServer(host="127.0.0.1", port=cls.tcp_port, db_file=DB_PATH)
        threading.Thread(target=cls.server.start, daemon=True).start()
        cls.server.ready.wait(3)

        cls.loop_ready = threading.Event()
        cls.loop = None

        def run_loop():
            cls.loop = asyncio.new_event_loop()
            asyncio.set_event_loop(cls.loop)
            cls.bridge = WebToTCPBridge("127.0.0.1", cls.web_port, "127.0.0.1", cls.tcp_port)
            cls.loop.run_until_complete(cls.bridge.start())
            cls.loop_ready.set()
            cls.loop.run_forever()

        threading.Thread(target=run_loop, daemon=True).start()
        cls.loop_ready.wait(3)

    @classmethod
    def tearDownClass(cls):
        if cls.loop and getattr(cls, "bridge", None) and cls.bridge.server:
            async def shutdown_bridge():
                cls.bridge.server.close()
                await cls.bridge.server.wait_closed()
                cls.loop.stop()
            fut = asyncio.run_coroutine_threadsafe(shutdown_bridge(), cls.loop)
            try:
                fut.result(timeout=2)
            except Exception:
                cls.loop.call_soon_threadsafe(cls.loop.stop)
        cls.server.shutdown()
        time.sleep(0.15)

    def test_01_http_serves_mobile_chat_page_and_health(self):
        with urllib.request.urlopen(f"http://127.0.0.1:{self.web_port}/", timeout=3) as resp:
            self.assertEqual(resp.status, 200)
            html = resp.read().decode("utf-8")
            self.assertIn("PeerWire", html)
            self.assertIn("new WebSocket", html)
            self.assertIn("resetToLogin", html)
            self.assertIn("DM_HISTORY", html)
            # Groupchat UI should be completely removed
            self.assertNotIn("CHANNELS", html)
            self.assertNotIn("#study-group", html)
            self.assertNotIn("room-list", html)

        with urllib.request.urlopen(f"http://127.0.0.1:{self.web_port}/health", timeout=3) as resp:
            self.assertEqual(resp.status, 200)
            self.assertEqual(json.loads(resp.read().decode("utf-8")), {"status": "ok"})

    def test_02_websocket_user_chats_with_raw_tcp_user(self):
        # 1. Connect raw TCP client
        tcp_sock = socket.create_connection(("127.0.0.1", self.tcp_port), timeout=3)
        send_message(tcp_sock, {"type": MSG_REGISTER, "username": "DesktopUser", "password": "pass1234"})
        ack = recv_message(tcp_sock)
        self.assertEqual(ack["type"], "REGISTER_ACK")

        # 2. Connect WebSocket client (simulating phone browser)
        ws_sock = socket.create_connection(("127.0.0.1", self.web_port), timeout=3)
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        req = (
            "GET /ws HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{self.web_port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        ).encode("ascii")
        ws_sock.sendall(req)
        handshake_resp = b""
        while b"\r\n\r\n" not in handshake_resp:
            handshake_resp += ws_sock.recv(1024)
        self.assertIn(b"101 Switching Protocols", handshake_resp)

        # Register phone user over WebSocket -> bridged to TCP
        ws_send_masked(ws_sock, json.dumps({"type": MSG_REGISTER, "username": "PhoneUser", "password": "pass1234"}))
        ws_ack = json.loads(ws_recv_text(ws_sock))
        self.assertEqual(ws_ack["type"], "REGISTER_ACK")

        # Phone sends friend request -> Desktop accepts -> 1-to-1 DM & history work
        ws_send_masked(ws_sock, json.dumps({"type": MSG_FRIEND_REQUEST, "target": "DesktopUser"}))
        got_req_list = None
        for _ in range(6):
            m = recv_message(tcp_sock)
            if m and m.get("type") == MSG_FRIEND_LIST and "PhoneUser" in m.get("incoming", []):
                got_req_list = m
                break
        self.assertIsNotNone(got_req_list)

        send_message(tcp_sock, {"type": MSG_FRIEND_RESPOND, "requester": "PhoneUser", "accept": True})
        got_friend_list = None
        for _ in range(6):
            m = json.loads(ws_recv_text(ws_sock))
            if m.get("type") == MSG_FRIEND_LIST and any(f["username"] == "DesktopUser" for f in m.get("friends", [])):
                got_friend_list = m
                break
        self.assertIsNotNone(got_friend_list)

        # Desktop TCP user sends private 1-to-1 DM -> Phone receives it
        send_message(tcp_sock, {"type": MSG_DIRECT, "target": "PhoneUser", "content": "DM from Desktop!"})
        got_dm = None
        for _ in range(6):
            m = json.loads(ws_recv_text(ws_sock))
            if m.get("type") == MSG_DIRECT:
                got_dm = m
                break
        self.assertIsNotNone(got_dm)
        self.assertEqual(got_dm["sender"], "DesktopUser")
        self.assertEqual(got_dm["content"], "DM from Desktop!")

        # Phone requests DM_HISTORY with DesktopUser and retrieves persisted message
        ws_send_masked(ws_sock, json.dumps({"type": MSG_DM_HISTORY, "peer": "DesktopUser"}))
        got_hist = None
        for _ in range(6):
            m = json.loads(ws_recv_text(ws_sock))
            if m.get("type") == MSG_DM_HISTORY:
                got_hist = m
                break
        self.assertIsNotNone(got_hist)
        self.assertEqual(got_hist["peer"], "DesktopUser")
        self.assertTrue(any(m["content"] == "DM from Desktop!" for m in got_hist.get("messages", [])))

        ws_send_masked(ws_sock, json.dumps({"type": MSG_DISCONNECT}))
        send_message(tcp_sock, {"type": MSG_DISCONNECT})
        tcp_sock.close()
        ws_sock.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
