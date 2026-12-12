from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, select

from .. import llm, ollama_client
from ..config import get_settings
from ..database import SessionLocal
from ..engine import NOTICE_DAYS, SILENCE_DAYS
from ..engine_adapter import (
    ai_classify_reply,
    append_history,
    process_noid,
    process_reply,
)
from ..escalation import run_escalations
from ..mailer import MailError, smtp_ready, send_request
from ..main import TEMPLATE_DIR
from ..models import (
    Broker,
    LawBasis,
    Profile,
    RequestStatus,
    TakedownRequest,
    utcnow,
)
from ..templates_mail import build_request_letter

router = APIRouter()


def _templates() -> Jinja2Templates:
    return Jinja2Templates(directory=str(TEMPLATE_DIR))


def _get_request_or_404(db, request_id: int) -> TakedownRequest:
    tr = db.get(TakedownRequest, request_id)
    if tr is None:
        raise HTTPException(404, f"Anfrage {request_id} nicht gefunden")
    return tr


def _load_refs(db, tr: TakedownRequest) -> tuple[Profile, Broker]:
    profile = db.get(Profile, tr.profile_id)
    broker = db.get(Broker, tr.broker_id)
    if profile is None or broker is None:
        raise HTTPException(500, "Profil oder Broker fehlt (Datenbank inkonsistent)")
    return profile, broker


def _append_history(tr: TakedownRequest, text: str) -> None:
    append_history(tr, text)


def _init_request_letter(db, tr: TakedownRequest, profile: Profile, broker: Broker, law: LawBasis) -> None:
    """ref vergeben, Betreff/Text erzeugen, Ausgang-Entwurf füllen."""
    db.add(tr)
    db.flush()  # id für die Referenz
    tr.ref = f"req-{tr.id:08x}"
    tr.subject, tr.request_text = build_request_letter(profile, broker, law, tr.ref)
    tr.out_subject, tr.out_body = tr.subject, tr.request_text


PAGE_SIZE = 50


@router.get("/requests", response_class=HTMLResponse)
def list_requests(request: Request, status: str = "", page: int = 1):
    stmt = select(TakedownRequest).order_by(TakedownRequest.updated_at.desc())
    count_stmt = select(func.count()).select_from(TakedownRequest)
    if status:
        try:
            wanted = RequestStatus(status)
        except ValueError:
            wanted = None
        if wanted:
            stmt = stmt.where(TakedownRequest.status == wanted)
            count_stmt = count_stmt.where(TakedownRequest.status == wanted)
    with SessionLocal() as db:
        total = db.execute(count_stmt).scalar() or 0
        total_pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
        page = min(max(1, page), total_pages)
        rows = db.execute(
            stmt.offset((page - 1) * PAGE_SIZE).limit(PAGE_SIZE)
        ).scalars().all()
        broker_names = {
            b.id: b.name
            for b in db.execute(
                select(Broker.id, Broker.name).where(
                    Broker.id.in_([r.broker_id for r in rows] or [0])
                )
            ).all()
        }
        profile_names = {
            p.id: f"{p.first_name} {p.last_name}"
            for p in db.execute(
                select(Profile.id, Profile.first_name, Profile.last_name).where(
                    Profile.id.in_([r.profile_id for r in rows] or [0])
                )
            ).all()
        }
    return _templates().TemplateResponse(
        request,
        "requests.html",
        {
            "rows": rows,
            "broker_names": broker_names,
            "profile_names": profile_names,
            "status_filter": status,
            "page": page,
            "page_size": PAGE_SIZE,
            "total": total,
            "total_pages": total_pages,
            "statuses": [s.value for s in RequestStatus],
            "smtp_ready": smtp_ready(),
            "ollama_enabled": ollama_client.is_enabled(),
            "llm_backend": llm.active_backend(),
        },
    )


