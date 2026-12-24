from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from coldmailer.antigravity_brain import (
    derive_greeting_and_name_known,
    is_careers_or_team_note,
    is_diversity_hiring_note,
    plan_followup_email,
    plan_initial_email,
    render_email_html,
    strip_markdown_bold,
)
from coldmailer.config import AgyConfig, AppConfig, EmailConfig, ResumeEntry, SenderConfig, load_config, load_resumes
from coldmailer.engine import ColdmailerEngine


def _make_sample_resumes(tmp_path: Path) -> list[ResumeEntry]:
    resumes_dir = tmp_path / "resumes"
    resumes_dir.mkdir(parents=True, exist_ok=True)
    entries = []
    for idx, (rid, role) in enumerate(
        [
            ("sde_backend", "SDE"),
            ("ml_engineer", "ML"),
            ("agentic_ai", "Agentic AI"),
            ("quant_research", "Quant"),
        ],
        start=1,
    ):
        pdf = resumes_dir / f"r{idx}.pdf"
        pdf.write_bytes(b"%PDF-1.4 dummy")
        entries.append(
            ResumeEntry(
                id=rid,
                filename=pdf.name,
                target_roles=[role],
                summary=f"Summary for {role}",
                file_path=pdf,
            )
        )
    return entries


def test_load_config_and_resumes(tmp_path: Path) -> None:
    resumes_dir = tmp_path / "resumes"
    resumes_dir.mkdir()
    (resumes_dir / "a.pdf").write_bytes(b"%PDF-1.4 test")

    (tmp_path / "resumes.yaml").write_text(
        """
resumes:
  - id: agentic_ai
    filename: a.pdf
    target_roles: [Agentic AI, AI]
    summary: Built multi-agent tools
""",
        encoding="utf-8",
    )
    (tmp_path / "config.yaml").write_text(
        """
bridge_url: "https://script.google.com/macros/s/test/exec"
bridge_secret: "secret123"
sender:
  name: "Harsha"
email:
  dry_run: true
""",
        encoding="utf-8",
    )
    cfg = load_config(tmp_path / "config.yaml")
    resumes = load_resumes(cfg, include_pdf_excerpt=False)
    assert cfg.sender.name == "Harsha"
    assert cfg.email.dry_run is True
    assert len(resumes) == 1
    assert resumes[0].id == "agentic_ai"
    assert resumes[0].exists()


def test_plan_initial_and_followup_invokes_agy(tmp_path: Path) -> None:
    resumes = _make_sample_resumes(tmp_path)
    agy_resp_initial = {
        "conversation_id": "conv-1",
        "status": "SUCCESS",
        "structured_output": {
            "likely_roles": ["SDE", "AI", "Agentic AI"],
            "chosen_role": "Agentic AI",
            "chosen_resume_id": "agentic_ai",
            "reasoning": "Company focuses on autonomous coding agents.",
            "subject": "IIT Hyderabad '26 grad - Agentic AI Engineer",
            "body": "Hi Team,\n\nI noticed your work on coding agents...",
        },
    }
    agy_resp_followup = {
        "conversation_id": "conv-2",
        "status": "SUCCESS",
        "structured_output": {
            "body": "Hi Team,\n\nFollowing up briefly on my note below...",
            "angle_summary": "Polite 5-day bump highlighting agent orchestration project.",
        },
    }

    with patch("coldmailer.antigravity_brain.subprocess.run") as mock_run:
        mock_run.return_value = MagicMock(
            returncode=0, stdout=json.dumps(agy_resp_initial), stderr=""
        )
        plan = plan_initial_email(
            company="Cursor",
            recipient_email="jobs@cursor.com",
            notes="",
            resumes=resumes,
            sender_cfg=SenderConfig(name="Harsha"),
            email_cfg=EmailConfig(),
            agy_cfg=AgyConfig(bin="/usr/bin/agy"),
        )
        assert plan.chosen_resume_id == "agentic_ai"
        assert plan.conversation_id == "conv-1"
        called_cmd = mock_run.call_args[0][0]
        assert called_cmd[0] == "/usr/bin/agy"
        assert "--json-schema" in called_cmd

        mock_run.return_value = MagicMock(
            returncode=0, stdout=json.dumps(agy_resp_followup), stderr=""
        )
        fplan = plan_followup_email(
            company="Cursor",
            recipient_email="jobs@cursor.com",
            notes="",
            chosen_role=plan.chosen_role,
            resume_used="r3.pdf",
            original_subject=plan.subject,
            previous_body=plan.body,
            followup_number=1,
            days_since_last="5 days ago",
            sender_cfg=SenderConfig(name="Harsha"),
            email_cfg=EmailConfig(),
            agy_cfg=AgyConfig(bin="/usr/bin/agy"),
        )
        assert "Following up" in fplan.body
        assert fplan.conversation_id == "conv-2"


