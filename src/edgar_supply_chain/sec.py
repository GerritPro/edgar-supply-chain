"""A polite SEC EDGAR client.

The SEC asks every automated client to name itself with a contact address in
the User-Agent and to stay under ten requests a second
(https://www.sec.gov/os/accessing-edgar-data). Requests without a proper
User-Agent are blocked, so there is no default: set SEC_USER_AGENT, for
example

    export SEC_USER_AGENT="Jane Doe jane@example.com"
"""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

import requests

TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik}.json"
ARCHIVES_URL = "https://www.sec.gov/Archives/edgar/data/{cik}/{acc}/"

MIN_GAP_S = 0.11  # about nine requests a second
RETRY_STATUS = {429, 500, 502, 503, 504}


class UserAgentMissing(RuntimeError):
    pass


class Client:
    """requests.Session with the SEC's User-Agent rule, a rate gate shared by
    all threads, and a few retries for throttling and server errors."""

    def __init__(self, user_agent: str | None = None, min_gap: float = MIN_GAP_S) -> None:
        ua = (user_agent or os.environ.get("SEC_USER_AGENT") or "").strip()
        if "@" not in ua:
            raise UserAgentMissing(
                "The SEC requires a User-Agent with a contact address. "
                'Set SEC_USER_AGENT, for example: export SEC_USER_AGENT="Jane Doe jane@example.com"'
            )
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": ua, "Accept-Encoding": "gzip, deflate"})
        self.min_gap = min_gap
        self._lock = threading.Lock()
        self._next_at = 0.0

    def _wait(self) -> None:
        with self._lock:
            now = time.monotonic()
            if self._next_at > now:
                time.sleep(self._next_at - now)
                now = time.monotonic()
            self._next_at = now + self.min_gap

    def get(self, url: str, *, stream: bool = False, attempts: int = 4) -> requests.Response:
        for attempt in range(attempts):
            self._wait()
            try:
                resp = self.session.get(url, timeout=60, stream=stream)
            except requests.RequestException:
                if attempt == attempts - 1:
                    raise
                time.sleep(2 ** attempt)
                continue
            if resp.status_code in RETRY_STATUS and attempt < attempts - 1:
                resp.close()
                time.sleep(2 ** attempt * (5 if resp.status_code == 429 else 1))
                continue
            resp.raise_for_status()
            return resp
        raise RuntimeError(f"unreachable: {url}")

    def get_bytes(self, url: str) -> bytes:
        return self.get(url).content

    def get_json(self, url: str):
        return self.get(url).json()

    def get_head(self, url: str, max_bytes: int) -> bytes:
        """The first max_bytes of a document (an annual report's Items 1 to 7
        sit in its first few megabytes)."""
        resp = self.get(url, stream=True)
        chunks, n = [], 0
        for chunk in resp.iter_content(65536):
            chunks.append(chunk)
            n += len(chunk)
            if n >= max_bytes:
                break
        resp.close()
        return b"".join(chunks)

    # -------------------------------------------------------------- lookups

    def company_tickers(self, cache_dir: Path | None = None, max_age_s: float = 7 * 86400) -> dict:
        """The SEC's list of listed companies ({"0": {cik_str, ticker, title}}),
        kept on disk for a week."""
        path = cache_dir / "company_tickers.json" if cache_dir else None
        if path and path.exists() and time.time() - path.stat().st_mtime < max_age_s:
            return json.loads(path.read_text(encoding="utf-8"))
        data = self.get_json(TICKERS_URL)
        if path:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(data), encoding="utf-8")
        return data

    def submissions(self, cik: str) -> dict:
        return self.get_json(SUBMISSIONS_URL.format(cik=str(cik).zfill(10)))


def archive_url(cik: str, accession: str) -> str:
    return ARCHIVES_URL.format(cik=int(cik), acc=accession.replace("-", ""))
