"""Exercise the real farming loop with scripted combat and reward screens."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from ok import TaskDisabledException
from ok.task.exceptions import FinishedException

import src.task.FarmEchoTask as farm_module
from extensions.boss_rewards import BossRewardError
from extensions.daily_task_retry import install_daily_task_retry
from src.task.BaseWWTask import BaseWWTask
from src.task.FarmEchoTask import FarmEchoTask
from src.task.WWOneTimeTask import WWOneTimeTask


class ScriptedFarmEchoTask(FarmEchoTask):
    game_lang = 'zh_CN'


def make_task(rounds=1, boss='Other', claim=True):
    task = ScriptedFarmEchoTask.__new__(ScriptedFarmEchoTask)
    task.tr = str
    task.config = {
        'Repeat Farm Count': rounds, 'Boss': boss, 'Claim Boss Rewards': claim,
        'Teleport to Boss': 'No', 'Use Liberation': True,
    }
    task.info = {}
    task.events = []
    task._just_entered_boss_realm = False
    task._teleport_walk_result = 'combat'
    task.is_revived = False
    for name in ('log_info', 'log_debug', 'log_error', 'init_parameters', 'in_realm_check',
                 'check_boss_name', 'sleep', 'teleport_to_configured_boss_and_prepare'):
        setattr(task, name, Mock())
    task.in_realm = Mock(return_value=False)
    task.in_combat = Mock(return_value=True)
    task.manage_boss_interactions = Mock(side_effect=lambda: task.events.append('next round'))
    task.combat_once = Mock(side_effect=lambda **kwargs: task.events.append('combat'))
    task.pick_echo = Mock(side_effect=lambda: task.events.append('absorb') or True)
    task.incr_drop = Mock(side_effect=lambda dropped: task.events.append('count echo'))
    task.wait_until = Mock(side_effect=lambda *args, **kwargs: task.events.append('end wait'))
    task.handle_claim_button = Mock(return_value=True)
    task.handle_monthly_card = Mock(return_value=True)
    return task


def test_init_installs_reward_support_after_task_configuration(monkeypatch):
    def init(task, *args, **kwargs):
        task.default_config = {}
        task.config_description = {}
        task.config_type = {}

    monkeypatch.setattr(WWOneTimeTask, '__init__', init)
    monkeypatch.setattr(FarmEchoTask, 'add_exit_after_config', Mock())
    task = FarmEchoTask()
    assert task.default_config['Claim Boss Rewards'] is True


@pytest.mark.parametrize('rounds', [1, 2])
def test_each_round_claims_after_absorption_including_the_last(monkeypatch, rounds):
    task = make_task(rounds)
    claim = Mock(side_effect=lambda task, **kwargs: task.events.append('claim'))
    monkeypatch.setattr(farm_module, 'claim_boss_reward', claim)
    task.do_run()
    assert task.events == ['next round', 'combat', 'absorb', 'count echo', 'claim', 'end wait'] * rounds
    assert claim.call_count == rounds
    assert [call.kwargs['has_more_rounds'] for call in claim.call_args_list] == [True] * (rounds - 1) + [False]
    assert task.manage_boss_interactions.call_count == rounds


@pytest.mark.parametrize('boss', [
    'Fenrico', 'Fallacy of No Return', 'Lady of the Sea', 'Nameless Explorer',
])
def test_special_boss_end_wait_bypass_does_not_bypass_rewards(monkeypatch, boss):
    task = make_task(boss=boss)
    monkeypatch.setattr(farm_module, 'claim_boss_reward', lambda task, **kwargs: task.events.append('claim'))
    task.do_run()
    assert task.events == ['next round', 'combat', 'absorb', 'count echo', 'claim']


def test_disabled_rewards_preserve_original_loop_without_reward_ui():
    task = make_task(claim=False)
    task.walk_to_treasure = Mock(side_effect=AssertionError('reward UI must not open'))
    task.do_run()
    assert task.events == ['next round', 'combat', 'absorb', 'count echo', 'end wait']
    task.walk_to_treasure.assert_not_called()


@pytest.mark.parametrize('configured, language', [(False, 'zh_CN'), (None, 'zh_CN'), (True, 'en_US')])
def test_original_farm_can_finish_without_a_drop_when_rewards_are_inactive(monkeypatch, configured, language):
    task = make_task(claim=configured)
    task.game_lang = language
    if configured is None:
        del task.config['Claim Boss Rewards']
    task.pick_echo = Mock(return_value=False)
    task.middle_click = Mock()
    task.yolo_find_echo = Mock(return_value=(False, None))
    task.yolo_time_out = 5
    task.yolo_threshold = 0.8
    claim = Mock()
    monkeypatch.setattr(farm_module, 'claim_boss_reward', claim)
    task.do_run()
    claim.assert_not_called()
    task.incr_drop.assert_called_once_with(False)


@pytest.mark.parametrize('enabled', [True, False])
def test_world_combat_check_leaves_the_echo_for_the_paid_round(enabled):
    task = make_task(claim=enabled)
    task._in_realm = False
    task.pick_f = Mock(return_value=True)
    assert task.on_combat_check()
    if enabled:
        task.pick_f.assert_not_called()
        task.incr_drop.assert_not_called()
    else:
        task.pick_f.assert_called_once_with(handle_claim=True)
        task.incr_drop.assert_called_once_with(True)
    task.in_realm_check.assert_called_once_with(20)


def test_yolo_pickup_requires_absorb_text_but_explicit_reward_interaction_still_works(monkeypatch):
    task = make_task()
    task.pick_echo = Mock(return_value=False)
    task.next_frame = Mock()
    task.in_combat = Mock(return_value=True)
    generic_f = Mock(return_value=True)
    monkeypatch.setattr(BaseWWTask, 'pick_f', generic_f)

    assert not task.walk_to_yolo_echo()
    task.pick_echo.assert_called_once_with()
    generic_f.assert_not_called()
    assert task.pick_f(handle_claim=False)
    generic_f.assert_called_once_with(handle_claim=False)


def test_unconfirmed_absorption_stops_before_reward_or_another_round(monkeypatch):
    task = make_task(rounds=2)
    task.pick_echo = Mock(return_value=False)
    task.middle_click = Mock()
    task.yolo_find_echo = Mock(return_value=(False, None))
    task.yolo_time_out = 5
    task.yolo_threshold = 0.8
    claim = Mock()
    monkeypatch.setattr(farm_module, 'claim_boss_reward', claim)

    with pytest.raises(BossRewardError, match='absorption was not confirmed'):
        task.do_run()

    claim.assert_not_called()
    task.combat_once.assert_called_once()
    task.manage_boss_interactions.assert_called_once()


def test_reward_failure_does_not_reteleport_or_restart_the_task(monkeypatch):
    task = make_task(rounds=3)
    task.config['Teleport to Boss'] = 'Boss Challenge'
    failure = BossRewardError('No crystal solvent remaining')
    monkeypatch.setattr(farm_module, 'claim_boss_reward', Mock(side_effect=failure))
    monkeypatch.setattr(WWOneTimeTask, 'run', Mock())
    with pytest.raises(BossRewardError) as caught:
        task.run()
    assert caught.value is failure
    # Initial travel is allowed; reward failure must not initiate recovery travel.
    task.teleport_to_configured_boss_and_prepare.assert_called_once()
    task.combat_once.assert_called_once()
    task.handle_claim_button.assert_not_called()
    task.handle_monthly_card.assert_not_called()


def test_later_combat_error_cannot_replay_a_paid_round(monkeypatch):
    task = make_task(rounds=2)
    task.info['used stamina'] = 120  # A previous subtask's spend is preserved.
    failure = RuntimeError('combat interrupted in the second round')
    task.combat_once = Mock(side_effect=[None, failure])

    def claim(task, **kwargs):
        task.info_incr('used stamina', 60)
        return False

    monkeypatch.setattr(WWOneTimeTask, 'run', Mock())
    monkeypatch.setattr(farm_module, 'claim_boss_reward', claim)
    with pytest.raises(BossRewardError) as caught:
        task.run()
    assert caught.value.__cause__ is failure
    assert task.info['used stamina'] == 180
    assert task.combat_once.call_count == 2
    task.handle_claim_button.assert_not_called()
    task.handle_monthly_card.assert_not_called()


@pytest.mark.parametrize('boss', [
    'Other', 'Fenrico', 'Fallacy of No Return', 'Lady of the Sea', 'Nameless Explorer',
])
def test_settlement_restart_skips_next_round_entry_and_special_restart(monkeypatch, boss):
    task = make_task(rounds=2, boss=boss)
    # A confirmed dungeon restart also corrects late realm detection.
    task.in_realm.return_value = False
    task.in_world = Mock(return_value=False)
    task.send_key = Mock(side_effect=AssertionError('must not escape the restarted dungeon'))
    task.scroll_and_click_buttons = Mock(side_effect=AssertionError('must not restart twice'))
    task.teleport_to_nearest_boss = Mock(side_effect=AssertionError('must not teleport after restart'))
    task.go_to_boss_minimap = Mock(side_effect=AssertionError('unexpected navigation'))

    def combat(**kwargs):
        task.events.append('combat')
        task.in_combat.return_value = True

    def claim(task, has_more_rounds=False):
        task.events.append(('claim', has_more_rounds))
        task.in_combat.return_value = False
        return has_more_rounds

    def approach(*args, **kwargs):
        task.events.append('approach')
        task.in_combat.return_value = True

    task.combat_once.side_effect = combat
    task.run_until = Mock(side_effect=approach)
    monkeypatch.setattr(farm_module, 'claim_boss_reward', claim)
    task.do_run()
    task.manage_boss_interactions.assert_called_once()
    assert task.combat_once.call_count == 2
    assert [event for event in task.events if isinstance(event, tuple)] == [('claim', True), ('claim', False)]
    assert task.events.count('approach') == (1 if boss == 'Nameless Explorer' else 0)
    task.send_key.assert_not_called()
    task.scroll_and_click_buttons.assert_not_called()
    task.teleport_to_nearest_boss.assert_not_called()
    assert task._just_entered_boss_realm is False
    assert task._in_realm is True
    assert task.init_parameters.call_count == 2


def test_settlement_restart_skip_is_consumed_once(monkeypatch):
    task = make_task(rounds=3)
    task.in_realm.return_value = True
    claim = Mock(side_effect=[True, False, False])
    monkeypatch.setattr(farm_module, 'claim_boss_reward', claim)
    task.do_run()
    assert task.manage_boss_interactions.call_count == 2
    assert task.combat_once.call_count == 3
    assert [call.kwargs['has_more_rounds'] for call in claim.call_args_list] == [True, True, False]


def test_restart_skip_does_not_survive_a_later_teleport_recovery(monkeypatch):
    task = make_task(rounds=2)
    task.config['Teleport to Boss'] = 'Boss Challenge'
    task.in_realm.return_value = True
    task.in_realm_check.side_effect = [None, RuntimeError('temporary realm check failure'), None]
    monkeypatch.setattr(farm_module, 'claim_boss_reward', Mock(side_effect=[True, False]))
    task.do_run()
    assert task.teleport_to_configured_boss_and_prepare.call_count == 2
    assert task.manage_boss_interactions.call_count == 2
    assert task.combat_once.call_count == 2


def test_unnamed_explorer_approach_falls_back_to_navigation_without_restart():
    task = make_task(boss='Nameless Explorer')
    task.in_combat.return_value = False
    task.run_until = Mock()
    task.go_to_boss_minimap = Mock()
    task.scroll_and_click_buttons = Mock()
    task.teleport_to_nearest_boss = Mock()
    task._approach_unnamed_explorer_after_restart()
    task.run_until.assert_called_once_with(task.in_combat, 'w', time_out=8, running=True, target=True)
    task.go_to_boss_minimap.assert_called_once_with(time_out=10)
    task.scroll_and_click_buttons.assert_not_called()
    task.teleport_to_nearest_boss.assert_not_called()


def test_stop_during_rewards_never_starts_another_round(monkeypatch):
    task = make_task(rounds=3)
    monkeypatch.setattr(farm_module, 'claim_boss_reward', Mock(side_effect=TaskDisabledException()))
    monkeypatch.setattr(WWOneTimeTask, 'run', Mock())
    task.run()
    task.combat_once.assert_called_once()
    task.handle_claim_button.assert_not_called()
    task.teleport_to_configured_boss_and_prepare.assert_not_called()


def test_revived_round_does_not_try_to_claim(monkeypatch):
    task = make_task()
    task.combat_once = Mock(side_effect=lambda **kwargs: setattr(task, 'is_revived', True))
    claim = Mock()
    monkeypatch.setattr(farm_module, 'claim_boss_reward', claim)
    task.do_run()
    task.pick_echo.assert_not_called()
    claim.assert_not_called()


def test_exit_during_rewards_propagates_without_recovery(monkeypatch):
    task = make_task(rounds=3)
    task.config['Teleport to Boss'] = 'Boss Challenge'
    stop = FinishedException()
    monkeypatch.setattr(farm_module, 'claim_boss_reward', Mock(side_effect=stop))
    monkeypatch.setattr(WWOneTimeTask, 'run', Mock())
    with pytest.raises(FinishedException) as caught:
        task.run()
    assert caught.value is stop
    task.combat_once.assert_called_once()
    task.teleport_to_configured_boss_and_prepare.assert_called_once()
    task.handle_claim_button.assert_not_called()
    task.handle_monthly_card.assert_not_called()


def test_nested_daily_farm_reward_failure_bypasses_daily_retry(monkeypatch):
    farm = make_task(rounds=3)
    failure = BossRewardError('No crystal solvent remaining')
    monkeypatch.setattr(farm_module, 'claim_boss_reward', Mock(side_effect=failure))
    monkeypatch.setattr(WWOneTimeTask, 'run', Mock())
    original_run = Mock(side_effect=farm.run)
    daily = SimpleNamespace(
        default_config={}, config_description={}, config_type={}, config={},
        validate_config=Mock(return_value=None), run=original_run,
        exit_is_set=Mock(return_value=False), enabled=True,
        save_daily_failure_frame=Mock(),
        log_warning=Mock(), sleep=Mock(), sleep_check_interval=0.4,
        executor=SimpleNamespace(current_task=SimpleNamespace(enabled=True, sleep_check_interval=0.4)),
    )
    install_daily_task_retry(daily)
    with pytest.raises(BossRewardError) as caught:
        daily.run()
    assert caught.value is failure
    original_run.assert_called_once()
    farm.combat_once.assert_called_once()
    daily.save_daily_failure_frame.assert_called_once_with()
    daily.sleep.assert_not_called()
    daily.log_warning.assert_not_called()


def test_restart_confirmation_precedes_generic_claim_dismissal(monkeypatch):
    task = make_task()
    task._has_treasure = False
    task.in_combat = Mock(return_value=False)
    task.find_f_with_text = Mock(side_effect=[True, False])
    task.scroll_relative = Mock()
    task.send_key = Mock(side_effect=lambda key: task.events.append(key))
    monkeypatch.setattr(farm_module, 'confirm_boss_restart',
                        lambda task: task.events.append('confirm') or True)
    task.scroll_and_click_buttons()
    assert task.events == ['f', 'confirm']
    task.handle_claim_button.assert_not_called()


@pytest.mark.parametrize('is_restart_warning', [True, False])
def test_solo_challenge_uses_only_verified_restart_warning(monkeypatch, is_restart_warning):
    task = make_task()
    task.click = Mock(side_effect=lambda *args, **kwargs: task.events.append('challenge'))
    task.wait_click_skip_dialog_confirm = Mock()
    monkeypatch.setattr(farm_module, 'confirm_boss_restart',
                        lambda task: task.events.append('confirm') or is_restart_warning)
    task.click_solo_challenge()
    assert task.events == ['challenge', 'confirm']
    task.wait_click_skip_dialog_confirm.assert_not_called()


@pytest.mark.parametrize('claim,language', [(False, 'zh_CN'), (True, 'en_US')])
def test_solo_challenge_keeps_original_behavior_without_reward_support(monkeypatch, claim, language):
    task = make_task(claim=claim)
    task.game_lang = language
    task.click = Mock()
    task.wait_click_skip_dialog_confirm = Mock()
    confirm = Mock()
    monkeypatch.setattr(farm_module, 'confirm_boss_restart', confirm)
    task.click_solo_challenge()
    confirm.assert_not_called()
    task.wait_click_skip_dialog_confirm.assert_called_once_with(time_out=1)


def test_disabled_restart_keeps_legacy_claim_handling():
    task = make_task(claim=False)
    task._has_treasure = False
    task.in_combat = Mock(return_value=False)
    task.find_f_with_text = Mock(side_effect=[True, False])
    task.scroll_relative = Mock()
    task.send_key = Mock()
    task.scroll_and_click_buttons()
    task.handle_claim_button.assert_called_once()
    assert task._has_treasure is True


def test_lady_of_the_sea_confirms_before_generic_claim_dismissal(monkeypatch):
    task = make_task(boss='Lady of the Sea')
    task.boss_list = ['Lady of the Sea']
    task.in_combat = Mock(return_value=False)
    task.in_world = Mock(return_value=True)
    task.wait_in_team_and_world = Mock()
    task.pick_f = Mock(side_effect=lambda **kwargs: task.events.append(('f', kwargs)))
    monkeypatch.setattr(farm_module, 'confirm_boss_restart',
                        lambda task: task.events.append('confirm') or True)
    FarmEchoTask.manage_boss_interactions(task)
    assert task.events[:2] == [('f', {'handle_claim': False}), 'confirm']
    task.handle_claim_button.assert_not_called()
