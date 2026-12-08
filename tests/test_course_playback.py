import unittest
from unittest.mock import AsyncMock, patch

from modules.course_playback import learn_lesson, review_lesson
from modules.lesson_navigation import WISDOM_CATALOG


class _Config:
    limitMaxTime = 0


class _Logger:
    def warn(self, *_args, **_kwargs):
        pass

    def debug(self, *_args, **_kwargs):
        pass

    def event(self, *_args, **_kwargs):
        pass

    def debug_throttled(self, *_args, **_kwargs):
        pass


class _FakePage:
    async def wait_for_timeout(self, _ms):
        pass

    async def evaluate(self, *_args, **_kwargs):
        pass


class CoursePlaybackTests(unittest.IsolatedAsyncioTestCase):
    @patch(
        "modules.course_playback._wait_for_duration",
        new_callable=AsyncMock,
        return_value=(None, 7.5),
    )
    async def test_invalid_metadata_fails_learning_with_three_part_result(self, _wait):
        result = await learn_lesson(
            object(), 0, 0, object(), WISDOM_CATALOG, _Config(), _Logger()
        )
        self.assertEqual(result, (7.5, False, False))

    @patch(
        "modules.course_playback._wait_for_duration",
        new_callable=AsyncMock,
        return_value=(None, 7.5),
    )
    async def test_invalid_metadata_fails_review_with_three_part_result(self, _wait):
        result = await review_lesson(object(), 0, 0, _Config(), _Logger())
        self.assertEqual(result, (7.5, False, False))

    @patch("modules.course_playback.show_course_progress")
    @patch("modules.course_playback.has_visible_element", new_callable=AsyncMock, return_value=False)
    @patch("modules.course_playback.has_visible_verification", new_callable=AsyncMock, return_value=False)
    @patch("modules.course_playback.lesson_progress", new_callable=AsyncMock, side_effect=[99, 100])
    @patch(
        "modules.course_playback.get_video_attr",
        new_callable=AsyncMock,
        side_effect=[960.2, 960.0],
    )
    @patch(
        "modules.course_playback._wait_for_duration",
        new_callable=AsyncMock,
        return_value=(1055.4, 0.0),
    )
    async def test_learn_lesson_refreshes_stale_duration_and_completes(
        self, _wait, _attr, _prog, _verify, _topic, _show
    ):
        _paused, completed, reached_limit = await learn_lesson(
            _FakePage(), 10**12, 0, object(), WISDOM_CATALOG, _Config(), _Logger()
        )
        self.assertTrue(completed)
        self.assertFalse(reached_limit)
        self.assertEqual(_prog.await_count, 2)

    @patch("modules.course_playback.show_course_progress")
    @patch("modules.course_playback.run_on", new_callable=AsyncMock)
    @patch("modules.course_playback.has_visible_element", new_callable=AsyncMock, return_value=False)
    @patch("modules.course_playback.has_visible_verification", new_callable=AsyncMock, return_value=False)
    @patch(
        "modules.course_playback.get_video_attr",
        new_callable=AsyncMock,
        side_effect=[960.2, 960.0, 960.2, 960.0],
    )
    @patch(
        "modules.course_playback._wait_for_duration",
        new_callable=AsyncMock,
        return_value=(1055.4, 0.0),
    )
    async def test_review_lesson_refreshes_stale_duration_before_end_check(
        self, _wait, _attr, _verify, _topic, _run_on, _show
    ):
        _paused, completed, reached_limit = await review_lesson(
            _FakePage(), 10**12, 0, _Config(), _Logger()
        )
        self.assertTrue(completed)
        self.assertFalse(reached_limit)
        self.assertEqual(_attr.await_count, 4)


if __name__ == "__main__":
    unittest.main()
