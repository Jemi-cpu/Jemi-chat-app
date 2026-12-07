"""
CSC 423 - PeerWire Terminal (CLI) Client
========================================
A lightweight command-line client for PeerWire using standard Python sockets and threads.

Features:
- Dual-threaded design:
  * Thread 1 (Background): Reads incoming TCP frames via recv_message() and prints to stdout.
  * Thread 2 (Main): Captures user input from stdin and sends frames via send_message().
- Supports commands: /find, /add, /accept, /decline, /friends, /chat, /msg, /help, /quit
"""

import argparse
import getpass
import sys
import os
import socket
import threading
from datetime import datetime

# Ensure src/ is in python path
sys.path.insert(0, os.path.dirname(__file__))

from protocol import (
    abort_connection,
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
    MSG_PONG,
    MSG_USER_SEARCH,
    MSG_USER_SEARCH_RESULT,
    MSG_FRIEND_REQUEST,
    MSG_FRIEND_RESPOND,
    MSG_FRIEND_LIST,
    MSG_DM_HISTORY,
)


def receiver_loop(sock: socket.socket, stop_event: threading.Event, my_username: str):
    """Continuously receives messages from server and prints them."""
    while not stop_event.is_set():
        try:
            msg = recv_message(sock)
            if msg is None:
                if not stop_event.is_set():  # the server closed it, not us
                    print("\n[!] Connection closed by server (TCP FIN). Press Enter to exit.")
                stop_event.set()
                break

            m_type = msg.get("type")
            ts = msg.get("timestamp", datetime.now().strftime("%H:%M:%S"))

            if m_type == MSG_DIRECT:
                sender = msg.get("sender")
                target = msg.get("target")
                content = msg.get("content")
                is_echo = msg.get("is_echo", False)
                if is_echo:
                    print(f"\n[{ts}] [DM to {target}]: {content}\n> ", end="", flush=True)
                else:
                    print(f"\n[{ts}] [DM from {sender}]: {content}\n> ", end="", flush=True)

            elif m_type == MSG_DM_HISTORY:
                peer = msg.get("peer", "")
                lines = [
                    f"  [{m.get('timestamp', '')}] {m.get('sender')}: {m.get('content')}"
                    for m in msg.get("messages", [])
                ]
                if lines:
                    print(f"\n[*] Chat history with {peer}:\n" + "\n".join(lines) + "\n> ", end="", flush=True)

            elif m_type == MSG_SYSTEM:
                content = msg.get("content")
                print(f"\n[*] SYSTEM: {content}\n> ", end="", flush=True)

            elif m_type == MSG_ERROR:
                print(f"\n[!] SERVER ERROR: {msg.get('message')}\n> ", end="", flush=True)

            elif m_type == MSG_PONG:
                print("\n[*] PONG received\n> ", end="", flush=True)

            elif m_type == MSG_USER_SEARCH_RESULT:
                results = msg.get("results", [])
                if not results:
                    print("\n[Search]: No matching users found.\n> ", end="", flush=True)
                else:
                    items = [f"{r['username']} ({'online' if r.get('online') else 'offline'}, {r['status']})" for r in results]
                    print(f"\n[Search Results]: {', '.join(items)}\n> ", end="", flush=True)

            elif m_type == MSG_FRIEND_LIST:
                friends = [f"{f['username']} ({'online' if f.get('online') else 'offline'})" for f in msg.get("friends", [])]
                inc = msg.get("incoming", [])
                out = msg.get("outgoing", [])
                print(
                    f"\n[Friends]: {', '.join(friends) or 'none'} | "
                    f"[Incoming Requests]: {', '.join(inc) or 'none'} | "
                    f"[Sent]: {', '.join(out) or 'none'}\n> ",
                    end="",
                    flush=True,
                )

            elif m_type == MSG_USER_LIST:
                users = msg.get("users", [])
                user_strs = [f"{u['username']} (Port {u['port']})" for u in users]
                print(f"\n[Online Users ({len(users)})]: {', '.join(user_strs)}\n> ", end="", flush=True)

        except Exception:
            stop_event.set()
            break


