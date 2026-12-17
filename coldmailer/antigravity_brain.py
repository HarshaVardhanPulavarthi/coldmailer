from __future__ import annotations

import html
import json
import re
import subprocess
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from .config import AgyConfig, EmailConfig, ResumeEntry, SenderConfig


class AgyError(RuntimeError):
    """Raised when invoking the Antigravity (`agy`) CLI fails."""


@dataclass
class InitialEmailPlan:
    company: str
    likely_roles: list[str]
    chosen_role: str
    chosen_resume_id: str
    reasoning: str
    subject: str
    body: str
    conversation_id: str
    company_fact_source: str = ""
    company_fact_summary: str = ""
    recipient_type: str = "recruiter"
    has_verified_company_fact: bool = True
    recipient_name_known: bool = True
    flags: list[str] = field(default_factory=list)


@dataclass
class FollowupEmailPlan:
    body: str
    angle_summary: str
    conversation_id: str


def is_careers_or_team_note(notes: str) -> bool:
    """Return True when Notes/Context explicitly indicates a careers/team mailbox."""
    if not notes:
        return False
    return bool(
        re.search(
            r"\b(careers?\b|jobs?\s*(mail|email|id)?|team\s*(mail|email|id)?|generic\s*(mail|email)?|no\s*name\b)",
            notes.lower(),
        )
    )


def _clean_text_no_emdash(text: str) -> str:
    # Enforce rule: avoid em dashes / en dashes and normalize paragraph line breaks
    cleaned = text.replace("\r\n", "\n").replace("\u2014", ", ").replace("\u2013", "-")
    lines = [line.rstrip() for line in cleaned.split("\n")]
    normalized = "\n".join(lines)
    while "\n\n\n" in normalized:
        normalized = normalized.replace("\n\n\n", "\n\n")
    return normalized.strip()


def strip_markdown_bold(text: str) -> str:
    """Strip **bold** markers for plain-text fallback."""
    return re.sub(r"\*\*(.+?)\*\*", r"\1", text)


def render_email_html(text: str) -> str:
    """Convert plain-text email with '- ' bullets and **bold** spans into clean Gmail HTML."""
    lines = text.replace("\r\n", "\n").split("\n")
    html_parts: list[str] = [
        '<div style="font-family: Arial, Helvetica, sans-serif; font-size: 14px; line-height: 1.5; color: #222222;">'
    ]

    def _fmt_inline(raw: str) -> str:
        escaped = html.escape(raw)
        return re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", escaped)

    in_list = False
    para_lines: list[str] = []

    def _flush_para() -> None:
        if para_lines:
            joined = "<br>\n".join(_fmt_inline(line) for line in para_lines)
            html_parts.append(f'<p style="margin: 0 0 12px 0;">{joined}</p>')
            para_lines.clear()

    def _close_list() -> None:
        nonlocal in_list
        if in_list:
            html_parts.append("</ul>")
            in_list = False

    for line in lines:
        stripped = line.strip()
        if not stripped:
            _flush_para()
            _close_list()
            continue
        if stripped.startswith("- "):
            _flush_para()
            if not in_list:
                html_parts.append('<ul style="margin: 0 0 12px 0; padding-left: 20px;">')
                in_list = True
            html_parts.append(f'<li style="margin: 0 0 4px 0;">{_fmt_inline(stripped[2:].strip())}</li>')
        else:
            _close_list()
            para_lines.append(line)

    _flush_para()
    _close_list()
    html_parts.append("</div>")
    return "\n".join(html_parts)


