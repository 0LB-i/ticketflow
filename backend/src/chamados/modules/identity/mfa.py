"""Verificação em duas etapas por aplicativo autenticador (TOTP, RFC 6238), opcional para todos
(docs/09 §9.3.1).

- **Código:** 6 dígitos, HMAC-SHA1, intervalos de 30 s; vale o intervalo atual e o vizinho de
  cada lado (o relógio do celular adiantado ou atrasado). O mesmo código não entra duas vezes: o
  intervalo aceito fica em `users.totp_last_step`, e só um posterior vale depois.
- **Códigos de recuperação:** 10, de uso único, mostrados uma vez só ao ligar (ou ao gerar
  outros); no banco, só o SHA-256. Valem no lugar do código do aplicativo.
- **Login:** com a senha certa, em vez da sessão, um token de uso único (`auth_tokens`, `mfa`,
  5 minutos) num cookie próprio; a sessão só nasce com o código (`verify`). Cada código errado
  conta como falha do IP e da conta, como a senha (identity/ratelimit.py), e 10 erros da conta
  em 15 minutos, de qualquer endereço, encerram o passo: quem chega aqui já sabe a senha.
- **Navegador lembrado:** marcado na tela do código, o navegador recebe um cookie de 30 dias
  (`mfa_trusted_browsers`, só o hash), e o login nele pede só a senha. Trocar ou redefinir a
  senha, desligar a verificação e o botão de Meu perfil esquecem todos os da pessoa.
"""

import base64
import hashlib
import hmac
import secrets
import struct
from datetime import datetime, timedelta
from typing import Literal
from urllib.parse import quote, urlencode

from fastapi import HTTPException, Request, Response
from fastapi.concurrency import run_in_threadpool
from reportlab.graphics.barcode import qrencoder
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from chamados.config import Settings
from chamados.modules.audit.models import AuditLog
from chamados.modules.audit.service import client_ip, record
from chamados.modules.identity import ratelimit
from chamados.modules.identity.models import AuthToken, TrustedBrowser, User
from chamados.modules.identity.service import find_token, issue_token, send_locked_email
from chamados.modules.identity.sessions import create_session, now, revoke_sessions
from chamados.modules.identity.tokens import new_secret as new_token
from chamados.modules.identity.tokens import sha256
from chamados.modules.system.service import user_locale

ISSUER = "TicketFlow"
STEP_SECONDS = 30
DIGITS = 6
PENDING_VALIDITY = timedelta(minutes=5)
TRUSTED_VALIDITY = timedelta(days=30)
# Erros de código da conta, de qualquer endereço, na janela do ratelimit.
MAX_FAILURES = 10
RECOVERY_COUNT = 10
# Sem 0/o, 1/l/i: o código é lido no papel.
_RECOVERY_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"
_RECOVERY_LENGTH = 10

INVALID = "Código inválido."
EXPIRED = "O tempo para digitar o código acabou. Entre de novo."
TOO_MANY = "Muitas tentativas. Tente de novo mais tarde."

Method = Literal["totp", "recovery"]


def is_enabled(user: User) -> bool:
    return user.totp_enabled_at is not None


# --- Código do aplicativo -------------------------------------------------------------------


