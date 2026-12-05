import gameengines as ge


def _mk(d, *cells):
    b = [[None] * 7 for _ in range(6)]
    for r, c in cells:
        b[r][c] = d
    return b


def test_ttt_lines():
    assert ge.ttt_winner(["X", "X", "X"] + [None] * 6) == "X"
    diag = ["O", None, None, None, "O", None, None, None, "O"]
    assert ge.ttt_winner(diag) == "O"
    anti = [None, None, "X", None, "X", None, "X", None, None]
    assert ge.ttt_winner(anti) == "X"
    assert ge.ttt_winner([None] * 9) is None
    mixed = ["X", "O", "X", "O", "O", "X", "X", "X", "O"]
    assert ge.ttt_winner(mixed) is None


def test_ttt_bot_wins_blocks_center():
    b = ["O", "O", None, "X", "X", None, None, None, None]
    assert ge.ttt_bot_move(b) == 2
    b2 = ["X", "X", None, "O", None, None, None, None, None]
    assert ge.ttt_bot_move(b2) == 2
    empty = [None] * 9
    assert ge.ttt_bot_move(empty) == 4


def test_c4_drop_and_winner():
    b = [[None] * 7 for _ in range(6)]
    assert ge.c4_drop(b, 0, "P") is True
    assert ge.c4_drop(b, 0, "E") is True   # stacks above P
    assert b[5][0] == "P" and b[4][0] == "E"
    assert ge.c4_drop([[None] * 7 for _ in range(6)], 7, "E") is False  # out-of-range col
    vertical = _mk("X", (5, 0), (4, 0), (3, 0))
    vertical[2][0] = "X"
    assert ge.c4_winner(vertical) == "X"
    horiz = _mk("X", (5, 0), (5, 1), (5, 2))
    horiz[5][3] = "X"
    assert ge.c4_winner(horiz) == "X"
    assert ge.c4_full(ge._blank_board()) is False


def test_c4_diagonal_and_draw():
    d = ge._blank_board()
    coords = [(4, 0), (5, 1), (3, 1), (4, 2), (2, 2), (5, 3), (3, 3)]
    for r, c in coords:
        d[r][c] = "A"
    coords2 = [(5, 0), (4, 1), (3, 2), (2, 3)]  # anti-diagonal for B
    for r, c in coords2:
        d[r][c] = "B"
    assert ge.c4_winner(d) == "B"
    full = ge._blank_board()
    for r in range(6):
        for c in range(7):
            full[r][c] = "A" if (r + c) % 2 == 0 else "B"
    assert ge.c4_full(full) is True
    assert ge.c4_full(ge._blank_board()) is False


def test_blackjack_values():
    ace_spades = ("A", "\u2660")
    ten = ("K", "\u2665")
    assert ge.bj_hand_value([ace_spades, ten]) == 21          # soft ace reduced
    assert ge.bj_hand_value([ace_spades, ace_spades]) == 12   # A+A = 12
    assert ge.bj_hand_value([("J", "\u2666"), ("9", "\u2663"), ("A", "\u2660")]) == 20
    assert ge.bj_hand_value([ace_spades]) == 11
    assert ge.bj_hand_value([("A", "\u2660"), ("A", "\u2665"), ("A", "\u2666")]) == 13
    deck = ge.bj_build_deck()
    assert len(deck) == 52 and len(set(deck)) == 52
    assert ge.DEALER_STAND == 17


def test_bomb_buckets_and_fragment():
    words = {"gathered", "smithereens", "hatched", "watched", "batched",
             "dispatched", "etched", "fetched", "latched", "matched",
             "pitcher", "catcher", "butcher", "crunchier", "sunflowers"}
    buckets = ge.build_bomb_buckets(words)
    frag = ge.pick_bomb_fragment(buckets, used_words=set(), bombs_played=0)
    assert isinstance(frag, str) and 1 <= len(frag) <= 3
    # a used-up corpus still returns something safe
    frag2 = ge.pick_bomb_fragment({"two": {}, "three": {}}, set(), 5)
    assert isinstance(frag2, str)


def test_bomb_word_valid():
    ws = {"sparkle", "sparkled", "sparring"}
    ok, word = ge.bomb_word_valid("park", "sPARkled!!", ws, set())
    assert ok is True and word == "sparkled"          # fragment appears mid-word
    assert ge.bomb_word_valid("ark", "bat", ws, set())[0] is False     # no fragment
    assert ge.bomb_word_valid("ark", "larkin", ws, set())[0] is False  # not in dict
    assert ge.bomb_word_valid("ark", "ark", ws, set())[0] is False     # too short (min 3 -> ark IS 3)
    ok2, _ = ge.bomb_word_valid("ar", "narc", {"narc"}, set())
    assert ok2 is True
    assert ge.bomb_word_valid("park", "sparkled", ws, {"sparkled"})[0] is False  # already used


def test_record_score_streaks():
    data = {}
    data = ge.record_score(data, "ttt", 1, 2)
    data = ge.record_score(data, "ttt", 1, 2)
    g = data["games"]["ttt"]
    assert g["users"]["1"]["wins"] == 2 and g["users"]["2"]["losses"] == 2
    assert g["streaks"]["1"]["cur"] == 2 and g["streaks"]["1"]["best"] == 2
    data = ge.record_score(data, "ttt", 3, 1)
    assert data["games"]["ttt"]["streaks"]["1"]["cur"] == 0
    assert data["games"]["ttt"]["streaks"]["1"]["best"] == 2

    d2 = {}
    d2 = ge.record_draw(d2, "c4", 10, 20)
    u = d2["games"]["c4"]["users"]
    assert u["10"]["draws"] == 1 and u["20"]["draws"] == 1


def test_c4_bot_move_ai():
    # 1. Bot takes vertical win
    b = ge._blank_board()
    b[5][2] = "O"
    b[4][2] = "O"
    b[3][2] = "O"
    assert ge.c4_bot_move(b, bot_disc="O", player_disc="X") == 2

    # 2. Bot blocks player's horizontal win
    b2 = ge._blank_board()
    b2[5][0] = "X"
    b2[5][1] = "X"
    b2[5][2] = "X"
    assert ge.c4_bot_move(b2, bot_disc="O", player_disc="X") == 3

    # 3. Empty board prefers center (col 3)
    b3 = ge._blank_board()
    assert ge.c4_bot_move(b3, bot_disc="O", player_disc="X") == 3

