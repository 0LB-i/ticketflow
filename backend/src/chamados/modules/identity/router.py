"""Login, sessão, convite, redefinição e troca de senha (docs/09 §9.9)."""

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request, Response
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import or_, select
from sqlalchemy.orm import selectinload

from chamados.core.permissions import effective_permissions
from chamados.db.session import DB
from chamados.modules.audit.service import client_ip, record
from chamados.modules.identity import mfa, ratelimit
from chamados.modules.identity.deps import CurrentAuth, SettingsDep, require_session
from chamados.modules.identity.models import User
from chamados.modules.identity.passwords import hash_password, password_problem, verify_password
from chamados.modules.identity.schemas import (
    ChangePasswordIn,
    ForgotIn,
    LoginIn,
    LoginOut,
    Me,
    MeTeam,
    MeUpdate,
    MfaIn,
    TokenInfo,
    TokenPasswordIn,
)
from chamados.modules.identity.service import (
    RESET_EVERY,
    find_token,
    issue_token,
    link,
    recently_issued,
    send_link_email,
    send_locked_email,
)
from chamados.modules.identity.sessions import clear_cookies, create_session, now, revoke_sessions
from chamados.modules.organization.models import TeamMember
from chamados.modules.system.service import user_locale

router = APIRouter(tags=["autenticação"])

# O Argon2 gasta ~100 ms de CPU de propósito. Ele roda em run_in_threadpool para não travar as
# outras requisições enquanto isso (a API é um processo só).

INVALID = "E-mail ou senha inválidos."


@router.post(
    "/auth/login",
    status_code=204,
    response_model=None,
    responses={200: {"model": LoginOut, "description": "falta o código (`/auth/mfa/verify`)"}},
)
async def login(
    data: LoginIn, request: Request, response: Response, db: DB, settings: SettingsDep
) -> LoginOut | None:
    """204 com a sessão; com a verificação em duas etapas ligada, 200 `{"mfa_required": true}`
    e o cookie do passo do meio, e a sessão só sai em `/auth/mfa/verify` (docs/09 §9.3.1)."""
    ip = client_ip(request) or "desconhecido"
    wait, attempt = await ratelimit.ip_attempt(db, ip)
    if attempt is None:
        # Um registro por bloqueio, não um por tentativa recusada: um ataque não enche a
        # auditoria.
        if not await ratelimit.ip_blocked_recently(db, client_ip(request)):
            record(db, "auth.ip_blocked", request=request)
            await db.commit()
        raise HTTPException(
            429, "Muitas tentativas. Tente de novo mais tarde.", {"Retry-After": str(wait)}
        )

    login_id = data.login.strip()
    # A linha fica travada até o commit: tentativas simultâneas na mesma conta esperam a anterior
    # e já contam a falha dela (senão todas passariam pela mesma contagem).
    user = await db.scalar(
        select(User)
        .where(or_(User.email == login_id, User.username == login_id))
        .with_for_update(of=User)
    )
    t = now()

    def fail(reason: str) -> HTTPException:
        # Sem conta, o texto digitado não vai para a auditoria: pode ser a senha, digitada no
        # campo do login por engano.
        record(
            db,
            "auth.login_failed",
            request=request,
            actor_user_id=user.id if user else None,
            after={"login": login_id, "motivo": reason} if user else {"motivo": reason},
        )
        return HTTPException(401, INVALID)

    if user is None or not user.is_active or user.password_hash is None:
        await run_in_threadpool(verify_password, None, data.password)  # mesmo tempo de resposta
        exc = fail("conta inexistente ou inativa")
        await db.commit()
        raise exc
    failures, last_failed_at = await ratelimit.account_failures(db, user.id, ip)
    if ratelimit.account_must_wait(failures, last_failed_at, t):
        # Recusa sem conferir a senha, mas no mesmo tempo: a resposta rápida revelaria que a
        # conta existe.
        await run_in_threadpool(verify_password, None, data.password)
        exc = fail("conta em espera")
        await db.commit()
        raise exc

    ok, rehash = await run_in_threadpool(verify_password, user.password_hash, data.password)
    if not ok:
        await ratelimit.account_failed(db, attempt, user.id)
        exc = fail("senha errada")
        locked = failures + 1 == ratelimit.LOCK_AFTER
        if locked:
            record(
                db,
                "auth.locked",
                request=request,
                actor_user_id=user.id,
                target_type="user",
                target_id=user.public_id,
            )
        await db.commit()
        if locked:
            # Tarefas em segundo plano são descartadas quando a rota levanta exceção.
            locale = await user_locale(db, user)
            await run_in_threadpool(send_locked_email, request.app.state.mailer, user, locale)
        raise exc

    if rehash:
        user.password_hash = await run_in_threadpool(hash_password, data.password)
    remembered = mfa.is_enabled(user) and await mfa.trusted(db, user, request, settings)
    if mfa.is_enabled(user) and not remembered:
        # As falhas da conta ficam até o código: a senha certa não zera os códigos errados.
        await mfa.start_login(db, user, response, settings)
        await ratelimit.ip_succeeded(db, attempt)
        await db.commit()
        response.status_code = 200
        return LoginOut(mfa_required=True)
    user.last_login_at = t
    await create_session(db, user, request, response, settings)
    # No navegador lembrado (30 dias), só a senha.
    record(
        db,
        "auth.login",
        request=request,
        actor_user_id=user.id,
        after={"mfa": "navegador"} if remembered else None,
    )
    await ratelimit.ip_succeeded(db, attempt)
    await ratelimit.forget_account(db, user.id, ip)
    await db.commit()
    return None


