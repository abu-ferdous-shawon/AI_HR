import base64
import binascii
import logging
import time
import uuid
from collections import OrderedDict
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from threading import Lock
from typing import Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi import Path as PathParam
from fastapi.responses import FileResponse, Response
from fastapi.security import APIKeyHeader
from pydantic import BaseModel, ConfigDict, Field, JsonValue, ValidationError

from app.config import settings
from app.agent.orchestrator import run_agent
from app.auth.frappe_session import identify_user
from app.frappe_client.client import FrappeError, enforce_user_login, get_frappe_client
from app.core.llm.base import ImageData, LLMBusy, LLMError, Message
from app.core.answer_text import strip_source_references
from app.core.masking import TOKEN_RE, Vault
from app.core import audit, gateway, sites
from app.core.hardening import OriginGuard, assert_safe_config, docs_settings, parse_origins
from app.core.reports import get_report, require_export_permission
from app.auth.credentials import Credentials, extract_credentials, use_credentials
from app.auth.security import AccessDenied, UserContext, build_context, has_role, resolve_context
from app.core.media import get_picture
from app.core import speech
from starlette.concurrency import run_in_threadpool
from app.registry import get_profile
from app.registry.review import masking_review
from app.tools.registry import load_all_tools
from app.core.secret_store import PLAINTEXT_SEEN
from app.core.turn_trace import TurnTrace, capture_turn
from app.knowledge_packs.loader import active_packs
from app.mutations.confirmation import bind, confirmations, execute_mutation
from app.mutations import record_form
from app.mutations.service import MutationFailure, MutationRequest, Name, Operation, frappe_failure, prepare_mutation

for noisy in ("httpx", "httpcore", "urllib3", "google_genai"):
    logging.getLogger(noisy).setLevel(logging.WARNING)
log = logging.getLogger("hr_ai.api")

@asynccontextmanager
async def lifespan(_app):
    audit.setup_app_logging()
    audit.configure()
    for site in sites.get_sites().values():      # a bad sites file stops startup here
        packs = active_packs(site)
        log.info("site %s -> %s (hosts: %s)", site.name, site.frappe_url,
                 ", ".join(site.hosts) or "any")
        log.info("site %s knowledge packs: %s", site.name,
                 ", ".join(pack.pack_name for pack in packs) or "none")
    if PLAINTEXT_SEEN:
        names = ", ".join(sorted(PLAINTEXT_SEEN))
        if settings.require_encrypted_secrets:
            raise RuntimeError("REQUIRE_ENCRYPTED_SECRETS is on, but these secrets are "
                               f"plain text: {names}")
        if settings.environment.strip().lower() == "production":
            log.warning("These secrets are stored as plain text: %s", names)
    load_all_tools()                      # a bad profile or tool stops startup here
    enforce_user_login(settings.frappe_auth_mode == "user_session")
    for problem in masking_review(get_profile()):
        log.warning("profile review: %s", problem)
    yield
    audit.close()


_ORIGINS = parse_origins(settings.allowed_origins)
assert_safe_config(settings.environment, settings.dev_mode, _ORIGINS)   # refuse unsafe start
app = FastAPI(title="HR AI Backend", lifespan=lifespan, **docs_settings(settings.environment))
gateway.install(app)
@app.middleware("http")
async def choose_site(request: Request, call_next):
    """The Host header picks the site. Unknown hosts get the default site."""
    with sites.use_site(sites.site_for_host(request.headers.get("host")).name):
        return await call_next(request)


app.add_middleware(OriginGuard, allowed=_ORIGINS)
STATIC_DIR = Path(__file__).resolve().parent / "static"

if settings.dev_mode:
    log.warning("DEV_MODE is ON: browsers on this machine can chat as any "
                "active employee. Never use this on a shared server.")
    audit.setup_app_logging()
    audit.configure()
    log.info("ERP access mode: %s", settings.frappe_auth_mode)
if settings.dev_mode and settings.frappe_auth_mode == "user_session":
    log.warning("Dev-mode requests have no login of their own, so they read data "
                "with the service account.")

# ---------- who is asking ----------

