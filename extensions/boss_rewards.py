"""Claim one boss reward, with verified reserve/solvent replenishment only."""

import re
import unicodedata
from dataclasses import dataclass
from typing import Any

from ok.task.exceptions import FinishedException, TaskDisabledException


CLAIM_BOSS_REWARDS = "Claim Boss Rewards"
_RESERVE_NAMES = r"(?:结晶单质|储存结晶波片|储备结晶波片)"
_REFILL_TITLE = "补充结晶波片"
_PREMIUM = re.compile(r"星声|星聲|Astrite", re.IGNORECASE)


class BossRewardError(RuntimeError):
    """Stop this farm run when a reward or resource action cannot be verified."""


def install_boss_reward_support(task: Any) -> None:
    """Add the option before the framework loads and validates saved config."""
    task.default_config[CLAIM_BOSS_REWARDS] = True
    task.config_description[CLAIM_BOSS_REWARDS] = (
        "仅限简体中文游戏。战斗并吸收声骸后领取一次首领奖励。体力不足时优先使用储备结晶波片，"
        "储备耗尽后每次使用1个结晶溶剂；禁止使用星声，资源不足或无法确认时停止任务。"
    )


def boss_rewards_enabled(task: Any) -> bool:
    return task.config.get(CLAIM_BOSS_REWARDS, False) and task.game_lang == "zh_CN"


def _compact(text):
    return re.sub(r"[\s，,。.:：!?！？（）()]", "", unicodedata.normalize("NFKC", text))


def _screen(task, rect):
    return task.box_of_screen(*(value / divisor for value, divisor in zip(rect, (1920, 1080, 1920, 1080))),
                              hcenter=True)


def _boxes(task, box):
    return task.ocr(box=box, threshold=0.65)


def _text(task, box):
    return _compact("".join(item.name for item in sorted(_boxes(task, box), key=lambda item: item.x)))


def _fresh(task):
    task.sleep(0.25)
    task.next_frame()


def _number(text, label):
    if not re.fullmatch(r"\d{1,5}", text):
        raise BossRewardError(f"Cannot read {label}; no resource was confirmed")
    return int(text)


def _stock(task, box, label):
    values = _boxes(task, box)
    if len(values) != 1:
        raise BossRewardError(f"Cannot uniquely read {label}")
    return _number(_compact(values[0].name), label)


def _current(task, required=True):
    # Read fractions only. The other top-row numbers include premium currency.
    matches = []
    for box in _boxes(task, _screen(task, (650, 15, 1750, 115))):
        match = re.fullmatch(r"(\d{1,4})/240\+?", _compact(box.name))
        if match and 0 <= int(match[1]) <= 999:
            matches.append((int(match[1]), box))
    if len(matches) == 1:
        return matches[0]
    if required:
        raise BossRewardError("Cannot uniquely read current Waveplates")
    return None


def _anchored(anchor, rect):
    # The existing gem_add_stamina feature is the RIGHT card's icon. It is an
    # anchor, never a click target. Coordinates are from the verified 1920 UI.
    x, y, right, bottom = rect
    sx, sy = anchor.width / 90, anchor.height / 102
    return anchor.copy(x_offset=(x - 1087) * sx, y_offset=(y - 412) * sy,
                       width_offset=(right - x) * sx - anchor.width,
                       height_offset=(bottom - y) * sy - anchor.height)


@dataclass
class _Refill:
    anchor: Any
    current: int
    reserve: int
    solvent: int
    description: str


def _refill(task, required=True):
    anchor = task.find_one("gem_add_stamina", box=_screen(task, (1040, 360, 1230, 560)), threshold=0.85)
    if not anchor or _text(task, _anchored(anchor, (345, 185, 545, 235))) != _REFILL_TITLE:
        if required:
            raise BossRewardError("Cannot identify the Waveplate replenishment dialog")
        return None
    reserve_box = _anchored(anchor, (710, 528, 845, 566))
    # Feature matching rounds its anchor differently at 720p. Retry only a
    # missing result in the verified wider ROI; ambiguous text still fails.
    if not _boxes(task, reserve_box):
        reserve_box = _anchored(anchor, (700, 520, 850, 575))
    return _Refill(
        anchor, _current(task)[0],
        _stock(task, reserve_box, "stored Waveplates"),
        _stock(task, _anchored(anchor, (885, 532, 1023, 568)), "Crystal Solvents"),
        _text(task, _anchored(anchor, (725, 576, 1180, 623))),
    )


