from dataclasses import dataclass, replace
from types import SimpleNamespace

import pytest

from extensions import boss_rewards as rewards
from ok.task.exceptions import FinishedException, TaskDisabledException
from src.task.BaseCombatTask import CharRevivedException


@dataclass
class Box:
    x: float
    y: float
    width: float
    height: float
    name: str = ""

    def copy(self, x_offset=0, y_offset=0, width_offset=0, height_offset=0):
        return replace(self, x=self.x + x_offset, y=self.y + y_offset,
                       width=self.width + width_offset, height=self.height + height_offset)


class RewardUI:
    """Offline UI with real OCR regions and explicit click-triggered transitions."""

    def __init__(self, current=60, reserve=0, solvent=0):
        self.config = {rewards.CLAIM_BOSS_REWARDS: True}
        self.game_lang = "zh_CN"
        self.current, self.reserve, self.solvent = current, reserve, solvent
        self.state = "world"
        self.selected = "premium"
        self.events = []
        self.cost = 60
        self.claim_body = "领取奖励需消耗60点结晶波片，请确认是否领取？"
        self.description_override = None
        self.ocr_override = {}
        self.consume_changes = True
        self.claim_changes = True
        self.close_refill_on_confirm = False
        self.receipt_visible = True
        self.warning = "结晶波片不足，无法获取奖励，是否继续进入挑战？"
        self.warning_delay = 0
        self.warning_sticks = False
        self.closed_receipt_state = "world"
        self.dungeon_result = False
        self.exchange_override = {}
        self.reserve_exchange_amount = None
        self.stop_error = None

    def box_of_screen(self, x, y, right, bottom, **kwargs):
        return Box(x * 1920, y * 1080, (right - x) * 1920, (bottom - y) * 1080)

    @staticmethod
    def region(box):
        return tuple(round(value) for value in (box.x, box.y, box.x + box.width, box.y + box.height))

    def description(self):
        if self.description_override is not None:
            return self.description_override
        if self.selected == "reserve":
            amount = min(self.reserve, max(1, self.cost - self.current))
            return f"消耗{amount}结晶单质补充{amount}结晶波片"
        if self.selected == "solvent":
            return "消耗1结晶溶剂补充60结晶波片"
        return "消耗60星声补充60结晶波片"

    def ocr(self, *, box, **kwargs):
        region = self.region(box)
        value = self.ocr_override.get(region)
        if value is None:
            if region == (650, 15, 1750, 115):
                value = [f"{self.current}/240", "449"] if self.state in ("claim", "refill", "exchange", "receipt") else []
            elif region == (345, 185, 545, 235):
                value = "补充结晶波片" if self.state == "refill" else ""
            elif region == (710, 528, 845, 566):
                value = str(self.reserve)
            elif region == (700, 520, 850, 575):
                value = str(self.reserve)
            elif region == (885, 532, 1023, 568):
                value = str(self.solvent)
            elif region == (725, 576, 1180, 623):
                value = self.description()
            elif region == (1160, 750, 1490, 810):
                value = "确认" if self.state in ("refill", "exchange") else ""
            elif region == (440, 325, 640, 385):
                value = "领取奖励" if self.state == "claim" else ""
            elif region == (610, 490, 1310, 555):
                value = self.claim_body
            elif region == (1080, 640, 1445, 715):
                value = "确认" if self.state == "claim" else ""
            elif region == (345, 185, 570, 240):
                value = "兑换结晶波片" if self.state == "exchange" else ""
            elif region == (630, 485, 800, 530):
                value = self.exchange_override.get("source", "结晶溶剂x1" if self.selected == "solvent" else f"结晶单质x{min(self.reserve, self.cost - self.current)}")
            elif region == (1120, 485, 1320, 530):
                value = self.exchange_override.get("target", f"结晶波片×{60 if self.selected == 'solvent' else min(self.reserve, self.cost - self.current)}")
            elif region == (485, 600, 640, 645):
                value = self.exchange_override.get("times", f"兑换次数：{1 if self.selected == 'solvent' else min(self.reserve, self.cost - self.current)}")
            elif region == (1240, 35, 1320, 95):
                value = str(self.solvent if self.selected == "solvent" else self.reserve)
            elif region == (400, 120, 1520, 650):
                value = "获得奖励" if self.state == "receipt" and self.receipt_visible else ""
            elif region == (810, 280, 1110, 360):
                value = "挑战成功" if self.state == "settlement" else ""
            elif region == (1125, 965, 1225, 1020):
                value = f"剩余{self.current}"
            elif region == (1060, 890, 1365, 955):
                value = "重新挑战" if self.state == "settlement" else ""
            elif region == (550, 890, 865, 955):
                value = "退出副本" if self.state == "settlement" else ""
            elif region == (400, 300, 1510, 650):
                value = self.warning if self.state == "warning" else ""
            elif region == (1050, 620, 1500, 820):
                value = "确认" if self.state == "warning" else ""
            else:
                raise AssertionError(f"Unexpected OCR region: {region}")
        values = value if isinstance(value, list) else [value]
        return [Box(box.x + index, box.y, 30, 20, text) for index, text in enumerate(values) if text]

    def find_one(self, feature, **kwargs):
        assert feature == "gem_add_stamina"
        return Box(1087, 412, 90, 102) if self.state == "refill" else None

    def sleep(self, seconds):
        if self.stop_error:
            raise self.stop_error

    def next_frame(self):
        if self.warning_delay:
            self.warning_delay -= 1
            if not self.warning_delay:
                self.state = "warning"

    def walk_to_treasure(self, **kwargs):
        assert kwargs == {"send_f": False}
        self.events.append("walk")

    def pick_f(self, **kwargs):
        assert kwargs == {"handle_claim": False}
        self.events.append("open_claim")
        self.state = "claim"
        return True

    def find_f_with_claim_text(self):
        return True

    def has_claim_stamina(self):
        # The real boss dialog has no Tacet exclamation feature.
        return False

    def in_team_and_world(self):
        return self.state == "world"

    def confirm_claim(self):
        assert self.state == "claim"
        self.events.append("single_claim")
        if self.current < self.cost:
            self.state = "refill"
        elif self.claim_changes:
            self.current -= self.cost
            self.state = "settlement" if self.dungeon_result else "receipt"

    def click(self, box, **kwargs):
        center = box.x + box.width / 2
        if self.state == "refill" and box.y < 600:
            assert center < 1050, "The premium card must never be clicked"
            self.selected = "reserve" if center < 850 else "solvent"
            self.events.append(f"select_{self.selected}")
        elif self.state == "refill" and box.name == "确认":
            self.events.append(f"open_exchange_{self.selected}")
            self.state = "exchange"
        elif self.state == "exchange" and box.name == "确认":
            self.events.append(f"confirm_{self.selected}")
            assert self.selected in ("reserve", "solvent")
            if self.consume_changes:
                if self.selected == "reserve":
                    amount = self.reserve_exchange_amount or min(self.reserve, self.cost - self.current)
                    self.reserve -= amount
                    self.current += amount
                else:
                    self.solvent -= 1
                    self.current += 60
                if self.close_refill_on_confirm:
                    self.state = "claim"
                else:
                    self.state = "refill"
        elif self.state == "claim" and box.name == "确认":
            self.confirm_claim()
        elif self.state == "claim" and self.region(box) == (1570, 43, 1610, 88):
            self.events.append("reopen_resources")
            self.state = "refill"
        elif self.state == "warning" and box.name == "确认":
            self.events.append("confirm_restart")
            if not self.warning_sticks:
                self.state = "world"
        elif self.state == "settlement" and box.name in ("重新挑战", "退出副本"):
            self.events.append("restart_result" if box.name == "重新挑战" else "exit_result")
            self.state = "world"
        else:
            raise AssertionError(f"Unexpected click: {self.state}, {box}")

    def send_key(self, key, **kwargs):
        assert key == "esc"
        self.events.append(f"close_{self.state}")
        if self.state == "refill":
            self.state = "claim"
        elif self.state == "receipt":
            self.state = self.closed_receipt_state
        else:
            raise AssertionError(f"Unexpected Escape in {self.state}")

    def info_incr(self, key, amount):
        assert key == "used stamina"
        self.events.append(("used", amount))

    def wait_in_team_and_world(self, **kwargs):
        assert self.state == "world"
        self.events.append("loaded")


