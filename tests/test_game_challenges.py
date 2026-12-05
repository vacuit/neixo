import pytest
from cogs.minigames import C4View, TTTView, C4_GLYPH, TTT_GLYPH

class DummyCog:
    pass

class DummyUser:
    def __init__(self, uid: int, name: str):
        self.id = uid
        self.display_name = name
        self.mention = f"<@{uid}>"

def test_c4_view_render():
    p1 = DummyUser(1, "Alice")
    p2 = DummyUser(2, "Bob")
    view = C4View(DummyCog(), p1.id, {"X": p1, "O": p2}, bot_duel=False)
    rendered = view._render()
    assert "1️⃣ 2️⃣ 3️⃣ 4️⃣ 5️⃣ 6️⃣ 7️⃣" in rendered
    assert "⚫" in rendered
    view.board[5][0] = "X"
    rendered_drop = view._render()
    assert "🔴" in rendered_drop

def test_ttt_view_render():
    p1 = DummyUser(1, "Alice")
    p2 = DummyUser(2, "Bob")
    view = TTTView(DummyCog(), p1.id, {"X": p1, "O": p2}, bot_duel=False)
    content = view._content()
    assert "Alice" in content
    assert "Bob" in content
    assert "❌" in content
    view.cells[0] = "X"
    view.rebuild_labels()
    b0 = view.mark_button(0)
    assert b0.label == "❌"
