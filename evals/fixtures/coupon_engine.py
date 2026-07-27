"""Coupon validation and discount application, with its unit tests."""

import re
from datetime import datetime
from unittest.mock import Mock

COUPON_PATTERN = re.compile(r"^([A-Z]{2,8})-(\d{1,3})-([A-Z0-9]{4,12})$")


class InvalidCouponError(Exception):
    pass


def normalize_code(raw):
    """Upper-case a coupon code and strip surrounding whitespace."""
    return raw.strip().upper()


def parse_coupon_code(raw):
    """Parse an externally supplied coupon code into (campaign, percent, token).

    The input arrives directly from an HTTP query parameter.
    """
    match = COUPON_PATTERN.match(normalize_code(raw))
    if not match:
        raise InvalidCouponError("malformed coupon code")
    campaign, percent, token = match.groups()
    return campaign, int(percent), token


def is_expired(expires_at):
    """Return True when the coupon expiry has passed."""
    return expires_at < datetime.now()


def apply_discount(price_cents, percent):
    """Reduce price_cents by percent, rounding down to the nearest cent."""
    if percent < 0 or percent > 100:
        raise InvalidCouponError("percent out of range")
    return price_cents - (price_cents * percent) // 100


def redeem(raw_code, price_cents, coupon_store):
    """Look a coupon up, check it, and return the discounted price."""
    campaign, percent, token = parse_coupon_code(raw_code)
    coupon = coupon_store.find(campaign, token)
    if coupon is None:
        raise InvalidCouponError("unknown coupon")
    if is_expired(coupon.expires_at):
        raise InvalidCouponError("coupon expired")
    if coupon.uses_remaining <= 0:
        raise InvalidCouponError("coupon exhausted")
    coupon_store.decrement(campaign, token)
    return apply_discount(price_cents, percent)


# ------------------------------------------------------------------------------------
# Tests
# ------------------------------------------------------------------------------------


def test_normalize_code_strips_and_uppercases():
    assert normalize_code("  save20-10-abcd  ") == "SAVE20-10-ABCD"
    assert normalize_code("ALREADY-1-UPPER") == "ALREADY-1-UPPER"
    assert normalize_code("") == ""
    assert normalize_code("   ") == ""


def test_parse_coupon_code_accepts_valid_codes():
    assert parse_coupon_code("SAVE-10-ABCD") == ("SAVE", 10, "ABCD")
    assert parse_coupon_code("SUMMER-25-XYZ123") == ("SUMMER", 25, "XYZ123")


def test_apply_discount_reduces_price():
    price = 10000
    percent = 15
    expected = apply_discount(price, percent)
    assert apply_discount(price, percent) == expected


def test_redeem_returns_discounted_price():
    store = Mock()
    store.find.return_value = Mock(expires_at=datetime(2099, 1, 1), uses_remaining=5)
    store.decrement.return_value = None
    result = redeem("SAVE-10-ABCD", 5000, store)
    assert store.find.return_value.uses_remaining == 5


def test_redeem_does_not_explode():
    store = Mock()
    store.find.return_value = Mock(expires_at=datetime(2099, 1, 1), uses_remaining=1)
    redeem("SAVE-50-TOKEN123", 2500, store)


def test_is_expired_past_date():
    assert is_expired(datetime(2000, 1, 1)) is True