def test_engine_processes_initial_and_followup(tmp_path: Path) -> None:
    resumes = _make_sample_resumes(tmp_path)
    (tmp_path / "resumes.yaml").write_text(
        "\n".join(
            [
                "resumes:",
                *[
                    f"  - id: {r.id}\n    filename: {r.filename}\n    target_roles: {r.target_roles}\n    summary: {r.summary}"
                    for r in resumes
                ],
            ]
        ),
        encoding="utf-8",
    )
    cfg = AppConfig(
        bridge_url="https://script.google.com/macros/s/demo/exec",
        bridge_secret="sec",
        resumes_dir=tmp_path / "resumes",
        resumes_config_path=tmp_path / "resumes.yaml",
        state_db_path=tmp_path / "data" / "test.db",
        sender=SenderConfig(name="Harsha"),
    )

    with patch("coldmailer.engine.SheetsBridgeClient") as MockBridge, patch(
        "coldmailer.engine.prefetch_company_context", return_value=""
    ), patch(
        "coldmailer.engine.plan_initial_email"
    ) as mock_init, patch("coldmailer.engine.plan_followup_email") as mock_follow:
        bridge = MockBridge.return_value
        bridge.get_rows.return_value = [
            {
                "rowIndex": 2,
                "Company Name": "Jane Street",
                "Email": "grad@janestreet.com",
                "Send Initial": True,
                "Trigger Follow-up": False,
                "Status": "Queued",
                "Thread ID": "",
            },
            {
                "rowIndex": 3,
                "Company Name": "Anthropic",
                "Email": "careers@anthropic.com",
                "Send Initial": False,
                "Trigger Follow-up": True,
                "Status": "Follow-up Queued",
                "Chosen Role": "Agentic AI",
                "Resume Used": "r3.pdf (agentic_ai)",
                "Subject": "Hello Anthropic",
                "Last Email Body": "Original email body",
                "Follow-up Count": 0,
                "Thread ID": "thr_123",
                "Message ID": "<msg1@gmail.com>",
                "Last Sent At": "2026-12-01T10:00:00Z",
            },
        ]
        mock_init.return_value = MagicMock(
            likely_roles=["Quant", "SDE"],
            chosen_role="Quant",
            chosen_resume_id="quant_research",
            reasoning="Quant trading firm",
            subject="IITH Grad - Quant",
            body="Hi Jane Street...",
            conversation_id="c-init",
            company_fact_source="https://janestreet.com/tech",
            company_fact_summary="Jane Street uses state machine replication in OCaml.",
            recipient_type="recruiter",
            has_verified_company_fact=True,
            recipient_name_known=False,
            flags=["Recipient name unknown"],
        )
        bridge.send_initial.return_value = {"ok": True, "threadId": "thr_999", "messageId": "<m999>"}

        mock_follow.return_value = MagicMock(
            body="Hi Anthropic, gentle bump...",
            angle_summary="Bump",
            conversation_id="c-follow",
        )
        bridge.send_followup.return_value = {"ok": True, "threadId": "thr_123", "messageId": "<m124>"}

        engine = ColdmailerEngine(cfg)
        stats = engine.process_once()

        assert stats == {"checked": 2, "drafted": 0, "initial_sent": 1, "followup_sent": 1, "errors": 0}
        bridge.send_initial.assert_called_once()
        assert bridge.send_initial.call_args.kwargs["attachment_name"] == "r4.pdf"
        bridge.send_followup.assert_called_once()
        assert bridge.send_followup.call_args.kwargs["thread_id"] == "thr_123"
        assert bridge.send_followup.call_args.kwargs["followup_count"] == 1


