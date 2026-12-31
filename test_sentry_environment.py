"""server.py's _compute_sentry_environment: which environment tag a Sentry event gets server-side.

Before this fix, _SENTRY_ENVIRONMENT was os.getenv("RAILWAY_ENVIRONMENT") or "production" --
RAILWAY_ENVIRONMENT is Railway's own per-project environment name, never something this app's
deploy docs ask anyone to set, so a dedicated staging Railway project whose one environment was
never renamed away from Railway's own default would still report "production". APP_ENV is this
app's own explicit flag (already required on the staging deploy for other purposes -- the noindex
header, /health/ready's "env" field), so it's checked first now.

Run with: python test_sentry_environment.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import server


def test_app_env_wins_when_set():
    assert server._compute_sentry_environment("staging", None) == "staging"
    assert server._compute_sentry_environment("staging", "production") == "staging"
    assert server._compute_sentry_environment("production", "staging") == "production"


def test_falls_back_to_railway_environment_when_app_env_unset():
    assert server._compute_sentry_environment(None, "staging") == "staging"
    assert server._compute_sentry_environment("", "staging") == "staging"


def test_falls_back_to_production_when_both_unset():
    assert server._compute_sentry_environment(None, None) == "production"
    assert server._compute_sentry_environment("", "") == "production"


def test_module_level_constant_matches_the_function_with_real_env():
    # _SENTRY_ENVIRONMENT itself was computed once at import time from the real os.environ --
    # recomputing it here with the actual values conftest.py/the real environment set and
    # checking it matches guards against the module-level call site ever drifting from the
    # function (e.g. the two getenv() calls silently swapped back to the old precedence).
    expected = server._compute_sentry_environment(os.getenv("APP_ENV"), os.getenv("RAILWAY_ENVIRONMENT"))
    assert server._SENTRY_ENVIRONMENT == expected


if __name__ == "__main__":
    test_app_env_wins_when_set()
    test_falls_back_to_railway_environment_when_app_env_unset()
    test_falls_back_to_production_when_both_unset()
    test_module_level_constant_matches_the_function_with_real_env()
    print("4 passed, 0 failed")
