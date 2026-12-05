"""Pure game engines for the minigames cog. Stdlib only — no discord imports."""

import random

C4_ROWS, C4_COLS = 6, 7
DEALER_STAND = 17
BJ_RANKS = ["A", "2", "3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K"]
BJ_SUITS = ("\u2660", "\u2665", "\u2666", "\u2663")
_BJ_VALS = {
    "A": 11, "K": 10, "Q": 10, "J": 10,
    **{str(n): n for n in range(2, 11)},
}
_TTT_LINES = (
    (0, 1, 2), (3, 4, 5), (6, 7, 8),      # rows
    (0, 3, 6), (1, 4, 7), (2, 5, 8),      # cols
    (0, 4, 8), (2, 4, 6),                 # diagonals
)


# ── tic-tac-toe (optimal minimax engine) ──────────────────────────

def ttt_winner(cells) -> str | None:
    for a, b, c in _TTT_LINES:
        v = cells[a]
        if v and v == cells[b] == cells[c]:
            return v
    return None


def _open_moves(cells):
    return [i for i, v in enumerate(cells) if v is None]


def ttt_bot_move(cells, bot_mark: str = "O", player_mark: str = "X") -> int:
    """Optimal Tic-Tac-Toe move using minimax with depth heuristics."""
    open_ = _open_moves(cells)
    if not open_:
        raise ValueError("board full")

    if len(open_) == 9:
        return 4
    if len(open_) == 8:
        return 4 if 4 in open_ else random.choice([0, 2, 6, 8])

    def minimax(board: list, depth: int, is_maximizing: bool, alpha: int, beta: int) -> int:
        winner = ttt_winner(board)
        if winner == bot_mark:
            return 10 - depth
        if winner == player_mark:
            return depth - 10
        open_slots = _open_moves(board)
        if not open_slots:
            return 0
        if depth >= 9:
            return 0

        if is_maximizing:
            max_eval = -100
            for move in open_slots:
                board[move] = bot_mark
                eval_ = minimax(board, depth + 1, False, alpha, beta)
                board[move] = None
                max_eval = max(max_eval, eval_)
                alpha = max(alpha, eval_)
                if beta <= alpha:
                    break
            return max_eval
        else:
            min_eval = 100
            for move in open_slots:
                board[move] = player_mark
                eval_ = minimax(board, depth + 1, True, alpha, beta)
                board[move] = None
                min_eval = min(min_eval, eval_)
                beta = min(beta, eval_)
                if beta <= alpha:
                    break
            return min_eval

    best_val = -1000
    best_move = open_[0]
    for move in open_:
        trial = cells[:]
        trial[move] = bot_mark
        val = minimax(trial, 0, False, -1000, 1000)
        if val > best_val:
            best_val = val
            best_move = move

    return best_move


# ── connect four (4-ply minimax with alpha-beta) ──────────────────

def _blank_board():
    return [[None] * C4_COLS for _ in range(C4_ROWS)]


def c4_drop(board, col: int, disc: str) -> bool:
    if not 0 <= col < C4_COLS:
        return False
    for r in range(C4_ROWS - 1, -1, -1):
        if board[r][col] is None:
            board[r][col] = disc
            return True
    return False


def c4_winner(board) -> str | None:
    dirs = ((0, 1), (1, 0), (1, 1), (-1, 1))
    for r in range(C4_ROWS):
        for c in range(C4_COLS):
            v = board[r][c]
            if v is None:
                continue
            for dr, dc in dirs:
                rr, cc = r, c
                for _ in range(3):
                    rr += dr
                    cc += dc
                    if not (0 <= rr < C4_ROWS and 0 <= cc < C4_COLS) or board[rr][cc] != v:
                        break
                else:
                    return v
    return None


def c4_full(board) -> bool:
    return all(v is not None for row in board for v in row)


def _c4_eval_window(window: list, bot_disc: str, player_disc: str) -> int:
    score = 0
    bot_count = window.count(bot_disc)
    player_count = window.count(player_disc)
    empty_count = window.count(None)

    if bot_count == 4:
        score += 100000
    elif bot_count == 3 and empty_count == 1:
        score += 50
    elif bot_count == 2 and empty_count == 2:
        score += 10

    if player_count == 3 and empty_count == 1:
        score -= 80
    elif player_count == 2 and empty_count == 2:
        score -= 15

    return score