def test_install_adds_enabled_option_without_overwriting_saved_choice():
    task = SimpleNamespace(default_config={}, config_description={}, config={rewards.CLAIM_BOSS_REWARDS: False})
    rewards.install_boss_reward_support(task)
    assert task.default_config[rewards.CLAIM_BOSS_REWARDS] is True
    assert task.config[rewards.CLAIM_BOSS_REWARDS] is False
    assert all(text in task.config_description[rewards.CLAIM_BOSS_REWARDS] for text in ("储备", "1个", "禁止使用星声"))


def test_disabled_helpers_do_not_interact():
    task = SimpleNamespace(config={rewards.CLAIM_BOSS_REWARDS: False})
    assert rewards.claim_boss_reward(task) is False
    assert rewards.confirm_boss_restart(task) is False


def test_missing_reward_option_does_not_start_reward_handling():
    task = SimpleNamespace(config={}, game_lang="zh_CN")
    assert rewards.claim_boss_reward(task) is False
    assert rewards.confirm_boss_restart(task) is False


@pytest.mark.parametrize("language", ["en_US", "zh_TW", "unknown"])
def test_other_game_languages_keep_normal_echo_farming(language):
    task = SimpleNamespace(config={rewards.CLAIM_BOSS_REWARDS: True}, game_lang=language)
    assert rewards.claim_boss_reward(task) is False
    assert rewards.confirm_boss_restart(task) is False


