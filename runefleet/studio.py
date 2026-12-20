"""Run Studio with python -m runefleet.studio."""

from aetheragents.studio import StudioRunRequest, create_studio_app, main

__all__ = ["StudioRunRequest", "create_studio_app", "main"]

if __name__ == "__main__":
    raise SystemExit(main())