api_key_header = APIKeyHeader(
    name="Authorization", auto_error=False,
    description="The signed-in person's Frappe API token: token <api_key>:<api_secret>",
)


def _dev_active(request: Request) -> bool:
    """Dev mode counts only if it is switched on AND the caller is this machine."""
    if not settings.dev_mode:
        return False
    host = request.client.host if request.client else "unknown"
    if gateway.is_proxied(request):      # behind a web server every caller looks local
        log.warning("DEV_MODE is on, but the request came through a proxy, so it was refused.")
        return False
    if host in ("127.0.0.1", "::1"):
        return True
    log.warning("DEV_MODE is on, but a request came from %s (not localhost), "
                "so dev mode was refused.", host)
    return False

def _auth_audit(request: Request, ip: str, status: int, reason: str) -> None:
    audit.record("auth_failed", request_id=getattr(request.state, "request_id", "-"),
                 ip=ip, status=status, reason=reason)   # never the credentials


def _audit_download(request: Request, ctx: UserContext, kind: str, found: bool) -> None:
    audit.record("download", request_id=getattr(request.state, "request_id", "-"),
                 kind=kind, user=ctx.user_id, employee=ctx.employee_id,
                 status="ok" if found else "not_found")


def current_user(request: Request,
                 authorization: str | None = Depends(api_key_header),
                 cookie: str | None = Header(default=None),
                 x_dev_employee: str | None = Header(default=None)) -> UserContext:
    # Testing shortcut (see above). Skipped unless dev mode is active.
    if x_dev_employee and _dev_active(request):
        cfg = get_profile().employee
        try:
            with use_credentials(None):      # dev shortcut: the service account, on purpose
                rows = get_frappe_client().get_list(
                    cfg.doctype, ["name", cfg.name_field],
                    filters={"name": x_dev_employee, cfg.status_field: cfg.active_value}, limit=1)
        except FrappeError as exc:
            log.warning("Dev employee lookup failed: %s", exc)
            raise HTTPException(status_code=503, detail="The HR system is not reachable right now.")
        if not rows:
            raise HTTPException(status_code=403, detail="Unknown or inactive employee.")
        return build_context(f"dev:{rows[0]['name']}", rows[0]["name"],
                             display_name=rows[0].get(cfg.name_field))

    # The real path: ask Frappe who these credentials belong to.
    ip = gateway.client_ip(request) if request is not None else "unknown"
    wait = gateway.auth_failures.blocked(ip)
    if wait:
        _auth_audit(request, ip, 429, "locked_out")
        raise HTTPException(status_code=429, detail=gateway.wait_message(wait),
                            headers={"Retry-After": str(wait)})
    try:
        user_id = identify_user(authorization, cookie)
    except AccessDenied as exc:
        gateway.auth_failures.hit(ip)
        _auth_audit(request, ip, 401, "bad_login")
        raise HTTPException(status_code=401, detail=str(exc))
    except FrappeError as exc:
        log.warning("Login check failed: %s", exc)
        _auth_audit(request, ip, 503, "erp_unreachable")
        raise HTTPException(status_code=503, detail="The HR system is not reachable right now.")
    creds = extract_credentials(authorization, cookie)
    if creds is None and settings.frappe_auth_mode == "user_session":
        gateway.auth_failures.hit(ip)          # a valid login we cannot forward: refuse, never downgrade
        _auth_audit(request, ip, 401, "no_usable_credentials")
        raise HTTPException(status_code=401, detail="Your sign-in is not valid.")
    try:
        return resolve_context(user_id, creds)
    except AccessDenied as exc:
        gateway.auth_failures.hit(ip)
        _auth_audit(request, ip, 403, "no_employee")
        raise HTTPException(status_code=403, detail=str(exc))
    except FrappeError as exc:
        log.warning("Employee lookup failed: %s", exc)
        if exc.status_code in (401, 403):
            reason = "integration_login_rejected" if exc.status_code == 401 else "integration_employee_read_denied"
            _auth_audit(request, ip, 503, reason)
            log.warning("Verified browser login, but Frappe rejected the backend integration "
                        "account's Employee lookup. Check the site credentials and permissions.")
            raise HTTPException(
                status_code=503,
                detail="The HR integration could not verify your employee record. Please contact the administrator.",
            ) from None
        _auth_audit(request, ip, 503, "erp_unreachable")
        raise HTTPException(status_code=503, detail="The HR system is not reachable right now.")