def test_changed_reward_cost_stops_before_confirming():
    task = RewardUI(current=80)
    original_ocr = task.ocr
    reads = 0

    def changed_cost(*, box, **kwargs):
        nonlocal reads
        if task.region(box) == (610, 490, 1310, 555):
            reads += 1
            if reads > 1:
                task.claim_body = task.claim_body.replace("60", "40")
        return original_ocr(box=box, **kwargs)

    task.ocr = changed_cost
    with pytest.raises(rewards.BossRewardError, match="cost changed"):
        rewards.claim_boss_reward(task)
    assert task.events == ["walk", "open_claim"]


def test_sufficient_stamina_claims_once_and_restores_world():
    task = RewardUI(current=180)
    assert rewards.claim_boss_reward(task) is False
    assert task.events == ["walk", "open_claim", "single_claim", "close_receipt", ("used", 60)]
    assert task.current == 120


def test_reserve_is_used_before_solvent():
    task = RewardUI(current=28, reserve=80, solvent=66)
    assert rewards.claim_boss_reward(task) is False
    assert task.events == ["walk", "open_claim", "single_claim", "select_reserve", "open_exchange_reserve", "confirm_reserve",
                           "close_refill", "single_claim", "close_receipt", ("used", 60)]
    assert (task.reserve, task.solvent, task.current) == (48, 66, 0)


def test_partial_reserve_then_exactly_one_solvent():
    task = RewardUI(current=28, reserve=12, solvent=2)
    assert rewards.claim_boss_reward(task) is False
    confirmations = [event for event in task.events if isinstance(event, str) and event.startswith("confirm_")]
    assert confirmations == ["confirm_reserve", "confirm_solvent"]
    assert (task.reserve, task.solvent, task.current) == (0, 1, 40)


def test_partial_default_exchange_does_not_consume_reserve_repeatedly():
    task = RewardUI(current=28, reserve=80, solvent=2)
    task.description_override = "消耗1结晶单质补充1结晶波片"
    task.exchange_override = {"source": "结晶单质x1", "target": "结晶波片x1", "times": "兑换次数1"}
    with pytest.raises(rewards.BossRewardError, match="second reserve exchange"):
        rewards.claim_boss_reward(task)
    assert "confirm_reserve" not in task.events
    assert "select_solvent" not in task.events


