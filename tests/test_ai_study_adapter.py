import asyncio
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from modules.ai_study_adapter import (
    RESOURCE_FINISH_SELECTOR,
    RESOURCE_ITEM_SELECTOR,
    RESOURCE_NAME_SELECTOR,
    RESOURCE_TAB_SELECTOR,
    RESOURCE_VIDEO_SELECTOR,
    _learn_ai_study_video,
    dismiss_ai_study_popups,
    run_ai_study_lesson,
)
from modules.lesson_navigation import AI_STUDY_CATALOG


class FakeLocator:
    def __init__(
        self,
        *,
        text: str = "",
        cls: str = "",
        data_id: str | None = None,
        children: dict[str, list["FakeLocator"]] | None = None,
        on_click=None,
    ):
        self.text = text
        self.cls = cls
        self.data_id = data_id
        self.children = children or {}
        self.on_click = on_click
        self.clicked = 0
        self.visible = True

    async def is_visible(self) -> bool:
        return self.visible

    @property
    def first(self):
        return self

    async def count(self) -> int:
        return 1

    async def all(self):
        return [self]

    async def text_content(self):
        return self.text

    async def get_attribute(self, name: str):
        if name == "class":
            return self.cls
        if name == "data":
            return self.data_id
        return None

    async def click(self, timeout=None, force=False):
        self.clicked += 1
        if self.on_click:
            self.on_click(self)

    def locator(self, selector: str):
        matched = self.children.get(selector, [])
        return FakeLocatorList(matched)


class FakeLocatorList:
    def __init__(self, items: list[FakeLocator]):
        self.items = items

    @property
    def first(self):
        return self.items[0] if self.items else EmptyLocator()

    async def count(self) -> int:
        return len(self.items)

    async def all(self):
        return list(self.items)


class EmptyLocator:
    async def count(self) -> int:
        return 0

    async def text_content(self):
        return None

    async def get_attribute(self, name: str):
        return None


def make_card(
    name: str,
    *,
    is_video: bool,
    done: bool = False,
    auto_done_on_click: bool = False,
    data_id: str | None = None,
):
    children = {
        RESOURCE_NAME_SELECTOR: [FakeLocator(text=name)],
        RESOURCE_VIDEO_SELECTOR: [FakeLocator()] if is_video else [],
        RESOURCE_FINISH_SELECTOR: [FakeLocator(text="已完成")] if done else [],
        "[data]": [FakeLocator(data_id=data_id)] if data_id else [],
    }

    def handle_click(card: FakeLocator):
        if "active" not in card.cls.split():
            card.cls = f"{card.cls} active".strip()
        if auto_done_on_click and not card.children[RESOURCE_FINISH_SELECTOR]:
            card.children[RESOURCE_FINISH_SELECTOR] = [FakeLocator(text="已完成")]

    return FakeLocator(cls="resources-item", children=children, on_click=handle_click)


class FakePage:
    def __init__(self, cards: list[FakeLocator], tabs: list[FakeLocator] | None = None):
        self.cards = cards
        self.tabs = tabs or [FakeLocator(text="必学资源", cls="tab-item active")]
        self.video_src = None
        self.paused_calls = 0
        self.on_pause_callback = None
        self.wait_for_selector = AsyncMock()
        self.wait_for_timeout = AsyncMock()
        self.wait_for_load_state = AsyncMock()

    def is_closed(self) -> bool:
        return False

    def locator(self, selector: str):
        if selector == RESOURCE_ITEM_SELECTOR:
            return FakeLocatorList(self.cards)
        if selector.startswith(f"{RESOURCE_ITEM_SELECTOR}:has([data="):
            for c in self.cards:
                data_nodes = c.children.get("[data]", [])
                if data_nodes and f'"{data_nodes[0].data_id}"' in selector:
                    return FakeLocatorList([c])
            return FakeLocatorList([])
        if selector == RESOURCE_TAB_SELECTOR:
            return FakeLocatorList(self.tabs)
        return FakeLocatorList([])

    async def evaluate(self, script: str, arg=None):
        if "v.pause()" in script:
            self.paused_calls += 1
            if self.on_pause_callback:
                self.on_pause_callback()
            return None
        if "v.ended || v.paused" in script:
            return False
        if "currentSrc" in script and "ended" in script:
            return {"src": self.video_src or "vid-new.mp4", "t": 0, "ended": False}
        return self.video_src