def request_credentials(authorization: str | None = Depends(api_key_header),
                        cookie: str | None = Header(default=None),
                        x_frappe_csrf_token: str | None = Header(default=None)) -> Credentials | None:
    """The caller's own ERP login, from the same headers the login check used."""
    return extract_credentials(authorization, cookie, x_frappe_csrf_token)


def _is_dev(ctx: UserContext) -> bool:
    """Contexts built by the dev shortcut (localhost only) carry this prefix."""
    return ctx.user_id.startswith("dev:")


def _uses_user_session(ctx: UserContext) -> bool:
    return not _is_dev(ctx) and (
        settings.frappe_auth_mode == "user_session" or ctx.employee_id is None
    )


# ---------- conversation memory (in the server's RAM) ----------

MAX_CONVERSATIONS = 500   # oldest are dropped beyond this
KEEP_USER_TURNS = 6       # how many recent questions the model remembers
_store: OrderedDict[tuple[str, str, str], tuple[list[Message], Vault, record_form.RecordForm | None]] = OrderedDict()
_lock = Lock()


def trim(messages: list[Message]) -> list[Message]:
    """Keep the last few questions, cutting only between whole turns."""
    starts = [i for i, m in enumerate(messages) if m.role == "user"]
    return messages[starts[-KEEP_USER_TURNS]:] if len(starts) > KEEP_USER_TURNS else messages


def _signed_in_history(messages: list[Message]) -> list[Message]:
    """Keep question context without carrying Frappe results or their vault into another turn."""
    return [Message("user", TOKEN_RE.sub("[redacted]", message.text))
            for message in messages if message.role == "user"][-KEEP_USER_TURNS:]


def _save_conversation(key: tuple[str, str, str], history: list[Message], vault: Vault,
                       form: record_form.RecordForm | None = None) -> None:
    """Update conversation history while the caller holds the store lock."""
    _store[key] = (history, vault, form)
    _store.move_to_end(key)
    while len(_store) > MAX_CONVERSATIONS:
        _store.popitem(last=False)


# ---------- the web page ----------

PAGE_HEADERS = {
    "Cache-Control": "no-cache",
    "Content-Security-Policy": "default-src 'self'; img-src 'self' data: blob:; "
                               "style-src 'self' 'unsafe-inline'; "
                               "script-src 'self' 'unsafe-inline'",
    "Permissions-Policy": "microphone=(self)",
    "X-Content-Type-Options": "nosniff",
}


@app.get("/", include_in_schema=False)
def home():
    return FileResponse(STATIC_DIR / "index.html", headers=PAGE_HEADERS)


@app.get("/widget-preview", include_in_schema=False)
def widget_preview(request: Request):
    peer = request.client.host if request.client else None
    if settings.environment.strip().lower() == "production" or peer not in gateway.LOCAL or gateway.is_proxied(request):
        raise HTTPException(status_code=404)
    return FileResponse(STATIC_DIR / "widget_preview.html", headers=PAGE_HEADERS)


@app.get("/ai_chat.js", include_in_schema=False)
def widget_script():
    """The chat widget. Public on purpose: it holds no data and no secrets."""
    return FileResponse(STATIC_DIR / "ai_chat.js", media_type="application/javascript",
                        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "no-cache"})


@app.get("/mutation_confirmation.js", include_in_schema=False)
def mutation_confirmation_script():
    return FileResponse(STATIC_DIR / "mutation_confirmation.js", media_type="application/javascript",
                        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "no-cache"})


@app.get("/create_record_form.js", include_in_schema=False)
def create_record_form_script():
    return FileResponse(STATIC_DIR / "create_record_form.js", media_type="application/javascript",
                        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "no-cache"})


@app.get("/chat_message.js", include_in_schema=False)
def chat_message_script():
    return FileResponse(STATIC_DIR / "chat_message.js", media_type="application/javascript",
                        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "no-cache"})