def new_secret() -> str:
    """160 bits em base32, sem o `=` do fim (o formato dos aplicativos)."""
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def totp(secret: str, step: int) -> str:
    key = base64.b32decode(secret + "=" * (-len(secret) % 8))
    digest = hmac.new(key, struct.pack(">Q", step), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    value = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(value % 10**DIGITS).zfill(DIGITS)


def _step(at: datetime) -> int:
    return int(at.timestamp()) // STEP_SECONDS


def _totp_ok(user: User, code: str, at: datetime) -> bool:
    """Confere o código do aplicativo e, se valeu, guarda o intervalo (não vale de novo)."""
    if user.totp_secret is None or len(code) != DIGITS or not code.isdigit():
        return False
    current = _step(at)
    for step in (current - 1, current, current + 1):
        if step <= (user.totp_last_step or -1):
            continue
        if hmac.compare_digest(totp(user.totp_secret, step), code):
            user.totp_last_step = step
            return True
    return False


def _normalize(code: str) -> str:
    return "".join(code.split()).replace("-", "").lower()


def check_code(user: User, code: str, at: datetime) -> Method | None:
    """O código do aplicativo ou um de recuperação (que deixa de valer)."""
    code = _normalize(code)
    if _totp_ok(user, code, at):
        return "totp"
    if len(code) == _RECOVERY_LENGTH:
        digest = sha256(code)
        if digest in user.recovery_codes:
            user.recovery_codes = [c for c in user.recovery_codes if c != digest]
            return "recovery"
    return None


def new_recovery_codes(user: User) -> list[str]:
    """Troca os códigos de recuperação; devolve os novos, para mostrar uma vez só."""
    raw = [
        "".join(secrets.choice(_RECOVERY_ALPHABET) for _ in range(_RECOVERY_LENGTH))
        for _ in range(RECOVERY_COUNT)
    ]
    user.recovery_codes = [sha256(c) for c in raw]
    half = _RECOVERY_LENGTH // 2
    return [f"{c[:half]}-{c[half:]}" for c in raw]


def otpauth_uri(user: User, secret: str) -> str:
    """O que o QR code leva para o aplicativo: o emissor, a conta e o segredo."""
    label = quote(f"{ISSUER}:{user.email or user.username or user.display_name}")
    return f"otpauth://totp/{label}?" + urlencode({"secret": secret, "issuer": ISSUER})


def qr_svg(data: str) -> str:
    """O QR code em SVG (o codificador do ReportLab, já usado nos PDFs): um caminho só, com a
    margem de 4 módulos, preto no branco (os leitores não leem o invertido do tema escuro)."""
    qr = qrencoder.QRCode(None, qrencoder.QRErrorCorrectLevel.M)
    qr.addData(data)
    qr.make()
    modules: list[list[bool]] = qr.modules
    n = len(modules)
    size = n + 8
    parts = []
    for row, line in enumerate(modules):
        col = 0
        while col < n:
            if line[col]:
                start = col
                while col < n and line[col]:
                    col += 1
                parts.append(f"M{start + 4} {row + 4}h{col - start}v1h-{col - start}z")
            else:
                col += 1
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {size} {size}" '
        f'shape-rendering="crispEdges" aria-hidden="true">'
        f'<rect width="{size}" height="{size}" fill="#fff"/>'
        f'<path d="{"".join(parts)}" fill="#000"/></svg>'
    )


# --- Login ----------------------------------------------------------------------------------


def cookie_name(settings: Settings) -> str:
    return f"{'__Host-' if settings.cookie_secure else ''}tf_mfa"


async def start_login(db: AsyncSession, user: User, response: Response, settings: Settings) -> None:
    """A senha conferiu: o passo do meio, até o código (no commit de quem chama)."""
    raw = await issue_token(db, user, "mfa", PENDING_VALIDITY)
    response.set_cookie(
        cookie_name(settings),
        raw,
        max_age=int(PENDING_VALIDITY.total_seconds()),
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
        path="/",
    )


async def pending(db: AsyncSession, request: Request, settings: Settings) -> AuthToken | None:
    """O passo do meio do login deste navegador, ainda no prazo e com a verificação ligada."""
    raw = request.cookies.get(cookie_name(settings))
    token = await find_token(db, raw) if raw else None
    if token is None or token.purpose != "mfa" or not is_enabled(token.user):
        return None
    return token


def trusted_cookie_name(settings: Settings) -> str:
    return f"{'__Host-' if settings.cookie_secure else ''}tf_navegador"


async def trusted(db: AsyncSession, user: User, request: Request, settings: Settings) -> bool:
    """Este navegador foi lembrado por esta pessoa, e ainda no prazo?"""
    raw = request.cookies.get(trusted_cookie_name(settings))
    if not raw:
        return False
    found = await db.scalar(
        select(TrustedBrowser.id).where(
            TrustedBrowser.token_hash == sha256(raw),
            TrustedBrowser.user_id == user.id,
            TrustedBrowser.expires_at > now(),
        )
    )
    return found is not None


