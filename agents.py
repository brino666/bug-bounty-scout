"""
agents.py — Claude-powered analysis for Bug Bounty Scout.

Two capabilities:
  1. generate_probe_guide(recon_data)  → ranked checklist of what to manually test
  2. draft_report(program, vuln_desc)  → structured disclosure report
"""
from __future__ import annotations

import json
import re
from typing import Any

from config import ANTHROPIC_API_KEY, HAS_LLM, LLM_CAPABLE, OPENAI_API_KEY


# ---------------------------------------------------------------------------
# LLM call
# ---------------------------------------------------------------------------

def _call_llm(prompt: str, *, system: str = "", max_tokens: int = 2000) -> str:
    if not HAS_LLM:
        return ""
    if ANTHROPIC_API_KEY:
        import anthropic
        client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)
        msg = client.messages.create(
            model=LLM_CAPABLE,
            max_tokens=max_tokens,
            system=system or "You are a helpful assistant.",
            messages=[{"role": "user", "content": prompt}],
        )
        return msg.content[0].text if msg.content else ""
    else:
        import openai
        client = openai.OpenAI(api_key=OPENAI_API_KEY)
        resp = client.chat.completions.create(
            model=LLM_CAPABLE,
            max_tokens=max_tokens,
            messages=[
                {"role": "system", "content": system or "You are a helpful assistant."},
                {"role": "user", "content": prompt},
            ],
        )
        return resp.choices[0].message.content or ""


def _safe_json(raw: str) -> Any:
    """Extract and parse JSON from LLM output, tolerating markdown fences."""
    raw = raw.strip()
    # Strip ```json ... ``` fences
    raw = re.sub(r"^```(?:json)?\n?", "", raw)
    raw = re.sub(r"\n?```$", "", raw)
    raw = raw.strip()
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        # Try extracting first [...] or {...} block
        for pattern in (r"\[[\s\S]+\]", r"\{[\s\S]+\}"):
            m = re.search(pattern, raw)
            if m:
                try:
                    return json.loads(m.group())
                except Exception:
                    pass
    return None


# ---------------------------------------------------------------------------
# 1. Probe guide generator
# ---------------------------------------------------------------------------

_PROBE_SYSTEM = """You are a senior web application penetration tester and bug bounty hunter.
You specialise in OWASP Top 10, API security, authentication flaws, IDOR, SSRF, and business logic bugs.
You produce actionable, specific guidance — not generic advice.
Your output must be valid JSON only. No markdown, no explanation outside the JSON."""


def generate_probe_guide(recon: dict) -> list[dict]:
    """
    Given recon data for a program, generate a ranked list of manual probe items.
    Each item: { priority, category, rationale, steps: [str] }
    Returns [] if no LLM is configured.
    """
    if not HAS_LLM:
        return []

    # Summarise tech signals for the prompt
    domains = recon.get("tech_signals", {}).get("domains", [])
    tech_summary_parts = []
    for d in domains:
        headers = d.get("headers", {})
        if headers:
            tech_summary_parts.append(f"  {d['domain']}: {json.dumps(headers)}")
        robots = d.get("robots_disallowed", [])
        if robots:
            tech_summary_parts.append(f"  {d['domain']} robots.txt disallows: {robots[:10]}")
        if d.get("openapi_url"):
            tech_summary_parts.append(f"  {d['domain']} has exposed API docs: {d['openapi_url']}")
    github = recon.get("tech_signals", {}).get("github", {})
    if github.get("languages"):
        tech_summary_parts.append(f"  GitHub languages: {github['languages']}")
    if github.get("repos"):
        tech_summary_parts.append(f"  Public repos: {github['repos'][:5]}")

    disclosures = recon.get("disclosures", [])
    disc_summary = ""
    if disclosures:
        disc_summary = "\n".join(
            f"  - [{d.get('severity','')}] {d.get('title','')} ({d.get('weakness','')})"
            for d in disclosures[:5]
        )

    prompt = f"""Analyse this bug bounty program and generate a prioritised probe guide.

Program: {recon.get('name', 'Unknown')}
Platform: {recon.get('platform', 'unknown')}
Max reward: ${recon.get('max_reward_usd', 0):,.0f}

In-scope assets:
{json.dumps(recon.get('scope_assets', [])[:15], indent=2)}

Out-of-scope:
{json.dumps(recon.get('out_of_scope', [])[:10], indent=2)}

Technology signals detected:
{chr(10).join(tech_summary_parts) or '  None detected'}

Previously disclosed vulnerabilities (public):
{disc_summary or '  None public'}

Generate 5-8 specific, manual probe items. Each must be tailored to THIS program's scope and tech signals — not generic advice.

Return a JSON array of objects, each with:
  "priority"   : "high" | "medium" | "low"
  "category"   : short vulnerability category (e.g. "IDOR", "XSS", "SSRF", "Auth bypass", "SQLi", "Info disclosure")
  "title"      : one-line description of what to test
  "rationale"  : why this is likely given the signals above (2-3 sentences, cite specific signals)
  "steps"      : array of 3-5 numbered plain-English steps the researcher should follow manually

Return ONLY the JSON array. No explanation, no markdown."""

    raw = _call_llm(prompt, system=_PROBE_SYSTEM, max_tokens=2500)
    parsed = _safe_json(raw)
    if isinstance(parsed, list):
        return parsed
    return []