@app.get("/voice_input.js", include_in_schema=False)
def voice_input_script():
    return FileResponse(STATIC_DIR / "voice_input.js", media_type="application/javascript",
                        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "no-cache"})


@app.get("/config", include_in_schema=False)
def page_config(request: Request):
    return {"dev": _dev_active(request)}


@app.get("/chat/welcome", include_in_schema=False)
def chat_welcome(ctx: UserContext = Depends(current_user)):
    return {"display_name": ctx.display_name}


@app.get("/dev/employees", include_in_schema=False)
def dev_employees(request: Request):
    if not _dev_active(request):
        raise HTTPException(status_code=404)
    try:
        with use_credentials(None):
            rows = get_frappe_client().get_list(
                "Employee", ["name", "employee_name"], filters={"status": "Active"}, limit=100)
    except FrappeError as exc:
        log.warning("Dev employee list failed: %s", exc)
        raise HTTPException(status_code=503, detail="The HR system is not reachable right now.")
    return [{"id": r["name"], "name": (r.get("employee_name") or "").strip()} for r in rows]


# ---------- images ----------

MAX_IMAGE_BYTES = 4 * 1024 * 1024
SIGNATURES = {
    "image/jpeg": (b"\xff\xd8\xff",),
    "image/png": (b"\x89PNG\r\n\x1a\n",),
    "image/gif": (b"GIF87a", b"GIF89a"),
}


def _looks_like(mime: str, raw: bytes) -> bool:
    """The file's first bytes must match what it claims to be."""
    if mime == "image/webp":
        return raw[:4] == b"RIFF" and raw[8:12] == b"WEBP"
    return any(raw.startswith(sig) for sig in SIGNATURES[mime])


def decode_images(items: list["ImageIn"]) -> list[ImageData]:
    out: list[ImageData] = []
    for item in items:
        try:
            raw = base64.b64decode(item.data, validate=True)
        except (binascii.Error, ValueError):
            raise HTTPException(status_code=422, detail="An attached image could not be read.")
        if len(raw) > MAX_IMAGE_BYTES:
            raise HTTPException(status_code=413, detail="An attached image is too large (limit 4 MB).")
        if not _looks_like(item.mime_type, raw):
            raise HTTPException(status_code=422, detail="The attached file is not a valid image.")
        out.append(ImageData(item.mime_type, raw))
    return out


# ---------- chat ----------

class ImageIn(BaseModel):
    mime_type: Literal["image/jpeg", "image/png", "image/webp", "image/gif"]
    data: str = Field(min_length=1, max_length=6_000_000)  # base64 text


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=1000)
    conversation_id: str | None = Field(default=None, max_length=64,
                                        pattern=r"^[A-Za-z0-9_-]+$")
    images: list[ImageIn] = Field(default_factory=list, max_length=3)
    debug: bool = False
    guided_create: bool = False
    guided_forms: bool = False


class FileInfo(BaseModel):
    id: str
    name: str
    rows: int | None = None


class PictureInfo(BaseModel):
    id: str
    name: str
    caption: str = ""


class MutationChange(BaseModel):
    field: str
    before: JsonValue
    after: JsonValue


class MutationCard(BaseModel):
    token: str
    operation: Operation
    doctype: str
    document_name: str | None
    changes: list[MutationChange]
    expires_at: str


