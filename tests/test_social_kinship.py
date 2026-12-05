import pytest
from unittest.mock import AsyncMock, MagicMock
from types import SimpleNamespace
from cogs.social import Social, KINSHIP_JOKES, LOGIC_BLOCKS


@pytest.fixture
def social_cog():
    bot = MagicMock()
    cog = Social(bot)
    cog._kinship_cache = {}
    cog._active_proposals = {}
    cog.is_opted_out = AsyncMock(return_value=False)
    cog._is_locked = MagicMock(return_value=False)
    return cog


@pytest.mark.asyncio
async def test_resolve_relationship_step_family(social_cog):
    # Setup family tree:
    # 101 (Treloco) is parent of 100 (User)
    # 101 (Treloco) is married to 102 (Zul) -> Zul is Step-Parent of User, User is Step-Child of Zul
    # 102 (Zul) is parent of 103 (ZulJr) -> ZulJr and User are Step-Siblings
    parents_map = {
        100: [101],
        103: [102],
    }
    children_map = {
        101: [100],
        102: [103],
    }
    marriages_map = {
        101: (102, "2026-01-01", 1),
        102: (101, "2026-01-01", 1),
    }

    social_cog.get_parents = AsyncMock(side_effect=lambda uid: parents_map.get(uid, []))
    social_cog.get_children = AsyncMock(side_effect=lambda uid: children_map.get(uid, []))
    social_cog.get_marriage = AsyncMock(side_effect=lambda uid: marriages_map.get(uid))

    # User -> Zul: Step-Parent
    assert await social_cog.resolve_relationship(100, 102, mode="combined") == "Step-Parent"
    # Zul -> User: Step-Child
    assert await social_cog.resolve_relationship(102, 100, mode="combined") == "Step-Child"

    # Step-Sibling in both directions
    assert await social_cog.resolve_relationship(100, 103, mode="combined") == "Step-Sibling"
    assert await social_cog.resolve_relationship(103, 100, mode="combined") == "Step-Sibling"


@pytest.mark.asyncio
async def test_resolve_relationship_in_laws(social_cog):
    parents_map = {
        201: [202],
        204: [202],
    }
    children_map = {
        202: [201, 204],
    }
    marriages_map = {
        200: (201, "2026-01-01", 1),
        201: (200, "2026-01-01", 1),
    }

    social_cog.get_parents = AsyncMock(side_effect=lambda uid: parents_map.get(uid, []))
    social_cog.get_children = AsyncMock(side_effect=lambda uid: children_map.get(uid, []))
    social_cog.get_marriage = AsyncMock(side_effect=lambda uid: marriages_map.get(uid))

    # Alice -> Bob's Dad: Parent-in-law
    assert await social_cog.resolve_relationship(200, 202, mode="combined") == "Parent-in-law"
    # Alice -> Bob's Brother: Sibling-in-law
    assert await social_cog.resolve_relationship(200, 204, mode="combined") == "Sibling-in-law"


@pytest.mark.asyncio
async def test_resolve_relationship_ancestor_descendant_in_both_modes(social_cog):
    # 300 (Great-Grandparent) -> 301 (Grandparent) -> 302 (Parent) -> 303 (Great-Grandchild)
    parents_map = {
        303: [302],
        302: [301],
        301: [300],
    }
    children_map = {
        300: [301],
        301: [302],
        302: [303],
    }
    marriages_map = {}

    social_cog.get_parents = AsyncMock(side_effect=lambda uid: parents_map.get(uid, []))
    social_cog.get_children = AsyncMock(side_effect=lambda uid: children_map.get(uid, []))
    social_cog.get_marriage = AsyncMock(side_effect=lambda uid: marriages_map.get(uid))

    # Blood mode
    assert await social_cog.resolve_relationship(303, 300, mode="blood") == "Ancestor"
    assert await social_cog.resolve_relationship(300, 303, mode="blood") == "Descendant"

    # Combined mode regression test: MUST also resolve Ancestor / Descendant
    social_cog._invalidate_kinship_cache()
    assert await social_cog.resolve_relationship(303, 300, mode="combined") == "Ancestor"
    assert await social_cog.resolve_relationship(300, 303, mode="combined") == "Descendant"


