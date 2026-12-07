"""
CSC 423 - PeerWire Multi-User TCP Chat Server
=============================================
One listening TCP socket, one worker thread per connected client.

Transport-layer behaviour demonstrated:
1. socket(AF_INET, SOCK_STREAM)  -> an IPv4 TCP socket.
2. bind((host, port)), listen()  -> a passive socket on a well-known port (5000).
3. accept()                      -> returns a NEW connected socket after the
   kernel has completed the three-way handshake (SYN, SYN-ACK, ACK). Every
   connection is identified by the 4-tuple (client IP, client ephemeral port,
   server IP, 5000), which is how one port serves many clients.
4. Explicit length-prefixed framing on top of the byte stream (protocol.py).
5. Connection teardown: recv() returning b"" means FIN (orderly close);
   ConnectionResetError means RST (abort). Keepalive detects silent loss.

Configuration (environment variables, see .env.example):
  PEERWIRE_HOST  (default 0.0.0.0)   PEERWIRE_PORT (default 5000)
  LOG_LEVEL      (default INFO; DEBUG logs every recv() and its frame count)
  LOG_FILE       (default logs/server.log)
A port given on the command line overrides PEERWIRE_PORT.
"""

import hashlib
import hmac
import logging
import logging.handlers
import os
import socket
import struct
import sys
import threading
from datetime import datetime
from typing import Dict, Optional, Tuple

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from db import PeerWireDB  # noqa: E402
from protocol import (  # noqa: E402
    FrameDecoder,
    FrameTooLarge,
    ProtocolError,
    encode_frame,
    parse_payload,
    send_message,
    MAX_MESSAGE_CHARS,
    MIN_PASSWORD_CHARS,
    MAX_PASSWORD_CHARS,
    USERNAME_RE,
    ROOM_RE,
    MSG_REGISTER,
    MSG_LOGIN,
    MSG_REGISTER_ACK,
    MSG_REGISTER_FAIL,
    MSG_BROADCAST,
    MSG_DIRECT,
    MSG_ROOM_JOIN,
    MSG_USER_LIST,
    MSG_SYSTEM,
    MSG_ERROR,
    MSG_DISCONNECT,
    MSG_PING,
    MSG_PONG,
    MSG_HISTORY,
    MSG_USER_SEARCH,
    MSG_USER_SEARCH_RESULT,
    MSG_FRIEND_REQUEST,
    MSG_FRIEND_RESPOND,
    MSG_FRIEND_LIST,
    MSG_DM_HISTORY,
)

SEND_TIMEOUT_SECONDS = 5      # a client that stops reading is dropped after this
KEEPALIVE_IDLE_SECONDS = 60   # first keepalive probe after 60 s of silence
KEEPALIVE_INTERVAL_SECONDS = 10
KEEPALIVE_PROBES = 3

logger = logging.getLogger("PeerWireServer")


def configure_logging() -> None:
    """Console + rotating file log. Safe to call more than once."""
    if logger.handlers:
        return
    level = getattr(logging, os.environ.get("LOG_LEVEL", "INFO").upper(), logging.INFO)
    logger.setLevel(level)
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] (%(threadName)s) %(message)s",
                            datefmt="%Y-%m-%d %H:%M:%S")
    console = logging.StreamHandler()
    console.setFormatter(fmt)
    logger.addHandler(console)
    log_file = os.environ.get("LOG_FILE", os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "..", "logs", "server.log"))
    try:
        os.makedirs(os.path.dirname(log_file), exist_ok=True)
        fh = logging.handlers.RotatingFileHandler(log_file, maxBytes=1_000_000,
                                                  backupCount=3, encoding="utf-8")
        fh.setFormatter(fmt)
        logger.addHandler(fh)
    except OSError as e:
        logger.warning(f"File logging disabled: {e}")


def enable_keepalive(sock: socket.socket) -> None:
    """Ask the OS to probe idle connections so silent client loss is detected."""
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
    if hasattr(socket, "SIO_KEEPALIVE_VALS"):  # Windows
        sock.ioctl(socket.SIO_KEEPALIVE_VALS,
                   (1, KEEPALIVE_IDLE_SECONDS * 1000, KEEPALIVE_INTERVAL_SECONDS * 1000))
    else:  # Linux
        for opt, val in (("TCP_KEEPIDLE", KEEPALIVE_IDLE_SECONDS),
                         ("TCP_KEEPINTVL", KEEPALIVE_INTERVAL_SECONDS),
                         ("TCP_KEEPCNT", KEEPALIVE_PROBES)):
            if hasattr(socket, opt):
                sock.setsockopt(socket.IPPROTO_TCP, getattr(socket, opt), val)


