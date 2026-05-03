import os
import sys


BASE_PATH = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, BASE_PATH)

from yoga_l2_divergence import (  # noqa: E402
    MoneyFlowDivergenceDetector,
    _make_synthetic_ticks,
    confluence_risk_multiplier,
)


def _detect(scenario):
    det = MoneyFlowDivergenceDetector(window_seconds=120)
    det.feed_many(_make_synthetic_ticks(scenario))
    return det.detect()


def test_active_dump_triggers_hard_veto():
    rep = _detect("active_dump")
    assert rep.risk_label == "ACTIVE_DUMP"
    assert rep.is_veto
    assert rep.severity == 3
    assert confluence_risk_multiplier(rep) == 0.0


def test_wash_trade_is_not_marked_healthy():
    rep = _detect("wash_trade")
    assert rep.risk_label == "WASH_TRADE"
    assert rep.severity == 2
    assert confluence_risk_multiplier(rep) == 0.5


def test_passive_outflow_stays_soft_risk():
    rep = _detect("passive_outflow")
    assert rep.risk_label == "PASSIVE_OUTFLOW"
    assert not rep.is_veto
    assert rep.severity == 1
    assert confluence_risk_multiplier(rep) == 0.7


def test_healthy_flow_remains_healthy():
    rep = _detect("healthy")
    assert rep.risk_label == "HEALTHY"
    assert not rep.is_veto
    assert confluence_risk_multiplier(rep) == 1.0
