"""RF-One same-origin, Bank-only reverse proxy.

This module is imported only by the RF-One Web Bank bridge (production) and
RF1W Bank launcher (staging). It NEVER touches any other RF-One module.

The backend Bank login remains signed and single-use. This adapter obtains
the Bank's separate session cookie server-to-server, then forwards only that
cookie for /bank requests. Source RF-One session cookies never leave RF-One.
"""
from __future__ import annotations

import html
import logging
import re
from dataclasses import dataclass
from http.cookies import SimpleCookie
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, unquote, urlsplit, urlunsplit
from urllib.request import (
    HTTPRedirectHandler, HTTPSHandler, Request, build_opener,
)

from flask import Response, redirect, request

LOG = logging.getLogger("rfone.bank.origin_proxy")
MAX_REQUEST_BYTES = 40 * 1024 * 1024
ALLOWED_ASSET_ROOTS = (
    "static", "shared-ui", "shared", "assets", "brand", "shared-brand",
    "favicon", "favicon.ico",
)
HTML_ASSETS = re.compile(
    r"""(?P<prefix>\b(?:href|src|action)\s*=\s*["'])(?P<path>/(?:static|shared-ui|shared|assets|brand|shared-brand|favicon)(?:/[^"'<>]*)?)(?=["'])""",
    re.I,
)


@dataclass(frozen=True)
class UpstreamResult:
    status: int
    body: bytes
    headers: object


class NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _base_url(value):
    parsed = urlsplit(value or "")
    host = (parsed.hostname or "").lower()
    if (parsed.scheme != "https" or parsed.username or parsed.password
            or parsed.port or parsed.query or parsed.fragment or parsed.path not in ("", "/")
            or not host.endswith(".us-east-1.awsapprunner.com")):
        raise ValueError("RF Bank upstream destination is not a trusted App Runner host")
    return "https://" + host


def _safe_path(path, *, asset=False):
    raw = unquote(path or "")
    if ("\x00" in raw or "\\" in raw or "//" in raw or
            any(part in (".", "..") for part in raw.split("/"))):
        raise ValueError("Invalid Bank path")
    if asset:
        if not raw.startswith("/bank/_assets/"):
            raise ValueError("Not a Bank asset")
        tail = raw.removeprefix("/bank/_assets/")
        root = tail.split("/", 1)[0]
        if root not in ALLOWED_ASSET_ROOTS:
            raise ValueError("Bank asset not allowlisted")
        return "/" + tail
    if not (raw == "/bank" or raw.startswith("/bank/")):
        raise ValueError("Path outside Bank")
    if raw.startswith("/bank/_assets/"):
        return _safe_path(raw, asset=True)
    return raw


def _bank_cookie_header(name, browser_cookies):
    if not re.fullmatch(r"[a-zA-Z0-9_]{5,80}", name):
        raise ValueError("Invalid Bank cookie name")
    value = browser_cookies.get(name)
    if not value:
        return None
    if any(ch in value for ch in "\r\n;\\"):
        return None
    return name + "=" + value


def upstream_request(origin, path, *, method="GET", query="", body=b"",
                     cookie=None, content_type=None, accept=None,
                     opener=None, timeout=45):
    base = _base_url(origin)
    if path == "/sso/launch" and method == "POST":
        # Internal SSO exchange is never exposed as a public proxy route.
        pass
    elif (path.startswith("/") and path.split("/", 2)[1] in ALLOWED_ASSET_ROOTS
            and method in ("GET", "HEAD")):
        # The adapter itself mapped /bank/_assets to a vetted Bank static path.
        path = _safe_path("/bank/_assets" + path)
    else:
        path = _safe_path(path)
    if method not in ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"):
        raise ValueError("Unsupported method")
    url = base + quote(path, safe="/%-_.~")
    if query:
        url += "?" + query
    headers = {
        "User-Agent": "RF-One-Bank-Proxy/1",
        "Accept": accept or "*/*",
        "Cache-Control": "no-store",
    }
    if cookie:
        headers["Cookie"] = cookie
    if content_type:
        headers["Content-Type"] = content_type
    request_payload = body if method in ("POST", "PUT", "PATCH", "DELETE") else None
    req = Request(url, data=request_payload, method=method, headers=headers)
    if opener is None:
        opener = build_opener(HTTPSHandler(), NoRedirects())
    try:
        with opener.open(req, timeout=timeout) as response:
            return UpstreamResult(response.status, response.read(), response.headers)
    except HTTPError as error:
        try:
            payload = error.read()
        finally:
            error.close()
        return UpstreamResult(error.code, payload, error.headers)


