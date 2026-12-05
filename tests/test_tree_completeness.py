"""
Regression tests for the .tree command completeness bugs:
- aunts/uncles/cousins never collected (Bug 3)
- married-in focus dropped from sibling clusters (Bug 2)
- large trees clipped off-canvas by the 2500px caps (Bug 1)
- duplicate person rendering across interlinked clusters (Bug 5)
- duplicate marriage rows silently hiding spouses (Bug 6)
- .tree crashing in DMs (Bug 8)
"""
import io

import aiosqlite
import pytest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from cogs.social import Social, TreeNode, _render_tree_card
from tests.test_mega_tree_simulation import create_mega_family, setup_mega_cog


@pytest.fixture
def mega_social():
    bot = MagicMock()
    cog = Social(bot)
    cog._kinship_cache = {}
    cog._active_proposals = {}
    cog.is_opted_out = AsyncMock(return_value=False)
    cog._is_locked = MagicMock(return_value=False)
    cog.get_family_name = AsyncMock(return_value=None)
    cog._get_user_display = AsyncMock(side_effect=lambda uid, guild: (f"User_{uid}", f"User_{uid}#0001"))
    cog._fetch_avatar = AsyncMock(return_value=None)
    return cog


async def _capture_tree_render(cog, ctx, monkeypatch):
    """Runs the tree command and returns the captured render args."""
    captured = {}

    def mock_render(focus, parents, gps, sib_clusters, fam_name):
        captured["focus"] = focus
        captured["parents"] = parents
        captured["grandparents"] = gps
        captured["sib_clusters"] = sib_clusters
        return io.BytesIO(b"fake_png")

    import cogs.social as social_mod
    monkeypatch.setattr(social_mod, "_render_tree_card", mock_render)

    await cog.tree.callback(cog, ctx, ctx.author)
    return captured


def _all_cluster_uids(clusters):
    """Collects every uid rendered under the sibling clusters (roots, spouses, descendants)."""
    out = []

    def walk(node):
        out.append(node.uid)
        if node.spouse:
            out.append(node.spouse.uid)
        for c in node.children:
            walk(c)

    for sc in clusters:
        walk(sc)
    return out


@pytest.mark.asyncio
@pytest.mark.asyncio
async def test_aunts_uncles_never_appear_on_sibling_tier(mega_social, monkeypatch):
    """Aunts and uncles (grandparents' other children) belong on the PARENT tier,
    never on the sibling tier."""
    setup_mega_cog(mega_social)

    ctx = MagicMock()
    ctx.guild = MagicMock()
    ctx.send = AsyncMock()
    ctx.author = SimpleNamespace(id=1000, display_name="Focus1000", mention="<@1000>")

    captured = await _capture_tree_render(mega_social, ctx, monkeypatch)

    sib_uids = [sc.uid for sc in captured["sib_clusters"]]
    assert 110 not in sib_uids, f"aunt 110 incorrectly placed on sibling tier: {sib_uids}"
    parent_uids = [p.uid for p in captured["parents"]]
    assert 110 in parent_uids, f"aunt 110 missing from parent tier: {parent_uids}"


@pytest.mark.asyncio
async def test_third_parent_attempt_rejected():
    """Attempting to adopt a child who already has 2 parents must be rejected."""
    cog = Social(MagicMock())
    cog._kinship_cache = {}
    cog._user_locks = {}
    cog.db = await aiosqlite.connect(":memory:")
    try:
        await cog.db.execute("""
            CREATE TABLE IF NOT EXISTS adoptions (
                parent_id INTEGER NOT NULL,
                child_id INTEGER NOT NULL,
                adopted_at TEXT NOT NULL,
                guild_id INTEGER NOT NULL,
                PRIMARY KEY (parent_id, child_id)
            )
        """)
        await cog.db.execute("""
            CREATE TABLE IF NOT EXISTS marriages (
                user1_id INTEGER NOT NULL,
                user2_id INTEGER NOT NULL,
                married_at TEXT NOT NULL,
                guild_id INTEGER NOT NULL,
                PRIMARY KEY (user1_id, user2_id)
            )
        """)
        await cog.db.commit()

        # Child 300 has parents 100 and 200
        await cog.db.execute("INSERT INTO adoptions VALUES (?, ?, ?, ?)", (100, 300, "2026-01-01", 1))
        await cog.db.execute("INSERT INTO adoptions VALUES (?, ?, ?, ?)", (200, 300, "2026-01-01", 1))
        await cog.db.commit()

        # Third person 400 attempts to adopt child 300
        ok = await cog.create_adoption(400, 300, 1)
        assert ok is False, "child with 2 parents accepted a 3rd parent"
    finally:
        await cog.db.close()


