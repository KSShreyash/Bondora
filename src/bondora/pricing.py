"""Reference pricing engine in exact decimal arithmetic (34 significant digits).

Yield conventions
-----------------
STREET     Dirty = sum_k CF_k / (1 + y/f)^(w + k)
           w = remaining fraction of the current coupon period, in regular periods:
           w = (tau(start, end) - tau(start, settle)) / tau_regular, with tau the bond's day
           count. For regular periods this is DSC/E = 1 - A/E (Excel PRICE / ICMA).
           Zero-coupon bonds use f = 1 and t = tau(settle, maturity).
SEBI_XIRR  Dirty = sum_i CF_i / (1 + y)^((pay_i - settle) / 365)   (SEBI corporate bonds)

All money is per 100 of original face. Values are returned unrounded; rounding happens
only where money changes hands (``settlement_amount``) or at the presentation layer.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal, localcontext

from .calendar import WEEKENDS_ONLY, HolidayCalendar, add_months
from .cashflows import CashFlow, build_cashflows, is_thirty_360, period_fraction
from .conventions import Frequency, YieldConvention
from .errors import ConvergenceError, ValidationError
from .instruments import HUNDRED, BondSpec
from .precision import CONTEXT, frac_to_dec, pinned, quantize

ZERO = Decimal(0)
ONE = Decimal(1)
_YIELD_TOL = Decimal("1e-28")
_MAX_ITER = 400
MAX_PRICE = Decimal("1e6")         # per 100 face; anything above is a data error, not a bond
MAX_FACE_AMOUNT = Decimal("1e15")  # Rs 1e15 = 100 lakh crore, far above any single trade
FIXED_DP = 25  # decimal places of reported prices (far below a paisa per crore)


@dataclass(frozen=True)
class PriceResult:
    dirty: Decimal
    clean: Decimal
    accrued: Decimal
    yield_: Decimal


@dataclass(frozen=True)
class RiskResult:
    macaulay_duration: Decimal   # years
    modified_duration: Decimal   # -1/P dP/dy
    convexity: Decimal           # 1/P d2P/dy2
    dv01: Decimal                # price change per 1bp, per 100 face
    yield_elasticity: Decimal    # (dP/P)/(dy/y) = -D_mod * y


@dataclass(frozen=True)
class Timeline:
    """Future cash flows the buyer receives, with discount times in compounding units."""

    times: tuple[Decimal, ...]
    amounts: tuple[Decimal, ...]
    accrued: Decimal
    g: Decimal  # compounding frequency: base = 1 + y / g

    def base(self, y: Decimal) -> Decimal:
        b = ONE + y / self.g
        if b <= 0:
            raise ValidationError(f"yield {y} is at or below -{self.g} (non-positive discount base)")
        return b


class BondPricer:
    """Prices one instrument. Cash flows are built once and reused across settlements."""

    @pinned
    def __init__(self, spec: BondSpec, cal: HolidayCalendar = WEEKENDS_ONLY,
                 flows: list[CashFlow] | None = None):
        self.spec = spec
        self.cal = cal
        self.flows = flows if flows is not None else build_cashflows(spec, cal)

    # ---- settlement-date state ---------------------------------------------------------

    def _check_settle(self, settle: date) -> None:
        if settle < self.spec.issue_date:
            raise ValidationError(f"{self.spec.bond_id}: settlement {settle} before issue")
        if settle >= self.flows[-1].accrual_end:
            raise ValidationError(f"{self.spec.bond_id}: settlement {settle} on/after maturity")

    def _current_index(self, settle: date, flows: list[CashFlow]) -> int:
        for i, f in enumerate(flows):
            if f.accrual_start <= settle < f.accrual_end:
                return i
        raise ValidationError(f"{self.spec.bond_id}: settlement {settle} outside the schedule")

    def _regular_start(self, ref_end: date) -> date:
        """Start of the regular (notional) coupon period ending at ref_end, on the maturity grid."""
        months = self.spec.frequency.months
        k = 0
        while add_months(self.spec.maturity_date, -k * months, self.spec.eom) > ref_end:
            k += 1
        if add_months(self.spec.maturity_date, -k * months, self.spec.eom) != ref_end:
            return add_months(ref_end, -months, self.spec.eom)
        return add_months(self.spec.maturity_date, -(k + 1) * months, self.spec.eom)

    def _regular_fraction(self, ref_end: date) -> Decimal:
        """Year fraction of one regular coupon period ending at ref_end (exactly 1/f for 30/360)."""
        if is_thirty_360(self.spec.day_count):
            return ONE / Decimal(int(self.spec.frequency))
        start = self._regular_start(ref_end)
        return frac_to_dec(period_fraction(self.spec, start, ref_end, ref_end))

    def _is_ex(self, settle: date, cur: CashFlow) -> bool:
        """The current flow belongs to the seller: we are inside its record-date window, or it
        was already paid (a business-day roll moved payment before a non-business settlement)."""
        return (self.spec.ex_coupon_days > 0 and settle >= cur.ex_date) or cur.pay_date <= settle

    @pinned
    def accrued(self, settle: date) -> Decimal:
        self._check_settle(settle)
        return self._accrued(settle, self.flows, self._current_index(settle, self.flows))

    def _accrued(self, settle: date, flows: list[CashFlow], idx: int) -> Decimal:
        cur = flows[idx]
        with localcontext(CONTEXT):
            frac = frac_to_dec(period_fraction(self.spec, cur.accrual_start, settle, cur.ref_end))
            acc = cur.notional * cur.rate * min(frac, frac_to_dec(cur.accrual_fraction))
            if self._is_ex(settle, cur):
                acc -= cur.coupon
            return acc

    def _buyer_amounts(self, settle: date, flows: list[CashFlow], idx: int) -> list[Decimal]:
        """Cash the buyer receives from each remaining flow. In the record-date window the
        whole current payment (coupon and any redemption) goes to the record-date holder,
        as in Indian market practice; the final redemption cannot be traded ex."""
        if self._is_ex(settle, flows[idx]):
            if idx == len(flows) - 1:
                raise ValidationError(f"{self.spec.bond_id}: settlement {settle} falls in the record-date "
                                      "window of the final redemption; the bond is no longer tradable")
            return [ZERO] + [f.amount for f in flows[idx + 1:]]
        return [f.amount for f in flows[idx:]]

    @pinned
    def future_cashflows(self, settle: date) -> list[tuple[date, Decimal]]:
        """(payment date, amount) pairs the buyer receives when settling on ``settle``."""
        self._check_settle(settle)
        idx = self._current_index(settle, self.flows)
        amounts = self._buyer_amounts(settle, self.flows, idx)
        return [(f.pay_date, a) for f, a in zip(self.flows[idx:], amounts) if a != 0]

    @pinned
    def timeline(self, settle: date, flows: list[CashFlow] | None = None) -> Timeline:
        flows = self.flows if flows is None else flows
        self._check_settle(settle)
        idx = self._current_index(settle, flows)
        cur = flows[idx]
        accrued = self._accrued(settle, flows, idx)
        amounts = self._buyer_amounts(settle, flows, idx)
        with localcontext(CONTEXT):
            if self.spec.yield_convention is YieldConvention.SEBI_XIRR:
                times = [Decimal((f.pay_date - settle).days) / Decimal(365) for f in flows[idx:]]
                g = ONE
            elif self.spec.frequency is Frequency.ZERO:
                times = [frac_to_dec(period_fraction(self.spec, settle, cur.accrual_end, cur.ref_end))]
                g = ONE
            else:
                full = frac_to_dec(cur.accrual_fraction)
                done = frac_to_dec(period_fraction(self.spec, cur.accrual_start, settle, cur.ref_end))
                w = (full - done) / self._regular_fraction(cur.ref_end)
                if w <= 0:
                    # 30/360 can count the last day(s) of a period as zero (e.g. 30-May to a
                    # 31-May maturity). Discount over the actual days left instead.
                    start = self._regular_start(cur.ref_end)
                    w = Decimal((cur.accrual_end - settle).days) / Decimal((cur.ref_end - start).days)
                times = [w + k for k in range(len(amounts))]
                g = Decimal(int(self.spec.frequency))
        keep = [(t, a) for t, a in zip(times, amounts) if a != 0]
        return Timeline(times=tuple(t for t, _ in keep), amounts=tuple(a for _, a in keep),
                        accrued=accrued, g=g)

    # ---- core maths ------------------------------------------------------------------------

    @staticmethod
    def _moments(tl: Timeline, y: Decimal) -> tuple[Decimal, Decimal, Decimal, Decimal]:
        """Return (P, sum t*cf*df, sum t(t+1)*cf*df, base)."""
        with localcontext(CONTEXT):
            base = tl.base(y)
            ln_b = base.ln()
            p = s1 = s2 = ZERO
            for t, a in zip(tl.times, tl.amounts):
                pv = a * (-t * ln_b).exp()
                p += pv
                s1 += t * pv
                s2 += t * (t + ONE) * pv
            return p, s1, s2, base

    @staticmethod
    @pinned
    def dirty_price(tl: Timeline, y: Decimal) -> Decimal:
        return BondPricer._moments(tl, y)[0]

    @pinned
    def price(self, settle: date, y: Decimal) -> PriceResult:
        y = _as_decimal(y, "yield")
        tl = self.timeline(settle)
        # Fixed point at 1e-25: with <= 9 integer digits every value fits in 34 significant
        # digits, so clean = dirty - accrued and dirty = clean + accrued are both exact.
        dirty = quantize(_bounded(self.dirty_price(tl, y), "dirty price"), FIXED_DP)
        accrued = quantize(_bounded(tl.accrued, "accrued interest"), FIXED_DP)
        with localcontext(CONTEXT):
            return PriceResult(dirty=dirty, clean=dirty - accrued, accrued=accrued, yield_=y)

    @pinned
    def risk(self, settle: date, y: Decimal) -> RiskResult:
        y = _as_decimal(y, "yield")
        tl = self.timeline(settle)
        p, s1, s2, base = self._moments(tl, y)
        with localcontext(CONTEXT):
            g = tl.g
            mac = s1 / (g * p)
            mod = s1 / (g * base * p)
            conv = s2 / (g * g * base * base * p)
            return RiskResult(macaulay_duration=mac, modified_duration=mod, convexity=conv,
                              dv01=mod * p / Decimal(10000), yield_elasticity=-mod * y)

    @pinned
    def yield_from_clean(self, settle: date, clean: Decimal) -> Decimal:
        clean = _as_decimal(clean, "price")
        if clean <= 0:
            raise ValidationError("price must be positive")
        _bounded(clean, "price")
        tl = self.timeline(settle)
        with localcontext(CONTEXT):
            return solve_yield(tl, clean + tl.accrued, guess=self.spec.coupon_rate)

    @pinned
    def yield_to_worst(self, settle: date, clean: Decimal) -> tuple[Decimal, date]:
        """Minimum of yield-to-maturity and yield-to-call over future call dates.

        A call whose record-date window already contains settlement is not a candidate: its
        redemption would go to the record-date holder, so a buyer could never receive it."""
        best = (self.yield_from_clean(settle, clean), self.spec.maturity_date)
        for call_date, call_price in self.spec.call_schedule:
            if call_date <= settle:
                continue
            flows = _truncate_at_call(self.flows, call_date, call_price)
            if self._is_ex(settle, flows[-1]):
                continue
            tl = self.timeline(settle, flows)
            with localcontext(CONTEXT):
                y = solve_yield(tl, clean + tl.accrued, guess=self.spec.coupon_rate)
            if y < best[0]:
                best = (y, call_date)
        return best

    @pinned
    def settlement_amount(self, settle: date, y: Decimal, face_amount: Decimal) -> Decimal:
        """Cash the buyer pays for ``face_amount`` of original face, rounded to 0.01 half-even."""
        face_amount = _as_decimal(face_amount, "face_amount")
        if not ZERO < face_amount <= MAX_FACE_AMOUNT:
            raise ValidationError(f"face_amount must be in (0, {MAX_FACE_AMOUNT}]")
        dirty = self.price(settle, y).dirty
        with localcontext(CONTEXT):
            return quantize(dirty * face_amount / HUNDRED, 2)


def _truncate_at_call(flows: list[CashFlow], call_date: date, call_price: Decimal) -> list[CashFlow]:
    out: list[CashFlow] = []
    for f in flows:
        if f.ref_end < call_date:
            out.append(f)
        elif f.ref_end == call_date:
            with localcontext(CONTEXT):
                principal = f.notional * call_price / HUNDRED
            out.append(CashFlow(**{**f.__dict__, "notional_repaid": f.notional, "principal": principal}))
            break
    return out


@pinned
def solve_yield(tl: Timeline, target_dirty: Decimal, guess: Decimal = Decimal("0.05")) -> Decimal:
    """Safeguarded Newton: Newton steps on the analytic derivative, falling back to
    bisection whenever a step leaves the current bracket. Price is strictly decreasing
    in yield for positive cash flows, so the bracket always shrinks around the unique root."""
    if not tl.times or all(t == 0 for t in tl.times):
        raise ConvergenceError("price does not depend on yield (no discountable cash flows)")
    lo = -tl.g + tl.g * Decimal("1e-9")
    hi = ONE
    if BondPricer.dirty_price(tl, lo) < target_dirty:
        raise ConvergenceError(f"price {target_dirty} implies a yield below {lo}")
    while BondPricer.dirty_price(tl, hi) > target_dirty:
        hi *= 4
        if hi > Decimal(1_000_000):
            raise ConvergenceError(f"price {target_dirty} implies a yield above 1e6")
    y = guess if lo < guess < hi else (lo + hi) / 2
    for _ in range(_MAX_ITER):
        p, s1, _, base = BondPricer._moments(tl, y)
        diff = p - target_dirty
        if diff == 0:
            return y
        if diff > 0:
            lo = y
        else:
            hi = y
        deriv = -s1 / (tl.g * base)  # dP/dy
        y_new = y - diff / deriv if deriv != 0 else (lo + hi) / 2
        if not (lo < y_new < hi):
            y_new = (lo + hi) / 2
        if abs(y_new - y) <= _YIELD_TOL:
            return y_new
        y = y_new
    raise ConvergenceError(f"yield solve did not converge (last y={y})")


def _bounded(x: Decimal, what: str) -> Decimal:
    """Reject magnitudes no real bond has; they also exceed the 25-dp fixed-point range."""
    if not x.is_finite() or abs(x) > MAX_PRICE:
        raise ValidationError(f"{what} {x:.6E} is outside the supported range (|x| <= {MAX_PRICE} per 100)")
    return x


def _as_decimal(x, name: str) -> Decimal:
    try:
        d = x if isinstance(x, Decimal) else Decimal(str(x))
    except Exception as exc:  # noqa: BLE001
        raise ValidationError(f"{name} is not a number: {x!r}") from exc
    if not d.is_finite():
        raise ValidationError(f"{name} must be finite")
    return d
