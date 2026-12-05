from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from extensions.cloud.daily_task import claim_battle_pass, install_daily_task_support, save_daily_failure_frame
from extensions.cloud.ok_bridge import create_cloud_ok_class
from src.task.DailyTask import DailyTask


@pytest.mark.parametrize(("locale", "expected"), [
    ("en_US", "Daily Task Completed"),
    ("zh_CN", "每日任务已完成"),
])
def test_headless_daily_status_catalog(locale, expected):
    from ok.core.translation import get_translations

    assert get_translations(locale).gettext("Daily Task Completed") == expected


@pytest.mark.parametrize(("points_text", "expected_points", "reward_ready"), [
    ("0/100", 0, False),
    ("60／100", 60, False),
    ("100 / 100", 100, True),
    ("120", 120, True),
    (None, 0, False),
])
def test_daily_reward_readiness_uses_current_points(points_text, expected_points, reward_ready):
    task = Mock()
    task._read_daily_points = DailyTask._read_daily_points.__get__(task)
    task.get_total_daily_points.side_effect = lambda: DailyTask.get_total_daily_points(task)
    task.ocr.side_effect = [
        [SimpleNamespace(name="60/180")],
        [SimpleNamespace(name=points_text)] if points_text else [],
    ]

    assert DailyTask.open_daily(task) == (60, reward_ready)
    task.info_set.assert_called_with("total daily points", expected_points)


def make_task():
    task = Mock()
    entry = SimpleNamespace(name="先约电台", x=920, y=200)
    task.wait_ocr.side_effect = [[entry], ["先约电台"], ["450/1000"], ["450/1000"]]
    return task, entry


def test_claim_enters_recognized_terminal_item_before_touching_rewards():
    task, entry = make_task()

    claim_battle_pass(task)

    task.send_key.assert_called_once_with("esc")
    task.send_key_down.assert_not_called()
    task.click_box.assert_called_once_with([entry], after_sleep=1)
    calls = task.method_calls
    first_reward = next(i for i, call in enumerate(calls) if call[0] == "click_relative")
    assert sum(call[0] == "wait_ocr" for call in calls[:first_reward]) == 3
    assert all(call.kwargs["raise_if_not_found"] for call in task.wait_ocr.call_args_list)
    assert calls[-1][0] == "ensure_main"


@pytest.mark.parametrize("failure_stage", [0, 1, 2])
def test_missing_entry_or_page_never_clicks_reward_positions(failure_stage):
    task, _ = make_task()
    task.wait_ocr.side_effect = [["found"]] * failure_stage + [RuntimeError("page missing")]

    with pytest.raises(RuntimeError, match="page missing"):
        claim_battle_pass(task)

    task.click_relative.assert_not_called()


def test_reward_dialog_failure_is_reported_instead_of_finishing_silently():
    task, _ = make_task()
    task.wait_ocr.side_effect = [["entry"], ["title"], ["450/1000"], RuntimeError("dialog stuck")]

    with pytest.raises(RuntimeError, match="dialog stuck"):
        claim_battle_pass(task)

    task.ensure_main.assert_called_once()


def test_install_preserves_identity_and_does_not_patch_native_or_custom_tasks():
    class CustomDailyTask(DailyTask):
        pass

    original = DailyTask.claim_battle_pass
    cloud = DailyTask.__new__(DailyTask)
    native = DailyTask.__new__(DailyTask)
    custom = CustomDailyTask.__new__(CustomDailyTask)
    executor = SimpleNamespace(onetime_tasks=[cloud, custom, object()])

    install_daily_task_support(executor)
    install_daily_task_support(executor)

    assert type(cloud) is DailyTask
    assert f"{type(cloud).__module__}.{type(cloud).__name__}" == "src.task.DailyTask.DailyTask"
    assert cloud.claim_battle_pass.__func__ is claim_battle_pass
    assert cloud.claim_battle_pass.__self__ is cloud
    assert native.claim_battle_pass.__func__ is original
    assert custom.claim_battle_pass.__func__ is original
    assert DailyTask.claim_battle_pass is original


def test_cloud_runtime_installs_support_after_tasks_are_created(monkeypatch):
    from ok import OK

    cloud_task = DailyTask.__new__(DailyTask)
    executor = SimpleNamespace(onetime_tasks=[cloud_task])
    monkeypatch.setattr(OK, "__init__", lambda self, config: setattr(self, "task_executor", executor))
    manager = SimpleNamespace(capture_method=None)

    runtime = create_cloud_ok_class(manager)({})

    assert runtime.task_executor is executor
    assert cloud_task.claim_battle_pass.__func__ is claim_battle_pass


@pytest.mark.parametrize(("cloud", "timeout"), [(True, 180), (False, 600)])
def test_initial_login_wait_respects_cloud_caller_timeout(cloud, timeout, monkeypatch):
    from ok import og

    monkeypatch.setattr(og, "my_app", SimpleNamespace(logged_in=False))
    task = DailyTask.__new__(DailyTask)
    if cloud:
        install_daily_task_support(SimpleNamespace(onetime_tasks=[task]))
    task.info_set = Mock()
    task.wait_until = Mock(return_value=True)
    task.sleep = Mock()

    task.ensure_main(time_out=180)

    assert task.wait_until.call_args.kwargs["time_out"] == timeout


def test_failure_image_replaces_last_shot_and_uses_configured_privacy_filter(tmp_path, monkeypatch):
    import numpy as np
    from PIL import Image
    from ok import Box, og
    from ok.core.screenshot import Screenshot
    from extensions.cloud.management_web.desktop_tools import _list_shots

    screenshot = Screenshot.__new__(Screenshot)
    manual_folder = tmp_path / "manual"
    failure_path = tmp_path / "persistent" / "daily_failure.png"
    screenshot.screenshot_folder = str(manual_folder)
    capture = Mock()
    manager = SimpleNamespace(capture_method=capture)
    config = {"daily_failure_image": str(failure_path)}
    monkeypatch.setattr(og, "ok", SimpleNamespace(config=config, screenshot=screenshot, device_manager=manager))
    monkeypatch.setattr(og, "config", {"blur_area": lambda w, h: Box(10, 10, 10, 10)})
    monkeypatch.setattr(og, "global_config", None)
    task = SimpleNamespace(executor=SimpleNamespace(_frame=None))

    for value in (25, 110):
        frame = np.full((32, 32, 3), value, dtype=np.uint8)
        frame[10:20, 10:20] = 255
        capture.get_frame.return_value = frame
        if value == 110:
            task.executor._frame = frame
        save_daily_failure_frame(task)
        shots = _list_shots(manual_folder, failure_path)
        assert len(shots) == 1
        assert list(failure_path.parent.iterdir()) == [failure_path]
        with Image.open(shots[0]["files"]["original"]) as shot:
            assert shot.getpixel((0, 0)) == (value,) * 3
            assert max(shot.getpixel((15, 15))) < 200
        assert tuple(frame[15, 15]) == (255, 255, 255)

    capture.get_frame.assert_called_once()
    prior = failure_path.read_bytes()
    monkeypatch.setattr(Image.Image, "save", Mock(side_effect=OSError("storage unavailable")))
    with pytest.raises(OSError):
        save_daily_failure_frame(task)
    assert failure_path.read_bytes() == prior
    assert list(failure_path.parent.iterdir()) == [failure_path]
