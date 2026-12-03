"""Idle floors per card type: the power page's 0% (ADR-0010, amended 2026-12-02)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from ttv.config import IdleFloor, PowerPolicy

# DCGM modelName as the exporter reports it → (idle watts, estimated).
CARDS = {
    "NVIDIA H100 80GB HBM3": (80, False),
    "NVIDIA H100 PCIe": (50, True),
    "NVIDIA H100 NVL": (50, True),
    "NVIDIA H200": (115, False),
    "NVIDIA H200 NVL": (None, False),
    "NVIDIA B200": (185, False),
    "NVIDIA B300 SXM6 AC": (185, False),  # the user: "B300 min == B200"
    "NVIDIA A100-SXM4-80GB": (55, True),
    "NVIDIA A100 80GB PCIe": (35, True),
    "NVIDIA L40S": (35, True),
    "NVIDIA L4": (16, True),
    "Tesla T4": (10, True),
    "Tesla V100-SXM2-32GB": (40, True),
    "Tesla V100-PCIE-16GB": (30, True),
    "Tesla P100-PCIE-16GB": (30, True),
    "NVIDIA RTX PRO 6000 Blackwell Server Edition": (None, False),
    "(unknown)": (None, False),
}


@pytest.mark.parametrize("model", CARDS)
def test_each_card_finds_its_floor_first_match_wins(model: str) -> None:
    assert PowerPolicy().idle_floor(model) == CARDS[model]


def test_the_users_floors_are_not_estimates_and_every_floor_is_below_the_rating() -> None:
    power = PowerPolicy()
    for model, (watts, _) in CARDS.items():
        rated = power.rated_watts(model)
        if watts is not None and rated is not None:
            assert watts < rated, model
    assert {m for m, (_, est) in CARDS.items() if not est and CARDS[m][0]} == {
        "NVIDIA H100 80GB HBM3",
        "NVIDIA H200",
        "NVIDIA B200",
        "NVIDIA B300 SXM6 AC",
    }


def test_a_policy_entry_changes_only_the_cards_it_matches() -> None:
    entries = [
        {"pattern": "B300", "watts": 190},
        {"pattern": "L40S", "watts": 33},
        {"pattern": "A16", "watts": 20, "estimated": True},
        {"pattern": "T4", "watts": None},
    ]
    power = PowerPolicy.model_validate({"idle_floors": entries})
    assert power.idle_floor("NVIDIA B300 SXM6 AC") == (190, False)
    assert power.idle_floor("NVIDIA L40S") == (33, False)  # a reading replaces the estimate
    assert power.idle_floor("NVIDIA A16") == (20, True)  # a card with no built-in floor
    assert power.idle_floor("Tesla T4") == (None, False)  # null removes a built-in floor
    for model in set(CARDS) - {"NVIDIA B300 SXM6 AC", "NVIDIA L40S", "Tesla T4"}:
        assert power.idle_floor(model) == CARDS[model], model  # not listed: built-in


def test_a_broad_entry_also_catches_the_narrower_cards() -> None:
    power = PowerPolicy.model_validate({"idle_floors": [{"pattern": "H100", "watts": 90}]})
    assert power.idle_floor("NVIDIA H100 PCIe") == (90, False)
    assert power.idle_floor("NVIDIA H100 80GB HBM3") == (90, False)


@pytest.mark.parametrize(
    "bad",
    [{"pattern": "H100(", "watts": 80}, {"pattern": "H100", "watts": -1}, {"pattern": ""}],
    ids=["bad-regex", "negative", "no-watts"],
)
def test_bad_floors_are_refused(bad: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        IdleFloor.model_validate(bad)
