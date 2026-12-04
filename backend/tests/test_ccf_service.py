from __future__ import annotations

import sqlite3
from collections import Counter

import pytest

from app.services import ccf


def test_catalog_shape():
    catalog = ccf.load_catalog()
    assert catalog.available is True
    assert len(catalog.entries) == 681
    kinds = Counter(entry.kind for entry in catalog.entries)
    assert kinds == {"journal": 295, "conference": 386}
    assert len({entry.field for entry in catalog.entries}) == 10
    assert len(catalog.fields) == 11
    assert ccf.field_meta("network").label == "网络"
    assert ccf.field_meta("network").order == 2
    assert ccf.field_meta(None).slug == "other"


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("SIGMOD", ("database", "A")),
        ("VLDB", ("database", "A")),
        ("OSDI", ("software", "A")),
        ("ICSE", ("software", "A")),
        ("EuroSys", ("architecture", "A")),
        ("NSDI", ("network", "A")),
        ("SIGCOMM", ("network", "A")),
        ("INFOCOM", ("network", "A")),
        ("Transactions on Mobile Computing", ("network", "A")),
        ("Transactions on Services Computing", ("software", "A")),
        ("International Conference on Learning Representations", ("ai", "A")),
        ("Conference on Empirical Methods in Natural Language Processing", ("ai", "B")),
        ("arXiv", ("other", None)),
        ("GetMobile: Mobile Computing and Communications", ("other", None)),
        (
            "Transactions on Cognitive Communications and Networking",
            ("other", None),
        ),
    ],
)
def test_classify_current_library_venues(name, expected):
    assert ccf.classify_venue(name) == expected


@pytest.mark.parametrize(
    "name",
    [
        "Advances in Neural Information Processing Systems 35",
        "Advances in Neural Information Processing Systems 36",
        "Advances in Neural Information Processing Systems 37",
    ],
)
def test_neurips_advances_names(name):
    assert ccf.classify_venue(name) == ("ai", "A")


def test_acronym_and_name_aliases():
    assert ccf.classify_venue("NeurIPS") == ("ai", "A")
    assert ccf.classify_venue("NIPS") == ("ai", "A")
    assert ccf.classify_venue("PVLDB") == ("database", "A")
    assert ccf.classify_venue("Proceedings of the VLDB Endowment") == ("database", "A")
    assert ccf.classify_venue("WWW") == ("interdisciplinary", "A")
    assert ccf.classify_venue("World Wide Web") == ("interdisciplinary", "B")


def test_acl_truncated_title():
    name = (
        "61st Annual Meeting of the Association for Computational Linguistics "
        "(Volume 1: "
    )
    assert ccf.classify_venue(name) == ("ai", "A")


@pytest.mark.parametrize(
    "name",
    [
        "Machine Learning for Systems",
        "Neural Networks and Learning Systems",
        "Journal of Machine Learning Research Letters",
        "Transactions on Networking and Security",
        "Computer Networks and Applications",
        "TCC",
        "FSE",
        "CSCW",
        "ASE",
    ],
)
def test_ambiguous_or_unknown_names_fall_back_to_other(name):
    assert ccf.classify_venue(name) == ("other", None)


def test_refresh_venue_classification_is_idempotent():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE venues(id TEXT PRIMARY KEY, name TEXT, field TEXT, ccf_rank TEXT)"
    )
    conn.executemany(
        "INSERT INTO venues(id, name, field, ccf_rank) VALUES (?, ?, 'other', NULL)",
        [
            ("v1", "SIGMOD"),
            ("v2", "GetMobile: Mobile Computing and Communications"),
            ("v3", "INFOCOM"),
        ],
    )
    assert ccf.refresh_venue_classification(conn) == 2
    rows = {
        row["id"]: (row["field"], row["ccf_rank"])
        for row in conn.execute("SELECT id, field, ccf_rank FROM venues")
    }
    assert rows == {
        "v1": ("database", "A"),
        "v2": ("other", None),
        "v3": ("network", "A"),
    }
    assert ccf.refresh_venue_classification(conn) == 0
    conn.close()
