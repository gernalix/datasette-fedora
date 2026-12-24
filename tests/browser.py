"""Run a real browser against an ephemeral, synthetic-only server."""

import shutil
import socket
import subprocess
import tempfile
import threading
import time

import uvicorn

from tests.sample import example


def main():
    with tempfile.TemporaryDirectory() as directory, socket.socket() as sock:
        gateway, sign = example(directory, browsing=True)
        token = sign().encode()

        async def sample(scope, receive, send):
            if scope["type"] == "http":
                scope = {
                    **scope,
                    "headers": [*scope["headers"], (b"cf-access-jwt-assertion", token)],
                }
            await gateway(scope, receive, send)

        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(sample, access_log=False, log_level="warning"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            for _ in range(100):
                if server.started:
                    break
                time.sleep(0.05)
            if not server.started:
                raise RuntimeError("Browser fixture failed")
            executable = shutil.which("google-chrome") or shutil.which("chromium")
            if not executable:
                raise RuntimeError("Chrome required")
            dom = subprocess.check_output(
                [
                    executable,
                    "--headless",
                    "--disable-gpu",
                    "--disable-background-networking",
                    "--disable-dev-shm-usage",
                    "--user-data-dir=" + directory + "/browser",
                    "--dump-dom",
                    f"http://127.0.0.1:{port}/sample/records",
                ],
                timeout=35,
                text=True,
            )
            expected = (
                "2/7/26 00:04",
                ">Recorded</a>",
                "<title>Entries · Notebook:",
                '<option value="recorded_at">Recorded</option>',
                '<option value="recorded_at">Sort by Recorded</option>',
            )
            if any(marker not in dom for marker in expected) or "private_state" in dom:
                raise RuntimeError("Browser acceptance failed")
        finally:
            server.should_exit = True
            thread.join(10)


if __name__ == "__main__":
    main()