@pytest.mark.parametrize("resource,reserve", [("reserve", 10), ("solvent", 0)])
def test_same_resource_cannot_be_selected_twice(resource, reserve):
    task = RewardUI(current=28, reserve=reserve, solvent=2)
    task.state = "refill"
    with pytest.raises(rewards.BossRewardError, match="second replenishment"):
        rewards._restore_once(task, 60, {resource})
    assert task.events == []


def test_insufficient_total_resources_leave_partial_reserve_in_place():
    task = RewardUI(current=20, reserve=10, solvent=0)
    with pytest.raises(rewards.BossRewardError, match="exhausted"):
        rewards.claim_boss_reward(task)
    assert task.events == ["walk", "open_claim", "single_claim"]


@pytest.mark.parametrize("closes", [False, True])
def test_empty_reserve_selects_middle_and_verifies_one_item(closes):
    task = RewardUI(current=28, solvent=66)
    task.close_refill_on_confirm = closes
    assert rewards.claim_boss_reward(task) is False
    assert task.events.count("confirm_solvent") == 1
    assert task.solvent == 65
    assert task.current == 28
    assert ("reopen_resources" in task.events) is closes


def test_inventory_recheck_opens_verified_header_without_plus_ocr():
    task = RewardUI(current=30, solvent=59)
    task.close_refill_on_confirm = True
    # Unknown OCR regions are rejected by this fake. There is deliberately no
    # plus-sign OCR region, matching both supplied screenshot resolutions.
    assert rewards.claim_boss_reward(task) is False
    assert task.events.count("reopen_resources") == 1
    assert task.events.count("confirm_solvent") == 1
    assert (task.current, task.solvent) == (30, 58)


def test_exhausted_resources_stop_without_selecting_or_confirming():
    task = RewardUI(current=28)
    with pytest.raises(rewards.BossRewardError, match="exhausted"):
        rewards.claim_boss_reward(task)
    assert task.events == ["walk", "open_claim", "single_claim"]


@pytest.mark.parametrize("description", ["消耗60星声补充60结晶波片", "消耗10结晶溶剂补充600结晶波片",
                                        "消耗1结晶溶剂", "消耗1其他道具补充60结晶波片", ""])
def test_unknown_or_wrong_consumption_never_confirms(description):
    task = RewardUI(current=28, solvent=66)
    task.description_override = description
    with pytest.raises(rewards.BossRewardError):
        rewards.claim_boss_reward(task)
    assert not any(str(event).startswith("confirm_") for event in task.events)


@pytest.mark.parametrize("value", [["66", "7"], "O", "-1", "66/100"])
def test_unknown_or_ambiguous_inventory_does_not_become_zero(value):
    task = RewardUI(current=28, solvent=66)
    task.ocr_override[(710, 528, 845, 566)] = value
    with pytest.raises(rewards.BossRewardError):
        rewards.claim_boss_reward(task)
    assert not any(str(event).startswith(("select_", "confirm_")) for event in task.events)


def test_ambiguous_current_stamina_stops_before_claim():
    task = RewardUI()
    task.ocr_override[(650, 15, 1750, 115)] = ["60/240", "120/240", "449"]
    with pytest.raises(rewards.BossRewardError, match="uniquely"):
        rewards.claim_boss_reward(task)
    assert task.events == ["walk", "open_claim"]


def test_current_stamina_allows_the_observed_adjacent_plus_button():
    task = RewardUI()
    task.state = "claim"
    task.ocr_override[(650, 15, 1750, 115)] = ["30/240+", "449"]
    assert rewards._current(task)[0] == 30


def test_empty_720p_reserve_crop_uses_only_the_verified_fallback():
    task = RewardUI(current=28, solvent=66)
    task.ocr_override[(710, 528, 845, 566)] = []
    assert rewards.claim_boss_reward(task) is False
    assert task.events.count("confirm_solvent") == 1


def test_missing_reserve_in_both_crops_stops_before_selection():
    task = RewardUI(current=28, solvent=66)
    task.ocr_override[(710, 528, 845, 566)] = []
    task.ocr_override[(700, 520, 850, 575)] = []
    with pytest.raises(rewards.BossRewardError):
        rewards.claim_boss_reward(task)
    assert not any(str(event).startswith(("select_", "confirm_")) for event in task.events)