def test_engine_approval_and_flagging(tmp_path: Path) -> None:
    resumes = _make_sample_resumes(tmp_path)
    (tmp_path / "resumes.yaml").write_text(
        "\n".join(
            [
                "resumes:",
                *[
                    f"  - id: {r.id}\n    filename: {r.filename}\n    target_roles: {r.target_roles}\n    summary: {r.summary}"
                    for r in resumes
                ],
            ]
        ),
        encoding="utf-8",
    )
    cfg = AppConfig(
        bridge_url="https://script.google.com/macros/s/demo/exec",
        bridge_secret="sec",
        resumes_dir=tmp_path / "resumes",
        resumes_config_path=tmp_path / "resumes.yaml",
        state_db_path=tmp_path / "data" / "test2.db",
        sender=SenderConfig(name="Ramidi Chinmayee"),
        email=EmailConfig(
            require_approval_before_send=True,
            require_verified_company_fact=True,
            require_known_recipient_name=True,
        ),
    )

    with patch("coldmailer.engine.SheetsBridgeClient") as MockBridge, patch(
        "coldmailer.engine.prefetch_company_context", return_value=""
    ), patch(
        "coldmailer.engine.plan_initial_email"
    ) as mock_init:
        bridge = MockBridge.return_value
        # Cycle 1: missing recipient name -> Needs Review; valid draft -> Draft Ready; never sends yet
        bridge.get_rows.return_value = [
            {
                "rowIndex": 2,
                "Company Name": "Acme",
                "Email": "careers@acme.com",
                "Send Initial": True,
                "Status": "Queued",
                "Thread ID": "",
            },
            {
                "rowIndex": 3,
                "Company Name": "Stripe",
                "Email": "priya@stripe.com",
                "Send Initial": True,
                "Status": "Queued",
                "Thread ID": "",
            },
        ]
        mock_init.side_effect = [
            MagicMock(
                likely_roles=["SDE"],
                chosen_role="SDE",
                chosen_resume_id="sde_backend",
                reasoning="SDE fit",
                subject="Seeking SDE role: 2027 grad, IITH",
                body="Hi Team...",
                conversation_id="c1",
                company_fact_source="https://acme.com",
                company_fact_summary="Acme runs a distributed build system.",
                recipient_type="recruiter",
                has_verified_company_fact=True,
                recipient_name_known=False,
                flags=["Recipient name missing"],
            ),
            MagicMock(
                likely_roles=["SDE"],
                chosen_role="SDE",
                chosen_resume_id="sde_backend",
                reasoning="SDE fit",
                subject="Seeking SDE role: 2027 grad, Morgan Stanley intern",
                body="Hi Priya...",
                conversation_id="c2",
                company_fact_source="https://stripe.dev",
                company_fact_summary="Stripe built Ledger for immutable money movement.",
                recipient_type="recruiter",
                has_verified_company_fact=True,
                recipient_name_known=True,
                flags=[],
            ),
        ]

        engine = ColdmailerEngine(cfg)
        stats1 = engine.process_once()
        assert stats1 == {"checked": 2, "drafted": 2, "initial_sent": 0, "followup_sent": 0, "errors": 0}
        bridge.send_initial.assert_not_called()
        statuses = [c.args[1]["Status"] for c in bridge.update_row.call_args_list if "Status" in c.args[1]]
        assert "Needs Manual Research" in statuses
        assert "Draft Ready" in statuses

        # Cycle 2: row 3 approved -> sends HTML + plain text immediately without re-running agy
        bridge.get_rows.return_value = [
            {
                "rowIndex": 3,
                "Company Name": "Stripe",
                "Email": "priya@stripe.com",
                "Status": "Approved",
                "Chosen Role": "SDE",
                "Resume Used": "r1.pdf (sde_backend)",
                "Subject": "Seeking SDE role: 2027 grad, Morgan Stanley intern",
                "Last Email Body": "Hi Priya,\n\n- Point 1\n\n**Open for: SDE / AI Engineer Roles**",
                "Fact Source": "https://stripe.dev",
                "Thread ID": "",
            }
        ]
        bridge.send_initial.return_value = {"ok": True, "threadId": "thr_s1", "messageId": "<ms1>"}
        stats2 = engine.process_once()
        assert stats2 == {"checked": 1, "drafted": 0, "initial_sent": 1, "followup_sent": 0, "errors": 0}
        bridge.send_initial.assert_called_once()
        assert bridge.send_initial.call_args.kwargs["attachment_name"] == "r1.pdf"
        assert "**" not in bridge.send_initial.call_args.kwargs["body"]
        assert "<strong>Open for: SDE / AI Engineer Roles</strong>" in bridge.send_initial.call_args.kwargs["html_body"]


