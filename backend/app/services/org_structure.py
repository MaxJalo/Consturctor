"""Управленческая структура из 1С ERP в базе Оркестратора.

Кто кому начальник: руководители своего подразделения и всех вышестоящих.
Ликвидированные подразделения и должности не учитываются: в 1С они помечены
приставкой «(ликв.)» в наименовании или лежат в папке «_Ликвидированные».
"""

from __future__ import annotations

import logging
import re
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Iterable

from sqlalchemy import delete, func, or_, select
from sqlalchemy.orm import Session

from app.clients.erp_sql import ErpOrgDept, ErpStaffAssignment
from app.models.org import OrgMember, OrgPerson, OrgPosition, OrgUnit
from app.models.user import AppUser
from app.services.profile_overrides import lookup_profile_overrides

logger = logging.getLogger(__name__)

_LIQUIDATED = re.compile(r"^\s*[(_]\s*ликв", re.IGNORECASE)
_sync_lock = threading.Lock()


class OrgStructureError(RuntimeError):
    pass


def fio_key(fio: str) -> str:
    return " ".join((fio or "").lower().replace("ё", "е").split())


def is_liquidated(name: str) -> bool:
    return bool(_LIQUIDATED.match(name or ""))


def current_staff_items(staff: Iterable[ErpStaffAssignment]) -> list[dict[str, str]]:
    """Открытые назначения без ликвидированных должностей и подразделений."""
    items: list[dict[str, str]] = []
    for row in staff:
        if is_liquidated(row.position) or is_liquidated(row.staff_unit):
            continue
        if is_liquidated(row.hr_department) or is_liquidated(row.staff_folder):
            continue
        items.append(
            {
                "fio": row.fio,
                "position": row.position,
                "department": row.hr_department or row.staff_folder,
            }
        )
    return items


@dataclass(frozen=True, slots=True)
class UnitRow:
    id: str
    name: str
    parent_id: str
    head_fio: str


@dataclass(frozen=True, slots=True)
class MemberRow:
    fio: str
    user_id: str
    position: str
    unit_id: str
    department: str
    position_id: str = ""
    person_id: str = ""


def build_units(departments: Iterable[ErpOrgDept]) -> tuple[list[UnitRow], set[str]]:
    """Действующие подразделения и названия ликвидированных (с учётом вложенности)."""
    by_id = {dept.id: dept for dept in departments}

    def liquidated(dept: ErpOrgDept) -> bool:
        current: ErpOrgDept | None = dept
        for _ in range(40):
            if current is None:
                return False
            if is_liquidated(current.name):
                return True
            current = by_id.get(current.parent_id)
        return False

    kept = [dept for dept in by_id.values() if not liquidated(dept)]
    kept_ids = {dept.id for dept in kept}
    dead_names = {dept.name for dept in by_id.values() if dept.id not in kept_ids}
    units = [
        UnitRow(
            id=dept.id,
            name=dept.name,
            parent_id=dept.parent_id if dept.parent_id in kept_ids else "",
            head_fio=dept.head_fio,
        )
        for dept in kept
    ]
    return units, dead_names


def build_members(
    staff: Iterable[ErpStaffAssignment],
    units: list[UnitRow],
    dead_names: set[str],
    login_ids: dict[str, str],
) -> list[MemberRow]:
    """Сотрудники с текущим назначением; подразделение ищем по имени отдела или папки ШР."""
    unit_by_name = {unit.name: unit for unit in units}
    members: dict[str, MemberRow] = {}
    for item in staff:
        key = fio_key(item.fio)
        if not key or key in members:
            continue
        if is_liquidated(item.position) or is_liquidated(item.staff_unit):
            continue
        if item.hr_department in dead_names or item.staff_folder in dead_names:
            continue
        unit = unit_by_name.get(item.hr_department) or unit_by_name.get(item.staff_folder)
        members[key] = MemberRow(
            fio=item.fio,
            user_id=login_ids.get(key, ""),
            position=item.position,
            unit_id=unit.id if unit else "",
            department=unit.name if unit else (item.hr_department or item.staff_folder),
            position_id=item.position_id,
            person_id=item.person_id,
        )
    for unit in units:
        key = fio_key(unit.head_fio)
        if key and key not in members:
            members[key] = MemberRow(
                fio=unit.head_fio,
                user_id=login_ids.get(key, ""),
                position="Руководитель",
                unit_id=unit.id,
                department=unit.name,
                position_id="",
                person_id="",
            )
    _apply_position_overrides(members)
    return list(members.values())


