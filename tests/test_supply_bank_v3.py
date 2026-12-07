"""Target refill bank v3: new name/def families after v1+v2 are exhausted. No network."""
from __future__ import annotations

import hashlib

import colony.target_supply as TS
from tests.test_target_supply import FakeNet, FakeTool, _hit, paths  # noqa: F401


def _bank(monkeypatch, *, v2=True, v3=True):
    monkeypatch.setenv("COLONY_SUPPLY_BANK_V2", "live" if v2 else "off")
    monkeypatch.setenv("COLONY_SUPPLY_BANK_V3", "live" if v3 else "off")
    return TS.query_bank(FakeTool())


def test_v3_is_appended_and_never_changes_old_keys(monkeypatch):
    old, new = _bank(monkeypatch, v2=True, v3=False), _bank(monkeypatch, v2=True, v3=True)
    assert [b["key"] for b in new[:len(old)]] == [b["key"] for b in old]
    extra = new[len(old):]
    assert extra and all(b.get("bank") == 3 for b in extra)
    assert len({b["key"] for b in new}) == len(new)
    assert {b["kind"] for b in extra} <= {"name", "def"}
    assert all(b["page"] < 10 and "-keyword:dead" in b["q"] for b in extra)
    assert not {b["topic"] for b in extra} & set(TS.V2_TOPICS)


def test_v3_keys_do_not_collide_with_earlier_banks(monkeypatch):
    earlier = {b["key"] for b in _bank(monkeypatch, v2=True, v3=False)}
    keys = {hashlib.sha256(f"{b['q']}|{b['page']}".encode()).hexdigest()[:16] for b in TS.query_bank_v3()}
    assert keys and not earlier & keys


def test_pending_after_v1_v2_exhausted_is_v3(monkeypatch):
    bank = _bank(monkeypatch, v2=True, v3=True)
    done = {b["key"]: {} for b in bank if b.get("bank") != 3}
    nxt = TS.pending_pages(bank, {"done_pages": done}, {})
    assert nxt and all(b.get("bank") == 3 for b in nxt)
    # def pages rank ahead of name (KIND_RANK)
    ranks = [TS.KIND_RANK[b["kind"]] for b in nxt]
    assert ranks == sorted(ranks)
    assert nxt[0]["kind"] == "def"


def test_refill_reads_v3_after_earlier_banks_exhausted(paths, monkeypatch):  # noqa: F811
    monkeypatch.setenv("COLONY_SUPPLY_BANK_V2", "live")
    monkeypatch.setenv("COLONY_SUPPLY_BANK_V3", "live")
    tool = FakeTool()
    bank = TS.query_bank(tool)
    st = TS.load_state()
    st["done_pages"] = {b["key"]: {"n_hits": 0} for b in bank if b.get("bank") != 3}
    p = TS.pending_pages(bank, st, {})[0]
    assert p.get("bank") == 3
    tool.pages[(p["q"], p["page"])] = [_hit(9, text="Conjecture: a(n) = A000045(n+1) - 1.")]
    rep = TS.refill("c", net=FakeNet(), tool=tool, menu=[], st=st, library_rows=[], pages=1)
    assert [e["id"] for e in rep["new"]] == ["oc_A000009_0"]
    assert rep["pages_read"] == 1 and rep["requests"] >= 1
    rows = TS.load_log()
    assert rows[-1]["event"] == "target_added" and rows[-1]["authorized"] is False


def test_exhausted_v1_v2_without_v3_reads_nothing(paths, monkeypatch):  # noqa: F811
    """The 2026-12-07 stall: pending pages empty, pages_read 0, requests 0."""
    monkeypatch.setenv("COLONY_SUPPLY_BANK_V2", "live")
    monkeypatch.setenv("COLONY_SUPPLY_BANK_V3", "off")
    tool = FakeTool()
    bank = TS.query_bank(tool)
    st = TS.load_state()
    st["done_pages"] = {b["key"]: {"n_hits": 0} for b in bank}
    rep = TS.refill("c", net=FakeNet(), tool=tool, menu=[], st=st, library_rows=[], pages=8)
    assert rep["pages_read"] == 0 and rep["requests"] == 0 and rep["new"] == []


def test_switch_off_hides_only_v3(monkeypatch):
    with_v3 = _bank(monkeypatch, v2=True, v3=True)
    no_v3 = _bank(monkeypatch, v2=True, v3=False)
    assert all(b.get("bank") != 3 for b in no_v3)
    assert [b["key"] for b in with_v3[:len(no_v3)]] == [b["key"] for b in no_v3]


def test_bank_is_the_same_on_both_arms(monkeypatch):
    """Supply is environment: the bank does not depend on the twin arm."""
    monkeypatch.setenv("COLONY_SUPPLY_BANK_V2", "live")
    monkeypatch.setenv("COLONY_SUPPLY_BANK_V3", "live")
    monkeypatch.setenv("COLONY_ARM", "control")
    a = [b["key"] for b in TS.query_bank(FakeTool())]
    monkeypatch.setenv("COLONY_ARM", "treatment")
    assert a == [b["key"] for b in TS.query_bank(FakeTool())]


def test_definition_entries_are_reported_first(paths, monkeypatch):  # noqa: F811
    monkeypatch.setenv("COLONY_SUPPLY_BANK_V3", "live")
    tool = FakeTool()
    st = TS.load_state()
    # Two hits on one v3 page; FakeTool/make_entry may or may not set definition.
    # The sort is stable on (definition first, id).
    bank = TS.query_bank(tool)
    st["done_pages"] = {b["key"]: {"n_hits": 0} for b in bank if b.get("bank") != 3}
    p = TS.pending_pages(bank, st, {})[0]
    tool.pages[(p["q"], p["page"])] = [
        _hit(9, text="Conjecture: a(n) = A000045(n+1) - 1."),
        _hit(11, text="Conjecture: a(n) = A000045(n+2)."),
    ]
    rep = TS.refill("c", net=FakeNet(), tool=tool, menu=[], st=st, library_rows=[], pages=1)
    ids = [e["id"] for e in rep["new"]]
    assert ids  # at least one vetted
    defs = [bool(e.get("definition")) for e in rep["new"]]
    assert defs == sorted(defs, key=lambda d: 0 if d else 1)
