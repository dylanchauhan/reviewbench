"""Minimal GitHub REST client. Token comes from GITHUB_TOKEN."""

from __future__ import annotations

import json
import os
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

import certifi


class GitHubError(RuntimeError):
    pass


class GitHubClient:
    def __init__(self, token: str | None = None, user_agent: str = "reviewbench") -> None:
        self.token = token if token is not None else os.environ.get("GITHUB_TOKEN", "")
        if not self.token:
            raise GitHubError(
                "GITHUB_TOKEN is not set. Export a GitHub token with public repo read access."
            )
        self.user_agent = user_agent
        self.api = "https://api.github.com"
        self.ssl_context = ssl_context()

    def _headers(self, accept: str) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.token}",
            "Accept": accept,
            "User-Agent": self.user_agent,
            "X-GitHub-Api-Version": "2022-11-28",
        }

    def request(
        self,
        path: str,
        *,
        accept: str = "application/vnd.github+json",
        params: dict[str, Any] | None = None,
        raw: bool = False,
        method: str = "GET",
        payload: dict[str, Any] | None = None,
    ) -> Any:
        url = path if path.startswith("http") else f"{self.api}{path}"
        if params:
            url = f"{url}?{urllib.parse.urlencode(params)}"
        last_error: Exception | None = None
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        for attempt in range(6):
            headers = self._headers(accept)
            if data is not None:
                headers["Content-Type"] = "application/json"
            req = urllib.request.Request(url, data=data, headers=headers, method=method)
            try:
                with urllib.request.urlopen(
                    req, timeout=60, context=self.ssl_context
                ) as response:
                    body = response.read()
                    if raw:
                        return body.decode("utf-8", errors="replace")
                    if not body:
                        return None
                    return json.loads(body.decode("utf-8"))
            except urllib.error.HTTPError as exc:
                last_error = exc
                remaining = exc.headers.get("X-RateLimit-Remaining")
                reset = exc.headers.get("X-RateLimit-Reset")
                if exc.code in {403, 429} and remaining == "0" and reset:
                    sleep_for = max(1, int(reset) - int(time.time()) + 1)
                    time.sleep(min(sleep_for, 90))
                    continue
                if exc.code in {502, 503, 504}:
                    time.sleep(2**attempt)
                    continue
                detail = exc.read().decode("utf-8", errors="replace")
                raise GitHubError(f"GitHub API {exc.code} for {url}: {detail}") from exc
            except urllib.error.URLError as exc:
                last_error = exc
                time.sleep(2**attempt)
        raise GitHubError(f"GitHub API request failed for {url}: {last_error}")

    def paginate(
        self,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        limit: int | None = None,
    ) -> list[Any]:
        query = dict(params or {})
        query.setdefault("per_page", 100)
        url = f"{self.api}{path}?{urllib.parse.urlencode(query)}"
        items: list[Any] = []
        while url:
            payload, headers = self._request_with_headers(url)
            if not isinstance(payload, list):
                raise GitHubError(f"Expected a list from {url}")
            items.extend(payload)
            if limit is not None and len(items) >= limit:
                return items[:limit]
            url = _next_link(headers.get("Link"))
        return items

    def _request_with_headers(self, url: str) -> tuple[Any, Any]:
        last_error: Exception | None = None
        for attempt in range(6):
            req = urllib.request.Request(url, headers=self._headers("application/vnd.github+json"))
            try:
                with urllib.request.urlopen(
                    req, timeout=60, context=self.ssl_context
                ) as response:
                    payload = json.loads(response.read().decode("utf-8"))
                    return payload, response.headers
            except urllib.error.HTTPError as exc:
                last_error = exc
                remaining = exc.headers.get("X-RateLimit-Remaining")
                reset = exc.headers.get("X-RateLimit-Reset")
                if exc.code in {403, 429} and remaining == "0" and reset:
                    sleep_for = max(1, int(reset) - int(time.time()) + 1)
                    time.sleep(min(sleep_for, 90))
                    continue
                if exc.code in {502, 503, 504}:
                    time.sleep(2**attempt)
                    continue
                detail = exc.read().decode("utf-8", errors="replace")
                raise GitHubError(f"GitHub API {exc.code} for {url}: {detail}") from exc
            except urllib.error.URLError as exc:
                last_error = exc
                time.sleep(2**attempt)
        raise GitHubError(f"GitHub API request failed for {url}: {last_error}")

    def get_pull(self, repo: str, number: int) -> dict[str, Any]:
        return self.request(f"/repos/{repo}/pulls/{number}")

    def list_closed_pulls(self, repo: str, limit: int) -> list[dict[str, Any]]:
        return self.paginate(
            f"/repos/{repo}/pulls",
            params={"state": "closed", "sort": "updated", "direction": "desc"},
            limit=limit,
        )

    def list_merged_pulls(
        self, repo: str, merged_limit: int, closed_limit: int = 500
    ) -> list[dict[str, Any]]:
        closed = self.paginate(
            f"/repos/{repo}/pulls",
            params={"state": "closed", "sort": "updated", "direction": "desc"},
            limit=closed_limit,
        )
        merged = [item for item in closed if item.get("merged_at")]
        return merged[:merged_limit]

    def get_pull_files(self, repo: str, number: int) -> list[dict[str, Any]]:
        return self.paginate(f"/repos/{repo}/pulls/{number}/files")

    def get_pull_diff(self, repo: str, number: int) -> str:
        return self.request(
            f"/repos/{repo}/pulls/{number}",
            accept="application/vnd.github.diff",
            raw=True,
        )

    def get_check_runs(self, repo: str, sha: str) -> list[dict[str, Any]]:
        payload = self.request(
            f"/repos/{repo}/commits/{sha}/check-runs",
            params={"per_page": 100},
        )
        return list(payload.get("check_runs", []))

    def get_combined_status(self, repo: str, sha: str) -> dict[str, Any]:
        return self.request(f"/repos/{repo}/commits/{sha}/status")

    def get_file(self, repo: str, path: str, ref: str) -> str:
        encoded = urllib.parse.quote(path)
        payload = self.request(f"/repos/{repo}/contents/{encoded}", params={"ref": ref})
        if payload.get("encoding") == "base64":
            import base64

            return base64.b64decode(payload["content"]).decode("utf-8")
        raise GitHubError(f"Unsupported content encoding for {repo}:{path}@{ref}")

    def create_pull(
        self,
        repo: str,
        *,
        title: str,
        head: str,
        base: str,
        body: str,
    ) -> dict[str, Any]:
        return self.request(
            f"/repos/{repo}/pulls",
            method="POST",
            payload={"title": title, "head": head, "base": base, "body": body},
        )

    def close_pull(self, repo: str, number: int) -> dict[str, Any]:
        return self.request(
            f"/repos/{repo}/pulls/{number}",
            method="PATCH",
            payload={"state": "closed"},
        )

    def list_open_pulls(self, repo: str) -> list[dict[str, Any]]:
        return self.paginate(
            f"/repos/{repo}/pulls",
            params={"state": "open", "sort": "updated", "direction": "desc"},
        )

    def find_open_pull(self, repo: str, *, head: str, base: str) -> dict[str, Any] | None:
        for pull in self.list_open_pulls(repo):
            pull_head = str((pull.get("head") or {}).get("ref") or "")
            pull_base = str((pull.get("base") or {}).get("ref") or "")
            if pull_head == head and pull_base == base:
                return pull
        return None

    def ref_exists(self, repo: str, branch: str) -> bool:
        encoded = urllib.parse.quote(branch, safe="")
        try:
            self.request(f"/repos/{repo}/git/ref/heads/{encoded}")
            return True
        except GitHubError as exc:
            if " 404 " in str(exc):
                return False
            raise

    def list_review_comments(self, repo: str, number: int) -> list[dict[str, Any]]:
        return self.paginate(f"/repos/{repo}/pulls/{number}/comments")

    def list_reviews(self, repo: str, number: int) -> list[dict[str, Any]]:
        return self.paginate(f"/repos/{repo}/pulls/{number}/reviews")

    def list_issue_comments(self, repo: str, number: int) -> list[dict[str, Any]]:
        return self.paginate(f"/repos/{repo}/issues/{number}/comments")

    def create_issue_comment(self, repo: str, number: int, body: str) -> dict[str, Any]:
        return self.request(
            f"/repos/{repo}/issues/{number}/comments",
            method="POST",
            payload={"body": body},
        )

    def get_repo(self, repo: str) -> dict[str, Any]:
        return self.request(f"/repos/{repo}")

    def path_exists(self, repo: str, path: str, ref: str | None = None) -> bool:
        encoded = urllib.parse.quote(path)
        params = {"ref": ref} if ref else None
        try:
            self.request(f"/repos/{repo}/contents/{encoded}", params=params)
            return True
        except GitHubError as exc:
            if " 404 " in str(exc):
                return False
            raise


def ssl_context() -> ssl.SSLContext:
    """Verify HTTPS with certifi unless SSL_CERT_FILE is already set.

    python.org macOS builds often ship without a CA bundle, which makes
    urllib fail with CERTIFICATE_VERIFY_FAILED.
    """
    cafile = os.environ.get("SSL_CERT_FILE") or certifi.where()
    return ssl.create_default_context(cafile=cafile)


def _next_link(link_header: str | None) -> str | None:
    if not link_header:
        return None
    for part in link_header.split(","):
        section = part.strip()
        if 'rel="next"' in section:
            start = section.find("<") + 1
            end = section.find(">")
            return section[start:end]
    return None