def _build_sender_block(sender: SenderConfig) -> str:
    lines = [
        f"Name: {sender.name or 'Applicant'}",
        f"Education: {sender.degree} ({sender.graduation_year}), {sender.college}",
    ]
    if sender.phone:
        lines.append(f"Phone: {sender.phone}")
    if sender.linkedin:
        lines.append(f"LinkedIn: {sender.linkedin}")
    if sender.github:
        lines.append(f"GitHub: {sender.github}")
    if sender.portfolio:
        lines.append(f"Portfolio: {sender.portfolio}")
    if sender.extra_context:
        lines.append(f"Additional Profile Context: {sender.extra_context}")
    if sender.signature:
        lines.append(f"Preferred Sign-off:\n{sender.signature}")
    return "\n".join(lines)


def _build_resumes_block(resumes: list[ResumeEntry]) -> str:
    blocks = []
    for r in resumes:
        line = f"- {r.id} ({r.filename}): roles=[{', '.join(r.target_roles)}] | {r.summary}"
        if r.pdf_excerpt:
            line += f"\n  excerpt: {r.pdf_excerpt[:600]}"
        blocks.append(line)
    return "\n".join(blocks)


def _run_agy_json(
    prompt: str,
    json_schema: dict[str, Any],
    agy_cfg: AgyConfig,
    conversation_id: str | None = None,
) -> tuple[dict[str, Any], str]:
    cmd = [
        agy_cfg.bin,
        "-p",
        prompt,
        "--output-format",
        "json",
        "--json-schema",
        json.dumps(json_schema),
        "--disable-slash-commands",
        "--dangerously-skip-permissions",
    ]
    if agy_cfg.model:
        cmd.extend(["--model", agy_cfg.model])
    if agy_cfg.effort:
        cmd.extend(["--effort", agy_cfg.effort])
    if conversation_id:
        cmd.extend(["--conversation", conversation_id])

    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=agy_cfg.timeout_seconds,
            check=False,
        )
    except FileNotFoundError as exc:
        raise AgyError(f"Antigravity CLI not found at '{agy_cfg.bin}'") from exc
    except subprocess.TimeoutExpired as exc:
        raise AgyError(
            f"Antigravity CLI timed out after {agy_cfg.timeout_seconds}s"
        ) from exc

    stdout = (proc.stdout or "").strip()
    stderr = (proc.stderr or "").strip()
    if proc.returncode != 0:
        raise AgyError(
            f"agy exited with code {proc.returncode}: {stderr or stdout[:500]}"
        )

    try:
        envelope = json.loads(stdout)
    except json.JSONDecodeError as exc:
        raise AgyError(f"Failed to parse agy JSON output: {stdout[:500]}") from exc

    if envelope.get("status") != "SUCCESS":
        raise AgyError(f"agy returned non-SUCCESS status: {envelope}")

    conv_id = str(envelope.get("conversation_id") or "")
    structured = envelope.get("structured_output")
    if isinstance(structured, dict):
        return structured, conv_id

    raw_resp = str(envelope.get("response") or "").strip()
    try:
        parsed = json.loads(raw_resp)
        if isinstance(parsed, dict):
            return parsed, conv_id
    except json.JSONDecodeError as exc:
        raise AgyError(f"agy response was not valid JSON: {raw_resp[:500]}") from exc
    raise AgyError(f"Unexpected agy structured output shape: {envelope}")