class AiStudyAdapterTests(unittest.IsolatedAsyncioTestCase):
    async def test_skips_completed_ppt_and_plays_multiple_videos_in_order(self):
        ppt = make_card("第3章.pptx", is_video=False, done=True, data_id="100")
        vid1 = make_card("3.3-1.mp4", is_video=True, done=False, data_id="101")
        vid2 = make_card("3.3-2.mp4", is_video=True, done=False, data_id="102")
        page = FakePage([ppt, vid1, vid2])
        lesson = FakeLocator(cls="clearfix video activeNode")
        config = SimpleNamespace(limitMaxTime=0)
        logger = Mock()
        playback_enabled = asyncio.Event()

        played = []

        async def fake_learn(pg, start_time, paused_before, card, les, cat, cfg, log, pb):
            self.assertTrue(pb.is_set())
            played.append(card.children[RESOURCE_NAME_SELECTOR][0].text)
            card.children[RESOURCE_FINISH_SELECTOR] = [FakeLocator(text="已完成")]
            pg.video_src = f"https://video/{len(played)}.mp4"
            return 0.0, True, False

        with (
            patch("modules.ai_study_adapter._learn_ai_study_video", side_effect=fake_learn),
            patch("modules.ai_study_adapter.lesson_progress", AsyncMock(return_value=33)),
            patch(
                "modules.ai_study_adapter.wait_for_lesson_completion",
                AsyncMock(return_value=True),
            ),
        ):
            paused, completed, reached_limit = await run_ai_study_lesson(
                page,
                time.time(),
                0.0,
                lesson,
                AI_STUDY_CATALOG,
                config,
                logger,
                playback_enabled,
                learning=True,
            )

        self.assertEqual(paused, 0.0)
        self.assertTrue(completed)
        self.assertFalse(reached_limit)
        self.assertEqual(ppt.clicked, 0)
        self.assertEqual(played, ["3.3-1.mp4", "3.3-2.mp4"])
        self.assertFalse(playback_enabled.is_set())

    async def test_clicks_unfinished_ppt_then_plays_video(self):
        ppt = make_card(
            "第2章.pptx", is_video=False, done=False, auto_done_on_click=True, data_id="200"
        )
        vid = make_card("2.7.mp4", is_video=True, done=False, data_id="201")
        page = FakePage([ppt, vid])
        lesson = FakeLocator(cls="clearfix video activeNode")
        config = SimpleNamespace(limitMaxTime=0)
        logger = Mock()
        playback_enabled = asyncio.Event()

        async def fake_learn(pg, start_time, paused_before, card, les, cat, cfg, log, pb):
            card.children[RESOURCE_FINISH_SELECTOR] = [FakeLocator(text="已完成")]
            return 1.5, True, False

        with (
            patch("modules.ai_study_adapter._learn_ai_study_video", side_effect=fake_learn),
            patch("modules.ai_study_adapter.lesson_progress", AsyncMock(return_value=50)),
            patch(
                "modules.ai_study_adapter.has_visible_verification",
                AsyncMock(return_value=False),
            ),
            patch(
                "modules.ai_study_adapter.wait_for_lesson_completion",
                AsyncMock(return_value=True),
            ),
        ):
            paused, completed, reached_limit = await run_ai_study_lesson(
                page,
                time.time(),
                0.0,
                lesson,
                AI_STUDY_CATALOG,
                config,
                logger,
                playback_enabled,
                learning=True,
            )

        self.assertEqual(ppt.clicked, 1)
        self.assertEqual(vid.clicked, 1)
        self.assertEqual(paused, 1.5)
        self.assertTrue(completed)
        self.assertFalse(reached_limit)

    async def test_video_end_triggers_pause_flush_and_confirms_completion(self):
        vid = make_card("2.6.mp4", is_video=True, done=False, data_id="301")
        page = FakePage([vid])

        def mark_done_on_pause():
            vid.children[RESOURCE_FINISH_SELECTOR] = [FakeLocator(text="已完成")]

        page.on_pause_callback = mark_done_on_pause
        lesson = FakeLocator(cls="clearfix video activeNode")
        config = SimpleNamespace(limitMaxTime=0)
        logger = Mock()
        playback_enabled = asyncio.Event()
        playback_enabled.set()

        with (
            patch(
                "modules.ai_study_adapter._wait_for_duration",
                AsyncMock(return_value=(100.0, 0.0)),
            ),
            patch(
                "modules.ai_study_adapter.has_visible_verification",
                AsyncMock(return_value=False),
            ),
            patch(
                "modules.ai_study_adapter.has_visible_element",
                AsyncMock(return_value=False),
            ),
            patch(
                "modules.ai_study_adapter.FusionAdapter.skip_ai_exercise",
                AsyncMock(return_value=False),
            ),
            patch("modules.ai_study_adapter.lesson_progress", AsyncMock(return_value=50)),
            patch("modules.ai_study_adapter.get_video_attr", AsyncMock(return_value=99.5)),
            patch("modules.ai_study_adapter.show_course_progress"),
            patch("modules.ai_study_adapter.asyncio.sleep", AsyncMock()),
        ):
            _, completed, reached_limit = await _learn_ai_study_video(
                page,
                time.time(),
                0.0,
                vid,
                lesson,
                AI_STUDY_CATALOG,
                config,
                logger,
                playback_enabled,
            )

        self.assertTrue(completed)
        self.assertFalse(reached_limit)
        self.assertGreaterEqual(page.paused_calls, 1)
        self.assertFalse(playback_enabled.is_set())

    async def test_missing_video_recovers_by_returning_to_lesson_and_confirming(self):
        vid = make_card("2.6.mp4", is_video=True, done=False, data_id="401")
        page = FakePage([vid])
        # Simulate page having navigated away from lesson (lost activeNode)
        lesson = FakeLocator(cls="clearfix video")

        def restore_lesson(les: FakeLocator):
            les.cls = "clearfix video activeNode"
            vid.children[RESOURCE_FINISH_SELECTOR] = [FakeLocator(text="已完成")]

        lesson.on_click = restore_lesson
        config = SimpleNamespace(limitMaxTime=0)
        logger = Mock()
        playback_enabled = asyncio.Event()
        playback_enabled.set()

        with (
            patch("modules.ai_study_adapter.MISSING_VIDEO_RECOVERY_SECONDS", 0.0),
            patch(
                "modules.ai_study_adapter._wait_for_duration",
                AsyncMock(return_value=(757.0, 0.0)),
            ),
            patch(
                "modules.ai_study_adapter.has_visible_verification",
                AsyncMock(return_value=False),
            ),
            patch(
                "modules.ai_study_adapter.has_visible_element",
                AsyncMock(return_value=False),
            ),
            patch(
                "modules.ai_study_adapter.FusionAdapter.skip_ai_exercise",
                AsyncMock(return_value=False),
            ),
            patch("modules.ai_study_adapter.lesson_progress", AsyncMock(return_value=50)),
            patch("modules.ai_study_adapter.get_video_attr", AsyncMock(return_value=None)),
            patch("modules.ai_study_adapter.asyncio.sleep", AsyncMock()),
        ):
            _, completed, reached_limit = await _learn_ai_study_video(
                page,
                time.time(),
                0.0,
                vid,
                lesson,
                AI_STUDY_CATALOG,
                config,
                logger,
                playback_enabled,
            )

        self.assertTrue(completed)
        self.assertFalse(reached_limit)
        self.assertEqual(lesson.clicked, 1)

    async def test_video_opening_at_end_replays_from_start_and_confirms_on_flush(self):
        vid = make_card("3.4.mp4", is_video=True, done=False, data_id="601")
        page = FakePage([vid])
        seeks = []
        times = iter([1045.5, 65.0])

        orig_eval = page.evaluate

        async def eval_with_seek(script: str, arg=None):
            if "video.currentTime = time" in script:
                seeks.append(arg)
                return None
            return await orig_eval(script, arg)

        page.evaluate = eval_with_seek
        lesson = FakeLocator(cls="clearfix video activeNode")
        config = SimpleNamespace(limitMaxTime=0)
        logger = Mock()
        playback_enabled = asyncio.Event()
        playback_enabled.set()

        async def fake_flush_briefly(pg, card, les, cat, pb):
            card.children[RESOURCE_FINISH_SELECTOR] = [FakeLocator(text="已完成")]
            return True

        with (
            patch("modules.ai_study_adapter.REPLAY_FLUSH_INTERVAL_SECONDS", 0.0),
            patch(
                "modules.ai_study_adapter._wait_for_duration",
                AsyncMock(return_value=(1045.5, 0.0)),
            ),
            patch(
                "modules.ai_study_adapter._flush_end_report_and_wait",
                AsyncMock(return_value=False),
            ),
            patch(
                "modules.ai_study_adapter._flush_progress_briefly",
                side_effect=fake_flush_briefly,
            ),
            patch(
                "modules.ai_study_adapter.has_visible_verification",
                AsyncMock(return_value=False),
            ),
            patch(
                "modules.ai_study_adapter.has_visible_element",
                AsyncMock(return_value=False),
            ),
            patch(
                "modules.ai_study_adapter.FusionAdapter.skip_ai_exercise",
                AsyncMock(return_value=False),
            ),
            patch("modules.ai_study_adapter.lesson_progress", AsyncMock(return_value=50)),
            patch(
                "modules.ai_study_adapter.get_video_attr",
                AsyncMock(side_effect=lambda *a, **k: next(times)),
            ),
            patch("modules.ai_study_adapter.show_course_progress"),
            patch("modules.ai_study_adapter.asyncio.sleep", AsyncMock()),
        ):
            _, completed, reached_limit = await _learn_ai_study_video(
                page,
                time.time(),
                0.0,
                vid,
                lesson,
                AI_STUDY_CATALOG,
                config,
                logger,
                playback_enabled,
            )

        self.assertTrue(completed)
        self.assertFalse(reached_limit)
        self.assertEqual(seeks, [0.0])

    async def test_dismiss_ai_study_popups_prefers_close_btn_and_skips_unsafe_primary(self):
        wxts_wrapper = None

        def hide_wrapper(_):
            wxts_wrapper.visible = False

        close_btn = FakeLocator(cls="el-dialog__headerbtn", on_click=hide_wrapper)
        unsafe_primary = FakeLocator(text="查看异常", cls="btn primary")
        wxts_wrapper = FakeLocator(
            cls="el-dialog__wrapper wxtsPop",
            children={
                ".el-dialog__headerbtn": [close_btn],
                ".btn.primary": [unsafe_primary],
            },
        )
        unsafe_only_btn = FakeLocator(text="查看异常", cls="btn primary")
        unsafe_wrapper = FakeLocator(
            cls="el-dialog__wrapper courseRemind",
            children={
                ".el-dialog__headerbtn": [],
                ".btn.primary": [unsafe_only_btn],
            },
        )

        class PopupPage(FakePage):
            def locator(self, selector: str):
                if selector == ".el-dialog__wrapper.wxtsPop":
                    return FakeLocatorList([wxts_wrapper])
                if selector == ".el-dialog__wrapper.courseRemind":
                    return FakeLocatorList([unsafe_wrapper])
                return super().locator(selector)

        page = PopupPage([])
        logger = Mock()
        dismissed = await dismiss_ai_study_popups(page, logger)

        self.assertTrue(dismissed)
        self.assertEqual(close_btn.clicked, 1)
        self.assertEqual(unsafe_primary.clicked, 0)
        self.assertEqual(unsafe_only_btn.clicked, 0)

    async def test_dismiss_ai_study_popups_handles_refresh_popup(self):
        refresh_btn = FakeLocator(text="点击刷新", cls="btn primary")
        wxts_wrapper = FakeLocator(
            text="因网络连接问题，导致学习进度提交失败，请刷新页面后再学习。点击刷新",
            cls="el-dialog__wrapper wxtsPop",
            children={
                ".el-dialog__headerbtn": [],
                ".btn.primary": [refresh_btn],
            },
        )

        class RefreshPopupPage(FakePage):
            def locator(self, selector: str):
                if selector == ".el-dialog__wrapper.wxtsPop":
                    return FakeLocatorList([wxts_wrapper])
                return super().locator(selector)

        page = RefreshPopupPage([])
        logger = Mock()
        dismissed = await dismiss_ai_study_popups(page, logger)

        self.assertTrue(dismissed)
        self.assertEqual(refresh_btn.clicked, 1)
        page.wait_for_selector.assert_awaited()

    async def test_returns_time_limit_when_reached_during_video(self):
        vid1 = make_card("1.mp4", is_video=True, done=False, data_id="501")
        vid2 = make_card("2.mp4", is_video=True, done=False, data_id="502")
        page = FakePage([vid1, vid2])
        lesson = FakeLocator(cls="clearfix video activeNode")
        config = SimpleNamespace(limitMaxTime=30)
        logger = Mock()
        playback_enabled = asyncio.Event()

        with (
            patch(
                "modules.ai_study_adapter._learn_ai_study_video",
                AsyncMock(return_value=(2.0, False, True)),
            ),
            patch("modules.ai_study_adapter.lesson_progress", AsyncMock(return_value=0)),
        ):
            paused, completed, reached_limit = await run_ai_study_lesson(
                page,
                time.time(),
                0.0,
                lesson,
                AI_STUDY_CATALOG,
                config,
                logger,
                playback_enabled,
                learning=True,
            )

        self.assertEqual(paused, 2.0)
        self.assertFalse(completed)
        self.assertTrue(reached_limit)
        self.assertEqual(vid2.clicked, 0)


if __name__ == "__main__":
    unittest.main()
