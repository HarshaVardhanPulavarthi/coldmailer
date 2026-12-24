from __future__ import annotations

import logging
import random
import re
import time
from datetime import datetime, timezone
from typing import Any

from .antigravity_brain import (
    AgyError,
    InitialEmailPlan,
    is_careers_or_team_note,
    plan_followup_email,
    plan_initial_email,
    plan_initial_email_batch,
    render_email_html,
    strip_markdown_bold,
)
from .config import AppConfig, ResumeEntry, load_resumes
from .sheets_bridge import BridgeError, SheetsBridgeClient
from .storage import StateStore
from .web_research import prefetch_company_context

logger = logging.getLogger("coldmailer.engine")

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _is_truthy(val: Any) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return val != 0
    s = str(val or "").strip().lower()
    return s in {"true", "yes", "1", "y", "send", "trigger"}


def _human_days_since(iso_ts: str) -> str:
    if not iso_ts:
        return "a few days ago"
    try:
        dt = datetime.fromisoformat(iso_ts.replace("Z", "+00:00"))
        delta = datetime.now(timezone.utc) - dt.astimezone(timezone.utc)
        days = max(0, delta.days)
        if days == 0:
            hours = max(1, int(delta.total_seconds() // 3600))
            return f"{hours} hour(s) ago"
        if days == 1:
            return "1 day ago"
        return f"{days} days ago"
    except Exception:
        return "a few days ago"


class ColdmailerEngine:
    def __init__(self, cfg: AppConfig, dry_run_override: bool | None = None) -> None:
        self.cfg = cfg
        self.dry_run = cfg.email.dry_run if dry_run_override is None else dry_run_override
        self.bridge = SheetsBridgeClient(cfg.bridge_url, cfg.bridge_secret)
        self.store = StateStore(cfg.state_db_path)
        self._sends_this_cycle = 0

    def _pace_before_send(self) -> None:
        if self.dry_run or self._sends_this_cycle <= 0:
            return
        lo = max(0, self.cfg.email.min_send_delay_seconds)
        hi = max(lo, self.cfg.email.max_send_delay_seconds)
        if hi <= 0:
            return
        delay = random.uniform(lo, hi)
        logger.info("Pacing next send: sleeping %.1fs...", delay)
        time.sleep(delay)

    def _find_resume(self, resumes: list[ResumeEntry], resume_id: str) -> ResumeEntry:
        for r in resumes:
            if r.id == resume_id:
                return r
        raise KeyError(f"Resume id '{resume_id}' not found in resumes config")

    def _find_resume_from_cell(self, resumes: list[ResumeEntry], resume_cell: str) -> ResumeEntry:
        match = re.search(r"\(([^)]+)\)\s*$", resume_cell or "")
        if match:
            return self._find_resume(resumes, match.group(1).strip())
        for r in resumes:
            if r.filename == (resume_cell or "").strip() or r.id == (resume_cell or "").strip():
                return r
        raise KeyError(f"Could not resolve resume from cell value '{resume_cell}'")

    def _should_send_approved(self, row: dict[str, Any]) -> bool:
        company = str(row.get("Company Name") or "").strip()
        email = str(row.get("Email") or "").strip()
        status = str(row.get("Status") or "").strip()
        thread_id = str(row.get("Thread ID") or "").strip()
        return bool(company and EMAIL_RE.match(email) and status == "Approved" and not thread_id)

    def _should_draft_or_send_initial(self, row: dict[str, Any]) -> bool:
        company = str(row.get("Company Name") or "").strip()
        email = str(row.get("Email") or "").strip()
        if not company or not EMAIL_RE.match(email):
            return False

        status = str(row.get("Status") or "").strip()
        thread_id = str(row.get("Thread ID") or "").strip()
        if thread_id or status.startswith("Sent") or status.startswith("Follow-up"):
            return False
        if status in {"Thinking...", "Dry-Run Ready", "Draft Ready", "Needs Manual Research", "Needs Review", "Approved"}:
            return False

        if _is_truthy(row.get("Send Initial")) or status == "Queued":
            return True

        if self.cfg.email.auto_process_pending_without_checkbox and status in {"", "Pending"}:
            return True

        return False

    def _should_send_followup(self, row: dict[str, Any]) -> bool:
        company = str(row.get("Company Name") or "").strip()
        email = str(row.get("Email") or "").strip()
        if not company or not EMAIL_RE.match(email):
            return False

        status = str(row.get("Status") or "").strip()
        if status == "Thinking...":
            return False

        return _is_truthy(row.get("Trigger Follow-up")) or status == "Follow-up Queued"

    def process_once(self) -> dict[str, int]:
        stats = {"checked": 0, "drafted": 0, "initial_sent": 0, "followup_sent": 0, "errors": 0}
        self._sends_this_cycle = 0
        resumes = load_resumes(self.cfg, include_pdf_excerpt=self.cfg.agy.include_pdf_excerpts)
        rows = self.bridge.get_rows()
        stats["checked"] = len(rows)

        pending_initial_rows: list[dict[str, Any]] = []
        for row in rows:
            row_index = int(row["rowIndex"])
            if self._should_send_approved(row):
                ok = self._handle_approved_send(row_index, row, resumes)
                if ok:
                    stats["initial_sent"] += 1
                else:
                    stats["errors"] += 1
            elif self._should_draft_or_send_initial(row):
                pending_initial_rows.append(row)
            elif self._should_send_followup(row):
                ok = self._handle_followup(row_index, row, resumes)
                if ok:
                    stats["followup_sent"] += 1
                else:
                    stats["errors"] += 1

        batch_sz = max(1, self.cfg.email.batch_size)
        for i in range(0, len(pending_initial_rows), batch_sz):
            chunk = pending_initial_rows[i : i + batch_sz]
            if len(chunk) == 1:
                row = chunk[0]
                outcome = self._handle_initial(int(row["rowIndex"]), row, resumes)
                if outcome == "sent":
                    stats["initial_sent"] += 1
                elif outcome == "drafted":
                    stats["drafted"] += 1
                else:
                    stats["errors"] += 1
            else:
                outcomes = self._handle_initial_batch(chunk, resumes)
                for outcome in outcomes:
                    if outcome == "sent":
                        stats["initial_sent"] += 1
                    elif outcome == "drafted":
                        stats["drafted"] += 1
                    else:
                        stats["errors"] += 1
        return stats

    def _handle_approved_send(
        self, row_index: int, row: dict[str, Any], resumes: list[ResumeEntry]
    ) -> bool:
        company = str(row.get("Company Name") or "").strip()
        recipient_email = str(row.get("Email") or "").strip()
        subject = str(row.get("Subject") or "").strip()
        body = str(row.get("Last Email Body") or "").strip()
        resume_cell = str(row.get("Resume Used") or "").strip()
        chosen_role = str(row.get("Chosen Role") or "").strip()
        fact_source = str(row.get("Fact Source") or "").strip()
        conv_id = str(row.get("Antigravity Conv ID") or "").strip()

        logger.info("Sending approved initial email for %s (%s) [row %s]", company, recipient_email, row_index)
        try:
            if not subject or not body:
                raise ValueError("Approved row is missing Subject or Last Email Body.")
            resume = self._find_resume_from_cell(resumes, resume_cell)
            if self.dry_run:
                self.bridge.update_row(
                    row_index,
                    {"Send Initial": False, "Status": "Dry-Run Ready", "Error": ""},
                )
                return True

            attachment_b64 = resume.read_base64()
            self._pace_before_send()
            res = self.bridge.send_initial(
                row_index=row_index,
                to=recipient_email,
                subject=subject,
                body=strip_markdown_bold(body),
                html_body=render_email_html(body),
                sender_name=self.cfg.sender.name,
                attachment_name=resume.filename,
                attachment_base64=attachment_b64,
                sheet_fields={
                    "Chosen Role": chosen_role,
                    "Resume Used": f"{resume.filename} ({resume.id})",
                },
            )
            self.store.log_event(
                row_index=row_index,
                company=company,
                recipient_email=recipient_email,
                event_type="initial_sent",
                status="Sent",
                chosen_role=chosen_role,
                resume_used=resume.filename,
                subject=subject,
                body=body,
                company_fact_source=fact_source,
                thread_id=str(res.get("threadId") or ""),
                message_id=str(res.get("messageId") or ""),
                agy_conversation_id=conv_id,
            )
            logger.info("Approved initial email sent to %s (%s)", company, recipient_email)
            self._sends_this_cycle += 1
            return True
        except Exception as exc:
            err_msg = str(exc)
            logger.error("Failed sending approved email for %s [row %s]: %s", company, row_index, err_msg)
            try:
                self.bridge.update_row(
                    row_index,
                    {"Send Initial": False, "Status": "Error", "Error": err_msg[:500]},
                )
            except Exception:
                pass
            self.store.log_event(
                row_index=row_index,
                company=company,
                recipient_email=recipient_email,
                event_type="initial_error",
                status="Error",
                error=err_msg,
            )
            return False

    def _apply_initial_plan(
        self,
        *,
        row_index: int,
        company: str,
        recipient_email: str,
        notes: str,
        plan: InitialEmailPlan,
        resumes: list[ResumeEntry],
    ) -> str:
        resume = self._find_resume(resumes, plan.chosen_resume_id)
        if not self.dry_run and not resume.exists():
            raise FileNotFoundError(
                f"Antigravity selected resume '{resume.id}' ({resume.filename}), "
                f"but file does not exist at {resume.file_path}"
            )

        is_careers = is_careers_or_team_note(notes)
        rec_name_ok = plan.recipient_name_known or is_careers
        flags_list = list(plan.flags)
        if not rec_name_ok and not any("recipient" in f.lower() or "name" in f.lower() for f in flags_list):
            flags_list.append("Recipient name missing")
        if not plan.has_verified_company_fact and not any("company" in f.lower() or "fact" in f.lower() for f in flags_list):
            flags_list.append("Company fact missing")

        flags_note = "; ".join(flags_list)
        needs_review = (
            (self.cfg.email.require_verified_company_fact and not plan.has_verified_company_fact)
            or (self.cfg.email.require_known_recipient_name and not rec_name_ok)
        )

        sheet_fields = {
            "Detected Roles": ", ".join(plan.likely_roles),
            "Chosen Role": plan.chosen_role,
            "Resume Used": f"{resume.filename} ({resume.id})",
            "Fact Source": plan.company_fact_source or "(none found)",
            "Antigravity Conv ID": plan.conversation_id,
        }

        if self.dry_run or self.cfg.email.require_approval_before_send or needs_review:
            if self.dry_run:
                new_status = "Dry-Run Ready"
            elif needs_review:
                new_status = "Needs Manual Research"
            else:
                new_status = "Draft Ready"

            err_summary = flags_note
            if not err_summary and plan.company_fact_source:
                err_summary = f"Fact source: {plan.company_fact_source}"
            elif err_summary and plan.company_fact_source:
                err_summary = f"FLAG: {err_summary} | Source: {plan.company_fact_source}"
            elif err_summary:
                err_summary = f"FLAG: {err_summary}"

            self.bridge.update_row(
                row_index,
                {
                    **sheet_fields,
                    "Send Initial": False,
                    "Status": new_status,
                    "Subject": plan.subject,
                    "Last Email Body": plan.body,
                    "Error": err_summary[:500],
                },
            )
            self.store.log_event(
                row_index=row_index,
                company=company,
                recipient_email=recipient_email,
                event_type="initial_drafted" if not needs_review else "initial_flagged",
                status=new_status,
                chosen_role=plan.chosen_role,
                likely_roles=plan.likely_roles,
                resume_used=resume.filename,
                subject=plan.subject,
                body=plan.body,
                reasoning=plan.reasoning,
                company_fact_source=plan.company_fact_source,
                agy_conversation_id=plan.conversation_id,
                error=flags_note,
            )
            logger.info("Prepared %s for %s -> status=%s", resume.filename, company, new_status)
            return "drafted"

        attachment_b64 = resume.read_base64()
        self._pace_before_send()
        res = self.bridge.send_initial(
            row_index=row_index,
            to=recipient_email,
            subject=plan.subject,
            body=strip_markdown_bold(plan.body),
            html_body=render_email_html(plan.body),
            sender_name=self.cfg.sender.name,
            attachment_name=resume.filename,
            attachment_base64=attachment_b64,
            sheet_fields=sheet_fields,
        )
        self.store.log_event(
            row_index=row_index,
            company=company,
            recipient_email=recipient_email,
            event_type="initial_sent",
            status="Sent",
            chosen_role=plan.chosen_role,
            likely_roles=plan.likely_roles,
            resume_used=resume.filename,
            subject=plan.subject,
            body=plan.body,
            reasoning=plan.reasoning,
            company_fact_source=plan.company_fact_source,
            thread_id=str(res.get("threadId") or ""),
            message_id=str(res.get("messageId") or ""),
            agy_conversation_id=plan.conversation_id,
        )
        logger.info("Initial email sent to %s (%s) with %s", company, recipient_email, resume.filename)
        self._sends_this_cycle += 1
        return "sent"

    def _record_initial_error(
        self, row_index: int, company: str, recipient_email: str, exc: Exception
    ) -> None:
        err_msg = str(exc)
        logger.error("Failed initial email for %s [row %s]: %s", company, row_index, err_msg)
        try:
            self.bridge.update_row(
                row_index,
                {"Send Initial": False, "Status": "Error", "Error": err_msg[:500]},
            )
        except Exception:
            pass
        self.store.log_event(
            row_index=row_index,
            company=company,
            recipient_email=recipient_email,
            event_type="initial_error",
            status="Error",
            error=err_msg,
        )

    def _handle_initial_batch(
        self, rows: list[dict[str, Any]], resumes: list[ResumeEntry]
    ) -> list[str]:
        logger.info("Batch-drafting %d initial rows in 1 agy call", len(rows))
        items: list[dict[str, Any]] = []
        prefetched_by_company: dict[str, str] = {}
        cached_by_company: dict[str, dict[str, Any] | None] = {}

        for row in rows:
            row_index = int(row["rowIndex"])
            company = str(row.get("Company Name") or "").strip()
            recipient_email = str(row.get("Email") or "").strip()
            notes = str(row.get("Notes / Context") or "").strip()
            self.bridge.update_row(row_index, {"Status": "Thinking...", "Error": ""})

            comp_key = company.lower()
            if comp_key not in cached_by_company:
                cached = self.store.get_company_research(company)
                cached_by_company[comp_key] = cached
                if not cached and self.cfg.agy.enable_web_research:
                    prefetched_by_company[comp_key] = prefetch_company_context(company)
                else:
                    prefetched_by_company[comp_key] = ""

            items.append(
                {
                    "row_index": row_index,
                    "company": company,
                    "recipient_email": recipient_email,
                    "notes": notes,
                    "cached_company": cached_by_company[comp_key],
                    "prefetched_web_context": prefetched_by_company[comp_key],
                }
            )

        try:
            plans = plan_initial_email_batch(
                items=items,
                resumes=resumes,
                sender_cfg=self.cfg.sender,
                email_cfg=self.cfg.email,
                agy_cfg=self.cfg.agy,
            )
        except Exception as exc:
            logger.warning("Batch agy call failed (%s); falling back to single-row mode.", exc)
            return [self._handle_initial(int(r["rowIndex"]), r, resumes) for r in rows]

        outcomes: list[str] = []
        for it in items:
            row_index = int(it["row_index"])
            company = str(it["company"])
            recipient_email = str(it["recipient_email"])
            notes = str(it["notes"])
            plan = plans.get(row_index)
            if not plan:
                outcomes.append("error")
                self._record_initial_error(
                    row_index, company, recipient_email, AgyError("Batch response omitted this row_index")
                )
                continue
            if not it["cached_company"] and plan.has_verified_company_fact and plan.company_fact_source:
                self.store.save_company_research(
                    company=company,
                    likely_roles=plan.likely_roles,
                    fact_summary=plan.company_fact_summary or plan.reasoning,
                    fact_source=plan.company_fact_source,
                )
            try:
                outcomes.append(
                    self._apply_initial_plan(
                        row_index=row_index,
                        company=company,
                        recipient_email=recipient_email,
                        notes=notes,
                        plan=plan,
                        resumes=resumes,
                    )
                )
            except Exception as exc:
                self._record_initial_error(row_index, company, recipient_email, exc)
                outcomes.append("error")
        return outcomes

    def _handle_initial(
        self, row_index: int, row: dict[str, Any], resumes: list[ResumeEntry]
    ) -> str:
        company = str(row.get("Company Name") or "").strip()
        recipient_email = str(row.get("Email") or "").strip()
        notes = str(row.get("Notes / Context") or "").strip()
        logger.info("Drafting initial outreach for %s (%s) [row %s]", company, recipient_email, row_index)

        try:
            self.bridge.update_row(row_index, {"Status": "Thinking...", "Error": ""})
            cached_company = self.store.get_company_research(company)
            prefetched_ctx = ""
            if not cached_company and self.cfg.agy.enable_web_research:
                prefetched_ctx = prefetch_company_context(company)
            plan = plan_initial_email(
                company=company,
                recipient_email=recipient_email,
                notes=notes,
                resumes=resumes,
                sender_cfg=self.cfg.sender,
                email_cfg=self.cfg.email,
                agy_cfg=self.cfg.agy,
                cached_company=cached_company,
                prefetched_web_context=prefetched_ctx,
            )
            if not cached_company and plan.has_verified_company_fact and plan.company_fact_source:
                self.store.save_company_research(
                    company=company,
                    likely_roles=plan.likely_roles,
                    fact_summary=plan.company_fact_summary or plan.reasoning,
                    fact_source=plan.company_fact_source,
                )
            return self._apply_initial_plan(
                row_index=row_index,
                company=company,
                recipient_email=recipient_email,
                notes=notes,
                plan=plan,
                resumes=resumes,
            )

        except (AgyError, BridgeError, FileNotFoundError, KeyError, Exception) as exc:
            self._record_initial_error(row_index, company, recipient_email, exc)
            return "error"

    def _handle_followup(
        self, row_index: int, row: dict[str, Any], resumes: list[ResumeEntry]
    ) -> bool:
        company = str(row.get("Company Name") or "").strip()
        recipient_email = str(row.get("Email") or "").strip()
        notes = str(row.get("Notes / Context") or "").strip()
        chosen_role = str(row.get("Chosen Role") or "").strip()
        resume_used = str(row.get("Resume Used") or "").strip()
        subject = str(row.get("Subject") or "").strip()
        previous_body = str(row.get("Last Email Body") or "").strip()
        thread_id = str(row.get("Thread ID") or "").strip()
        message_id = str(row.get("Message ID") or "").strip()
        last_sent_at = str(row.get("Last Sent At") or "").strip()

        try:
            prev_count = int(row.get("Follow-up Count") or 0)
        except (TypeError, ValueError):
            prev_count = 0
        next_count = prev_count + 1

        logger.info("Processing Follow-up #%d for %s (%s) [row %s]", next_count, company, recipient_email, row_index)

        try:
            if not subject or not previous_body:
                raise ValueError("Cannot follow up before an initial email (missing Subject or Last Email Body).")

            self.bridge.update_row(row_index, {"Status": "Thinking...", "Error": ""})
            plan = plan_followup_email(
                company=company,
                recipient_email=recipient_email,
                notes=notes,
                chosen_role=chosen_role,
                resume_used=resume_used,
                original_subject=subject,
                previous_body=previous_body,
                followup_number=next_count,
                days_since_last=_human_days_since(last_sent_at),
                sender_cfg=self.cfg.sender,
                email_cfg=self.cfg.email,
                agy_cfg=self.cfg.agy,
            )

            attachment_name = ""
            attachment_b64 = ""
            if self.cfg.email.attach_resume_on_followup and resume_used:
                try:
                    r_entry = self._find_resume_from_cell(resumes, resume_used)
                    if r_entry.exists():
                        attachment_name = r_entry.filename
                        attachment_b64 = r_entry.read_base64()
                except Exception:
                    pass

            sheet_fields = {"Antigravity Conv ID": plan.conversation_id}

            if self.dry_run:
                self.bridge.update_row(
                    row_index,
                    {
                        **sheet_fields,
                        "Trigger Follow-up": False,
                        "Status": f"Dry-Run Follow-up #{next_count}",
                        "Last Email Body": plan.body,
                        "Error": "",
                    },
                )
                self.store.log_event(
                    row_index=row_index,
                    company=company,
                    recipient_email=recipient_email,
                    event_type=f"followup_{next_count}_dry_run",
                    status="Dry-Run Ready",
                    chosen_role=chosen_role,
                    resume_used=resume_used,
                    subject=f"Re: {subject}",
                    body=plan.body,
                    reasoning=plan.angle_summary,
                    thread_id=thread_id,
                    agy_conversation_id=plan.conversation_id,
                )
                return True

            self._pace_before_send()
            res = self.bridge.send_followup(
                row_index=row_index,
                to=recipient_email,
                subject=subject,
                body=strip_markdown_bold(plan.body),
                html_body=render_email_html(plan.body),
                sender_name=self.cfg.sender.name,
                thread_id=thread_id,
                message_id=message_id,
                followup_count=next_count,
                attachment_name=attachment_name,
                attachment_base64=attachment_b64,
                sheet_fields=sheet_fields,
            )
            self.store.log_event(
                row_index=row_index,
                company=company,
                recipient_email=recipient_email,
                event_type=f"followup_{next_count}_sent",
                status=f"Follow-up #{next_count} Sent",
                chosen_role=chosen_role,
                resume_used=resume_used,
                subject=f"Re: {subject}",
                body=plan.body,
                reasoning=plan.angle_summary,
                thread_id=str(res.get("threadId") or thread_id),
                message_id=str(res.get("messageId") or message_id),
                agy_conversation_id=plan.conversation_id,
            )
            logger.info("Follow-up #%d sent to %s (%s)", next_count, company, recipient_email)
            self._sends_this_cycle += 1
            return True

        except Exception as exc:
            err_msg = str(exc)
            logger.error("Failed follow-up for %s [row %s]: %s", company, row_index, err_msg)
            try:
                self.bridge.update_row(
                    row_index,
                    {"Trigger Follow-up": False, "Status": "Error", "Error": err_msg[:500]},
                )
            except Exception:
                pass
            self.store.log_event(
                row_index=row_index,
                company=company,
                recipient_email=recipient_email,
                event_type="followup_error",
                status="Error",
                error=err_msg,
            )
            return False