@pytest.mark.asyncio
async def test_marry_flow_step_parent_fires_kinship_joke_even_when_married(social_cog):
    # User (400), Step-father Zul (402), Father Treloco (401)
    # Zul is married to Treloco
    parents_map = {400: [401]}
    children_map = {401: [400]}
    marriages_map = {
        401: (402, "2026-01-01", 1),
        402: (401, "2026-01-01", 1),
    }

    social_cog.get_parents = AsyncMock(side_effect=lambda uid: parents_map.get(uid, []))
    social_cog.get_children = AsyncMock(side_effect=lambda uid: children_map.get(uid, []))
    social_cog.get_marriage = AsyncMock(side_effect=lambda uid: marriages_map.get(uid))

    ctx = MagicMock()
    ctx.guild = MagicMock()
    ctx.author = SimpleNamespace(id=400, display_name="User", mention="<@400>")
    ctx.send = AsyncMock()

    target = SimpleNamespace(id=402, bot=False, display_name="Zul", mention="<@402>")

    await social_cog.marry.callback(social_cog, ctx, target)

    # Must send a joke from MARRY_STEP_PARENT
    ctx.send.assert_called_once()
    sent_msg = ctx.send.call_args[0][0]
    assert sent_msg in KINSHIP_JOKES["MARRY_STEP_PARENT"]
    # Must NOT be ALREADY_MARRIED
    assert "already married" not in sent_msg


@pytest.mark.asyncio
async def test_marry_flow_unrelated_married_target(social_cog):
    parents_map = {}
    children_map = {}
    marriages_map = {
        502: (503, "2026-01-01", 1),
    }

    social_cog.get_parents = AsyncMock(side_effect=lambda uid: parents_map.get(uid, []))
    social_cog.get_children = AsyncMock(side_effect=lambda uid: children_map.get(uid, []))
    social_cog.get_marriage = AsyncMock(side_effect=lambda uid: marriages_map.get(uid))

    ctx = MagicMock()
    ctx.guild = MagicMock()
    ctx.author = SimpleNamespace(id=500, display_name="User", mention="<@500>")
    ctx.send = AsyncMock()

    target = SimpleNamespace(id=502, bot=False, display_name="Stranger", mention="<@502>")

    await social_cog.marry.callback(social_cog, ctx, target)

    ctx.send.assert_called_once()
    sent_msg = ctx.send.call_args[0][0]
    assert sent_msg == LOGIC_BLOCKS["ALREADY_MARRIED"][0].format(target="Stranger")


@pytest.mark.asyncio
async def test_marry_flow_author_already_married(social_cog):
    parents_map = {}
    children_map = {}
    marriages_map = {
        600: (601, "2026-01-01", 1),
    }

    social_cog.get_parents = AsyncMock(side_effect=lambda uid: parents_map.get(uid, []))
    social_cog.get_children = AsyncMock(side_effect=lambda uid: children_map.get(uid, []))
    social_cog.get_marriage = AsyncMock(side_effect=lambda uid: marriages_map.get(uid))

    ctx = MagicMock()
    ctx.guild = MagicMock()
    ctx.author = SimpleNamespace(id=600, display_name="User", mention="<@600>")
    ctx.send = AsyncMock()

    target = SimpleNamespace(id=602, bot=False, display_name="Stranger", mention="<@602>")

    await social_cog.marry.callback(social_cog, ctx, target)

    ctx.send.assert_called_once()
    sent_msg = ctx.send.call_args[0][0]
    assert sent_msg == LOGIC_BLOCKS["USER_ALREADY_MARRIED"][0].format(spouse_id=601)


