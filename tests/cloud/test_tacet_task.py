from types import MethodType, SimpleNamespace
from unittest.mock import Mock, call

import pytest
from ok.task.exceptions import TaskDisabledException, WaitFailedException

from extensions.cloud.ok_bridge import create_cloud_ok_class
from extensions.cloud.tacet_task import install_tacet_task_support, walk_to_treasure
from src.task.BaseWWTask import BaseWWTask
from src.task.TacetTask import TacetTask


def approach_scenario(prompts):
    task = Mock()
    task.wait_until.side_effect = prompts
    return task


@pytest.mark.parametrize("misses", [0, 1, 2, 9])
def test_lost_prompt_repositions_then_returns_when_f_is_visible(misses):
    task = approach_scenario([None] * misses + [object()])

    walk_to_treasure(task)

    assert task.wait_until.call_count == misses + 1
    assert all(c.kwargs == {"time_out": 12, "settle_time": 0} for c in task.wait_until.call_args_list)
    assert task.log_info.call_count == misses
    task.walk_until_f.assert_not_called()
    task.send_key_down.assert_not_called()
    task.send_key.assert_not_called()


def test_all_missing_prompts_stop_after_ten_approaches():
    task = approach_scenario([None] * 10)

    with pytest.raises(WaitFailedException, match="after 10 cloud approaches"):
        walk_to_treasure(task)

    assert task.wait_until.call_count == 10


def test_exhausted_cloud_approaches_resume_combat_in_the_same_arena():
    task = approach_scenario([None] * 10 + [True])
    task.walk_to_treasure = MethodType(walk_to_treasure, task)
    task.in_realm.return_value = True
    task.wait_combat.return_value = True

    TacetTask.clear_tacet_and_reach_reward(task)

    task.wait_combat.assert_called_once_with(target=True, time_out=5, raise_if_not_found=False)
    assert task.combat_once.call_args_list == [call(target=True), call(target=True, wait_combat_time=5)]
    assert task.wait_until.call_count == 11


def test_optional_prompt_failure_keeps_nonraising_behavior():
    task = approach_scenario([None] * 10)

    assert walk_to_treasure(task, raise_if_not_found=False) is None

    assert task.wait_until.call_count == 10
    task.log_warning.assert_called_once()


def test_navigation_only_keeps_upstream_behavior(monkeypatch):
    task = approach_scenario([])
    approach = Mock()
    monkeypatch.setattr(BaseWWTask, "walk_to_treasure", approach)

    walk_to_treasure(task, send_f=False)

    approach.assert_called_once_with(task, send_f=False, raise_if_not_found=True)
    task.wait_until.assert_not_called()


def test_task_cancellation_propagates_without_retry():
    task = approach_scenario([TaskDisabledException()])

    with pytest.raises(TaskDisabledException):
        walk_to_treasure(task)

    assert task.wait_until.call_count == 1
    task.log_info.assert_not_called()


def test_navigation_failure_is_not_mistaken_for_a_transient_prompt():
    task = approach_scenario([RuntimeError("reward icon is missing")])

    with pytest.raises(RuntimeError, match="reward icon is missing"):
        walk_to_treasure(task)

    assert task.wait_until.call_count == 1


def test_realigns_after_centering_and_stops_on_visible_claim_prompt():
    task = Mock()
    task.width_of_screen.side_effect = lambda fraction: 1000 * fraction
    task.height_of_screen.side_effect = lambda fraction: 1000 * fraction
    prompt = object()
    task.find_f_with_text.side_effect = [None, None, None, None, prompt]
    task.find_f_with_claim_text.return_value = prompt
    task.find_treasure_icon.side_effect = [
        SimpleNamespace(center=lambda: (500, 300)),
        SimpleNamespace(center=lambda: (220, 600)),
        None,
        SimpleNamespace(center=lambda: (500, 800)),
    ]

    def observe(condition, **kwargs):
        for _ in range(5):
            if condition():
                return prompt
        pytest.fail("the visible reward prompt was missed")

    task.wait_until.side_effect = observe

    walk_to_treasure(task)

    assert task.send_key.call_args_list == [
        call(key, down_time=0.25, after_sleep=0.12) for key in ["w", "a", "s"]
    ]
    task.find_f_with_claim_text.assert_called_once()
    task.sleep.assert_not_called()
    task.send_key_down.assert_not_called()


def test_stationary_unlabelled_prompt_remains_available_on_retry():
    task = Mock()
    task.wait_until.side_effect = lambda condition, **kwargs: condition()
    task.find_f_with_text.return_value = object()
    task.find_f_with_claim_text.return_value = None

    walk_to_treasure(task)

    assert task.wait_until.call_count == 2
    task.find_treasure_icon.assert_not_called()
    task.send_key.assert_not_called()


def test_install_preserves_native_and_custom_task_behavior():
    class CustomTacetTask(TacetTask):
        pass

    original = TacetTask.walk_to_treasure
    cloud = TacetTask.__new__(TacetTask)
    native = TacetTask.__new__(TacetTask)
    custom = CustomTacetTask.__new__(CustomTacetTask)
    executor = SimpleNamespace(onetime_tasks=[cloud, custom, object()])

    install_tacet_task_support(executor)
    install_tacet_task_support(executor)

    assert f"{type(cloud).__module__}.{type(cloud).__name__}" == "src.task.TacetTask.TacetTask"
    assert cloud.walk_to_treasure.__func__ is walk_to_treasure
    assert cloud.walk_to_treasure.__self__ is cloud
    assert native.walk_to_treasure.__func__ is original
    assert custom.walk_to_treasure.__func__ is original
    assert TacetTask.walk_to_treasure is original


def test_cloud_runtime_installs_recovery_on_registered_tacet_task(monkeypatch):
    from ok import OK

    task = TacetTask.__new__(TacetTask)
    executor = SimpleNamespace(onetime_tasks=[task])
    monkeypatch.setattr(OK, "__init__", lambda self, config: setattr(self, "task_executor", executor))

    runtime = create_cloud_ok_class(SimpleNamespace(capture_method=None))({})

    assert runtime.task_executor is executor
    assert task.walk_to_treasure.__func__ is walk_to_treasure
