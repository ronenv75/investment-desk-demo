"""A saved report that is not compared with says why."""

import findings_ui as fu
import folder_import
import imports
from tools.fruit_demo import start


def test_the_reason_is_named(tmp_path, monkeypatch):
    monkeypatch.setenv("DESK_ENV", "UAT")
    path = start.empty(tmp_path / "Home", demo=False)
    files = sorted(folder_import.DEMO_FOLDER.glob("*.xlsx"))
    for file in files[-6:]:
        folder_import.load(path, [file])
    newest = fu.screens.default_report(imports.catalog(path))
    ctx = fu.load(path, newest, "all", None)
    fund = ctx["funds"][0]
    five = fu.fx.back(ctx["dates"][fund], fu.fx.SESSIONS)
    assert (fund, five) in ctx["hist"]["snaps"]  # five days back is compared
    assert fu.why_missing(ctx, [fund], "2025-01-05") == "חסר הדוח של 2025-01-05"
    [(old, _, _)] = [
        r for r in imports.catalog(path, valuation_labels=True) if r[1] == five
    ]
    assert "הקרן לא נמצאת בו" in fu.why_missing(ctx, ["no-such-fund"], five)

    real = imports.replay

    def broken(p, i, *args):
        if i == old:
            raise ValueError("result_mismatch")
        return real(p, i, *args)

    monkeypatch.setattr(imports, "replay", broken)
    ctx["hist"] = fu.fx.history(path, newest, ctx["day"])
    assert ctx["hist"]["unread"] == {old: "result_mismatch"}
    text = fu.why_missing(ctx, [fund], five)
    assert f"(קובץ {old}) אבל לא נקרא · קוד result_mismatch" in text
    lines = fu.not_checked(ctx)
    assert any("שינוי אחזקה לחמישה ימים" in x and "לא נקרא" in x for x in lines)