def c4_score_position(board, bot_disc: str, player_disc: str) -> int:
    score = 0

    # Center column priority (center 3 has max connective combinations)
    center_col = [board[r][3] for r in range(C4_ROWS)]
    score += center_col.count(bot_disc) * 6
    score -= center_col.count(player_disc) * 6

    # Horizontal
    for r in range(C4_ROWS):
        row = board[r]
        for c in range(C4_COLS - 3):
            window = row[c:c+4]
            score += _c4_eval_window(window, bot_disc, player_disc)

    # Vertical
    for c in range(C4_COLS):
        col = [board[r][c] for r in range(C4_ROWS)]
        for r in range(C4_ROWS - 3):
            window = col[r:r+4]
            score += _c4_eval_window(window, bot_disc, player_disc)

    # Positive sloped diagonal
    for r in range(C4_ROWS - 3):
        for c in range(C4_COLS - 3):
            window = [board[r+i][c+i] for i in range(4)]
            score += _c4_eval_window(window, bot_disc, player_disc)

    # Negative sloped diagonal
    for r in range(3, C4_ROWS):
        for c in range(C4_COLS - 3):
            window = [board[r-i][c+i] for i in range(4)]
            score += _c4_eval_window(window, bot_disc, player_disc)

    return score


def c4_valid_locations(board) -> list[int]:
    center_order = [3, 2, 4, 1, 5, 0, 6]
    return [col for col in center_order if board[0][col] is None]


def c4_bot_move(board, bot_disc: str = "O", player_disc: str = "X", depth: int = 4) -> int:
    """Smart Connect 4 bot move using tactical lookahead and position scoring."""
    valid_cols = c4_valid_locations(board)
    if not valid_cols:
        return random.randrange(C4_COLS)

    # 1. Immediate Win
    for col in valid_cols:
        b_copy = [row[:] for row in board]
        if c4_drop(b_copy, col, bot_disc) and c4_winner(b_copy) == bot_disc:
            return col

    # 2. Immediate Block
    for col in valid_cols:
        b_copy = [row[:] for row in board]
        if c4_drop(b_copy, col, player_disc) and c4_winner(b_copy) == player_disc:
            return col

    # 3. Minimax with alpha-beta pruning
    def minimax(b: list, d: int, alpha: int, beta: int, maximizing: bool) -> tuple[int | None, int]:
        valid = c4_valid_locations(b)
        winner = c4_winner(b)
        if winner == bot_disc:
            return (None, 1000000)
        if winner == player_disc:
            return (None, -1000000)
        if not valid or d == 0:
            return (None, c4_score_position(b, bot_disc, player_disc))

        if maximizing:
            value = -100000000
            best_c = valid[0]
            for col in valid:
                b_trial = [row[:] for row in b]
                c4_drop(b_trial, col, bot_disc)
                _, new_score = minimax(b_trial, d - 1, alpha, beta, False)
                if new_score > value:
                    value = new_score
                    best_c = col
                alpha = max(alpha, value)
                if alpha >= beta:
                    break
            return best_c, value
        else:
            value = 100000000
            best_c = valid[0]
            for col in valid:
                b_trial = [row[:] for row in b]
                c4_drop(b_trial, col, player_disc)
                _, new_score = minimax(b_trial, d - 1, alpha, beta, True)
                if new_score < value:
                    value = new_score
                    best_c = col
                beta = min(beta, value)
                if alpha >= beta:
                    break
            return best_c, value

    col, _ = minimax(board, depth, -100000000, 100000000, True)
    return col if col is not None else valid_cols[0]


# ── blackjack ────────────────────────────────────────────────────

def bj_build_deck() -> list[tuple[str, str]]:
    deck = [(r, s) for s in BJ_SUITS for r in BJ_RANKS]
    random.SystemRandom().shuffle(deck)
    return deck


def bj_hand_value(hand) -> int:
    total = sum(_BJ_VALS[r] for r, _ in hand)
    aces = sum(1 for r, _ in hand if r == "A")
    while total > 21 and aces:
        total -= 10
        aces -= 1
    return total