@pytest.mark.asyncio
async def test_unmarried_second_parent_attempt_rejected():
    """If a child has 1 parent (P1), only P1's current married spouse can adopt as parent #2.
    Unmarried third parties must be rejected."""
    cog = Social(MagicMock())
    cog._kinship_cache = {}
    cog._user_locks = {}
    cog.db = await aiosqlite.connect(":memory:")
    try:
        await cog.db.execute("""
            CREATE TABLE IF NOT EXISTS adoptions (
                parent_id INTEGER NOT NULL,
                child_id INTEGER NOT NULL,
                adopted_at TEXT NOT NULL,
                guild_id INTEGER NOT NULL,
                PRIMARY KEY (parent_id, child_id)
            )
        """)
        await cog.db.execute("""
            CREATE TABLE IF NOT EXISTS marriages (
                user1_id INTEGER NOT NULL,
                user2_id INTEGER NOT NULL,
                married_at TEXT NOT NULL,
                guild_id INTEGER NOT NULL,
                PRIMARY KEY (user1_id, user2_id)
            )
        """)
        await cog.db.commit()

        # Child 300 has 1 parent (100). Parent 100 is married to 101.
        await cog.db.execute("INSERT INTO adoptions VALUES (?, ?, ?, ?)", (100, 300, "2026-01-01", 1))
        await cog.db.execute("INSERT INTO marriages VALUES (?, ?, ?, ?)", (100, 101, "2026-01-01", 1))
        await cog.db.commit()

        # Unmarried third party 999 attempts to adopt child 300
        ok = await cog.create_adoption(999, 300, 1)
        assert ok is False, "unmarried 3rd party was allowed to co-adopt"

        # Spouse 101 attempts to adopt child 300 -> MUST succeed
        ok_spouse = await cog.create_adoption(101, 300, 1)
        assert ok_spouse is True, "married spouse was blocked from co-adopting"
    finally:
        await cog.db.close()


@pytest.mark.asyncio
async def test_joint_adoption_inserts_both_spouses():
    """When a married user adopts a child with 0 existing parents, both spouses
    are inserted into `adoptions` atomically in the same transaction."""
    cog = Social(MagicMock())
    cog._kinship_cache = {}
    cog._user_locks = {}
    cog.db = await aiosqlite.connect(":memory:")
    try:
        await cog.db.execute("""
            CREATE TABLE IF NOT EXISTS adoptions (
                parent_id INTEGER NOT NULL,
                child_id INTEGER NOT NULL,
                adopted_at TEXT NOT NULL,
                guild_id INTEGER NOT NULL,
                PRIMARY KEY (parent_id, child_id)
            )
        """)
        await cog.db.execute("""
            CREATE TABLE IF NOT EXISTS marriages (
                user1_id INTEGER NOT NULL,
                user2_id INTEGER NOT NULL,
                married_at TEXT NOT NULL,
                guild_id INTEGER NOT NULL,
                PRIMARY KEY (user1_id, user2_id)
            )
        """)
        # User 10 is married to User 20
        await cog.db.execute("INSERT INTO marriages VALUES (?, ?, ?, ?)", (10, 20, "2026-01-01", 1))
        await cog.db.commit()

        # User 10 adopts Child 50 (who has 0 parents)
        ok = await cog.create_adoption(10, 50, 1)
        assert ok is True

        # Verify BOTH 10 and 20 are registered parents of 50
        parents = await cog.get_parents(50)
        assert set(parents) == {10, 20}, f"expected joint adoption of {10, 20}, got {parents}"
    finally:
        await cog.db.close()


