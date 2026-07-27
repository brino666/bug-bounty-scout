"""
main.py — CLI for Bug Bounty Scout.

Commands:
  add-program   Fetch public recon + generate probe guide for a program URL
  analyse       Re-run probe guide generation for an existing program
  dashboard     Show overview of programs and findings
"""
from __future__ import annotations

import json
import logging
import sys

import click
from rich.console import Console
from rich.logging import RichHandler
from rich.table import Table
from rich.panel import Panel

import store
import recon as recon_module
import agents

console = Console()
logging.basicConfig(
    level=logging.INFO,
    format="%(message)s",
    handlers=[RichHandler(console=console, show_path=False)],
)
logger = logging.getLogger("bounty_scout")


@click.group()
def cli() -> None:
    """Bug Bounty Scout — passive recon + probe guide generator."""
    store.init_db()


@cli.command("add-program")
@click.option("--url", required=True, help="Public bug bounty program URL")
def add_program(url: str) -> None:
    """Fetch public recon data and generate a probe guide for a program."""
    if store.program_exists(url):
        console.print(f"[yellow]Program already tracked:[/yellow] {url}")
        console.print("[dim]Use `analyse --url <url>` to regenerate the probe guide.[/dim]")
        return

    platform = recon_module.detect_platform(url)
    console.print(f"\n[cyan]Platform detected:[/cyan] {platform}")

    with console.status("Gathering public program data…"):
        data = recon_module.gather(url)

    console.print(f"[green]✓[/green] Found program: [bold]{data['name']}[/bold]")
    console.print(f"  In-scope assets: {len(data['scope_assets'])}")
    console.print(f"  Max reward: ${data['max_reward_usd']:,.0f}")
    console.print(f"  Disclosed reports: {data['disclosed_count']}")

    probe_guide: list = []
    if agents.HAS_LLM:
        with console.status("Generating probe guide with Claude…"):
            probe_guide = agents.generate_probe_guide(data)
        console.print(f"[green]✓[/green] Generated {len(probe_guide)} probe items")
    else:
        console.print("[yellow]⚠ No LLM key found — probe guide skipped.[/yellow]")

    from datetime import datetime, timezone
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    pid = store.upsert_program(
        platform=data["platform"],
        name=data["name"],
        url=url,
        max_reward_usd=data["max_reward_usd"],
        scope_assets=data["scope_assets"],
        out_of_scope=data["out_of_scope"],
        tech_signals=data["tech_signals"],
        disclosed_count=data["disclosed_count"],
        probe_guide=probe_guide,
        analysed_at=now,
    )

    # Output JSON for the API server to capture
    print(json.dumps({"ok": True, "program_id": pid, "probe_count": len(probe_guide)}))


@cli.command("analyse")
@click.option("--id", "pid", required=True, help="Program ID to re-analyse")
def analyse(pid: str) -> None:
    """Re-run probe guide generation for an existing program."""
    program = store.get_program(pid)
    if not program:
        console.print(f"[red]Program not found:[/red] {pid}")
        sys.exit(1)

    if not agents.HAS_LLM:
        console.print("[red]No LLM key configured.[/red]")
        sys.exit(1)

    with console.status("Generating updated probe guide…"):
        recon_data = {
            "platform": program["platform"],
            "name": program["name"],
            "scope_assets": program["scope_assets"],
            "out_of_scope": program["out_of_scope"],
            "tech_signals": program["tech_signals"],
            "disclosures": [],
        }
        probe_guide = agents.generate_probe_guide(recon_data)

    from datetime import datetime, timezone
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    store.upsert_program(
        platform=program["platform"],
        name=program["name"],
        url=program["url"],
        max_reward_usd=program["max_reward_usd"],
        scope_assets=program["scope_assets"],
        out_of_scope=program["out_of_scope"],
        tech_signals=program["tech_signals"],
        probe_guide=probe_guide,
        analysed_at=now,
    )
    console.print(f"[green]✓[/green] Updated probe guide: {len(probe_guide)} items")
    print(json.dumps({"ok": True, "probe_count": len(probe_guide)}))


@cli.command("draft-report")
@click.option("--finding-id", required=True, help="Finding ID")
def draft_report_cmd(finding_id: str) -> None:
    """Draft a disclosure report for a finding using Claude."""
    finding = store.get_finding(finding_id)
    if not finding:
        console.print(f"[red]Finding not found:[/red] {finding_id}")
        sys.exit(1)
    program = store.get_program(finding["program_id"])
    if not program:
        console.print("[red]Program not found.[/red]")
        sys.exit(1)

    if not agents.HAS_LLM:
        console.print("[red]No LLM key configured.[/red]")
        sys.exit(1)

    with console.status("Drafting report with Claude…"):
        report = agents.draft_report(program, finding["vuln_description"])

    store.update_finding_report(finding_id, report)
    console.print("[green]✓[/green] Report drafted.")
    print(json.dumps({"ok": True, "title": report.get("title", "")}))


@cli.command()
def dashboard() -> None:
    """Show overview of all programs and findings."""
    programs = store.list_programs()
    status_counts = store.findings_by_status()
    total_paid = store.earnings_total()

    console.print(Panel(
        f"[bold]Programs tracked:[/bold] {len(programs)}\n"
        f"[bold]Total paid out:[/bold] ${total_paid:,.2f}",
        title="[bold cyan]Bug Bounty Scout[/bold cyan]",
    ))

    if programs:
        t = Table(title="Programs")
        t.add_column("Platform", style="cyan")
        t.add_column("Name")
        t.add_column("Max $", justify="right")
        t.add_column("Probes", justify="right")
        t.add_column("Added")
        for p in programs:
            t.add_row(
                p["platform"],
                p["name"],
                f"${p['max_reward_usd']:,.0f}",
                str(len(p["probe_guide"])),
                (p["added_at"] or "")[:10],
            )
        console.print(t)

    if status_counts:
        t2 = Table(title="Findings by status")
        t2.add_column("Status")
        t2.add_column("Count", justify="right")
        for status, n in sorted(status_counts.items()):
            t2.add_row(status, str(n))
        console.print(t2)


if __name__ == "__main__":
    cli()