@router.get("/requests/new", response_class=HTMLResponse)
def new_request_form(
    request: Request,
    profile_id: int | None = None,
    broker_id: int | None = None,
):
    with SessionLocal() as db:
        profiles = db.execute(select(Profile).order_by(Profile.id)).scalars().all()
        brokers = db.execute(select(Broker).order_by(Broker.name)).scalars().all()
    return _templates().TemplateResponse(
        request,
        "request_form.html",
        {
            "profiles": profiles,
            "brokers": brokers,
            "preselect_profile": profile_id,
            "preselect_broker": broker_id,
            "laws": [l.value for l in LawBasis],
        },
    )


@router.post("/requests/create")
def create_request(
    profile_id: int = Form(...),
    broker_pk: int = Form(...),
    law_basis: str = Form(default=LawBasis.gdpr.value),
):
    with SessionLocal() as db:
        profile = db.get(Profile, profile_id)
        broker = db.get(Broker, broker_pk)
        if profile is None or broker is None:
            raise HTTPException(400, "Profil oder Broker ungültig")
        try:
            law = LawBasis(law_basis)
        except ValueError:
            law = LawBasis.generic
        tr = TakedownRequest(
            profile_id=profile_id,
            broker_id=broker_pk,
            status=RequestStatus.planned,
            law_basis=law,
        )
        _init_request_letter(db, tr, profile, broker, law)
        db.commit()
    return RedirectResponse(f"/requests/{tr.id}", status_code=303)


@router.get("/requests/{request_id}", response_class=HTMLResponse)
def show_request(request: Request, request_id: int):
    with SessionLocal() as db:
        tr = _get_request_or_404(db, request_id)
        profile, broker = _load_refs(db, tr)
        law = tr.law_basis
    return _templates().TemplateResponse(
        request,
        "request_detail.html",
        {
            "tr": tr,
            "profile": profile,
            "broker": broker,
            "law": law.value,
            "statuses": [s.value for s in RequestStatus],
            "smtp_ready": smtp_ready(),
            "ollama_enabled": ollama_client.is_enabled(),
            "llm_backend": llm.active_backend(),
        },
    )


@router.post("/requests/{request_id}/regenerate")
def regenerate_text(request_id: int, law_basis: str = Form(default="")):
    with SessionLocal() as db:
        tr = _get_request_or_404(db, request_id)
        profile, broker = _load_refs(db, tr)
        try:
            law = LawBasis(law_basis) if law_basis else tr.law_basis
        except ValueError:
            law = tr.law_basis
        tr.law_basis = law
        tr.subject, tr.request_text = build_request_letter(profile, broker, law, tr.ref)
        tr.out_subject, tr.out_body = tr.subject, tr.request_text
        tr.status = RequestStatus.planned
        tr.sent_at = None
        tr.escalation_stage = 0
        _append_history(tr, f"Anfragetext neu erzeugt ({law.value})")
        db.commit()
    return RedirectResponse(f"/requests/{request_id}", status_code=303)


@router.post("/requests/{request_id}/send")
def mark_sent(request_id: int):
    with SessionLocal() as db:
        tr = _get_request_or_404(db, request_id)
        _, broker = _load_refs(db, tr)
        if not broker.email:
            raise HTTPException(400, "Broker ohne E-Mail – Text manuell über Opt-out-Link senden")
        if not smtp_ready():
            raise HTTPException(400, "SMTP nicht konfiguriert (Einstellungen) – Text manuell kopieren")
        # Ausgang-Entwurf (Anfrage/Antwort/Mahnung/Final Notice) hat Vorrang.
        sending_outbox = bool(tr.out_body)
        subject = tr.out_subject or tr.subject or "Privacy Deletion Request"
        body = tr.out_body or tr.request_text
        try:
            result = send_request(broker.email, subject, body)
        except MailError as exc:
            raise HTTPException(400, str(exc))
        was_status = tr.status
        tr.out_subject, tr.out_body = "", ""
        now = utcnow()
        if was_status in (RequestStatus.planned, RequestStatus.wants_id, RequestStatus.wants_form):
            # Anfrage / ID-Verweigerung / Formular-Antwort raus → wieder „angefragt"
            tr.status = RequestStatus.sent
            if tr.sent_at is None:
                tr.sent_at = now
        elif was_status == RequestStatus.chased:
            # Mahnung raus → Stopp-Uhr läuft ab JETZT (Versandzeitpunkt, nicht Entwurf)
            tr.status = RequestStatus.sent
            tr.next_check_at = now + timedelta(days=SILENCE_DAYS)
        elif was_status == RequestStatus.final_notice:
            # Final Notice raus → 7-Tage-Frist ab Versandzeitpunkt
            tr.next_check_at = now + timedelta(days=NOTICE_DAYS)
        tr.response_note = result
        label = "Ausgang versendet" if sending_outbox else "Anfrage versendet"
        _append_history(tr, f"{label} an {broker.email} ({subject})")
        db.commit()
    return RedirectResponse(f"/requests/{request_id}", status_code=303)


