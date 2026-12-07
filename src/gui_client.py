"""
CSC 423 - PeerWire Graphical User Interface (GUI) Client
========================================================
Interactive desktop client built using Python's standard Tkinter.
No external dependencies required (runs out of the box on Windows/macOS/Linux).

UI/UX Features:
- Platform Name: PeerWire
- Default Accent: Safe Crisp Blue (#2563EB)
- Interactive RGB Pullable Sliders: Red, Green, Blue sliders (0-255) with live preview
- Left Navigation: Find Friends, Friend Requests & Accepted Friends (1-to-1 private chat)
- Transport-Layer Monitor: Live display of Server IP, Server Port, and Local Ephemeral Port
- Threaded TCP Socket: Background thread reads from socket, thread-safe UI updates
"""

import sys
import os
import socket
import threading
import tkinter as tk
from tkinter import ttk, messagebox, scrolledtext
from datetime import datetime
from typing import Dict, List, Optional, Set

# Ensure src/ is in python path
sys.path.insert(0, os.path.dirname(__file__))

from protocol import (
    recv_message,
    send_message,
    MSG_REGISTER,
    MSG_LOGIN,
    MSG_REGISTER_ACK,
    MSG_REGISTER_FAIL,
    MSG_DIRECT,
    MSG_SYSTEM,
    MSG_DISCONNECT,
    MSG_ERROR,
    MSG_USER_SEARCH,
    MSG_USER_SEARCH_RESULT,
    MSG_FRIEND_REQUEST,
    MSG_FRIEND_RESPOND,
    MSG_FRIEND_LIST,
    MSG_DM_HISTORY,
)


