"""
config.py — environment wiring for Bug Bounty Scout.

All platform keys are optional — the app fetches whatever public data is
available and skips gated endpoints gracefully when a key is absent.
An LLM key (Anthropic preferred) is required to generate probe guides and
draft reports; everything else degrades gracefully without one.
"""
from __future__ import annotations
import os
from dotenv import load_dotenv

load_dotenv()

# ---------------------------------------------------------------------------
# LLM
# ---------------------------------------------------------------------------
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
OPENAI_API_KEY    = os.getenv("OPENAI_API_KEY", "")

# Replit AI Integration auto-provision
_replit_base = os.getenv("AI_INTEGRATIONS_OPENAI_BASE_URL", "")
_replit_key  = os.getenv("AI_INTEGRATIONS_OPENAI_API_KEY", "")
if _replit_key and not OPENAI_API_KEY:
    OPENAI_API_KEY = _replit_key
    os.environ["OPENAI_API_KEY"] = _replit_key
if _replit_base:
    os.environ["OPENAI_BASE_URL"] = _replit_base

LLM_CAPABLE = os.getenv(
    "LLM_CAPABLE",
    "claude-sonnet-4-5" if ANTHROPIC_API_KEY else "gpt-4o",
)
HAS_ANTHROPIC = bool(ANTHROPIC_API_KEY)
HAS_OPENAI    = bool(OPENAI_API_KEY)
HAS_LLM       = HAS_ANTHROPIC or HAS_OPENAI

# ---------------------------------------------------------------------------
# Platform API keys (all optional)
# ---------------------------------------------------------------------------
# HackerOne — free researcher account at hackerone.com
H1_API_USERNAME = os.getenv("H1_API_USERNAME", "")
H1_API_TOKEN    = os.getenv("H1_API_TOKEN", "")
HAS_H1          = bool(H1_API_USERNAME and H1_API_TOKEN)

# Intigriti — free researcher account at intigriti.com → Settings → API
INTIGRITI_TOKEN = os.getenv("INTIGRITI_TOKEN", "")
HAS_INTIGRITI   = bool(INTIGRITI_TOKEN)

# Bugcrowd public endpoint requires no key
HAS_BUGCROWD = True

# GitHub — for company public repo search (same token as income-agents)
GITHUB_TOKEN = os.getenv("GITHUB_TOKEN", "")

# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------
DB_PATH = os.getenv("BOUNTY_DB_PATH", "bounty_agents.db")

# ---------------------------------------------------------------------------
# HTTP helpers
# ---------------------------------------------------------------------------
REQUEST_TIMEOUT = 12   # seconds per HTTP request
UA = "BountyScout/1.0 (security research assistant; public data only)"