@router.post("/requests/{request_id}/reply")
def reply_received(request_id: int, reply_text: str = Form(...)):
    with SessionLocal() as db:
        tr = _get_request_or_404(db, request_id)
        profile, broker = _load_refs(db, tr)
        try:
            process_reply(db, tr, profile, broker, reply_text)
        except ValueError as exc:
            raise HTTPException(400, str(exc))
    return RedirectResponse(f"/requests/{request_id}", status_code=303)


@router.post("/requests/{request_id}/ai-reply")
async def ai_reply_received(request_id: int, reply_text: str = Form(...)):
    """KI-Einordnung einer Broker-Antwort (OpenRouter/Ollama): das LLM wählt
    eine fdb-Kategorie (Forced-Choice), der Rest läuft durch die normale
    State-Maschine. Bei „unclear" nur Begründung, kein Statuswechsel."""
    try:
        kind, reason = await ai_classify_reply(reply_text)
    except llm.LLMError as exc:
        raise HTTPException(400, str(exc))
    with SessionLocal() as db:
        tr = _get_request_or_404(db, request_id)
        profile, broker = _load_refs(db, tr)
        if kind == "unclear":
            tr.reply_category = "unclear"
            tr.response_note = "KI-Einordnung unklar: " + (reason or "keine Begründung")
            append_history(tr, f"KI-Einordnung (unclear): {reason or '—'}")
            db.commit()
        else:
            process_reply(db, tr, profile, broker, reply_text, kind=kind, note_extra=reason)
    return RedirectResponse(f"/requests/{request_id}", status_code=303)


@router.post("/requests/{request_id}/noid")
def noid_flow(request_id: int):
    with SessionLocal() as db:
        tr = _get_request_or_404(db, request_id)
        profile, broker = _load_refs(db, tr)
        process_noid(db, tr, profile, broker)
    return RedirectResponse(f"/requests/{request_id}", status_code=303)


@router.post("/requests/{request_id}/status")
def set_status(request_id: int, status: str = Form(...)):
    with SessionLocal() as db:
        tr = _get_request_or_404(db, request_id)
        try:
            new_status = RequestStatus(status)
        except ValueError:
            raise HTTPException(400, f"Unbekannter Status: {status}")
        tr.status = new_status
        now = utcnow()
        if new_status == RequestStatus.sent:
            tr.sent_at = now
        if new_status == RequestStatus.confirmed:
            tr.response_at = now
        if new_status == RequestStatus.deleted:
            tr.deleted_at = now
            tr.next_check_at = now + timedelta(days=get_settings().recheck_days)
            tr.confirmation_pending = False
        if new_status == RequestStatus.resurfaced:
            tr.next_check_at = now + timedelta(days=7)
        _append_history(tr, f"Status → {new_status.value}")
        db.commit()
    return RedirectResponse(f"/requests/{request_id}", status_code=303)