@router.post("/auth/mfa/verify", status_code=204)
async def verify_mfa(
    data: MfaIn, request: Request, response: Response, db: DB, settings: SettingsDep
) -> None:
    """O segundo passo do login: o código do aplicativo autenticador ou um de recuperação;
    `remember` não pede mais o código neste navegador por 30 dias."""
    await mfa.verify(data.code, request, response, db, settings, data.remember)


@router.post("/auth/logout", status_code=204)
async def logout(
    auth: CurrentAuth, request: Request, response: Response, db: DB, settings: SettingsDep
) -> None:
    require_session(auth).revoked_at = now()
    record(db, "auth.logout", request=request, actor_user_id=auth.user.id)
    await db.commit()
    clear_cookies(response, settings)


@router.post("/auth/password/forgot", status_code=202)
async def forgot_password(
    data: ForgotIn, request: Request, db: DB, settings: SettingsDep, tasks: BackgroundTasks
) -> None:
    """Sempre responde igual, exista o e-mail ou não, e também quando o pedido repete o de
    menos de 5 minutos, que não manda outro link (docs/09 §9.4)."""
    # A linha travada impede que pedidos simultâneos passem todos pela conferência do intervalo.
    user = await db.scalar(select(User).where(User.email == data.email).with_for_update(of=User))
    if user is None or not user.is_active or user.password_hash is None:
        return
    if await recently_issued(db, user, "password_reset", RESET_EVERY):
        return
    raw = await issue_token(db, user, "password_reset")
    record(db, "auth.password_reset_requested", request=request, actor_user_id=user.id)
    await db.commit()
    url = link(settings, "password_reset", raw)
    locale = await user_locale(db, user)
    tasks.add_task(send_link_email, request.app.state.mailer, user, "password_reset", url, locale)


@router.get("/auth/tokens/{token}", response_model=TokenInfo)
async def token_info(token: str, db: DB) -> TokenInfo:
    """Para a tela de convite/redefinição mostrar de quem é o link antes do formulário."""
    found = await find_token(db, token)
    if found is None:
        raise HTTPException(404, "Link inválido ou expirado.")
    return TokenInfo(
        purpose=found.purpose,
        email=found.user.email,
        display_name=found.user.display_name,
    )


async def _set_password_with_token(
    data: TokenPasswordIn, purpose: str, request: Request, db: DB
) -> None:
    token = await find_token(db, data.token)
    if token is None or token.purpose != purpose:
        raise HTTPException(404, "Link inválido ou expirado.")
    user = token.user
    if problem := password_problem(data.password, user.email, user.username):
        raise HTTPException(422, problem)
    user.password_hash = await run_in_threadpool(hash_password, data.password)
    user.password_changed_at = now()
    await ratelimit.forget_account(db, user.id)
    token.used_at = now()
    await revoke_sessions(db, user.id)
    await mfa.forget_browsers(db, user.id)
    action = "auth.invite_accepted" if purpose == "invite" else "auth.password_reset"
    record(db, action, request=request, actor_user_id=user.id)
    await db.commit()


@router.post("/auth/invite/accept", status_code=204)
async def accept_invite(data: TokenPasswordIn, request: Request, db: DB) -> None:
    await _set_password_with_token(data, "invite", request, db)


@router.post("/auth/password/reset", status_code=204)
async def reset_password(data: TokenPasswordIn, request: Request, db: DB) -> None:
    await _set_password_with_token(data, "password_reset", request, db)


@router.get("/me", response_model=Me)
async def me(auth: CurrentAuth, db: DB) -> Me:
    memberships = (
        await db.scalars(
            select(TeamMember)
            .where(TeamMember.user_id == auth.user.id)
            .options(selectinload(TeamMember.team))
            .order_by(TeamMember.team_id)
        )
    ).all()
    return Me(
        id=auth.user.public_id,
        email=auth.user.email,
        username=auth.user.username,
        display_name=auth.user.display_name,
        must_change_password=auth.user.must_change_password,
        role=auth.user.role.code,
        teams=[MeTeam(id=m.team.public_id, name=m.team.name, role=m.role) for m in memberships],
        permissions=effective_permissions(auth.actor),
        locale=auth.user.locale,
        phone=auth.user.phone,
        job_title=auth.user.job_title,
    )


@router.patch("/me", response_model=Me)
async def update_me(data: MeUpdate, auth: CurrentAuth, db: DB) -> Me:
    """Preferências e perfil da própria pessoa: idioma, nome de exibição, telefone e cargo."""
    for field, value in data.model_dump(exclude_unset=True).items():
        setattr(auth.user, field, value)
    await db.commit()
    return await me(auth, db)


@router.post("/me/password", status_code=204)
async def change_password(
    data: ChangePasswordIn, auth: CurrentAuth, request: Request, db: DB
) -> None:
    session = require_session(auth)
    user = auth.user
    # Na troca obrigatória a pessoa acabou de entrar com a senha provisória: não pede de novo.
    if not user.must_change_password:
        ok, _ = await run_in_threadpool(
            verify_password, user.password_hash, data.current_password or ""
        )
        if not ok:
            raise HTTPException(422, "A senha atual não confere.")
    if problem := password_problem(data.new_password, user.email, user.username):
        raise HTTPException(422, problem)
    if (await run_in_threadpool(verify_password, user.password_hash, data.new_password))[0]:
        raise HTTPException(422, "A senha nova precisa ser diferente da atual.")
    user.password_hash = await run_in_threadpool(hash_password, data.new_password)
    user.password_changed_at = now()
    user.must_change_password = False
    await revoke_sessions(db, auth.user.id, keep_id=session.id)
    await mfa.forget_browsers(db, auth.user.id)
    record(db, "auth.password_changed", request=request, actor_user_id=auth.user.id)
    await db.commit()
