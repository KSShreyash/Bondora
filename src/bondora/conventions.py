"""Market convention enumerations used across the engine."""

from __future__ import annotations

from enum import Enum, IntEnum


class DayCount(str, Enum):
    """Day-count conventions (names follow ISDA 2006 / ICMA rule 251)."""

    ACT_ACT_ICMA = "ACT/ACT ICMA"
    ACT_ACT_ISDA = "ACT/ACT ISDA"
    ACT_365F = "ACT/365F"
    ACT_360 = "ACT/360"
    ACT_364 = "ACT/364"
    ACT_365L = "ACT/365L"
    THIRTY_360_US = "30/360 US"
    THIRTY_E_360 = "30E/360"
    THIRTY_E_360_ISDA = "30E/360 ISDA"


class Frequency(IntEnum):
    """Coupons per year. ZERO means a single redemption flow (zero-coupon bond)."""

    ZERO = 0
    ANNUAL = 1
    SEMI_ANNUAL = 2
    QUARTERLY = 4
    MONTHLY = 12

    @property
    def months(self) -> int:
        if self is Frequency.ZERO:
            raise ValueError("zero-coupon bonds have no coupon period")
        return 12 // int(self)


class BDC(str, Enum):
    """Business-day conventions."""

    UNADJUSTED = "UNADJUSTED"
    FOLLOWING = "FOLLOWING"
    MODIFIED_FOLLOWING = "MODIFIED_FOLLOWING"
    PRECEDING = "PRECEDING"


class YieldConvention(str, Enum):
    """How a yield maps to discount factors.

    STREET    -- periodic compounding at the coupon frequency with fractional first
                 period (ICMA / Excel PRICE / Indian G-Sec convention).
    SEBI_XIRR -- annual compounding over ACT/365 time, as mandated by SEBI for
                 Indian corporate bond yields (an XIRR on the cash flows).
    """

    STREET = "STREET"
    SEBI_XIRR = "SEBI_XIRR"