class PeerWireGUI:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("PeerWire — Private 1-to-1 Friend Chat")
        self.root.geometry("980x680")
        self.root.minsize(800, 550)

        # Network State
        self.sock: Optional[socket.socket] = None
        self.username = ""
        self.active_friend: Optional[str] = None
        self.conversations: Dict[str, List[dict]] = {}
        self.loaded_history: Set[str] = set()
        self.friends_online: Dict[str, bool] = {}
        self.connected = False
        self.manual_quit = False
        self.local_port = None
        self.server_host = "127.0.0.1"
        self.server_port = 5000

        # UI Color Theme (Default: Safe Blue)
        self.accent_color = "#2563EB"
        self.r_val = 37
        self.g_val = 99
        self.b_val = 235

        self.bg_dark = "#1E1E2E"
        self.panel_bg = "#181825"
        self.card_bg = "#26263A"
        self.text_light = "#E0E2EC"
        self.text_dim = "#9399B2"

        self._apply_base_theme()
        self._build_login_screen()

    def _apply_base_theme(self):
        self.root.configure(bg=self.bg_dark)
        style = ttk.Style()
        style.theme_use("clam")
        style.configure(".", background=self.bg_dark, foreground=self.text_light)

    # --------------------------------------------------------------------------
    # SCREEN 1: LOGIN / CONNECTION SCREEN
    # --------------------------------------------------------------------------
    def _build_login_screen(self):
        """Displays connection configuration (Server, Port, Nickname)."""
        self.login_frame = tk.Frame(self.root, bg=self.bg_dark)
        self.login_frame.place(relx=0.5, rely=0.5, anchor="center")

        title = tk.Label(
            self.login_frame,
            text="PeerWire",
            font=("Segoe UI", 28, "bold"),
            fg=self.accent_color,
            bg=self.bg_dark,
        )
        title.pack(pady=(0, 4))

        subtitle = tk.Label(
            self.login_frame,
            text="Multi-User TCP Socket Chat Platform",
            font=("Segoe UI", 11),
            fg=self.text_dim,
            bg=self.bg_dark,
        )
        subtitle.pack(pady=(0, 24))

        card = tk.Frame(self.login_frame, bg=self.card_bg, padx=30, pady=24)
        card.pack()

        # Host
        tk.Label(card, text="Server Host / IP:", font=("Segoe UI", 9, "bold"), fg=self.text_light, bg=self.card_bg).pack(anchor="w")
        self.entry_host = tk.Entry(card, font=("Segoe UI", 11), width=28, bg="#11111B", fg="white", insertbackground="white")
        self.entry_host.insert(0, "127.0.0.1")
        self.entry_host.pack(pady=(2, 12))

        # Port
        tk.Label(card, text="TCP Port:", font=("Segoe UI", 9, "bold"), fg=self.text_light, bg=self.card_bg).pack(anchor="w")
        self.entry_port = tk.Entry(card, font=("Segoe UI", 11), width=28, bg="#11111B", fg="white", insertbackground="white")
        self.entry_port.insert(0, "5000")
        self.entry_port.pack(pady=(2, 12))

        # Auth Mode (Create Account / Log In)
        self.auth_mode = tk.StringVar(value=MSG_REGISTER)
        mode_row = tk.Frame(card, bg=self.card_bg)
        mode_row.pack(fill="x", pady=(0, 12))
        tk.Radiobutton(
            mode_row, text="Create Account", variable=self.auth_mode, value=MSG_REGISTER,
            font=("Segoe UI", 9, "bold"), fg=self.text_light, bg=self.card_bg,
            selectcolor="#11111B", activebackground=self.card_bg, activeforeground="white",
        ).pack(side="left", padx=(0, 14))
        tk.Radiobutton(
            mode_row, text="Log In", variable=self.auth_mode, value=MSG_LOGIN,
            font=("Segoe UI", 9, "bold"), fg=self.text_light, bg=self.card_bg,
            selectcolor="#11111B", activebackground=self.card_bg, activeforeground="white",
        ).pack(side="left")

        # Username
        tk.Label(card, text="Username / Nickname:", font=("Segoe UI", 9, "bold"), fg=self.text_light, bg=self.card_bg).pack(anchor="w")
        self.entry_user = tk.Entry(card, font=("Segoe UI", 11), width=28, bg="#11111B", fg="white", insertbackground="white")
        self.entry_user.insert(0, "User" + str(int(datetime.now().timestamp()) % 1000))
        self.entry_user.pack(pady=(2, 12))
        self.entry_user.focus()

        # Password
        tk.Label(card, text="Password (min 4 chars):", font=("Segoe UI", 9, "bold"), fg=self.text_light, bg=self.card_bg).pack(anchor="w")
        self.entry_password = tk.Entry(card, font=("Segoe UI", 11), width=28, bg="#11111B", fg="white", insertbackground="white", show="*")
        self.entry_password.pack(pady=(2, 20))

        # Connect Button
        self.btn_connect = tk.Button(
            card,
            text="Connect to PeerWire",
            font=("Segoe UI", 11, "bold"),
            bg=self.accent_color,
            fg="white",
            activebackground="#1D4ED8",
            activeforeground="white",
            relief="flat",
            padx=16,
            pady=8,
            cursor="hand2",
            command=self._handle_connect,
        )
        self.btn_connect.pack(fill="x")
        self.root.bind("<Return>", lambda e: self._handle_connect())

    def _handle_connect(self):
        host = self.entry_host.get().strip()
        port_str = self.entry_port.get().strip()
        username = self.entry_user.get().strip()
        password = self.entry_password.get()

        if not host or not port_str or not username or not password:
            messagebox.showerror("Error", "Please fill in all connection and login fields.")
            return
        if len(password) < 4:
            messagebox.showerror("Error", "Password must be at least 4 characters.")
            return

        try:
            port = int(port_str)
        except ValueError:
            messagebox.showerror("Error", "Port must be an integer (e.g., 5000).")
            return

        self.btn_connect.config(text="Connecting (SYN-ACK)...", state="disabled")
        self.root.update()

        try:
            # 1. Create IPv4 TCP socket
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            # 2. Perform 3-way handshake with server
            sock.connect((host, port))
            self.sock = sock
            self.local_port = sock.getsockname()[1]
            self.server_host = host
            self.server_port = port

            # 3. Send REGISTER / LOGIN handshake message
            send_message(sock, {"type": self.auth_mode.get(), "username": username, "password": password})
            resp = recv_message(sock)

            if not resp or resp.get("type") != MSG_REGISTER_ACK:
                reason = resp.get("reason", "Registration failed.") if resp else "Connection closed by server."
                sock.close()
                self.sock = None
                self.btn_connect.config(text="Connect to PeerWire", state="normal")
                messagebox.showerror("Registration Rejected", reason)
                return

            self.username = username
            self.connected = True
            self.manual_quit = False
            self.active_friend = None
            self.conversations = {}
            self.loaded_history = set()
            self.friends_online = {}

            # Destroy login frame and transition to main chat UI
            self.login_frame.destroy()
            self._build_main_chat_screen()

            # Start background socket receiver thread
            recv_thread = threading.Thread(target=self._socket_receiver_loop, daemon=True)
            recv_thread.start()

        except Exception as e:
            if self.sock:
                self.sock.close()
                self.sock = None
            self.btn_connect.config(text="Connect to PeerWire", state="normal")
            messagebox.showerror("Connection Failed", f"Could not establish TCP connection:\n{e}")

    # --------------------------------------------------------------------------
    # SCREEN 2: MAIN CHAT INTERFACE
    # --------------------------------------------------------------------------
    def _build_main_chat_screen(self):
        self.root.unbind("<Return>")
        self.main_container = tk.Frame(self.root, bg=self.bg_dark)
        self.main_container.pack(fill="both", expand=True)

        # 1. TOP HEADER (Transport Layer Status & Customization Trigger)
        self._build_top_header()

        # 2. BODY SPLIT (Sidebar + Chat Area)
        self.body_frame = tk.Frame(self.main_container, bg=self.bg_dark)
        self.body_frame.pack(fill="both", expand=True)

        self._build_sidebar()
        self._build_chat_panel()

        # RGB Customization Drawer (Hidden by default, toggled via button)
        self._build_rgb_slider_panel()

    def _build_top_header(self):
        header = tk.Frame(self.main_container, bg=self.panel_bg, height=52, padx=16, pady=8)
        header.pack(fill="x")

        # Left: App Logo & Current User
        logo = tk.Label(header, text="PeerWire", font=("Segoe UI", 14, "bold"), fg=self.accent_color, bg=self.panel_bg)
        logo.pack(side="left")

        user_tag = tk.Label(
            header,
            text=f"Logged in as: {self.username}",
            font=("Segoe UI", 10, "bold"),
            fg=self.text_light,
            bg=self.panel_bg,
            padx=12,
        )
        user_tag.pack(side="left")

        # Right: Quit, Transport layer status badge & RGB Theme button
        btn_quit = tk.Button(
            header,
            text="Quit",
            font=("Segoe UI", 9, "bold"),
            bg="#DC2626",
            fg="white",
            relief="flat",
            padx=10,
            pady=2,
            cursor="hand2",
            command=self._quit_to_login,
        )
        btn_quit.pack(side="right", padx=(8, 0))

        self.status_badge = tk.Label(
            header,
            text=f"TCP: ESTABLISHED | Server {self.server_host}:{self.server_port} | Local Port: {self.local_port}",
            font=("Consolas", 9),
            fg="#A6E3A1",
            bg="#1E1E2E",
            padx=10,
            pady=4,
        )
        self.status_badge.pack(side="right", padx=(8, 0))

        # RGB Color Customizer Button
        self.btn_toggle_rgb = tk.Button(
            header,
            text="Customize RGB Theme",
            font=("Segoe UI", 9, "bold"),
            bg="#313244",
            fg=self.text_light,
            relief="flat",
            padx=10,
            pady=2,
            cursor="hand2",
            command=self._toggle_rgb_panel,
        )
        self.btn_toggle_rgb.pack(side="right")

    def _build_sidebar(self):
        sidebar = tk.Frame(self.body_frame, bg=self.panel_bg, width=250, padx=12, pady=12)
        sidebar.pack(side="left", fill="y")
        sidebar.pack_propagate(False)

        # Find Friends Section
        tk.Label(sidebar, text="FIND FRIENDS BY USERNAME", font=("Segoe UI", 9, "bold"), fg=self.text_dim, bg=self.panel_bg).pack(anchor="w", pady=(0, 4))
        search_row = tk.Frame(sidebar, bg=self.panel_bg)
        search_row.pack(fill="x", pady=(0, 4))
        self.entry_friend_search = tk.Entry(search_row, font=("Segoe UI", 9), bg="#11111B", fg="white", insertbackground="white", relief="flat")
        self.entry_friend_search.pack(side="left", fill="x", expand=True, padx=(0, 4), ipady=3)
        self.entry_friend_search.bind("<Return>", lambda e: self._search_friends())
        tk.Button(search_row, text="Find", font=("Segoe UI", 8, "bold"), bg=self.accent_color, fg="white", relief="flat", padx=6, command=self._search_friends).pack(side="left", padx=(0, 2))
        tk.Button(search_row, text="Add", font=("Segoe UI", 8, "bold"), bg="#059669", fg="white", relief="flat", padx=6, command=self._add_selected_or_typed_friend).pack(side="left")

        self.search_listbox = tk.Listbox(
            sidebar, font=("Segoe UI", 9), bg="#11111B", fg=self.text_light,
            selectbackground="#45475A", selectforeground="white", relief="flat", height=4,
        )
        self.search_listbox.pack(fill="x", pady=(0, 10))

        # Friend Requests Section
        tk.Label(sidebar, text="FRIEND REQUESTS", font=("Segoe UI", 9, "bold"), fg=self.text_dim, bg=self.panel_bg).pack(anchor="w", pady=(0, 4))
        self.requests_listbox = tk.Listbox(
            sidebar, font=("Segoe UI", 9), bg="#11111B", fg="#FAB387",
            selectbackground="#45475A", selectforeground="white", relief="flat", height=4,
        )
        self.requests_listbox.pack(fill="x", pady=(0, 4))
        req_btns = tk.Frame(sidebar, bg=self.panel_bg)
        req_btns.pack(fill="x", pady=(0, 12))
        tk.Button(req_btns, text="Accept", font=("Segoe UI", 8, "bold"), bg="#059669", fg="white", relief="flat", command=lambda: self._respond_friend(True)).pack(side="left", expand=True, fill="x", padx=(0, 2))
        tk.Button(req_btns, text="Decline", font=("Segoe UI", 8, "bold"), bg="#DC2626", fg="white", relief="flat", command=lambda: self._respond_friend(False)).pack(side="left", expand=True, fill="x", padx=(2, 0))

        # Friends List Section
        tk.Label(sidebar, text="FRIENDS (Click to Chat)", font=("Segoe UI", 9, "bold"), fg=self.text_dim, bg=self.panel_bg).pack(anchor="w", pady=(0, 4))
        self.friends_listbox = tk.Listbox(
            sidebar, font=("Segoe UI", 10), bg="#11111B", fg="#A6E3A1",
            selectbackground=self.accent_color, selectforeground="white", relief="flat",
        )
        self.friends_listbox.pack(fill="both", expand=True, pady=(0, 10))
        self.friends_listbox.bind("<<ListboxSelect>>", self._on_friend_select)

        # Help hint
        hint = tk.Label(
            sidebar,
            text="Private 1-to-1 chat only. Select a friend above to message.",
            font=("Segoe UI", 8),
            fg=self.text_dim,
            bg=self.panel_bg,
            wraplength=220,
            justify="left",
        )
        hint.pack(side="bottom", anchor="w")

    def _build_chat_panel(self):
        chat_container = tk.Frame(self.body_frame, bg=self.bg_dark, padx=14, pady=12)
        chat_container.pack(side="right", fill="both", expand=True)

        # Active Chat Title Header
        self.room_title_label = tk.Label(
            chat_container,
            text="Select a friend to chat",
            font=("Segoe UI", 14, "bold"),
            fg=self.text_light,
            bg=self.bg_dark,
        )
        self.room_title_label.pack(anchor="w", pady=(0, 8))

        # Scrolled Message Area
        self.chat_display = scrolledtext.ScrolledText(
            chat_container,
            wrap=tk.WORD,
            font=("Segoe UI", 10),
            bg="#11111B",
            fg=self.text_light,
            relief="flat",
            padx=12,
            pady=10,
            state="disabled",
        )
        self.chat_display.pack(fill="both", expand=True, pady=(0, 10))

        # Tag configurations for styled message types
        self.chat_display.tag_config("system", foreground="#94E2D5", font=("Segoe UI", 9, "italic"))
        self.chat_display.tag_config("self", foreground=self.accent_color, font=("Segoe UI", 10, "bold"))
        self.chat_display.tag_config("peer", foreground="#89B4FA", font=("Segoe UI", 10, "bold"))
        self.chat_display.tag_config("dm", foreground="#CBA6F7", font=("Segoe UI", 10, "bold"))
        self.chat_display.tag_config("body", foreground=self.text_light, font=("Segoe UI", 10))
        self.chat_display.tag_config("time", foreground=self.text_dim, font=("Segoe UI", 8))

        # Input Row
        input_row = tk.Frame(chat_container, bg=self.bg_dark)
        input_row.pack(fill="x")

        self.entry_message = tk.Entry(
            input_row,
            font=("Segoe UI", 11),
            bg="#181825",
            fg="white",
            insertbackground="white",
            relief="flat",
            highlightthickness=1,
            highlightcolor=self.accent_color,
            highlightbackground="#313244",
        )
        self.entry_message.pack(side="left", fill="x", expand=True, padx=(0, 8), ipady=6)
        self.entry_message.focus()
        self.entry_message.bind("<Return>", lambda e: self._send_chat_message())

        self.btn_send = tk.Button(
            input_row,
            text="Send",
            font=("Segoe UI", 10, "bold"),
            bg=self.accent_color,
            fg="white",
            activebackground="#1D4ED8",
            activeforeground="white",
            relief="flat",
            padx=18,
            pady=6,
            cursor="hand2",
            command=self._send_chat_message,
        )
        self.btn_send.pack(side="right")

    # --------------------------------------------------------------------------
    # RGB COLOR CUSTOMIZATION PANEL (Pullable Sliders)
    # --------------------------------------------------------------------------
    def _build_rgb_slider_panel(self):
        """Builds an interactive pullable RGB slider bar panel with live preview."""
        self.rgb_window = None

    def _toggle_rgb_panel(self):
        if self.rgb_window and tk.Toplevel.winfo_exists(self.rgb_window):
            self.rgb_window.lift()
            return

        self.rgb_window = tk.Toplevel(self.root)
        self.rgb_window.title("PeerWire — Theme & RGB Customizer")
        self.rgb_window.geometry("380x360")
        self.rgb_window.configure(bg=self.card_bg)
        self.rgb_window.resizable(False, False)

        tk.Label(
            self.rgb_window,
            text="Custom RGB Color Mixer",
            font=("Segoe UI", 13, "bold"),
            fg=self.text_light,
            bg=self.card_bg,
        ).pack(pady=(14, 4))

        tk.Label(
            self.rgb_window,
            text="Drag the pullable sliders to pick your exact chat accent color:",
            font=("Segoe UI", 9),
            fg=self.text_dim,
            bg=self.card_bg,
        ).pack(pady=(0, 12))

        slider_box = tk.Frame(self.rgb_window, bg=self.card_bg, padx=20)
        slider_box.pack(fill="x")

        # RED SLIDER
        tk.Label(slider_box, text="Red (R):", font=("Segoe UI", 9, "bold"), fg="#F38BA8", bg=self.card_bg).pack(anchor="w")
        self.scale_r = tk.Scale(
            slider_box,
            from_=0,
            to=255,
            orient="horizontal",
            bg=self.card_bg,
            fg=self.text_light,
            highlightthickness=0,
            troughcolor="#11111B",
            activebackground="#F38BA8",
            command=self._on_rgb_change,
        )
        self.scale_r.set(self.r_val)
        self.scale_r.pack(fill="x", pady=(0, 6))

        # GREEN SLIDER
        tk.Label(slider_box, text="Green (G):", font=("Segoe UI", 9, "bold"), fg="#A6E3A1", bg=self.card_bg).pack(anchor="w")
        self.scale_g = tk.Scale(
            slider_box,
            from_=0,
            to=255,
            orient="horizontal",
            bg=self.card_bg,
            fg=self.text_light,
            highlightthickness=0,
            troughcolor="#11111B",
            activebackground="#A6E3A1",
            command=self._on_rgb_change,
        )
        self.scale_g.set(self.g_val)
        self.scale_g.pack(fill="x", pady=(0, 6))

        # BLUE SLIDER
        tk.Label(slider_box, text="Blue (B):", font=("Segoe UI", 9, "bold"), fg="#89B4FA", bg=self.card_bg).pack(anchor="w")
        self.scale_b = tk.Scale(
            slider_box,
            from_=0,
            to=255,
            orient="horizontal",
            bg=self.card_bg,
            fg=self.text_light,
            highlightthickness=0,
            troughcolor="#11111B",
            activebackground="#89B4FA",
            command=self._on_rgb_change,
        )
        self.scale_b.set(self.b_val)
        self.scale_b.pack(fill="x", pady=(0, 10))

        # LIVE COLOR PREVIEW SWATCH
        preview_box = tk.Frame(self.rgb_window, bg=self.card_bg)
        preview_box.pack(fill="x", padx=20, pady=4)

        self.color_preview_box = tk.Label(
            preview_box,
            text=f"Preview: {self.accent_color}",
            font=("Segoe UI", 10, "bold"),
            bg=self.accent_color,
            fg="white",
            height=2,
            relief="ridge",
        )
        self.color_preview_box.pack(fill="x")

        # Preset Quick Pickers
        preset_frame = tk.Frame(self.rgb_window, bg=self.card_bg)
        preset_frame.pack(fill="x", padx=20, pady=(8, 12))

        btn_default_blue = tk.Button(
            preset_frame,
            text="Default Blue",
            font=("Segoe UI", 8, "bold"),
            bg="#2563EB",
            fg="white",
            relief="flat",
            command=lambda: self._set_preset(37, 99, 235),
        )
        btn_default_blue.pack(side="left", expand=True, fill="x", padx=2)

        btn_emerald = tk.Button(
            preset_frame,
            text="Emerald Green",
            font=("Segoe UI", 8, "bold"),
            bg="#059669",
            fg="white",
            relief="flat",
            command=lambda: self._set_preset(5, 150, 105),
        )
        btn_emerald.pack(side="left", expand=True, fill="x", padx=2)

        btn_purple = tk.Button(
            preset_frame,
            text="Violet Purple",
            font=("Segoe UI", 8, "bold"),
            bg="#7C3AED",
            fg="white",
            relief="flat",
            command=lambda: self._set_preset(124, 58, 237),
        )
        btn_purple.pack(side="left", expand=True, fill="x", padx=2)

    def _on_rgb_change(self, _=None):
        r = self.scale_r.get()
        g = self.scale_g.get()
        b = self.scale_b.get()
        hex_color = f"#{r:02x}{g:02x}{b:02x}"
        self.accent_color = hex_color
        self.r_val, self.g_val, self.b_val = r, g, b

        # Update preview box
        if hasattr(self, "color_preview_box") and self.color_preview_box.winfo_exists():
            self.color_preview_box.config(bg=hex_color, text=f"Preview: {hex_color.upper()}")

        # Update UI accent elements dynamically
        self.btn_send.config(bg=hex_color)
        self.friends_listbox.config(selectbackground=hex_color)
        self.entry_message.config(highlightcolor=hex_color)
        self.chat_display.tag_config("self", foreground=hex_color)

    def _set_preset(self, r: int, g: int, b: int):
        self.scale_r.set(r)
        self.scale_g.set(g)
        self.scale_b.set(b)
        self._on_rgb_change()

    # --------------------------------------------------------------------------
    # CHAT ACTIONS & NETWORKING
    # --------------------------------------------------------------------------
    def _send_chat_message(self):
        text = self.entry_message.get().strip()
        if not text or not self.sock:
            return

        self.entry_message.delete(0, tk.END)

        # Check for commands
        if text.startswith("/"):
            self._handle_slash_command(text)
            return

        if not self.active_friend:
            self._append_message("SYSTEM:", " Select a friend from the sidebar first to send a 1-to-1 message.", "system")
            return

        send_message(self.sock, {
            "type": MSG_DIRECT,
            "target": self.active_friend,
            "content": text,
        })

    def _handle_slash_command(self, cmd_text: str):
        parts = cmd_text.split(" ", 2)
        cmd = parts[0].lower()

        if cmd == "/msg" or cmd == "/dm":
            if len(parts) < 3:
                self._append_message("SYSTEM:", " Usage: /msg <friend> <message>", "system")
                return
            target = parts[1]
            content = parts[2]
            send_message(self.sock, {
                "type": MSG_DIRECT,
                "target": target,
                "content": content,
            })

        elif cmd == "/find":
            query = cmd_text[5:].strip()
            send_message(self.sock, {"type": MSG_USER_SEARCH, "query": query})

        elif cmd == "/add":
            if len(parts) < 2:
                self._append_message("SYSTEM:", " Usage: /add <username>", "system")
                return
            send_message(self.sock, {"type": MSG_FRIEND_REQUEST, "target": parts[1]})

        elif cmd in ("/accept", "/decline"):
            if len(parts) < 2:
                self._append_message("SYSTEM:", f" Usage: {cmd} <username>", "system")
                return
            send_message(self.sock, {"type": MSG_FRIEND_RESPOND, "requester": parts[1], "accept": cmd == "/accept"})

        elif cmd == "/friends":
            send_message(self.sock, {"type": MSG_FRIEND_LIST})

        elif cmd == "/quit" or cmd == "/exit":
            self._quit_to_login()

        elif cmd == "/help":
            help_text = (
                "--- PeerWire Commands ---\n"
                "/find <name>       : Search registered users by username\n"
                "/add <user>        : Send a friend request\n"
                "/accept <user>     : Accept an incoming friend request\n"
                "/decline <user>    : Decline an incoming friend request\n"
                "/friends           : Refresh friends and requests\n"
                "/msg <user> <text> : Send private 1-to-1 message\n"
                "/quit              : Return to login screen"
            )
            self._append_message("SYSTEM:", "\n" + help_text, "system")
        else:
            self._append_message("SYSTEM:", f" Unknown command '{cmd}'. Type /help for list.", "system")

    def _search_friends(self):
        if self.sock and self.connected:
            query = self.entry_friend_search.get().strip()
            send_message(self.sock, {"type": MSG_USER_SEARCH, "query": query})

    def _add_selected_or_typed_friend(self):
        if not (self.sock and self.connected):
            return
        target = ""
        sel = self.search_listbox.curselection()
        if sel:
            entry = self.search_listbox.get(sel[0])
            target = entry.split(" ")[0].strip()
        if not target:
            target = self.entry_friend_search.get().strip()
        if not target:
            messagebox.showinfo("Find Friends", "Search and select a user, or type a username to send a friend request.")
            return
        send_message(self.sock, {"type": MSG_FRIEND_REQUEST, "target": target})

    def _respond_friend(self, accept: bool):
        if not self.sock or not self.connected:
            return
        sel = self.requests_listbox.curselection()
        if not sel:
            messagebox.showinfo("Friend Requests", "Select a pending request first.")
            return
        requester = self.requests_listbox.get(sel[0]).strip()
        send_message(self.sock, {"type": MSG_FRIEND_RESPOND, "requester": requester, "accept": accept})

    def _on_friend_select(self, event):
        selection = self.friends_listbox.curselection()
        if not selection:
            return
        entry = self.friends_listbox.get(selection[0])
        friend_name = entry.split(" ")[0].strip()
        if not friend_name:
            return
        self.active_friend = friend_name
        status = "online" if self.friends_online.get(friend_name) else "offline"
        self.room_title_label.config(text=f"{friend_name} ({status})")
        self._render_active_conversation()
        if friend_name not in self.loaded_history and self.sock and self.connected:
            send_message(self.sock, {"type": MSG_DM_HISTORY, "peer": friend_name})
        self.entry_message.focus()

    def _render_active_conversation(self):
        self.chat_display.config(state="normal")
        self.chat_display.delete("1.0", tk.END)
        if not self.active_friend:
            self.chat_display.insert(tk.END, "Select a friend on the left to view your 1-to-1 conversation.\n", "system")
        else:
            msgs = self.conversations.get(self.active_friend, [])
            if not msgs:
                self.chat_display.insert(tk.END, f"No messages with {self.active_friend} yet.\n", "system")
            else:
                for m in msgs:
                    sender = m.get("sender", "")
                    is_self = sender.lower() == self.username.lower()
                    label = "You" if is_self else sender
                    tag = "self" if is_self else "dm"
                    self.chat_display.insert(tk.END, f"[{m.get('timestamp', '')}] {label}:", tag)
                    self.chat_display.insert(tk.END, f" {m.get('content', '')}\n", "body")
        self.chat_display.see(tk.END)
        self.chat_display.config(state="disabled")

    # --------------------------------------------------------------------------
    # BACKGROUND SOCKET RECEIVER LOOP (Thread-Safe UI Updating)
    # --------------------------------------------------------------------------
    def _socket_receiver_loop(self):
        """Dedicated thread listening for incoming TCP frames."""
        while self.connected and self.sock:
            try:
                msg = recv_message(self.sock)
                if msg is None:
                    if not self.manual_quit:
                        self.root.after(0, self._handle_disconnect, "Server closed the connection (TCP FIN).")
                    break

                self.root.after(0, self._process_incoming_message, msg)
            except Exception as e:
                if not self.manual_quit:
                    self.root.after(0, self._handle_disconnect, f"TCP Socket Error: {e}")
                break

    def _process_incoming_message(self, msg: dict):
        msg_type = msg.get("type")

        if msg_type == MSG_DIRECT:
            sender = msg.get("sender", "")
            target = msg.get("target", "")
            content = msg.get("content", "")
            timestamp = msg.get("timestamp", datetime.now().strftime("%H:%M:%S"))
            is_echo = msg.get("is_echo", False)
            peer = target if is_echo else sender
            if peer:
                self.conversations.setdefault(peer, []).append({
                    "sender": sender,
                    "content": content,
                    "timestamp": timestamp,
                })
                if self.active_friend and self.active_friend.lower() == peer.lower():
                    self._render_active_conversation()
                else:
                    self._append_message("SYSTEM:", f" New message from {peer} (select {peer} in Friends to view)", "system")

        elif msg_type == MSG_DM_HISTORY:
            peer = msg.get("peer", "")
            if peer:
                self.conversations[peer] = msg.get("messages", [])
                self.loaded_history.add(peer)
                if self.active_friend and self.active_friend.lower() == peer.lower():
                    self._render_active_conversation()

        elif msg_type == MSG_SYSTEM:
            content = msg.get("content", "")
            self._append_message("SYSTEM:", f" {content}", "system")

        elif msg_type == MSG_ERROR:
            self._append_message("ERROR:", f" {msg.get('message', '')}", "system")

        elif msg_type == MSG_USER_SEARCH_RESULT:
            results = msg.get("results", [])
            self.search_listbox.delete(0, tk.END)
            if not results:
                self.search_listbox.insert(tk.END, "(no matching users)")
            else:
                for r in results:
                    st = "online" if r.get("online") else "offline"
                    self.search_listbox.insert(tk.END, f"{r['username']} ({st}, {r['status']})")

        elif msg_type == MSG_FRIEND_LIST:
            self.requests_listbox.delete(0, tk.END)
            for req in msg.get("incoming", []):
                self.requests_listbox.insert(tk.END, req)
            self.friends_listbox.delete(0, tk.END)
            self.friends_online = {}
            for f in msg.get("friends", []):
                status = "online" if f.get("online") else "offline"
                self.friends_online[f["username"]] = bool(f.get("online"))
                self.friends_listbox.insert(tk.END, f"{f['username']} ({status})")
            if self.active_friend:
                st = "online" if self.friends_online.get(self.active_friend) else "offline"
                self.room_title_label.config(text=f"{self.active_friend} ({st})")

    def _quit_to_login(self):
        self.manual_quit = True
        self.connected = False
        if self.sock:
            try:
                send_message(self.sock, {"type": MSG_DISCONNECT})
                self.sock.close()
            except OSError:
                pass
            self.sock = None
        if hasattr(self, "rgb_window") and self.rgb_window and self.rgb_window.winfo_exists():
            self.rgb_window.destroy()
        if hasattr(self, "main_container") and self.main_container.winfo_exists():
            self.main_container.destroy()
        self.username = ""
        self.active_friend = None
        self.conversations = {}
        self.loaded_history = set()
        self._build_login_screen()

    def _append_message(self, header: str, body: str, tag: str):
        self.chat_display.config(state="normal")
        self.chat_display.insert(tk.END, header, tag)
        self.chat_display.insert(tk.END, body + "\n", "body")
        self.chat_display.see(tk.END)
        self.chat_display.config(state="disabled")

    def _handle_disconnect(self, reason: str):
        self.connected = False
        if hasattr(self, "status_badge"):
            self.status_badge.config(text="TCP: DISCONNECTED (Socket Closed)", fg="#F38BA8")
        self._append_message("DISCONNECTED:", f" {reason}", "system")
        if self.sock:
            try:
                self.sock.close()
            except OSError:
                pass
            self.sock = None

    def on_closing(self):
        """Handles user clicking the window close (X) button."""
        if self.sock and self.connected:
            try:
                send_message(self.sock, {"type": MSG_DISCONNECT})
                self.sock.close()
            except OSError:
                pass
        self.root.destroy()


def launch_gui():
    root = tk.Tk()
    app = PeerWireGUI(root)
    root.protocol("WM_DELETE_WINDOW", app.on_closing)
    root.mainloop()


if __name__ == "__main__":
    launch_gui()
