"""Regras dos projetos.

- **Quem vê:** o projeto pessoal, só o dono; o de um grupo, os membros do grupo. Os outros
  recebem 404, como se ele não existisse.
- **Quem mexe:** quem vê muda o nome e o quadro (etapas e ligações).
- **Quem muda de quem é e apaga:** quem criou, o dono do pessoal e o supervisor do grupo.
- **Dono:** "só eu" (quem está mudando) ou um grupo ativo de que a pessoa é membro.

Não há API nem auditoria por enquanto, como na agenda. Cada mudança no quadro atualiza o
`updated_at` do projeto.
"""

import uuid
from dataclasses import dataclass

from fastapi import HTTPException
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from chamados.core.permissions import Actor
from chamados.modules.identity.deps import Auth
from chamados.modules.organization.models import Team
from chamados.modules.projects.models import (
    COLORS,
    SHAPES,
    SIDES,
    Project,
    ProjectLink,
    ProjectStep,
)

NAME_MAX = 120
TITLE_MAX = 200
# O quadro vai até aqui em cada direção: um número fora disso é erro, não um lugar no quadro.
COORD_MAX = 1_000_000


@dataclass
class Summary:
    """Um projeto na lista: o grupo (vazio no pessoal) e quantas etapas ele tem."""

    project: Project
    team_name: str | None
    steps: int


def _visible(actor: Actor) -> ColumnElement[bool]:
    return or_(Project.owner_id == actor.user_id, Project.team_id.in_(actor.teams))


def can_manage(actor: Actor, project: Project) -> bool:
    """Muda de quem é o projeto e o apaga."""
    return (
        project.created_by == actor.user_id
        or project.owner_id == actor.user_id
        or (project.team_id is not None and project.team_id in actor.supervises)
    )


async def owner_teams(db: AsyncSession, auth: Auth) -> list[Team]:
    """Os grupos ativos da pessoa, que podem ser donos de um projeto, pelo nome."""
    if not auth.actor.teams:
        return []
    rows = await db.scalars(
        select(Team).where(Team.id.in_(auth.actor.teams), Team.is_active).order_by(Team.name)
    )
    return list(rows)


async def list_projects(db: AsyncSession, auth: Auth) -> list[Summary]:
    """Os projetos que a pessoa vê, os mexidos por último primeiro."""
    steps = (
        select(func.count())
        .where(ProjectStep.project_id == Project.id)
        .correlate(Project)
        .scalar_subquery()
    )
    rows = await db.execute(
        select(Project, Team.name, steps)
        .outerjoin(Team, Team.id == Project.team_id)
        .where(_visible(auth.actor))
        .order_by(Project.updated_at.desc(), Project.id.desc())
    )
    return [Summary(project, team, count) for project, team, count in rows]


async def get(db: AsyncSession, auth: Auth, public_id: str) -> Project:
    try:
        key = uuid.UUID(public_id)
    except ValueError:
        raise HTTPException(404, "Projeto não encontrado.") from None
    found = await db.scalar(select(Project).where(Project.public_id == key, _visible(auth.actor)))
    if found is None:
        raise HTTPException(404, "Projeto não encontrado.")
    return found


async def team_public(db: AsyncSession, project: Project) -> tuple[str, str] | None:
    """O grupo dono do projeto (id público e nome); nenhum no pessoal."""
    if project.team_id is None:
        return None
    row = (
        await db.execute(select(Team.public_id, Team.name).where(Team.id == project.team_id))
    ).one()
    return str(row.public_id), row.name


def _name(value: str) -> str:
    name = value.strip()
    if not name:
        raise HTTPException(422, "Informe o nome do projeto.")
    if len(name) > NAME_MAX:
        raise HTTPException(422, "O nome do projeto pode ter até 120 caracteres.")
    return name


async def _team(
    db: AsyncSession, auth: Auth, public_id: str | None, keep: int | None = None
) -> int | None:
    """O grupo escolhido como dono (vazio: o projeto é da pessoa); só um grupo ativo dela. O
    grupo atual do projeto (`keep`) continua valendo, mesmo se foi desativado."""
    if not public_id:
        return None
    try:
        key = uuid.UUID(public_id)
    except ValueError:
        raise HTTPException(422, "Grupo inválido.") from None
    team_id, active = (
        await db.execute(select(Team.id, Team.is_active).where(Team.public_id == key))
    ).one_or_none() or (None, False)
    if team_id is not None and team_id == keep:
        return team_id
    if team_id is None or not active or team_id not in auth.actor.teams:
        raise HTTPException(422, "Grupo inválido.")
    return team_id


async def create(db: AsyncSession, auth: Auth, name: str, team: str | None) -> Project:
    team_id = await _team(db, auth, team)
    project = Project(
        # Já com o id público: a tela vai para o projeto novo logo depois.
        public_id=uuid.uuid4(),
        name=_name(name),
        team_id=team_id,
        owner_id=None if team_id else auth.user.id,
        created_by=auth.user.id,
    )
    db.add(project)
    await db.commit()
    return project


async def edit(db: AsyncSession, auth: Auth, project: Project, name: str, team: str | None) -> None:
    """Muda o nome e, se mudou, de quem é (só quem pode, `can_manage`). Confere tudo antes de
    mudar o projeto: nada a desfazer."""
    name = _name(name)
    team_id = await _team(db, auth, team, keep=project.team_id)
    owner_id = None if team_id else auth.user.id
    changes_owner = (team_id, owner_id) != (project.team_id, project.owner_id)
    if changes_owner and not can_manage(auth.actor, project):
        raise HTTPException(403, "Só quem criou o projeto ou o supervisor do grupo muda o dono.")
    project.name, project.team_id, project.owner_id = name, team_id, owner_id
    project.updated_at = func.now()
    await db.commit()


