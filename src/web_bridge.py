"""
CSC 423 - PeerWire Web-to-TCP Bridge (HTTP + RFC 6455 WebSocket)
================================================================
Serves a mobile-friendly web chat UI over HTTP and bridges each browser
WebSocket session to a dedicated raw TCP socket connection on PeerWireServer.

Relationship to TCP (for CSC 423):
- A phone/desktop browser cannot open raw TCP sockets directly; it connects
  via HTTP and upgrades to a WebSocket (RFC 6455) over TCP.
- For every connected browser user, this bridge opens an independent TCP
  socket (`127.0.0.1:5000`) to `PeerWireServer`, sending and receiving the
  exact 4-byte length-prefixed JSON frames defined in `src/protocol.py`.
- Because `PeerWireServer` handles every connection uniformly, phone browser
  users and desktop GUI/CLI TCP users can chat together in real time.
"""

import asyncio
import base64
import hashlib
import json
import logging
import os
import struct
import sys
from typing import Optional

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from protocol import (  # noqa: E402
    FrameDecoder,
    FrameTooLarge,
    MAX_FRAME_BYTES,
    MSG_DISCONNECT,
    encode_frame,
)

WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
logger = logging.getLogger("PeerWireWebBridge")

HTML_PAGE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, maximum-scale=1">
<title>PeerWire — Real-Time Chat</title>
<style>
  :root {
    --accent: #2563eb;
    --bg: #1e1e2e;
    --panel: #181825;
    --card: #26263a;
    --input: #11111b;
    --text: #e0e2ec;
    --dim: #9399b2;
    --green: #a6e3a1;
    --dm: #cba6f7;
    --border: #313244;
  }
  * { box-sizing: border-box; }
  html, body {
    margin: 0; padding: 0; height: 100%;
    background: var(--bg); color: var(--text);
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
  }
  .hidden { display: none !important; }

  /* Login Screen */
  #login-screen {
    min-height: 100%; display: flex; align-items: center; justify-content: center; padding: 20px;
  }
  .login-card {
    width: 100%; max-width: 390px; background: var(--card);
    border: 1px solid var(--border); border-radius: 14px; padding: 26px 22px;
    box-shadow: 0 12px 32px rgba(0,0,0,0.35);
  }
  .brand { font-size: 28px; font-weight: 800; color: var(--accent); margin: 0 0 4px; text-align: center; }
  .subtitle { font-size: 13px; color: var(--dim); margin: 0 0 22px; text-align: center; }
  label { display: block; font-size: 12px; font-weight: 700; margin-bottom: 6px; color: var(--text); }
  input[type="text"], input[type="range"] { width: 100%; }
  .text-input {
    width: 100%; padding: 12px; border-radius: 8px; border: 1px solid var(--border);
    background: var(--input); color: #fff; font-size: 16px; outline: none;
  }
  .text-input:focus { border-color: var(--accent); }
  .btn {
    border: 0; border-radius: 8px; padding: 11px 16px; font-size: 15px; font-weight: 700;
    cursor: pointer; color: #fff; background: var(--accent);
  }
  .btn:disabled { opacity: 0.55; cursor: not-allowed; }
  .btn-secondary { background: var(--border); color: var(--text); font-size: 13px; padding: 8px 11px; }
  .err-msg { color: #f38ba8; font-size: 13px; min-height: 18px; margin: 8px 0 4px; }
  .auth-tabs {
    display: flex; gap: 6px; margin-bottom: 16px; background: var(--input);
    padding: 4px; border-radius: 9px; border: 1px solid var(--border);
  }
  .auth-tab {
    flex: 1; border: 0; border-radius: 6px; padding: 8px; font-size: 13px; font-weight: 700;
    cursor: pointer; background: transparent; color: var(--dim);
  }
  .auth-tab.active { background: var(--accent); color: #fff; }

  /* Main App Layout */
  #chat-screen { display: flex; flex-direction: column; height: 100dvh; }
  header {
    background: var(--panel); border-bottom: 1px solid var(--border);
    padding: 10px 14px; display: flex; align-items: center; gap: 10px; flex-wrap: wrap;
  }
  header .logo { font-size: 18px; font-weight: 800; color: var(--accent); }
  .badge {
    font-family: Consolas, monospace; font-size: 11px; padding: 4px 8px;
    border-radius: 6px; background: var(--bg); color: var(--green);
    border: 1px solid var(--border);
  }
  .badge.off { color: #f38ba8; }
  .spacer { flex: 1; }

  .workspace { flex: 1; display: flex; min-height: 0; position: relative; }
  aside {
    width: 240px; background: var(--panel); border-right: 1px solid var(--border);
    padding: 12px; display: flex; flex-direction: column; gap: 12px; overflow-y: auto;
  }
  .sec-title { font-size: 11px; font-weight: 800; color: var(--dim); letter-spacing: 0.06em; margin-bottom: 6px; }
  .nav-list { list-style: none; padding: 0; margin: 0; display: flex; flex-direction: column; gap: 4px; }
  .nav-item {
    padding: 8px 10px; border-radius: 7px; font-size: 14px; cursor: pointer;
    background: var(--input); color: var(--text); border: 1px solid transparent;
  }
  .nav-item.active { background: var(--accent); color: #fff; font-weight: 700; }
  .peer-item { color: var(--green); display: flex; justify-content: space-between; align-items: center; }
  .peer-port { font-family: Consolas, monospace; font-size: 11px; color: var(--dim); }

  main { flex: 1; display: flex; flex-direction: column; min-width: 0; padding: 12px; gap: 10px; }
  .room-bar { display: flex; justify-content: space-between; align-items: center; }
  .room-name { font-size: 17px; font-weight: 800; }
  #messages {
    flex: 1; overflow-y: auto; background: var(--input); border: 1px solid var(--border);
    border-radius: 10px; padding: 12px; display: flex; flex-direction: column; gap: 7px;
  }
  .msg { font-size: 14px; line-height: 1.4; word-wrap: break-word; }
  .msg .ts { font-size: 11px; color: var(--dim); margin-right: 5px; }
  .msg .sender { font-weight: 700; color: #89b4fa; }
  .msg.self .sender { color: var(--accent); }
  .msg.dm { background: rgba(203,166,247,0.09); border-left: 3px solid var(--dm); padding: 4px 8px; border-radius: 4px; }
  .msg.dm .sender { color: var(--dm); }
  .msg.sys { color: #94e2d5; font-style: italic; font-size: 13px; }

  .composer { display: flex; gap: 8px; }
  .composer input { flex: 1; }

  /* RGB Drawer */
  #rgb-modal {
    position: fixed; inset: 0; background: rgba(0,0,0,0.55);
    display: flex; align-items: center; justify-content: center; padding: 16px; z-index: 50;
  }
  .rgb-card {
    width: 100%; max-width: 360px; background: var(--card); border: 1px solid var(--border);
    border-radius: 12px; padding: 18px;
  }
  .preview-swatch {
    height: 40px; border-radius: 8px; display: flex; align-items: center; justify-content: center;
    font-weight: 700; margin: 10px 0; background: var(--accent); color: #fff;
  }
  .presets { display: flex; gap: 6px; margin-bottom: 10px; }
  .presets button { flex: 1; font-size: 12px; padding: 7px; }

  #menu-btn { display: none; }
  @media (max-width: 720px) {
    #menu-btn { display: inline-block; }
    aside {
      position: absolute; top: 0; bottom: 0; left: 0; z-index: 20;
      transform: translateX(-105%); transition: transform 0.2s ease;
    }
    aside.open { transform: translateX(0); box-shadow: 8px 0 24px rgba(0,0,0,0.5); }
    .badge { display: none; }
  }
</style>
</head>
<body>

<section id="login-screen">
  <div class="login-card">
    <h1 class="brand">PeerWire</h1>
    <p class="subtitle">Multi-User Real-Time TCP Chat (WebSocket &rarr; TCP Socket)</p>
    <div class="auth-tabs">
      <button id="tab-register" class="auth-tab active" type="button">Create Account</button>
      <button id="tab-login" class="auth-tab" type="button">Log In</button>
    </div>
    <label for="username-input">Username (3–20 letters, digits, or _)</label>
    <input id="username-input" class="text-input" type="text" maxlength="20" placeholder="e.g. Alice" autocomplete="username" style="margin-bottom:12px;">
    <label for="password-input">Password (minimum 4 characters)</label>
    <input id="password-input" class="text-input" type="password" maxlength="128" placeholder="Enter password" autocomplete="current-password">
    <div id="login-error" class="err-msg"></div>
    <button id="connect-btn" class="btn" style="width:100%">Create Account &amp; Connect</button>
  </div>
</section>

<section id="chat-screen" class="hidden">
  <header>
    <button id="menu-btn" class="btn btn-secondary">Rooms / Peers</button>
    <span class="logo">PeerWire</span>
    <span id="whoami" style="font-size:13px;font-weight:700;"></span>
    <span id="tcp-badge" class="badge">TCP: Connecting...</span>
    <span class="spacer"></span>
    <button id="rgb-open-btn" class="btn btn-secondary">RGB Theme</button>
    <button id="disconnect-btn" class="btn btn-secondary">Quit</button>
  </header>

  <div class="workspace">
    <aside id="sidebar">
      <div>
        <div class="sec-title">CHANNELS</div>
        <ul id="room-list" class="nav-list">
          <li class="nav-item active" data-room="#general">#general</li>
          <li class="nav-item" data-room="#study-group">#study-group</li>
          <li class="nav-item" data-room="#announcements">#announcements</li>
        </ul>
      </div>
      <div style="flex:1;min-height:0;display:flex;flex-direction:column;">
        <div class="sec-title">ONLINE PEERS (Tap to DM)</div>
        <ul id="peer-list" class="nav-list" style="overflow-y:auto;"></ul>
      </div>
    </aside>

    <main>
      <div class="room-bar">
        <span id="room-title" class="room-name">#general</span>
        <span style="font-size:12px;color:var(--dim);">Commands: /msg, /join, /users, /ping, /quit</span>
      </div>
      <div id="messages"></div>
      <div class="composer">
        <input id="msg-input" class="text-input" type="text" placeholder="Type a message..." autocomplete="off">
        <button id="send-btn" class="btn">Send</button>
      </div>
    </main>
  </div>
</section>

<div id="rgb-modal" class="hidden">
  <div class="rgb-card">
    <h3 style="margin:0 0 6px;">Custom RGB Theme</h3>
    <p style="margin:0 0 10px;font-size:12px;color:var(--dim);">Drag the sliders to customize your chat accent color:</p>
    <label>Red (R): <span id="r-val">37</span></label>
    <input id="r-slider" type="range" min="0" max="255" value="37">
    <label>Green (G): <span id="g-val">99</span></label>
    <input id="g-slider" type="range" min="0" max="255" value="99">
    <label>Blue (B): <span id="b-val">235</span></label>
    <input id="b-slider" type="range" min="0" max="255" value="235">
    <div id="swatch" class="preview-swatch">#2563EB</div>
    <div class="presets">
      <button class="btn" style="background:#2563eb" onclick="setRGB(37,99,235)">Blue</button>
      <button class="btn" style="background:#059669" onclick="setRGB(5,150,105)">Emerald</button>
      <button class="btn" style="background:#7c3aed" onclick="setRGB(124,58,237)">Violet</button>
    </div>
    <button id="rgb-close-btn" class="btn btn-secondary" style="width:100%">Done</button>
  </div>
</div>

<script>
  let ws = null;
  let myUsername = "";
  let currentRoom = "#general";
  let pingTimer = null;
  let authMode = "REGISTER";

  const loginScreen = document.getElementById("login-screen");
  const chatScreen = document.getElementById("chat-screen");
  const usernameInput = document.getElementById("username-input");
  const passwordInput = document.getElementById("password-input");
  const tabRegister = document.getElementById("tab-register");
  const tabLogin = document.getElementById("tab-login");
  const loginError = document.getElementById("login-error");
  const connectBtn = document.getElementById("connect-btn");
  const messagesDiv = document.getElementById("messages");
  const msgInput = document.getElementById("msg-input");
  const tcpBadge = document.getElementById("tcp-badge");
  const sidebar = document.getElementById("sidebar");

  function setRGB(r, g, b) {
    document.getElementById("r-slider").value = r;
    document.getElementById("g-slider").value = g;
    document.getElementById("b-slider").value = b;
    document.getElementById("r-val").textContent = r;
    document.getElementById("g-val").textContent = g;
    document.getElementById("b-val").textContent = b;
    const hex = "#" + [r, g, b].map(x => Number(x).toString(16).padStart(2, "0")).join("").toUpperCase();
    document.documentElement.style.setProperty("--accent", hex);
    const sw = document.getElementById("swatch");
    sw.style.background = hex;
    sw.textContent = hex;
  }
  ["r", "g", "b"].forEach(c => {
    document.getElementById(c + "-slider").addEventListener("input", () => {
      setRGB(
        document.getElementById("r-slider").value,
        document.getElementById("g-slider").value,
        document.getElementById("b-slider").value
      );
    });
  });

  document.getElementById("rgb-open-btn").onclick = () => document.getElementById("rgb-modal").classList.remove("hidden");
  document.getElementById("rgb-close-btn").onclick = () => document.getElementById("rgb-modal").classList.add("hidden");
  document.getElementById("menu-btn").onclick = () => sidebar.classList.toggle("open");

  function appendLine(cls, header, body, ts) {
    const el = document.createElement("div");
    el.className = "msg " + cls;
    if (ts) {
      const t = document.createElement("span");
      t.className = "ts";
      t.textContent = "[" + ts + "]";
      el.appendChild(t);
    }
    if (header) {
      const s = document.createElement("span");
      s.className = "sender";
      s.textContent = header + " ";
      el.appendChild(s);
    }
    el.appendChild(document.createTextNode(body));
    messagesDiv.appendChild(el);
    messagesDiv.scrollTop = messagesDiv.scrollHeight;
  }

  function setAuthMode(mode) {
    authMode = mode;
    tabRegister.classList.toggle("active", mode === "REGISTER");
    tabLogin.classList.toggle("active", mode === "LOGIN");
    connectBtn.textContent = mode === "REGISTER" ? "Create Account & Connect" : "Log In & Connect";
    loginError.textContent = "";
  }
  tabRegister.onclick = () => setAuthMode("REGISTER");
  tabLogin.onclick = () => setAuthMode("LOGIN");

  function connect() {
    const name = usernameInput.value.trim();
    const pwd = passwordInput.value;
    if (!name) {
      loginError.textContent = "Please enter a username.";
      return;
    }
    if (!pwd || pwd.length < 4) {
      loginError.textContent = "Password must be at least 4 characters.";
      return;
    }
    loginError.textContent = "";
    connectBtn.disabled = true;
    connectBtn.textContent = "Connecting...";

    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    ws = new WebSocket(`${proto}//${location.host}/ws`);

    ws.onopen = () => {
      ws.send(JSON.stringify({ type: authMode, username: name, password: pwd }));
    };

    ws.onmessage = (ev) => {
      let msg;
      try { msg = JSON.parse(ev.data); } catch { return; }

      if (msg.type === "REGISTER_ACK") {
        myUsername = msg.username;
        currentRoom = msg.room || "#general";
        document.getElementById("whoami").textContent = myUsername;
        tcpBadge.textContent = `TCP: ESTABLISHED (${msg.client_addr || "5000"})`;
        tcpBadge.classList.remove("off");
        loginScreen.classList.add("hidden");
        chatScreen.classList.remove("hidden");
        msgInput.focus();
        pingTimer = setInterval(() => {
          if (ws && ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ type: "PING" }));
        }, 25000);
      } else if (msg.type === "REGISTER_FAIL") {
        loginError.textContent = msg.reason || "Authentication failed.";
        connectBtn.disabled = false;
        connectBtn.textContent = authMode === "REGISTER" ? "Create Account & Connect" : "Log In & Connect";
        ws.close();
      } else if (msg.type === "BROADCAST") {
        const cls = msg.sender === myUsername ? "self" : "";
        appendLine(cls, msg.sender + ":", msg.content, msg.timestamp);
      } else if (msg.type === "DIRECT") {
        const label = msg.is_echo ? `[DM to ${msg.target}]:` : `[DM from ${msg.sender}]:`;
        appendLine("dm", label, msg.content, msg.timestamp);
      } else if (msg.type === "SYSTEM") {
        appendLine("sys", "", msg.content);
      } else if (msg.type === "ERROR") {
        appendLine("sys", "ERROR:", msg.message);
      } else if (msg.type === "HISTORY") {
        appendLine("sys", "", `--- Recent history in ${msg.room} ---`);
        (msg.messages || []).forEach(m => {
          const cls = m.sender === myUsername ? "self" : "";
          appendLine(cls, m.sender + ":", m.content, m.timestamp);
        });
      } else if (msg.type === "USER_LIST") {
        const ul = document.getElementById("peer-list");
        ul.innerHTML = "";
        (msg.users || []).forEach(u => {
          const li = document.createElement("li");
          li.className = "nav-item peer-item";
          const label = document.createElement("span");
          label.textContent = u.username === myUsername ? `${u.username} (You)` : u.username;
          const port = document.createElement("span");
          port.className = "peer-port";
          port.textContent = `:${u.port}`;
          li.appendChild(label);
          li.appendChild(port);
          if (u.username !== myUsername) {
            li.onclick = () => {
              msgInput.value = `/msg ${u.username} `;
              sidebar.classList.remove("open");
              msgInput.focus();
            };
          }
          ul.appendChild(li);
        });
      }
    };

    ws.onclose = () => {
      if (pingTimer) { clearInterval(pingTimer); pingTimer = null; }
      if (!myUsername) {
        connectBtn.disabled = false;
        connectBtn.textContent = authMode === "REGISTER" ? "Create Account & Connect" : "Log In & Connect";
        if (!loginError.textContent) loginError.textContent = "Connection closed.";
      } else {
        tcpBadge.textContent = "TCP: DISCONNECTED";
        tcpBadge.classList.add("off");
        appendLine("sys", "", "Disconnected from PeerWire server.");
      }
    };
  }

  function sendText() {
    const text = msgInput.value.trim();
    if (!text || !ws || ws.readyState !== WebSocket.OPEN) return;
    msgInput.value = "";
    if (text.startsWith("/")) {
      const parts = text.split(" ");
      const cmd = parts[0].toLowerCase();
      if (cmd === "/msg" || cmd === "/dm") {
        if (parts.length < 3) { appendLine("sys", "", "Usage: /msg <username> <message>"); return; }
        ws.send(JSON.stringify({ type: "DIRECT", target: parts[1], content: parts.slice(2).join(" ") }));
      } else if (cmd === "/join") {
        if (parts.length < 2) { appendLine("sys", "", "Usage: /join <#room>"); return; }
        const room = parts[1].startsWith("#") ? parts[1] : "#" + parts[1];
        switchRoom(room);
      } else if (cmd === "/users") {
        ws.send(JSON.stringify({ type: "USER_LIST" }));
      } else if (cmd === "/ping") {
        ws.send(JSON.stringify({ type: "PING" }));
      } else if (cmd === "/quit" || cmd === "/exit") {
        quitChat();
      } else {
        appendLine("sys", "", "Unknown command. Try /msg, /join, /users, /ping, /quit");
      }
      return;
    }
    ws.send(JSON.stringify({ type: "BROADCAST", room: currentRoom, content: text }));
  }

  function switchRoom(room) {
    currentRoom = room;
    document.getElementById("room-title").textContent = room;
    document.querySelectorAll("#room-list .nav-item").forEach(el => {
      el.classList.toggle("active", el.dataset.room === room);
    });
    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify({ type: "ROOM_JOIN", room }));
    }
    sidebar.classList.remove("open");
  }

  function quitChat() {
    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify({ type: "DISCONNECT" }));
      ws.close();
    }
  }

  document.querySelectorAll("#room-list .nav-item").forEach(el => {
    el.onclick = () => switchRoom(el.dataset.room);
  });
  connectBtn.onclick = connect;
  usernameInput.addEventListener("keydown", e => { if (e.key === "Enter") passwordInput.focus(); });
  passwordInput.addEventListener("keydown", e => { if (e.key === "Enter") connect(); });
  document.getElementById("send-btn").onclick = sendText;
  msgInput.addEventListener("keydown", e => { if (e.key === "Enter") sendText(); });
  document.getElementById("disconnect-btn").onclick = quitChat;
