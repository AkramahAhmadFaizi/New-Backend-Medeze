"""Answer of the timer endpoint."""
from pydantic import BaseModel


class ReconcileOut(BaseModel):
    checked: int          # pending bookings looked at in this run
    confirmed: int        # were paid: now confirmed (and emailed)
    expired: int          # hold gone, nobody paid: cancelled, coupon and slot given back
    still_pending: int    # still waiting for payment (hold alive)
    errors: int           # could not be checked (Medisina down, bad data, ...): left untouched
    busy: bool = False    # true: another run was already in progress, this one did nothing
