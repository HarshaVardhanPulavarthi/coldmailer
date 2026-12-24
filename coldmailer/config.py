from __future__ import annotations

import base64
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from pypdf import PdfReader


@dataclass
class AgyConfig:
    bin: str = "/Users/harshavardhanpulavarthi/.gemini/bin/agy"
    model: str = "gemini-4-hydrogen-low"
    effort: str = "low"
    timeout_seconds: int = 180
    enable_web_research: bool = True
    include_pdf_excerpts: bool = False


@dataclass
class SenderConfig:
    name: str = ""
    college: str = "IIT Hyderabad"
    degree: str = "B.Tech"
    graduation_year: str = "2026"
    phone: str = ""
    linkedin: str = ""
    github: str = ""
    portfolio: str = ""
    extra_context: str = ""
    signature: str = ""


@dataclass
class EmailConfig:
    dry_run: bool = False
    attach_resume_on_followup: bool = False
    max_word_count_initial: int = 160
    max_word_count_followup: int = 50
    auto_process_pending_without_checkbox: bool = False
    require_approval_before_send: bool = False
    require_verified_company_fact: bool = True
    require_known_recipient_name: bool = False
    batch_size: int = 1
    min_send_delay_seconds: int = 15
    max_send_delay_seconds: int = 35


@dataclass
class DashboardConfig:
    host: str = "127.0.0.1"
    port: int = 8765


@dataclass
class AppConfig:
    bridge_url: str = ""
    bridge_secret: str = ""
    poll_interval_seconds: int = 10
    resumes_dir: Path = Path("resumes")
    resumes_config_path: Path = Path("resumes.yaml")
    state_db_path: Path = Path("data/coldmailer.db")
    agy: AgyConfig = field(default_factory=AgyConfig)
    sender: SenderConfig = field(default_factory=SenderConfig)
    email: EmailConfig = field(default_factory=EmailConfig)
    dashboard: DashboardConfig = field(default_factory=DashboardConfig)
    base_dir: Path = Path(".")


@dataclass
class ResumeEntry:
    id: str
    filename: str
    target_roles: list[str]
    summary: str
    highlights: list[str] = field(default_factory=list)
    file_path: Path | None = None
    pdf_excerpt: str = ""

    def exists(self) -> bool:
        return self.file_path is not None and self.file_path.is_file()

    def read_base64(self) -> str:
        if not self.exists():
            raise FileNotFoundError(
                f"Resume file not found for '{self.id}': {self.file_path}"
            )
        return base64.b64encode(self.file_path.read_bytes()).decode("ascii")


def _resolve_path(base_dir: Path, raw: str | Path) -> Path:
    p = Path(raw).expanduser()
    return p if p.is_absolute() else (base_dir / p).resolve()


