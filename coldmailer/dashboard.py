from __future__ import annotations

import html
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable
from urllib.parse import parse_qs

from .config import AppConfig, load_resumes
from .engine import ColdmailerEngine


def _render_dashboard_html(
    *,
    rows: list[dict],
    events: list[dict],
    resumes_info: list[dict],
    dry_run: bool,
    bridge_error: str = "",
    last_poll_msg: str = "",
) -> str:
    row_trs = []
    for r in rows:
        idx = int(r.get("rowIndex", 0))
        company = html.escape(str(r.get("Company Name") or ""))
        email = html.escape(str(r.get("Email") or ""))
        status = html.escape(str(r.get("Status") or "Pending"))
        roles = html.escape(str(r.get("Detected Roles") or ""))
        chosen = html.escape(str(r.get("Chosen Role") or ""))
        resume = html.escape(str(r.get("Resume Used") or ""))
        fcount = html.escape(str(r.get("Follow-up Count") or "0"))
        err = html.escape(str(r.get("Error") or ""))
        has_sent = bool(r.get("Thread ID")) or status.startswith("Sent") or status.startswith("Follow-up")
        is_draft_ready = status in {"Draft Ready", "Needs Manual Research", "Needs Review", "Dry-Run Ready"}
        fact_src = html.escape(str(r.get("Fact Source") or ""))
        subj = html.escape(str(r.get("Subject") or ""))
        body_preview_html = re.sub(
            r"\*\*(.+?)\*\*",
            r"<strong>\1</strong>",
            html.escape(str(r.get("Last Email Body") or "")),
        )
        body_preview_html = re.sub(
            r"LinkedIn:\s*(https?://[^\s<]+)",
            r'<a href="\1" target="_blank" style="display:inline-block;width:18px;height:18px;line-height:18px;text-align:center;background:#0A66C2;color:#fff;border-radius:3px;font-weight:700;font-size:11px;text-decoration:none;">in</a>',
            body_preview_html,
        )
        btn_draft = (
            f'<form method="post" action="/action/queue_initial" style="display:inline">'
            f'<input type="hidden" name="row_index" value="{idx}">'
            f'<button type="submit">{"Re-draft" if is_draft_ready else "Draft / Send"}</button></form>'
            if not has_sent
            else ""
        )
        btn_approve = (
            f'<form method="post" action="/action/approve_send" style="display:inline">'
            f'<input type="hidden" name="row_index" value="{idx}">'
            f'<button type="submit" class="approve">Approve & Send</button></form>'
            if is_draft_ready
            else ""
        )
        btn_followup = (
            f'<form method="post" action="/action/queue_followup" style="display:inline">'
            f'<input type="hidden" name="row_index" value="{idx}">'
            f'<button type="submit" class="sec">Follow-up</button></form>'
            if has_sent
            else ""
        )
        preview_html = (
            f"<details open><summary><b>{subj}</b></summary>"
            f"{'<div><small>Fact source: ' + fact_src + '</small></div>' if fact_src else ''}"
            f"<pre>{body_preview_html}</pre></details>"
            if subj or body_preview_html
            else ""
        )
        row_trs.append(
            f"<tr><td>{idx}</td><td><b>{company}</b><br><small>{email}</small></td>"
            f"<td><span class='badge'>{status}</span>{'<div class=err>' + err + '</div>' if err else ''}{preview_html}</td>"
            f"<td>{roles or '-'}</td><td>{chosen or '-'}</td><td>{resume or '-'}</td>"
            f"<td>{fcount}</td><td>{btn_approve} {btn_draft} {btn_followup}</td></tr>"
        )

    event_cards = []
    for ev in events[:20]:
        event_cards.append(
            f"<div class='card'>"
            f"<div class='meta'><b>{html.escape(ev['company'])}</b> · {html.escape(ev['event_type'])} · "
            f"<span>{html.escape(ev['created_at'][:19].replace('T', ' '))} UTC</span></div>"
            f"<div><b>Role:</b> {html.escape(ev.get('chosen_role') or '-')} | "
            f"<b>Resume:</b> {html.escape(ev.get('resume_used') or '-')}</div>"
            f"<div><b>Reasoning:</b> {html.escape(ev.get('reasoning') or '-')}</div>"
            f"<div><b>Fact Source:</b> {html.escape(ev.get('company_fact_source') or '-')}</div>"
            f"<div><b>Subject:</b> {html.escape(ev.get('subject') or '-')}</div>"
            f"<pre>{html.escape(ev.get('body') or ev.get('error') or '')}</pre>"
            f"</div>"
        )

    resume_pills = "".join(
        f"<li><b>{html.escape(ri['id'])}</b> ({html.escape(ri['filename'])}) — "
        f"{'OK' if ri['exists'] else '<span class=err>MISSING FILE</span>'} "
        f"<small>[{html.escape(', '.join(ri['target_roles']))}]</small></li>"
        for ri in resumes_info
    )

    banner = f"<div class='banner err'>Bridge Error: {html.escape(bridge_error)}</div>" if bridge_error else ""
    poll_banner = f"<div class='banner ok'>{html.escape(last_poll_msg)}</div>" if last_poll_msg else ""

    return f"""<!doctype html>
<html>
<head>
  <meta charset="utf-8">
  <title>Coldmailer (Antigravity)</title>
  <style>
    body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif; margin: 24px; background: #0f172a; color: #e2e8f0; }}
    h1, h2 {{ margin: 0 0 12px; }}
    .top {{ display: flex; justify-content: space-between; align-items: center; margin-bottom: 18px; }}
    button {{ background: #2563eb; color: #fff; border: 0; padding: 7px 12px; border-radius: 6px; cursor: pointer; font-weight: 600; }}
    button.sec {{ background: #0d9488; }}
    button.approve {{ background: #16a34a; margin-bottom: 6px; }}
    table {{ width: 100%; border-collapse: collapse; background: #1e293b; border-radius: 8px; overflow: hidden; margin-bottom: 24px; }}
    th, td {{ padding: 10px 12px; border-bottom: 1px solid #334155; text-align: left; vertical-align: top; font-size: 13px; }}
    th {{ background: #0b1220; color: #94a3b8; text-transform: uppercase; font-size: 11px; }}
    .badge {{ background: #334155; padding: 3px 8px; border-radius: 999px; font-size: 12px; }}
    .err {{ color: #fca5a5; font-size: 12px; margin-top: 4px; }}
    .banner {{ padding: 10px 14px; border-radius: 8px; margin-bottom: 14px; background: #1e293b; border: 1px solid #334155; }}
    .banner.ok {{ border-color: #0d9488; color: #5eead4; }}
    .banner.err {{ border-color: #ef4444; }}
    .card {{ background: #1e293b; border: 1px solid #334155; border-radius: 8px; padding: 12px; margin-bottom: 12px; font-size: 13px; }}
    .meta {{ color: #93c5fd; margin-bottom: 6px; }}
    pre {{ white-space: pre-wrap; background: #0b1220; padding: 10px; border-radius: 6px; font-family: inherit; margin: 8px 0 0; }}
    small {{ color: #94a3b8; }}
  </style>
</head>
<body>
  <div class="top">
    <div>
      <h1>Coldmailer · Powered by Antigravity</h1>
      <small>Mode: {'DRY RUN (no emails sent)' if dry_run else 'LIVE SEND'} · Auto-polling Google Sheet</small>
    </div>
    <div>
      <form method="post" action="/action/poll_now" style="display:inline">
        <button type="submit">Poll & Process Now</button>
      </form>
      <a href="/" style="color:#93c5fd;margin-left:12px;">Refresh</a>
    </div>
  </div>
  {banner}{poll_banner}
  <h2>Google Sheet Rows</h2>
  <table>
    <thead>
      <tr><th>Row</th><th>Company / Email</th><th>Status</th><th>Detected Roles</th><th>Chosen Role</th><th>Resume</th><th>Follow-ups</th><th>Actions</th></tr>
    </thead>
    <tbody>
      {''.join(row_trs) or '<tr><td colspan="8">No rows found in Sheet yet.</td></tr>'}
    </tbody>
  </table>
  <h2>Configured Resumes</h2>
  <ul>{resume_pills}</ul>
  <h2>Recent Antigravity Decisions & Emails</h2>
  {''.join(event_cards) or '<p>No outreach events logged yet.</p>'}
</body>
</html>"""


