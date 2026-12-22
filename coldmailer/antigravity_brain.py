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
            r"\b(careers?\s*(mail|maik|email|inbox|address|id)?|jobs?\s*(mail|maik|email|inbox|address)|team\s*(mail|maik|email|inbox|address)|generic\s*(mail|email)|no\s*name)\b",
            notes.lower(),
        )
    )


def is_diversity_hiring_note(notes: str) -> bool:
    """Return True when Notes/Context indicates Diversity / Women-in-Tech hiring outreach."""
    if not notes:
        return False
    return bool(
        re.search(
            r"\b(diversity(\s+hiring)?|women[\s-]+in[\s-]+tech|wit\b)\b",
            notes.lower(),
        )
    )


_GENERIC_EMAIL_PREFIXES = {
    "careers", "career", "jobs", "job", "hiring", "hr", "talent", "recruiting",
    "recruitment", "grad", "grads", "india-grad", "newgrad", "info", "hello",
    "team", "support", "admin", "contact", "apply", "campus", "university",
}


def derive_greeting_and_name_known(
    company: str, recipient_email: str, notes: str
) -> tuple[str, bool]:
    """Deterministically compute the exact greeting in Python to prevent batch bleed."""
    if is_careers_or_team_note(notes):
        return f"Hi {company} Team,", True

    clean_notes = (notes or "").strip()
    if clean_notes:
        head = re.split(r"[,|\-–(]", clean_notes, maxsplit=1)[0].strip()
        words = head.split()
        if 1 <= len(words) <= 3 and all(re.match(r"^[A-Za-z][A-Za-z'.-]*$", w) for w in words):
            first = words[0]
            if first.lower() not in _GENERIC_EMAIL_PREFIXES and first.lower() not in {
                "engineering", "diversity", "women", "technical", "university", "campus", "referral", "lead"
            }:
                return f"Hi {first},", True

    local = (recipient_email or "").split("@")[0].strip().lower()
    if local and local not in _GENERIC_EMAIL_PREFIXES:
        parts = [p for p in re.split(r"[._-]+", local) if p.isalpha() and len(p) >= 2]
        if len(parts) >= 2 and parts[0] not in _GENERIC_EMAIL_PREFIXES:
            return f"Hi {parts[0].capitalize()},", True

    return "Hi [Recipient First Name],", False