def load_config(config_path: str | Path = "config.yaml") -> AppConfig:
    cfg_path = Path(config_path).expanduser().resolve()
    if not cfg_path.exists():
        raise FileNotFoundError(
            f"Config file not found: {cfg_path}. Copy config.example.yaml to config.yaml first."
        )
    base_dir = cfg_path.parent
    raw: dict[str, Any] = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}

    agy_raw = raw.get("agy") or {}
    sender_raw = raw.get("sender") or {}
    email_raw = raw.get("email") or {}
    dash_raw = raw.get("dashboard") or {}

    return AppConfig(
        bridge_url=str(raw.get("bridge_url") or "").strip(),
        bridge_secret=str(raw.get("bridge_secret") or "").strip(),
        poll_interval_seconds=int(raw.get("poll_interval_seconds", 10)),
        resumes_dir=_resolve_path(base_dir, raw.get("resumes_dir", "resumes")),
        resumes_config_path=_resolve_path(
            base_dir, raw.get("resumes_config_path", "resumes.yaml")
        ),
        state_db_path=_resolve_path(base_dir, raw.get("state_db_path", "data/coldmailer.db")),
        agy=AgyConfig(
            bin=str(agy_raw.get("bin") or "/Users/harshavardhanpulavarthi/.gemini/bin/agy"),
            model=str(agy_raw.get("model") or "").strip(),
            effort=str(agy_raw.get("effort") or "low").strip(),
            timeout_seconds=int(agy_raw.get("timeout_seconds", 180)),
            enable_web_research=bool(agy_raw.get("enable_web_research", True)),
            include_pdf_excerpts=bool(agy_raw.get("include_pdf_excerpts", False)),
        ),
        sender=SenderConfig(
            name=str(sender_raw.get("name") or "").strip(),
            college=str(sender_raw.get("college") or "IIT Hyderabad").strip(),
            degree=str(sender_raw.get("degree") or "B.Tech").strip(),
            graduation_year=str(sender_raw.get("graduation_year") or "2026").strip(),
            phone=str(sender_raw.get("phone") or "").strip(),
            linkedin=str(sender_raw.get("linkedin") or "").strip(),
            github=str(sender_raw.get("github") or "").strip(),
            portfolio=str(sender_raw.get("portfolio") or "").strip(),
            extra_context=str(sender_raw.get("extra_context") or "").strip(),
            signature=str(sender_raw.get("signature") or "").strip(),
        ),
        email=EmailConfig(
            dry_run=bool(email_raw.get("dry_run", False)),
            attach_resume_on_followup=bool(
                email_raw.get("attach_resume_on_followup", False)
            ),
            max_word_count_initial=int(email_raw.get("max_word_count_initial", 160)),
            max_word_count_followup=int(email_raw.get("max_word_count_followup", 50)),
            auto_process_pending_without_checkbox=bool(
                email_raw.get("auto_process_pending_without_checkbox", False)
            ),
            require_approval_before_send=bool(
                email_raw.get("require_approval_before_send", False)
            ),
            require_verified_company_fact=bool(
                email_raw.get("require_verified_company_fact", True)
            ),
            require_known_recipient_name=bool(
                email_raw.get("require_known_recipient_name", False)
            ),
            batch_size=max(1, int(email_raw.get("batch_size", 1))),
            min_send_delay_seconds=max(0, int(email_raw.get("min_send_delay_seconds", 15))),
            max_send_delay_seconds=max(0, int(email_raw.get("max_send_delay_seconds", 35))),
        ),
        dashboard=DashboardConfig(
            host=str(dash_raw.get("host") or "127.0.0.1"),
            port=int(dash_raw.get("port", 8765)),
        ),
        base_dir=base_dir,
    )


def _extract_pdf_excerpt(pdf_path: Path, max_chars: int = 1600) -> str:
    try:
        reader = PdfReader(str(pdf_path))
        chunks: list[str] = []
        for page in reader.pages[:2]:
            txt = page.extract_text() or ""
            if txt.strip():
                chunks.append(txt.strip())
        combined = "\n".join(chunks)
        combined = " ".join(combined.split())
        return combined[:max_chars]
    except Exception:
        return ""


def load_resumes(cfg: AppConfig, include_pdf_excerpt: bool = True) -> list[ResumeEntry]:
    if not cfg.resumes_config_path.exists():
        raise FileNotFoundError(
            f"Resume mapping config not found: {cfg.resumes_config_path}"
        )
    raw = yaml.safe_load(cfg.resumes_config_path.read_text(encoding="utf-8")) or {}
    items = raw.get("resumes") or []
    entries: list[ResumeEntry] = []
    seen_ids: set[str] = set()
    for item in items:
        rid = str(item.get("id") or "").strip()
        filename = str(item.get("filename") or "").strip()
        if not rid or not filename:
            continue
        if rid in seen_ids:
            raise ValueError(f"Duplicate resume id in {cfg.resumes_config_path}: {rid}")
        seen_ids.add(rid)
        file_path = (cfg.resumes_dir / filename).resolve()
        excerpt = ""
        if include_pdf_excerpt and file_path.is_file():
            excerpt = _extract_pdf_excerpt(file_path)
        entries.append(
            ResumeEntry(
                id=rid,
                filename=filename,
                target_roles=[str(r).strip() for r in (item.get("target_roles") or []) if str(r).strip()],
                summary=str(item.get("summary") or "").strip(),
                highlights=[str(h).strip() for h in (item.get("highlights") or []) if str(h).strip()],
                file_path=file_path,
                pdf_excerpt=excerpt,
            )
        )
    if not entries:
        raise ValueError(f"No resumes configured in {cfg.resumes_config_path}")
    return entries
