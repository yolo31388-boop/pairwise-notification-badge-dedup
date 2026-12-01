import pytest
import mobile.badgededup as mod

CASES = [
    ("nbd_badge_sync", (1,)),
    ("nbd_notify_aggregate", (1,)),
    ("nbd_tz_recompute", (1,)),
    ("nbd_foreground_suppress", (1,)),
    ("nbd_permission_degrade", (1,)),
    ("nbd_intent_dedup", (1,)),
    ("load_badgededup", (1,)),
    ("build_badgededup", (1,)),
    ("render_badgededup", (1,)),
    ("validate_badgededup", (1,)),
    ("metrics_badgededup", (1,)),
    ("audit_badgededup", (1,)),
    ("fallback_badgededup", (1,)),
    ("determinism_badgededup", (1,)),
    ("replay_badgededup", (1,)),
]

@pytest.mark.parametrize("fn_name,args", CASES)
def test_contract(fn_name, args):
    fn = getattr(mod, fn_name)
    assert fn(*args) is not None