@pytest.mark.asyncio
async def test_marry_flow_own_spouse(social_cog):
    parents_map = {}
    children_map = {}
    marriages_map = {
        700: (701, "2026-01-01", 1),
        701: (700, "2026-01-01", 1),
    }

    social_cog.get_parents = AsyncMock(side_effect=lambda uid: parents_map.get(uid, []))
    social_cog.get_children = AsyncMock(side_effect=lambda uid: children_map.get(uid, []))
    social_cog.get_marriage = AsyncMock(side_effect=lambda uid: marriages_map.get(uid))

    ctx = MagicMock()
    ctx.guild = MagicMock()
    ctx.author = SimpleNamespace(id=700, display_name="User", mention="<@700>")
    ctx.send = AsyncMock()

    target = SimpleNamespace(id=701, bot=False, display_name="Spouse", mention="<@701>")

    await social_cog.marry.callback(social_cog, ctx, target)

    ctx.send.assert_called_once()
    sent_msg = ctx.send.call_args[0][0]
    assert sent_msg == LOGIC_BLOCKS["ALREADY_YOUR_SPOUSE"][0].format(target="Spouse")


@pytest.mark.asyncio
async def test_tree_step_family_and_step_siblings(social_cog, monkeypatch):
    # Tempest family setup:
    # 7671 (TreLoco, Parent) married to 1133 (zul, Step-Parent)
    # TreLoco children: 8873 (tempest, Focus), 1137 (yama, Sibling)
    # yama married to 1274 (C., In-law) -> C. child 1294 (Tsuki, Niece/Nephew)
    # zul children (Step-siblings of tempest):
    #   7409 (Step-Sibling) married to 1280 (In-law)
    #   1421 (Step-Sibling)
    #   1484 (Step-Sibling)
    parents_map = {
        8873: [7671],
        1137: [7671],
        1294: [1274],
        7409: [1133],
        1421: [1133],
        1484: [1133],
    }
    children_map = {
        7671: [8873, 1137],
        1133: [7409, 1421, 1484],
        1274: [1294],
    }
    marriages_map = {
        7671: (1133, "2026-01-01", 1),
        1133: (7671, "2026-01-01", 1),
        1137: (1274, "2026-01-01", 1),
        1274: (1137, "2026-01-01", 1),
        7409: (1280, "2026-01-01", 1),
        1280: (7409, "2026-01-01", 1),
    }

    social_cog.get_parents = AsyncMock(side_effect=lambda uid: parents_map.get(uid, []))
    social_cog.get_children = AsyncMock(side_effect=lambda uid: children_map.get(uid, []))
    social_cog.get_marriage = AsyncMock(side_effect=lambda uid: marriages_map.get(uid))
    social_cog.get_family_name = AsyncMock(return_value="DYNASTY")
    social_cog._get_user_display = AsyncMock(side_effect=lambda uid, guild: (f"User_{uid}", f"User_{uid}#0001"))
    social_cog._fetch_avatar = AsyncMock(return_value=None)

    rendered_args = {}
    def mock_render(focus, parents, gps, sib_clusters, fam_name):
        rendered_args["focus"] = focus
        rendered_args["parents"] = parents
        rendered_args["grandparents"] = gps
        rendered_args["sib_clusters"] = sib_clusters
        rendered_args["fam_name"] = fam_name
        import io
        return io.BytesIO(b"fake_png")

    import cogs.social as social_mod
    monkeypatch.setattr(social_mod, "_render_tree_card", mock_render)

    ctx = MagicMock()
    ctx.guild = MagicMock()
    ctx.author = SimpleNamespace(id=8873, display_name="tempest", mention="<@8873>")
    ctx.send = AsyncMock()

    await social_cog.tree.callback(social_cog, ctx, ctx.author)

    assert "sib_clusters" in rendered_args
    # Sibling clusters must include:
    # 1. Focus (8873)
    # 2. Sibling yama (1137)
    # 3. Step-Sibling 7409 (with spouse 1280)
    # 4. Step-Sibling 1421
    # 5. Step-Sibling 1484
    sib_uids = [sc.uid for sc in rendered_args["sib_clusters"]]
    assert 8873 in sib_uids
    assert 1137 in sib_uids
    assert 7409 in sib_uids
    assert 1421 in sib_uids
    assert 1484 in sib_uids

    # Parents must have TreLoco (Parent) and zul (Step-Parent)
    parent_roles = {p.uid: p.role for p in rendered_args["parents"]}
    assert parent_roles[7671] == "Parent"
    assert parent_roles[1133] == "Step-Parent"