def plan_initial_email(
    *,
    company: str,
    recipient_email: str,
    notes: str,
    resumes: list[ResumeEntry],
    sender_cfg: SenderConfig,
    email_cfg: EmailConfig,
    agy_cfg: AgyConfig,
    cached_company: dict[str, Any] | None = None,
    prefetched_web_context: str = "",
) -> InitialEmailPlan:
    resume_ids = [r.id for r in resumes]
    schema = {
        "type": "object",
        "properties": {
            "likely_roles": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Matching fresher/new-grad roles this company hires for (e.g. Tech/product: SDE / AI Engineer / ML / DL; AI startup: AI Engineer / FDE / ML / SDE; Quant firm: Quant Dev / Quant Researcher / SDE).",
            },
            "chosen_role": {
                "type": "string",
                "description": "Primary role(s) summary (e.g., 'SDE / AI Engineer').",
            },
            "chosen_resume_id": {
                "type": "string",
                "enum": resume_ids,
                "description": "Exact resume id from the provided resume catalog that best matches the company and primary role.",
            },
            "recipient_type": {
                "type": "string",
                "enum": ["recruiter", "engineer", "founder", "general"],
                "description": "Inferred recipient persona from email/notes.",
            },
            "recipient_name_known": {
                "type": "boolean",
                "description": "True only if recipient's real name is given in notes or clearly readable in the email address (e.g., john.doe@); false for generic addresses like careers@ or hr@.",
            },
            "has_verified_company_fact": {
                "type": "boolean",
                "description": "True only if a real, specific problem, launch, or engineering post from this company was found and verified; false otherwise.",
            },
            "company_fact_source": {
                "type": "string",
                "description": "Exact URL or source for the specific problem/launch/engineering post used, or empty if none found.",
            },
            "company_fact_summary": {
                "type": "string",
                "description": "1 concise sentence summarizing the verified company engineering post/launch/problem used.",
            },
            "flags": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Any accuracy flags, e.g. 'Recipient name missing' or 'No specific verified company fact found'.",
            },
            "reasoning": {
                "type": "string",
                "description": "Brief 1-2 sentence explanation of matching roles, chosen 2 projects, and resume choice.",
            },
            "subject": {
                "type": "string",
                "description": "Exact format: 'Seeking <1-2 roles> (FT / 6m Intern) | IITH 2027 | Morgan Stanley Intern' (e.g., 'Seeking SDE/ML (FT / 6m Intern) | IITH 2027 | Morgan Stanley Intern'). No project names.",
            },
            "body": {
                "type": "string",
                "description": "Cold email body (120-160 words) with exact template, '**Open for: ... Roles**' bold line, no em dashes.",
            },
        },
        "required": [
            "likely_roles",
            "chosen_role",
            "chosen_resume_id",
            "recipient_type",
            "recipient_name_known",
            "has_verified_company_fact",
            "company_fact_source",
            "company_fact_summary",
            "flags",
            "reasoning",
            "subject",
            "body",
        ],
    }

    if cached_company:
        research_instruction = (
            f"Do NOT run web search. Use this already-verified company research for {company}:\n"
            f"  - Known fresher roles: {', '.join(cached_company.get('likely_roles') or [])}\n"
            f"  - Verified engineering/product fact: {cached_company.get('fact_summary')}\n"
            f"  - Source URL: {cached_company.get('fact_source')}\n"
            f"Set `has_verified_company_fact` to true and `company_fact_source` to `{cached_company.get('fact_source')}`."
        )
    elif prefetched_web_context:
        research_instruction = (
            f"Do NOT run extra web search if the verified search snippets below contain a concrete engineering post, launch, or technical focus for {company}. Pick the strongest specific fact below and put its exact URL in `company_fact_source` (set `has_verified_company_fact` to true). Only if none of the snippets are about {company}, set `has_verified_company_fact` to false:\n"
            f"{prefetched_web_context}"
        )
    elif agy_cfg.enable_web_research:
        research_instruction = (
            f"Run AT MOST ONE web search query to verify one concrete engineering blog post, launch, or technical problem from {company}'s team and its fresher roles. Cite the URL in `company_fact_source`."
        )
    else:
        research_instruction = (
            "Use only verified facts from notes or established company knowledge; if nothing specific can be verified, set `has_verified_company_fact` to false."
        )

    phone_num = sender_cfg.phone or "+91 8309562809"
    links_parts = []
    if sender_cfg.github:
        links_parts.append(f"GitHub: {sender_cfg.github}")
    if sender_cfg.linkedin:
        links_parts.append(f"LinkedIn: {sender_cfg.linkedin}")
    links_line = f"\n{' | '.join(links_parts)}" if links_parts else ""
    links_rule = (
        ""
        if links_parts
        else "\n- Do NOT include any GitHub, LinkedIn, or portfolio URLs in the email."
    )
    is_careers = is_careers_or_team_note(notes)
    greeting_rule = (
        f"4. Notes/Context indicates this is a careers/team inbox. You MUST open the greeting with `Hi {company} Team,`, set `recipient_name_known` to `true`, and do NOT flag missing recipient name."
        if is_careers
        else f"4. If the recipient's first name is NOT in Notes/Context and cannot be clearly derived from the email address (e.g. careers@, jobs@, hr@), set `recipient_name_known` to `false`, add `\"Recipient name missing\"` to `flags`, and use `[Recipient First Name]` without guessing a name."
    )
    greeting_line = f"Hi {company} Team," if is_careers else "Hi {first_name},"

    prompt = f"""Write a very personalized cold email from Chinmayee to the recipient below at {company} about full-time opportunities starting 2027.

Target Company: {company}
Recipient Email: {recipient_email}
Notes / Context (READ CAREFULLY — honor any target role hints, recipient name, internship vs full-time instructions, or extra context here): {notes or 'None'}

Candidate Profile:
{_build_sender_block(sender_cfg)}

Available Resumes (pick EXACTLY ONE `chosen_resume_id` from these):
{_build_resumes_block(resumes)}

ROLES TO MATCH (unless Notes/Context specifies otherwise):
- In the SUBJECT: keep ONLY the top 1-2 roles that best fit {company}.
- In the "Open for" line at the end: list a BIGGER set of 4-6 matching roles that {company} hires freshers for and Chinmayee's work supports (include SDE and ML in almost every mail):
  - Tech or product company: e.g. SDE / Backend / ML / AI Engineer / FDE / Data Engineer Roles
  - AI startup: e.g. AI Engineer / FDE / ML / SDE / Data Scientist / Infra Roles
  - Quant or trading firm: e.g. Quant Dev / Quant Researcher / SDE / ML / Infra Roles

Research & Accuracy Rules (CRITICAL):
1. {research_instruction}
2. Use ONLY the facts provided below and verified company research. NEVER invent metrics, skills, mutual connections, or company news.
3. If you CANNOT find a specific verified problem, launch, or engineering post from {company}: set `has_verified_company_fact` to `false`, leave `company_fact_source` empty, and add `"No specific company fact found"` to `flags`. Don't guess.
{greeting_rule}{links_rule}

SUBJECT:
Follow this EXACT format (use 1-2 roles that best fit {company}; NO project names):
Seeking {{1-2 roles}} (FT / 6m Intern) | IITH 2027 | Morgan Stanley Intern
Examples:
- Seeking SDE/ML (FT / 6m Intern) | IITH 2027 | Morgan Stanley Intern
- Seeking AI/ML (FT / 6m Intern) | IITH 2027 | Morgan Stanley Intern
- Seeking Quant Dev/SDE (FT / 6m Intern) | IITH 2027 | Morgan Stanley Intern
(If Notes/Context explicitly asks for FT-only or 2m summer intern, adjust accordingly.)

BODY (120-{email_cfg.max_word_count_initial} words, simple natural English, NO em dashes, NO generic praise; adapt the transition phrasing to `recipient_type` so emails don't all look identical):

{greeting_line}

{{1-2 sentences naming a specific team, product launch, or engineering problem at {company} and how they solve it, followed by a natural link to ONE concrete thing Chinmayee built (example tone: "Bloomberg's Company Financials team in Pune turns company filings into data using AI/ML, which caught my attention: I've worked with Kafka and LLMs to turn messy requests into structured, reliable actions.").}}

I'm Chinmayee, a final-year B.Tech student at **IIT Hyderabad** (Computational Engineering, **CGPA 8.6**, top 10% of the branch), looking for full-time or 6-month intern-to-hire opportunities at {company} starting 2027.

Adapt the lead-in & emphasis to `recipient_type` (inferred from Notes/Context and Email):
- If `engineer` / EM / tech lead: use a crisp lead-in like "Relevant systems I've built:" and highlight concrete architecture/performance numbers.
- If `founder` / CEO / CTO: use an ownership-focused lead-in like "Here's what I've shipped recently:" and emphasize speed & end-to-end impact.
- If `recruiter` / HR / `careers mail`: use a clear lead-in like "Highlights from my background:" and emphasize role fit & 2027 availability.

Bullets (always include Morgan Stanley first + 2 matched projects):
- At **Morgan Stanley** (May-July 2026), I built **AI-agent workflows with MCP** to automate Kafka access requests with human approval, cutting processing time from **20 minutes to 1** and **saving ~10 engineer hours each day**.
- {{Project 1 point written naturally in first person ("I built..."), bolding key tech/metric phrase}}
- {{Project 2 point written naturally in first person ("I built..." / "I used..."), bolding key tech/metric phrase}}

{{1 natural sentence on WHY Chinmayee wants to work at {company} / in its space — match the company type without sounding generic:
- Finance / Quant / Fintech: e.g. having interned at Morgan Stanley, she is fascinated by the finance space and wants to build systems there.
- Indian startup: e.g. she enjoys the Indian startup space and wants to build in a fast-paced, high-ownership team.
- New Indian GCCs: e.g. she wants to join and grow with an expanding India engineering office.
- Core SDE / Infra: e.g. she wants to work on distributed systems and high-throughput backend infrastructure.
- AI / ML / Agentic AI: e.g. she wants to build reliable, production AI/ML and agentic systems.}}

I've attached my resume. Would you be open to a quick 15-minute call, or else could you connect me with the right person?

**Open for: {{4-6 matching roles}} Roles (2027 FT or 6-month intern + conversion)**

Best regards,
Ramidi Chinmayee
IIT Hyderabad '27
{phone_num}{links_line}

APPROVED PROJECT POINTS (pick the 2 that best fit {company}; keep their concrete metrics & bold key highlights):
- I built an **event-sourced trade ledger & P&L engine** (Kafka, PostgreSQL) with idempotent replay, boosting throughput **14.6x to ~12.7K trades/sec** with **zero duplicates** across 100K trades.
- I built a **concurrent C++ HTTP load balancer** with TCP health checks and 503 backpressure, achieving **4.7x higher throughput (171 req/s, p99 204 ms)** via Least Connections.
- I built an **AST-aware codebase debugging agent** combining **hybrid BM25 + vector search** with LLM tool-calling for **symbol and call-graph tracing**.
- I built an end-to-end **YOLOv8 + FastAPI road-issue platform** that grades potholes from dashcam video, geospatially matches contractors, and generates complaint PDFs.
- I built a **neural-network & autograd library from scratch in NumPy** (layers, activations, SGD) with zero external ML frameworks, evaluated on Fashion-MNIST.
- I benchmarked **TAS, CAS, and Bounded CAS C++ atomics across 1-32 threads** and built a dynamic multithreaded validator hitting a **6x speedup at 8 threads**.
- I built an **options pricing & Greeks engine** comparing closed-form **Black-Scholes, Crank-Nicolson PDEs, and Binomial Trees** for European and American options.
- I trained a **TensorFlow ANN surrogate** on **10,000 reactor records** and paired it with **NSGA-II** to compute a **100-point Pareto front** balancing yield and impurity.

- Tone: Write like a real IIT Hyderabad undergrad writing directly to one person. Never use robotic AI transitions like "aligns closely", "resonated with me", "I hope this finds you well", "passionate", "leverage", "synergy", "spearheaded", "delve", or em dashes.
- Bolding: Use `**...**` markdown bold markers on `**Open for: ... Roles**` AND on key scan-friendly highlights (such as **IIT Hyderabad**, **CGPA 8.6**, **Morgan Stanley intern**, and key metrics/technologies in the bullets) so the email is easy to scan and doesn't look plain — without over-bolding entire sentences. The app renders all `**...**` as bold HTML when sending (and strips `**` in the plain-text part).
"""
    data, conv_id = _run_agy_json(prompt, schema, agy_cfg)
    body_text = _clean_text_no_emdash(str(data["body"]).strip())
    rec_known = bool(data.get("recipient_name_known", True))
    flags = [str(f).strip() for f in (data.get("flags") or []) if str(f).strip()]
    if is_careers:
        rec_known = True
        body_text = body_text.replace("[Recipient First Name]", f"{company} Team")
        flags = [f for f in flags if "recipient" not in f.lower() and "name" not in f.lower()]
    return InitialEmailPlan(
        company=company,
        likely_roles=[str(x).strip() for x in (data.get("likely_roles") or []) if str(x).strip()],
        chosen_role=str(data["chosen_role"]).strip(),
        chosen_resume_id=str(data["chosen_resume_id"]).strip(),
        reasoning=str(data["reasoning"]).strip(),
        subject=_clean_text_no_emdash(str(data["subject"]).strip()),
        body=body_text,
        conversation_id=conv_id,
        company_fact_source=str(data.get("company_fact_source") or "").strip(),
        company_fact_summary=str(data.get("company_fact_summary") or "").strip(),
        recipient_type=str(data.get("recipient_type") or "general").strip(),
        has_verified_company_fact=bool(data.get("has_verified_company_fact", True)),
        recipient_name_known=rec_known,
        flags=flags,
    )