def _button(task, rect, labels, anchor=None):
    region = _anchored(anchor, rect) if anchor else _screen(task, rect)
    matches = [box for box in _boxes(task, region) if _compact(box.name) in labels]
    if len(matches) != 1:
        raise BossRewardError("Cannot uniquely identify the expected dialog button")
    return matches[0]


def _consumption(state, resource):
    text = state.description
    if _PREMIUM.search(text):
        raise BossRewardError("Premium-currency replenishment is forbidden")
    if resource == "solvent":
        if text not in ("消耗1结晶溶剂补充60结晶波片", "使用1结晶溶剂补充60结晶波片"):
            raise BossRewardError("Expected exactly one Crystal Solvent for 60 Waveplates")
        return 1, 60
    match = re.fullmatch(rf"(?:消耗|使用)(\d+){_RESERVE_NAMES}(?:补充|恢复|转化为)(\d+)结晶波片", text)
    if not match or not (0 < int(match[1]) == int(match[2]) <= state.reserve):
        raise BossRewardError("Cannot verify the stored-Waveplate consumption amount")
    if state.current + int(match[2]) > 240:
        raise BossRewardError("Stored-Waveplate replenishment exceeds the displayed capacity")
    return int(match[1]), int(match[2])


def _exchange_title(task):
    return _text(task, _screen(task, (345, 185, 570, 240))) in {"兑换结晶波片", "兌换结晶波片"}


def _confirm_exchange(task, before, resource, cost):
    """Confirm the separate amount dialog, never repeat the picker click."""
    source = _text(task, _screen(task, (630, 485, 800, 530)))
    target = _text(task, _screen(task, (1120, 485, 1320, 530)))
    times = _text(task, _screen(task, (485, 600, 640, 645)))
    count = re.fullmatch(r"(?:兑换|兌换)次数(\d+)", times)
    if not count or int(count[1]) <= 0:
        raise BossRewardError("The exchange quantity is not the expected default amount")
    quantity = int(count[1])
    if resource == "solvent":
        if source not in {"结晶溶剂x1", "结晶溶剂X1", "结晶溶剂×1"} or quantity != 1:
            raise BossRewardError("Expected exactly one Crystal Solvent in the exchange")
        if not re.fullmatch(r"结晶波片[xX×]60", target):
            raise BossRewardError("The exchange does not provide exactly 60 Waveplates")
        consumed, gained = 1, 60
    else:
        source_match = re.fullmatch(rf"{_RESERVE_NAMES}[xX×](\d+)", source)
        target_match = re.fullmatch(r"结晶波片[xX×](\d+)", target)
        # The default quantity is authoritative for the 1:1 reserve conversion.
        # Labels may show 1 -> 1 units, or quantity -> quantity totals. Any
        # different multiplier is ambiguous and must not be confirmed.
        if (not source_match or not target_match
                or int(source_match[1]) != int(target_match[1])
                or int(source_match[1]) not in (1, quantity)):
            raise BossRewardError("Cannot interpret the reserve exchange as a 1:1 conversion")
        consumed = gained = quantity
        if consumed > before.reserve or before.current + gained > 240:
            raise BossRewardError("The default reserve quantity exceeds inventory or capacity")
        if before.current + gained < cost and consumed < before.reserve:
            raise BossRewardError("The default reserve quantity would require a second reserve exchange")
    inventory = _stock(task, _screen(task, (1240, 35, 1320, 95)), "exchange resource inventory")
    expected_inventory = before.solvent if resource == "solvent" else before.reserve
    if inventory != expected_inventory or not 0 <= _current(task)[0] - before.current <= 1:
        raise BossRewardError("Resource values changed before the exchange confirmation")
    confirm = _button(task, (1160, 750, 1490, 810), {"确认"})
    task.click(confirm, after_sleep=0.25)
    return consumed, gained