# ---------------------------------------------------------------------------
# 2. Disclosure report drafter
# ---------------------------------------------------------------------------

_REPORT_SYSTEM = """You are an expert bug bounty reporter.
You write clear, professional vulnerability disclosure reports accepted by HackerOne, Bugcrowd, and Intigriti.
Your reports are factual, specific, and follow the platform's expected format.
Output must be valid JSON only. No markdown outside the JSON."""


def draft_report(program: dict, vuln_description: str, probe_item: dict | None = None) -> dict:
    """
    Draft a structured disclosure report from the user's plain-language description.
    Returns a dict with keys: title, severity, cvss_estimate, vuln_type,
    description, impact, poc_steps, affected_asset, fix_recommendation.
    Returns {} if no LLM is configured.
    """
    if not HAS_LLM:
        return {}

    probe_context = ""
    if probe_item:
        probe_context = f"""
The researcher was investigating this probe item:
  Category: {probe_item.get('category', '')}
  Title: {probe_item.get('title', '')}
"""

    prompt = f"""Draft a professional bug bounty disclosure report.

Program: {program.get('name', 'Unknown')} ({program.get('platform', 'unknown')})
In-scope assets: {json.dumps(program.get('scope_assets', [])[:10])}
{probe_context}
Researcher's description of what they found:
\"\"\"{vuln_description}\"\"\"

Write a complete, professional disclosure report.
Return a JSON object with exactly these keys:

  "title"              : concise vulnerability title (e.g. "Stored XSS in profile bio field")
  "severity"           : "Critical" | "High" | "Medium" | "Low" | "Informational"
  "cvss_estimate"      : CVSS v3 score estimate as a string e.g. "7.5 (High)" — reason briefly
  "vuln_type"          : CWE or OWASP category (e.g. "CWE-79: Cross-Site Scripting")
  "description"        : clear technical description of the vulnerability (2-4 paragraphs)
  "impact"             : what an attacker could achieve (1-2 paragraphs, be specific)
  "poc_steps"          : array of numbered strings — exact reproduction steps
  "affected_asset"     : the specific URL, endpoint, or component that is vulnerable
  "fix_recommendation" : concrete remediation advice for the development team (1-2 paragraphs)

Be specific and technical. Do not pad with generic statements.
Return ONLY the JSON object."""

    raw = _call_llm(prompt, system=_REPORT_SYSTEM, max_tokens=2000)
    parsed = _safe_json(raw)
    if isinstance(parsed, dict) and parsed.get("title"):
        return parsed
    return {}


# ---------------------------------------------------------------------------
# Plain-text report formatter (for copy-to-clipboard)
# ---------------------------------------------------------------------------

def format_report_text(report: dict, program_name: str = "") -> str:
    """Convert a report dict to plain text ready to paste into a platform portal."""
    lines = []
    if program_name:
        lines.append(f"Program: {program_name}\n")
    lines.append(f"# {report.get('title', 'Vulnerability Report')}")
    lines.append(f"\n**Severity:** {report.get('severity', 'N/A')}")
    lines.append(f"**CVSS:** {report.get('cvss_estimate', 'N/A')}")
    lines.append(f"**Type:** {report.get('vuln_type', 'N/A')}")
    lines.append(f"**Affected:** {report.get('affected_asset', 'N/A')}")
    lines.append(f"\n## Description\n{report.get('description', '')}")
    lines.append(f"\n## Impact\n{report.get('impact', '')}")
    steps = report.get("poc_steps", [])
    if steps:
        lines.append("\n## Steps to Reproduce")
        for i, step in enumerate(steps, 1):
            lines.append(f"{i}. {step}")
    lines.append(f"\n## Recommended Fix\n{report.get('fix_recommendation', '')}")
    return "\n".join(lines)
