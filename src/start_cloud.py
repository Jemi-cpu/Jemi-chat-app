"""
Cloud Launcher: Starts PeerWireServer (raw TCP) + WebToTCPBridge (HTTP/WS).
- Raw TCP desktop/CLI clients can still connect via Railway's TCP proxy on PEERWIRE_PORT (5000).
- Phone/desktop browsers connect via HTTPS/WSS on PORT (default 8080), bridged over real TCP sockets.
"""

import asyncio
import os
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from server import PeerWireServer  # noqa: E402
from web_bridge import run_bridge  # noqa: E402


def main():
    web_port = int(os.environ.get("PORT", "8080"))
    tcp_port = int(os.environ.get("PEERWIRE_PORT", "5000"))
    if tcp_port == web_port:
        tcp_port = 5001

    tcp_server = PeerWireServer(host="0.0.0.0", port=tcp_port)
    t = threading.Thread(target=tcp_server.start, daemon=True)
    t.start()
    tcp_server.ready.wait(5)

    try:
        asyncio.run(run_bridge("0.0.0.0", web_port, "127.0.0.1", tcp_port))
    except KeyboardInterrupt:
        pass
    finally:
        tcp_server.shutdown()


if __name__ == "__main__":
    main()
