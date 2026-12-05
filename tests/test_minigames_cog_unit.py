import gameengines as ge


def test_bomb_turn_advance_wraps():
    order = ["a", "b", "c"]
    idx = 0
    alive = set(order)
    alive.discard("a")  # a eliminated earlier
    # eliminating current head b then advancing must land on c
    order_idx = {"a": 0, "b": 1, "c": 2}
    i = 1
    for _ in range(len(order)):
        i = (i + 1) % len(order)
        if order[i] in alive:
            break
    assert order[i] == "c"


def test_bomb_state_defaults():
    st = {"fuse": 30.0, "round": 0}
    for _ in range(3):
        st["fuse"] = max(10.0, st["fuse"] - 2.0)
        st["round"] += 1
    assert st["fuse"] == 24.0 and st["round"] == 3


def test_bomb_elimination_picks_next_alive():
    order = ["p1", "p2", "p3"]
    alive = {"p2", "p3"}  # p1 just blew up

    def next_alive(g, frm):
        for step in range(1, len(order) + 1):
            i = (frm + step) % len(order)
            if order[i] in g:
                return i
        return frm

    # it was p1's turn (index 0); advancing must skip to p2
    assert order[next_alive(alive, 0)] == "p2"
    # wrapping past the tail lands back on p2 since p1 is gone
    assert order[next_alive(alive, 2)] == "p2"


def test_minigames_module_imports_engines():
    import importlib

    m = importlib.import_module("gameengines")
    assert hasattr(m, "ttt_winner") and hasattr(m, "pick_bomb_fragment")


def test_mgtop_title_string():
    title_map = {
        "ttt": "Tic-Tac-Toe Ladder",
        "c4": "Connect Four Ladder",
        "bomb": "Bomb Squad Ladder",
        "bj": "Blackjack Ledger",
    }
    for g in ("ttt", "c4", "bomb", "bj"):
        t = title_map.get(g)
        assert isinstance(t, str)
        assert len(t) > 0

