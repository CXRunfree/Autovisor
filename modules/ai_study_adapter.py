# encoding=utf-8
"""智慧树 fusioncourseh5/stuStudy/aiStudy 新版 AI 知识点学习页适配层。

页面结构与上报特点:
- 目录中, 章节标题为 ``li.clearfix.video.forbidClick``,
  可学习的知识点为 ``li.clearfix.video:not(.forbidClick):has(.resource-box)``,
  选中态类名为 ``activeNode``, 完成图标为 ``.isFinish``。
- 每个知识点下方 ``.resource-warp`` 的「必学资源」列表 (``.resources-item``)
  可包含 1~N 个资源 (PPT/文档 + 1 个或多个视频), 资源卡片带有稳定属性
  ``[data="<resourcesFileId>"]``, 完成后挂载 ``.isFinsh`` (兼容 ``.isFinish``)。
- 平台前端 ``onComplete`` 为空, 视频进度每 300s 或在 ``onPause`` 时调用
  ``saveUserStudyProcess(1)`` 上报; 播到末尾时需确保触发一次 pause 以立即上报。
"""
import asyncio
import time

from playwright.async_api import Locator, Page, TimeoutError
from playwright._impl._errors import TargetClosedError

from modules.course_playback import (
    METADATA_TIMEOUT_SECONDS,
    STALL_TIMEOUT_SECONDS,
    _wait_for_duration,
    _wait_for_topic_hidden,
    elapsed_minutes,
    review_lesson,
)
from modules.fusion_adapter import FusionAdapter
from modules.lesson_navigation import (
    CatalogSelectors,
    has_class,
    lesson_progress,
    wait_for_lesson_active,
    wait_for_lesson_completion,
)
from modules.progress import show_course_progress
from modules.tasks import (
    has_visible_element,
    has_visible_verification,
    wait_until_verification_hidden,
)
from modules.utils import get_video_attr
from modules.video_state import has_valid_duration, tail_retry_time, video_at_end

RESOURCE_ITEM_SELECTOR = ".resource-warp .resources-list .resources-item"
RESOURCE_TAB_SELECTOR = ".resource-warp .resource-tab .tab-item"
RESOURCE_FINISH_SELECTOR = ".isFinsh, .isFinish"
RESOURCE_VIDEO_SELECTOR = ".file-video"
RESOURCE_NAME_SELECTOR = ".file-name"
POPUP_DIALOG_SELECTORS = (
    ".el-dialog__wrapper.wxtsPop",
    ".el-dialog__wrapper.courseRemind",
)
SAFE_POPUP_CONFIRM_TEXTS = ("我知道了", "确定", "知道了", "继续学习", "关闭")
REFRESH_POPUP_TEXTS = ("点击刷新", "刷新页面", "重新加载")
CATALOG_RELOAD_SELECTOR = "li.clearfix.video:not(.forbidClick):has(.resource-box)"

RESOURCE_CLICK_TIMEOUT_MS = 10_000
RESOURCE_LIST_TIMEOUT_MS = 10_000
DOC_COMPLETE_TIMEOUT_SECONDS = 10.0
VIDEO_SWITCH_TIMEOUT_SECONDS = 8.0
END_REPORT_WAIT_SECONDS = 8.0
MISSING_VIDEO_RECOVERY_SECONDS = 3.0
MAX_VIDEO_RECOVERIES = 3
REPLAY_FLUSH_INTERVAL_SECONDS = 60.0
REPLAY_FLUSH_WAIT_SECONDS = 3.0
FIRST_RETRY_BACK_SECONDS = 30.0

AI_STUDY_RESOURCE_CATALOG = CatalogSelectors(
    name="ai_study",
    item=RESOURCE_ITEM_SELECTOR,
    active=f"{RESOURCE_ITEM_SELECTOR}.active",
    finish=RESOURCE_FINISH_SELECTOR,
    title=RESOURCE_NAME_SELECTOR,
    active_class="active",
    progress=None,
)


