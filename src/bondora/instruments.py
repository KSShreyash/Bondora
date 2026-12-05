"""Term-sheet model. A ``BondSpec`` is immutable and validated at construction time,
so an invalid instrument can never reach the pricer."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from .conventions import BDC, DayCount, Frequency, YieldConvention
from .errors import ValidationError

HUNDRED = Decimal(100)
MAX_TENOR_DAYS = 100 * 366  # perpetuals are out of scope


def _dec(x, name: str) -> Decimal:
    try:
        d = x if isinstance(x, Decimal) else Decimal(str(x))
    except Exception as exc:  # noqa: BLE001 - re-raised as a domain error
        raise ValidationError(f"{name} is not a number: {x!r}") from exc
    if not d.is_finite():
        raise ValidationError(f"{name} must be finite, got {x!r}")
    return d


@dataclass(frozen=True)
class BondSpec:
    """A fixed-income term sheet. All money amounts are per 100 of original face.

    amortization   -- ((date, percent_of_original_face), ...) partial redemptions at par,
                      dates must fall on the unadjusted coupon schedule.
    step_ups       -- ((effective_date, new_annual_rate), ...) applies to periods whose
                      accrual starts on/after the effective date.
    call_schedule  -- ((date, call_price_per_100), ...) issuer calls on coupon dates.
    ex_coupon_days -- record-date gap (calendar days) before a coupon date; a trade settling
                      inside it does not receive that coupon.
    sebi_holiday_rule -- if maturity is a holiday, redeem on the preceding business day and
                      accrue interest only up to that day (SEBI circular, 2013).
    """

    bond_id: str
    issue_date: date
    maturity_date: date
    coupon_rate: Decimal
    frequency: Frequency
    day_count: DayCount
    face: Decimal = HUNDRED
    redemption: Decimal = HUNDRED
    bdc: BDC = BDC.FOLLOWING
    eom: bool = False
    first_coupon_date: date | None = None
    amortization: tuple[tuple[date, Decimal], ...] = field(default_factory=tuple)
    step_ups: tuple[tuple[date, Decimal], ...] = field(default_factory=tuple)
    call_schedule: tuple[tuple[date, Decimal], ...] = field(default_factory=tuple)
    ex_coupon_days: int = 0
    yield_convention: YieldConvention = YieldConvention.STREET
    sebi_holiday_rule: bool = False
    currency: str = "INR"
    sector: str = ""   # issuer peer group (e.g. GSEC, PSU, NBFC); drives model spreads

    def __post_init__(self) -> None:
        set_ = lambda k, v: object.__setattr__(self, k, v)  # noqa: E731 - frozen dataclass
        set_("frequency", Frequency(self.frequency))
        set_("day_count", DayCount(self.day_count))
        set_("bdc", BDC(self.bdc))
        set_("yield_convention", YieldConvention(self.yield_convention))
        set_("coupon_rate", _dec(self.coupon_rate, "coupon_rate"))
        set_("face", _dec(self.face, "face"))
        set_("redemption", _dec(self.redemption, "redemption"))
        set_("amortization", tuple(sorted((d, _dec(p, "amortization")) for d, p in self.amortization)))
        set_("step_ups", tuple(sorted((d, _dec(r, "step_up rate")) for d, r in self.step_ups)))
        set_("call_schedule", tuple(sorted((d, _dec(p, "call price")) for d, p in self.call_schedule)))
        self._validate()

    def _validate(self) -> None:
        if not self.bond_id:
            raise ValidationError("bond_id is required")
        if self.maturity_date <= self.issue_date:
            raise ValidationError(f"{self.bond_id}: maturity must be after issue")
        if (self.maturity_date - self.issue_date).days > MAX_TENOR_DAYS:
            raise ValidationError(f"{self.bond_id}: tenor above 100 years is not supported")
        if not (Decimal(0) <= self.coupon_rate < Decimal(1)):
            raise ValidationError(f"{self.bond_id}: coupon_rate must be in [0, 1)")
        if self.frequency is Frequency.ZERO and self.coupon_rate != 0:
            raise ValidationError(f"{self.bond_id}: zero-coupon bond cannot carry a coupon rate")
        if self.face <= 0 or self.redemption <= 0:
            raise ValidationError(f"{self.bond_id}: face and redemption must be positive")
        if not 0 <= self.ex_coupon_days <= 60:
            raise ValidationError(f"{self.bond_id}: ex_coupon_days must be within 0..60")
        if self.first_coupon_date is not None and not (self.issue_date < self.first_coupon_date <= self.maturity_date):
            raise ValidationError(f"{self.bond_id}: first_coupon_date must lie in (issue, maturity]")
        total = sum((p for _, p in self.amortization), Decimal(0))
        if any(p <= 0 for _, p in self.amortization) or total >= HUNDRED:
            raise ValidationError(f"{self.bond_id}: amortisation must be positive and total < 100% of face")
        for d, r in self.step_ups:
            if not (self.issue_date < d < self.maturity_date) or not (Decimal(0) <= r < Decimal(1)):
                raise ValidationError(f"{self.bond_id}: invalid step-up ({d}, {r})")
        for d, p in self.call_schedule:
            if not (self.issue_date < d < self.maturity_date) or p <= 0:
                raise ValidationError(f"{self.bond_id}: invalid call ({d}, {p})")

    def rate_at(self, accrual_start: date) -> Decimal:
        rate = self.coupon_rate
        for eff, r in self.step_ups:
            if accrual_start >= eff:
                rate = r
        return rate