class MutationDecision(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    token: str = Field(pattern=r"^[A-Za-z0-9_-]{43}$")
    conversation_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    decision: Literal["confirm", "discard"]


class MutationResult(BaseModel):
    state: Literal["executed", "discarded"]
    operation: Operation
    doctype: str
    document_name: str | None
    answer: str


class CreateRecordProposal(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)

    conversation_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{1,64}$")
    doctype: Name
    operation: record_form.FormOperation = "create"
    name: Name | None = None
    modified: str | None = Field(default=None, min_length=1, max_length=80)
    payload: dict[str, JsonValue] = Field(max_length=24)


class ChatDebug(BaseModel):
    session_id: str
    rewritten_query: dict[str, JsonValue]
    schemas: dict[str, list[dict[str, JsonValue]]]
    reports: dict[str, list[dict[str, JsonValue]]]
    tool_calls: list[dict[str, JsonValue]]
    retry_count: int
    latency_ms: int
    error_trace: list[dict[str, JsonValue]]


class ChatResponse(BaseModel):
    answer: str
    conversation_id: str
    files: list[FileInfo] = Field(default_factory=list)
    pictures: list[PictureInfo] = Field(default_factory=list)
    confirmation: MutationCard | None = Field(default=None, exclude_if=lambda value: value is None)
    form: record_form.RecordForm | None = Field(default=None, exclude_if=lambda value: value is None)
    debug: ChatDebug | None = Field(default=None, exclude_if=lambda value: value is None)


_PROPOSAL_REPLIES = {"reviewed", "i reviewed it", "confirm", "yes confirm", "yes", "discard"}


@app.get("/health")
def health():
    return {"status": "ok"}


# A plain "def" (not async): FastAPI runs it in a worker thread, so one slow
# model call does not freeze the other users' requests.
def _audit_chat(request: Request, ctx: UserContext, cid: str, body: ChatRequest,
                image_count: int, status: str, started: float, trace: TurnTrace, result=None) -> int:
    """One audit line per chat, including a structural summary of the rewritten query."""
    latency_ms = round((time.monotonic() - started) * 1000)
    if status != "ok":
        trace.error("chat", status)
    calls = trace.tool_calls or [audit.tool_entry(t) for t in (result.tool_log if result else [])]
    audit.record(
        "chat", request_id=getattr(request.state, "request_id", "-"),
        ip=gateway.client_ip(request), site=sites.current_site().name,
        user=ctx.user_id, employee=ctx.employee_id,
        roles=list(ctx.roles), role_source=ctx.role_source, conversation=cid, session_id=cid,
        status=status, duration_ms=latency_ms, latency_ms=latency_ms,
        message_chars=len(body.message), images=image_count,
        rewritten_query=trace.query_summary(), matched_doctypes=trace.matched_doctypes,
        matched_reports=trace.matched_reports, tools=calls, tool_calls=calls,
        retry_count=trace.retry_count, error_trace=trace.error_trace,
        files=len(result.files) if result else 0,
        pictures=len(result.pictures) if result else 0)
    return latency_ms


def _chat_debug(body: ChatRequest, ctx: UserContext, own_login: Credentials | None,
                cid: str, trace: TurnTrace, latency_ms: int) -> ChatDebug | None:
    if not (body.debug and own_login and ctx.role_source in {"session", "key"}
            and has_role(ctx, ("System Manager",))):
        return None
    return ChatDebug(session_id=cid, rewritten_query=trace.query_summary(verified_only=True),
                     schemas=trace.schemas, reports=trace.reports, tool_calls=trace.tool_calls,
                     retry_count=trace.retry_count, latency_ms=latency_ms, error_trace=trace.error_trace)


# A plain "def" (not async): FastAPI runs it in a worker thread, so one slow
# model call does not freeze the other users' requests.
@app.post("/chat", response_model=ChatResponse)
def chat(request: Request, body: ChatRequest, ctx: UserContext = Depends(current_user),
         creds: Credentials | None = Depends(request_credentials)):
    started = time.monotonic()
    cid = body.conversation_id or uuid.uuid4().hex
    trace = TurnTrace()
    uses_user_session = _uses_user_session(ctx)
    if uses_user_session and creds is None:
        _auth_audit(request, gateway.client_ip(request), 401, "no_usable_credentials")
        raise HTTPException(status_code=401, detail="Your sign-in is not valid.")
    wait = gateway.chat_limiter.hit(ctx.user_id)
    if wait:
        _audit_chat(request, ctx, cid, body, 0, "rate_limited", started, trace)
        raise HTTPException(status_code=429, detail=gateway.wait_message(wait),
                            headers={"Retry-After": str(wait)})
    try:
        images = decode_images(body.images)
    except HTTPException as exc:
        _audit_chat(request, ctx, cid, body, len(body.images),
                    f"rejected_{exc.status_code}", started, trace)
        raise
    own_login = creds if uses_user_session else None
    key = (sites.current_site().name, ctx.user_id, cid)
    with _lock:
        saved = _store.get(key)
    saved_form = saved[2] if saved else None
    if (saved_form and own_login and settings.frappe_auth_mode == "user_session"
            and (body.guided_forms or body.guided_create)
            and not images and record_form.is_form_follow_up(body.message)):
        trace.intent = "record_form"
        trace.matched_doctypes = [saved_form.doctype]
        latency = _audit_chat(request, ctx, cid, body, 0, "ok", started, trace)
        return ChatResponse(
            answer=f"Continue filling in the {saved_form.doctype} form.",
            conversation_id=cid, form=saved_form,
            debug=_chat_debug(body, ctx, own_login, cid, trace, latency),
        )
    reply = " ".join(body.message.casefold().strip().rstrip(".!").replace(",", " ").split())
    if (own_login and settings.frappe_auth_mode == "user_session" and body.conversation_id
            and not images and reply in _PROPOSAL_REPLIES):
        pending = confirmations.pending_card(bind(ctx, cid, own_login))
        if pending is not None:
            card = MutationCard(**pending)
            trace.intent = "confirmation"
            trace.matched_doctypes = [card.doctype]
            latency = _audit_chat(request, ctx, cid, body, 0, "ok", started, trace)
            return ChatResponse(
                answer=f"Click Confirm {card.operation} below to apply the change or Discard to dismiss it.",
                conversation_id=cid, confirmation=card,
                debug=_chat_debug(body, ctx, own_login, cid, trace, latency),
            )
    history, vault = (list(saved[0]), saved[1]) if saved else ([], None)
    if own_login:
        history, vault = _signed_in_history(history), None
    try:
        with use_credentials(own_login), capture_turn(trace):
            options = {}
            if body.guided_create or body.guided_forms:
                options["guided_create"] = True
            if body.guided_forms:
                options["guided_update"] = True
            result = run_agent(body.message, ctx, history=history, vault=vault, images=images, **options)
    except LLMBusy:
        log.warning("LLM busy for %s", ctx.user_id)
        _audit_chat(request, ctx, cid, body, len(images), "llm_busy", started, trace)
        raise HTTPException(status_code=503,
                            detail="The assistant is busy right now. Please try again in a minute.")
    except LLMError:
        log.error("LLM failure for %s", ctx.user_id)
        _audit_chat(request, ctx, cid, body, len(images), "llm_error", started, trace)
        raise HTTPException(status_code=503,
                            detail="The assistant is unavailable right now. Please try again.")
    except Exception:
        _audit_chat(request, ctx, cid, body, len(images), "internal_error", started, trace)
        raise
    with _lock:
        if own_login:
            _save_conversation(key, _signed_in_history(result.messages), Vault(),
                               result.record_form.model_copy(update={"payload": {}}) if result.record_form else None)
        else:
            _save_conversation(key, trim(result.messages), result.vault)

    card = None
    if result.mutation:
        try:
            card = MutationCard(**confirmations.issue(bind(ctx, cid, own_login), result.mutation))
        except MutationFailure as exc:
            _audit_chat(request, ctx, cid, body, len(images), "proposal_rejected", started, trace, result)
            raise HTTPException(status_code=exc.status, detail=str(exc)) from None
        audit.record("mutation", decision="propose", state="pending", site=sites.current_site().name,
                     user=ctx.user_id, conversation=cid, operation=card.operation, doctype=card.doctype)
    latency = _audit_chat(request, ctx, cid, body, len(images), "ok", started, trace, result)
    return ChatResponse(answer=strip_source_references(result.answer), conversation_id=cid, confirmation=card,
                        form=result.record_form,
                        files=[FileInfo(**f) for f in result.files],
                        pictures=[PictureInfo(**p) for p in result.pictures],
                        debug=_chat_debug(body, ctx, own_login, cid, trace, latency))


@contextmanager
def _record_form_login(ctx: UserContext, creds: Credentials | None):
    if creds is None or settings.frappe_auth_mode != "user_session" or _is_dev(ctx):
        raise HTTPException(403, "Sign in with your own Frappe account to change a record.")
    try:
        with use_credentials(creds):
            yield get_frappe_client()
    except FrappeError as exc:
        failure = frappe_failure(exc)
        raise HTTPException(failure.status, str(failure)) from None
    except MutationFailure as exc:
        raise HTTPException(exc.status, str(exc)) from None


@app.get("/chat/create-form")
@app.get("/chat/record-form")
def create_record_schema(doctype: Name = Query(), ctx: UserContext = Depends(current_user),
                         creds: Credentials | None = Depends(request_credentials),
                         operation: record_form.FormOperation = "create", name: Name | None = None):
    with _record_form_login(ctx, creds) as client:
        return record_form.form_schema(client, ctx, doctype, operation, name)


@app.get("/chat/create-form/choices")
@app.get("/chat/record-form/choices")
def create_record_choices(
    doctype: Name = Query(),
    field: str = Query(pattern=r"^[a-zA-Z0-9_]+(?:\.[a-zA-Z0-9_]+)?$", max_length=140),
    q: str = Query(default="", max_length=140),
    company: str | None = Query(default=None, max_length=140),
    ctx: UserContext = Depends(current_user),
    creds: Credentials | None = Depends(request_credentials),
    start: int = Query(default=0, ge=0, le=10000),
    operation: record_form.FormOperation = "create",
):
    with _record_form_login(ctx, creds) as client:
        wait = gateway.form_limiter.hit(f"{sites.current_site().name}:{ctx.user_id}")
        if wait:
            raise HTTPException(429, gateway.wait_message(wait), headers={"Retry-After": str(wait)})
        return {"choices": record_form.link_choices(client, ctx, doctype, field, q.strip(), company, start, operation)}


@app.get("/chat/record-form/records")
def update_record_choices(
    doctype: Name = Query(), q: str = Query(default="", max_length=140),
    start: int = Query(default=0, ge=0, le=10000),
    ctx: UserContext = Depends(current_user), creds: Credentials | None = Depends(request_credentials),
):
    with _record_form_login(ctx, creds) as client:
        wait = gateway.form_limiter.hit(f"{sites.current_site().name}:{ctx.user_id}")
        if wait:
            raise HTTPException(429, gateway.wait_message(wait), headers={"Retry-After": str(wait)})
        return {"choices": record_form.draft_choices(client, ctx, doctype, q.strip(), start)}


@app.post("/chat/create-form")
@app.post("/chat/record-form")
def propose_record_creation(body: CreateRecordProposal, ctx: UserContext = Depends(current_user),
                            creds: Credentials | None = Depends(request_credentials)):
    cid = body.conversation_id or uuid.uuid4().hex
    with _record_form_login(ctx, creds) as client:
        wait = gateway.chat_limiter.hit(ctx.user_id)
        if wait:
            raise HTTPException(429, gateway.wait_message(wait), headers={"Retry-After": str(wait)})
        try:
            request = MutationRequest(operation=body.operation, doctype=body.doctype, name=body.name, payload=body.payload)
        except ValidationError:
            raise HTTPException(422, "Check the field values and table rows.") from None
        prepared = prepare_mutation(client, ctx, request)
        if body.operation == "update" and prepared.modified != body.modified:
            raise MutationFailure(409, "The record changed after the edit form loaded. Close this form and reopen the record.")
        card = MutationCard(**confirmations.issue(bind(ctx, cid, creds), prepared))
    audit.record("mutation", decision="propose", state="pending", site=sites.current_site().name,
                 user=ctx.user_id, conversation=cid, operation=card.operation, doctype=card.doctype)
    return {"conversation_id": cid, "confirmation": card}


@app.post("/chat/confirm", response_model=MutationResult)
def confirm_change(body: MutationDecision, ctx: UserContext = Depends(current_user),
                   creds: Credentials | None = Depends(request_credentials)):
    if creds is None or settings.frappe_auth_mode != "user_session" or _is_dev(ctx):
        raise HTTPException(status_code=403, detail="Sign in with your own Frappe account to confirm a change.")
    wait = gateway.chat_limiter.hit(ctx.user_id)
    if wait:
        raise HTTPException(status_code=429, detail=gateway.wait_message(wait), headers={"Retry-After": str(wait)})
    event = {"site": sites.current_site().name, "user": ctx.user_id,
             "conversation": body.conversation_id, "decision": body.decision}
    try:
        with use_credentials(creds):
            result = execute_mutation(body.token, ctx, body.conversation_id, get_frappe_client(),
                                      discard=body.decision == "discard")
    except MutationFailure as exc:
        audit.record("mutation", **event, state="rejected", status=exc.status)
        raise HTTPException(status_code=exc.status, detail=str(exc)) from None
    if result["state"] == "executed" and result["operation"] in ("create", "update"):
        key = (sites.current_site().name, ctx.user_id, body.conversation_id)
        with _lock:
            saved = _store.get(key)
            if (saved and saved[2] and saved[2].doctype == result["doctype"]
                    and saved[2].operation == result["operation"]):
                _save_conversation(key, saved[0], saved[1])
    audit.record("mutation", **event, state=result["state"],
                 operation=result["operation"], doctype=result["doctype"])
    return MutationResult(**result)


@app.get("/reports/{report_id}")
def download_report(request: Request,
                    report_id: str = PathParam(pattern=r"^[0-9a-f]{32}$"),
                    ctx: UserContext = Depends(current_user),
                    creds: Credentials | None = Depends(request_credentials)):
    stored = get_report(report_id, ctx.user_id)  # only the person who asked gets it
    if stored is None:
        _audit_download(request, ctx, "report", False)
        raise HTTPException(status_code=404, detail="This report is no longer available.")
    if not creds or _is_dev(ctx):
        raise HTTPException(status_code=403, detail="A signed-in Frappe session is required to download reports.")
    try:
        with use_credentials(creds):
            require_export_permission(stored.permission_doctype)
    except AccessDenied as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from None
    except FrappeError as exc:
        if exc.status_code in (401, 403) or exc.error_type == "PermissionError":
            raise HTTPException(status_code=403, detail="Frappe denied access to this export.") from None
        raise HTTPException(status_code=503, detail="Could not verify the report permissions with Frappe.") from None
    _audit_download(request, ctx, "report", True)
    return FileResponse(stored.path, filename=stored.name, headers={"Cache-Control": "private, no-store"})

@app.get("/pictures/{picture_id}")
def show_picture(request: Request,
                 picture_id: str = PathParam(pattern=r"^[0-9a-f]{32}$"),
                 ctx: UserContext = Depends(current_user)):
    picture = get_picture(picture_id, ctx.user_id)  # only the person who asked gets it
    _audit_download(request, ctx, "picture", picture is not None)  # only the person who asked gets it
    if picture is None:
        raise HTTPException(status_code=404, detail="This picture is no longer available.")
    return Response(content=picture.data, media_type=picture.mime,
                    headers={"Cache-Control": "private, no-store",
                             "X-Content-Type-Options": "nosniff"})


# ---------- speech recognition ----------


def _speech_guard(ctx: UserContext) -> None:
    if not settings.speech_enabled:
        raise HTTPException(status_code=404)
    try:
        speech.check_rate(ctx.user_id)
    except speech.SpeechRateLimited:
        raise HTTPException(status_code=429,
                            detail="Too many voice requests. Please wait a moment.")


@app.get("/speech/config", include_in_schema=False)
def speech_config():
    return {"enabled": settings.speech_enabled}


@app.post("/stt")
async def stt(request: Request, lang: Literal["auto", "bn", "en"] = "auto",
              ctx: UserContext = Depends(current_user)):
    _speech_guard(ctx)
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > speech.MAX_AUDIO_BYTES:
        raise HTTPException(status_code=413, detail="The recording is too large.")
    data = await request.body()
    if len(data) > speech.MAX_AUDIO_BYTES:
        raise HTTPException(status_code=413, detail="The recording is too large.")
    try:
        text = await run_in_threadpool(speech.transcribe, data, lang)
    except speech.SpeechInputError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    except speech.SpeechError as exc:
        log.error("STT failure for %s: %s", ctx.user_id, exc)
        raise HTTPException(status_code=503, detail="Voice input is unavailable right now.")
    log.info("user=%s stt bytes=%d chars=%d", ctx.user_id, len(data), len(text))
    return {"text": text}
