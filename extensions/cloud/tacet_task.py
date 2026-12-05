"""Cloud-only recovery when a delayed reward prompt disappears after walking."""

from __future__ import annotations

from types import MethodType
from typing import Any


_APPROACH_ATTEMPTS = 10
_APPROACH_WINDOW_SECONDS = 12


def walk_to_treasure(
    task: Any, send_f: bool = True, raise_if_not_found: bool = True
) -> None:
    from ok.task.exceptions import WaitFailedException
    from src.task.BaseWWTask import BaseWWTask

    if not send_f:
        return BaseWWTask.walk_to_treasure(
            task, send_f=False, raise_if_not_found=raise_if_not_found
        )

    def approach():
        prompt = task.find_f_with_text()
        if prompt:
            # Stop before reading text. farm_tacet presses F and verifies the
            # Waveplate dialog. Preserve its unlabelled-F fallback on retry.
            if task.find_f_with_claim_text() or attempt > 1:
                return prompt
            return None
        marker = task.find_treasure_icon()
        if marker:
            x, y = marker.center()
            if abs(x - task.width_of_screen(0.5)) > task.width_of_screen(0.07):
                direction = 'a' if x < task.width_of_screen(0.5) else 'd'
            else:
                direction = 's' if y > task.height_of_screen(0.55) else 'w'
            # A streamed frame can arrive after the character has passed the
            # chest. Release each key before checking either axis or doing OCR.
            task.send_key(direction, down_time=0.25, after_sleep=0.12)

    for attempt in range(1, _APPROACH_ATTEMPTS + 1):
        if task.wait_until(
            approach, time_out=_APPROACH_WINDOW_SECONDS, settle_time=0,
        ):
            return
        if attempt < _APPROACH_ATTEMPTS:
            task.log_info(
                f"cloud reward prompt lost; repositioning "
                f"({attempt + 1}/{_APPROACH_ATTEMPTS})"
            )

    message = f"cannot find reward F prompt after {_APPROACH_ATTEMPTS} cloud approaches"
    if raise_if_not_found:
        raise WaitFailedException(message)
    task.log_warning(message)


def install_tacet_task_support(executor: Any) -> None:
    """Keep desktop/custom tasks and stable task identifiers unchanged."""
    from src.task.TacetTask import TacetTask

    for task in executor.onetime_tasks:
        if type(task) is TacetTask:
            task.walk_to_treasure = MethodType(walk_to_treasure, task)
