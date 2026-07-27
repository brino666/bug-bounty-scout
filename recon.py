"""
recon.py — passive public data gathering for Bug Bounty Scout.

Fetches only publicly available information:
  - Program scope page (in-scope / out-of-scope assets)
  - HTTP response headers for in-scope domains (HEAD request only)
  - robots.txt and security.txt for each in-scope domain
  - Common API doc paths (swagger.json, openapi.json, api-docs)
  - GitHub public repos for the company org
  - HackerOne publicly disclosed reports (for H1 programs only)

No credentials are used for the target system. No active probing.
"""
from __future__ import annotations

import re
import time
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urljoin, urlparse

import requests

from config import (
    GITHUB_TOKEN,
    H1_API_TOKEN,
    H1_API_USERNAME,
    HAS_H1,
    HAS_INTIGRITI,
    INTIGRITI_TOKEN,
    REQUEST_TIMEOUT,
    UA,
)

_SESSION = requests.Session()
_SESSION.headers.update({"User-Agent": UA, "Accept": "application/json"})


# ---------------------------------------------------------------------------
# Platform detection
# ---------------------------------------------------------------------------

def detect_platform(url: str) -> str:
    host = urlparse(url).netloc.lower()
    if "hackerone.com" in host:
        return "hackerone"
    if "bugcrowd.com" in host:
        return "bugcrowd"
    if "intigriti.com" in host:
        return "intigriti"
    return "other"


def _slug_from_url(url: str, platform: str) -> str:
    path = urlparse(url).path.strip("/")
    parts = [p for p in path.split("/") if p]
    # h1: /slug or /programs/slug
    # bugcrowd: /slug or /programs/slug
    # intigriti: /programs/company/slug → last part
    return parts[-1] if parts else ""


# ---------------------------------------------------------------------------
# Safe HTTP helpers
# ---------------------------------------------------------------------------

def _get(url: str, *, headers: dict = None, auth=None, timeout: int = REQUEST_TIMEOUT) -> requests.Response | None:
    try:
        r = _SESSION.get(url, headers=headers or {}, auth=auth, timeout=timeout, allow_redirects=True)
        return r
    except Exception:
        return None


def _head(url: str, timeout: int = 8) -> dict:
    """Return selected response headers dict for a domain root."""
    try:
        r = _SESSION.head(
            url, timeout=timeout, allow_redirects=True,
            headers={"User-Agent": UA}
        )
        interesting = ["server", "x-powered-by", "x-framework", "x-aspnet-version",
                       "x-generator", "content-security-policy", "strict-transport-security",
                       "x-frame-options", "cf-ray", "x-amz-request-id"]
        return {k: r.headers[k] for k in interesting if k in r.headers}
    except Exception:
        return {}


def _fetch_text(url: str, timeout: int = 8) -> str:
    r = _get(url, timeout=timeout)
    if r and r.status_code == 200:
        return r.text[:8000]  # cap to avoid giant responses
    return ""


# ---------------------------------------------------------------------------
# HackerOne
# ---------------------------------------------------------------------------

class _TableParser(HTMLParser):
    """Minimal parser: extracts text content of all <td> and <li> elements."""
    def __init__(self):
        super().__init__()
        self.items: list[str] = []
        self._capture = False
        self._buf = ""

    def handle_starttag(self, tag, attrs):
        if tag in ("td", "li"):
            self._capture = True
            self._buf = ""

    def handle_endtag(self, tag):
        if tag in ("td", "li") and self._capture:
            text = self._buf.strip()
            if text:
                self.items.append(text)
            self._capture = False

    def handle_data(self, data):
        if self._capture:
            self._buf += data


def _h1_scope(slug: str) -> tuple[list[str], list[str]]:
    """Fetch H1 program scope via API if credentials are present, else empty."""
    if not HAS_H1:
        return [], []
    auth = (H1_API_USERNAME, H1_API_TOKEN)
    r = _get(
        f"https://api.hackerone.com/v1/programs/{slug}",
        auth=auth,
    )
    if not r or r.status_code != 200:
        return [], []
    data = r.json()
    in_scope, out_scope = [], []
    for item in data.get("relationships", {}).get("structured_scopes", {}).get("data", []):
        attrs = item.get("attributes", {})
        asset = attrs.get("asset_identifier", "")
        if not asset:
            continue
        if attrs.get("eligible_for_bounty"):
            in_scope.append(asset)
        else:
            out_scope.append(asset)
    return in_scope, out_scope


