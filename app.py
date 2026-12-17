from __future__ import annotations

import argparse
import json
import logging
import subprocess
import sys
import threading
import time
from pathlib import Path

from coldmailer.antigravity_brain import plan_initial_email
from coldmailer.config import load_config, load_resumes
from coldmailer.dashboard import start_dashboard_server
from coldmailer.engine import ColdmailerEngine
from coldmailer.sheets_bridge import SheetsBridgeClient
from coldmailer.web_research import prefetch_company_context

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("coldmailer")


def cmd_doctor(config_path: str) -> int:
    print("== Coldmailer Doctor ==")
    cfg = load_config(config_path)
    print(f"[OK] Loaded config: {Path(config_path).resolve()}")

    # 1. Check agy binary
    try:
        res = subprocess.run(
            [cfg.agy.bin, "--version"], capture_output=True, text=True, timeout=10
        )
        if res.returncode == 0:
            print(f"[OK] Antigravity CLI: {cfg.agy.bin} ({res.stdout.strip()})")
        else:
            print(f"[FAIL] Antigravity CLI returned code {res.returncode}: {res.stderr.strip()}")
            return 1
    except Exception as exc:
        print(f"[FAIL] Could not run agy at '{cfg.agy.bin}': {exc}")
        return 1

    # 2. Check resumes
    resumes = load_resumes(cfg, include_pdf_excerpt=False)
    missing = [r for r in resumes if not r.exists()]
    print(f"[OK] Configured resumes: {len(resumes)} ({len(resumes) - len(missing)} PDFs present)")
    for r in missing:
        print(f"  [WARN] Missing PDF file for '{r.id}': {r.file_path}")

    # 3. Check Apps Script bridge
    try:
        client = SheetsBridgeClient(cfg.bridge_url, cfg.bridge_secret)
        health = client.health()
        print(
            f"[OK] Google Sheet Bridge reachable: sheet='{health.get('sheetName')}', "
            f"rows={max(0, int(health.get('lastRow', 1)) - 1)}, "
            f"gmailApiEnabled={health.get('gmailApiEnabled')}"
        )
        if not health.get("gmailApiEnabled"):
            print(
                "  [TIP] Enable Services (+) -> Gmail API in Apps Script for rock-solid same-thread replies."
            )
    except Exception as exc:
        print(f"[FAIL] Google Sheet Bridge check failed: {exc}")
        return 1

    return 0


def cmd_test_think(config_path: str, company: str, email: str, notes: str) -> int:
    cfg = load_config(config_path)
    resumes = load_resumes(cfg, include_pdf_excerpt=cfg.agy.include_pdf_excerpts)
    prefetched_ctx = prefetch_company_context(company) if cfg.agy.enable_web_research else ""
    plan = plan_initial_email(
        company=company,
        recipient_email=email,
        notes=notes,
        resumes=resumes,
        sender_cfg=cfg.sender,
        email_cfg=cfg.email,
        agy_cfg=cfg.agy,
        prefetched_web_context=prefetched_ctx,
    )
    print(
        json.dumps(
            {
                "company": plan.company,
                "likely_roles": plan.likely_roles,
                "chosen_role": plan.chosen_role,
                "chosen_resume_id": plan.chosen_resume_id,
                "recipient_type": plan.recipient_type,
                "recipient_name_known": plan.recipient_name_known,
                "has_verified_company_fact": plan.has_verified_company_fact,
                "company_fact_source": plan.company_fact_source,
                "flags": plan.flags,
                "reasoning": plan.reasoning,
                "subject": plan.subject,
                "body": plan.body,
                "conversation_id": plan.conversation_id,
            },
            indent=2,
        )
    )
    return 0


def cmd_once(config_path: str, dry_run: bool | None) -> int:
    cfg = load_config(config_path)
    engine = ColdmailerEngine(cfg, dry_run_override=dry_run)
    stats = engine.process_once()
    print(json.dumps(stats))
    return 0 if stats["errors"] == 0 else 1


def cmd_run(config_path: str, dry_run: bool | None, no_dashboard: bool) -> int:
    cfg = load_config(config_path)
    engine = ColdmailerEngine(cfg, dry_run_override=dry_run)
    poll_lock = threading.Lock()

    if not no_dashboard:
        start_dashboard_server(cfg, engine, poll_lock, engine.process_once)
        logger.info(
            "Local dashboard running at http://%s:%d",
            cfg.dashboard.host,
            cfg.dashboard.port,
        )

    logger.info(
        "Coldmailer watcher started (poll every %ds, dry_run=%s). Ctrl+C to stop.",
        cfg.poll_interval_seconds,
        engine.dry_run,
    )
    try:
        while True:
            try:
                with poll_lock:
                    stats = engine.process_once()
                if stats["initial_sent"] or stats["followup_sent"] or stats["errors"]:
                    logger.info("Cycle summary: %s", stats)
            except Exception as exc:
                logger.error("Poll cycle error: %s", exc)
            time.sleep(max(2, cfg.poll_interval_seconds))
    except KeyboardInterrupt:
        logger.info("Stopping Coldmailer.")
        return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Coldmailer powered by Antigravity")
    parser.add_argument("--config", default="config.yaml", help="Path to config.yaml")
    sub = parser.add_subparsers(dest="command")

    p_run = sub.add_parser("run", help="Run continuous Sheet watcher + local dashboard")
    p_run.add_argument("--dry-run", action="store_true", default=None, help="Do not send emails")
    p_run.add_argument("--no-dashboard", action="store_true", help="Disable local web UI")

    p_once = sub.add_parser("once", help="Poll Sheet once and exit")
    p_once.add_argument("--dry-run", action="store_true", default=None, help="Do not send emails")

    sub.add_parser("doctor", help="Verify agy CLI, resumes, and Google Sheet bridge")

    p_test = sub.add_parser("test-think", help="Test Antigravity role detection & email drafting locally")
    p_test.add_argument("--company", required=True)
    p_test.add_argument("--email", required=True)
    p_test.add_argument("--notes", default="")

    args = parser.parse_args(argv)
    cmd = args.command or "run"

    if cmd == "doctor":
        return cmd_doctor(args.config)
    if cmd == "test-think":
        return cmd_test_think(args.config, args.company, args.email, args.notes)
    if cmd == "once":
        return cmd_once(args.config, getattr(args, "dry_run", None))
    return cmd_run(
        args.config,
        getattr(args, "dry_run", None),
        getattr(args, "no_dashboard", False),
    )


if __name__ == "__main__":
    sys.exit(main())