@pytest.mark.asyncio
async def test_tree_rendered_from_multiple_perspectives_has_identical_topology(mega_social, monkeypatch):
    """Tree rendered from child, parent, or sibling perspective produces identical
    cluster topology and ordering."""
    setup_mega_cog(mega_social)

    captured_renders = []

    def mock_render(focus, parents, gps, sib_clusters, fam_name):
        captured_renders.append({
            "focus_uid": focus.uid,
            "parent_uids": [p.uid for p in parents],
            "gp_uids": [g.uid for g in gps],
            "cluster_roots": [s.uid for s in sib_clusters],
        })
        return io.BytesIO(b"dummy_png")

    import cogs.social as social_mod
    monkeypatch.setattr(social_mod, "_render_tree_card", mock_render)

    ctx = MagicMock()
    ctx.guild = MagicMock()
    ctx.send = AsyncMock()

    # Perspective 1: Focus 1000
    ctx.author = SimpleNamespace(id=1000, display_name="Focus1000", mention="<@1000>")
    await mega_social.tree.callback(mega_social, ctx, ctx.author)

    # Perspective 2: Sibling 1002
    ctx.author = SimpleNamespace(id=1002, display_name="Sib1002", mention="<@1002>")
    await mega_social.tree.callback(mega_social, ctx, ctx.author)

    r1 = captured_renders[-2]
    r2 = captured_renders[-1]

    # Both perspectives must have identical cluster roots in the exact same order!
    assert r1["cluster_roots"] == r2["cluster_roots"], (
        f"perspective asymmetry: 1000 saw {r1['cluster_roots']} vs 1002 saw {r2['cluster_roots']}"
    )
    assert r1["parent_uids"] == r2["parent_uids"]
    assert r1["gp_uids"] == r2["gp_uids"]


@pytest.mark.asyncio
async def test_married_in_focus_gets_own_cluster(mega_social, monkeypatch):
    """A focus who married into the family (no parents of their own) must still
    be rendered as their own cluster root with the Focus highlight (Bug 2)."""
    parents_map = {
        9001: [9002, 9003],
        9004: [9002, 9003],
    }
    children_map = {
        9002: [9001, 9004],
        9003: [9001, 9004],
    }
    marriages_map = {
        9000: (9001, "2026-01-01", 1),
        9001: (9000, "2026-01-01", 1),
        9002: (9003, "2026-01-01", 1),
        9003: (9002, "2026-01-01", 1),
    }
    mega_social.get_parents = AsyncMock(side_effect=lambda uid: parents_map.get(uid, []))
    mega_social.get_children = AsyncMock(side_effect=lambda uid: children_map.get(uid, []))
    mega_social.get_marriage = AsyncMock(side_effect=lambda uid: marriages_map.get(uid))
    mega_social.get_all_siblings = AsyncMock(
        side_effect=lambda uid: ({9004} if uid == 9001 else ({9001} if uid == 9004 else set()))
    )

    ctx = MagicMock()
    ctx.guild = MagicMock()
    ctx.send = AsyncMock()
    ctx.author = SimpleNamespace(id=9000, display_name="MarriedIn", mention="<@9000>")

    captured = await _capture_tree_render(mega_social, ctx, monkeypatch)

    sib_uids = [sc.uid for sc in captured["sib_clusters"]]
    assert 9000 in sib_uids, f"married-in focus dropped from clusters: {sib_uids}"
    assert 9001 not in sib_uids, "spouse should attach to focus cluster, not be a separate one"
    assert 9004 in sib_uids

    focus_cluster = next(sc for sc in captured["sib_clusters"] if sc.uid == 9000)
    assert focus_cluster.is_focus, "focus cluster lost the Focus highlight"
    assert focus_cluster.spouse is not None and focus_cluster.spouse.uid == 9001


