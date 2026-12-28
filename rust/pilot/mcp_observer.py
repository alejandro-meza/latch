"""A disposable stdio relay that records only native server response categories."""

import json
from pathlib import Path
import signal
import subprocess
import sys


def main():
    log = Path(sys.argv[1])
    with subprocess.Popen(sys.argv[2:], stdout=subprocess.PIPE) as server:
        # Some hosts terminate the launcher instead of closing the input pipe.
        def stop(signum, frame):
            server.terminate()

        signal.signal(signal.SIGTERM, stop)
        try:
            for line in server.stdout:
                message = json.loads(line)
                data = message.get("result", {})
                event = None
                if data.get("serverInfo", {}).get("name") == "latch-rs":
                    event = {"protocol": data["protocolVersion"]}
                elif "tools" in data:
                    event = {"tools": sorted(tool["name"] for tool in data["tools"])}
                elif "structuredContent" in data:
                    event = {"call": True}
                elif "error" in message:
                    event = {"error": message["error"]["code"]}
                if event:
                    with log.open("a") as output:
                        print(json.dumps(event), file=output)
                sys.stdout.buffer.write(line)
                sys.stdout.buffer.flush()
        finally:
            if server.poll() is None:
                server.terminate()
    return server.returncode


if __name__ == "__main__":
    raise SystemExit(main())
