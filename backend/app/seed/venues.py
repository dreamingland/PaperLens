from __future__ import annotations

VENUES = [
    {"id": "sigmod-2026", "name": "SIGMOD", "year": 2026, "display_order": 0, "color": "#0f766e"},
    {"id": "osdi-2026", "name": "OSDI", "year": 2026, "display_order": 1, "color": "#4f46e5"},
    {"id": "nsdi-2026", "name": "NSDI", "year": 2026, "display_order": 2, "color": "#0284c7"},
    {"id": "sigcomm-2026", "name": "SIGCOMM", "year": 2026, "display_order": 3, "color": "#ea580c"},
    {"id": "eurosys-2026", "name": "EuroSys", "year": 2026, "display_order": 4, "color": "#7c3aed"},
    {"id": "icse-2026", "name": "ICSE", "year": 2026, "display_order": 5, "color": "#db2777"},
    {"id": "vldb-2026", "name": "VLDB", "year": 2026, "display_order": 6, "color": "#b45309"},
]

VENUE_BY_NAME = {venue["name"].lower(): venue for venue in VENUES}