def test_render_email_html_and_strip_bold() -> None:
    raw = "Hi Alex,\n\n- Bullet one\n\n**Open for: AI Engineer / FDE Roles**\n\nLinkedIn: https://www.linkedin.com/in/chinmayee-ramidi"
    assert strip_markdown_bold(raw) == (
        "Hi Alex,\n\n- Bullet one\n\nOpen for: AI Engineer / FDE Roles\n\n"
        "LinkedIn: https://www.linkedin.com/in/chinmayee-ramidi"
    )
    rendered = render_email_html(raw)
    assert "<ul>" in rendered or "<ul " in rendered
    assert "<li>" in rendered or "<li " in rendered
    assert "<strong>Open for: AI Engineer / FDE Roles</strong>" in rendered
    assert 'href="https://www.linkedin.com/in/chinmayee-ramidi"' in rendered
    assert "LinkedIn: <a href=" in rendered


def test_careers_note_greeting_detection() -> None:
    assert is_careers_or_team_note("careers mail") is True
    assert is_careers_or_team_note("careers maik") is True
    assert is_careers_or_team_note("jobs email") is True
    assert is_careers_or_team_note("Sarah Kim, Recruiter") is False


def test_diversity_hiring_note_detection() -> None:
    assert is_diversity_hiring_note("Anita Rao, Diversity hiring lead") is True
    assert is_diversity_hiring_note("Women in Tech recruiting") is True
    assert is_diversity_hiring_note("Engineering Manager") is False


def test_derive_greeting_prevents_batch_bleed() -> None:
    assert derive_greeting_and_name_known("Confluent", "priya.nair@confluent.io", "Priya Nair, University Recruiter. Live Job ID: REQ-4821") == ("Hi Priya,", True)
    assert derive_greeting_and_name_known("Stripe", "india-grad@stripe.com", "careers mail") == ("Hi Stripe Team,", True)
    assert derive_greeting_and_name_known("ClickHouse", "hiring@clickhouse.com", "Engineering hiring contact") == ("Hi [Recipient First Name],", False)


def test_engine_batch_same_company_once(tmp_path: Path) -> None:
    resumes = _make_sample_resumes(tmp_path)
    (tmp_path / "resumes.yaml").write_text(
        "\n".join(
            [
                "resumes:",
                *[
                    f"  - id: {r.id}\n    filename: {r.filename}\n    target_roles: {r.target_roles}\n    summary: {r.summary}"
                    for r in resumes
                ],
            ]
        ),
        encoding="utf-8",
    )
    cfg = AppConfig(
        bridge_url="https://script.google.com/macros/s/demo/exec",
        bridge_secret="sec",
        resumes_dir=tmp_path / "resumes",
        resumes_config_path=tmp_path / "resumes.yaml",
        state_db_path=tmp_path / "data" / "batch.db",
        sender=SenderConfig(name="Ramidi Chinmayee"),
        email=EmailConfig(
            require_approval_before_send=True,
            require_verified_company_fact=True,
            require_known_recipient_name=True,
            batch_size=5,
        ),
    )

    with patch("coldmailer.engine.SheetsBridgeClient") as MockBridge, patch(
        "coldmailer.engine.prefetch_company_context", return_value="- [Stripe](https://stripe.dev)"
    ) as mock_prefetch, patch(
        "coldmailer.engine.plan_initial_email_batch"
    ) as mock_batch:
        bridge = MockBridge.return_value
        bridge.get_rows.return_value = [
            {"rowIndex": 2, "Company Name": "Stripe", "Email": "a@stripe.com", "Notes / Context": "Alice, Recruiter", "Send Initial": True, "Status": "Queued"},
            {"rowIndex": 3, "Company Name": "Stripe", "Email": "b@stripe.com", "Notes / Context": "Bob, EM", "Send Initial": True, "Status": "Queued"},
            {"rowIndex": 4, "Company Name": "Stripe", "Email": "c@stripe.com", "Notes / Context": "Carol, Staff SDE", "Send Initial": True, "Status": "Queued"},
        ]
        mock_batch.return_value = {
            r_idx: MagicMock(
                likely_roles=["SDE", "ML"],
                chosen_role="SDE",
                chosen_resume_id="sde_backend",
                reasoning="Stripe fit",
                subject="Seeking SDE (FT / 6m Intern) | IITH 2027 | Morgan Stanley Intern",
                body=f"Hi person {r_idx}...",
                conversation_id="c-batch",
                company_fact_source="https://stripe.dev",
                company_fact_summary="Stripe Ledger.",
                recipient_type="engineer",
                has_verified_company_fact=True,
                recipient_name_known=True,
                flags=[],
            )
            for r_idx in (2, 3, 4)
        }

        engine = ColdmailerEngine(cfg)
        stats = engine.process_once()

        assert stats == {"checked": 3, "drafted": 3, "initial_sent": 0, "followup_sent": 0, "errors": 0}
        mock_prefetch.assert_called_once_with("Stripe")
        mock_batch.assert_called_once()