async def dismiss_ai_study_popups(page: Page, logger=None) -> bool:
    """关闭 aiStudy 页面可能遮挡点击的温馨提示 / 课程提醒弹窗(.wxtsPop / .courseRemind)。

    - 若弹窗按钮为「点击刷新」(网络提交失败提示, tiptype="1"), 点击刷新并等待目录重新就绪;
    - 否则优先点击右上角关闭按钮(.el-dialog__headerbtn), 避免误点"查看异常"等跳转按钮。
    """
    dismissed = False
    for wrapper_selector in POPUP_DIALOG_SELECTORS:
        try:
            wrappers = await page.locator(wrapper_selector).all()
        except TargetClosedError:
            raise
        except Exception:
            continue

        for wrapper in wrappers:
            try:
                if not await wrapper.is_visible():
                    continue
                popup_text = " ".join(((await wrapper.text_content()) or "").split())
                primary_btn = wrapper.locator(".btn.primary").first
                primary_text = ""
                primary_visible = False
                if await primary_btn.count() > 0 and await primary_btn.is_visible():
                    primary_visible = True
                    primary_text = " ".join(((await primary_btn.text_content()) or "").split())

                # 网络提交失败弹窗("点击刷新"): 刷新页面并等待目录重新挂载
                if primary_visible and any(kw in primary_text for kw in REFRESH_POPUP_TEXTS):
                    if logger is not None:
                        logger.warn(
                            f"检测到页面刷新提示弹窗({primary_text}), 正在刷新并等待目录恢复...",
                            shift=True,
                        )
                        logger.event(
                            "弹窗触发刷新",
                            选择器=wrapper_selector,
                            按钮=primary_text,
                            内容=popup_text[:120],
                        )
                    await primary_btn.click(timeout=3_000)
                    try:
                        await page.wait_for_load_state("domcontentloaded", timeout=20_000)
                    except Exception:
                        pass
                    try:
                        await page.wait_for_selector(
                            CATALOG_RELOAD_SELECTOR, state="attached", timeout=25_000
                        )
                    except Exception:
                        pass
                    await page.wait_for_timeout(1500)
                    return True

                action_done = False
                close_btn = wrapper.locator(".el-dialog__headerbtn").first
                if await close_btn.count() > 0 and await close_btn.is_visible():
                    try:
                        await close_btn.click(timeout=2_000)
                    except Exception:
                        await close_btn.click(timeout=2_000, force=True)
                    await page.wait_for_timeout(300)
                    action_done = not await wrapper.is_visible()

                if not action_done and primary_visible and any(
                    safe in primary_text for safe in SAFE_POPUP_CONFIRM_TEXTS
                ):
                    await primary_btn.click(timeout=2_000)
                    await page.wait_for_timeout(300)
                    action_done = True

                if action_done:
                    dismissed = True
                    if logger is not None:
                        logger.info(f"已关闭页面提示弹窗({wrapper_selector}).")
                        logger.event(
                            "关闭提示弹窗",
                            选择器=wrapper_selector,
                            按钮=primary_text or "关闭图标",
                            内容=popup_text[:120],
                        )
                elif logger is not None:
                    logger.warn(
                        f"检测到未自动关闭的弹窗({wrapper_selector}): {popup_text[:120]}",
                        shift=True,
                    )
            except TargetClosedError:
                raise
            except Exception as exc:
                if logger is not None:
                    logger.debug(f"处理弹窗 {wrapper_selector} 时跳过异常: {exc}")
                continue
    return dismissed


async def ensure_required_tab(page: Page) -> None:
    """确保当前停留在「必学资源」标签页。"""
    tabs = await page.locator(RESOURCE_TAB_SELECTOR).all()
    for tab in tabs:
        text = " ".join(((await tab.text_content()) or "").split())
        if "必学资源" not in text:
            continue
        cls = (await tab.get_attribute("class")) or ""
        if "active" not in cls.split():
            await tab.click(timeout=RESOURCE_CLICK_TIMEOUT_MS)
            await page.wait_for_timeout(400)
        return