def main():
    parser = argparse.ArgumentParser(description="PeerWire terminal client")
    parser.add_argument("--host", help="server IP or hostname")
    parser.add_argument("--port", type=int, help="server TCP port (default 5000)")
    parser.add_argument("--user", help="username")
    parser.add_argument("--password", help="account password (min 4 characters)")
    parser.add_argument("--login", action="store_true", help="log into an existing account instead of registering")
    args = parser.parse_args()

    print("=" * 55)
    print("         PeerWire - Terminal TCP Chat Client        ")
    print("=" * 55)

    host = args.host or input("Server Host [127.0.0.1]: ").strip() or "127.0.0.1"
    port_input = str(args.port) if args.port else (input("Server Port [5000]: ").strip() or "5000")
    if args.login:
        auth_type = MSG_LOGIN
    elif args.user and args.password:
        auth_type = MSG_REGISTER
    else:
        mode_in = input("Mode - (r)egister or (l)ogin [r]: ").strip().lower()
        auth_type = MSG_LOGIN if mode_in in ("l", "login") else MSG_REGISTER
    username = args.user or input("Enter your username: ").strip()
    if args.password is not None:
        password = args.password
    elif sys.stdin.isatty():
        password = getpass.getpass("Enter your password (min 4 chars): ")
    else:
        password = input("Enter your password (min 4 chars): ").strip()

    if not username or not password:
        print("Username and password cannot be empty.")
        return

    try:
        port = int(port_input)
    except ValueError:
        print("Invalid port number.")
        return

    # Create TCP socket
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        print(f"Connecting to {host}:{port} via TCP (SYN)...")
        sock.connect((host, port))
        lip, lport = sock.getsockname()[:2]
        rip, rport = sock.getpeername()[:2]
        print("[+] TCP three-way handshake complete.")
        print(f"    4-tuple: local {lip}:{lport} (ephemeral)  <->  server {rip}:{rport}")
    except Exception as e:
        print(f"[-] Could not connect to server: {e}")
        return

    # Authenticate (REGISTER or LOGIN)
    send_message(sock, {"type": auth_type, "username": username, "password": password})
    resp = recv_message(sock)

    if not resp or resp.get("type") != MSG_REGISTER_ACK:
        reason = resp.get("reason", "Registration rejected.") if resp else "Connection closed."
        print(f"[-] Registration failed: {reason}")
        sock.close()
        return

    print(f"[+] Welcome to PeerWire, {username}!")
    print("Type /help for commands or start typing messages.\n")

    stop_event = threading.Event()
    recv_thread = threading.Thread(
        target=receiver_loop,
        args=(sock, stop_event, username),
        daemon=True,
    )
    recv_thread.start()

    active_friend = None
    aborted = False

    try:
        while not stop_event.is_set():
            user_input = input("> ").strip()
            if stop_event.is_set():
                break
            if not user_input:
                continue

            if user_input.startswith("/"):
                parts = user_input.split(" ", 2)
                cmd = parts[0].lower()

                if cmd in ["/quit", "/exit"]:
                    break  # finally-block sends DISCONNECT and closes (FIN)

                elif cmd == "/crash":
                    # Abort the connection: SO_LINGER with timeout 0 makes close()
                    # discard unsent data and send RST instead of FIN.
                    stop_event.set()
                    abort_connection(sock)
                    aborted = True
                    print("Connection aborted with RST (/crash).")
                    break

                elif cmd == "/ping":
                    send_message(sock, {"type": "PING"})

                elif cmd in ["/msg", "/dm"]:
                    if len(parts) < 3:
                        print("[!] Usage: /msg <username> <message>")
                        continue
                    send_message(sock, {
                        "type": MSG_DIRECT,
                        "target": parts[1],
                        "content": parts[2],
                    })

                elif cmd == "/chat":
                    if len(parts) < 2:
                        print("[!] Usage: /chat <friend_username>")
                        continue
                    active_friend = parts[1]
                    send_message(sock, {"type": MSG_DM_HISTORY, "peer": active_friend})
                    print(f"[*] Switched 1-to-1 chat to {active_friend}.")

                elif cmd == "/find":
                    query = user_input[5:].strip()
                    send_message(sock, {"type": MSG_USER_SEARCH, "query": query})

                elif cmd == "/add":
                    if len(parts) < 2:
                        print("[!] Usage: /add <username>")
                        continue
                    send_message(sock, {"type": MSG_FRIEND_REQUEST, "target": parts[1]})

                elif cmd in ("/accept", "/decline"):
                    if len(parts) < 2:
                        print(f"[!] Usage: {cmd} <username>")
                        continue
                    send_message(sock, {"type": MSG_FRIEND_RESPOND, "requester": parts[1], "accept": cmd == "/accept"})

                elif cmd == "/friends":
                    send_message(sock, {"type": MSG_FRIEND_LIST})

                elif cmd == "/help":
                    print("\nCommands:")
                    print("  /find <query>         : Search registered users by username")
                    print("  /add <username>       : Send a friend request")
                    print("  /accept <username>    : Accept a friend request")
                    print("  /decline <username>   : Decline a friend request")
                    print("  /friends              : Show friends and pending requests")
                    print("  /chat <username>      : Select friend for 1-to-1 chat")
                    print("  /msg <user> <message> : Send private message")
                    print("  /ping                 : Send PING, expect PONG")
                    print("  /quit                 : Disconnect cleanly (FIN)")
                    print("  /crash                : Abort the connection (RST), for Experiment 3\n")
                else:
                    print(f"[!] Unknown command '{cmd}'. Type /help for options.")
            else:
                if not active_friend:
                    print("[!] Select a friend first with /chat <username> or send /msg <username> <message>.")
                    continue
                send_message(sock, {
                    "type": MSG_DIRECT,
                    "target": active_friend,
                    "content": user_input,
                })
    except (KeyboardInterrupt, EOFError):
        print("\nExiting...")
    finally:
        if not aborted:
            stop_event.set()  # tell the receiver thread this close is ours
            send_message(sock, {"type": MSG_DISCONNECT})
            try:
                sock.close()
            except OSError:
                pass
            print("Disconnected cleanly from PeerWire (FIN sent).")


if __name__ == "__main__":
    main()