@pytest.mark.asyncio
async def test_resolve_relationship_grandparent_grandchild_directions(social_cog):
    # 800 (Grandparent) -> 801 (Parent) -> 802 (Grandchild)
    parents_map = {
        802: [801],
        801: [800],
    }
    children_map = {
        800: [801],
        801: [802],
    }
    social_cog.get_parents = AsyncMock(side_effect=lambda uid: parents_map.get(uid, []))
    social_cog.get_children = AsyncMock(side_effect=lambda uid: children_map.get(uid, []))
    social_cog.get_marriage = AsyncMock(return_value=None)

    # Elder asks about Kid: Kid is Elder's Grandchild
    assert await social_cog.resolve_relationship(800, 802, mode="blood") == "Grandchild"
    # Kid asks about Elder: Elder is Kid's Grandparent
    assert await social_cog.resolve_relationship(802, 800, mode="blood") == "Grandparent"


@pytest.mark.asyncio
async def test_resolve_relationship_aunt_uncle_niece_nephew_directions(social_cog):
    # 900 (Grandparent) -> 901 (Aunt) and 902 (Parent) -> 903 (Niece/Nephew)
    parents_map = {
        901: [900],
        902: [900],
        903: [902],
    }
    children_map = {
        900: [901, 902],
        902: [903],
    }
    social_cog.get_parents = AsyncMock(side_effect=lambda uid: parents_map.get(uid, []))
    social_cog.get_children = AsyncMock(side_effect=lambda uid: children_map.get(uid, []))
    social_cog.get_marriage = AsyncMock(return_value=None)

    # Aunt (901) asks about Nephew (903): 903 is Aunt's Niece/Nephew
    assert await social_cog.resolve_relationship(901, 903, mode="blood") == "Niece/Nephew"
    # Nephew (903) asks about Aunt (901): 901 is Nephew's Aunt/Uncle
    assert await social_cog.resolve_relationship(903, 901, mode="blood") == "Aunt/Uncle"


@pytest.mark.asyncio
async def test_relationship_command_output_direction(social_cog):
    # Author (1000) asks about their child (1001)
    parents_map = {1001: [1000]}
    children_map = {1000: [1001]}
    social_cog.get_parents = AsyncMock(side_effect=lambda uid: parents_map.get(uid, []))
    social_cog.get_children = AsyncMock(side_effect=lambda uid: children_map.get(uid, []))
    social_cog.get_marriage = AsyncMock(return_value=None)

    ctx = MagicMock()
    ctx.guild = MagicMock()
    ctx.author = SimpleNamespace(id=1000, display_name="ParentAlice", mention="<@1000>")
    ctx.send = AsyncMock()

    child = SimpleNamespace(id=1001, display_name="ChildBob", mention="<@1001>")

    await social_cog.relationship.callback(social_cog, ctx, child)

    ctx.send.assert_called_once()
    msg = ctx.send.call_args[0][0]
    # Message should state "ChildBob is ParentAlice's Child", NOT "ParentAlice is ChildBob's Child"
    assert "**ChildBob** is **ParentAlice**'s **Child**" in msg


