import sys

from atlas.cli import main


def test_agents_demo_uses_fresh_synthetic_data_and_compliance_execution_audit(monkeypatch,capsys):
    args=["atlas", "--agents-demo", "--as-of", "2026-12-05T16:00:00+05:30"]
    monkeypatch.setattr(sys,"argv",args)
    main()
    first=capsys.readouterr().out
    monkeypatch.setattr(sys,"argv",args)
    main()
    second=capsys.readouterr().out
    expected=("synthetic data=True", "proposed orders=13", "status=FILLED",
              "Agent proposal audit: VALID", "synthetic provenance preserved")
    assert all(item in first for item in expected)
    assert all(item in second for item in expected)
    assert first==second


def test_as_of_requires_explicit_timezone(monkeypatch):
    monkeypatch.setattr(sys,"argv",["atlas","--agents-demo","--as-of","2026-12-05T16:00:00"])
    try:
        main()
    except SystemExit as exc:
        assert exc.code==2
    else:
        raise AssertionError("timezone-naive CLI --as-of was accepted")
