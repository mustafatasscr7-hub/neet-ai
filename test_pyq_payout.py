"""Small, targeted unit tests for the contractor payout math (PYQ_PRICE_USD_PER_Q /
PYQ_DUP_DEDUCT_FROM) -- no network, no Supabase. Run with dummy credentials, e.g.:
  OPENAI_KEY=dummy SUPABASE_URL=https://example.supabase.co SUPABASE_KEY=dummy \
  SUPABASE_SERVICE_KEY=dummy DEEPSEEK_KEY=dummy QWEN_API_KEY=dummy GEMINI_API_KEY=dummy \
  ADMIN_PASSWORD=dummy python -m pytest test_pyq_payout.py
"""
from datetime import timedelta

import server


def test_error_rejection_is_deducted():
    assert server._pyq_reject_classify("Garbled text: OCR ate half the options", None) == "error"
    assert server._pyq_reject_classify("Wrong answer key", server.PYQ_DUP_DEDUCT_FROM) == "error"


def test_duplicate_before_cutoff_is_free():
    before = server.PYQ_DUP_DEDUCT_FROM - timedelta(days=1)
    assert server._pyq_reject_classify("Duplicate", before) == "duplicate_free"
    assert server._pyq_reject_classify("Duplicate: same as question abc123", before) == "duplicate_free"


def test_duplicate_on_cutoff_day_is_deducted():
    # Midday on the cutoff day itself, and the exact cutoff instant -- both "on or after", so
    # both deducted, not free.
    midday = server.PYQ_DUP_DEDUCT_FROM + timedelta(hours=12)
    assert server._pyq_reject_classify("Duplicate", midday) == "duplicate_deducted"
    assert server._pyq_reject_classify("Duplicate", server.PYQ_DUP_DEDUCT_FROM) == "duplicate_deducted"


def test_duplicate_after_cutoff_is_deducted():
    after = server.PYQ_DUP_DEDUCT_FROM + timedelta(days=1)
    assert server._pyq_reject_classify("Duplicate", after) == "duplicate_deducted"


def test_payable_and_amount_rounding():
    # 1000 uploaded, 50 errors, 30 deducted duplicates -> 920 payable * $0.018 = $16.56.
    result = server._pyq_payable_amount(1000, 50, 30)
    assert result == {"payable": 920, "amount_usd": 16.56}

    # Free duplicates never reduce payable -- only rejected_errors/duplicates_deducted do.
    result = server._pyq_payable_amount(1000, 0, 0)
    assert result == {"payable": 1000, "amount_usd": 18.00}

    # Fractional-cent rounding: 1944 payable * $0.018 = $34.992, rounds to $34.99.
    result = server._pyq_payable_amount(1944, 0, 0)
    assert result == {"payable": 1944, "amount_usd": 34.99}

    # Can't go negative even if deductions somehow exceed uploaded (stale log, manual edit, etc).
    result = server._pyq_payable_amount(5, 10, 0)
    assert result == {"payable": 0, "amount_usd": 0.0}


def test_zero_uploads():
    result = server._pyq_payable_amount(0, 0, 0)
    assert result == {"payable": 0, "amount_usd": 0.0}


def test_duplicates_marked_deducts_like_the_others():
    # "Mark duplicate" (pyq_duplicate_log's active-row count) is the 4th, optional argument --
    # defaults to 0 so every pre-existing 3-argument call site above is unaffected.
    result = server._pyq_payable_amount(1000, 50, 30, 0)
    assert result == {"payable": 920, "amount_usd": 16.56}

    # 1000 uploaded, 50 errors, 30 deducted duplicates, 5 marked duplicates -> 915 payable.
    result = server._pyq_payable_amount(1000, 50, 30, 5)
    assert result == {"payable": 915, "amount_usd": 16.47}

    # Can't go negative even if duplicates_marked alone exceeds uploaded.
    result = server._pyq_payable_amount(5, 0, 0, 10)
    assert result == {"payable": 0, "amount_usd": 0.0}

    # Omitting it entirely still works (the default), same result as passing 0 explicitly.
    assert server._pyq_payable_amount(1000, 50, 30) == server._pyq_payable_amount(1000, 50, 30, 0)


if __name__ == "__main__":
    test_error_rejection_is_deducted()
    test_duplicate_before_cutoff_is_free()
    test_duplicate_on_cutoff_day_is_deducted()
    test_duplicate_after_cutoff_is_deducted()
    test_payable_and_amount_rounding()
    test_zero_uploads()
    test_duplicates_marked_deducts_like_the_others()
    print("OK")