@pytest.mark.asyncio
async def test_tree_interlinked_sibling_not_dropped(social_cog, monkeypatch):
    # Setup where sibling is also linked in a descendant branch
    # Parent (2000) -> Focus (2001), Sibling (2002)
    # Focus (2001) -> Child (2003)
    # Child (2003) is married to Sibling (2002) (interlinked graph)
    parents_map = {
        2001: [2000],
        2002: [2000],
        2003: [2001],
    }
    children_map = {
        2000: [2001, 2002],
        2001: [2003],
    }
    marriages_map = {
        2003: (2002, "2026-01-01", 1),
        2002: (2003, "2026-01-01", 1),
    }
    social_cog.get_parents = AsyncMock(side_effect=lambda uid: parents_map.get(uid, []))
    social_cog.get_children = AsyncMock(side_effect=lambda uid: children_map.get(uid, []))
    social_cog.get_marriage = AsyncMock(side_effect=lambda uid: marriages_map.get(uid))
    social_cog.get_family_name = AsyncMock(return_value=None)
    social_cog._get_user_display = AsyncMock(side_effect=lambda uid, guild: (f"U_{uid}", f"U_{uid}#0001"))
    social_cog._fetch_avatar = AsyncMock(return_value=None)

    rendered_args = {}
    def mock_render(focus, parents, gps, sib_clusters, fam_name):
        rendered_args["sib_clusters"] = sib_clusters
        import io
        return io.BytesIO(b"fake")

    import cogs.social as social_mod
    monkeypatch.setattr(social_mod, "_render_tree_card", mock_render)

    ctx = MagicMock()
    ctx.guild = MagicMock()
    ctx.author = SimpleNamespace(id=2001, display_name="Focus", mention="<@2001>")
    ctx.send = AsyncMock()

    await social_cog.tree.callback(social_cog, ctx, ctx.author)

    # Sibling (2002) must still appear as a top-level sibling cluster!
    sib_uids = [sc.uid for sc in rendered_args["sib_clusters"]]
    assert 2002 in sib_uids


@pytest.mark.asyncio
async def test_marry_child_in_law_joke_text():
    jokes = KINSHIP_JOKES["MARRY_CHILD_IN_LAW"]
    assert any("kid's husband/wife" in j or "spouse's child" not in j for j in jokes)
    assert not any("spouse's child" in j for j in jokes)


@pytest.mark.asyncio
async def test_adopt_blocks_parent_in_law_and_step_parent_in_law(social_cog):
    # C. (1274) is married to yama (1133)
    # yama (1133) is child of TreLoco (7671)
    # TreLoco (7671) is married to zul (1139)
    parents_map = {1133: [7671]}
    children_map = {7671: [1133]}
    marriages_map = {
        1274: (1133, "2026-01-01", 1),
        1133: (1274, "2026-01-01", 1),
        7671: (1139, "2026-01-01", 1),
        1139: (7671, "2026-01-01", 1),
    }

    social_cog.get_parents = AsyncMock(side_effect=lambda uid: parents_map.get(uid, []))
    social_cog.get_children = AsyncMock(side_effect=lambda uid: children_map.get(uid, []))
    social_cog.get_marriage = AsyncMock(side_effect=lambda uid: marriages_map.get(uid))

    # Kinship resolution: zul is C.'s Parent-in-law
    assert await social_cog.resolve_relationship(1274, 1139, mode="combined") == "Parent-in-law"

    # C. tries to .adopt zul
    ctx = MagicMock()
    ctx.guild = MagicMock()
    ctx.author = SimpleNamespace(id=1274, display_name="C.", mention="<@1274>")
    ctx.send = AsyncMock()

    target = SimpleNamespace(id=1139, display_name="zul", mention="<@1139>", bot=False)

    await social_cog.adopt.callback(social_cog, ctx, target)

    ctx.send.assert_called_once()
    msg = ctx.send.call_args[0][0]
    assert any(j in msg for j in KINSHIP_JOKES["ADOPT_PARENT_IN_LAW"])


@pytest.mark.asyncio
async def test_adopt_blocks_step_parent(social_cog):
    # Child (5000), Dad (5001) married to Step-Mom (5002)
    parents_map = {5000: [5001]}
    children_map = {5001: [5000]}
    marriages_map = {
        5001: (5002, "2026-01-01", 1),
        5002: (5001, "2026-01-01", 1),
    }

    social_cog.get_parents = AsyncMock(side_effect=lambda uid: parents_map.get(uid, []))
    social_cog.get_children = AsyncMock(side_effect=lambda uid: children_map.get(uid, []))
    social_cog.get_marriage = AsyncMock(side_effect=lambda uid: marriages_map.get(uid))

    ctx = MagicMock()
    ctx.guild = MagicMock()
    ctx.author = SimpleNamespace(id=5000, display_name="Child", mention="<@5000>")
    ctx.send = AsyncMock()

    target = SimpleNamespace(id=5002, display_name="StepMom", mention="<@5002>", bot=False)

    await social_cog.adopt.callback(social_cog, ctx, target)

    ctx.send.assert_called_once()
    msg = ctx.send.call_args[0][0]
    assert any(j in msg for j in KINSHIP_JOKES["ADOPT_STEP_PARENT"])