@pytest.mark.asyncio
async def test_no_duplicate_person_across_interlinked_clusters(mega_social, monkeypatch):
    """When two cluster subtrees are linked by marriage (cousins 2010 & 2020),
    each person must be rendered exactly once (Bug 5)."""
    parents_map = {
        1000: [100, 200],
        1002: [100, 200],
        1004: [100, 200],
        2010: [1002],
        2020: [1004],
    }
    children_map = {
        100: [1000, 1002, 1004],
        200: [1000, 1002, 1004],
        1002: [2010],
        1004: [2020],
    }
    marriages_map = {
        100: (200, "2026-01-01", 1),
        200: (100, "2026-01-01", 1),
        2010: (2020, "2026-01-01", 1),
        2020: (2010, "2026-01-01", 1),
    }
    mega_social.get_parents = AsyncMock(side_effect=lambda uid: parents_map.get(uid, []))
    mega_social.get_children = AsyncMock(side_effect=lambda uid: children_map.get(uid, []))
    mega_social.get_marriage = AsyncMock(side_effect=lambda uid: marriages_map.get(uid))
    mega_social.get_all_siblings = AsyncMock(
        side_effect=lambda uid: ({1000, 1002, 1004} - {uid} if uid in (1000, 1002, 1004) else set())
    )

    ctx = MagicMock()
    ctx.guild = MagicMock()
    ctx.send = AsyncMock()
    ctx.author = SimpleNamespace(id=1000, display_name="Focus1000", mention="<@1000>")

    captured = await _capture_tree_render(mega_social, ctx, monkeypatch)

    all_uids = _all_cluster_uids(captured["sib_clusters"])
    for uid in (2010, 2020):
        assert all_uids.count(uid) == 1, f"{uid} rendered {all_uids.count(uid)}x: {all_uids}"


@pytest.mark.asyncio
async def test_wide_tree_not_clipped_off_canvas():
    """30 sibling clusters scale proportionally into the bounded canvas without clipping."""
    focus = TreeNode(1, "Focus", "", "Focus", is_focus=True)
    clusters = [TreeNode(100 + i, f"S{i}", "", "Sibling") for i in range(30)]

    buf = _render_tree_card(focus, [], [], clusters, None)
    from PIL import Image
    img = Image.open(buf)
    # Bounded to max 1920px canvas, fully contained and memory-safe
    assert 920 <= img.width <= 1920, f"wide tree unexpected width {img.width}px"
    assert img.height >= 460


@pytest.mark.asyncio
async def test_deep_tree_not_clipped_off_canvas():
    """A 20-generation chain scales proportionally into the bounded canvas without clipping."""
    focus = TreeNode(1, "Root", "", "Focus", is_focus=True)
    node = focus
    for i in range(19):
        child = TreeNode(10 + i, f"G{i}", "", "Child")
        node.children = [child]
        node = child

    buf = _render_tree_card(focus, [], [], [focus], None)
    from PIL import Image
    img = Image.open(buf)
    # Bounded to max 1400px height, fully contained and memory-safe
    assert 460 <= img.height <= 1400, f"deep tree unexpected height {img.height}px"
    assert img.width >= 920


@pytest.mark.asyncio
async def test_create_marriage_enforces_monogamy():
    """A second marriage for an already-married user must be rejected at the
    DB level, so a phantom spouse can never vanish from the tree (Bug 6)."""
    cog = Social(MagicMock())
    cog._kinship_cache = {}
    cog._user_locks = {}
    cog.db = await aiosqlite.connect(":memory:")
    try:
        await cog.db.execute("""
            CREATE TABLE IF NOT EXISTS marriages (
                user1_id INTEGER NOT NULL,
                user2_id INTEGER NOT NULL,
                married_at TEXT NOT NULL,
                guild_id INTEGER NOT NULL,
                PRIMARY KEY (user1_id, user2_id)
            )
        """)
        await cog.db.execute("""
            CREATE TABLE IF NOT EXISTS adoptions (
                parent_id INTEGER NOT NULL,
                child_id INTEGER NOT NULL,
                adopted_at TEXT NOT NULL,
                guild_id INTEGER NOT NULL,
                PRIMARY KEY (parent_id, child_id)
            )
        """)
        await cog.db.commit()

        assert await cog.create_marriage(1, 2, 1) is True
        # user 1 is taken — marrying them to user 3 must fail
        assert await cog.create_marriage(1, 3, 1) is False
        # user 3 was never married (the 1-3 attempt was rejected) — 3-4 succeeds
        assert await cog.create_marriage(3, 4, 1) is True

        m = await cog.get_marriage(1)
        assert m is not None and m[0] == 2
    finally:
        await cog.db.close()