@pytest.mark.parametrize("override", [
    {"source": "星声x1"}, {"source": "结晶溶剂x2"},
    {"source": "结晶溶剂x1其他资源"}, {"target": "结晶波片x120"},
    {"times": "兑换次数2"}, {"times": "兑换次数"},
])
def test_second_exchange_dialog_must_match_one_solvent_and_sixty_waveplates(override):
    task = RewardUI(current=28, solvent=66)
    task.exchange_override = override
    with pytest.raises(rewards.BossRewardError):
        rewards.claim_boss_reward(task)
    assert "open_exchange_solvent" in task.events
    assert "confirm_solvent" not in task.events
    assert task.solvent == 66


def test_second_exchange_inventory_is_checked_before_consumption():
    task = RewardUI(current=28, solvent=66)
    task.ocr_override[(1240, 35, 1320, 95)] = "65"
    with pytest.raises(rewards.BossRewardError, match="changed before"):
        rewards.claim_boss_reward(task)
    assert "confirm_solvent" not in task.events


@pytest.mark.parametrize("label_amount", [1, 32])
def test_reserve_exchange_uses_default_quantity_with_unit_or_total_labels(label_amount):
    task = RewardUI(current=28, reserve=80, solvent=66)
    # The picker describes a unit conversion; the next dialog defaults to the
    # missing 32 points. Neither slider nor plus/minus controls may be clicked.
    task.description_override = "消耗1结晶单质补充1结晶波片"
    task.reserve_exchange_amount = 32
    task.exchange_override = {"source": f"结晶单质x{label_amount}",
                              "target": f"结晶波片×{label_amount}", "times": "兑换次数32"}
    assert rewards.claim_boss_reward(task) is False
    assert (task.reserve, task.solvent, task.current) == (48, 66, 0)
    assert task.events.count("confirm_reserve") == 1
    assert "select_solvent" not in task.events


@pytest.mark.parametrize("source_amount,target_amount,quantity", [
    (2, 2, 32),  # Neither one-point units nor the displayed total.
    (32, 32, 2),  # Could mean 32 total or 32 per exchange; do not guess.
    (32, 32, 1),
    (1, 2, 32),  # Not the allowed 1:1 reserve conversion.
    (0, 0, 32),
    (1, 1, 0),
    (1, 1, 81),  # More than the inventory.
    (1, 1, 213),  # More than the 240-point capacity from current 28.
])
def test_ambiguous_or_out_of_bounds_reserve_exchange_is_not_confirmed(source_amount, target_amount, quantity):
    task = RewardUI(current=28, reserve=80, solvent=66)
    task.description_override = "消耗1结晶单质补充1结晶波片"
    task.exchange_override = {"source": f"结晶单质x{source_amount}",
                              "target": f"结晶波片x{target_amount}", "times": f"兑换次数{quantity}"}
    with pytest.raises(rewards.BossRewardError):
        rewards.claim_boss_reward(task)
    assert "open_exchange_reserve" in task.events
    assert "confirm_reserve" not in task.events
    assert (task.current, task.reserve, task.solvent) == (28, 80, 66)


def test_reserve_default_quantity_cannot_exceed_capacity_even_with_large_inventory():
    task = RewardUI(current=28, reserve=500)
    task.description_override = "消耗1结晶单质补充1结晶波片"
    task.exchange_override = {"source": "结晶单质x1", "target": "结晶波片x1", "times": "兑换次数213"}
    with pytest.raises(rewards.BossRewardError, match="capacity"):
        rewards.claim_boss_reward(task)
    assert "confirm_reserve" not in task.events


def test_dungeon_receipt_requires_observed_sixty_point_deduction():
    task = RewardUI(current=120)
    task.dungeon_result = True
    task.ocr_override[(1125, 965, 1225, 1020)] = "剩余120"
    with pytest.raises(rewards.BossRewardError, match="expected Waveplate deduction"):
        rewards.claim_boss_reward(task, has_more_rounds=True)
    assert "restart_result" not in task.events
    assert "exit_result" not in task.events