async def resource_is_complete(card: Locator) -> bool:
    return await card.locator(RESOURCE_FINISH_SELECTOR).count() > 0


async def resource_is_video(card: Locator) -> bool:
    return await card.locator(RESOURCE_VIDEO_SELECTOR).count() > 0


async def get_resource_name(card: Locator, fallback: str) -> str:
    name_el = card.locator(RESOURCE_NAME_SELECTOR).first
    if await name_el.count() > 0:
        text = " ".join(((await name_el.text_content()) or "").split())
        if text:
            return text
    return fallback


async def get_stable_resource_card(page: Page, card: Locator) -> Locator:
    """优先按平台资源的稳定 data ID 定位卡片, 防止列表刷新后下标错位。"""
    try:
        data_el = card.locator("[data]").first
        if await data_el.count() > 0:
            data_id = await data_el.get_attribute("data")
            if data_id:
                escaped = data_id.replace("\\", "\\\\").replace('"', '\\"')
                return page.locator(
                    f'{RESOURCE_ITEM_SELECTOR}:has([data="{escaped}"])'
                ).first
    except Exception:
        pass
    return card


async def _current_video_src(page: Page) -> str | None:
    try:
        return await page.evaluate(
            "() => { const v = document.querySelector('video'); "
            "return v ? (v.currentSrc || v.src || '') : null; }"
        )
    except Exception:
        return None


async def _wait_for_video_ready(
    page: Page,
    previous_src: str | None,
    timeout_seconds: float = VIDEO_SWITCH_TIMEOUT_SECONDS,
) -> bool:
    try:
        await page.wait_for_selector("video", state="attached", timeout=10_000)
    except TimeoutError:
        return False

    if not previous_src:
        return True

    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline and not page.is_closed():
        state = await page.evaluate(
            "() => { const v = document.querySelector('video'); "
            "return v ? { src: v.currentSrc || v.src || '', t: v.currentTime || 0, ended: !!v.ended } : null; }"
        )
        if state:
            if state["src"] and state["src"] != previous_src:
                return True
            if not state["ended"] and state["t"] < 2:
                return True
        await asyncio.sleep(0.25)
    return True


async def _wait_for_doc_resource_complete(
    page: Page, card: Locator, timeout_seconds: float = DOC_COMPLETE_TIMEOUT_SECONDS
) -> tuple[float, bool]:
    """点击非视频必学资源(PPT/文档等)后, 等待平台标记已完成。"""
    deadline = time.monotonic() + timeout_seconds
    paused_time = 0.0
    while time.monotonic() < deadline and not page.is_closed():
        if await has_visible_verification(page):
            wait_start = time.time()
            await wait_until_verification_hidden(page)
            waited = time.time() - wait_start
            paused_time += waited
            deadline += waited
            continue
        if await resource_is_complete(card):
            return paused_time, True
        await asyncio.sleep(0.5)
    return paused_time, await resource_is_complete(card)


async def _is_video_or_lesson_complete(
    card: Locator, lesson: Locator, catalog: CatalogSelectors
) -> bool:
    if await resource_is_complete(card):
        return True
    return await lesson_progress(lesson, catalog) >= 100