def start_dashboard_server(
    cfg: AppConfig,
    engine: ColdmailerEngine,
    poll_lock: threading.Lock,
    trigger_poll_fn: Callable[[], dict[str, int]],
) -> ThreadingHTTPServer:
    last_msg = {"text": ""}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

        def _redirect_home(self) -> None:
            self.send_response(303)
            self.send_header("Location", "/")
            self.end_headers()

        def do_GET(self) -> None:
            if self.path == "/api/status":
                events = engine.store.recent_events(30)
                payload = json.dumps({"ok": True, "events": events}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(payload)
                return

            rows = []
            bridge_err = ""
            try:
                rows = engine.bridge.get_rows()
            except Exception as exc:
                bridge_err = str(exc)

            resumes_info = []
            try:
                for r in load_resumes(cfg, include_pdf_excerpt=False):
                    resumes_info.append(
                        {
                            "id": r.id,
                            "filename": r.filename,
                            "target_roles": r.target_roles,
                            "exists": r.exists(),
                        }
                    )
            except Exception as exc:
                bridge_err = f"{bridge_err} | Resumes: {exc}".strip(" |")

            body = _render_dashboard_html(
                rows=rows,
                events=engine.store.recent_events(20),
                resumes_info=resumes_info,
                dry_run=engine.dry_run,
                bridge_error=bridge_err,
                last_poll_msg=last_msg["text"],
            ).encode("utf-8")
            last_msg["text"] = ""
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length") or "0")
            raw = self.rfile.read(length).decode("utf-8") if length else ""
            form = parse_qs(raw)

            if self.path == "/action/poll_now":
                with poll_lock:
                    stats = trigger_poll_fn()
                last_msg["text"] = (
                    f"Polled {stats['checked']} rows: "
                    f"{stats.get('drafted', 0)} drafted, {stats['initial_sent']} initial sent, "
                    f"{stats['followup_sent']} follow-up, {stats['errors']} errors."
                )
                self._redirect_home()
                return

            if self.path in {"/action/queue_initial", "/action/approve_send", "/action/queue_followup"}:
                row_index = int((form.get("row_index") or ["0"])[0])
                if row_index >= 2:
                    if self.path == "/action/queue_initial":
                        engine.bridge.update_row(
                            row_index, {"Send Initial": True, "Status": "Queued"}
                        )
                    elif self.path == "/action/approve_send":
                        engine.bridge.update_row(
                            row_index, {"Status": "Approved"}
                        )
                    else:
                        engine.bridge.update_row(
                            row_index,
                            {"Trigger Follow-up": True, "Status": "Follow-up Queued"},
                        )
                    with poll_lock:
                        stats = trigger_poll_fn()
                    last_msg["text"] = (
                        f"Processed row {row_index}: {stats.get('drafted', 0)} drafted, "
                        f"{stats['initial_sent']} initial sent, {stats['followup_sent']} follow-up, {stats['errors']} errors."
                    )
                self._redirect_home()
                return

            self.send_response(404)
            self.end_headers()

    server = ThreadingHTTPServer((cfg.dashboard.host, cfg.dashboard.port), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server