@pytest.mark.asyncio
async def test_get_marriage_is_deterministic_on_duplicate_rows():
    """Legacy duplicate rows must resolve deterministically, not by arbitrary
    fetchone() ordering (Bug 6)."""
    cog = Social(MagicMock())
    cog._kinship_cache = {}
    cog.db = await aiosqlite.connect(":memory:")
    await cog.db.execute("""
        CREATE TABLE IF NOT EXISTS marriages (
            user1_id INTEGER NOT NULL,
            user2_id INTEGER NOT NULL,
            married_at TEXT NOT NULL,
            guild_id INTEGER NOT NULL,
            PRIMARY KEY (user1_id, user2_id)
        )
    """)
    await cog.db.execute(
        "INSERT INTO marriages VALUES (?, ?, ?, ?)", (8, 9, "2025-01-01T00:00:00+00:00", 1)
    )
    await cog.db.execute(
        "INSERT INTO marriages VALUES (?, ?, ?, ?)", (9, 10, "2024-01-01T00:00:00+00:00", 1)
    )
    await cog.db.commit()

    results = {await cog.get_marriage(9) for _ in range(5)}
    assert len(results) == 1, f"get_marriage non-deterministic on dup rows: {results}"
    partner = results.pop()[0]
    assert partner == 10, "expected earliest marriage (user 10, 2024) to win"
    await cog.db.close()


@pytest.mark.asyncio
async def test_tree_in_dm_does_not_crash(mega_social, monkeypatch):
    """.tree in DMs must send the standard guild-only message, not raise
    AttributeError on ctx.guild.get_member (Bug 8)."""
    setup_mega_cog(mega_social)

    ctx = MagicMock()
    ctx.guild = None
    ctx.send = AsyncMock()
    ctx.author = SimpleNamespace(id=1000, display_name="DMUser", mention="<@1000>")

    await mega_social.tree.callback(mega_social, ctx, None)

    ctx.send.assert_awaited_once()
    assert "server" in ctx.send.await_args.args[0]


@pytest.mark.asyncio
async def test_retroactive_spouse_adoption_succeeds():
    """If P1 adopts solo before marrying B, and P1 later marries B, B must be able
    to become parent #2 via adopt/makeparent."""
    cog = Social(MagicMock())
    cog._kinship_cache = {}
    cog._user_locks = {}
    cog.db = await aiosqlite.connect(":memory:")
    try:
        await cog.db.execute("""
            CREATE TABLE IF NOT EXISTS adoptions (
                parent_id INTEGER NOT NULL,
                child_id INTEGER NOT NULL,
                adopted_at TEXT NOT NULL,
                guild_id INTEGER NOT NULL,
                PRIMARY KEY (parent_id, child_id)
            )
        """)
        await cog.db.execute("""
            CREATE TABLE IF NOT EXISTS marriages (
                user1_id INTEGER NOT NULL,
                user2_id INTEGER NOT NULL,
                married_at TEXT NOT NULL,
                guild_id INTEGER NOT NULL,
                PRIMARY KEY (user1_id, user2_id)
            )
        """)
        await cog.db.commit()

        # 1. P1 (100) adopts child (500) solo while unmarried
        assert await cog.create_adoption(100, 500, 1) is True
        assert await cog.get_parents(500) == [100]

        # 2. P1 marries B (200)
        assert await cog.create_marriage(100, 200, 1) is True

        # 3. B runs adopt on child (500) -> must succeed!
        assert await cog.create_adoption(200, 500, 1) is True
        assert set(await cog.get_parents(500)) == {100, 200}
    finally:
        await cog.db.close()