def _apply_position_overrides(members: dict[str, MemberRow]) -> None:
    """Должность из локального оверрайда не затирается следующей выгрузкой из 1С."""
    known_ids = {row.position: row.position_id for row in members.values() if row.position_id}
    for key, row in list(members.items()):
        _, forced = lookup_profile_overrides(row.fio)
        if not forced or forced == row.position:
            continue
        members[key] = MemberRow(
            fio=row.fio,
            user_id=row.user_id,
            position=forced,
            unit_id=row.unit_id,
            department=row.department,
            position_id=known_ids.get(forced) or row.position_id,
            person_id=row.person_id,
        )


def sync_org_structure(db: Session) -> dict[str, int | str]:
    """Перечитать структуру из ERP и заменить таблицы целиком. Идёт около полутора минут."""
    from app.clients import erp_sql

    if not _sync_lock.acquire(blocking=False):
        raise OrgStructureError("Синхронизация оргструктуры уже идёт")
    try:
        started = time.perf_counter()
        departments, staff = erp_sql.load_org_structure()
        logins = {fio_key(row.fio): row.id for row in erp_sql.search_user_directory(limit=20000)}
        units, dead_names = build_units(departments)
        members = build_members(staff, units, dead_names, logins)
        now = datetime.now(timezone.utc)
        positions = {m.position_id: m.position for m in members if m.position_id}
        for existing in db.execute(select(OrgPosition)).scalars():
            existing.is_active = existing.id in positions
            existing.synced_at = now
        for position_id, name in positions.items():
            position = db.get(OrgPosition, position_id)
            if position is None:
                db.add(
                    OrgPosition(
                        id=position_id,
                        name=name,
                        is_active=True,
                        synced_at=now,
                    )
                )
            else:
                position.name = name
                position.is_active = True
                position.synced_at = now
        db.flush()
        active_people = {m.person_id: m for m in members if m.person_id}
        for existing in db.execute(select(OrgPerson)).scalars():
            existing.is_active = existing.id in active_people
            existing.synced_at = now
        for person_id, member in active_people.items():
            person = db.get(OrgPerson, person_id)
            values = {
                "fio": member.fio,
                "fio_key": fio_key(member.fio),
                "user_id": member.user_id,
                "position_id": member.position_id or None,
                "position": member.position,
                "unit_id": member.unit_id,
                "department": member.department,
                "is_active": True,
                "synced_at": now,
            }
            if person is None:
                db.add(OrgPerson(id=person_id, **values))
            else:
                for field, value in values.items():
                    setattr(person, field, value)
        db.flush()
        db.execute(delete(OrgMember))
        db.execute(delete(OrgUnit))
        db.add_all(
            OrgUnit(id=u.id, name=u.name, parent_id=u.parent_id, head_fio=u.head_fio, synced_at=now) for u in units
        )
        db.add_all(
            OrgMember(
                fio_key=fio_key(m.fio),
                fio=m.fio,
                person_id=m.person_id or None,
                user_id=m.user_id,
                position=m.position,
                position_id=m.position_id or None,
                unit_id=m.unit_id,
                department=m.department,
                synced_at=now,
            )
            for m in members
        )
        db.commit()
        stats = {
            "units": len(units),
            "liquidated_units": len(departments) - len(units),
            "members": len(members),
            "members_with_login": sum(1 for m in members if m.user_id),
            "seconds": round(time.perf_counter() - started, 1),
        }
        logger.info("org structure synced: %s", stats)
        return stats
    finally:
        _sync_lock.release()