async def _flush_end_report_and_wait(
    page: Page,
    card: Locator,
    lesson: Locator,
    catalog: CatalogSelectors,
    playback_enabled,
    timeout_seconds: float = END_REPORT_WAIT_SECONDS,
) -> bool:
    """aiStudy 的 onComplete 为空, 在 onPause 才调用 saveUserStudyProcess(1)。

    播到末尾时先暂停后台自动续播, 触发一次 video.pause() 促使平台上报, 再轮询完成态。
    """
    playback_enabled.clear()
    # 给播放器最多 2.5s 自然走到 ended, 若仍在播则显式 pause 触发 onPause 上报
    end_deadline = time.monotonic() + 2.5
    while time.monotonic() < end_deadline and not page.is_closed():
        if await _is_video_or_lesson_complete(card, lesson, catalog):
            return True
        try:
            ended_or_paused = await page.evaluate(
                "() => { const v = document.querySelector('video'); "
                "return !v || v.ended || v.paused; }"
            )
            if ended_or_paused:
                break
        except Exception:
            break
        await asyncio.sleep(0.25)

    try:
        await page.evaluate(
            """() => {
                const v = document.querySelector('video');
                if (v && !v.paused) v.pause();
            }"""
        )
    except Exception:
        pass

    report_deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < report_deadline and not page.is_closed():
        if await _is_video_or_lesson_complete(card, lesson, catalog):
            return True
        await asyncio.sleep(0.5)
    return await _is_video_or_lesson_complete(card, lesson, catalog)


async def _seek_and_play(page: Page, target_time: float, playback_enabled) -> None:
    await page.evaluate(
        """time => {
            const video = document.querySelector('video');
            if (!video) return;
            video.currentTime = time;
            video.play().catch(() => {});
        }""",
        target_time,
    )
    playback_enabled.set()


async def _flush_progress_briefly(
    page: Page,
    card: Locator,
    lesson: Locator,
    catalog: CatalogSelectors,
    playback_enabled,
) -> bool:
    """回放补时长期间定期短暂 pause 触发 onPause 上报, 达标后可提前结束补播。"""
    playback_enabled.clear()
    try:
        await page.evaluate(
            """() => {
                const v = document.querySelector('video');
                if (v && !v.paused) v.pause();
            }"""
        )
    except Exception:
        pass

    deadline = time.monotonic() + REPLAY_FLUSH_WAIT_SECONDS
    while time.monotonic() < deadline and not page.is_closed():
        if await _is_video_or_lesson_complete(card, lesson, catalog):
            return True
        await asyncio.sleep(0.5)

    try:
        await page.evaluate(
            """() => {
                const v = document.querySelector('video');
                if (v && v.paused && !v.ended) v.play().catch(() => {});
            }"""
        )
    except Exception:
        pass
    playback_enabled.set()
    return False