def _restore_once(task, cost, used_resources):
    initial = _refill(task)
    resource = "reserve" if initial.reserve else "solvent"
    if initial.current + initial.reserve < cost and not initial.solvent:
        raise BossRewardError("Stored Waveplates and Crystal Solvents are exhausted")
    if resource in used_resources:
        raise BossRewardError("Refusing a second replenishment with the same resource")
    # Only these two cards are selectable by this module.
    card = (740, 420, 810, 510) if resource == "reserve" else (915, 420, 990, 510)
    task.click(_anchored(initial.anchor, card), after_sleep=0.25)
    _fresh(task)
    before = _refill(task)
    if (before.current, before.reserve, before.solvent) != (initial.current, initial.reserve, initial.solvent):
        raise BossRewardError("Replenishment values changed before confirmation")
    consumed, gained = _consumption(before, resource)
    confirm = _button(task, (1160, 750, 1490, 810), {"确认"}, before.anchor)
    task.click(confirm, after_sleep=0.25)

    reopened = False
    exchange_confirmed = False
    for _ in range(12):
        _fresh(task)
        if _exchange_title(task):
            if not exchange_confirmed:
                consumed, gained = _confirm_exchange(task, before, resource, cost)
                exchange_confirmed = True
            continue
        after = _refill(task, required=False)
        if after is not None:
            reserve = before.reserve - (consumed if resource == "reserve" else 0)
            solvent = before.solvent - (consumed if resource == "solvent" else 0)
            if (after.reserve, after.solvent) == (reserve, solvent) and gained <= after.current - before.current <= gained + 1:
                task.send_key("esc", after_sleep=0.25)
                for _ in range(8):
                    _fresh(task)
                    if _claim_dialog(task) and not _refill(task, required=False):
                        return resource
                raise BossRewardError("Replenished Waveplates but could not return to the reward dialog")
            # A second click here could spend another item or confirm a different
            # resource. Wait for evidence instead of repeating confirmation.
        elif not reopened and _claim_dialog(task):
            current = _current(task)
            if gained <= current[0] - before.current <= gained + 1:
                # Some versions close replenishment immediately. Reopen the
                # read-only resource picker to verify the inventory decrement.
                # The verified claim dialog has a Waveplate-only + at this
                # header position. Its icon is not reliably OCR-readable.
                # Opening it spends nothing; all inventory and resource gates
                # are checked again on the new picker frame.
                task.click(_screen(task, (1570, 43, 1610, 88)), after_sleep=0.25)
                reopened = True
    raise BossRewardError("Replenishment was not verified; refusing another resource confirmation")


def _claim_dialog(task):
    if _text(task, _screen(task, (440, 325, 640, 385))) != "领取奖励":
        return None
    body = _text(task, _screen(task, (610, 490, 1310, 555)))
    match = re.fullmatch(r"领取奖励需消耗(\d+)点结晶波片请确认是否领取", body)
    if not match or int(match[1]) not in (40, 60):
        raise BossRewardError("Cannot identify the single boss-reward Waveplate cost")
    return int(match[1])


def _click_single_reward(task, cost):
    if _claim_dialog(task) != cost or _refill(task, required=False):
        raise BossRewardError("Boss reward dialog or Waveplate cost changed before confirmation")
    current = _current(task)[0]
    # Boss screenshots show Cancel on the left and Confirm on the right.
    # Tacet's single/double-claim button convention does not apply here.
    confirm = _button(task, (1080, 640, 1445, 715), {"确认"})
    task.click(confirm, after_sleep=0.25)
    return current


def _receipt(task):
    boxes = _boxes(task, _screen(task, (400, 120, 1520, 650)))
    return any(_compact(box.name) in {"获得奖励", "获得物品", "奖励领取成功", "领取成功", "RewardsObtained"} for box in boxes)


def _result(task):
    if _text(task, _screen(task, (810, 280, 1110, 360))) != "挑战成功":
        return None
    remaining = _text(task, _screen(task, (1125, 965, 1225, 1020)))
    match = re.fullmatch(r"剩余(\d+)", remaining)
    if not match:
        raise BossRewardError("Cannot verify remaining Waveplates on the boss result screen")
    return int(match[1])


