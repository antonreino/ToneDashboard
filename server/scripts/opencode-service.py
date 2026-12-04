#!/usr/bin/env python3
"""Load local credentials into memory and replace this process with OpenCode."""
import json
import os
import sys
from pathlib import Path
from urllib.parse import urlsplit

HOME = Path.home()


def fail() -> None:
    print("OpenCode no tiene la configuración local necesaria.", file=sys.stderr, flush=True)
    raise SystemExit(1)


def main() -> None:
    executable = Path("/opt/homebrew/bin/opencode")
    try:
        service = json.loads((HOME / ".config/opencode/service.json").read_text(encoding="utf-8"))
        local = json.loads((HOME / ".omlx/settings.json").read_text(encoding="utf-8"))
        url = urlsplit(str(service.get("base_url", "")))
        password = service.get("password")
        api_key = local.get("auth", {}).get("api_key")
        if (url.scheme != "http" or url.hostname not in {"127.0.0.1", "localhost", "::1"}
                or url.port != 49374 or not isinstance(password, str) or not password
                or not isinstance(api_key, str) or not api_key or not executable.is_file()):
            fail()
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        fail()
    os.environ["OMLX_API_KEY"] = api_key
    os.environ["OPENCODE_PASSWORD"] = password
    os.environ["OPENCODE_USERNAME"] = str(service.get("username") or "opencode")
    args = [str(executable), "serve", "--hostname", "127.0.0.1", "--port", "49374", "--log-level", "warn"]
    os.execv(str(executable), args)


if __name__ == "__main__":
    main()