def test_exchange_inventory_and_current_both_must_change_after_confirmation():
    task = RewardUI(current=28, solvent=66)
    original_click = task.click

    def click_with_missing_inventory_change(box, **kwargs):
        was_exchange = task.state == "exchange"
        original_click(box, **kwargs)
        if was_exchange:
            task.solvent += 1

    task.click = click_with_missing_inventory_change
    with pytest.raises(rewards.BossRewardError, match="not verified"):
        rewards.claim_boss_reward(task)
    assert task.current == 88
    assert task.events.count("confirm_solvent") == 1


def test_unchanged_replenishment_never_reconfirms():
    task = RewardUI(current=28, solvent=66)
    task.consume_changes = False
    with pytest.raises(rewards.BossRewardError, match="not verified"):
        rewards.claim_boss_reward(task)
    assert task.events.count("confirm_solvent") == 1
    assert task.current == 28
    assert ("used", 60) not in task.events


def test_claim_must_have_receipt_or_observed_deduction():
    task = RewardUI()
    task.claim_changes = False
    with pytest.raises(rewards.BossRewardError, match="not verified"):
        rewards.claim_boss_reward(task)
    assert task.events.count("single_claim") == 1
    assert ("used", 60) not in task.events


def test_unknown_post_receipt_screen_is_failure():
    task = RewardUI()
    task.closed_receipt_state = "unknown"
    with pytest.raises(rewards.BossRewardError, match="not restored"):
        rewards.claim_boss_reward(task)
    assert ("used", 60) not in task.events


@pytest.mark.parametrize("more", [False, True])
def test_dungeon_result_restarts_only_when_more_rounds_remain(more):
    task = RewardUI()
    task.dungeon_result = True
    assert rewards.claim_boss_reward(task, has_more_rounds=more) is more
    assert task.state == "world"
    assert task.events == ["walk", "open_claim", "single_claim", "restart_result" if more else "exit_result", "loaded", ("used", 60)]


@pytest.mark.parametrize("body", ["是否领取奖励", "消耗60星声领取奖励", "消耗40结晶波片和消耗60结晶波片"])
def test_unknown_reward_cost_is_not_guessed(body):
    task = RewardUI()
    task.claim_body = body
    with pytest.raises(rewards.BossRewardError):
        rewards.claim_boss_reward(task)
    assert "single_claim" not in task.events


def test_restart_waits_for_delayed_nonspending_warning():
    task = RewardUI()
    task.warning_delay = 3
    assert rewards.confirm_boss_restart(task) is True
    assert task.events == ["confirm_restart"]


@pytest.mark.parametrize("warning", ["消耗60星声补充结晶波片，是否继续挑战？", "补充结晶波片", "确认离开",
                                    "结晶波片不足，是否消耗1结晶溶剂继续挑战？"])
def test_restart_never_confirms_resource_or_unrelated_dialog(warning):
    task = RewardUI()
    task.state, task.warning = "warning", warning
    assert rewards.confirm_boss_restart(task) is False
    assert task.events == []


def test_restart_without_dialog_returns_false():
    task = RewardUI()
    assert rewards.confirm_boss_restart(task) is False
    assert task.events == []


def test_restart_confirmation_must_close_warning():
    task = RewardUI()
    task.state, task.warning_sticks = "warning", True
    with pytest.raises(rewards.BossRewardError, match="did not close"):
        rewards.confirm_boss_restart(task)
    assert task.events == ["confirm_restart"]


@pytest.mark.parametrize("error_type", [FinishedException, TaskDisabledException, CharRevivedException])
@pytest.mark.parametrize("entry", [rewards.claim_boss_reward, rewards.confirm_boss_restart])
def test_control_flow_exceptions_propagate_unchanged(error_type, entry):
    task = RewardUI()
    error = error_type()
    task.stop_error = error
    with pytest.raises(error_type) as caught:
        entry(task)
    assert caught.value is error
