#!/usr/bin/env python3
"""Search Console clicks, impressions and queries per URL, with a trend label.

For every URL in the list: clicks / impressions / CTR / position for the last
``--days`` days, the ``--days`` before that, and the same window a year
earlier (seasonal topics: holidays, Oktoberfest, summer work), a ``trend``
label, and the top queries the page already shows for. The script measures;
whether to refresh, rewrite or remove a page is the skill's call.

Credentials (OAuth refresh token of a user with access to the property):
``GOOGLE_CLIENT_ID``, ``GOOGLE_CLIENT_SECRET`` and ``GSC_REFRESH_TOKEN``
(``GOOGLE_REFRESH_TOKEN`` as a fallback, but a token issued for Docs/Sheets
lacks the Search Console scope), read from the environment, else the nearest
``.env`` walking up from the working directory, else the ``.env`` in the
plugin root (the lookup order of ``tech-seo publish``). Values are never
printed.

``--auth`` issues ``GSC_REFRESH_TOKEN``: it opens the Google consent screen
for the ``webmasters.readonly`` scope, receives the code on a loopback port
(the OAuth client must be of type "Desktop app") and writes the token into
the plugin ``.env``.

Network: requests go only to the fixed Google endpoints below
(oauth2.googleapis.com, searchconsole.googleapis.com), never to the audited
URLs, which are only passed as query parameters. That is why this script
does not use ``url_safety``.

Usage:
    python3 scripts/gsc_pages.py urls.txt --out gsc.json
    python3 scripts/gsc_pages.py urls.txt --days 90 --queries 20 --property sc-domain:example.com
    python3 scripts/gsc_pages.py --check

    python3 scripts/gsc_pages.py --auth

Exit codes: 0 = data written (or --check / --auth passed), 1 = API or property
error, 2 = credentials missing or lacking the Search Console scope (the skill
continues without traffic data).
"""
from __future__ import annotations

import argparse
import datetime as dt
import http.server
import json
import os
import re
import secrets
import sys
import webbrowser
from typing import Optional
from urllib.parse import parse_qs, quote, urlencode, urlsplit

import requests

AUTH_ENDPOINT = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_ENDPOINT = "https://oauth2.googleapis.com/token"
API_ROOT = "https://searchconsole.googleapis.com/webmasters/v3"
SCOPE = "https://www.googleapis.com/auth/webmasters.readonly"
CLIENT_KEYS = ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET")
REFRESH_KEYS = ("GSC_REFRESH_TOKEN", "GOOGLE_REFRESH_TOKEN")
# Search Console finalises data with a lag of about two to three days.
DATA_LAG_DAYS = 3
# Below this many impressions in both windows a trend is noise, not a signal.
MIN_IMPRESSIONS = 30
# Relative change in clicks (impressions when clicks are too few) that counts
# as growth or decline rather than fluctuation.
TREND_THRESHOLD = 0.15

_PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class CredentialsMissing(RuntimeError):
    pass


def _parse_env_file(path: str) -> dict:
    values = {}
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, _, value = line.partition("=")
                values[key.strip()] = value.strip().strip('"').strip("'")
    except OSError:
        pass
    return values


def _env_files() -> list[str]:
    """Nearest .env above cwd, then the plugin .env (highest priority first)."""
    files = []
    directory = os.getcwd()
    while True:
        candidate = os.path.join(directory, ".env")
        if os.path.isfile(candidate):
            files.append(candidate)
            break
        parent = os.path.dirname(directory)
        if parent == directory:
            break
        directory = parent
    plugin_env = os.path.join(_PLUGIN_ROOT, ".env")
    if os.path.isfile(plugin_env) and plugin_env not in files:
        files.append(plugin_env)
    return files


def _env_value(key: str, merged: dict) -> str:
    return (os.environ.get(key) or merged.get(key) or "").strip()


def load_credentials(require_refresh: bool = True) -> dict:
    """Environment first, then the nearest .env above cwd, then the plugin .env."""
    merged: dict = {}
    for path in reversed(_env_files()):
        merged.update(_parse_env_file(path))
    creds = {k: _env_value(k, merged) for k in CLIENT_KEYS}
    creds["refresh_token"] = next(
        (_env_value(k, merged) for k in REFRESH_KEYS if _env_value(k, merged)), "")
    missing = [k for k in CLIENT_KEYS if not creds[k]]
    if require_refresh and not creds["refresh_token"]:
        missing.append("GSC_REFRESH_TOKEN")
    if missing:
        raise CredentialsMissing("missing " + ", ".join(missing) + " (environment or .env)")
    return creds


def access_token(creds: dict, timeout: int = 30) -> str:
    resp = requests.post(TOKEN_ENDPOINT, timeout=timeout, data={
        "client_id": creds["GOOGLE_CLIENT_ID"],
        "client_secret": creds["GOOGLE_CLIENT_SECRET"],
        "refresh_token": creds["refresh_token"],
        "grant_type": "refresh_token",
    })
    if resp.status_code != 200:
        # The error body names the problem (invalid_grant, invalid_client)
        # and never echoes the secret.
        raise RuntimeError(f"token refresh failed: HTTP {resp.status_code} {resp.text[:200]}")
    return resp.json()["access_token"]


