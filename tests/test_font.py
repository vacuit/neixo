import unittest

# Import transform_text and STYLES from cogs.font (will fail RED initially before implementation)
from cogs.font import FONT_STYLES, transform_text


class TestFontTransformations(unittest.TestCase):
    def test_unknown_style_returns_none(self):
        self.assertIsNone(transform_text("nonexistent_style", "hello"))

    def test_fullwidth(self):
        # Checks ascii conversion and fullwidth space U+3000
        result = transform_text("fullwidth", "hello world 123")
        self.assertEqual(result, "ｈｅｌｌｏ\u3000ｗｏｒｌｄ\u3000１２３")

    def test_italic_holes(self):
        # 'h' must map to U+210E
        result = transform_text("italic", "hello")
        self.assertEqual(result[0], "\u210e")
        # digits should pass through as plain ASCII
        self.assertEqual(transform_text("italic", "abc 123"), "𝑎𝑏𝑐 123")

    def test_script_holes(self):
        # Script capitals: B, E, F, H, I, L, M, R
        capitals = "BEFHILMR"
        expected_caps = "\u212c\u2130\u2131\u210b\u2110\u2112\u2133\u211b"
        self.assertEqual(transform_text("script", capitals), expected_caps)

        # Script lowercase: e, g, o
        lowers = "ego"
        expected_lowers = "\u212f\u210a\u2134"
        self.assertEqual(transform_text("script", lowers), expected_lowers)

        # Digits pass through
        self.assertEqual(transform_text("script", "test 123"), transform_text("script", "test") + " 123")

    def test_fraktur_holes(self):
        # Fraktur capitals: C, H, I, R, Z
        capitals = "CHIRZ"
        expected_caps = "\u212d\u210c\u2111\u211c\u2128"
        self.assertEqual(transform_text("fraktur", capitals), expected_caps)

        # Regular letters and digit passthrough
        self.assertEqual(transform_text("fraktur", "abc 123"), "𝔞𝔟𝔠 123")

    def test_double_struck_holes(self):
        # Double-struck capitals: C, H, N, P, Q, R, Z
        capitals = "CHN PQRZ"
        expected_caps = "\u2102\u210d\u2115 \u2119\u211a\u211d\u2124"
        self.assertEqual(transform_text("double", capitals), expected_caps)

        # Double-struck digits are supported in math alphanumeric
        digits = "0123456789"
        expected_digits = "𝟘𝟙𝟚𝟛𝟜𝟝𝟞𝟟𝟠𝟡"
        self.assertEqual(transform_text("double", digits), expected_digits)

    def test_square_uppercase_and_digits(self):
        # Lowercase is uppercased and mapped to squared Latin capitals
        result = transform_text("square", "bla 123")
        # 'B' -> 🄱 (U+1F131), 'L' -> 🄻 (U+1F13B), 'A' -> 🄰 (U+1F130)
        self.assertEqual(result, "\U0001f131\U0001f13b\U0001f130 123")

    def test_upsidedown_full_reverse_and_punct(self):
        # String must be reversed and characters inverted
        # 'bla bla vla' -> 'ɐlʌ ɐlq ɐlq'
        result = transform_text("upsidedown", "bla bla vla")
        self.assertEqual(result, "ɐlʌ ɐlq ɐlq")

        # Inverted punctuation
        result_punct = transform_text("upsidedown", "hi?!")
        self.assertEqual(result_punct, "¡¿ᴉɥ")

    def test_smallcaps(self):
        result = transform_text("smallcaps", "hello world")
        self.assertEqual(result, "ʜᴇʟʟᴏ ᴡᴏʀʟᴅ")
        self.assertEqual(transform_text("smallcaps", "q"), "\ua7af")

    def test_combining_styles(self):
        # Strike: each char followed by U+0336
        strike = transform_text("strike", "hi")
        self.assertEqual(strike, "h\u0336i\u0336")

        # Underline: each char followed by U+0332
        underline = transform_text("underline", "hi")
        self.assertEqual(underline, "h\u0332i\u0332")

    def test_all_declared_styles_exist(self):
        self.assertEqual(len(FONT_STYLES), 18)
        for style in FONT_STYLES:
            transformed = transform_text(style, "test")
            self.assertIsNotNone(transformed)
            self.assertGreater(len(transformed), 0)



class FakeContext:
    def __init__(self):
        self.sent_messages = []

    async def send(self, content, **kwargs):
        self.sent_messages.append((content, kwargs))
        return content


class TestFontCogCommand(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from cogs.font import FontCog
        self.cog = FontCog(bot=None)
        self.cog.font.cog = self.cog
        self.ctx = FakeContext()

    async def test_cmd_no_args_shows_styles(self):
        await self.cog.font(self.ctx)
        self.assertTrue(self.ctx.sent_messages[0][0].startswith("-# available styles:"))

    async def test_cmd_list_shows_styles(self):
        await self.cog.font(self.ctx, style="list")
        self.assertTrue(self.ctx.sent_messages[0][0].startswith("-# available styles:"))

    async def test_cmd_no_text_shows_usage(self):
        await self.cog.font(self.ctx, style="fullwidth")
        self.assertTrue(self.ctx.sent_messages[0][0].startswith("-# usage:"))

    async def test_cmd_unknown_style(self):
        await self.cog.font(self.ctx, style="notastyle", text="hello")
        self.assertTrue(self.ctx.sent_messages[0][0].startswith("-# unknown style."))

    async def test_cmd_text_too_long(self):
        await self.cog.font(self.ctx, style="fullwidth", text="a" * 2001)
        self.assertTrue(self.ctx.sent_messages[0][0].startswith("-# text too long"))

    async def test_cmd_successful_transformation(self):
        await self.cog.font(self.ctx, style="fullwidth", text="bla bla vla")
        sent_content, kwargs = self.ctx.sent_messages[0]
        self.assertEqual(sent_content, "ｂｌａ\u3000ｂｌａ\u3000ｖｌａ")


if __name__ == "__main__":
    unittest.main()

