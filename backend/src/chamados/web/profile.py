"""Meu perfil (menu do usuário, no canto de cima): nome de exibição, telefone, cargo, a foto, as
cores das telas, a aparência do chat, a troca da senha e a verificação em duas etapas. Os dados e
a senha passam pelas rotas da API (`PATCH /me`, `POST /me/password`); a foto, as cores e a
aparência do chat, por `identity/profile.py`; a verificação em duas etapas, por `identity/mfa.py`.
"""

import uuid
from dataclasses import dataclass
from typing import Annotated

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from pydantic import ValidationError
from sqlalchemy import select

from chamados.db.session import DB
from chamados.modules.clients import documents as doc
from chamados.modules.identity import mfa, profile
from chamados.modules.identity import router as api
from chamados.modules.identity.deps import require_session
from chamados.modules.identity.models import User
from chamados.modules.identity.schemas import ChangePasswordIn, MeUpdate
from chamados.web.formatting import format_date
from chamados.web.page import LoggedPage, LoggedPageDep, check_csrf
from chamados.web.palette import (
    DEFAULT_COLORS,
    PRESETS,
    Colors,
    bubble_stylesheet,
    preview_styles,
    typed_colors,
)

router = APIRouter()

Field = Annotated[str, Form()]
HOME = "/perfil"
AVATAR_TYPES = ("image/png", "image/jpeg", "image/webp")


@dataclass
class ProfileForm:
    """O formulário como foi digitado (telefone com máscara)."""

    display_name: str = ""
    job_title: str = ""
    phone: str = ""

    @classmethod
    def of(cls, user: User) -> "ProfileForm":
        return cls(
            user.display_name,
            user.job_title or "",
            doc.format_phone(user.phone) if user.phone else "",
        )

    def errors(self) -> dict[str, str]:
        """Campo → chave do texto do erro, todos de uma vez."""
        found: dict[str, str] = {}
        name = self.display_name.strip()
        if len(name) < 2:
            found["display_name"] = "perfil.nomeCurto" if name else "clientes.erros.obrigatorio"
        elif len(name) > 100:
            found["display_name"] = "clientes.erros.longo"
        if len(self.job_title.strip()) > 100:
            found["job_title"] = "clientes.erros.longo"
        if self.phone.strip() and not doc.valid_phone(doc.normalize_phone(self.phone)):
            found["phone"] = "clientes.erros.telefone"
        return found


def _installation_colors(page: LoggedPage) -> Colors:
    colors = page.branding.colors
    return {k: v.upper() for k, v in (colors.model_dump() if colors else DEFAULT_COLORS).items()}


def _presets(page: LoggedPage, installation: Colors) -> list[tuple[str, Colors]]:
    """As cores da instalação primeiro (escolhê-las volta a segui-las) e as prontas que não são
    iguais a elas."""
    return [(page.t("perfil.coresDoSistema"), installation)] + [
        (page.t(f"configuracoes.predefinida.{id}"), colors)
        for id, colors in PRESETS.items()
        if colors != installation
    ]


async def _render(
    page: LoggedPage,
    db: DB,
    form: ProfileForm,
    errors: dict[str, str] | None = None,
    password_error: str | None = None,
    status_code: int = 200,
    typed: Colors | None = None,
    mfa_error: str | None = None,
    mfa_codes: list[str] | None = None,
) -> HTMLResponse:
    """`typed`: as cores digitadas, só para a prévia (o HTMX troca só o #previa). `mfa_codes`:
    os códigos de recuperação recém-gerados, mostrados uma vez só."""
    user = page.auth.user
    bubble = user.chat_bubble or ""
    custom = bubble if bubble.startswith("#") else profile.CUSTOM_DEFAULT
    installation = _installation_colors(page)
    colors = typed or user.colors or installation
    return page.render(
        "profile.html",
        status_code=status_code,
        me=await api.me(page.auth, db),
        form=form,
        errors=errors or {},
        password_error=password_error,
        bubbles=profile.CHAT_BUBBLES,
        wallpapers=profile.CHAT_WALLPAPERS,
        custom_color=custom,
        colors=colors,
        presets=_presets(page, installation),
        preview=preview_styles(colors),
        # A folha da cor do seletor, mesmo sem ela escolhida: marcar Personalizada já a mostra.
        bubble_css=bubble_stylesheet(custom),
        mfa=await _mfa_state(page, db, user),
        mfa_error=mfa_error,
        mfa_codes=mfa_codes,
    )


async def _mfa_state(page: LoggedPage, db: DB, user: User) -> dict[str, object]:
    """Ligada (desde quando, quantos códigos de recuperação restam, quantos navegadores
    lembrados), sendo ligada (o QR code e a chave para digitar) ou desligada."""
    if user.totp_enabled_at is not None:
        return {
            "on": True,
            "since": format_date(page.locale, user.totp_enabled_at),
            "codes_left": len(user.recovery_codes),
            "browsers": await mfa.trusted_count(db, user),
        }
    if user.totp_secret is None:
        return {"on": False}
    secret = user.totp_secret
    return {
        "on": False,
        "qr": mfa.qr_svg(mfa.otpauth_uri(user, secret)),
        "key": " ".join(secret[i : i + 4] for i in range(0, len(secret), 4)),
    }