@pytest.mark.asyncio
async def test_socialaudit_scans_and_fixes():
    """Verifies that .socialaudit reports unmarried co-parents without mutating,
    and repairs them when --fix is provided."""
    cog = Social(MagicMock())
    cog._kinship_cache = {}
    cog._user_locks = {}
    cog.db = await aiosqlite.connect(":memory:")
    try:
        await cog.db.execute("""
            CREATE TABLE IF NOT EXISTS adoptions (
                parent_id INTEGER NOT NULL,
                child_id INTEGER NOT NULL,
                adopted_at TEXT NOT NULL,
                guild_id INTEGER NOT NULL,
                PRIMARY KEY (parent_id, child_id)
            )
        """)
        await cog.db.execute("""
            CREATE TABLE IF NOT EXISTS marriages (
                user1_id INTEGER NOT NULL,
                user2_id INTEGER NOT NULL,
                married_at TEXT NOT NULL,
                guild_id INTEGER NOT NULL,
                PRIMARY KEY (user1_id, user2_id)
            )
        """)
        # Insert illegal unmarried co-parents for child 999
        await cog.db.execute("INSERT INTO adoptions VALUES (?, ?, ?, ?)", (111, 999, "2025-01-01T00:00:00", 1))
        await cog.db.execute("INSERT INTO adoptions VALUES (?, ?, ?, ?)", (222, 999, "2025-02-01T00:00:00", 1))
        await cog.db.commit()

        cog.bot.is_owner = AsyncMock(return_value=True)
        ctx = MagicMock()
        ctx.bot = cog.bot
        ctx.send = AsyncMock()

        # Scan only: should NOT mutate database
        await cog.socialaudit.callback(cog, ctx, fix_flag=None)
        ctx.send.assert_awaited_once()
        call_msg = ctx.send.await_args.args[0]
        assert "UNMARRIED CO-PARENTS" in call_msg
        assert "SCAN ONLY" in call_msg

        # Verify DB still has 2 parents
        parents_before = await cog.get_parents(999)
        assert len(parents_before) == 2

        # Run with --fix: should repair DB
        ctx.send.reset_mock()
        await cog.socialaudit.callback(cog, ctx, fix_flag="--fix")
        ctx.send.assert_awaited_once()
        fix_msg = ctx.send.await_args.args[0]
        assert "FIX APPLIED" in fix_msg
        assert "Removed unmarried 2nd parent 222" in fix_msg

        # Verify DB now has only the original 1st parent (111)
        parents_after = await cog.get_parents(999)
        assert parents_after == [111]
    finally:
        await cog.db.close()


@pytest.mark.asyncio
async def test_focus_spouse_never_labeled_sibling(mega_social, monkeypatch):
    """When focus has a spouse, the spouse attaches as node.spouse with role 'Spouse', never 'Sibling'."""
    parents_map = {
        1000: [100],
    }
    children_map = {
        100: [1000],
    }
    marriages_map = {
        1000: (2000, "2026-01-01", 1),
        2000: (1000, "2026-01-01", 1),
    }
    mega_social.get_parents = AsyncMock(side_effect=lambda uid: parents_map.get(uid, []))
    mega_social.get_children = AsyncMock(side_effect=lambda uid: children_map.get(uid, []))
    mega_social.get_marriage = AsyncMock(side_effect=lambda uid: marriages_map.get(uid))

    ctx = MagicMock()
    ctx.guild = MagicMock()
    ctx.send = AsyncMock()
    ctx.author = SimpleNamespace(id=1000, display_name="Focus1000", mention="<@1000>")

    captured = await _capture_tree_render(mega_social, ctx, monkeypatch)

    focus_cluster = next(sc for sc in captured["sib_clusters"] if sc.uid == 1000)
    assert focus_cluster.is_focus is True
    assert focus_cluster.spouse is not None
    assert focus_cluster.spouse.uid == 2000
    assert focus_cluster.spouse.role == "Spouse"
    assert focus_cluster.spouse.role != "Sibling"
    root_uids = [sc.uid for sc in captured["sib_clusters"]]
    assert 2000 not in root_uids