def _finish_claim(task, before, cost, has_more_rounds):
    for _ in range(16):
        _fresh(task)
        if _refill(task, required=False):
            raise BossRewardError("Unexpected replenishment after sufficient Waveplates were verified")
        result = _result(task)
        if result is not None:
            if not cost - 1 <= before - result <= cost:
                raise BossRewardError("Boss result does not show the expected Waveplate deduction")
            rect, label = ((1060, 890, 1365, 955), "重新挑战") if has_more_rounds else ((550, 890, 865, 955), "退出副本")
            button = _button(task, rect, {label})
            task.click(button, after_sleep=0.25)
            if has_more_rounds:
                confirm_boss_restart(task)
            task.wait_in_team_and_world(time_out=120)
            _fresh(task)
            if _result(task) is not None:
                raise BossRewardError("The boss result action did not finish")
            task.info_incr("used stamina", cost)
            return bool(has_more_rounds)
        current = _current(task, required=False)
        receipt = _receipt(task)
        deducted = current is not None and cost - 1 <= before - current[0] <= cost
        if not _claim_dialog(task) and (deducted or receipt):
            # Close only an identified receipt. Preserve any challenge result
            # screen. Dungeon result screens are handled above.
            if receipt:
                task.send_key("esc", after_sleep=0.25)
                _fresh(task)
                if _receipt(task) or _claim_dialog(task):
                    raise BossRewardError("Reward was received but its dialog did not close")
            for _ in range(8):
                if task.in_team_and_world():
                    task.info_incr("used stamina", cost)
                    return False
                _fresh(task)
            raise BossRewardError("Reward was received but the world/result screen was not restored")
    raise BossRewardError("Boss reward receipt or Waveplate deduction was not verified")


def claim_boss_reward(task: Any, has_more_rounds=False) -> bool:
    """Return True only when the result screen restarted and loaded a dungeon."""
    if not boss_rewards_enabled(task):
        return False
    from src.task.BaseCombatTask import CharRevivedException

    try:
        task.walk_to_treasure(send_f=False)
        _fresh(task)
        if not task.find_f_with_claim_text():
            raise BossRewardError("The nearby interaction is not a boss reward prompt")
        if not task.pick_f(handle_claim=False):
            raise BossRewardError("Cannot open the boss reward prompt")
        for _ in range(12):
            _fresh(task)
            cost = _claim_dialog(task)
            if cost:
                break
        else:
            raise BossRewardError("Cannot identify the boss reward dialog")
        used_resources = set()
        while True:
            current = _click_single_reward(task, cost)
            if current >= cost:
                return _finish_claim(task, current, cost, has_more_rounds)
            for _ in range(12):
                _fresh(task)
                if _refill(task, required=False):
                    break
            else:
                raise BossRewardError("Insufficient Waveplates did not open the expected resource picker")
            used_resources.add(_restore_once(task, cost, used_resources))
    except (BossRewardError, TaskDisabledException, FinishedException, CharRevivedException):
        raise
    except Exception as exc:
        raise BossRewardError("Boss reward handling failed; stopping without retrying consumption") from exc


def _restart_warning(task):
    text = _text(task, _screen(task, (400, 300, 1510, 650)))
    if _PREMIUM.search(text) or re.search(r"补充|消耗|购买|兑换|结晶溶剂|结晶单质", text):
        return False
    insufficient = (re.search(r"(?:结晶波片|波片|体力).{0,12}(?:不足|不够)", text)
                    or re.search(r"(?:无法|不能)(?:获取|获得|领取)奖励", text))
    return bool(insufficient and re.search(r"(?:是否|仍要|继续).{0,12}(?:挑战|进入)", text))


def confirm_boss_restart(task: Any) -> bool:
    if not boss_rewards_enabled(task):
        return False
    from src.task.BaseCombatTask import CharRevivedException

    try:
        for _ in range(5):
            _fresh(task)
            if not _restart_warning(task):
                continue
            confirm = _button(task, (1050, 620, 1500, 820), {"确认", "确认进入", "继续挑战"})
            task.click(confirm, after_sleep=0.25)
            for _ in range(8):
                _fresh(task)
                if not _restart_warning(task):
                    return True
            raise BossRewardError("The confirmed challenge warning did not close")
        return False
    except (BossRewardError, TaskDisabledException, FinishedException, CharRevivedException):
        raise
    except Exception as exc:
        raise BossRewardError("Could not verify the challenge warning") from exc
