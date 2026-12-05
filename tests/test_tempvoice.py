from cogs.tempvoice import apply_template, next_owner


class _M:
    def __init__(self, uid, bot=False):
        self.id = uid
        self.bot = bot


def test_next_owner_prefers_first_nonbot():
    members = [_M(3), _M(9, bot=True), _M(5)]
    assert next_owner(members, leaving=7) == 3
    assert next_owner([], leaving=1) is None


def test_next_owner_skips_bots_only_choice():
    members = [_M(4, bot=True)]
    assert next_owner(members, leaving=1) is None


def test_apply_template():
    assert apply_template("{owner}'s room", owner="mia", count=3) == "mia's room"
    assert apply_template("{owner} \u00b7 slot {count}", owner="", count=2) == " \u00b7 slot 2"
    long_name = "y" * 40
    out = apply_template("{owner}'s room", owner=long_name, count=1)
    assert len(out) <= 100  # discord channel name cap safety