async def _remember(
    db: AsyncSession, user: User, request: Request, response: Response, settings: Settings
) -> None:
    """Lembra este navegador por 30 dias (no commit de quem chama). Os vencidos da pessoa saem
    aqui: não há rotina para eles."""
    await db.execute(
        delete(TrustedBrowser).where(
            TrustedBrowser.user_id == user.id, TrustedBrowser.expires_at <= now()
        )
    )
    raw, token_hash = new_token()
    db.add(
        TrustedBrowser(
            user_id=user.id,
            token_hash=token_hash,
            ip=client_ip(request),
            user_agent=request.headers.get("user-agent"),
            expires_at=now() + TRUSTED_VALIDITY,
        )
    )
    response.set_cookie(
        trusted_cookie_name(settings),
        raw,
        max_age=int(TRUSTED_VALIDITY.total_seconds()),
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
        path="/",
    )


async def forget_browsers(db: AsyncSession, user_id: int) -> None:
    """Todos os navegadores lembrados da pessoa voltam a pedir o código (no commit de quem
    chama)."""
    await db.execute(delete(TrustedBrowser).where(TrustedBrowser.user_id == user_id))


async def trusted_count(db: AsyncSession, user: User) -> int:
    return (
        await db.scalar(
            select(func.count()).where(
                TrustedBrowser.user_id == user.id, TrustedBrowser.expires_at > now()
            )
        )
        or 0
    )


async def _recent_failures(db: AsyncSession, user: User) -> int:
    window = timedelta(seconds=ratelimit.IP_WINDOW_SECONDS)
    return (
        await db.scalar(
            select(func.count()).where(
                AuditLog.action == "auth.mfa_failed",
                AuditLog.actor_user_id == user.id,
                AuditLog.created_at > func.now() - window,
            )
        )
        or 0
    )


