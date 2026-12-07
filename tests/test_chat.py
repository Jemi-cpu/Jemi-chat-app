"""
CSC 423 - PeerWire Automated Integration Test Suite
===================================================
Tests core transport-layer socket features:
1. TCP 3-way handshake and connection establishment.
2. User registration and conflict rejection.
3. Group chat broadcast within channels.
4. One-to-one private direct messaging (DM isolation).
5. Presence detection and graceful disconnection (TCP FIN / DISCONNECT).
6. Malformed input and validation errors do not crash the server or close the connection.
7. Frames combined in one TCP write or split across several writes on a real socket.
8. Three simultaneous clients: one aborts with RST, the others keep chatting, it reconnects.
9. Oversized frames close only the offending connection.
10. Connection events are written to the server log file.
"""

import sys
import os
import time
import socket
import threading
import tempfile
import unittest
from typing import Optional, Dict, Any

# Ensure src/ is importable
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src")))

from protocol import (
    recv_message,
    send_message,
    MSG_REGISTER,
    MSG_LOGIN,
    MSG_REGISTER_ACK,
    MSG_REGISTER_FAIL,
    MSG_BROADCAST,
    MSG_DIRECT,
    MSG_ROOM_JOIN,
    MSG_USER_LIST,
    MSG_DISCONNECT,
    MSG_HISTORY,
    MSG_DM_HISTORY,
)
from protocol import (
    HEADER_STRUCT,
    encode_frame,
    abort_connection,
    MSG_ERROR,
    MSG_PING,
    MSG_PONG,
    MSG_USER_SEARCH,
    MSG_USER_SEARCH_RESULT,
    MSG_FRIEND_REQUEST,
    MSG_FRIEND_RESPOND,
    MSG_FRIEND_LIST,
)

LOG_DIR = tempfile.mkdtemp(prefix="peerwire_test_")
LOG_PATH = os.path.join(LOG_DIR, "server.log")
DB_PATH = os.path.join(LOG_DIR, "peerwire_test.db")
os.environ["LOG_FILE"] = LOG_PATH
os.environ["DB_FILE"] = DB_PATH

from server import PeerWireServer  # noqa: E402


def recv_until(sock: socket.socket, target_type: str, timeout: float = 2.0) -> Optional[Dict[str, Any]]:
    """Helper to read messages from socket until a specific type is received or timeout."""
    start = time.time()
    sock.settimeout(0.3)
    while time.time() - start < timeout:
        try:
            msg = recv_message(sock)
            if msg and msg.get("type") == target_type:
                return msg
        except (socket.timeout, TimeoutError):
            continue
        except OSError:
            break
    return None