@pytest.mark.asyncio
async def test_makeparent_blocks_parent_in_law(social_cog):
    # C. (1274) is married to yama (1133)
    # yama (1133) is child of TreLoco (7671)
    # TreLoco (7671) is married to zul (1139)
    # zul calls .makeparent C. (asking child-in-law C. to become zul's parent!)
    parents_map = {1133: [7671]}
    children_map = {7671: [1133]}
    marriages_map = {
        1274: (1133, "2026-01-01", 1),
        1133: (1274, "2026-01-01", 1),
        7671: (1139, "2026-01-01", 1),
        1139: (7671, "2026-01-01", 1),
    }

    social_cog.get_parents = AsyncMock(side_effect=lambda uid: parents_map.get(uid, []))
    social_cog.get_children = AsyncMock(side_effect=lambda uid: children_map.get(uid, []))
    social_cog.get_marriage = AsyncMock(side_effect=lambda uid: marriages_map.get(uid))

    ctx = MagicMock()
    ctx.guild = MagicMock()
    ctx.author = SimpleNamespace(id=1139, display_name="zul", mention="<@1139>")
    ctx.send = AsyncMock()

    target = SimpleNamespace(id=1274, display_name="C.", mention="<@1274>", bot=False)

    await social_cog.makeparent.callback(social_cog, ctx, target)

    ctx.send.assert_called_once()
    msg = ctx.send.call_args[0][0]
    assert any(j in msg for j in KINSHIP_JOKES["ADOPT_PARENT_IN_LAW"])


@pytest.mark.asyncio
async def test_marry_blocks_extended_family(social_cog):
    parents_map = {
        100: [10],
        200: [10],
        300: [200],
        400: [300],
        500: [400],
    }
    children_map = {}
    for c, plist in parents_map.items():
        for p in plist:
            children_map.setdefault(p, []).append(c)

    social_cog.get_parents = AsyncMock(side_effect=lambda uid: parents_map.get(uid, []))
    social_cog.get_children = AsyncMock(side_effect=lambda uid: children_map.get(uid, []))
    social_cog.get_marriage = AsyncMock(return_value=None)

    rel = await social_cog.resolve_relationship(100, 500, mode="combined")
    assert rel == "Extended Family"

    ctx = MagicMock()
    ctx.guild = MagicMock()
    ctx.author = SimpleNamespace(id=100, display_name="User100", mention="<@100>")
    ctx.send = AsyncMock()
    target = SimpleNamespace(id=500, display_name="User500", mention="<@500>", bot=False)

    await social_cog.marry.callback(social_cog, ctx, target)

    ctx.send.assert_called_once()
    msg = ctx.send.call_args[0][0]
    assert "marriage denied: you are already part of the same family lineage (extended family)" in msg


