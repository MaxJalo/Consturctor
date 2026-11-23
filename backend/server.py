"""HTTP API бэкенда."""

import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from backend.agents import list_agents


class AgentListServer(ThreadingHTTPServer):
    allow_reuse_address = True


class AgentListHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path != "/api/agents":
            self.send_error(404)
            return
        body = json.dumps({"agents": list_agents()}, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        return


def start_background_server():
    server = AgentListServer(("127.0.0.1", 0), AgentListHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    _wait_until_ready(server.server_address[1])
    return server


def stop_server(server):
    server.shutdown()
    server.server_close()


def serve(host="127.0.0.1", port=8765):
    server = AgentListServer((host, port), AgentListHandler)
    print(f"http://{host}:{port}/api/agents")
    server.serve_forever()


def _wait_until_ready(port):
    deadline = time.time() + 5
    while time.time() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                return
        except OSError:
            time.sleep(0.05)
    raise RuntimeError("бэкенд не запустился")


if __name__ == "__main__":
    serve()