def authorize(timeout: int = 300) -> str:
    """Run the loopback consent flow, store GSC_REFRESH_TOKEN, return the .env path."""
    creds = load_credentials(require_refresh=False)
    state = secrets.token_urlsafe(16)
    result: dict = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - http.server API
            params = parse_qs(urlsplit(self.path).query)
            if params.get("state", [""])[0] == state:
                result["code"] = params.get("code", [""])[0]
                result["error"] = params.get("error", [""])[0]
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"Search Console access received. You can close this tab.")

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    server.timeout = timeout
    redirect = f"http://127.0.0.1:{server.server_port}/"
    url = AUTH_ENDPOINT + "?" + urlencode({
        "client_id": creds["GOOGLE_CLIENT_ID"], "redirect_uri": redirect,
        "response_type": "code", "scope": SCOPE, "access_type": "offline",
        "prompt": "consent", "state": state,
    })
    print(f"Open this URL and allow Search Console access:\n{url}", flush=True)
    webbrowser.open(url)
    server.handle_request()
    server.server_close()
    if not result.get("code"):
        raise RuntimeError(f"consent not received: {result.get('error') or 'timeout'}")
    resp = requests.post(TOKEN_ENDPOINT, timeout=30, data={
        "client_id": creds["GOOGLE_CLIENT_ID"], "client_secret": creds["GOOGLE_CLIENT_SECRET"],
        "code": result["code"], "redirect_uri": redirect, "grant_type": "authorization_code",
    })
    if resp.status_code != 200 or "refresh_token" not in resp.json():
        raise RuntimeError(f"code exchange failed: HTTP {resp.status_code} {resp.text[:200]}")
    path = os.path.join(_PLUGIN_ROOT, ".env")
    _write_env_value(path, "GSC_REFRESH_TOKEN", resp.json()["refresh_token"])
    return path


def _write_env_value(path: str, key: str, value: str) -> None:
    try:
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
    except FileNotFoundError:
        text = ""
    line = f"{key}={value}"
    pattern = re.compile(rf"(?m)^{re.escape(key)}=.*$")
    if pattern.search(text):
        text = pattern.sub(lambda _m: line, text)
    else:
        text = text.rstrip("\n") + ("\n" if text else "") + line + "\n"
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def list_properties(token: str, timeout: int = 30) -> list[str]:
    resp = requests.get(f"{API_ROOT}/sites", timeout=timeout,
                        headers={"Authorization": f"Bearer {token}"})
    if resp.status_code == 403 and "scope" in resp.text.lower():
        raise CredentialsMissing("the refresh token has no Search Console scope; "
                                 "run `tech-seo run gsc_pages.py --auth`")
    if resp.status_code != 200:
        raise RuntimeError(f"sites.list failed: HTTP {resp.status_code} {resp.text[:200]}")
    return [s["siteUrl"] for s in resp.json().get("siteEntry", [])
            if s.get("permissionLevel") != "siteUnverifiedUser"]


def pick_property(properties: list[str], url: str) -> Optional[str]:
    """Domain property for the URL's host, else the longest matching URL-prefix one."""
    host = (urlsplit(url).hostname or "").lower()
    bare = host[4:] if host.startswith("www.") else host
    for prop in properties:
        if prop.lower() in (f"sc-domain:{bare}", f"sc-domain:{host}"):
            return prop
    prefixes = [p for p in properties if not p.startswith("sc-domain:") and url.startswith(p)]
    return max(prefixes, key=len) if prefixes else None


def query(token: str, prop: str, body: dict, timeout: int = 60) -> list[dict]:
    resp = requests.post(
        f"{API_ROOT}/sites/{quote(prop, safe='')}/searchAnalytics/query",
        headers={"Authorization": f"Bearer {token}"}, json=body, timeout=timeout)
    if resp.status_code != 200:
        raise RuntimeError(f"searchAnalytics.query failed: HTTP {resp.status_code} {resp.text[:200]}")
    return resp.json().get("rows", [])


def windows(days: int, today: Optional[dt.date] = None) -> dict:
    end = (today or dt.date.today()) - dt.timedelta(days=DATA_LAG_DAYS)
    cur_start = end - dt.timedelta(days=days - 1)
    prev_end = cur_start - dt.timedelta(days=1)
    prev_start = prev_end - dt.timedelta(days=days - 1)
    year_end = end - dt.timedelta(days=364)
    year_start = cur_start - dt.timedelta(days=364)
    return {
        "current": (cur_start.isoformat(), end.isoformat()),
        "previous": (prev_start.isoformat(), prev_end.isoformat()),
        "year_ago": (year_start.isoformat(), year_end.isoformat()),
    }