@pytest.mark.asyncio
async def test_adopt_blocks_when_spouse_has_cycle_or_kinship(social_cog):
    # Case 1: Spouse is already related to target -> blocked with spouse kinship message
    parents_map = {
        20: [5],
        30: [5],
    }
    children_map = {
        5: [20, 30],
    }
    social_cog.get_parents = AsyncMock(return_value=[])
    social_cog.get_marriage = AsyncMock(side_effect=lambda uid: (20, "2026-01-01", 1) if uid == 10 else None)
    social_cog.resolve_relationship = AsyncMock(
        side_effect=lambda u1, u2, mode="combined": "Sibling" if {u1, u2} == {20, 30} else "Unrelated"
    )

    ctx = MagicMock()
    ctx.guild = MagicMock()
    ctx.author = SimpleNamespace(id=10, display_name="Author10", mention="<@10>")
    ctx.send = AsyncMock()
    target = SimpleNamespace(id=30, display_name="Target30", mention="<@30>", bot=False)

    await social_cog.adopt.callback(social_cog, ctx, target)
    ctx.send.assert_called_once()
    msg = ctx.send.call_args[0][0]
    assert "your spouse is already related to that user" in msg

    # Case 2: Spouse has cycle (ancestor or descendant)
    social_cog.resolve_relationship = AsyncMock(return_value="Unrelated")
    social_cog.is_ancestor_or_descendant = AsyncMock(
        side_effect=lambda u1, u2: {u1, u2} == {20, 40}
    )
    ctx.send.reset_mock()
    target2 = SimpleNamespace(id=40, display_name="Target40", mention="<@40>", bot=False)

    await social_cog.adopt.callback(social_cog, ctx, target2)
    ctx.send.assert_called_once()
    msg2 = ctx.send.call_args[0][0]
    assert "due to family cycle" in msg2


@pytest.mark.asyncio
async def test_makeparent_blocks_extended_family_and_directional_niece(social_cog):
    # 1. Directional niece:
    parents_map = {
        100: [10],
        102: [10],
        200: [102],
    }
    children_map = {
        10: [100, 102],
        102: [200],
    }
    social_cog.get_parents = AsyncMock(side_effect=lambda uid: parents_map.get(uid, []))
    social_cog.get_children = AsyncMock(side_effect=lambda uid: children_map.get(uid, []))
    social_cog.get_marriage = AsyncMock(return_value=None)

    ctx = MagicMock()
    ctx.guild = MagicMock()
    ctx.author = SimpleNamespace(id=100, display_name="Aunt100", mention="<@100>")
    ctx.send = AsyncMock()
    target = SimpleNamespace(id=200, display_name="Niece200", mention="<@200>", bot=False)

    await social_cog.makeparent.callback(social_cog, ctx, target)
    ctx.send.assert_called_once()
    msg = ctx.send.call_args[0][0]
    assert any(j in msg for j in KINSHIP_JOKES["ADOPT_AUNT_UNCLE"])

    # 2. Extended family:
    parents_map[300] = [200]
    parents_map[400] = [300]
    parents_map[500] = [400]
    children_map[200] = [300]
    children_map[300] = [400]
    children_map[400] = [500]
    social_cog._invalidate_kinship_cache()

    ctx.send.reset_mock()
    target_ext = SimpleNamespace(id=500, display_name="Ext500", mention="<@500>", bot=False)
    await social_cog.makeparent.callback(social_cog, ctx, target_ext)
    ctx.send.assert_called_once()
    msg_ext = ctx.send.call_args[0][0]
    assert "you cannot make someone your parent who is already part of your family lineage (extended family)" in msg_ext


@pytest.mark.asyncio
async def test_proposal_accept_toctou_race_blocks_if_tree_changed(social_cog):
    author = SimpleNamespace(id=10, display_name="Author10", mention="<@10>", name="author10")
    target = SimpleNamespace(id=20, display_name="Target20", mention="<@20>", name="target20")

    from cogs.social import MarryProposalView
    view = MarryProposalView(author, target, social_cog)

    interaction = MagicMock()
    interaction.user = SimpleNamespace(id=20)
    interaction.guild_id = 1
    interaction.response = MagicMock()
    interaction.response.edit_message = AsyncMock()

    # Mutation: Author got married to 99 while proposal was pending!
    social_cog.get_marriage = AsyncMock(side_effect=lambda uid: (99, "2026-01-01", 1) if uid == 10 else None)

    accept_button = getattr(view, "accept_btn", view.children[0])
    await accept_button.callback(interaction)

    interaction.response.edit_message.assert_awaited_once()
    content = interaction.response.edit_message.await_args.kwargs.get("content", "")
    assert "relationship is no longer valid (family tree changed)!" in (content or getattr(view, "status_text", ""))