def org_status(db: Session) -> dict[str, int | str]:
    units = db.scalar(select(func.count()).select_from(OrgUnit)) or 0
    members = db.scalar(select(func.count()).select_from(OrgMember)) or 0
    synced = db.scalar(select(func.max(OrgMember.synced_at)))
    return {"units": units, "members": members, "synced_at": synced.isoformat() if synced else ""}


def member_by_fio(db: Session, fio: str) -> OrgMember | None:
    return db.get(OrgMember, fio_key(fio))


def people_in_department(db: Session, name: str) -> list[dict[str, str]]:
    """Все сотрудники подразделения: оргструктура, учётные записи и штатное расписание 1С."""
    title = " ".join((name or "").split())
    key = fio_key(title)
    if not key or is_liquidated(title):
        return []
    found: dict[str, dict[str, str]] = {}

    def add(fio: str, user_id: str, position: str) -> None:
        person = " ".join((fio or "").split())
        marker = fio_key(person)
        if not marker or is_liquidated(person) or is_liquidated(position):
            return
        current = found.get(marker)
        if current is None:
            found[marker] = {"id": (user_id or "").strip(), "fio": person, "position": (position or "").strip(), "department": title}
            return
        if user_id and not current["id"]:
            current["id"] = user_id.strip()
        if position and not current["position"]:
            current["position"] = position.strip()

    units = list(db.scalars(select(OrgUnit)).all())
    root_ids = [unit.id for unit in units if fio_key(unit.name) == key]
    children: dict[str, list[str]] = {}
    for unit in units:
        children.setdefault(unit.parent_id or "", []).append(unit.id)
    unit_ids: set[str] = set()
    stack = list(root_ids)
    while stack:
        current = stack.pop()
        if current in unit_ids:
            continue
        unit_ids.add(current)
        stack.extend(children.get(current, []))
    member_filter = [func.lower(OrgMember.department) == key]
    if unit_ids:
        member_filter.append(OrgMember.unit_id.in_(unit_ids))
    for member in db.scalars(select(OrgMember).where(or_(*member_filter))).all():
        add(member.fio, member.user_id, member.position)
    for user in db.scalars(select(AppUser).where(func.lower(AppUser.department) == key)).all():
        add(user.fio, user.id, user.position)
    for marker, person in list(found.items()):
        if person["id"]:
            continue
        member = db.get(OrgMember, marker)
        if member is not None and member.user_id:
            person["id"] = member.user_id
            continue
        account = db.scalar(select(AppUser).where(func.lower(AppUser.fio) == person["fio"].lower()))
        if account is not None:
            person["id"] = account.id
    return sorted(found.values(), key=lambda item: item["fio"].lower())


def boss_keys(db: Session, fio: str) -> set[str]:
    """ФИО (ключи) руководителей сотрудника: своего подразделения и всех вышестоящих."""
    own = fio_key(fio)
    member = member_by_fio(db, fio)
    if member is None:
        return set()
    units = {unit.id: unit for unit in db.execute(select(OrgUnit)).scalars()}
    bosses: set[str] = set()
    current = units.get(member.unit_id)
    for _ in range(40):
        if current is None:
            break
        head = fio_key(current.head_fio)
        if head and head != own:
            bosses.add(head)
        current = units.get(current.parent_id)
    return bosses


def assignable_members(db: Session, author_fio: str, *, search: str = "", limit: int = 5000) -> list[OrgMember]:
    """Кому можно поставить задачу: сотрудники с учётной записью, кроме себя и своих начальников."""
    if not org_status(db)["members"]:
        raise OrgStructureError("Оргструктура 1С ещё не загружена. Повторите через пару минут.")
    blocked = boss_keys(db, author_fio) | {fio_key(author_fio)}
    stmt = select(OrgMember).where(OrgMember.user_id != "").order_by(OrgMember.fio)
    needle = search.strip()
    if needle:
        like = f"%{needle}%"
        stmt = stmt.where(
            or_(OrgMember.fio.ilike(like), OrgMember.position.ilike(like), OrgMember.department.ilike(like))
        )
    rows = [row for row in db.execute(stmt).scalars() if row.fio_key not in blocked]
    return rows[:limit]