@router.get("/perfil")
async def profile_page(
    page: LoggedPageDep, db: DB, brand: str = "", neutral: str = "", background: str = ""
) -> HTMLResponse:
    """brand/neutral/background: a prévia das cores digitadas."""
    typed = typed_colors(brand, neutral, background)
    return await _render(page, db, ProfileForm.of(page.auth.user), typed=typed)


@router.post("/perfil")
async def save_profile(
    page: LoggedPageDep,
    db: DB,
    csrf_token: Field = "",
    display_name: Field = "",
    job_title: Field = "",
    phone: Field = "",
) -> Response:
    """Erro devolve a página com o que foi digitado (422)."""
    check_csrf(page, csrf_token)
    form = ProfileForm(display_name, job_title, phone)
    if errors := form.errors():
        return await _render(page, db, form, errors, status_code=422)
    data = MeUpdate(display_name=display_name, job_title=job_title, phone=phone)
    await api.update_me(data, page.auth, db)
    response = RedirectResponse(HOME, status_code=303)
    page.flash(response, ("success", page.t("comum.salvo")))
    return response


@router.get("/perfil/foto")
async def avatar(page: LoggedPageDep, db: DB) -> Response:
    """A foto da própria pessoa. O endereço leva o hash (`?v=`), então fica no cache."""
    return _photo(await profile.avatar(db, page.auth.user))


@router.get("/perfil/foto/{public_id}")
async def person_avatar(public_id: uuid.UUID, page: LoggedPageDep, db: DB) -> Response:
    """A foto de outra pessoa (o responsável no cartão do quadro). O papel Cliente não abre."""
    return _photo(await db.scalar(select(User.avatar).where(User.public_id == public_id)))


def _photo(data: bytes | None) -> Response:
    if data is None:
        raise HTTPException(404, "Nenhuma foto cadastrada.")
    return Response(
        data,
        media_type="image/webp",
        headers={"Cache-Control": "private, max-age=31536000, immutable"},
    )


@router.post("/perfil/foto")
async def save_avatar(
    page: LoggedPageDep,
    db: DB,
    csrf_token: Field = "",
    foto: Annotated[UploadFile | None, File()] = None,
) -> Response:
    """PNG, JPEG ou WebP até 5 MB; escolher a imagem já envia."""
    check_csrf(page, csrf_token)
    response = RedirectResponse(HOME, status_code=303)
    if foto is None or not foto.filename:
        return response
    if foto.content_type not in AVATAR_TYPES:
        page.flash(response, ("error", page.t("perfil.fotoTipo")))
        return response
    raw = await foto.read(profile.AVATAR_MAX_BYTES + 1)
    try:
        await profile.set_avatar(db, page.auth.user, raw)
    except HTTPException as exc:
        page.flash(response, ("error", page.api_message(exc)))
    else:
        page.flash(response, ("success", page.t("perfil.fotoSalva")))
    return response


@router.post("/perfil/foto/remover")
async def remove_avatar(page: LoggedPageDep, db: DB, csrf_token: Field = "") -> Response:
    check_csrf(page, csrf_token)
    await profile.remove_avatar(db, page.auth.user)
    response = RedirectResponse(HOME, status_code=303)
    page.flash(response, ("success", page.t("perfil.fotoRemovida")))
    return response


@router.get("/perfil/balao")
async def bubble_preview(page: LoggedPageDep, cor: str = "") -> Response:
    """A folha de uma cor personalizada, para a prévia enquanto a cor é escolhida (app.js)."""
    color = cor if profile.CUSTOM_COLOR.fullmatch(cor) else None
    return Response(bubble_stylesheet(color), media_type="text/css")


@router.post("/perfil/chat")
async def save_chat_look(
    page: LoggedPageDep,
    db: DB,
    csrf_token: Field = "",
    balao: Field = "",
    cor: Field = "",
    fundo: Field = "",
) -> Response:
    """A cor do balão enviado (uma das prontas ou a personalizada, `balao=rgb` com a `cor`) e o
    fundo da conversa, no WhatsApp e no chat interno."""
    check_csrf(page, csrf_token)
    await profile.set_chat_look(db, page.auth.user, cor if balao == "rgb" else balao, fundo)
    response = RedirectResponse(HOME + "#chat", status_code=303)
    page.flash(response, ("success", page.t("comum.salvo")))
    return response


