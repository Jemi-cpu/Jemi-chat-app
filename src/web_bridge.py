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
<title>PeerWire — 1-to-1 Friend Chat</title>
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
  .text-input:disabled { opacity: 0.6; cursor: not-allowed; }
  .btn {
    border: 0; border-radius: 8px; padding: 11px 16px; font-size: 15px; font-weight: 700;
    cursor: pointer; color: #fff; background: var(--accent);
  }
  .btn:disabled { opacity: 0.55; cursor: not-allowed; }
  .btn-secondary { background: var(--border); color: var(--text); font-size: 13px; padding: 8px 11px; }
  .btn-danger { background: #dc2626; color: #fff; font-size: 13px; padding: 8px 11px; }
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
    width: 265px; background: var(--panel); border-right: 1px solid var(--border);
    padding: 12px; display: flex; flex-direction: column; gap: 14px; overflow-y: auto;
  }
  .sidebar-head {
    display: none; justify-content: space-between; align-items: center;
    padding-bottom: 6px; border-bottom: 1px solid var(--border);
  }
  .sec-title { font-size: 11px; font-weight: 800; color: var(--dim); letter-spacing: 0.06em; margin-bottom: 6px; }
  .nav-list { list-style: none; padding: 0; margin: 0; display: flex; flex-direction: column; gap: 5px; }
  .nav-item {
    padding: 9px 10px; border-radius: 7px; font-size: 14px; cursor: pointer;
    background: var(--input); color: var(--text); border: 1px solid transparent;
    display: flex; justify-content: space-between; align-items: center; gap: 6px;
  }
  .nav-item:hover { border-color: var(--border); }
  .nav-item.active { background: var(--accent); color: #fff; font-weight: 700; }
  .nav-item.active .peer-status { color: #e2e8f0; }
  .peer-status { font-family: Consolas, monospace; font-size: 11px; color: var(--dim); }
  .unread-pill {
    background: #ef4444; color: #fff; border-radius: 999px;
    padding: 1px 7px; font-size: 11px; font-weight: 700;
  }
  .search-row { display: flex; gap: 5px; margin-bottom: 6px; }
  .search-row input { padding: 7px 9px; font-size: 13px; }
  .mini-btn {
    border: 0; border-radius: 5px; padding: 5px 9px; font-size: 11px; font-weight: 700;
    cursor: pointer; background: var(--accent); color: #fff;
  }
  .mini-btn.ok { background: #059669; }
  .mini-btn.no { background: #dc2626; }
  .mini-btn.dim { background: var(--border); color: var(--dim); cursor: default; }
  .req-row {
    display: flex; justify-content: space-between; align-items: center; gap: 6px;
    padding: 7px 9px; border-radius: 6px; background: var(--input); font-size: 13px;
  }

  main { flex: 1; display: flex; flex-direction: column; min-width: 0; padding: 12px; gap: 10px; }
  .chat-bar { display: flex; justify-content: space-between; align-items: center; gap: 8px; flex-wrap: wrap; }
  .chat-title { font-size: 17px; font-weight: 800; }
  .status-banner {
    font-size: 12px; color: #94e2d5; background: rgba(148, 226, 213, 0.08);
    border: 1px solid rgba(148, 226, 213, 0.25); border-radius: 7px;
    padding: 6px 10px;
  }
  #messages {
    flex: 1; overflow-y: auto; background: var(--input); border: 1px solid var(--border);
    border-radius: 10px; padding: 12px; display: flex; flex-direction: column; gap: 8px;
  }
  .empty-state {
    margin: auto; text-align: center; color: var(--dim); font-size: 14px; max-width: 300px; line-height: 1.5;
  }
  .msg { font-size: 14px; line-height: 1.45; word-wrap: break-word; }
  .msg .ts { font-size: 11px; color: var(--dim); margin-right: 5px; }
  .msg .sender { font-weight: 700; color: var(--dm); }
  .msg.self .sender { color: var(--accent); }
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
    .sidebar-head { display: flex; }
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
    <p class="subtitle">Private 1-to-1 Friend Chat (WebSocket &rarr; TCP Socket)</p>
    <div class="auth-tabs">
      <button id="tab-register" class="auth-tab active" type="button">Create Account</button>
      <button id="tab-login" class="auth-tab" type="button">Log In</button>
    </div>
    <label for="username-input">Username (3–20 letters, digits, or _)</label>
    <input id="username-input" class="text-input" type="text" maxlength="20" placeholder="e.g. Alice" autocomplete="username" style="margin-bottom:12px;">
    <label for="password-input">Password (minimum 4 characters)</label>
    <input id="password-input" class="text-input" type="password" maxlength="128" placeholder="Enter password" autocomplete="current-password">
    <div id="login-error" class="err-msg"></div>
    <button id="connect-btn" class="btn" type="button" style="width:100%">Create Account &amp; Connect</button>
  </div>
</section>

<section id="chat-screen" class="hidden">
  <header>
    <button id="menu-btn" class="btn btn-secondary" type="button">Friends</button>
    <span class="logo">PeerWire</span>
    <span id="whoami" style="font-size:13px;font-weight:700;"></span>
    <span id="tcp-badge" class="badge">TCP: Connecting...</span>
    <span class="spacer"></span>
    <button id="rgb-open-btn" class="btn btn-secondary" type="button">RGB Theme</button>
    <button id="disconnect-btn" class="btn btn-danger" type="button">Quit</button>
  </header>

  <div class="workspace">
    <aside id="sidebar">
      <div class="sidebar-head">
        <span style="font-size:13px;font-weight:800;color:var(--text);">Friends &amp; Requests</span>
        <button id="sidebar-close-btn" class="btn btn-secondary" type="button" style="padding:4px 10px;">Done</button>
      </div>
      <div>
        <div class="sec-title">FIND FRIENDS BY USERNAME</div>
        <div class="search-row">
          <input id="friend-search-input" class="text-input" type="text" placeholder="Search username..." autocomplete="off">
          <button id="friend-search-btn" class="mini-btn" type="button">Find</button>
        </div>
        <ul id="search-results" class="nav-list"></ul>
      </div>
      <div id="requests-wrap" class="hidden">
        <div class="sec-title">FRIEND REQUESTS</div>
        <ul id="request-list" class="nav-list"></ul>
      </div>
      <div style="flex:1;min-height:0;display:flex;flex-direction:column;">
        <div class="sec-title">FRIENDS (Tap to Chat)</div>
        <ul id="friend-list" class="nav-list" style="overflow-y:auto;"></ul>
      </div>
    </aside>

    <main>
      <div class="chat-bar">
        <span id="chat-title" class="chat-title">Select a friend to chat</span>
        <span id="chat-subtitle" style="font-size:12px;color:var(--dim);">Add friends by username on the left</span>
      </div>
      <div id="status-banner" class="status-banner hidden"></div>
      <div id="messages"></div>
      <div class="composer">
        <input id="msg-input" class="text-input" type="text" placeholder="Select a friend first..." autocomplete="off" disabled>
        <button id="send-btn" class="btn" type="button" disabled>Send</button>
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
      <button class="btn" type="button" style="background:#2563eb" onclick="setRGB(37,99,235)">Blue</button>
      <button class="btn" type="button" style="background:#059669" onclick="setRGB(5,150,105)">Emerald</button>
      <button class="btn" type="button" style="background:#7c3aed" onclick="setRGB(124,58,237)">Violet</button>
    </div>
    <button id="rgb-close-btn" class="btn btn-secondary" type="button" style="width:100%">Done</button>
  </div>
</div>

<script>
  let ws = null;
  let myUsername = "";
  let activeFriend = null;
  let pingTimer = null;
  let authMode = "REGISTER";
  let isManualQuit = false;
  let friendsState = { friends: [], incoming: [], outgoing: [] };
  let conversations = {};
  let loadedHistory = {};
  let unreadCounts = {};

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
  const sendBtn = document.getElementById("send-btn");
  const tcpBadge = document.getElementById("tcp-badge");
  const sidebar = document.getElementById("sidebar");
  const rgbModal = document.getElementById("rgb-modal");
  const statusBanner = document.getElementById("status-banner");
  const chatTitle = document.getElementById("chat-title");
  const chatSubtitle = document.getElementById("chat-subtitle");
  const friendSearchInput = document.getElementById("friend-search-input");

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
    try { localStorage.setItem("peerwire_rgb", JSON.stringify([Number(r), Number(g), Number(b)])); } catch {}
  }

  try {
    const savedRgb = JSON.parse(localStorage.getItem("peerwire_rgb") || "null");
    if (Array.isArray(savedRgb) && savedRgb.length === 3) setRGB(savedRgb[0], savedRgb[1], savedRgb[2]);
  } catch {}

  ["r", "g", "b"].forEach(c => {
    document.getElementById(c + "-slider").addEventListener("input", () => {
      setRGB(
        document.getElementById("r-slider").value,
        document.getElementById("g-slider").value,
        document.getElementById("b-slider").value
      );
    });
  });

  document.getElementById("rgb-open-btn").onclick = () => rgbModal.classList.remove("hidden");
  document.getElementById("rgb-close-btn").onclick = () => rgbModal.classList.add("hidden");
  rgbModal.addEventListener("click", (e) => {
    if (e.target === rgbModal) rgbModal.classList.add("hidden");
  });
  document.getElementById("menu-btn").onclick = () => sidebar.classList.toggle("open");
  document.getElementById("sidebar-close-btn").onclick = () => sidebar.classList.remove("open");

  function showNotice(text) {
    if (!text) return;
    statusBanner.textContent = text;
    statusBanner.classList.remove("hidden");
  }

  function updateConnectLabel() {
    connectBtn.disabled = false;
    connectBtn.textContent = authMode === "REGISTER" ? "Create Account & Connect" : "Log In & Connect";
  }

  function setAuthMode(mode) {
    authMode = mode;
    tabRegister.classList.toggle("active", mode === "REGISTER");
    tabLogin.classList.toggle("active", mode === "LOGIN");
    updateConnectLabel();
    loginError.textContent = "";
  }
  tabRegister.onclick = () => setAuthMode("REGISTER");
  tabLogin.onclick = () => setAuthMode("LOGIN");

  function updateMobileMenuLabel() {
    const incomingCount = (friendsState.incoming || []).length;
    const totalUnread = Object.values(unreadCounts).reduce((a, b) => a + b, 0);
    const total = incomingCount + totalUnread;
    document.getElementById("menu-btn").textContent = total ? `Friends (${total})` : "Friends";
  }

  function updateComposerState() {
    const ready = Boolean(activeFriend && ws && ws.readyState === WebSocket.OPEN);
    msgInput.disabled = !ready;
    sendBtn.disabled = !ready;
    msgInput.placeholder = activeFriend ? `Message ${activeFriend}...` : "Select a friend first...";
  }

  function renderActiveConversation() {
    messagesDiv.innerHTML = "";
    if (!activeFriend) {
      const empty = document.createElement("div");
      empty.className = "empty-state";
      empty.textContent = "Search a friend by username on the left, accept a friend request, then tap their name to chat 1-to-1.";
      messagesDiv.appendChild(empty);
      chatTitle.textContent = "Select a friend to chat";
      chatSubtitle.textContent = "Private 1-to-1 friend messaging";
      updateComposerState();
      return;
    }

    const friendObj = (friendsState.friends || []).find(f => f.username.toLowerCase() === activeFriend.toLowerCase());
    const statusText = friendObj && friendObj.online ? "online now" : "offline";
    chatTitle.textContent = activeFriend;
    chatSubtitle.textContent = `1-to-1 private chat • ${statusText}`;

    const msgs = conversations[activeFriend] || [];
    if (!msgs.length) {
      const empty = document.createElement("div");
      empty.className = "empty-state";
      empty.textContent = `No messages with ${activeFriend} yet. Say hi!`;
      messagesDiv.appendChild(empty);
    } else {
      msgs.forEach(m => {
        const el = document.createElement("div");
        const isSelf = m.sender && m.sender.toLowerCase() === myUsername.toLowerCase();
        el.className = "msg" + (isSelf ? " self" : "");
        if (m.timestamp) {
          const t = document.createElement("span");
          t.className = "ts";
          t.textContent = "[" + m.timestamp + "]";
          el.appendChild(t);
        }
        const s = document.createElement("span");
        s.className = "sender";
        s.textContent = (isSelf ? "You" : m.sender) + ": ";
        el.appendChild(s);
        el.appendChild(document.createTextNode(m.content || ""));
        messagesDiv.appendChild(el);
      });
    }
    messagesDiv.scrollTop = messagesDiv.scrollHeight;
    updateComposerState();
  }

  function selectFriend(username) {
    activeFriend = username;
    unreadCounts[username] = 0;
    sidebar.classList.remove("open");
    renderFriendsAndRequests(friendsState);
    renderActiveConversation();
    if (ws && ws.readyState === WebSocket.OPEN && !loadedHistory[username]) {
      ws.send(JSON.stringify({ type: "DM_HISTORY", peer: username }));
    }
    if (!msgInput.disabled) msgInput.focus();
  }

  function resetToLogin(message) {
    if (pingTimer) { clearInterval(pingTimer); pingTimer = null; }
    ws = null;
    myUsername = "";
    activeFriend = null;
    friendsState = { friends: [], incoming: [], outgoing: [] };
    conversations = {};
    loadedHistory = {};
    unreadCounts = {};
    passwordInput.value = "";
    msgInput.value = "";
    friendSearchInput.value = "";
    document.getElementById("whoami").textContent = "";
    document.getElementById("search-results").innerHTML = "";
    document.getElementById("request-list").innerHTML = "";
    document.getElementById("friend-list").innerHTML = "";
    document.getElementById("requests-wrap").classList.add("hidden");
    statusBanner.classList.add("hidden");
    statusBanner.textContent = "";
    rgbModal.classList.add("hidden");
    sidebar.classList.remove("open");
    chatScreen.classList.add("hidden");
    loginScreen.classList.remove("hidden");
    loginError.textContent = message || "";
    updateConnectLabel();
    renderActiveConversation();
    usernameInput.focus();
  }

  function connect() {
    if (ws && (ws.readyState === WebSocket.CONNECTING || ws.readyState === WebSocket.OPEN)) return;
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
    isManualQuit = false;
    loginError.textContent = "";
    connectBtn.disabled = true;
    connectBtn.textContent = "Connecting...";

    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    ws = new WebSocket(`${proto}//${location.host}/ws`);

    ws.onopen = () => {
      ws.send(JSON.stringify({ type: authMode, username: name, password: pwd }));
    };

    ws.onerror = () => {
      if (!myUsername) {
        updateConnectLabel();
        loginError.textContent = "Could not connect to PeerWire server.";
      } else {
        showNotice("Connection error encountered.");
      }
    };

    ws.onmessage = (ev) => {
      let msg;
      try { msg = JSON.parse(ev.data); } catch { return; }

      if (msg.type === "REGISTER_ACK") {
        myUsername = msg.username;
        document.getElementById("whoami").textContent = myUsername;
        tcpBadge.textContent = `TCP: ESTABLISHED (${msg.client_addr || "5000"})`;
        tcpBadge.classList.remove("off");
        loginScreen.classList.add("hidden");
        chatScreen.classList.remove("hidden");
        renderActiveConversation();
        pingTimer = setInterval(() => {
          if (ws && ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ type: "PING" }));
        }, 25000);
      } else if (msg.type === "REGISTER_FAIL") {
        loginError.textContent = msg.reason || "Authentication failed.";
        updateConnectLabel();
        if (ws) ws.close();
      } else if (msg.type === "DIRECT") {
        const peer = msg.is_echo ? msg.target : msg.sender;
        if (!peer) return;
        if (!conversations[peer]) conversations[peer] = [];
        conversations[peer].push({
          sender: msg.sender,
          content: msg.content,
          timestamp: msg.timestamp || ""
        });
        if (activeFriend && activeFriend.toLowerCase() === peer.toLowerCase()) {
          activeFriend = peer;
          unreadCounts[peer] = 0;
          renderActiveConversation();
        } else {
          unreadCounts[peer] = (unreadCounts[peer] || 0) + 1;
          renderFriendsAndRequests(friendsState);
          showNotice(`New message from ${peer}`);
        }
      } else if (msg.type === "DM_HISTORY") {
        const peer = msg.peer;
        if (peer) {
          conversations[peer] = msg.messages || [];
          loadedHistory[peer] = true;
          if (activeFriend && activeFriend.toLowerCase() === peer.toLowerCase()) {
            renderActiveConversation();
          }
        }
      } else if (msg.type === "SYSTEM") {
        showNotice(msg.content);
      } else if (msg.type === "ERROR") {
        showNotice("Error: " + (msg.message || "Request failed"));
      } else if (msg.type === "USER_SEARCH_RESULT") {
        renderSearchResults(msg.results || []);
      } else if (msg.type === "FRIEND_LIST") {
        renderFriendsAndRequests(msg);
      }
    };

    ws.onclose = () => {
      if (pingTimer) { clearInterval(pingTimer); pingTimer = null; }
      if (isManualQuit) {
        isManualQuit = false;
        return;
      }
      if (!myUsername) {
        updateConnectLabel();
        if (!loginError.textContent) loginError.textContent = "Connection closed.";
      } else {
        tcpBadge.textContent = "TCP: DISCONNECTED";
        tcpBadge.classList.add("off");
        updateComposerState();
        showNotice("Disconnected from PeerWire server. Click Quit to sign back in.");
      }
    };
  }

  function sendText() {
    const text = msgInput.value.trim();
    if (!text || !ws || ws.readyState !== WebSocket.OPEN) return;
    if (text.startsWith("/")) {
      msgInput.value = "";
      const parts = text.split(" ");
      const cmd = parts[0].toLowerCase();
      if (cmd === "/msg" || cmd === "/dm") {
        if (parts.length < 3) { showNotice("Usage: /msg <friend> <message>"); return; }
        ws.send(JSON.stringify({ type: "DIRECT", target: parts[1], content: parts.slice(2).join(" ") }));
      } else if (cmd === "/find") {
        ws.send(JSON.stringify({ type: "USER_SEARCH", query: parts.slice(1).join(" ") }));
      } else if (cmd === "/add") {
        if (parts.length < 2) { showNotice("Usage: /add <username>"); return; }
        ws.send(JSON.stringify({ type: "FRIEND_REQUEST", target: parts[1] }));
      } else if (cmd === "/accept" || cmd === "/decline") {
        if (parts.length < 2) { showNotice(`Usage: ${cmd} <username>`); return; }
        ws.send(JSON.stringify({ type: "FRIEND_RESPOND", requester: parts[1], accept: cmd === "/accept" }));
      } else if (cmd === "/ping") {
        ws.send(JSON.stringify({ type: "PING" }));
      } else if (cmd === "/quit" || cmd === "/exit") {
        quitChat();
      } else {
        showNotice("Commands: /find, /add, /accept, /decline, /msg, /quit");
      }
      return;
    }
    if (!activeFriend) {
      showNotice("Select a friend from the sidebar first to send a message.");
      return;
    }
    msgInput.value = "";
    ws.send(JSON.stringify({ type: "DIRECT", target: activeFriend, content: text }));
  }

  function quitChat() {
    isManualQuit = true;
    const sock = ws;
    resetToLogin("");
    if (sock) {
      try {
        if (sock.readyState === WebSocket.OPEN) sock.send(JSON.stringify({ type: "DISCONNECT" }));
        sock.close();
      } catch {}
    }
  }

  function searchFriends() {
    if (!ws || ws.readyState !== WebSocket.OPEN) return;
    ws.send(JSON.stringify({ type: "USER_SEARCH", query: friendSearchInput.value.trim() }));
  }
  document.getElementById("friend-search-btn").onclick = searchFriends;
  friendSearchInput.addEventListener("keydown", e => { if (e.key === "Enter") searchFriends(); });

  function renderSearchResults(results) {
    const ul = document.getElementById("search-results");
    ul.innerHTML = "";
    if (!results.length) {
      const li = document.createElement("li");
      li.className = "req-row";
      li.style.color = "var(--dim)";
      li.textContent = "No matching users found.";
      ul.appendChild(li);
      return;
    }
    results.forEach(r => {
      const li = document.createElement("li");
      li.className = "req-row";
      const name = document.createElement("span");
      name.textContent = r.username + (r.online ? " •" : "");
      if (r.online) name.style.color = "var(--green)";
      const btn = document.createElement("button");
      btn.type = "button";
      if (r.status === "none") {
        btn.className = "mini-btn";
        btn.textContent = "Add";
        btn.onclick = () => {
          if (!ws || ws.readyState !== WebSocket.OPEN) return;
          ws.send(JSON.stringify({ type: "FRIEND_REQUEST", target: r.username }));
          btn.className = "mini-btn dim";
          btn.textContent = "Sent";
          btn.disabled = true;
        };
      } else if (r.status === "pending_outgoing") {
        btn.className = "mini-btn dim";
        btn.textContent = "Pending";
        btn.disabled = true;
      } else if (r.status === "pending_incoming") {
        btn.className = "mini-btn ok";
        btn.textContent = "Accept";
        btn.onclick = () => {
          if (ws && ws.readyState === WebSocket.OPEN) {
            ws.send(JSON.stringify({ type: "FRIEND_RESPOND", requester: r.username, accept: true }));
          }
        };
      } else {
        btn.className = "mini-btn ok";
        btn.textContent = "Chat";
        btn.onclick = () => selectFriend(r.username);
      }
      li.appendChild(name);
      li.appendChild(btn);
      ul.appendChild(li);
    });
  }

  function renderFriendsAndRequests(data) {
    friendsState = {
      friends: data.friends || [],
      incoming: data.incoming || [],
      outgoing: data.outgoing || []
    };

    const incoming = friendsState.incoming;
    const reqWrap = document.getElementById("requests-wrap");
    const reqList = document.getElementById("request-list");
    reqList.innerHTML = "";
    reqWrap.classList.toggle("hidden", incoming.length === 0);
    incoming.forEach(u => {
      const li = document.createElement("li");
      li.className = "req-row";
      const span = document.createElement("span");
      span.textContent = u;
      const actions = document.createElement("span");
      actions.style.display = "flex";
      actions.style.gap = "4px";
      const yes = document.createElement("button");
      yes.type = "button"; yes.className = "mini-btn ok"; yes.textContent = "Accept";
      yes.onclick = () => ws.send(JSON.stringify({ type: "FRIEND_RESPOND", requester: u, accept: true }));
      const no = document.createElement("button");
      no.type = "button"; no.className = "mini-btn no"; no.textContent = "Decline";
      no.onclick = () => ws.send(JSON.stringify({ type: "FRIEND_RESPOND", requester: u, accept: false }));
      actions.appendChild(yes);
      actions.appendChild(no);
      li.appendChild(span);
      li.appendChild(actions);
      reqList.appendChild(li);
    });

    const fList = document.getElementById("friend-list");
    fList.innerHTML = "";
    const friends = friendsState.friends;
    if (!friends.length) {
      const li = document.createElement("li");
      li.className = "req-row";
      li.style.color = "var(--dim)";
      li.textContent = "No friends yet — search above!";
      fList.appendChild(li);
    } else {
      friends.forEach(f => {
        const li = document.createElement("li");
        const isActive = activeFriend && activeFriend.toLowerCase() === f.username.toLowerCase();
        li.className = "nav-item" + (isActive ? " active" : "");
        li.style.color = isActive ? "#fff" : (f.online ? "var(--green)" : "var(--dim)");
        const n = document.createElement("span");
        n.textContent = f.username;
        const right = document.createElement("span");
        right.style.display = "flex";
        right.style.alignItems = "center";
        right.style.gap = "6px";
        const count = unreadCounts[f.username] || 0;
        if (count > 0 && !isActive) {
          const badge = document.createElement("span");
          badge.className = "unread-pill";
          badge.textContent = String(count);
          right.appendChild(badge);
        }
        const st = document.createElement("span");
        st.className = "peer-status";
        st.textContent = f.online ? "online" : "offline";
        right.appendChild(st);
        li.appendChild(n);
        li.appendChild(right);
        li.onclick = () => selectFriend(f.username);
        fList.appendChild(li);
      });
    }

    if (activeFriend) {
      const friendObj = friends.find(f => f.username.toLowerCase() === activeFriend.toLowerCase());
      chatSubtitle.textContent = `1-to-1 private chat • ${friendObj && friendObj.online ? "online now" : "offline"}`;
    }
    updateMobileMenuLabel();
    if (friendSearchInput.value.trim()) searchFriends();
  }

  connectBtn.onclick = connect;
  usernameInput.addEventListener("keydown", e => { if (e.key === "Enter") passwordInput.focus(); });
  passwordInput.addEventListener("keydown", e => { if (e.key === "Enter") connect(); });
  sendBtn.onclick = sendText;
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