@router.post("/requests/bulk-create")
def bulk_create(
    profile_id: int = Form(...),
    broker_pks: list[int] = Form(default=[]),
    law_basis: str = Form(default="DSGVO Art. 17"),
):
    try:
        law = LawBasis(law_basis)
    except ValueError:
        law = LawBasis.generic

    created = 0
    with SessionLocal() as db:
        profile = db.get(Profile, profile_id)
        if profile is None:
            raise HTTPException(400, "Profil ungültig")
        for broker_pk in broker_pks:
            broker = db.get(Broker, broker_pk)
            if broker is None:
                continue
            tr = TakedownRequest(
                profile_id=profile_id,
                broker_id=broker_pk,
                status=RequestStatus.planned,
                law_basis=law,
            )
            _init_request_letter(db, tr, profile, broker, law)
            created += 1
        db.commit()
    return RedirectResponse("/requests", status_code=303)


def _due_rows(db, now):
    rows = (
        db.execute(
            select(TakedownRequest)
            .where(TakedownRequest.next_check_at.is_not(None))
            .where(TakedownRequest.next_check_at <= now)
            .order_by(TakedownRequest.next_check_at)
        )
        .scalars()
        .all()
    )
    broker_names = {
        b.id: b.name
        for b in db.execute(
            select(Broker.id, Broker.name).where(
                Broker.id.in_([r.broker_id for r in rows] or [0])
            )
        ).all()
    }
    return rows, broker_names


@router.get("/rechecks", response_class=HTMLResponse)
def due_rechecks(request: Request):
    now = utcnow()
    with SessionLocal() as db:
        rows, broker_names = _due_rows(db, now)
    return _templates().TemplateResponse(
        request,
        "rechecks.html",
        {"rows": rows, "broker_names": broker_names, "now": now, "actions": None},
    )


@router.post("/rechecks/run")
def run_rechecks(request: Request):
    """Eskalationslauf: Mahnungen, Final Notices und Aufsichtsbehörden-Routen."""
    with SessionLocal() as db:
        actions = run_escalations(db)
        now = utcnow()
        rows, broker_names = _due_rows(db, now)
    return _templates().TemplateResponse(
        request,
        "rechecks.html",
        {
            "rows": rows,
            "broker_names": broker_names,
            "now": now,
            "actions": actions,
        },
    )


@router.get("/forms", response_class=HTMLResponse)
def forms_page(request: Request):
    """Broker, die nur ihr Web-Formular akzeptieren — mit Text zum Pasten."""
    with SessionLocal() as db:
        rows = (
            db.execute(
                select(TakedownRequest)
                .where(TakedownRequest.status == RequestStatus.wants_form)
                .order_by(TakedownRequest.updated_at.desc())
            )
            .scalars()
            .all()
        )
        broker_names = {
            b.id: b.name
            for b in db.execute(
                select(Broker.id, Broker.name).where(
                    Broker.id.in_([r.broker_id for r in rows] or [0])
                )
            ).all()
        }
    return _templates().TemplateResponse(
        request,
        "forms.html",
        {"rows": rows, "broker_names": broker_names},
    )


@router.get("/assistant", response_class=HTMLResponse)
def assistant_page(request: Request):
    s = get_settings()
    backend = llm.active_backend()
    return _templates().TemplateResponse(
        request, "assistant.html",
        {"llm_backend": backend,
         "llm_model": s.openrouter_model if backend == "openrouter" else s.ollama_model},
    )


@router.post("/assistant/ask")
async def assistant_ask(request: Request):
    form = await request.form()
    prompt = str(form.get("prompt", "")).strip()
    backend = llm.active_backend()
    if not prompt:
        s = get_settings()
        return _templates().TemplateResponse(
            request,
            "assistant.html",
            {"llm_backend": backend, "answer": None,
             "llm_model": s.openrouter_model if backend == "openrouter" else s.ollama_model,
             "error": "Bitte eine Frage eingeben."},
        )
    answer = ""
    error = ""
    try:
        answer = await llm.chat(prompt, ollama_client.SYSTEM_PROMPT)
    except llm.LLMError as exc:
        error = str(exc)
    model = get_settings().openrouter_model if backend == "openrouter" else get_settings().ollama_model
    return _templates().TemplateResponse(
        request,
        "assistant.html",
        {"llm_backend": backend, "answer": answer, "error": error,
         "prompt": prompt, "model": model, "llm_model": model},
    )
