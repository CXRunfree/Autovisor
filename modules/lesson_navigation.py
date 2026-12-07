import asyncio
import math
from dataclasses import dataclass

from playwright.async_api import Locator, Page, TimeoutError


@dataclass(frozen=True)
class CatalogSelectors:
    name: str
    item: str
    active: str
    finish: str
    title: str
    active_class: str
    progress: str | None = None
    progress_attribute: str | None = None
    course_title: str | None = None


WISDOM_CATALOG = CatalogSelectors(
    name="wisdom",
    item=".child-info.hasvideo",
    active=".child-info.hasvideo.current",
    finish=".child-check",
    title=".child-name",
    active_class="current",
    progress="[role='progressbar'][aria-valuenow]",
    progress_attribute="aria-valuenow",
    course_title=".course-name",
)

FUSION_CATALOG = CatalogSelectors(
    name="fusion",
    # 融合课同时存在两级结构(.chapter-item 直接为课时, 如 0.1~0.4)与三级结构
    # (.chapter-item 只是节容器, 内部 .chapter-content-second 才是实际可播放课时, 如 1.1.1)。
    # 仅选 .chapter-content-second 会漏掉两级课时; 仅选 .chapter-item 会点到节标题导致无法激活。
    item=".chapter-item:not(:has(.chapter-content-second)), .chapter-content-second",
    active=".chapter-item:not(:has(.chapter-content-second)).current, .chapter-content-second.current",
    finish=".finish-icon",
    title=".item-name",
    active_class="current",
    # 融合课每课时带一个圆形进度环 .el-progress(在 item 内部),
    # aria-valuenow 给出真实已学百分比(缓增, 而非只到 0/100)。
    # 补上后 lesson_progress 能读到中间值, 支撑"播完未到100->回退重播"上报。
    progress=".el-progress",
    progress_attribute="aria-valuenow",
)

HIKE_CATALOG = CatalogSelectors(
    name="hike",
    item=".file-item",
    active=".file-item.active",
    finish=".icon-finish",
    title="span[title]",
    active_class="active",
    progress=".rate",
    course_title=".course-name",
)

LEGACY_CATALOG = CatalogSelectors(
    name="legacy",
    item=".clearfix.video",
    active=".clearfix.video.current_play",
    finish=".time_icofinish",
    title="#lessonOrder",
    active_class="current_play",
    progress=".progress-num",
    course_title=".source-name",
)

CATALOGS = (WISDOM_CATALOG, FUSION_CATALOG, HIKE_CATALOG, LEGACY_CATALOG)


def parse_progress_value(value) -> int:
    if isinstance(value, str):
        value = value.strip().removesuffix("%")
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return 0
    if not math.isfinite(number):
        return 0
    return max(0, min(int(number), 100))


def has_class(class_attr: str | None, class_name: str) -> bool:
    return class_name in (class_attr or "").split()


def catalog_candidates(course_url: str) -> tuple[CatalogSelectors, ...]:
    if "hike.zhihuishu.com" in course_url:
        return (HIKE_CATALOG,)
    if "fusioncourseh5" in course_url:
        return (FUSION_CATALOG, WISDOM_CATALOG, LEGACY_CATALOG)
    return (WISDOM_CATALOG, LEGACY_CATALOG, FUSION_CATALOG)


async def detect_catalog(
    page: Page, course_url: str = "", timeout_ms: int = 20_000
) -> CatalogSelectors:
    candidates = catalog_candidates(course_url or page.url)
    selector = ", ".join(catalog.item for catalog in candidates)
    try:
        await page.wait_for_selector(selector, state="attached", timeout=timeout_ms)
    except TimeoutError as exc:
        raise RuntimeError(
            f"课程目录加载超时, 未识别到新版/旧版/翻转课目录(尝试的选择器: {selector})"
        ) from exc

    for catalog in candidates:
        if await page.locator(catalog.item).count() > 0:
            return catalog
    raise RuntimeError(
        f"课程目录结构无法识别(已存在目录节点但未匹配: {selector})"
    )


async def lesson_progress(lesson: Locator, catalog: CatalogSelectors) -> int:
    if await lesson.locator(catalog.finish).count() > 0:
        return 100
    if not catalog.progress:
        return 0

    progress = lesson.locator(catalog.progress).first
    if await progress.count() == 0:
        return 0
    if catalog.progress_attribute:
        value = await progress.get_attribute(catalog.progress_attribute)
    else:
        value = await progress.text_content()
    return parse_progress_value(value)


async def lesson_is_complete(lesson: Locator, catalog: CatalogSelectors) -> bool:
    return await lesson_progress(lesson, catalog) >= 100


async def wait_for_lesson_completion(
    lesson: Locator, catalog: CatalogSelectors, timeout_ms: int = 5_000
) -> bool:
    deadline = asyncio.get_running_loop().time() + timeout_ms / 1000
    while asyncio.get_running_loop().time() < deadline:
        if await lesson_is_complete(lesson, catalog):
            return True
        await asyncio.sleep(0.25)
    return False


async def is_lesson_active(lesson: Locator, catalog: CatalogSelectors) -> bool:
    """检查课时节点本身或内部后代是否已处于激活状态。"""
    if has_class(await lesson.get_attribute("class"), catalog.active_class):
        return True
    if catalog.active:
        try:
            if await lesson.locator(catalog.active).count() > 0:
                return True
        except Exception:
            return False
    return False


async def wait_for_lesson_active(
    lesson: Locator, catalog: CatalogSelectors, timeout_ms: int = 8_000
) -> bool:
    deadline = asyncio.get_running_loop().time() + timeout_ms / 1000
    while asyncio.get_running_loop().time() < deadline:
        if await is_lesson_active(lesson, catalog):
            return True
        await asyncio.sleep(0.2)
    return False


async def get_lesson_title(
    page: Page, lesson: Locator, catalog: CatalogSelectors
) -> str:
    scoped = lesson.locator(catalog.title).first
    title_element = scoped if await scoped.count() else page.locator(catalog.title).first
    if await title_element.count():
        title = await title_element.get_attribute("title")
        if title:
            return title.strip()
        text = await title_element.text_content()
        if text:
            return " ".join(text.split())

    text = await lesson.text_content()
    return " ".join((text or "当前课时").split())