async def _learn_ai_study_video(
    page: Page,
    start_time: float,
    paused_before: float,
    card: Locator,
    lesson: Locator,
    catalog: CatalogSelectors,
    config,
    logger,
    playback_enabled,
) -> tuple[float, bool, bool]:
    """监控 aiStudy 单条视频必学资源的播放与上报。"""
    total_time, paused_time = await _wait_for_duration(page)
    if not has_valid_duration(total_time):
        logger.warn("视频元数据加载超时,停止当前视频资源.", shift=True)
        logger.event(
            "视频元数据",
            结果="超时",
            等待上限=f"{METADATA_TIMEOUT_SECONDS}s",
            暂停=f"{paused_time:.1f}s",
        )
        return paused_time, False, False

    logger.event("视频元数据", 时长=f"{total_time:.1f}s", 暂停=f"{paused_time:.1f}s")
    retry_count = 0
    recovery_count = 0
    last_video_time = -1.0
    last_activity = time.monotonic()
    missing_video_since: float | None = None
    has_played_in_session = False
    in_replay_mode = False
    last_replay_flush = time.monotonic()

    while True:
        try:
            if await has_visible_verification(page):
                wait_start = time.time()
                await wait_until_verification_hidden(page)
                paused_time += time.time() - wait_start
                logger.event(
                    "安全验证等待",
                    模块="ai_study视频",
                    耗时=f"{time.time() - wait_start:.1f}s",
                )
                retry_count = 0
                missing_video_since = None
                last_activity = time.monotonic()
                continue

            if await has_visible_element(page, (".topic-title",)):
                waited = await _wait_for_topic_hidden(page)
                paused_time += waited
                logger.event("课中弹题等待", 模块="ai_study视频", 耗时=f"{waited:.1f}s")
                retry_count = 0
                missing_video_since = None
                last_activity = time.monotonic()
                continue

            if await FusionAdapter.skip_ai_exercise(page):
                retry_count = 0
                missing_video_since = None
                last_activity = time.monotonic()
                continue

            if await dismiss_ai_study_popups(page, logger):
                last_activity = time.monotonic()
                continue

            if 0 < config.limitMaxTime <= elapsed_minutes(
                start_time, paused_before + paused_time
            ):
                return paused_time, False, True

            if await _is_video_or_lesson_complete(card, lesson, catalog):
                logger.event("视频资源完成", 暂停=f"{paused_time:.1f}s")
                return paused_time, True, False

            current_time = await get_video_attr(page, "currentTime")
            if isinstance(current_time, (int, float)):
                missing_video_since = None
                if not video_at_end(current_time, total_time):
                    has_played_in_session = True
                if current_time > last_video_time + 0.25:
                    last_video_time = current_time
                    last_activity = time.monotonic()
            else:
                now = time.monotonic()
                if missing_video_since is None:
                    missing_video_since = now
                elif now - missing_video_since >= MISSING_VIDEO_RECOVERY_SECONDS:
                    if await _is_video_or_lesson_complete(card, lesson, catalog):
                        logger.event("视频资源完成", 方式="页面切换后确认", 暂停=f"{paused_time:.1f}s")
                        return paused_time, True, False
                    if recovery_count < MAX_VIDEO_RECOVERIES:
                        recovery_count += 1
                        lesson_cls = await lesson.get_attribute("class")
                        if not has_class(lesson_cls, catalog.active_class):
                            logger.warn(
                                "检测到页面已离开当前知识点, 正在回到该知识点核实完成状态...",
                                shift=True,
                            )
                            playback_enabled.clear()
                            await lesson.click(timeout=RESOURCE_CLICK_TIMEOUT_MS)
                            await wait_for_lesson_active(lesson, catalog, timeout_ms=5_000)
                            await ensure_required_tab(page)
                            await page.wait_for_timeout(1500)
                            if await _is_video_or_lesson_complete(card, lesson, catalog):
                                logger.event("视频资源完成", 方式="回切知识点后确认")
                                return paused_time, True, False
                        if await card.count() > 0:
                            logger.warn(
                                f"视频元素消失, 尝试重新选中当前视频卡片(第 {recovery_count} 次)...",
                                shift=True,
                            )
                            playback_enabled.clear()
                            await card.click(timeout=RESOURCE_CLICK_TIMEOUT_MS)
                            await wait_for_lesson_active(
                                card, AI_STUDY_RESOURCE_CATALOG, timeout_ms=5_000
                            )
                            if await _wait_for_video_ready(page, None):
                                playback_enabled.set()
                        missing_video_since = None
                        last_activity = time.monotonic()
                        continue

            logger.event(
                "播放状态",
                interval=60,
                已学=f"{elapsed_minutes(start_time, paused_before + paused_time):.1f}min",
                播放器=(
                    f"{current_time:.0f}s"
                    if isinstance(current_time, (int, float))
                    else "未知"
                ),
                总时长=f"{total_time:.0f}s",
                重试次数=retry_count,
            )

            if time.monotonic() - last_activity >= STALL_TIMEOUT_SECONDS:
                logger.warn("视频连续 120 秒未推进,停止当前视频资源.", shift=True)
                return paused_time, False, False

            if (
                in_replay_mode
                and isinstance(current_time, (int, float))
                and not video_at_end(current_time, total_time)
                and time.monotonic() - last_replay_flush >= REPLAY_FLUSH_INTERVAL_SECONDS
            ):
                last_replay_flush = time.monotonic()
                if await _flush_progress_briefly(
                    page, card, lesson, catalog, playback_enabled
                ):
                    logger.event("视频资源完成", 方式="补播定期上报确认", 暂停=f"{paused_time:.1f}s")
                    return paused_time, True, False
                last_activity = time.monotonic()
                continue

            if isinstance(current_time, (int, float)) and video_at_end(
                current_time, total_time
            ):
                confirmed = await _flush_end_report_and_wait(
                    page, card, lesson, catalog, playback_enabled
                )
                if confirmed:
                    logger.event("视频资源完成", 方式="末尾触发上报", 暂停=f"{paused_time:.1f}s")
                    return paused_time, True, False
                if await has_visible_verification(page):
                    continue
                if not has_played_in_session:
                    # 上一次学习停在视频末尾但平台时长未达标: 从头补播并每 60s 触发一次上报确认
                    logger.warn(
                        "视频打开时已在末尾但平台尚未标记完成, 将从头补播并定期上报直至完成.",
                        shift=True,
                    )
                    await _seek_and_play(page, 0.0, playback_enabled)
                    has_played_in_session = True
                    in_replay_mode = True
                    last_replay_flush = time.monotonic()
                    last_video_time = 0.0
                    last_activity = time.monotonic()
                    await asyncio.sleep(1)
                    continue
                if retry_count >= 2:
                    logger.warn("视频已结束但平台未标记完成, 停止自动重试.", shift=True)
                    return paused_time, False, False
                if retry_count == 0:
                    retry_time = tail_retry_time(total_time, tail_seconds=FIRST_RETRY_BACK_SECONDS)
                    logger.warn(
                        f"视频已结束但平台暂未标记完成, 回退 {int(total_time - retry_time)}s 后重试上报.",
                        shift=True,
                    )
                else:
                    retry_time = 0.0
                    in_replay_mode = True
                    last_replay_flush = time.monotonic()
                    logger.warn(
                        "平台累计时长仍未达标, 从头补播并每 60s 触发一次上报确认.",
                        shift=True,
                    )
                await _seek_and_play(page, retry_time, playback_enabled)
                retry_count += 1
                last_video_time = retry_time
                last_activity = time.monotonic()
                await asyncio.sleep(1)
                continue

            if isinstance(current_time, (int, float)):
                video_pct = max(0, min(int(current_time / total_time * 100), 100))
                show_course_progress(desc="视频播放进度:", cur_time=f"{video_pct}%")
            await asyncio.sleep(0.5)
        except TargetClosedError:
            return paused_time, False, False
        except TimeoutError:
            if await has_visible_verification(page):
                wait_start = time.time()
                await wait_until_verification_hidden(page)
                paused_time += time.time() - wait_start


