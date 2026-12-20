"""Release policy checks and pilot scoring."""

from aetheragents.release_eval import (
    ARMS,
    ReviewCase,
    ReviewObservation,
    blind_pack,
    builtin_cases,
    compare_fixture,
    fixture_report,
    main,
    pilot_summary,
    policy_report,
    score_pilot,
)

__all__ = [
    "ARMS",
    "ReviewCase",
    "ReviewObservation",
    "blind_pack",
    "builtin_cases",
    "compare_fixture",
    "fixture_report",
    "main",
    "pilot_summary",
    "policy_report",
    "score_pilot",
]

if __name__ == "__main__":
    raise SystemExit(main())