async def verify(
    code: str,
    request: Request,
    response: Response,
    db: AsyncSession,
    settings: Settings,
    remember: bool = False,
) -> None:
    """O código do segundo passo: certo, cria a sessão (e, com `remember`, lembra o navegador
    por 30 dias); errado, conta a falha (401)."""
    ip = client_ip(request) or "desconhecido"
    wait, attempt = await ratelimit.ip_attempt(db, ip)
    if attempt is None:
        raise HTTPException(429, TOO_MANY, {"Retry-After": str(wait)})
    token = await pending(db, request, settings)
    if token is None:
        await db.commit()
        raise HTTPException(401, EXPIRED)
    # A linha travada (e lida de novo): dois envios do mesmo código não passam os dois pelo
    # `totp_last_step`.
    user = (
        await db.execute(
            select(User)
            .where(User.id == token.user_id)
            .with_for_update(of=User)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    t = now()
    failures, last_failed_at = await ratelimit.account_failures(db, user.id, ip)
    if ratelimit.account_must_wait(failures, last_failed_at, t):
        await db.commit()
        raise HTTPException(429, TOO_MANY)
    previous = await _recent_failures(db, user)
    if previous >= MAX_FAILURES:
        token.used_at = t  # quem insiste precisa da senha de novo
        await db.commit()
        raise HTTPException(429, TOO_MANY)

    method = check_code(user, code, t)
    if method is None:
        await ratelimit.account_failed(db, attempt, user.id)
        record(db, "auth.mfa_failed", request=request, actor_user_id=user.id)
        locked = previous + 1 == MAX_FAILURES
        if locked:
            token.used_at = t
            record(
                db,
                "auth.locked",
                request=request,
                actor_user_id=user.id,
                target_type="user",
                target_id=user.public_id,
                after={"motivo": "código da verificação em duas etapas"},
            )
        await db.commit()
        if locked:
            # A senha está com outra pessoa: o dono fica sabendo.
            locale = await user_locale(db, user)
            await run_in_threadpool(send_locked_email, request.app.state.mailer, user, locale)
        raise HTTPException(401, INVALID)

    token.used_at = t
    user.last_login_at = t
    await create_session(db, user, request, response, settings)
    if remember:
        await _remember(db, user, request, response, settings)
    record(
        db,
        "auth.login",
        request=request,
        actor_user_id=user.id,
        after={"mfa": method, **({"lembrar": True} if remember else {})},
    )
    if method == "recovery":
        record(
            db,
            "auth.mfa_recovery_used",
            request=request,
            actor_user_id=user.id,
            after={"restantes": len(user.recovery_codes)},
        )
    await ratelimit.ip_succeeded(db, attempt)
    await ratelimit.forget_account(db, user.id, ip)
    await db.commit()
    response.delete_cookie(
        cookie_name(settings), path="/", secure=settings.cookie_secure, samesite="lax"
    )


# --- Meu perfil: ligar, desligar, outros códigos ------------------------------------------


async def begin(db: AsyncSession, user: User) -> None:
    """Começa a ligar: o segredo novo, que só vale depois de confirmado com um código."""
    if is_enabled(user):
        raise HTTPException(409, "A verificação em duas etapas já está ligada.")
    user.totp_secret = new_secret()
    user.totp_last_step = None
    await db.commit()


async def cancel(db: AsyncSession, user: User) -> None:
    if not is_enabled(user):
        user.totp_secret = None
        await db.commit()


async def enable(
    db: AsyncSession, user: User, code: str, request: Request, keep_session_id: int
) -> list[str]:
    """Confirma com o código do aplicativo e liga; devolve os códigos de recuperação. As outras
    sessões da pessoa são encerradas: valiam sem o segundo passo."""
    if is_enabled(user):
        raise HTTPException(409, "A verificação em duas etapas já está ligada.")
    if user.totp_secret is None:
        raise HTTPException(409, "Comece de novo: clique em Ligar.")
    if not _totp_ok(user, _normalize(code), now()):
        raise HTTPException(422, "Código inválido. Confira se o horário do celular está certo.")
    user.totp_enabled_at = now()
    codes = new_recovery_codes(user)
    await revoke_sessions(db, user.id, keep_id=keep_session_id)
    await forget_browsers(db, user.id)
    record(db, "auth.mfa_enabled", request=request, actor_user_id=user.id)
    await db.commit()
    return codes


def _require_code(user: User, code: str) -> None:
    if not is_enabled(user):
        raise HTTPException(409, "A verificação em duas etapas está desligada.")
    if check_code(user, code, now()) is None:
        raise HTTPException(422, INVALID)


def _clear(user: User) -> None:
    user.totp_secret = None
    user.totp_enabled_at = None
    user.totp_last_step = None
    user.recovery_codes = []


async def disable(db: AsyncSession, user: User, code: str, request: Request) -> None:
    """Desliga com um código (do aplicativo ou de recuperação)."""
    _require_code(user, code)
    _clear(user)
    await forget_browsers(db, user.id)
    record(db, "auth.mfa_disabled", request=request, actor_user_id=user.id)
    await db.commit()


async def renew_recovery_codes(
    db: AsyncSession, user: User, code: str, request: Request
) -> list[str]:
    """Outros códigos de recuperação no lugar dos antigos, que deixam de valer."""
    _require_code(user, code)
    codes = new_recovery_codes(user)
    record(db, "auth.mfa_recovery_codes_renewed", request=request, actor_user_id=user.id)
    await db.commit()
    return codes


async def reset(db: AsyncSession, user: User) -> None:
    """O administrador desliga a de outra pessoa (perdeu o celular e os códigos). A auditoria
    fica com quem chama (`user.mfa_reset`)."""
    if not is_enabled(user):
        raise HTTPException(409, "A verificação em duas etapas está desligada.")
    _clear(user)
    await forget_browsers(db, user.id)


async def forget_my_browsers(db: AsyncSession, user: User, request: Request) -> None:
    """Meu perfil: todos os navegadores lembrados voltam a pedir o código."""
    await forget_browsers(db, user.id)
    record(db, "auth.mfa_browsers_forgotten", request=request, actor_user_id=user.id)
    await db.commit()