async def remove(db: AsyncSession, auth: Auth, project: Project) -> None:
    if not can_manage(auth.actor, project):
        raise HTTPException(403, "Só quem criou o projeto ou o supervisor do grupo o apaga.")
    await db.delete(project)
    await db.commit()


# O quadro --------------------------------------------------------------------------------------


@dataclass
class Board:
    steps: list[ProjectStep]
    links: list[ProjectLink]


async def board(db: AsyncSession, project: Project) -> Board:
    steps = await db.scalars(
        select(ProjectStep).where(ProjectStep.project_id == project.id).order_by(ProjectStep.id)
    )
    links = await db.scalars(select(ProjectLink).where(ProjectLink.project_id == project.id))
    return Board(list(steps), list(links))


async def _touch(db: AsyncSession, project: Project) -> None:
    """Cada mudança no quadro conta como mexer no projeto (a ordem da lista)."""
    await db.execute(update(Project).where(Project.id == project.id).values(updated_at=func.now()))
    await db.commit()


def _title(value: str) -> str:
    title = value.strip()
    if not title:
        raise HTTPException(422, "Informe o título da etapa.")
    if len(title) > TITLE_MAX:
        raise HTTPException(422, "O título da etapa pode ter até 200 caracteres.")
    return title


def _coord(value: int) -> int:
    if not -COORD_MAX <= value <= COORD_MAX:
        raise HTTPException(422, "Posição inválida.")
    return value


async def _step(db: AsyncSession, project: Project, step_id: int) -> ProjectStep:
    step = await db.scalar(
        select(ProjectStep).where(ProjectStep.id == step_id, ProjectStep.project_id == project.id)
    )
    if step is None:
        raise HTTPException(404, "Etapa não encontrada.")
    return step


async def add_step(db: AsyncSession, project: Project, title: str, x: int, y: int) -> ProjectStep:
    step = ProjectStep(project_id=project.id, title=_title(title), x=_coord(x), y=_coord(y))
    db.add(step)
    await db.flush()
    await _touch(db, project)
    return step


async def rename_step(db: AsyncSession, project: Project, step_id: int, title: str) -> None:
    step = await _step(db, project, step_id)
    step.title = _title(title)
    await _touch(db, project)


async def move_step(db: AsyncSession, project: Project, step_id: int, x: int, y: int) -> None:
    step = await _step(db, project, step_id)
    step.x, step.y = _coord(x), _coord(y)
    await _touch(db, project)


async def style_step(
    db: AsyncSession, project: Project, step_id: int, shape: str, color: str | None
) -> None:
    """A forma e a cor da etapa (sem cor: nula)."""
    if shape not in SHAPES:
        raise HTTPException(422, "Forma inválida.")
    if color is not None and color not in COLORS:
        raise HTTPException(422, "Cor inválida.")
    step = await _step(db, project, step_id)
    step.shape, step.color = shape, color
    await _touch(db, project)


async def remove_step(db: AsyncSession, project: Project, step_id: int) -> None:
    """Apaga a etapa e as ligações dela (pelo ON DELETE CASCADE)."""
    step = await _step(db, project, step_id)
    await db.delete(step)
    await _touch(db, project)


async def link(
    db: AsyncSession,
    project: Project,
    source_id: int,
    target_id: int,
    source_side: str | None = None,
    target_side: str | None = None,
) -> None:
    """Seta de `source` para `target`, do lado `source_side` de uma ao `target_side` da outra.
    Uma seta que fecharia um ciclo (a etapa dependeria dela mesma) é recusada; a mesma seta de
    novo só muda os lados."""
    if source_id == target_id:
        raise HTTPException(422, "Uma etapa não se liga a ela mesma.")
    if any(side is not None and side not in SIDES for side in (source_side, target_side)):
        raise HTTPException(422, "Lado inválido.")
    await _step(db, project, source_id)
    await _step(db, project, target_id)
    rows = await db.execute(
        select(ProjectLink.source_id, ProjectLink.target_id).where(
            ProjectLink.project_id == project.id
        )
    )
    after: dict[int, set[int]] = {}
    for source, target in rows:
        after.setdefault(source, set()).add(target)
    if target_id in after.get(source_id, set()):
        await db.execute(
            update(ProjectLink)
            .where(ProjectLink.source_id == source_id, ProjectLink.target_id == target_id)
            .values(source_side=source_side, target_side=target_side)
        )
        await _touch(db, project)
        return
    # Fecha um ciclo se, saindo do target pelas setas, se chega ao source.
    seen, pending = set(), [target_id]
    while pending:
        current = pending.pop()
        if current == source_id:
            raise HTTPException(422, "Essa ligação fecharia um ciclo entre as etapas.")
        if current not in seen:
            seen.add(current)
            pending.extend(after.get(current, ()))
    db.add(
        ProjectLink(
            project_id=project.id,
            source_id=source_id,
            target_id=target_id,
            source_side=source_side,
            target_side=target_side,
        )
    )
    await _touch(db, project)


async def unlink(db: AsyncSession, project: Project, source_id: int, target_id: int) -> None:
    await db.execute(
        delete(ProjectLink).where(
            ProjectLink.project_id == project.id,
            ProjectLink.source_id == source_id,
            ProjectLink.target_id == target_id,
        )
    )
    await _touch(db, project)