async def run_ai_study_lesson(
    page: Page,
    start_time: float,
    paused_before: float,
    lesson: Locator,
    catalog: CatalogSelectors,
    config,
    logger,
    playback_enabled,
    learning: bool = True,
) -> tuple[float, bool, bool]:
    """按顺序完成 aiStudy 单个知识点下的全部必学资源(文档 + 1~N 个视频)。"""
    paused_time = 0.0
    await ensure_required_tab(page)
    try:
        await page.wait_for_selector(
            RESOURCE_ITEM_SELECTOR, state="attached", timeout=RESOURCE_LIST_TIMEOUT_MS
        )
    except TimeoutError:
        logger.warn("未检测到必学资源列表, 跳过当前知识点.", shift=True)
        return paused_time, False, False

    raw_cards = await page.locator(RESOURCE_ITEM_SELECTOR).all()
    if not raw_cards:
        logger.warn("当前知识点没有可学习的必学资源.", shift=True)
        return paused_time, False, False

    cards = [await get_stable_resource_card(page, c) for c in raw_cards]
    total_cards = len(cards)
    logger.event("必学资源列表", 数量=total_cards)
    any_video_failed = False

    for idx, card in enumerate(cards, 1):
        if 0 < config.limitMaxTime <= elapsed_minutes(
            start_time, paused_before + paused_time
        ):
            return paused_time, False, True

        if learning and await lesson_progress(lesson, catalog) >= 100:
            logger.debug("当前知识点已达到 100%, 结束剩余资源检查.")
            return paused_time, True, False

        res_name = await get_resource_name(card, f"资源 {idx}/{total_cards}")
        is_video = await resource_is_video(card)

        if learning and await resource_is_complete(card):
            logger.debug(f"必学资源已完成, 跳过({idx}/{total_cards}): {res_name}")
            continue

        previous_src = await _current_video_src(page) if is_video else None
        playback_enabled.clear()

        try:
            await dismiss_ai_study_popups(page, logger)
            await card.click(timeout=RESOURCE_CLICK_TIMEOUT_MS)
        except TargetClosedError:
            return paused_time, False, False
        except TimeoutError:
            if await dismiss_ai_study_popups(page, logger):
                await card.click(timeout=RESOURCE_CLICK_TIMEOUT_MS)
            else:
                raise
        active = await wait_for_lesson_active(
            card, AI_STUDY_RESOURCE_CATALOG, timeout_ms=5_000
        )
        if not active:
            await card.click(timeout=RESOURCE_CLICK_TIMEOUT_MS)
            active = await wait_for_lesson_active(
                card, AI_STUDY_RESOURCE_CATALOG, timeout_ms=5_000
            )
        if not active:
            logger.warn(f"无法选中必学资源({idx}/{total_cards}): {res_name}", shift=True)
            if is_video:
                any_video_failed = True
                return paused_time, False, False
            continue

        if not is_video:
            logger.info(f"正在学习文档资源({idx}/{total_cards}): {res_name}")
            added_pause, doc_done = await _wait_for_doc_resource_complete(page, card)
            paused_time += added_pause
            logger.event(
                "文档资源结果",
                序号=f"{idx}/{total_cards}",
                名称=res_name,
                完成=doc_done,
            )
            if not doc_done:
                logger.warn(
                    f"文档资源暂未自动标记完成, 继续后续资源: {res_name}",
                    shift=True,
                )
            continue

        logger.info(f"正在学习视频资源({idx}/{total_cards}): {res_name}")
        video_ready = await _wait_for_video_ready(page, previous_src)
        if not video_ready:
            logger.warn(f"视频播放器加载超时: {res_name}", shift=True)
            return paused_time, False, False

        playback_enabled.set()
        try:
            if learning:
                added_pause, completed, reached_limit = await _learn_ai_study_video(
                    page,
                    start_time,
                    paused_before + paused_time,
                    card,
                    lesson,
                    catalog,
                    config,
                    logger,
                    playback_enabled,
                )
            else:
                added_pause, completed, reached_limit = await review_lesson(
                    page,
                    start_time,
                    paused_before + paused_time,
                    config,
                    logger,
                )
        finally:
            playback_enabled.clear()

        paused_time += added_pause
        logger.event(
            "视频资源结果",
            序号=f"{idx}/{total_cards}",
            名称=res_name,
            完成=completed,
            达到时限=reached_limit,
        )
        if reached_limit:
            return paused_time, False, True
        if not completed:
            if learning and await _is_video_or_lesson_complete(card, lesson, catalog):
                continue
            any_video_failed = True
            return paused_time, False, False

    if not learning:
        return paused_time, True, False

    if await wait_for_lesson_completion(lesson, catalog, timeout_ms=5_000):
        return paused_time, True, False

    if not any_video_failed:
        logger.warn(
            "知识点内所有视频资源已完成, 但仍有非视频资源未自动标记完成, 继续下一知识点.",
            shift=True,
        )
        return paused_time, True, False

    return paused_time, False, False
