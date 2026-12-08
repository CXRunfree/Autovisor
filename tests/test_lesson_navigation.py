import unittest

from modules.lesson_navigation import (
    AI_STUDY_CATALOG,
    FUSION_CATALOG,
    HIKE_CATALOG,
    LEGACY_CATALOG,
    WISDOM_CATALOG,
    catalog_candidates,
    has_class,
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
        self.assertIs(
            catalog_candidates(
                "https://fusioncourseh5.zhihuishu.com/stuStudy/aiStudy?darkMode=1&recruitAndCourseId=abc"
            )[0],
            AI_STUDY_CATALOG,
        )
        self.assertLess(
            catalog_candidates("https://fusioncourseh5.zhihuishu.com/x").index(
                AI_STUDY_CATALOG
            ),
            catalog_candidates("https://fusioncourseh5.zhihuishu.com/x").index(
                LEGACY_CATALOG
            ),
        )
        self.assertEqual(
            catalog_candidates("https://hike.zhihuishu.com/x"),
            (HIKE_CATALOG,),
        )

    def test_ai_study_selectors_exclude_forbid_click_and_use_active_node(self):
        self.assertIn(":not(.forbidClick)", AI_STUDY_CATALOG.item)
        self.assertIn(":has(.resource-box)", AI_STUDY_CATALOG.item)
        self.assertEqual(AI_STUDY_CATALOG.active_class, "activeNode")
        self.assertEqual(AI_STUDY_CATALOG.finish, ".isFinish")
        self.assertEqual(AI_STUDY_CATALOG.progress_attribute, "aria-valuenow")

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


if __name__ == "__main__":
    unittest.main()