class TestPeerWireChat(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        """Starts server in background thread on test port 5099."""
        cls.test_port = 5099
        cls.server = PeerWireServer(host="127.0.0.1", port=cls.test_port, db_file=DB_PATH)
        cls.server_thread = threading.Thread(target=cls.server.start, daemon=True)
        cls.server_thread.start()
        cls.server.ready.wait(3)

    @classmethod
    def tearDownClass(cls):
        """Shuts down server after tests."""
        cls.server.shutdown()
        time.sleep(0.2)

    def _create_client(self, username: str, password: str = "pass1234", login: bool = False) -> socket.socket:
        """Helper to create connected socket and register or log in username + password."""
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.connect(("127.0.0.1", self.test_port))
        msg_type = MSG_LOGIN if login else MSG_REGISTER
        send_message(s, {"type": msg_type, "username": username, "password": password})
        ack = recv_until(s, MSG_REGISTER_ACK, timeout=2.0)
        self.assertIsNotNone(ack, f"Authentication failed for {username}")
        return s

    def _close_client(self, sock: socket.socket):
        """Cleanly disconnects client socket."""
        try:
            send_message(sock, {"type": MSG_DISCONNECT})
            sock.close()
        except OSError:
            pass

    def test_01_registration_and_duplicate_rejection(self):
        """Verify username registration and duplicate rejection."""
        s1 = self._create_client("UserOne", "secret123")
        
        # Second socket attempts to claim identical username
        s2 = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s2.connect(("127.0.0.1", self.test_port))
        send_message(s2, {"type": MSG_REGISTER, "username": "UserOne", "password": "otherpass"})
        fail_msg = recv_until(s2, MSG_REGISTER_FAIL, timeout=2.0)
        
        self.assertIsNotNone(fail_msg)
        self.assertIn("already", fail_msg.get("reason", "").lower())
        
        self._close_client(s1)
        self._close_client(s2)
        time.sleep(0.2)

    def test_02_broadcast_messaging_between_peers(self):
        """Verify real-time broadcast messaging between Alice and Bob."""
        alice = self._create_client("Alice")
        bob = self._create_client("Bob")
        
        # Alice broadcasts to #general
        send_message(alice, {
            "type": MSG_BROADCAST,
            "room": "#general",
            "content": "Hello PeerWire network!",
        })
        
        # Bob should receive Alice's broadcast
        received = recv_until(bob, MSG_BROADCAST, timeout=2.0)
        self.assertIsNotNone(received)
        self.assertEqual(received.get("sender"), "Alice")
        self.assertEqual(received.get("content"), "Hello PeerWire network!")
        
        self._close_client(alice)
        self._close_client(bob)
        time.sleep(0.2)

    def test_03_private_direct_message_isolation(self):
        """Verify that private DMs are delivered only to intended recipient."""
        alice = self._create_client("AliceDM")
        bob = self._create_client("BobDM")
        charlie = self._create_client("CharlieDM")
        
        # Bob sends private message to Alice
        send_message(bob, {
            "type": MSG_DIRECT,
            "target": "AliceDM",
            "content": "Confidential transport layer data",
        })
        
        # Alice must receive the DM
        alice_dm = recv_until(alice, MSG_DIRECT, timeout=2.0)
        self.assertIsNotNone(alice_dm)
        self.assertEqual(alice_dm.get("sender"), "BobDM")
        self.assertEqual(alice_dm.get("content"), "Confidential transport layer data")
        
        # Charlie must NOT receive the DM
        charlie_dm = recv_until(charlie, MSG_DIRECT, timeout=0.5)
        self.assertIsNone(charlie_dm, "Private DM was leaked to Charlie!")
        
        self._close_client(alice)
        self._close_client(bob)
        self._close_client(charlie)
        time.sleep(0.2)

    def test_04_graceful_disconnect_handling(self):
        """Verify server cleans up client registry on disconnect."""
        alice = self._create_client("AliceDC")
        bob = self._create_client("BobDC")
        
        # Alice disconnects cleanly
        self._close_client(alice)
        time.sleep(0.25)
        
        # Drain any welcome/registration messages queued in Bob's socket
        drain_start = time.time()
        bob.settimeout(0.1)
        while time.time() - drain_start < 0.3:
            try:
                recv_message(bob)
            except (socket.timeout, TimeoutError, OSError):
                break
        bob.settimeout(None)

        # Bob queries user list; Alice should not be present
        send_message(bob, {"type": MSG_USER_LIST})
        users_resp = recv_until(bob, MSG_USER_LIST, timeout=2.0)
        
        self.assertIsNotNone(users_resp)
        online_names = [u["username"] for u in users_resp.get("users", [])]
        self.assertNotIn("AliceDC", online_names)
        self.assertIn("BobDC", online_names)
        
        self._close_client(bob)


    # ------------------------------------------------------------------ new tests
    def _raw_client(self) -> socket.socket:
        return socket.create_connection(("127.0.0.1", self.test_port))

    def _ping_ok(self, sock) -> bool:
        send_message(sock, {"type": MSG_PING, "id": 99})
        return recv_until(sock, MSG_PONG, timeout=2.0) is not None

    def test_05_malformed_input_gets_error_and_connection_survives(self):
        s = self._create_client("Malformed")
        bad_payloads = [
            b"this is not json",
            bytes([0xFF, 0xFE, 0xFD]),                 # invalid UTF-8
            b"[1, 2, 3]",                              # JSON but not an object
            b'{"content": "no type"}',                 # missing type
            json_bytes({"type": "NO_SUCH_COMMAND"}),
            json_bytes({"type": "BROADCAST", "content": 12345}),
            json_bytes({"type": "BROADCAST", "content": "    "}),
            json_bytes({"type": "BROADCAST", "content": "x" * 2001}),
            json_bytes({"type": "DIRECT", "content": "no target"}),
            json_bytes({"type": "ROOM_JOIN", "room": "bad room name"}),
        ]
        for raw in bad_payloads:
            s.sendall(HEADER_STRUCT.pack(len(raw)) + raw)
            err = recv_until(s, MSG_ERROR, timeout=2.0)
            self.assertIsNotNone(err, f"no ERROR reply for {raw[:40]!r}")
        self.assertTrue(self._ping_ok(s), "connection should still work after malformed input")
        self._close_client(s)
        time.sleep(0.2)

    def test_06_username_validation(self):
        for name in ["ab", "has space", "x" * 21, "semi;colon", 123, None]:
            s = self._raw_client()
            send_message(s, {"type": MSG_REGISTER, "username": name, "password": "pass1234"})
            self.assertIsNotNone(recv_until(s, MSG_REGISTER_FAIL, timeout=2.0), f"{name!r} accepted")
            s.close()
        s = self._raw_client()
        send_message(s, {"type": MSG_BROADCAST, "content": "before register"})
        self.assertIsNotNone(recv_until(s, MSG_ERROR, timeout=2.0))
        s.close()

    def test_07_combined_and_split_frames_on_real_socket(self):
        s = self._raw_client()
        s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        # combined: three frames in one write
        s.sendall(encode_frame({"type": MSG_REGISTER, "username": "Framer", "password": "pass1234"})
                  + encode_frame({"type": MSG_PING, "id": 1})
                  + encode_frame({"type": MSG_USER_LIST}))
        self.assertIsNotNone(recv_until(s, MSG_REGISTER_ACK))
        self.assertIsNotNone(recv_until(s, MSG_PONG))
        self.assertIsNotNone(recv_until(s, MSG_USER_LIST))
        # split: one frame in three writes, the first only 2 bytes of the header
        frame = encode_frame({"type": MSG_BROADCAST, "content": "split across writes ☕"})
        for a, b in [(0, 2), (2, 15), (15, len(frame))]:
            s.sendall(frame[a:b])
            time.sleep(0.15)
        echo = recv_until(s, MSG_BROADCAST, timeout=2.0)
        self.assertIsNotNone(echo)
        self.assertEqual(echo["content"], "split across writes ☕")
        self._close_client(s)
        time.sleep(0.2)

    def test_08_three_clients_abort_and_reconnect(self):
        a = self._create_client("ClientA")
        b = self._create_client("ClientB")
        c = self._create_client("ClientC")
        abort_connection(c)                      # C disappears with RST
        time.sleep(0.3)
        send_message(a, {"type": MSG_BROADCAST, "content": "A still here"})
        got = recv_until(b, MSG_BROADCAST, timeout=2.0)
        self.assertIsNotNone(got)
        self.assertEqual(got["sender"], "ClientA")
        c2 = self._create_client("ClientC", login=True)      # name was released by cleanup
        send_message(b, {"type": MSG_BROADCAST, "content": "welcome back C"})
        got = recv_until(c2, MSG_BROADCAST, timeout=2.0)
        self.assertIsNotNone(got)
        self.assertEqual(got["content"], "welcome back C")
        for s in (a, b, c2):
            self._close_client(s)
        time.sleep(0.2)

    def test_09_oversized_frame_closes_only_that_connection(self):
        good = self._create_client("Survivor")
        bad = self._raw_client()
        bad.sendall(HEADER_STRUCT.pack(10 * 1024 * 1024))
        bad.settimeout(2)
        data = b""
        try:
            while True:
                chunk = bad.recv(4096)
                if not chunk:
                    break
                data += chunk
        except OSError:
            pass
        self.assertIn(b"frame too large", data)
        self.assertTrue(self._ping_ok(good), "other clients must be unaffected")
        bad.close()
        self._close_client(good)
        time.sleep(0.2)

    def test_10_server_log_records_connection_events(self):
        c = self._create_client("Logged")
        abort_connection(c)
        time.sleep(0.4)
        for h in self.server_logger_handlers():
            h.flush()
        with open(LOG_PATH, encoding="utf-8") as f:
            log = f.read()
        self.assertIn("[CONNECT] TCP connection from 127.0.0.1:", log)
        self.assertIn("[REGISTERED] 'Logged'", log)
        self.assertIn("RST received", log)
        self.assertIn("[MALFORMED]", log)

    def test_11_password_authentication_and_rejection(self):
        """Verify password validation, wrong-password rejection, and valid login."""
        # Short / missing password rejected
        s_bad = self._raw_client()
        send_message(s_bad, {"type": MSG_REGISTER, "username": "AuthUser", "password": "12"})
        fail = recv_until(s_bad, MSG_REGISTER_FAIL, timeout=2.0)
        self.assertIsNotNone(fail)
        self.assertIn("password", fail.get("reason", "").lower())
        s_bad.close()

        # Unknown account login rejected
        s_unknown = self._raw_client()
        send_message(s_unknown, {"type": MSG_LOGIN, "username": "NoSuchUser", "password": "pass1234"})
        fail = recv_until(s_unknown, MSG_REGISTER_FAIL, timeout=2.0)
        self.assertIsNotNone(fail)
        self.assertIn("not found", fail.get("reason", "").lower())
        s_unknown.close()

        # Create account then log out
        s1 = self._create_client("AuthUser", "my_secret_pw")
        self._close_client(s1)
        time.sleep(0.2)

        # Wrong password rejected
        s_wrong = self._raw_client()
        send_message(s_wrong, {"type": MSG_LOGIN, "username": "AuthUser", "password": "wrong_password"})
        fail = recv_until(s_wrong, MSG_REGISTER_FAIL, timeout=2.0)
        self.assertIsNotNone(fail)
        self.assertIn("invalid", fail.get("reason", "").lower())
        s_wrong.close()

        # Correct password succeeds
        s2 = self._create_client("AuthUser", "my_secret_pw", login=True)
        self.assertTrue(self._ping_ok(s2))
        self._close_client(s2)

    def test_12_sqlite_database_persistence(self):
        """Verify SQLite stores user accounts and room message history via SQL."""
        import sqlite3
        s1 = self._create_client("SqlUser", "sqlpass123")
        send_message(s1, {"type": MSG_ROOM_JOIN, "room": "#study-group"})
        time.sleep(0.15)
        send_message(s1, {"type": MSG_BROADCAST, "content": "SQLite history check!"})
        echo = recv_until(s1, MSG_BROADCAST, timeout=2.0)
        self.assertIsNotNone(echo)
        self._close_client(s1)
        time.sleep(0.2)

        # Verify directly via SQL SELECT on the SQLite file
        with sqlite3.connect(DB_PATH) as conn:
            user_row = conn.execute("SELECT username FROM users WHERE username_key = ?", ("sqluser",)).fetchone()
            msg_row = conn.execute(
                "SELECT sender, content FROM messages WHERE room = ? AND content = ?",
                ("#study-group", "SQLite history check!"),
            ).fetchone()
        self.assertEqual(user_row, ("SqlUser",))
        self.assertEqual(msg_row, ("SqlUser", "SQLite history check!"))

        # Second user joining #study-group receives HISTORY from SQLite
        s2 = self._create_client("SqlReader", "sqlpass123")
        send_message(s2, {"type": MSG_ROOM_JOIN, "room": "#study-group"})
        hist = None
        for _ in range(10):
            m = recv_until(s2, MSG_HISTORY, timeout=2.0)
            if m and m.get("room") == "#study-group":
                hist = m
                break
        self.assertIsNotNone(hist)
        self.assertTrue(any(m["content"] == "SQLite history check!" for m in hist.get("messages", [])))
        self._close_client(s2)

    def test_13_friend_search_request_accept_and_decline(self):
        """Verify username search, friend request sending, declining, and accepting."""
        alice = self._create_client("ReqAlice", "pass1234")
        bob = self._create_client("ReqBob", "pass1234")

        # Drain initial FRIEND_LIST pushed on login
        recv_until(alice, MSG_FRIEND_LIST, timeout=1.0)
        recv_until(bob, MSG_FRIEND_LIST, timeout=1.0)

        # 1. Alice searches for "ReqB"
        send_message(alice, {"type": MSG_USER_SEARCH, "query": "ReqB"})
        res = recv_until(alice, MSG_USER_SEARCH_RESULT, timeout=2.0)
        self.assertIsNotNone(res)
        self.assertTrue(any(r["username"] == "ReqBob" and r["status"] == "none" for r in res["results"]))

        # 2. Alice sends a friend request to Bob
        send_message(alice, {"type": MSG_FRIEND_REQUEST, "target": "ReqBob"})
        alice_fl = recv_until(alice, MSG_FRIEND_LIST, timeout=2.0)
        bob_fl = recv_until(bob, MSG_FRIEND_LIST, timeout=2.0)
        self.assertIn("ReqBob", alice_fl.get("outgoing", []))
        self.assertIn("ReqAlice", bob_fl.get("incoming", []))

        # 3. Bob declines, then Alice sends again and Bob accepts
        send_message(bob, {"type": MSG_FRIEND_RESPOND, "requester": "ReqAlice", "accept": False})
        bob_fl2 = recv_until(bob, MSG_FRIEND_LIST, timeout=2.0)
        alice_fl2 = recv_until(alice, MSG_FRIEND_LIST, timeout=2.0)
        self.assertEqual(bob_fl2.get("incoming", []), [])
        self.assertEqual(alice_fl2.get("friends", []), [])

        send_message(alice, {"type": MSG_FRIEND_REQUEST, "target": "ReqBob"})
        recv_until(bob, MSG_FRIEND_LIST, timeout=2.0)
        recv_until(alice, MSG_FRIEND_LIST, timeout=2.0)

        send_message(bob, {"type": MSG_FRIEND_RESPOND, "requester": "ReqAlice", "accept": True})
        bob_fl3 = recv_until(bob, MSG_FRIEND_LIST, timeout=2.0)
        alice_fl3 = recv_until(alice, MSG_FRIEND_LIST, timeout=2.0)
        self.assertTrue(any(f["username"] == "ReqAlice" and f["online"] for f in bob_fl3.get("friends", [])))
        self.assertTrue(any(f["username"] == "ReqBob" and f["online"] for f in alice_fl3.get("friends", [])))

        self._close_client(alice)
        self._close_client(bob)

    def test_14_direct_message_history_persistence(self):
        """Verify 1-to-1 direct messages persist in SQLite and load via DM_HISTORY."""
        alice = self._create_client("DmAlice", "pass1234")
        bob = self._create_client("DmBob", "pass1234")

        send_message(alice, {"type": MSG_DIRECT, "target": "DmBob", "content": "Hey Bob, 1-to-1!"})
        dm_echo = recv_until(alice, MSG_DIRECT, timeout=2.0)
        dm_bob = recv_until(bob, MSG_DIRECT, timeout=2.0)
        self.assertIsNotNone(dm_echo)
        self.assertIsNotNone(dm_bob)
        self.assertEqual(dm_bob.get("content"), "Hey Bob, 1-to-1!")

        # Reconnect Bob later and request 1-to-1 DM history with DmAlice
        self._close_client(bob)
        time.sleep(0.1)
        bob2 = self._create_client("DmBob", "pass1234", login=True)
        send_message(bob2, {"type": MSG_DM_HISTORY, "peer": "DmAlice"})
        hist = recv_until(bob2, MSG_DM_HISTORY, timeout=2.0)
        self.assertIsNotNone(hist)
        self.assertEqual(hist.get("peer"), "DmAlice")
        self.assertTrue(any(m.get("content") == "Hey Bob, 1-to-1!" for m in hist.get("messages", [])))

        self._close_client(alice)
        self._close_client(bob2)

    def server_logger_handlers(self):
        import logging
        return logging.getLogger("PeerWireServer").handlers


def json_bytes(obj) -> bytes:
    import json
    return json.dumps(obj).encode()

if __name__ == "__main__":
    unittest.main(verbosity=2)
