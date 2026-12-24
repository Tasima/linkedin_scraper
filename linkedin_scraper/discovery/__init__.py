"""A local discovery source for OpenOutFind, in BetterContact Lead Finder's shape.

OpenOutFind discovers people through one call, a Lead Finder search: four filters
(job title words, a company tag phrase, a place, a seniority) and an employee band,
answered with up to 200 rows, a total count, and fixed meanings for an empty page or a
refusal. This package answers that call from a local Postgres index of people and
their employers, filled from LinkedIn company pages by this scraper:

    linkedin-scraper discovery index ...     # fill the index (People tabs)
    linkedin-scraper discovery profiles ...  # replace guessed titles and places
    linkedin-scraper discovery serve         # answer OpenOutFind on 127.0.0.1

The contract is the fork's ``docs/discovery-data-shape.md``; ``docs/discovery-adapter.md``
here says how each field is filled. Matching uses a copy of OpenOutFind's analyzers,
which need ``icu4py`` (Python 3.11+): install ``linkedin_scraper[discovery]``.

Modules that need ``icu4py`` (``analyzers``, ``query``, ``seniority``, ``index``,
``ingest``, ``server``) are imported on use, so ``rows`` and ``vocab`` stay
importable without it.
"""

import sys

INSTALL_HINT = (
    "The discovery adapter needs Python 3.11+ and the discovery extra: "
    "pip install 'linkedin_scraper[discovery]'"
)


def require_discovery() -> None:
    """Raise ImportError with the install hint unless icu4py and psycopg import."""
    if sys.version_info < (3, 11):
        raise ImportError(INSTALL_HINT)
    try:
        import icu4py  # noqa: F401
        import psycopg  # noqa: F401
    except ImportError as exc:
        raise ImportError(INSTALL_HINT) from exc


__all__ = ["INSTALL_HINT", "require_discovery"]
