"""POS prototype tables (migration p1o120261203).

`pos_table_assignments`: who holds a table. A partial unique index allows only ONE open assignment per
physical table, so two tablets choosing the same table at the same moment cannot both win: the database
refuses the second insert, whatever the number of web workers or instances.

`pos_orders`: the order sent to Clover for an assignment (unique per assignment: a table has one Clover
order). Later sends (Add to order) go onto that same Clover order and are kept in `payload["rounds"]`. It keeps the Clover order id, the outcome of the insertion and, separately, of the print
request, so a print can be retried without creating the order again.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, DateTime, Float, ForeignKey, Index, Integer, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from .. import models as m

ASSIGNMENT_OPEN = "OPEN"
ASSIGNMENT_CLOSED = "CLOSED"

# Insertion into Clover
ORDER_SUBMITTING = "SUBMITTING"   # the request is being sent now
ORDER_UNCERTAIN = "UNCERTAIN"     # no clear answer from Clover: check Clover before any new attempt
ORDER_CREATED = "CREATED"         # Clover returned the order id
ORDER_FAILED = "FAILED"           # Clover refused: nothing was created, the draft can be sent again

# Kitchen print
PRINT_NONE = "NONE"
PRINT_REQUESTED = "REQUESTED"     # Clover accepted the print request; printing not confirmed
PRINT_UNCERTAIN = "UNCERTAIN"     # no clear answer to the print request
PRINT_FAILED = "FAILED"
PRINT_PRINTED = "PRINTED"         # Clover reports the order lines as printed


class PosTableAssignment(m.Base):
    __tablename__ = "pos_table_assignments"
    __table_args__ = (
        Index("uq_pos_table_assignments_open_table", "physical_table_id", unique=True,
              postgresql_where=text("status = 'OPEN'"), sqlite_where=text("status = 'OPEN'")),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    location_id: Mapped[int] = mapped_column(ForeignKey("locations.id"), nullable=False)
    physical_table_id: Mapped[int] = mapped_column(ForeignKey("physical_tables.id"), nullable=False, index=True)
    table_service_id: Mapped[int | None] = mapped_column(ForeignKey("table_services.id"), nullable=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("rfone_accounts.id"), nullable=False, index=True)
    guest_count: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default=ASSIGNMENT_OPEN)
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class PosOrder(m.Base):
    __tablename__ = "pos_orders"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    assignment_id: Mapped[int] = mapped_column(ForeignKey("pos_table_assignments.id"), nullable=False, unique=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("rfone_accounts.id"), nullable=False)
    merchant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    submission_key: Mapped[str] = mapped_column(String(64), nullable=False)
    marker: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    payload: Mapped[dict] = mapped_column(JSON, nullable=False)
    order_state: Mapped[str] = mapped_column(String(16), nullable=False)
    order_message: Mapped[str] = mapped_column(Text, nullable=False, default="")
    attempt_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    clover_order_id: Mapped[str | None] = mapped_column(String(64), nullable=True, unique=True)
    clover_employee_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    employee_state: Mapped[str] = mapped_column(String(24), nullable=False, default="")
    print_state: Mapped[str] = mapped_column(String(16), nullable=False, default=PRINT_NONE)
    print_event_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    print_device_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    print_message: Mapped[str] = mapped_column(Text, nullable=False, default="")
    print_requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class PosDishLink(m.Base):
    """Which Training dish card (Visual Menu recipe) goes with a Clover item, confirmed once by a person
    (migration p2d120261212). Names in Clover and on the cards differ ("Bolognese - Fettuccine" /
    "Fettuccine Bolognese"), so a link is never guessed at service time. One card per Clover item; one card
    can go with several Clover items (a pizza in each size)."""
    __tablename__ = "pos_dish_links"
    __table_args__ = (Index("uq_pos_dish_links_item", "merchant_id", "clover_item_id", unique=True),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    merchant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    clover_item_id: Mapped[str] = mapped_column(String(64), nullable=False)
    recipe_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)   # kitchen_recipes.id (Training; the key is in the migration)
    confirmed_by_id: Mapped[int] = mapped_column(ForeignKey("rfone_accounts.id"), nullable=False)
    confirmed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class PosServiceRules(m.Base):
    """The rules of service for one restaurant (Pino, 13 Dec 2026): for each Clover category, whether it
    goes to the kitchen with the order, waits until the kitchen releases the food (desserts), or is a bar
    item; the standard minutes to release an order; and the extra time each further dish adds. One row
    per location, the rules in JSON (see pos/service_rules.py)."""
    __tablename__ = "pos_service_rules"

    location_id: Mapped[int] = mapped_column(ForeignKey("locations.id"), primary_key=True)
    rules: Mapped[dict] = mapped_column(JSON, nullable=False)
    updated_by_id: Mapped[int] = mapped_column(ForeignKey("rfone_accounts.id"), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class PosDraft(m.Base):
    """What a server has tapped in for a table but not sent yet, kept on the server (Shelbi, 18 Dec 2026)
    (migration p5d120261218). Before, the draft lived only in the tablet's own storage: if that tablet died,
    a dessert set to wait was lost. Now any tablet that opens the same table, after the server taps their
    name, finds it. One row per table assignment; `version` goes up with every save, so two tablets writing
    at once cannot overwrite each other unseen (the older one is told and reloads)."""
    __tablename__ = "pos_drafts"

    assignment_id: Mapped[int] = mapped_column(ForeignKey("pos_table_assignments.id"), primary_key=True)
    draft: Mapped[dict] = mapped_column(JSON, nullable=False)          # {"lines": [...], "key": "...", "sending": [...]}
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class PosCloverPace(m.Base):
    """One Clover pace per restaurant, shared by every web worker of every instance (Shelbi, 18 Dec 2026)
    (migration q6p120261218). `next_at` is the wall-clock second (epoch) at which the next Clover call of this
    merchant may start; each call moves it on by 1/rate in one UPDATE, so calls from anywhere are spaced out."""
    __tablename__ = "pos_clover_pace"

    merchant_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    next_at: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)


class PosCloverSlot(m.Base):
    """The "at the same time" part of the shared pace: one row per slot (0 .. at-once limit - 1). A call holds a
    slot while Clover answers; `lease_until` (epoch) frees the slot by itself if the worker holding it died."""
    __tablename__ = "pos_clover_slots"

    merchant_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    slot: Mapped[int] = mapped_column(Integer, primary_key=True)
    holder: Mapped[str | None] = mapped_column(String(96), nullable=True)
    lease_until: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)


class PosTwoBills(m.Base):
    """The "two bills" warning (Shelbi, 18 Dec 2026) (migration r7t120261218): one row per restaurant with the
    last read of today's Clover orders that the tablet did not make, so every web worker of every instance
    shares ONE read a minute. `next_read_at` (epoch) is taken by one UPDATE: the worker whose UPDATE changed
    the row reads Clover, every other one uses `orders` as it is. `read_at` is the last read Clover answered;
    an older read than a few minutes is never shown (see pos/two_bills.py)."""
    __tablename__ = "pos_two_bills"

    location_id: Mapped[int] = mapped_column(ForeignKey("locations.id"), primary_key=True)
    next_read_at: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    read_at: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    orders: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
