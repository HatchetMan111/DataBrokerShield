import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from .auth import auth_middleware, is_authenticated, login_response, logout_response
from .config import BASE_DIR, get_settings
from .database import Base, SessionLocal, engine
from .seed import seed_brokers

settings = get_settings()

STATIC_DIR = BASE_DIR / "app" / "static"
TEMPLATE_DIR = BASE_DIR / "app" / "templates"

logger = logging.getLogger("brokershield")


def _rebuild_stale_status_check(conn) -> None:
    """Bestands-DBs mit veraltetem CHECK auf takedown_requests.status reparieren.

    Erzeugt eine SQLite-Enum-Spalte einen CHECK mit den Statuswerten von
    damals, schlägt jeder UPDATE auf einen neueren Status (z. B. 'mahnung')
    fehl. Tabelle wird dann einmalig neu aufgebaut (Daten bleiben erhalten,
    Spalten per ALTER vorher ergänzt). Normalfall ohne CHECK: no-op.
    """
    import re

    from sqlalchemy import text

    from .models import RequestStatus

    row = conn.execute(
        text("SELECT sql FROM sqlite_master WHERE type='table' AND name='takedown_requests'")
    ).first()
    if not row or not row[0]:
        return
    # Nur ein echtes CHECK (status IN (...)) zählt — 'next_check_at' enthält
    # sonst fälschlich das Wort CHECK im DDL-Text.
    match = re.search(r"CHECK\s*\(\s*status\s+IN\s*\(([^)]*)\)\)", row[0], re.I)
    if not match:
        return
    allowed = set(re.findall(r"'([^']*)'", match.group(1)))
    missing = [
        m for m in RequestStatus
        if m.name not in allowed and m.value not in allowed
    ]
    if not missing:
        return
    table = Base.metadata.tables["takedown_requests"]
    conn.execute(text("ALTER TABLE takedown_requests RENAME TO takedown_requests_migbak"))
    # Index-Namen wandern mit dem Rename mit -> vor dem Neuanlegen droppen,
    # sonst kollidiert CREATE INDEX der neuen Tabelle.
    for (idx_name,) in conn.execute(
        text(
            "SELECT name FROM sqlite_master WHERE type='index' "
            "AND tbl_name='takedown_requests_migbak' AND name NOT LIKE 'sqlite_%'"
        )
    ).all():
        conn.execute(text(f"DROP INDEX IF EXISTS {idx_name}"))
    table.create(bind=conn)
    old_cols = {
        r[1] for r in conn.execute(text("PRAGMA table_info(takedown_requests_migbak)"))
    }

    def _expr(col) -> str:
        if not col.nullable and col.name in old_cols:
            # Altzeilen dürfen NULLs in heute NOT-NULL-Spalten haben → Default greift
            if col.name == "status":
                return "COALESCE(status, 'planned')"
            if col.name == "law_basis":
                return "COALESCE(law_basis, 'gdpr')"
            if col.name in ("confirmation_pending", "escalation_stage"):
                return f"COALESCE({col.name}, 0)"
            if col.name.endswith("_at"):
                return f"COALESCE({col.name}, CURRENT_TIMESTAMP)"
            return f"COALESCE({col.name}, '')"
        return col.name

    common = [c for c in table.columns if c.name in old_cols]
    cols = ", ".join(c.name for c in common)
    exprs = ", ".join(_expr(c) for c in common)
    conn.execute(
        text(
            f"INSERT INTO takedown_requests ({cols}) "
            f"SELECT {exprs} FROM takedown_requests_migbak"
        )
    )
    conn.execute(text("DROP TABLE takedown_requests_migbak"))


def ensure_schema() -> None:
    """create_all + Migration für Bestandsdatenbanken.

    Neue fdb-Engine-Spalten (ref, subject, out_*, escalation_*, reply_*)
    werden per ALTER TABLE ergänzt; bestehende Anfragen erhalten eine
    Referenz req-xxxxxxxx, damit Broker-Antworten zuordenbar bleiben.
    """
    Base.metadata.create_all(bind=engine)
    if settings.db_is_memory:
        return
    from sqlalchemy import text

    wanted = {
        "ref": "VARCHAR(12) DEFAULT ''",
        "subject": "VARCHAR(255) DEFAULT ''",
        "out_subject": "VARCHAR(255) DEFAULT ''",
        "out_body": "TEXT DEFAULT ''",
        "escalation_stage": "INTEGER DEFAULT 0",
        "reply_category": "VARCHAR(32) DEFAULT ''",
        "reply_kinds": "JSON",
    }
    with engine.connect() as conn:
        cols = {row[1] for row in conn.execute(text("PRAGMA table_info(takedown_requests)"))}
        for name, ddl in wanted.items():
            if name not in cols:
                conn.execute(text(f"ALTER TABLE takedown_requests ADD COLUMN {name} {ddl}"))
        _rebuild_stale_status_check(conn)
        conn.execute(
            text(
                "UPDATE takedown_requests SET ref = 'req-' || printf('%08x', id) "
                "WHERE ref IS NULL OR ref = ''"
            )
        )
        conn.commit()


def seed_if_empty() -> int:
    with SessionLocal() as db:
        from sqlalchemy import func, select

        from .models import Broker
        count = db.execute(select(func.count()).select_from(Broker)).scalar() or 0
    if count == 0:
        return seed_brokers()
    return 0


@asynccontextmanager
async def lifespan(_: FastAPI):
    STATIC_DIR.mkdir(parents=True, exist_ok=True)
    TEMPLATE_DIR.mkdir(parents=True, exist_ok=True)
    ensure_schema()
    inserted = seed_if_empty()
    if inserted:
        logger.info("Seed: %d Broker eingefügt", inserted)
    if settings.fdb_file:
        try:
            from .seed_fdb import import_fdb

            stats = import_fdb(settings.fdb_file)
            logger.info(
                "fdb-Import: %d neu, %d ergänzt, %d doppelt",
                stats["inserted"], stats["updated"], stats["merged"],
            )
        except (FileNotFoundError, ValueError) as exc:
            logger.warning("fdb-Import übersprungen: %s", exc)
    yield


app = FastAPI(title=settings.app_name, lifespan=lifespan)
app.middleware("http")(auth_middleware)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

from .routers import brokers, dashboard, profiles, requests, settings as settings_routes, system  # noqa: E402

app.include_router(dashboard.router)
app.include_router(profiles.router)
app.include_router(brokers.router)
app.include_router(requests.router)
app.include_router(settings_routes.router)
app.include_router(system.router)


@app.get("/login")
async def login_page(request: Request):
    if is_authenticated(request):
        return RedirectResponse("/", status_code=303)
    from fastapi.templating import Jinja2Templates

    templates = Jinja2Templates(directory=str(TEMPLATE_DIR))
    return templates.TemplateResponse(request, "login.html", {"error": ""})


@app.post("/login")
async def login_submit(request: Request):
    form = await request.form()
    resp = login_response(str(form.get("password", "")))
    if resp is None:
        from fastapi.templating import Jinja2Templates

        templates = Jinja2Templates(directory=str(TEMPLATE_DIR))
        return templates.TemplateResponse(
            request,
            "login.html",
            {"error": "Passwort falsch"},
            status_code=401,
        )
    return resp


@app.get("/logout")
def logout():
    return logout_response()


@app.get("/healthz")
def healthz():
    return {"status": "ok"}


@app.get("/help", response_class=HTMLResponse)
def help_page(request: Request):
    from fastapi.templating import Jinja2Templates
    templates = Jinja2Templates(directory=str(TEMPLATE_DIR))
    return templates.TemplateResponse(request, "help.html")