</script>
</body>
</html>
"""


def encode_ws_frame(opcode: int, payload: bytes) -> bytes:
    """Encodes an unmasked server-to-client RFC 6455 WebSocket frame."""
    n = len(payload)
    first = 0x80 | (opcode & 0x0F)
    if n < 126:
        header = struct.pack("!BB", first, n)
    elif n <= 0xFFFF:
        header = struct.pack("!BBH", first, 126, n)
    else:
        header = struct.pack("!BBQ", first, 127, n)
    return header + payload


async def read_ws_frame(reader: asyncio.StreamReader) -> Optional[tuple[int, int, bytes]]:
    """Reads one RFC 6455 WebSocket frame. Returns (fin, opcode, payload) or None on EOF."""
    try:
        hdr = await reader.readexactly(2)
    except asyncio.IncompleteReadError:
        return None
    b0, b1 = hdr[0], hdr[1]
    fin = (b0 >> 7) & 1
    opcode = b0 & 0x0F
    masked = (b1 >> 7) & 1
    length = b1 & 0x7F

    try:
        if length == 126:
            (length,) = struct.unpack("!H", await reader.readexactly(2))
        elif length == 127:
            (length,) = struct.unpack("!Q", await reader.readexactly(8))
        if length > MAX_FRAME_BYTES:
            return None
        mask = await reader.readexactly(4) if masked else None
        data = await reader.readexactly(length) if length else b""
    except asyncio.IncompleteReadError:
        return None

    if mask:
        data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
    return fin, opcode, data


class WebToTCPBridge:
    def __init__(self, listen_host: str = "0.0.0.0", listen_port: int = 8080,
                 tcp_host: str = "127.0.0.1", tcp_port: int = 5000):
        self.listen_host = listen_host
        self.listen_port = listen_port
        self.tcp_host = tcp_host
        self.tcp_port = tcp_port
        self.server: Optional[asyncio.AbstractServer] = None

    async def start(self):
        self.server = await asyncio.start_server(
            self._handle_connection, self.listen_host, self.listen_port
        )
        addrs = ", ".join(str(s.getsockname()[:2]) for s in self.server.sockets)
        logger.info(f"PeerWire Web-to-TCP Bridge listening on {addrs} -> TCP {self.tcp_host}:{self.tcp_port}")

    async def _handle_connection(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        try:
            raw_headers = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=10.0)
        except Exception:
            writer.close()
            return

        lines = raw_headers.decode("latin-1", errors="replace").split("\r\n")
        request_line = lines[0] if lines else ""
        headers = {}
        for line in lines[1:]:
            if ":" in line:
                k, v = line.split(":", 1)
                headers[k.strip().lower()] = v.strip()

        if headers.get("upgrade", "").lower() == "websocket" and "sec-websocket-key" in headers:
            await self._handle_websocket(reader, writer, headers["sec-websocket-key"])
            return

        # Serve HTTP response
        path = request_line.split(" ")[1] if len(request_line.split(" ")) >= 2 else "/"
        if path.startswith("/health"):
            body = b'{"status":"ok"}'
            ctype = "application/json"
        else:
            body = HTML_PAGE.encode("utf-8")
            ctype = "text/html; charset=utf-8"

        resp = (
            "HTTP/1.1 200 OK\r\n"
            f"Content-Type: {ctype}\r\n"
            f"Content-Length: {len(body)}\r\n"
            "Connection: close\r\n\r\n"
        ).encode("ascii") + body
        writer.write(resp)
        await writer.drain()
        writer.close()

    async def _handle_websocket(
        self, ws_reader: asyncio.StreamReader, ws_writer: asyncio.StreamWriter, ws_key: str
    ):
        accept = base64.b64encode(hashlib.sha1((ws_key + WS_GUID).encode("ascii")).digest()).decode("ascii")
        handshake = (
            "HTTP/1.1 101 Switching Protocols\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
        ).encode("ascii")
        ws_writer.write(handshake)
        await ws_writer.drain()

        try:
            tcp_reader, tcp_writer = await asyncio.open_connection(self.tcp_host, self.tcp_port)
        except OSError as e:
            logger.warning(f"Bridge could not reach TCP server {self.tcp_host}:{self.tcp_port}: {e}")
            ws_writer.write(encode_ws_frame(0x8, b""))
            ws_writer.close()
            return

        async def ws_to_tcp():
            fragments = bytearray()
            while True:
                frame = await read_ws_frame(ws_reader)
                if frame is None:
                    break
                fin, opcode, data = frame
                if opcode == 0x8:  # Close
                    try:
                        ws_writer.write(encode_ws_frame(0x8, b""))
                        await ws_writer.drain()
                    except OSError:
                        pass
                    break
                if opcode == 0x9:  # Ping -> Pong
                    ws_writer.write(encode_ws_frame(0xA, data))
                    await ws_writer.drain()
                    continue
                if opcode == 0xA:  # Pong
                    continue
                if opcode in (0x1, 0x0):
                    fragments.extend(data)
                    if len(fragments) > MAX_FRAME_BYTES:
                        break
                    if fin:
                        text = bytes(fragments).decode("utf-8", errors="replace")
                        fragments.clear()
                        try:
                            obj = json.loads(text)
                        except json.JSONDecodeError:
                            continue
                        if isinstance(obj, dict):
                            tcp_writer.write(encode_frame(obj))
                            await tcp_writer.drain()

        async def tcp_to_ws():
            decoder = FrameDecoder()
            while True:
                chunk = await tcp_reader.read(4096)
                if not chunk:
                    break
                try:
                    frames = decoder.feed(chunk)
                except FrameTooLarge:
                    break
                for raw in frames:
                    ws_writer.write(encode_ws_frame(0x1, raw))
                if frames:
                    await ws_writer.drain()

        tasks = [
            asyncio.create_task(ws_to_tcp()),
            asyncio.create_task(tcp_to_ws()),
        ]
        try:
            _, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for t in pending:
                t.cancel()
        finally:
            try:
                tcp_writer.write(encode_frame({"type": MSG_DISCONNECT}))
                await tcp_writer.drain()
            except OSError:
                pass
            for w in (tcp_writer, ws_writer):
                try:
                    w.close()
                except OSError:
                    pass


async def run_bridge(listen_host: str = "0.0.0.0", listen_port: int = 8080,
                     tcp_host: str = "127.0.0.1", tcp_port: int = 5000):
    bridge = WebToTCPBridge(listen_host, listen_port, tcp_host, tcp_port)
    await bridge.start()
    async with bridge.server:
        await bridge.server.serve_forever()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    web_port = int(os.environ.get("PORT", "8080"))
    tcp_port = int(os.environ.get("PEERWIRE_PORT", "5000"))
    asyncio.run(run_bridge("0.0.0.0", web_port, "127.0.0.1", tcp_port))
