"""Site and planned role of a position, set once before Send to Training (HIRE_FLOW_001, 2026-12-03).

The site is an RF-One restaurant with a current location; the planned role comes from the one Registry role
catalog (`restaurant_roles`). Training reads both from the position when the person is sent to Training,
so nobody has to type them again for the Registry card or Clover.
"""
from __future__ import annotations

from sqlalchemy import select

from rfone_data_store import models as m


def site_options(db):
    linked = select(m.RestaurantLocation.restaurant_id).where(m.RestaurantLocation.valid_to.is_(None))
    return [(r.id, r.name) for r in db.scalars(select(m.Restaurant).where(m.Restaurant.id.in_(linked)).order_by(m.Restaurant.name))]


def role_options(db):
    return [(r.id, r.name) for r in db.scalars(select(m.RestaurantRole).where(m.RestaurantRole.active.is_not(False))
                                                .order_by(m.RestaurantRole.name))]


def suggested_role_id(db, position):
    """The catalog role whose code is the position's role code, offered as the default choice."""
    return db.scalar(select(m.RestaurantRole.id).where(m.RestaurantRole.code == position.role_code,
                                                       m.RestaurantRole.active.is_not(False)).limit(1))


def missing(db, position) -> list[str]:
    out = []
    if not position.restaurant_id or position.restaurant_id not in {i for i, _ in site_options(db)}:
        out.append("site")
    if not position.planned_role_id or position.planned_role_id not in {i for i, _ in role_options(db)}:
        out.append("role")
    return out


def labels(db, position) -> tuple[str | None, str | None]:
    site = db.get(m.Restaurant, position.restaurant_id) if position.restaurant_id else None
    role = db.get(m.RestaurantRole, position.planned_role_id) if position.planned_role_id else None
    return (site.name if site else None), (role.name if role else None)


def save(db, position, *, restaurant_id, role_id) -> None:
    sites = {i for i, _ in site_options(db)}
    roles = {i for i, _ in role_options(db)}
    if restaurant_id not in sites:
        raise ValueError("Choose the site of the hire.")
    if role_id not in roles:
        raise ValueError("Choose the planned role.")
    position.restaurant_id, position.planned_role_id = restaurant_id, role_id