def _h1_disclosures(slug: str) -> list[dict]:
    """Fetch the most recent publicly disclosed H1 reports for a program."""
    # Public hacktivity feed — no auth needed
    r = _get(f"https://hackerone.com/{slug}/hacktivity.json?limit=5",
             headers={"Accept": "application/json"})
    if not r or r.status_code != 200:
        return []
    try:
        data = r.json()
        reports = []
        for item in (data.get("reports") or data.get("data", []))[:5]:
            attrs = item.get("attributes", item)
            reports.append({
                "title":    attrs.get("title", ""),
                "weakness": attrs.get("weakness", {}).get("name", "") if isinstance(attrs.get("weakness"), dict) else "",
                "severity": attrs.get("severity_rating", ""),
            })
        return reports
    except Exception:
        return []


def _h1_recon(url: str, slug: str) -> dict:
    in_scope, out_scope = _h1_scope(slug)
    disclosures = _h1_disclosures(slug)
    name = slug.replace("-", " ").title()
    max_reward = 0
    if HAS_H1:
        auth = (H1_API_USERNAME, H1_API_TOKEN)
        r = _get(f"https://api.hackerone.com/v1/programs/{slug}", auth=auth)
        if r and r.status_code == 200:
            data = r.json()
            attrs = data.get("attributes", {})
            name = attrs.get("name", name)
    return {
        "name": name,
        "max_reward_usd": max_reward,
        "scope_assets": in_scope,
        "out_of_scope": out_scope,
        "disclosures": disclosures,
        "disclosed_count": len(disclosures),
    }


# ---------------------------------------------------------------------------
# Bugcrowd
# ---------------------------------------------------------------------------

def _bugcrowd_recon(url: str, slug: str) -> dict:
    r = _get(f"https://bugcrowd.com/{slug}/target_groups.json")
    in_scope: list[str] = []
    out_scope: list[str] = []
    name = slug.replace("-", " ").title()
    max_reward = 0
    if r and r.status_code == 200:
        try:
            data = r.json()
            for group in data.get("groups", []):
                for target in group.get("targets", []):
                    loc = target.get("location", "")
                    if group.get("in_scope", True):
                        in_scope.append(loc)
                    else:
                        out_scope.append(loc)
        except Exception:
            pass
    # Try program JSON for name and reward
    r2 = _get(f"https://bugcrowd.com/{slug}.json")
    if r2 and r2.status_code == 200:
        try:
            pdata = r2.json()
            name = pdata.get("name", name)
            # reward tiers in different field shapes across programs
            max_reward = float(pdata.get("max_payout", 0) or 0)
        except Exception:
            pass
    return {
        "name": name,
        "max_reward_usd": max_reward,
        "scope_assets": in_scope,
        "out_of_scope": out_scope,
        "disclosures": [],
        "disclosed_count": 0,
    }


# ---------------------------------------------------------------------------
# Intigriti
# ---------------------------------------------------------------------------

def _intigriti_recon(url: str, slug: str) -> dict:
    name = slug.replace("-", " ").title()
    in_scope: list[str] = []
    out_scope: list[str] = []
    max_reward = 0
    if not HAS_INTIGRITI:
        return {
            "name": name, "max_reward_usd": max_reward,
            "scope_assets": in_scope, "out_of_scope": out_scope,
            "disclosures": [], "disclosed_count": 0,
        }
    headers = {"Authorization": f"Bearer {INTIGRITI_TOKEN}"}
    # Intigriti path: /programs/{companyHandle}/{programHandle}
    parts = [p for p in urlparse(url).path.strip("/").split("/") if p]
    company_handle = parts[-2] if len(parts) >= 2 else slug
    prog_handle = parts[-1]
    r = _get(
        f"https://api.intigriti.com/core/researcher/programs/{company_handle}/{prog_handle}",
        headers=headers,
    )
    if r and r.status_code == 200:
        try:
            data = r.json()
            name = data.get("name", name)
            for dom in data.get("domains", []):
                endpoint = dom.get("endpoint", "")
                if dom.get("inScope", True):
                    in_scope.append(endpoint)
                else:
                    out_scope.append(endpoint)
            # Max reward
            for tier in data.get("bountyTiers", []):
                upper = float(tier.get("upperBound", 0) or 0)
                if upper > max_reward:
                    max_reward = upper
        except Exception:
            pass
    return {
        "name": name, "max_reward_usd": max_reward,
        "scope_assets": in_scope, "out_of_scope": out_scope,
        "disclosures": [], "disclosed_count": 0,
    }


# ---------------------------------------------------------------------------
# Passive domain recon
# ---------------------------------------------------------------------------

