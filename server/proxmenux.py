"""Read-only availability check for the ProxMenux Monitor on the Proxmox host."""
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
import os
import re


# ProxMenux uses absolute-root frontend/API URLs, so it must be served from its
# own HTTPS host rather than mounted below the Dashboard path.
URL = (os.getenv("PROXMENUX_URL") or "https://proxmenux.example.org/").strip()


def frame_origin() -> str:
    """Return a safe dedicated HTTPS origin for the CSP frame allowlist."""
    try:
        parsed = urlsplit(URL)
        hostname = parsed.hostname or ""
        valid_host = re.fullmatch(
            r"proxmenux\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+",
            hostname,
        )
        if (parsed.scheme == "https" and valid_host and parsed.port is None
                and parsed.username is None and parsed.password is None
                and parsed.path == "/" and not parsed.query and not parsed.fragment):
            return f"https://{hostname}"
    except ValueError:
        pass
    return ""


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, message, headers, new_url):
        return None


def snapshot() -> dict:
    """Check the configured Monitor without forwarding credentials or page data."""
    try:
        parsed = urlsplit(URL)
        if (parsed.scheme != "https" or not frame_origin()
                or parsed.port is not None or parsed.path != "/"
                or parsed.username is not None or parsed.password is not None
                or parsed.query or parsed.fragment):
            return {"available": False, "url": "", "message": "Dirección de ProxMenux no válida."}
        request = Request(URL, method="HEAD", headers={"User-Agent": "ToneDashboard health check"})
        opener = build_opener(_NoRedirect)
        try:
            response = opener.open(request, timeout=3)
        except HTTPError as response:
            # A login redirect or authorization challenge still proves that
            # the Monitor is reachable; server errors do not.
            if not 300 <= response.code < 500:
                raise
            response_code = response.code
            response.close()
            return {"available": True, "url": URL, "status_code": response_code}
        else:
            response.close()
            response_code = response.status
            return {"available": response_code < 500, "url": URL, "status_code": response_code}
    except (OSError, URLError, ValueError):
        return {"available": False, "url": URL, "message": "ProxMenux no responde desde el Dashboard."}