@router.post("/perfil/cores")
async def save_colors(
    page: LoggedPageDep,
    db: DB,
    csrf_token: Field = "",
    brand: Field = "",
    neutral: Field = "",
    background: Field = "",
) -> Response:
    """As cores das telas só para a pessoa. Iguais às da instalação, grava nulo: volta a segui-las
    (também quando o administrador as mudar). O papel Cliente não chega aqui (page.PROFILE)."""
    check_csrf(page, csrf_token)
    response = RedirectResponse(HOME + "#cores", status_code=303)
    colors = typed_colors(brand, neutral, background)
    if colors is None:
        page.flash(response, ("error", page.t("configuracoes.hexInvalido")))
        return response
    mine = None if colors == _installation_colors(page) else colors
    await profile.set_colors(db, page.auth.user, mine)
    page.flash(response, ("success", page.t("comum.salvo")))
    return response


@router.post("/perfil/senha")
async def change_password(
    page: LoggedPageDep,
    request: Request,
    db: DB,
    csrf_token: Field = "",
    atual: Field = "",
    senha: Field = "",
    confirmar: Field = "",
) -> Response:
    """Troca voluntária: pede a senha atual; as outras sessões da pessoa são encerradas."""
    check_csrf(page, csrf_token)
    form = ProfileForm.of(page.auth.user)
    if senha != confirmar:
        error = page.t("definirSenha.naoConfere")
        return await _render(page, db, form, password_error=error, status_code=422)
    try:
        data = ChangePasswordIn(current_password=atual, new_password=senha)
        await api.change_password(data, page.auth, request, db)
    except ValidationError:
        error, status = page.t("comum.erroInesperado"), 422
    except HTTPException as exc:
        error, status = page.api_message(exc), exc.status_code
    else:
        response = RedirectResponse(HOME, status_code=303)
        page.flash(response, ("success", page.t("trocarSenha.pronto")))
        return response
    return await _render(page, db, form, password_error=error, status_code=status)


def _mfa_back(page: LoggedPage, message: str | None = None) -> RedirectResponse:
    response = RedirectResponse(HOME + "#mfa", status_code=303)
    if message:
        page.flash(response, ("success", message))
    return response


async def _mfa_error(page: LoggedPage, db: DB, exc: HTTPException) -> HTMLResponse:
    form = ProfileForm.of(page.auth.user)
    return await _render(
        page, db, form, mfa_error=page.api_message(exc), status_code=exc.status_code
    )


@router.post("/perfil/mfa/iniciar")
async def begin_mfa(page: LoggedPageDep, db: DB, csrf_token: Field = "") -> Response:
    """Ligar: mostra o QR code; só liga depois do código do aplicativo (`/perfil/mfa/ligar`)."""
    check_csrf(page, csrf_token)
    try:
        await mfa.begin(db, page.auth.user)
    except HTTPException as exc:
        return await _mfa_error(page, db, exc)
    return _mfa_back(page)


@router.post("/perfil/mfa/cancelar")
async def cancel_mfa(page: LoggedPageDep, db: DB, csrf_token: Field = "") -> Response:
    check_csrf(page, csrf_token)
    await mfa.cancel(db, page.auth.user)
    return _mfa_back(page)


@router.post("/perfil/mfa/ligar")
async def enable_mfa(
    page: LoggedPageDep, request: Request, db: DB, csrf_token: Field = "", codigo: Field = ""
) -> Response:
    """Confere o código e liga; a resposta mostra os códigos de recuperação (uma vez só)."""
    check_csrf(page, csrf_token)
    session = require_session(page.auth)
    try:
        codes = await mfa.enable(db, page.auth.user, codigo, request, session.id)
    except HTTPException as exc:
        return await _mfa_error(page, db, exc)
    form = ProfileForm.of(page.auth.user)
    return await _render(page, db, form, mfa_codes=codes)


@router.post("/perfil/mfa/codigos")
async def renew_codes(
    page: LoggedPageDep, request: Request, db: DB, csrf_token: Field = "", codigo: Field = ""
) -> Response:
    """Outros códigos de recuperação; os antigos deixam de valer."""
    check_csrf(page, csrf_token)
    try:
        codes = await mfa.renew_recovery_codes(db, page.auth.user, codigo, request)
    except HTTPException as exc:
        return await _mfa_error(page, db, exc)
    form = ProfileForm.of(page.auth.user)
    return await _render(page, db, form, mfa_codes=codes)


@router.post("/perfil/mfa/desligar")
async def disable_mfa(
    page: LoggedPageDep, request: Request, db: DB, csrf_token: Field = "", codigo: Field = ""
) -> Response:
    check_csrf(page, csrf_token)
    try:
        await mfa.disable(db, page.auth.user, codigo, request)
    except HTTPException as exc:
        return await _mfa_error(page, db, exc)
    return _mfa_back(page, page.t("mfa.desligada"))


@router.post("/perfil/mfa/esquecer")
async def forget_browsers(
    page: LoggedPageDep, request: Request, db: DB, csrf_token: Field = ""
) -> Response:
    """Os navegadores lembrados (30 dias) voltam a pedir o código, também este."""
    check_csrf(page, csrf_token)
    await mfa.forget_my_browsers(db, page.auth.user, request)
    return _mfa_back(page, page.t("mfa.navegadoresEsquecidos"))
