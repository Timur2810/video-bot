"""Арифметика склейки: сколько у кого кадров и где стыки.

Считаем всё в кадрах, а не в секундах: так итоговая длина видео сходится
с длиной звука с точностью до кадра, а не «примерно».
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Sequence

from app.config import config
from app.logs import get_logger
from app.timeline import Slot

log = get_logger("арифметика")


# запас в кадрах на конце каждого клипа: страхует от расхождения в один кадр
# между «своей» длиной куска и его местом на общей дорожке
MARGIN = 2


@dataclass
class FramePlan:
    fps: int
    fade: int                       # длина перехода, кадров
    lead: int                       # насколько переход начинается раньше стыка
    display: list[int] = field(default_factory=list)      # сколько кадров висит картинка
    clip: list[int] = field(default_factory=list)         # длина клипа с хвостом
    offsets: list[int] = field(default_factory=list)      # где начинается каждый переход
    total: int = 0
    warnings: list[str] = field(default_factory=list)

    @property
    def total_seconds(self) -> float:
        return self.total / self.fps

    def clip_seconds(self, index: int) -> float:
        return self.clip[index] / self.fps


def build_frame_plan(slots: Sequence[Slot]) -> FramePlan:
    fps = config.fps
    fade = max(1, round(config.xfade_seconds * fps))
    pause_frames = round(config.segment_pause * fps)
    # переход стараемся уложить в паузу между кусками: тогда картинка меняется
    # в тишине, а не посреди слова
    lead = min(fade, pause_frames)

    plan = FramePlan(fps=fps, fade=fade, lead=lead)
    if not slots:
        return plan

    starts = [round(slot.start * fps) for slot in slots]
    total = round((slots[-1].start + slots[-1].display) * fps)
    plan.total = total

    for index in range(len(slots)):
        next_start = starts[index + 1] if index + 1 < len(slots) else total
        plan.display.append(max(1, next_start - starts[index]))

    # Длину клипа считаем от длительности его собственного куска, а не от места
    # на дорожке. Иначе правка одного абзаца сдвигала бы все следующие куски
    # на кадр — и пришлось бы пересчитывать зум по всему ролику.
    last = len(slots) - 1
    for index, slot in enumerate(slots):
        own = max(1, round(slot.display * fps))
        if last == 0:
            tail = 0          # клип один, склеивать не с чем
        elif index == last:
            tail = lead       # последнему хвост нужен только под входящий переход
        else:
            tail = fade
        plan.clip.append(own + tail + (0 if last == 0 else MARGIN))

    for index in range(1, len(slots)):
        plan.offsets.append(starts[index] - lead)

    # проверки на всякий случай: слишком короткий кусок ломает переход
    for index, frames in enumerate(plan.display):
        if frames <= fade:
            plan.warnings.append(
                f"Кусок {index + 1} короче перехода ({frames / fps:.1f} с) — переход будет скомкан"
            )

    for previous, current in zip(plan.offsets, plan.offsets[1:]):
        if current <= previous:
            plan.warnings.append("Куски идут слишком часто, переходы налезают друг на друга")
            break

    return plan


def clip_starts(plan: FramePlan) -> list[int]:
    """Где каждый клип начинается на итоговой дорожке."""
    return [0] + list(plan.offsets)


def expected_total(plan: FramePlan) -> int:
    """Длина, которую даст цепочка xfade до обрезки по длине звука."""
    if not plan.clip:
        return 0
    if len(plan.clip) == 1:
        return plan.clip[0]
    return plan.offsets[-1] + plan.clip[-1]


def check_plan(plan: FramePlan) -> list[str]:
    """Сверяет арифметику склейки. Пустой список — всё сходится."""
    problems: list[str] = []
    if not plan.clip:
        return ["Нечего собирать: нет ни одного куска"]

    if len(plan.clip) == 1:
        if plan.clip[0] < plan.total:
            problems.append("Единственный клип короче звука")
        return problems

    computed = expected_total(plan)
    if computed < plan.total:
        problems.append(
            f"Видео получится короче звука: {computed / plan.fps:.3f} с против "
            f"{plan.total / plan.fps:.3f} с"
        )

    for index in range(1, len(plan.offsets)):
        if plan.offsets[index] <= plan.offsets[index - 1]:
            problems.append(f"Переходы {index} и {index + 1} налезают друг на друга")

    starts = clip_starts(plan)
    for index in range(len(plan.clip)):
        if index + 1 < len(plan.clip):
            need = starts[index + 1] - starts[index] + plan.fade
        else:
            need = plan.total - starts[index]
        if plan.clip[index] < need:
            problems.append(
                f"Клипу {index + 1} не хватает длины для перехода: "
                f"нужно {need} кадров, есть {plan.clip[index]}"
            )

    if plan.offsets and plan.offsets[0] < 0:
        problems.append("Первый переход начинается раньше начала видео")

    return problems