def plan_followup_email(
    *,
    company: str,
    recipient_email: str,
    notes: str,
    chosen_role: str,
    resume_used: str,
    original_subject: str,
    previous_body: str,
    followup_number: int,
    days_since_last: str,
    sender_cfg: SenderConfig,
    email_cfg: EmailConfig,
    agy_cfg: AgyConfig,
) -> FollowupEmailPlan:
    schema = {
        "type": "object",
        "properties": {
            "body": {
                "type": "string",
                "description": f"Short plain-text follow-up reply under {email_cfg.max_word_count_followup} words, adding something new.",
            },
            "angle_summary": {
                "type": "string",
                "description": "1 sentence summary of the new angle added in this follow-up.",
            },
        },
        "required": ["body", "angle_summary"],
    }

    call_window = "this week" if datetime.now().weekday() <= 2 else "next week"
    closing_ask = f"Would you be open to a 15-minute call {call_window}, or could you point me to the right person?"

    prompt = f"""Write Follow-up #{followup_number} in an existing Gmail thread for this cold application.

Target Company: {company}
Recipient Email: {recipient_email}
Target Role(s): {chosen_role or 'Engineering / AI'}
Resume Attached Previously: {resume_used or 'N/A'}
Original Subject: {original_subject}
Time Since Last Email: {days_since_last}
Notes / Context: {notes or 'None'}

Previous Email Sent in Thread:
---
{previous_body}
---

Candidate Profile:
{_build_sender_block(sender_cfg)}

Follow-up Rules (STRICT):
- Keep it to 1-2 crisp lines (under {email_cfg.max_word_count_followup} words), simple English.
- Must ADD SOMETHING NEW (e.g., a brief relevant technical detail or update) rather than just bumping.
- End the body right before the sign-off with this EXACT ask:
  "{closing_ask}"
- Sign off with Ramidi Chinmayee and +91 8309562809.
- NO em dashes, NO generic praise, NO invented facts or metrics.
"""
    data, conv_id = _run_agy_json(prompt, schema, agy_cfg)
    return FollowupEmailPlan(
        body=_clean_text_no_emdash(str(data["body"]).strip()),
        angle_summary=str(data["angle_summary"]).strip(),
        conversation_id=conv_id,
    )
