from app.services.rnp_finance_status import covered_days, has_pending_quota


def run(status, start, end, reason=""):
    return {
        "status": status,
        "meta": {"requested_from": start, "requested_to": end, "reason": reason},
    }


def test_success_supersedes_old_quota():
    assert not has_pending_quota(
        {"2026-12-24"},
        [
            run("success", "2026-12-21", "2026-12-24"),
            run("rate_limited", "2026-12-24", "2026-12-24", "quota_wait"),
        ],
    )


def test_recent_success_does_not_close_history():
    assert has_pending_quota(
        {"2026-10-01"},
        [
            run("success", "2026-12-21", "2026-12-24"),
            run("rate_limited", "2026-10-01", "2026-10-10", "quota_wait"),
        ],
    )


def test_partial_routing_is_not_quota():
    assert not has_pending_quota(
        {"2026-12-24"},
        [run("partial", "2026-12-24", "2026-12-24", "partial_routing_unmatched_or_conflicted")],
    )


def test_partial_completed_range_and_remaining():
    r = run("partial", "2026-11-24", "2026-12-24", "quota_wait")
    r["meta"].update(
        completed_from="2026-11-24",
        completed_to="2026-12-23",
        remaining_from="2026-12-24",
        remaining_to="2026-12-24",
    )
    assert not has_pending_quota({"2026-12-23"}, [r])
    assert has_pending_quota({"2026-12-24"}, [r])


def test_unknown_range_does_not_claim_quota():
    assert not has_pending_quota({"2026-12-24"}, [{"status": "rate_limited"}])


def test_success_confirms_empty_report_dates():
    assert covered_days(
        {"2026-12-19", "2026-12-23"},
        [
            run("success", "2026-12-21", "2026-12-24"),
            run("success", "2026-12-09", "2026-12-24"),
        ],
    ) == {"2026-12-19", "2026-12-23"}