# ── word bomb (true substring frequency indexing) ────────────────

BOMB_MIN_WORD = 3


def build_bomb_buckets(word_set: set) -> dict:
    """Substrings index across the entire word corpus at any position."""
    two: dict[str, list[str]] = {}
    three: dict[str, list[str]] = {}

    for w in word_set:
        lw = w.lower()
        if len(lw) < BOMB_MIN_WORD or not lw.isalpha():
            continue
        seen_two = set()
        for i in range(len(lw) - 1):
            sub = lw[i:i+2]
            if sub not in seen_two:
                seen_two.add(sub)
                bucket = two.setdefault(sub, [])
                if len(bucket) < 60:
                    bucket.append(w)

        seen_three = set()
        for i in range(len(lw) - 2):
            sub = lw[i:i+3]
            if sub not in seen_three:
                seen_three.add(sub)
                bucket = three.setdefault(sub, [])
                if len(bucket) < 60:
                    bucket.append(w)

    return {"two": two, "three": three}


def _usable(word_list, used_words) -> int:
    return sum(1 for w in word_list if len(w) >= BOMB_MIN_WORD and w.lower() not in used_words)


def pick_bomb_fragment(buckets, used_words, bombs_played: int, rng=None) -> str:
    """Intelligently picks balanced, playable fragments with guaranteed words."""
    rng = rng or random
    frags: list[tuple[str, int]] = []

    for frag, lst in buckets.get("three", {}).items():
        if len(lst) >= 12 and _usable(lst, used_words) >= 3:
            frags.append((frag, 3))

    for frag, lst in buckets.get("two", {}).items():
        if len(lst) >= 20 and _usable(lst, used_words) >= 5:
            frags.append((frag, 2))

    if not frags:
        pairs = [k for k, lst in buckets.get("two", {}).items() if _usable(lst, used_words) >= 1]
        if pairs:
            return rng.choice(pairs)
        return rng.choice(["th", "er", "on", "an", "re", "in", "st", "ed"])

    hot = max(bombs_played, 0)
    weights = [min(1 + hot // 2, 8) if ln == 3 else 3 for _, ln in frags]
    frag, _ = rng.choices(frags, weights=weights)[0]
    return frag


def bomb_word_valid(fragment: str, word: str, word_set: set, used_words: set) -> tuple[bool, str]:
    clean = "".join(ch for ch in word.lower() if ch.isalpha())
    if not clean:
        return False, "empty"
    if len(clean) < BOMB_MIN_WORD:
        return False, "too short"
    if fragment not in clean:
        return False, f"no {fragment.upper()} in it"
    if clean not in word_set:
        return False, "not in dictionary"
    if clean in used_words:
        return False, "already used this match"
    return True, clean


# ── shared score bookkeeping (per-game streaks + records) ────────

def record_score(data: dict, game: str, winner_id, loser_id=None) -> dict:
    data.setdefault("games", {}).setdefault(game, {"users": {}, "streaks": {}})
    g = data["games"][game]

    def bump(uid, field):
        u = g["users"].setdefault(str(uid), {"wins": 0, "losses": 0, "draws": 0})
        u[field] = u.get(field, 0) + 1

    st = g["streaks"].setdefault(str(winner_id), {"cur": 0, "best": 0})
    st["cur"] += 1
    st["best"] = max(st["best"], st["cur"])
    bump(winner_id, "wins")
    if loser_id is None:
        return data
    ls = g["streaks"].setdefault(str(loser_id), {"cur": 0, "best": 0})
    ls["cur"] = 0
    bump(loser_id, "losses")
    return data


def record_draw(data: dict, game: str, *uids) -> dict:
    data.setdefault("games", {}).setdefault(game, {"users": {}, "streaks": {}})
    g = data["games"][game]
    for uid in uids:
        u = g["users"].setdefault(str(uid), {"wins": 0, "losses": 0, "draws": 0})
        u["draws"] = u.get("draws", 0) + 1
        st = g["streaks"].setdefault(str(uid), {"cur": 0, "best": 0})
        st["cur"] = 0
    return data