@pytest.mark.asyncio
async def test_tree_includes_cousins_in_middle_tier(mega_social, monkeypatch):
    """Cousins (grandparent's other child's child) appear in the middle tier (gen == 0) with role 'Cousin'."""
    parents_map = {
        100: [10, 11],
        110: [10, 11],
        1000: [100],
        1100: [110],
    }
    children_map = {
        10: [100, 110],
        11: [100, 110],
        100: [1000],
        110: [1100],
    }
    marriages_map = {
        10: (11, "2026-01-01", 1),
        11: (10, "2026-01-01", 1),
    }
    mega_social.get_parents = AsyncMock(side_effect=lambda uid: parents_map.get(uid, []))
    mega_social.get_children = AsyncMock(side_effect=lambda uid: children_map.get(uid, []))
    mega_social.get_marriage = AsyncMock(side_effect=lambda uid: marriages_map.get(uid))

    ctx = MagicMock()
    ctx.guild = MagicMock()
    ctx.send = AsyncMock()
    ctx.author = SimpleNamespace(id=1000, display_name="Focus1000", mention="<@1000>")

    captured = await _capture_tree_render(mega_social, ctx, monkeypatch)

    sib_uids = [sc.uid for sc in captured["sib_clusters"]]
    assert 1000 in sib_uids
    assert 1100 in sib_uids, f"cousin 1100 missing from middle tier: {sib_uids}"

    cousin_node = next(sc for sc in captured["sib_clusters"] if sc.uid == 1100)
    assert cousin_node.role == "Cousin"


@pytest.mark.asyncio
async def test_tree_includes_spouse_parents_and_siblings(mega_social, monkeypatch):
    """Spouse's parents appear on parent tier (role 'Parent-in-law') and spouse's siblings on middle tier (role 'In-law')."""
    parents_map = {
        2000: [200, 201],
        2002: [200, 201],
    }
    children_map = {
        200: [2000, 2002],
        201: [2000, 2002],
    }
    marriages_map = {
        1000: (2000, "2026-01-01", 1),
        2000: (1000, "2026-01-01", 1),
        200: (201, "2026-01-01", 1),
        201: (200, "2026-01-01", 1),
    }
    mega_social.get_parents = AsyncMock(side_effect=lambda uid: parents_map.get(uid, []))
    mega_social.get_children = AsyncMock(side_effect=lambda uid: children_map.get(uid, []))
    mega_social.get_marriage = AsyncMock(side_effect=lambda uid: marriages_map.get(uid))

    ctx = MagicMock()
    ctx.guild = MagicMock()
    ctx.send = AsyncMock()
    ctx.author = SimpleNamespace(id=1000, display_name="Focus1000", mention="<@1000>")

    captured = await _capture_tree_render(mega_social, ctx, monkeypatch)

    parent_uids = [p.uid for p in captured["parents"]]
    assert 200 in parent_uids
    assert 201 in parent_uids
    p_in_law = next(p for p in captured["parents"] if p.uid == 200)
    assert p_in_law.role == "Parent-in-law"

    sib_uids = [sc.uid for sc in captured["sib_clusters"]]
    assert 2002 in sib_uids
    sib_in_law = next(sc for sc in captured["sib_clusters"] if sc.uid == 2002)
    assert sib_in_law.role == "In-law"


@pytest.mark.asyncio
async def test_tree_dual_grandparents(mega_social, monkeypatch):
    """Both paternal (Dad's parents) and maternal (Mom's parents) grandparents appear in grandparents tier."""
    parents_map = {
        100: [10, 11],
        200: [20, 21],
        1000: [100, 200],
    }
    children_map = {
        10: [100],
        11: [100],
        20: [200],
        21: [200],
        100: [1000],
        200: [1000],
    }
    marriages_map = {
        10: (11, "2026-01-01", 1),
        11: (10, "2026-01-01", 1),
        20: (21, "2026-01-01", 1),
        21: (20, "2026-01-01", 1),
        100: (200, "2026-01-01", 1),
        200: (100, "2026-01-01", 1),
    }
    mega_social.get_parents = AsyncMock(side_effect=lambda uid: parents_map.get(uid, []))
    mega_social.get_children = AsyncMock(side_effect=lambda uid: children_map.get(uid, []))
    mega_social.get_marriage = AsyncMock(side_effect=lambda uid: marriages_map.get(uid))

    ctx = MagicMock()
    ctx.guild = MagicMock()
    ctx.send = AsyncMock()
    ctx.author = SimpleNamespace(id=1000, display_name="Focus1000", mention="<@1000>")

    captured = await _capture_tree_render(mega_social, ctx, monkeypatch)

    gp_uids = [g.uid for g in captured["grandparents"]]
    assert set(gp_uids) == {10, 11, 20, 21}
    assert len(captured["grandparents"]) == 4
    for gp in captured["grandparents"]:
        assert gp.role == "Grandparent"