def _header(headers, name):
    value = headers.get(name) if hasattr(headers, "get") else None
    return str(value) if value else None


def _extract_cookie(headers, name):
    if not hasattr(headers, "get_all"):
        raw = _header(headers, "Set-Cookie")
        values = [raw] if raw else []
    else:
        values = headers.get_all("Set-Cookie") or []
    for raw in values:
        jar = SimpleCookie()
        try:
            jar.load(raw)
        except Exception:
            continue
        if name in jar:
            return jar[name].value
    return None


def _map_location(location, upstream_origin):
    if not location:
        return None
    if location.startswith("/bank/") or location == "/bank":
        return location
    if location in ("/", "/login", "/logout"):
        return "/bank/launch" if location != "/logout" else "/"
    base = _base_url(upstream_origin)
    if location.startswith(base + "/bank"):
        return location[len(base):]
    # Do not let the Bank proxy browser navigate directly to its AWS hostname.
    if location.startswith(base):
        return "/bank/launch"
    # Explicit external links to other sites are not transformed.
    return location


def _rewrite_assets(text):
    def rewrite(match):
        return match.group("prefix") + "/bank/_assets" + match.group("path")
    return HTML_ASSETS.sub(rewrite, text)


def forward_bank(origin, bank_cookie_name):
    path = request.path
    is_asset = path.startswith("/bank/_assets/")
    if is_asset and request.method not in ("GET", "HEAD"):
        return Response("Metodo non consentito", status=405)
    if request.content_length and request.content_length > MAX_REQUEST_BYTES:
        return Response("Bank: file troppo grande", status=413)
    try:
        upstream = upstream_request(
            origin, _safe_path(path), method=request.method,
            query=request.query_string.decode("ascii", "ignore"),
            body=request.get_data(cache=False) if request.method not in ("GET", "HEAD") else b"",
            content_type=request.headers.get("Content-Type"),
            accept=request.headers.get("Accept"),
            cookie=_bank_cookie_header(bank_cookie_name, request.cookies),
        )
    except (ValueError, URLError, TimeoutError, OSError):
        LOG.exception("BANK_PROXY_UPSTREAM_UNAVAILABLE")
        return Response("RF Bank non disponibile temporaneamente.", status=502)

    mime = _header(upstream.headers, "Content-Type") or "application/octet-stream"
    payload = upstream.body
    if "text/html" in mime and upstream.status < 400:
        payload = _rewrite_assets(payload.decode("utf-8", "replace")).encode("utf-8")

    output = Response(payload, status=upstream.status, content_type=mime)
    for header in ("Content-Disposition", "ETag", "Last-Modified"):
        value = _header(upstream.headers, header)
        if value:
            output.headers[header] = value
    location = _header(upstream.headers, "Location")
    if location:
        output.headers["Location"] = _map_location(location, origin)
    bank_cookie = _extract_cookie(upstream.headers, bank_cookie_name)
    if bank_cookie:
        output.set_cookie(bank_cookie_name, bank_cookie, secure=True,
                          httponly=True, samesite="Lax", path="/bank")
    output.headers["Cache-Control"] = "no-store"
    output.headers["X-RFBank-Proxy"] = "same-origin"
    output.headers["X-Content-Type-Options"] = "nosniff"
    return output


def launch_bank(origin, ticket, bank_cookie_name):
    """Exchange a signed 90-second SSO ticket through server-to-server HTTPS."""
    try:
        result = upstream_request(
            origin, "/sso/launch", method="POST",
            body=urlencode({"ticket": ticket}).encode("utf-8"),
            content_type="application/x-www-form-urlencoded",
            timeout=25,
        )
    except (ValueError, URLError, TimeoutError, OSError):
        LOG.exception("BANK_SSO_UPSTREAM_UNAVAILABLE")
        return Response("RF Bank non disponibile temporaneamente.", status=502)
    if result.status != 303:
        LOG.warning("BANK_SSO_EXCHANGE_FAILED status=%s", result.status)
        return Response("Accesso RF Bank non riuscito. Riaprilo dalla Home RF-One.",
                        status=502)
    value = _extract_cookie(result.headers, bank_cookie_name)
    if not value:
        LOG.error("BANK_SSO_SESSION_COOKIE_MISSING")
        return Response("Sessione RF Bank non inizializzata.", status=502)
    output = redirect("/bank/movimenti", code=303)
    output.set_cookie(bank_cookie_name, value, secure=True, httponly=True,
                      samesite="Lax", path="/bank")
    output.headers["Cache-Control"] = "no-store"
    output.headers["Referrer-Policy"] = "no-referrer"
    return output
