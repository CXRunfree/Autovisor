import unittest

from modules.lesson_navigation import (
    FUSION_CATALOG,
    HIKE_CATALOG,
    WISDOM_CATALOG,
    catalog_candidates,
    has_class,
    is_lesson_active,
    parse_progress_value,
)


class LessonNavigationTests(unittest.TestCase):
    def test_current_wisdom_selectors_match_live_catalog(self):
        self.assertEqual(WISDOM_CATALOG.item, ".child-info.hasvideo")
        self.assertEqual(WISDOM_CATALOG.active, ".child-info.hasvideo.current")
        self.assertEqual(WISDOM_CATALOG.finish, ".child-check")
        self.assertEqual(WISDOM_CATALOG.progress_attribute, "aria-valuenow")

    def test_catalog_url_hints_only_change_detection_priority(self):
        self.assertIs(
            catalog_candidates("https://fusioncourseh5.zhihuishu.com/x")[0],
            FUSION_CATALOG,
        )
        self.assertEqual(
            catalog_candidates("https://hike.zhihuishu.com/x"),
            (HIKE_CATALOG,),
        )

    def test_progress_parser_clamps_and_rejects_non_finite_values(self):
        cases = {
            None: 0,
            "": 0,
            "69.9": 69,
            "100": 100,
            "101": 100,
            "-3": 0,
            "nan": 0,
            "inf": 0,
        }
        for value, expected in cases.items():
            with self.subTest(value=value):
                self.assertEqual(parse_progress_value(value), expected)

    def test_active_class_is_token_aware(self):
        self.assertTrue(has_class("child-info current cur hasvideo", "current"))
        self.assertFalse(has_class("child-info current-next", "current"))

    def test_fusion_catalog_covers_two_and_three_level_leaf_items(self):
        self.assertIn(".chapter-item:not(:has(.chapter-content-second))", FUSION_CATALOG.item)
        self.assertIn(".chapter-content-second", FUSION_CATALOG.item)
        self.assertIn(".chapter-item:not(:has(.chapter-content-second)).current", FUSION_CATALOG.active)
        self.assertIn(".chapter-content-second.current", FUSION_CATALOG.active)


class _FakeLocator:
    def __init__(self, cls: str, descendant_count: int = 0):
        self._cls = cls
        self._descendant_count = descendant_count

    async def get_attribute(self, name: str):
        return self._cls if name == "class" else None

    def locator(self, _selector: str):
        count_val = self._descendant_count

        class _Desc:
            async def count(self):
                return count_val

        return _Desc()


class LessonActiveAsyncTests(unittest.IsolatedAsyncioTestCase):
    async def test_is_lesson_active_accepts_self_or_descendant_current(self):
        self.assertTrue(await is_lesson_active(_FakeLocator("chapter-item current"), FUSION_CATALOG))
        self.assertTrue(await is_lesson_active(_FakeLocator("chapter-content-second current"), FUSION_CATALOG))
        self.assertTrue(await is_lesson_active(_FakeLocator("chapter-item", descendant_count=1), FUSION_CATALOG))
        self.assertFalse(await is_lesson_active(_FakeLocator("chapter-item", descendant_count=0), FUSION_CATALOG))


if __name__ == "__main__":
    unittest.main()