def _page_totals(token: str, prop: str, start: str, end: str) -> dict:
    """{page_url: metrics} for the whole property in one window, paginated."""
    out: dict = {}
    start_row = 0
    while True:
        rows = query(token, prop, {"startDate": start, "endDate": end, "dimensions": ["page"],
                                   "rowLimit": 25000, "startRow": start_row})
        for r in rows:
            out[r["keys"][0]] = _metrics(r)
        if len(rows) < 25000:
            return out
        start_row += 25000


def _metrics(row: Optional[dict]) -> dict:
    if not row:
        return {"clicks": 0, "impressions": 0, "ctr": 0.0, "position": None}
    return {"clicks": int(row.get("clicks", 0)), "impressions": int(row.get("impressions", 0)),
            "ctr": round(row.get("ctr", 0.0), 4),
            "position": round(row["position"], 1) if row.get("position") else None}


def _lookup(totals: dict, url: str) -> dict:
    # GSC keys pages by their exact URL; tolerate a missing or extra slash.
    for key in (url, url.rstrip("/"), url.rstrip("/") + "/"):
        if key in totals:
            return totals[key]
    return _metrics(None)


def trend(cur: dict, prev: dict) -> str:
    """growing / declining / flat, or no_data when both windows are near zero."""
    if max(cur["impressions"], prev["impressions"]) < MIN_IMPRESSIONS:
        return "no_data"
    metric = "clicks" if max(cur["clicks"], prev["clicks"]) >= 10 else "impressions"
    before, after = prev[metric], cur[metric]
    if before == 0:
        return "growing" if after > 0 else "flat"
    change = (after - before) / before
    if change >= TREND_THRESHOLD:
        return "growing"
    if change <= -TREND_THRESHOLD:
        return "declining"
    return "flat"


def page_queries(token: str, prop: str, url: str, start: str, end: str, limit: int) -> list[dict]:
    rows = query(token, prop, {
        "startDate": start, "endDate": end, "dimensions": ["query"], "rowLimit": limit,
        "dimensionFilterGroups": [{"filters": [
            {"dimension": "page", "operator": "equals", "expression": url}]}],
    })
    rows.sort(key=lambda r: r.get("impressions", 0), reverse=True)
    return [dict(query=r["keys"][0], **_metrics(r)) for r in rows]


def collect(urls: list[str], days: int, n_queries: int, prop: Optional[str]) -> dict:
    creds = load_credentials()
    token = access_token(creds)
    properties = list_properties(token)
    prop = prop or pick_property(properties, urls[0])
    if not prop:
        raise RuntimeError(f"no Search Console property for {urlsplit(urls[0]).hostname}; "
                           f"available: {', '.join(properties) or 'none'}")
    win = windows(days)
    totals = {name: _page_totals(token, prop, *span) for name, span in win.items()}
    pages = []
    for url in urls:
        cur, prev, year = (_lookup(totals[n], url) for n in ("current", "previous", "year_ago"))
        pages.append({
            "url": url, "current": cur, "previous": prev, "year_ago": year,
            "trend": trend(cur, prev),
            "queries": page_queries(token, prop, url, *win["current"], n_queries)
            if n_queries and cur["impressions"] else [],
        })
    return {"property": prop, "windows": win, "days": days, "pages": pages}


def main() -> int:
    ap = argparse.ArgumentParser(description="Search Console metrics, trend and queries per URL (JSON)")
    ap.add_argument("urls", nargs="?", help="File with one URL per line")
    ap.add_argument("--out", help="Write JSON here instead of stdout")
    ap.add_argument("--days", type=int, default=90, help="Window length in days (default 90)")
    ap.add_argument("--queries", type=int, default=20, help="Top queries per page, 0 to skip (default 20)")
    ap.add_argument("--property", help="sc-domain:example.com or https://example.com/ (auto by default)")
    ap.add_argument("--check", action="store_true", help="Verify credentials and list properties")
    ap.add_argument("--auth", action="store_true",
                    help="Open the Google consent screen and save GSC_REFRESH_TOKEN to the plugin .env")
    args = ap.parse_args()

    try:
        if args.auth:
            path = authorize()
            print(f"GSC_REFRESH_TOKEN saved to {path}")
            return 0
        if args.check:
            props = list_properties(access_token(load_credentials()))
            print(json.dumps({"ok": True, "properties": props}, ensure_ascii=False, indent=2))
            return 0
        if not args.urls:
            ap.error("urls file is required unless --check")
        with open(args.urls, encoding="utf-8") as fh:
            urls = [u.strip() for u in fh if u.strip() and not u.startswith("#")]
        if not urls:
            print("Error: URL list is empty", file=sys.stderr)
            return 1
        data = collect(urls, args.days, args.queries, args.property)
    except CredentialsMissing as exc:
        print(f"Search Console unavailable: {exc}", file=sys.stderr)
        return 2
    except (RuntimeError, requests.RequestException, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    text = json.dumps(data, ensure_ascii=False, indent=2)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(text)
        counts: dict = {}
        for p in data["pages"]:
            counts[p["trend"]] = counts.get(p["trend"], 0) + 1
        print(f"{data['property']}: {len(data['pages'])} pages, trends {counts}; JSON written to {args.out}")
    else:
        print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