def _domain_from_asset(asset: str) -> str | None:
    """Extract a testable domain from a scope asset string."""
    asset = asset.strip()
    if asset.startswith("*"):
        asset = asset.lstrip("*.")
    # Only process web-ish assets
    if re.search(r'[<>\s]', asset):
        return None
    if "." not in asset:
        return None
    if asset.startswith("http"):
        return urlparse(asset).netloc or None
    return asset


def _passive_recon_domain(domain: str) -> dict:
    """Run passive recon against one domain. Returns tech signal hints."""
    base = f"https://{domain}"
    signals: dict[str, Any] = {"domain": domain}

    # Headers
    signals["headers"] = _head(base)

    # robots.txt — collect disallowed paths (interesting endpoints)
    robots = _fetch_text(f"{base}/robots.txt")
    disallowed = [
        line.split(":", 1)[1].strip()
        for line in robots.splitlines()
        if line.lower().startswith("disallow:")
    ][:20]
    signals["robots_disallowed"] = disallowed

    # security.txt
    sec = _fetch_text(f"{base}/.well-known/security.txt") or _fetch_text(f"{base}/security.txt")
    signals["has_security_txt"] = bool(sec)

    # Common API doc paths
    for path in ("/swagger.json", "/openapi.json", "/api-docs", "/v1/swagger.json", "/api/swagger.json"):
        r = _get(f"{base}{path}", timeout=6)
        if r and r.status_code == 200 and "swagger" in (r.text[:200].lower() + r.headers.get("content-type", "").lower()):
            signals["openapi_url"] = f"{base}{path}"
            break

    return signals


def _github_recon(company_name: str) -> dict:
    """Search GitHub for the company's public repos to infer tech stack."""
    headers = {}
    if GITHUB_TOKEN:
        headers["Authorization"] = f"Bearer {GITHUB_TOKEN}"
    # Try the org name directly first
    slug = re.sub(r"[^a-z0-9\-]", "-", company_name.lower()).strip("-")
    r = _get(
        f"https://api.github.com/orgs/{slug}/repos?per_page=5&sort=updated",
        headers=headers,
    )
    if not r or r.status_code != 200:
        # Fall back to search
        r = _get(
            f"https://api.github.com/search/repositories?q=org:{slug}&per_page=5",
            headers=headers,
        )
    langs: set[str] = set()
    topics: set[str] = set()
    repo_names: list[str] = []
    if r and r.status_code == 200:
        try:
            data = r.json()
            items = data if isinstance(data, list) else data.get("items", [])
            for repo in items[:5]:
                if repo.get("language"):
                    langs.add(repo["language"])
                topics.update(repo.get("topics", []))
                repo_names.append(repo.get("name", ""))
        except Exception:
            pass
    return {"languages": list(langs), "topics": list(topics), "repos": repo_names}


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

def gather(program_url: str) -> dict:
    """
    Fetch all publicly available data for a bug bounty program URL.
    Returns a structured dict ready to be stored and passed to the agent.
    """
    platform = detect_platform(program_url)
    slug = _slug_from_url(program_url, platform)

    # Platform-specific scope fetch
    if platform == "hackerone":
        base = _h1_recon(program_url, slug)
    elif platform == "bugcrowd":
        base = _bugcrowd_recon(program_url, slug)
    elif platform == "intigriti":
        base = _intigriti_recon(program_url, slug)
    else:
        base = {
            "name": slug.replace("-", " ").title(),
            "max_reward_usd": 0,
            "scope_assets": [],
            "out_of_scope": [],
            "disclosures": [],
            "disclosed_count": 0,
        }

    # Passive domain recon (cap to first 5 in-scope assets to stay fast)
    domain_signals: list[dict] = []
    for asset in base["scope_assets"][:5]:
        domain = _domain_from_asset(asset)
        if domain:
            signals = _passive_recon_domain(domain)
            domain_signals.append(signals)
            time.sleep(0.5)   # polite spacing

    # GitHub org recon
    github = _github_recon(base["name"])

    # Aggregate tech signals
    tech_signals: dict[str, Any] = {
        "domains": domain_signals,
        "github": github,
    }

    return {
        "platform":       platform,
        "name":           base["name"],
        "url":            program_url,
        "max_reward_usd": base["max_reward_usd"],
        "scope_assets":   base["scope_assets"],
        "out_of_scope":   base["out_of_scope"],
        "tech_signals":   tech_signals,
        "disclosures":    base.get("disclosures", []),
        "disclosed_count": base.get("disclosed_count", 0),
    }