def _clean_text_no_emdash(text: str) -> str:
    # Enforce rule: avoid em dashes / en dashes and normalize paragraph line breaks
    cleaned = re.sub(r"\s*\u2014\s*", ", ", text.replace("\r\n", "\n")).replace("\u2013", "-")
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
        '<div style="font-family: -apple-system, BlinkMacSystemFont, \'Segoe UI\', Roboto, Arial, sans-serif; font-size: 14.5px; line-height: 1.55; color: #1f2937;">'
    ]

    def _fmt_inline(raw: str) -> str:
        li_match = re.match(r"^\s*LinkedIn:\s*(https?://\S+)\s*$", raw)
        if li_match:
            url = html.escape(li_match.group(1), quote=True)
            label = html.escape(li_match.group(1))
            return f'LinkedIn: <a href="{url}" target="_blank" rel="noopener noreferrer" style="color: #0A66C2; text-decoration: none;">{label}</a>'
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
            html_parts.append(f'<li style="margin: 0 0 6px 0;">{_fmt_inline(stripped[2:].strip())}</li>')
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
                "description": "For engineer/founder: 'IIT Hyd + Morgan Stanley -> <Company>'. For recruiter/general: 'IIT Hyd + Morgan Stanley -> <Company> (2027 <1-2 roles>)' (e.g. 'IIT Hyd + Morgan Stanley -> Stripe (2027 SDE/AI)').",
            },
            "body": {
                "type": "string",
                "description": "Cold email body (120-160 words, or under 90 words for DEI) with exact template, no em dashes.",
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
    call_window = "this week" if datetime.now().weekday() <= 2 else "next week"
    is_careers = is_careers_or_team_note(notes)
    is_diversity = is_diversity_hiring_note(notes)
    diversity_rule = (
        f"\n- DIVERSITY / DEI HIRING ADD-ON (overrides Bucket subject, length & bullets because Notes/Context specifies Diversity / Women-in-Tech hiring):\n"
        f"  Subject: `2027 WiT / Early Careers | IIT Hyd + Morgan Stanley -> {company}`\n"
        f"  Body (MUST be UNDER 90 WORDS total, NO project bullets, 4 crisp lines):\n"
        f"  \"Hi {{first_name}},\\n\\nI saw you lead Women in Tech / Early Careers hiring at {company}. I'm a final-year B.Tech student at **IIT Hyderabad** (**CGPA 8.6**, top 10%) who interned in Tech at **Morgan Stanley** (Summer '26, built MCP-based AI-agent workflows saving **~10 eng hrs/day**).\\n\\nWould love to be considered for any upcoming **2027 Women-in-Tech hiring drives**, **6-month Spring internships**, or **early-career SDE / AI roles** at {company}, my resume is attached.\""
        if is_diversity
        else ""
    )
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
- Pick the top 1-2 roles that best fit {company} (e.g. `SDE / AI Engineering`, `AI / Applied Engineering`, `Quant Dev / SDE`, `ML / SDE`) and state ONLY those in Paragraph 1.
- Do NOT add an "Open for: 5 roles" menu at the bottom (keep it focused, not mass-mailed).
- NEVER use the word "backend" or "Backend" anywhere in the subject or body (always use `SDE`, `AI`, `ML`, `Data`, or `Systems` instead).

Research & Accuracy Rules (CRITICAL):
1. {research_instruction}
2. Use ONLY the facts provided below and verified company research. NEVER invent metrics, skills, mutual connections, or company news.
3. If you CANNOT find a specific verified problem, launch, or engineering post from {company}: set `has_verified_company_fact` to `false`, leave `company_fact_source` empty, and add `"No specific company fact found"` to `flags`. Don't guess.
{greeting_rule}{links_rule}{diversity_rule}

SUBJECT (adapt strictly by Bucket + recipient persona; if DEI Add-on applies, use the DEI subject above):
- Bucket 2 (Pure AI / GenAI & DeepTech Startups) & `engineer`/`founder`:
  `built MCP agents at Morgan Stanley -> {company}`
- All other Buckets & `engineer`/`founder`/`VP`:
  `IIT Hyd + Morgan Stanley -> {company}`
- Any Bucket & `recruiter`/`HR`/`general`/`careers mail`:
  `IIT Hyd + Morgan Stanley -> {company} (2027 {{top 1-2 company-specific roles}})` (e.g. `2027 Quant Dev/SDE`, `2027 AI/FDE`, `2027 ML/Data`, `2027 Infra/SDE`, `2027 SDE/AI`; if Notes/Context gives a Job ID, append `| Job ID: <id>`).

COMPANY BUCKET ROUTING (classify {company} into the closest bucket and adopt its tone, lead-in, and ONE clean CTA):
- **Bucket 1 (Indian Unicorns & Consumer/FinTech Startups: Eternal/Blinkit/Zomato, InMobi, Razorpay, CRED, Zepto, Meesho, Groww, Swiggy, PhonePe, Perfios, FinBox, Headout, Pocket FM, etc.):**
  Tone: Punchy, high-agency, zero corporate fluff. Open with `"Skipping the fluff, been following how {company} <specific verified launch/scaling/product fact> and I genuinely want in."` Then 1-2 lines: `'27 B.Tech student at IIT Hyderabad (8.6 CGPA, top 10%) and Morgan Stanley Summer '26 intern. I learn fast, have strong CS fundamentals, and use AI to ship real production systems, looking for 2027 FT or 6-month Spring internship roles in <1-2 target roles>.` Lead-in: `Receipts:`.
- **Bucket 2 (Pure AI / GenAI & DeepTech Startups, plus foreign companies with startup ethos like Anthropic, Perplexity, Cursor, ElevenLabs, Linear, Figma, Spotnana, UnifyApps, TrueFoundry, Observe.AI, etc.):**
  Tone: Cool, AI-native builder with high-agency startup ethos (zero fluff). Lead-in: `What I've built:`.
- **Bucket 3 (Global Banks, Payments & BFSI GCCs: JPMC, Goldman Sachs, Citi, BofA, Barclays, NatWest, Deutsche Bank, UBS, AmEx, Visa, Mastercard, Charles Schwab, Vanguard, Blackstone, LPL, Fidelity, BNY, Arcesium, D. E. Shaw, AlphaSense, Juniper Square, Bloomberg, Jane Street, etc.):**
  Tone: Crisp, professional, zero slang; highlight Morgan Stanley internship + growing with an expanding India engineering/GCC office where relevant. Lead-in: `A few things I've built recently:`.
- **Bucket 4 (US B2B SaaS, Data Infra & Big Tech: Confluent, ClickHouse, Harness, ThoughtSpot, SingleStore, Rubrik, Stripe, Amazon, NVIDIA, UiPath, Adobe, Salesforce, Intuit, PayPal, ServiceNow, Atlassian, DoorDash, Datadog, Cloudflare, etc.):**
  Tone: Clean, engineering-first; highlight systems/AI work. Lead-in: `Recent engineering work:`.

BODY STRUCTURE (120-{email_cfg.max_word_count_initial} words, simple natural English, NO em dashes — unless DEI Add-On applies, which must be UNDER 90 words):

{greeting_line}

1. THEIR WORK + WHO I AM (1-2 crisp lines following the Bucket's tone): open with one specific, verified fact/launch/engineering post about {company} (no "backend systems" trap), plus **IIT Hyderabad** ('27 B.Tech Computational Engineering, **CGPA 8.6**, top 10%), **Morgan Stanley** Summer '26 intern, and 6-month Spring internship or 2027 FT role in the top 1-2 roles. (NEVER say "your team" when referencing a company blog post or project unless Notes/Context explicitly confirms the recipient works on that exact team; say "{company}'s work" or "your company's" instead.)

2. PROOF (use the Bucket's lead-in line, followed by 3 UNIFORMLY formatted `**Title:** Action...` bullets — Morgan Stanley first + 2 BEST-FIT projects for {company}):
- **Morgan Stanley (Summer '26 Intern):** Built **MCP-based AI-agent workflows** with human-in-the-loop approval to automate Kafka access requests, cutting turnaround from **20 minutes to 1** and **saving ~10 eng hrs/day**.
- **{{Project 1 Title}}:** {{Project 1 sentence from approved list below}}
- **{{Project 2 Title}}:** {{Project 2 sentence from approved list below}}

3. CONVERSATION (ONE clean, zero-friction CTA — never stack chat + tech screen + referral together):
- If emailing an EM / Founder / VP: `"Worth a 10-minute chat {call_window}, or could you point me to the right person on your team? My resume is attached."`
- If emailing a Recruiter / HR / Careers inbox: `"Are you hiring 2027 grads or 6-month Spring interns at {company}, or could you point me to the right recruiter? My resume is attached."`
- Only if `Notes / Context` indicates a peer (SDE-1 / SDE-2): ask if they'd be open to referring her.

Best regards,
Ramidi Chinmayee (she/her)
IIT Hyderabad '27
{phone_num}{links_line}

APPROVED PROJECT POINTS (pick the 2 that best fit {company}; keep this exact `**Title:** ...` format):
- **Trade Ledger & P&L Engine:** Built an event-sourced Kafka & PostgreSQL system with idempotent replay, boosting throughput **14.6x to ~12.7K trades/sec** with **zero duplicates** across 100K trades.
- **C++ HTTP Load Balancer:** Built a concurrent load balancer with 3 routing strategies, TCP health checks, and 503 backpressure, achieving **4.7x higher throughput (171 req/s, p99 204 ms)**.
- **Codebase Debugging Agent:** Built an AST-aware debugging tool combining **hybrid BM25 + vector search** with LLM tool-calling for **symbol and call-graph tracing**.
- **Road Issue Intelligence Platform:** Built an end-to-end **YOLOv8 + FastAPI** pothole detection platform with severity grading, geospatial contractor matching, and a Leaflet dashboard.
- **NumPy ML & Autograd Library:** Built a neural-network and autograd library from scratch in NumPy (layers, activations, SGD) with zero external ML frameworks, evaluated on Fashion-MNIST.
- **C++ Lock & Concurrency Benchmarks:** Benchmarked **TAS, CAS, and Bounded CAS atomics across 1-32 threads** and built a dynamic multithreaded validator hitting a **6x speedup at 8 threads**.
- **Options Pricing & Greeks Engine:** Built a pricing engine comparing closed-form **Black-Scholes, Crank-Nicolson PDEs, and Binomial Trees** for European and American options.
- **ANN + NSGA-II Reactor Optimiser:** Trained a **TensorFlow ANN surrogate** on **10,000 reactor records** and paired it with **NSGA-II** to compute a **100-point Pareto front**.

- Tone: Write like a real IIT Hyderabad undergrad writing directly to one person. NEVER use "quick learner", "passionate", "hardworking", "leverage", "synergy", "spearheaded", "delve", "I hope this finds you well", robotic transitions ("aligns closely", "resonated with me"), generic praise, or em dashes.
- Bolding: Use `**...**` markdown bold markers on key scan-friendly highlights (such as **IIT Hyderabad**, **CGPA 8.6**, **Morgan Stanley**, project titles, and key metrics/technologies in the bullets) so the email is easy to scan and doesn't look plain, without over-bolding entire sentences. The app renders all `**...**` as bold HTML when sending (and strips `**` in the plain-text part).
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


def plan_initial_email_batch(
    *,
    items: list[dict[str, Any]],
    resumes: list[ResumeEntry],
    sender_cfg: SenderConfig,
    email_cfg: EmailConfig,
    agy_cfg: AgyConfig,
) -> dict[int, InitialEmailPlan]:
    """Draft multiple initial emails in one `agy` call to amortize the ~11K base harness."""
    resume_ids = [r.id for r in resumes]
    item_schema = {
        "type": "object",
        "properties": {
            "row_index": {"type": "integer"},
            "likely_roles": {"type": "array", "items": {"type": "string"}},
            "chosen_role": {"type": "string"},
            "chosen_resume_id": {"type": "string", "enum": resume_ids},
            "recipient_type": {"type": "string", "enum": ["recruiter", "engineer", "founder", "general"]},
            "recipient_name_known": {"type": "boolean"},
            "has_verified_company_fact": {"type": "boolean"},
            "company_fact_source": {"type": "string"},
            "company_fact_summary": {"type": "string"},
            "flags": {"type": "array", "items": {"type": "string"}},
            "reasoning": {"type": "string"},
            "subject": {"type": "string"},
            "body": {"type": "string"},
        },
        "required": [
            "row_index",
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
    schema = {
        "type": "object",
        "properties": {"drafts": {"type": "array", "items": item_schema}},
        "required": ["drafts"],
    }

    phone_num = sender_cfg.phone or "+91 8309562809"
    links_parts = []
    if sender_cfg.github:
        links_parts.append(f"GitHub: {sender_cfg.github}")
    if sender_cfg.linkedin:
        links_parts.append(f"LinkedIn: {sender_cfg.linkedin}")
    links_line = f"\n{' | '.join(links_parts)}" if links_parts else ""
    links_rule = "" if links_parts else "\n- Do NOT include any GitHub, LinkedIn, or portfolio URLs."

    # Deduplicate company research blocks when multiple recipients belong to the same company
    company_blocks: dict[str, str] = {}
    target_lines: list[str] = []
    item_by_row: dict[int, dict[str, Any]] = {}
    for it in items:
        r_idx = int(it["row_index"])
        item_by_row[r_idx] = it
        comp = str(it["company"])
        notes = str(it.get("notes") or "")
        is_careers = is_careers_or_team_note(notes)
        is_diversity = is_diversity_hiring_note(notes)
        req_greeting, derived_name_ok = derive_greeting_and_name_known(
            comp, str(it["recipient_email"]), notes
        )
        it["_req_greeting"] = req_greeting
        it["_derived_name_ok"] = derived_name_ok
        target_lines.append(
            f"- row_index={r_idx} | company={comp} | email={it['recipient_email']} | "
            f"required_greeting=\"{req_greeting}\" | recipient_name_known={derived_name_ok} | "
            f"careers_inbox={is_careers} | diversity_hiring={is_diversity} | notes={notes or 'None'}"
        )
        comp_key = comp.strip().lower()
        if comp_key not in company_blocks:
            cached = it.get("cached_company")
            prefetched = it.get("prefetched_web_context") or ""
            if cached:
                company_blocks[comp_key] = (
                    f"[{comp}] CACHED VERIFIED FACT (do not web search):\n"
                    f"  roles={', '.join(cached.get('likely_roles') or [])}\n"
                    f"  fact={cached.get('fact_summary')}\n"
                    f"  source={cached.get('fact_source')}"
                )
            elif prefetched:
                company_blocks[comp_key] = f"[{comp}] VERIFIED WEB SNIPPETS:\n{prefetched}"
            else:
                company_blocks[comp_key] = (
                    f"[{comp}] No pre-fetched snippets; set has_verified_company_fact=false unless verified."
                )

    call_window = "this week" if datetime.now().weekday() <= 2 else "next week"
    prompt = f"""Write {len(items)} distinct, personalized cold emails from Chinmayee for the target rows below (one draft per row_index).

Candidate Profile:
{_build_sender_block(sender_cfg)}

Available Resumes (pick EXACTLY ONE `chosen_resume_id` per row):
{_build_resumes_block(resumes)}

Company Research Context:
{chr(10).join(company_blocks.values())}

Target Rows:
{chr(10).join(target_lines)}

Rules (apply STRICTLY to every row):
- Use ONLY verified facts from the Company Research Context above and Chinmayee's profile/projects below. Never invent metrics or facts.
- ALWAYS start each row's `body` with the exact `required_greeting` given for that `row_index` (and copy its `recipient_name_known` boolean verbatim — NEVER bleed a greeting from another row).
- If `recipient_name_known=False`, add `"Recipient name missing"` to `flags`.
- If no verified company fact exists for a company: set `has_verified_company_fact=false` and add `"No specific company fact found"` to `flags`.
- If `diversity_hiring=True`: use DEI Add-On subject `2027 WiT / Early Careers | IIT Hyd + Morgan Stanley -> <Company>` and write a SHORT UNDER-90-WORD 4-line note (NO project bullets; just IIT Hyderabad 8.6 CGPA + Morgan Stanley Summer '26 ~10 eng hrs/day + end with `"Would love to be considered for any upcoming 2027 WiT drives or early-career openings, my resume is attached."`).
- Do NOT add an "Open for: 5 roles" menu at the end, and NEVER use the word "backend" or "Backend" anywhere in the subject or body (always use `SDE`, `AI`, `ML`, `Data`, or `Systems` instead).
- If multiple rows are at the same company, adapt each email's lead-in and opening angle to that specific person's role/persona (`engineer`, `founder`, `recruiter`).
- NEVER say "your team" when referencing a company blog post or project unless `notes` explicitly confirms they work on that exact team; say `<Company>'s work` or `your company's` instead.{links_rule}

SUBJECT (by Bucket + recipient persona, unless `diversity_hiring=True`):
- Bucket 2 (Pure AI/GenAI startup) & `engineer`/`founder`: `built MCP agents at Morgan Stanley -> <Company>`
- All other Buckets & `engineer`/`founder`/`VP`: `IIT Hyd + Morgan Stanley -> <Company>`
- Any Bucket & `recruiter`/`HR`/`general`/`careers_inbox=True`: `IIT Hyd + Morgan Stanley -> <Company> (2027 <top 1-2 company-specific roles, e.g. Quant Dev/SDE, AI/FDE, ML/Data, Infra/SDE>)` (append `| Job ID: <id>` if in notes)

COMPANY BUCKETS (classify each company into its closest bucket):
- Bucket 1 (Indian Unicorns & Consumer/FinTech Startups: Eternal/Blinkit/Zomato, InMobi, Razorpay, CRED, Zepto, Meesho, Groww, Swiggy, PhonePe, Pocket FM, etc.): punchy, high-agency ("Skipping the fluff, been following ... and I genuinely want in."), lead-in `Receipts:`, ask for a 10-min chat {call_window}.
- Bucket 2 (Pure AI/GenAI startups & foreign companies with startup ethos like Anthropic, Perplexity, Cursor, ElevenLabs, Linear, Figma, Spotnana, TrueFoundry, etc.): cool, high-agency AI-native builder (zero fluff), lead-in `What I've built:`, ask for a 10-min call {call_window} or a quick pointer for Q1 headcount.
- Bucket 3 (Global Banks, Payments & BFSI GCCs: JPMC, GS, Citi, Barclays, AmEx, Visa, Mastercard, Fidelity, D. E. Shaw, Bloomberg, etc.): crisp & formal, lead-in `A few things I've built recently:`, ask for Q1 headcount consideration or pointer to hiring manager.
- Bucket 4 (US B2B SaaS, Data Infra & Big Tech: Confluent, ClickHouse, Rubrik, Stripe, Amazon, NVIDIA, Datadog, Cloudflare, etc.): engineering-first, lead-in `Recent engineering work:`, ask if hiring new grads / 6m Spring interns for Q1 {call_window} or pointer to EM.

BODY STRUCTURE (120-{email_cfg.max_word_count_initial} words, simple English, NO em dashes, NO "quick learner"/"passionate"/"hardworking"/"connects closely"/"aligns closely"/"resonated with"/generic praise; DEI rows under 90 words with no project bullets):
1. Their work + Who I am (1-2 lines in Bucket tone): verified launch/post/product linked to Chinmayee's work + **IIT Hyderabad** ('27 B.Tech Computational Engineering, **CGPA 8.6**, top 10%), **Morgan Stanley** Summer '26 intern, 6-month Spring internship or 2027 FT in top 1-2 roles.
2. Proof (Bucket lead-in, uniform `**Title:** ...` format on all 3 bullets):
   - **Morgan Stanley (Summer '26 Intern):** Built **MCP-based AI-agent workflows** with human-in-the-loop approval to automate Kafka access requests, cutting turnaround from **20 minutes to 1** and **saving ~10 eng hrs/day**.
   - 2 BEST-FIT project bullets for THAT company & resume (do NOT repeat the same 2 for every company):
     * **Trade Ledger & P&L Engine:** Built an event-sourced Kafka & PostgreSQL system with idempotent replay, boosting throughput **14.6x to ~12.7K trades/sec** with **zero duplicates** across 100K trades.
     * **C++ HTTP Load Balancer:** Built a concurrent load balancer with 3 routing strategies, health checks, and 503 backpressure (**4.7x throughput, 171 req/s, p99 204 ms**).
     * **Codebase Debugging Agent:** Built an AST-aware tool combining **hybrid BM25 + vector search** with LLM tool-calling for **symbol and call-graph tracing**.
     * **Road Issue Intelligence Platform:** Built an end-to-end **YOLOv8 + FastAPI** pothole detection platform with severity grading, geospatial matching, and a Leaflet dashboard.
     * **NumPy ML & Autograd Library:** Built a neural-network & autograd library from scratch in NumPy (Fashion-MNIST).
     * **C++ Lock & Concurrency Benchmarks:** Benchmarked **TAS, CAS & Bounded CAS atomics across 1-32 threads** (**6x speedup at 8 threads**).
     * **Options Pricing & Greeks Engine:** Built a pricing engine comparing **Black-Scholes, Crank-Nicolson PDEs, and Binomial Trees**.
     * **ANN + NSGA-II Reactor Optimiser:** Trained a **TensorFlow ANN surrogate** on **10,000 records** + **NSGA-II** for a **100-point Pareto front**.
3. Conversation (ONE clean CTA — never stack chat + tech screen + referral):
   - EM/Founder: "Worth a 10-minute chat {call_window}, or could you point me to the right person on your team? My resume is attached."
   - Recruiter/HR: "Are you hiring 2027 grads or 6-month Spring interns at <Company>, or could you point me to the right recruiter? My resume is attached."
4. Bolding: Use `**...**` markdown bold markers on key scan-friendly highlights in EVERY row (such as **IIT Hyderabad**, **CGPA 8.6**, **Morgan Stanley**, project titles, and key metrics/technologies in the bullets) without over-bolding entire sentences.
5. Sign-off:
Best regards,
Ramidi Chinmayee (she/her)
IIT Hyderabad '27
{phone_num}{links_line}
"""
    data, conv_id = _run_agy_json(prompt, schema, agy_cfg)
    plans: dict[int, InitialEmailPlan] = {}
    for d in data.get("drafts") or []:
        r_idx = int(d["row_index"])
        src_item = item_by_row.get(r_idx)
        if not src_item:
            continue
        comp = str(src_item["company"])
        notes = str(src_item.get("notes") or "")
        is_careers = is_careers_or_team_note(notes)
        body_text = _clean_text_no_emdash(str(d["body"]).strip())
        req_greeting = str(src_item.get("_req_greeting") or "")
        derived_name_ok = bool(src_item.get("_derived_name_ok", True))
        rec_known = bool(d.get("recipient_name_known", derived_name_ok))
        flags = [str(f).strip() for f in (d.get("flags") or []) if str(f).strip()]
        if req_greeting:
            body_text = re.sub(r"^Hi\s+[^\n,]+,", req_greeting, body_text, count=1)
        if derived_name_ok:
            rec_known = True
            flags = [f for f in flags if "recipient" not in f.lower() and "name" not in f.lower()]
        elif is_careers:
            rec_known = True
            body_text = body_text.replace("[Recipient First Name]", f"{comp} Team")
            flags = [f for f in flags if "recipient" not in f.lower() and "name" not in f.lower()]
        plans[r_idx] = InitialEmailPlan(
            company=comp,
            likely_roles=[str(x).strip() for x in (d.get("likely_roles") or []) if str(x).strip()],
            chosen_role=str(d["chosen_role"]).strip(),
            chosen_resume_id=str(d["chosen_resume_id"]).strip(),
            reasoning=str(d["reasoning"]).strip(),
            subject=_clean_text_no_emdash(str(d["subject"]).strip()),
            body=body_text,
            conversation_id=conv_id,
            company_fact_source=str(d.get("company_fact_source") or "").strip(),
            company_fact_summary=str(d.get("company_fact_summary") or "").strip(),
            recipient_type=str(d.get("recipient_type") or "general").strip(),
            has_verified_company_fact=bool(d.get("has_verified_company_fact", True)),
            recipient_name_known=rec_known,
            flags=flags,
        )
    return plans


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
                "description": f"The exact email body text to send (greeting, 1-2 lines, sign-off), under {email_cfg.max_word_count_followup} words. NEVER write meta-commentary.",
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
    if followup_number >= 2:
        followup_mode_rules = (
            f"- This is the FINAL polite closing follow-up (#{followup_number}). Write the ACTUAL email body to send (greeting, 1-2 warm zero-pressure lines, and sign-off), under {email_cfg.max_word_count_followup} words.\n"
            f"- Close the loop gracefully so you don't clutter their inbox (e.g., \"Hi <Name>,\\n\\nThanks for your time, just closing the loop here so I don't clutter your inbox. If anything opens up for 2027 grads on your team, I'd love to stay in touch.\\n\\nBest regards,\\nRamidi Chinmayee (she/her)\\n+91 8309562809\")."
        )
    else:
        followup_mode_rules = (
            f"- Keep it to a clean 2-line bump (under {email_cfg.max_word_count_followup} words), simple natural English. Do NOT invent any new updates, links, or metrics.\n"
            f"- Polite bump (e.g., \"Just bumping this up in case it got buried in your inbox.\") followed by this EXACT ask:\n"
            f'  "{closing_ask}"'
        )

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
{followup_mode_rules}
- Sign off with Ramidi Chinmayee (she/her) and +91 8309562809.
- NO em dashes, NO generic praise, NO invented facts or metrics.
"""
    data, conv_id = _run_agy_json(prompt, schema, agy_cfg)
    return FollowupEmailPlan(
        body=_clean_text_no_emdash(str(data["body"]).strip()),
        angle_summary=str(data["angle_summary"]).strip(),
        conversation_id=conv_id,
    )