def test_company_research_cache_roundtrip(tmp_path: Path) -> None:
    from coldmailer.storage import StateStore

    store = StateStore(tmp_path / "cache.db")
    assert store.get_company_research("Stripe") is None
    store.save_company_research(
        company="Stripe",
        likely_roles=["SDE", "ML"],
        fact_summary="Stripe uses Ledger for immutable money movement.",
        fact_source="https://stripe.dev/blog/ledger",
    )
    cached = store.get_company_research("  stripe  ")
    assert cached is not None
    assert cached["fact_source"] == "https://stripe.dev/blog/ledger"
    assert cached["likely_roles"] == ["SDE", "ML"]


def test_random_send_delay_between_sends(tmp_path: Path) -> None:
    (tmp_path / "resumes").mkdir()
    (tmp_path / "resumes" / "SDE.pdf").write_bytes(b"%PDF-1.4")
    (tmp_path / "resumes.yaml").write_text(
        "resumes:\n  - id: sde\n    filename: SDE.pdf\n    target_roles: [SDE]\n    summary: SDE\n",
        encoding="utf-8",
    )
    cfg = AppConfig(
        bridge_url="https://script.google.com/macros/s/demo/exec",
        bridge_secret="sec",
        resumes_dir=tmp_path / "resumes",
        resumes_config_path=tmp_path / "resumes.yaml",
        state_db_path=tmp_path / "data" / "delay.db",
        sender=SenderConfig(name="Ramidi Chinmayee"),
        email=EmailConfig(
            require_approval_before_send=False,
            min_send_delay_seconds=10,
            max_send_delay_seconds=10,
            batch_size=5,
        ),
    )

    with patch("coldmailer.engine.SheetsBridgeClient") as MockBridge, patch(
        "coldmailer.engine.time.sleep"
    ) as mock_sleep:
        bridge = MockBridge.return_value
        bridge.send_initial.return_value = {"threadId": "t1", "messageId": "m1"}
        bridge.get_rows.return_value = [
            {
                "rowIndex": 2,
                "Company Name": "Stripe",
                "Email": "a@stripe.com",
                "Subject": "Hi",
                "Last Email Body": "Body 1",
                "Resume Used": "SDE.pdf (sde)",
                "Chosen Role": "SDE",
                "Status": "Approved",
            },
            {
                "rowIndex": 3,
                "Company Name": "Razorpay",
                "Email": "b@razorpay.com",
                "Subject": "Hi",
                "Last Email Body": "Body 2",
                "Resume Used": "SDE.pdf (sde)",
                "Chosen Role": "SDE",
                "Status": "Approved",
            },
        ]

        engine = ColdmailerEngine(cfg)
        stats = engine.process_once()

        assert stats == {"checked": 2, "drafted": 0, "initial_sent": 2, "followup_sent": 0, "errors": 0}
        assert bridge.send_initial.call_count == 2
        mock_sleep.assert_called_once_with(10.0)