def set_send_timeout(sock: socket.socket, seconds: int) -> None:
    """Limit how long sendall() may block, without affecting recv()."""
    try:
        if sys.platform == "win32":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDTIMEO, seconds * 1000)
        else:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDTIMEO, struct.pack("ll", seconds, 0))
    except OSError:
        pass


class ClientSession:
    """A registered client and its connected TCP socket."""

    def __init__(self, sock: socket.socket, addr: Tuple[str, int], username: str):
        self.sock = sock
        self.addr = addr  # (client IP, client ephemeral port)
        self.username = username
        self.room = "#general"
        self.connected_at = datetime.now()


def _hash_password(password: str, salt: Optional[bytes] = None) -> Tuple[str, str]:
    """Return (salt_hex, pbkdf2_hash_hex) using PBKDF2-HMAC-SHA256."""
    if salt is None:
        salt = os.urandom(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 100_000)
    return salt.hex(), digest.hex()


def _verify_password(password: str, salt_hex: str, expected_hash_hex: str) -> bool:
    """Verify a password in constant time against its stored salted hash."""
    _, computed = _hash_password(password, bytes.fromhex(salt_hex))
    return hmac.compare_digest(computed, expected_hash_hex)


class PeerWireServer:
    def __init__(self, host: str = "0.0.0.0", port: int = 5000, db_file: Optional[str] = None):
        configure_logging()
        self.host = host
        self.port = port
        self.server_sock: Optional[socket.socket] = None
        self.is_running = False
        self.ready = threading.Event()
        self.clients: Dict[str, ClientSession] = {}  # username -> session
        self.lock = threading.RLock()
        db_path = db_file or os.environ.get(
            "DB_FILE",
            os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "peerwire.db"),
        )
        self.db = PeerWireDB(db_path)

    # ------------------------------------------------------------------ start
    def start(self):
        self.server_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        # SO_REUSEADDR lets the server restart while old connections sit in TIME_WAIT
        self.server_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            self.server_sock.bind((self.host, self.port))
            self.server_sock.listen(50)
            self.is_running = True
            self.ready.set()
            logger.info(f"PeerWire TCP server listening on {self.host}:{self.port} "
                        f"(SOCK_STREAM, 4-byte length-prefixed JSON)")
            self._accept_loop()
        except OSError as e:
            logger.error(f"Failed to start server on {self.host}:{self.port}: {e}")
            self.ready.set()
        finally:
            self.shutdown()

    def _accept_loop(self):
        while self.is_running:
            try:
                client_sock, client_addr = self.server_sock.accept()
            except OSError:
                break  # listening socket closed during shutdown
            ip, port = client_addr
            try:
                sip, sport = client_sock.getsockname()[:2]
            except OSError:
                sip, sport = self.host, self.port
            logger.info(f"[CONNECT] TCP connection from {ip}:{port} "
                        f"(handshake complete, server side {sip}:{sport})")
            threading.Thread(target=self._handle_client, args=(client_sock, client_addr),
                             name=f"{ip}:{port}", daemon=True).start()

    # ------------------------------------------------------- per-connection
    def _handle_client(self, sock: socket.socket, addr: Tuple[str, int]):
        username: Optional[str] = None
        reason = "unknown"
        decoder = FrameDecoder()
        try:
            enable_keepalive(sock)
            set_send_timeout(sock, SEND_TIMEOUT_SECONDS)
            while self.is_running:
                data = sock.recv(4096)
                if not data:
                    reason = "client closed the connection (FIN received)"
                    break
                frames = decoder.feed(data)
                logger.debug(f"read {len(data)} bytes -> {len(frames)} complete frame(s), "
                             f"{decoder.buffered} byte(s) buffered")
                for raw in frames:
                    try:
                        msg = parse_payload(raw)
                    except ProtocolError as e:
                        logger.warning(f"[MALFORMED] from {addr[0]}:{addr[1]}: {e}")
                        send_message(sock, {"type": MSG_ERROR, "message": str(e)})
                        continue
                    if username is None:
                        username = self._handle_unregistered(sock, addr, msg)
                        continue
                    if msg["type"] == MSG_DISCONNECT:
                        reason = "client sent DISCONNECT"
                        return
                    self._dispatch_message(username, msg)
        except FrameTooLarge as e:
            reason = f"oversized frame ({e}); connection closed"
            logger.warning(f"[MALFORMED] {addr[0]}:{addr[1]}: {e}")
            send_message(sock, {"type": MSG_ERROR, "message": "frame too large"})
        except (ConnectionResetError, ConnectionAbortedError):
            reason = "connection reset by peer (RST received)"
        except OSError as e:
            reason = f"socket error: {e}"
        except Exception as e:  # never let one client take the server down
            reason = f"unexpected error: {e!r}"
            logger.exception(f"Unexpected error for {addr[0]}:{addr[1]}")
        finally:
            logger.info(f"[DISCONNECT] {username or 'unregistered'} @ {addr[0]}:{addr[1]}: {reason}")
            if username:
                self._remove_client(username)
            try:
                sock.close()
            except OSError:
                pass

    def _handle_unregistered(self, sock, addr, msg) -> Optional[str]:
        """Before authentication only REGISTER, LOGIN, PING and DISCONNECT are accepted."""
        mtype = msg["type"]
        if mtype == MSG_PING:
            send_message(sock, {"type": MSG_PONG})
            return None
        if mtype == MSG_DISCONNECT:
            sock.shutdown(socket.SHUT_RDWR)
            return None
        if mtype not in (MSG_REGISTER, MSG_LOGIN):
            send_message(sock, {"type": MSG_ERROR, "message": "register or log in first"})
            return None

        raw_name = msg.get("username")
        raw_pass = msg.get("password")
        if not isinstance(raw_name, str) or not USERNAME_RE.match(raw_name.strip()):
            send_message(sock, {"type": MSG_REGISTER_FAIL,
                                "reason": "Invalid username: 3-20 letters, digits or underscore"})
            logger.info(f"[AUTH FAIL] {addr[0]}:{addr[1]} invalid username {str(raw_name)[:30]!r}")
            return None
        if not isinstance(raw_pass, str) or not (MIN_PASSWORD_CHARS <= len(raw_pass) <= MAX_PASSWORD_CHARS):
            send_message(sock, {"type": MSG_REGISTER_FAIL,
                                "reason": f"Invalid password: {MIN_PASSWORD_CHARS}-{MAX_PASSWORD_CHARS} characters required"})
            logger.info(f"[AUTH FAIL] {addr[0]}:{addr[1]} invalid password length for {raw_name.strip()!r}")
            return None

        name = raw_name.strip()
        key = name.lower()

        with self.lock:
            if mtype == MSG_REGISTER:
                if any(u.lower() == key for u in self.clients):
                    send_message(sock, {"type": MSG_REGISTER_FAIL, "reason": "Username already taken"})
                    return None
                salt_hex, hash_hex = _hash_password(raw_pass)
                if not self.db.create_user(name, salt_hex, hash_hex):
                    send_message(sock, {"type": MSG_REGISTER_FAIL,
                                        "reason": "Account already exists; please log in."})
                    logger.info(f"[REGISTER FAIL] {addr[0]}:{addr[1]} account {name!r} already exists")
                    return None
            else:  # MSG_LOGIN
                acct = self.db.get_user(name)
                if not acct:
                    send_message(sock, {"type": MSG_REGISTER_FAIL,
                                        "reason": "Account not found; please create an account first."})
                    logger.info(f"[LOGIN FAIL] {addr[0]}:{addr[1]} unknown account {name!r}")
                    return None
                if not _verify_password(raw_pass, acct["salt_hex"], acct["hash_hex"]):
                    send_message(sock, {"type": MSG_REGISTER_FAIL,
                                        "reason": "Invalid username or password."})
                    logger.info(f"[LOGIN FAIL] {addr[0]}:{addr[1]} bad password for {name!r}")
                    return None
                name = acct["username"]
                if any(u.lower() == key for u in self.clients):
                    send_message(sock, {"type": MSG_REGISTER_FAIL,
                                        "reason": "User is already signed in."})
                    logger.info(f"[LOGIN FAIL] {addr[0]}:{addr[1]} {name!r} already online")
                    return None

            self.clients[name] = ClientSession(sock, addr, name)

        send_message(sock, {
            "type": MSG_REGISTER_ACK,
            "username": name,
            "room": "#general",
            "info": f"Connected to PeerWire server port {self.port}",
            "client_addr": f"{addr[0]}:{addr[1]}",
        })
        action = "REGISTERED" if mtype == MSG_REGISTER else "LOGGED IN"
        logger.info(f"[{action}] '{name}' on {addr[0]}:{addr[1]}")
        self._send_friend_list(name)
        self._push_user_list()
        self._notify_friends_presence(name)
        return name

    # -------------------------------------------------------------- routing
    def _error(self, username: str, text: str):
        with self.lock:
            s = self.clients.get(username)
        if s:
            self._send(s, {"type": MSG_ERROR, "message": text})

    def _valid_content(self, username: str, msg: dict) -> Optional[str]:
        content = msg.get("content")
        if not isinstance(content, str):
            self._error(username, "'content' must be a string")
            return None
        content = content.strip()
        if not content:
            self._error(username, "message is empty")
            return None
        if len(content) > MAX_MESSAGE_CHARS:
            self._error(username, f"message longer than {MAX_MESSAGE_CHARS} characters")
            return None
        return content

    def _dispatch_message(self, sender: str, msg: dict):
        mtype = msg["type"]
        if mtype == MSG_BROADCAST:
            content = self._valid_content(sender, msg)
            if content is None:
                return
            with self.lock:
                room = self.clients[sender].room if sender in self.clients else "#general"
            self._broadcast_chat(sender, room, content)
        elif mtype == MSG_DIRECT:
            target = msg.get("target")
            if not isinstance(target, str) or not target:
                self._error(sender, "'target' must be a username")
                return
            content = self._valid_content(sender, msg)
            if content is not None:
                self._send_direct_message(sender, target, content)
        elif mtype == MSG_ROOM_JOIN:
            room = msg.get("room")
            if not isinstance(room, str) or not ROOM_RE.match(room):
                self._error(sender, "invalid room name (e.g. #general)")
                return
            self._change_room(sender, room)
        elif mtype == MSG_USER_LIST:
            self._send_user_list(sender)
        elif mtype == MSG_USER_SEARCH:
            query = msg.get("query", "")
            if not isinstance(query, str):
                self._error(sender, "'query' must be a string")
                return
            self._handle_user_search(sender, query)
        elif mtype == MSG_FRIEND_REQUEST:
            target = msg.get("target")
            if not isinstance(target, str) or not target.strip():
                self._error(sender, "'target' must be a username")
                return
            self._handle_friend_request(sender, target)
        elif mtype == MSG_FRIEND_RESPOND:
            requester = msg.get("requester")
            if not isinstance(requester, str) or not requester.strip():
                self._error(sender, "'requester' must be a username")
                return
            self._handle_friend_respond(sender, requester, bool(msg.get("accept", False)))
        elif mtype == MSG_FRIEND_LIST:
            self._send_friend_list(sender)
        elif mtype == MSG_DM_HISTORY:
            peer = msg.get("peer")
            if not isinstance(peer, str) or not peer.strip():
                self._error(sender, "'peer' must be a username")
                return
            self._send_dm_history(sender, peer.strip())
        elif mtype == MSG_PING:
            with self.lock:
                s = self.clients.get(sender)
            if s:
                self._send(s, {"type": MSG_PONG, "id": msg.get("id")})
        else:
            logger.warning(f"[MALFORMED] '{sender}' sent unknown type {str(mtype)[:30]!r}")
            self._error(sender, f"unknown message type {str(mtype)[:30]!r}")

    def _send(self, session: ClientSession, payload: dict) -> None:
        """Send to one client; a stalled client that times out is woken and dropped."""
        try:
            session.sock.sendall(encode_frame(payload))
        except TimeoutError:
            logger.warning(f"[SEND FAILED] '{session.username}' send timed out; dropping")
            try:
                session.sock.shutdown(socket.SHUT_RDWR)  # wakes its recv() thread
            except OSError:
                pass
        except OSError:
            # Peer already closed or reset; its recv() loop handles teardown cleanly.
            logger.warning(f"[SEND FAILED] '{session.username}' not accepting data; dropping")

    def _send_room_history(self, sock: socket.socket, room: str) -> None:
        recent = self.db.get_recent_messages(room, limit=25)
        if recent:
            send_message(sock, {"type": MSG_HISTORY, "room": room, "messages": recent})

    def _broadcast_chat(self, sender: str, room: str, content: str):
        ts = datetime.now().strftime("%H:%M:%S")
        self.db.save_message(room, sender, content, ts)
        payload = {"type": MSG_BROADCAST, "sender": sender, "room": room,
                   "content": content, "timestamp": ts}
        with self.lock:
            targets = [s for s in self.clients.values() if s.room == room]
        for s in targets:
            self._send(s, payload)
        logger.info(f"[{room}] message from '{sender}' ({len(content)} chars) "
                    f"to {len(targets)} client(s)")

    def _send_dm_history(self, sender: str, peer: str) -> None:
        acct = self.db.get_user(peer)
        canonical_peer = acct["username"] if acct else peer
        msgs = self.db.get_direct_messages(sender, canonical_peer, limit=40)
        with self.lock:
            s = self.clients.get(sender)
        if s:
            self._send(s, {"type": MSG_DM_HISTORY, "peer": canonical_peer, "messages": msgs})

    def _send_direct_message(self, sender: str, target: str, content: str):
        ts = datetime.now().strftime("%H:%M:%S")
        acct = self.db.get_user(target)
        canonical_target = acct["username"] if acct else target
        with self.lock:
            target_s = self.clients.get(canonical_target)
            sender_s = self.clients.get(sender)
        if not acct and not target_s:
            if sender_s:
                self._send(sender_s, {"type": MSG_SYSTEM, "content": f"User '{target}' does not exist."})
            return
        self.db.save_direct_message(sender, canonical_target, content, ts)
        payload = {"type": MSG_DIRECT, "sender": sender, "target": canonical_target,
                   "content": content, "timestamp": ts}
        if target_s:
            self._send(target_s, payload)
        if sender_s and sender_s is not target_s:
            self._send(sender_s, dict(payload, is_echo=True))
        logger.info(f"[DM] '{sender}' -> '{canonical_target}' ({len(content)} chars)")

    def _change_room(self, username: str, new_room: str):
        with self.lock:
            s = self.clients.get(username)
            if not s:
                return
            old_room, s.room = s.room, new_room
        self._broadcast_system(f"<- {username} left {old_room}", room=old_room)
        self._send_room_history(s.sock, new_room)
        self._broadcast_system(f"-> {username} joined {new_room}", room=new_room)
        self._push_user_list()

    def _broadcast_system(self, content: str, room: Optional[str] = None):
        payload = {"type": MSG_SYSTEM, "content": content, "room": room}
        with self.lock:
            targets = [s for s in self.clients.values() if room is None or s.room == room]
        for s in targets:
            self._send(s, payload)

    def _user_list(self):
        with self.lock:
            return [{"username": s.username, "room": s.room, "port": s.addr[1]}
                    for s in self.clients.values()]

    def _push_user_list(self):
        payload = {"type": MSG_USER_LIST, "users": self._user_list()}
        with self.lock:
            targets = list(self.clients.values())
        for s in targets:
            self._send(s, payload)

    def _send_user_list(self, username: str):
        with self.lock:
            s = self.clients.get(username)
        if s:
            self._send(s, {"type": MSG_USER_LIST, "users": self._user_list()})

    def _build_friend_payload(self, username: str) -> dict:
        data = self.db.get_friends_and_requests(username)
        with self.lock:
            online_map = {u.lower(): s for u, s in self.clients.items()}
        friends = []
        for fname in data["friends"]:
            sess = online_map.get(fname.lower())
            friends.append({
                "username": fname,
                "online": sess is not None,
                "port": sess.addr[1] if sess else None,
            })
        return {
            "type": MSG_FRIEND_LIST,
            "friends": friends,
            "incoming": data["incoming"],
            "outgoing": data["outgoing"],
        }

    def _send_friend_list(self, username: str) -> None:
        with self.lock:
            s = self.clients.get(username)
        if s:
            self._send(s, self._build_friend_payload(username))

    def _notify_friends_presence(self, username: str) -> None:
        if not self.is_running:
            return
        try:
            data = self.db.get_friends_and_requests(username)
        except Exception:
            return
        for fname in data["friends"]:
            self._send_friend_list(fname)

    def _handle_user_search(self, sender: str, query: str) -> None:
        results = self.db.search_users(query, sender, limit=15)
        with self.lock:
            online_keys = {u.lower() for u in self.clients}
            s = self.clients.get(sender)
        for r in results:
            r["online"] = r["username"].lower() in online_keys
        if s:
            self._send(s, {"type": MSG_USER_SEARCH_RESULT, "query": query, "results": results})

    def _handle_friend_request(self, sender: str, target: str) -> None:
        ok, info = self.db.send_friend_request(sender, target)
        with self.lock:
            sender_s = self.clients.get(sender)
        if not ok:
            if sender_s:
                self._send(sender_s, {"type": MSG_SYSTEM, "content": info})
            return

        kind, canonical_target = info.split(":", 1)
        with self.lock:
            target_s = self.clients.get(canonical_target)
        if kind == "accepted_mutual":
            if sender_s:
                self._send(sender_s, {"type": MSG_SYSTEM, "content": f"You and {canonical_target} are now friends!"})
            if target_s:
                self._send(target_s, {"type": MSG_SYSTEM, "content": f"You and {sender} are now friends!"})
        else:
            if sender_s:
                self._send(sender_s, {"type": MSG_SYSTEM, "content": f"Friend request sent to {canonical_target}."})
            if target_s:
                self._send(target_s, {"type": MSG_SYSTEM, "content": f"Friend request received from {sender}! Accept or decline in Friends."})
        self._send_friend_list(sender)
        self._send_friend_list(canonical_target)

    def _handle_friend_respond(self, recipient: str, requester: str, accept: bool) -> None:
        ok, info = self.db.respond_friend_request(recipient, requester, accept)
        with self.lock:
            rec_s = self.clients.get(recipient)
        if not ok:
            if rec_s:
                self._send(rec_s, {"type": MSG_SYSTEM, "content": info})
            return

        canonical_req = info
        with self.lock:
            req_s = self.clients.get(canonical_req)
        verb = "accepted" if accept else "declined"
        if rec_s:
            self._send(rec_s, {"type": MSG_SYSTEM, "content": f"You {verb} {canonical_req}'s friend request."})
        if req_s:
            self._send(req_s, {"type": MSG_SYSTEM, "content": f"{recipient} {verb} your friend request."})
        self._send_friend_list(recipient)
        self._send_friend_list(canonical_req)

    def _remove_client(self, username: str):
        with self.lock:
            s = self.clients.pop(username, None)
        if s:
            logger.info(f"[CLEANUP] '{username}' removed from registry "
                        f"({len(self.clients)} client(s) remain)")
            self._push_user_list()
            self._notify_friends_presence(username)

    # ------------------------------------------------------------- shutdown
    def shutdown(self):
        if not self.is_running and self.server_sock is None:
            return
        self.is_running = False
        logger.info("Shutting down PeerWire server...")
        with self.lock:
            sessions = list(self.clients.values())
            self.clients.clear()
        for s in sessions:
            send_message(s.sock, {"type": MSG_SYSTEM, "content": "Server is shutting down."})
            try:
                s.sock.close()
            except OSError:
                pass
        if self.server_sock:
            try:
                self.server_sock.close()
            except OSError:
                pass
            self.server_sock = None
        time_to_wait = 0.05
        import time
        time.sleep(time_to_wait)
        self.db.close()
        logger.info("PeerWire server stopped.")


def main():
    host = os.environ.get("PEERWIRE_HOST", "0.0.0.0")
    port_text = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("PEERWIRE_PORT", "5000")
    try:
        port = int(port_text)
        if not 1 <= port <= 65535:
            raise ValueError
    except ValueError:
        print(f"Invalid port {port_text!r}. Usage: python {sys.argv[0]} [port]")
        sys.exit(1)
    server = PeerWireServer(host=host, port=port)
    try:
        server.start()
    except KeyboardInterrupt:
        server.shutdown()


if __name__ == "__main__":
    main()
