from __future__ import annotations

import re
import time
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from queue import Queue
from threading import Event, Thread, get_ident

import pytest

from extensions.cloud.models import CloudNetworkError, CloudPageError, CloudPageState, QueueKind
from extensions.cloud.playwright_adapter import PlaywrightCloudPageAdapter, _OwnerCall


class FakeLocator:
    def __init__(self, page, key, visible=False):
        self.page = page
        self.key = key
        self.visible = visible

    @property
    def first(self):
        return self

    def is_visible(self, timeout=0):
        return self.visible

    def count(self):
        return int(self.visible)

    def filter(self, *, has):
        return FakeLocator(self.page, self.key, self.visible and has.visible)

    def get_by_text(self, text, *, exact=False):
        visible = self.visible and any(
            text.search(label) if isinstance(text, re.Pattern) else label == text
            for label in self.page.modal_texts
        )
        return FakeLocator(self.page, ("modal", text), visible)

    def wait_for(self, *, state, timeout):
        assert state == "hidden"
        if self.page.modal_texts:
            raise TimeoutError("modal stayed open")

    def click(self, timeout=0):
        if self.key == ("modal", "重试"):
            self.page.clicks.append(self.key)
            if not self.page.modal_persists:
                self.page.modal_texts.clear()
            return
        if self.page.click_error is not None:
            raise self.page.click_error
        self.page.clicks.append(self.key)


class FakePage:
    def __init__(
        self, *, actions=(), texts=(), css=(), runtime=None, has_login_info=False
    ):
        self.actions = set(actions)
        self.texts = set(texts)
        self.css = set(css)
        self.runtime = runtime or {"gameRunning": False, "gameBootState": -1}
        self.has_login_info = has_login_info
        self.clicks = []
        self.goto_args = None
        self.call_threads = []
        self.closed = False
        self.click_error = None
        self.modal_texts = set()
        self.modal_persists = False
        self.mouse = FakeMouse(self)

    def is_closed(self):
        self.call_threads.append(get_ident())
        return self.closed

    def get_by_role(self, role, *, name, exact):
        return FakeLocator(self, ("role", role, name), name in self.actions)

    def get_by_text(self, text, *, exact=False):
        if isinstance(text, re.Pattern):
            return FakeLocator(self, ("text", text), any(text.search(s) for s in self.modal_texts | self.texts))
        visible = text in self.actions or text in self.texts
        if not exact:
            visible = visible or any(text in value for value in self.actions | self.texts)
        return FakeLocator(self, ("text", text), visible)

    def locator(self, selector):
        return FakeLocator(self, ("css", selector), selector in self.css)

    def evaluate(self, script):
        self.call_threads.append(get_ident())
        if "useMcCloudGameAppStore" in script:
            assert "store?.sdkLoginInfo" in script
            assert "store?.state?.sdkLoginInfo" in script
            return self.has_login_info
        return self.runtime

    def wait_for_timeout(self, timeout):
        return None

    def goto(self, url, **kwargs):
        self.call_threads.append(get_ident())
        self.goto_args = (url, kwargs)


class FakeMouse:
    def __init__(self, page):
        self.page = page

    def click(self, x, y):
        self.page.clicks.append(("mouse", x, y))
        self.page.texts.discard("点击空白区域关闭")
        self.page.click_error = None


class FakeContext:
    def __init__(self, page):
        self.pages = [page]
        self.closed = False
        self.close_thread = None

    def new_page(self):
        page = FakePage()
        self.pages.append(page)
        return page

    def close(self):
        self.close_thread = get_ident()
        self.closed = True


class FakeChromium:
    def __init__(self, page, failing_channels=()):
        self.page = page
        self.failing_channels = set(failing_channels)
        self.launches = []
        self.context = None
        self.launch_threads = []

    def launch_persistent_context(self, **kwargs):
        self.launch_threads.append(get_ident())
        self.launches.append(kwargs)
        if kwargs["channel"] in self.failing_channels:
            raise RuntimeError("channel unavailable")
        self.context = FakeContext(self.page)
        return self.context


class FakePlaywright:
    def __init__(self, chromium):
        self.chromium = chromium
        self.stopped = False
        self.stop_thread = None

    def stop(self):
        self.stop_thread = get_ident()
        self.stopped = True


class FakePlaywrightManager:
    def __init__(self, playwright):
        self.playwright = playwright
        self.start_thread = None

    def start(self):
        self.start_thread = get_ident()
        self.playwright.start_thread = self.start_thread
        return self.playwright


def make_open_adapter(page, *, failing_channels=()):
    chromium = FakeChromium(page, failing_channels)
    playwright = FakePlaywright(chromium)
    adapter = PlaywrightCloudPageAdapter(
        playwright_factory=lambda: FakePlaywrightManager(playwright)
    )
    return adapter, chromium, playwright


def attach_page(page, *, timeout=0.001):
    adapter = PlaywrightCloudPageAdapter(action_timeout_seconds=timeout)
    adapter._page = page
    return adapter


@pytest.mark.parametrize(("code", "retryable"), [
    ("ERR_CONNECTION_RESET", True),
    ("ERR_NETWORK_CHANGED", True),
    ("ERR_CONNECTION_TIMED_OUT", True),
    ("ERR_ABORTED", False),
    ("ERR_INSUFFICIENT_RESOURCES", False),
    ("ERR_CERT_AUTHORITY_INVALID", False),
])
def test_navigation_classifies_only_known_transient_network_errors(tmp_path, monkeypatch, code, retryable):
    page = FakePage()

    def fail_navigation(*args, **kwargs):
        raise RuntimeError(f"Page.goto: net::{code} at https://cloud.invalid/")

    monkeypatch.setattr(page, "goto", fail_navigation)
    adapter, _, _ = make_open_adapter(page)
    with pytest.raises(CloudPageError) as failure:
        adapter.open(url="https://cloud.invalid/", profile_dir=tmp_path, visible=False)
    assert isinstance(failure.value, CloudNetworkError) is retryable


def test_closed_browser_is_detected_on_owner_and_can_be_reopened(tmp_path):
    page = FakePage()
    adapter, chromium, playwright = make_open_adapter(page)
    adapter.open(url="https://cloud.invalid/", profile_dir=tmp_path, visible=True)
    assert adapter.is_closed() is False
    page.closed = True
    assert adapter.is_closed() is True
    adapter.close()
    assert playwright.stopped is True
    chromium.page = FakePage()
    adapter.open(url="https://cloud.invalid/", profile_dir=tmp_path, visible=True)
    try:
        assert adapter.is_closed() is False
        assert len(chromium.launches) == 2
    finally:
        adapter.close()


def test_open_uses_persistent_profile_and_falls_back_to_edge(tmp_path):
    page = FakePage()
    adapter, chromium, playwright = make_open_adapter(
        page, failing_channels=("chrome",)
    )
    profile_dir = tmp_path / "profile"

    adapter.open(url="https://example.invalid/cloud/", profile_dir=profile_dir, visible=True)

    assert profile_dir.is_dir()
    assert [launch["channel"] for launch in chromium.launches] == ["chrome", "msedge"]
    assert chromium.launches[-1]["user_data_dir"] == str(profile_dir)
    assert chromium.launches[-1]["headless"] is False
    assert chromium.launches[-1]["args"] == ["--deny-permission-prompts"]
    assert chromium.launches[-1]["ignore_default_args"] == ["--no-sandbox"]
    assert adapter.active_channel == "msedge"
    assert page.goto_args[0] == "https://example.invalid/cloud/"

    context = chromium.context
    adapter.close()
    assert context.closed
    assert playwright.stopped


def test_open_page_calls_and_close_share_one_owner_thread(tmp_path):
    page = FakePage()
    adapter, chromium, playwright = make_open_adapter(page)
    caller_thread = get_ident()

    adapter.open(url="https://example.invalid/cloud/", profile_dir=tmp_path, visible=False)
    callback_thread = adapter.call_page(lambda current_page: get_ident())
    adapter.observe()
    context = chromium.context
    adapter.close()

    owner_thread = chromium.launch_threads[0]
    assert owner_thread != caller_thread
    assert playwright.start_thread == owner_thread
    assert callback_thread == owner_thread
    assert set(page.call_threads) == {owner_thread}
    assert context.close_thread == owner_thread
    assert playwright.stop_thread == owner_thread


def test_close_during_navigation_releases_browser_and_allows_reopen(tmp_path, monkeypatch):
    navigating = Event()
    closing = Event()
    page = FakePage()
    adapter, chromium, _ = make_open_adapter(page)
    original_goto = page.goto
    begin_close = adapter._begin_close_locked

    def wait_for_close(*args, **kwargs):
        navigating.set()
        assert closing.wait(timeout=2)
        return original_goto(*args, **kwargs)

    def signal_close():
        result = begin_close()
        closing.set()
        return result

    monkeypatch.setattr(page, "goto", wait_for_close)
    monkeypatch.setattr(adapter, "_begin_close_locked", signal_close)
    with ThreadPoolExecutor(max_workers=1) as pool:
        opening = pool.submit(adapter.open, url="http://localhost/", profile_dir=tmp_path, visible=False)
        assert navigating.wait(timeout=2)
        adapter.close()
        with pytest.raises(CloudPageError, match="closed while opening"):
            opening.result(timeout=2)

    assert chromium.context.close_thread == chromium.launch_threads[0]
    adapter.open(url="http://localhost/", profile_dir=tmp_path, visible=False)
    adapter.close()


def test_call_page_keeps_attach_page_compatible():
    page = FakePage()
    adapter = attach_page(page)

    assert adapter.call_page(lambda current_page: current_page) is page


def test_open_times_out_without_waiting_forever(tmp_path):
    release = Event()

    class BlockingManager:
        def start(self):
            release.wait()

    adapter = PlaywrightCloudPageAdapter(
        playwright_factory=BlockingManager,
        owner_open_timeout_seconds=0.01,
        owner_close_timeout_seconds=0.01,
    )

    started = time.monotonic()
    with pytest.raises(CloudPageError, match="timed out.*owner to open"):
        adapter.open(url="https://example.invalid", profile_dir=tmp_path, visible=False)
    assert time.monotonic() - started < 0.5

    release.set()
    owner = adapter._owner_thread
    if owner is not None:
        owner.join(timeout=1)


def test_call_page_times_out_without_waiting_forever(tmp_path):
    adapter, _, _ = make_open_adapter(FakePage())
    adapter.owner_call_timeout_seconds = 0.01
    adapter.open(url="https://example.invalid", profile_dir=tmp_path, visible=False)
    release = Event()

    started = time.monotonic()
    with pytest.raises(CloudPageError, match="timed out.*owner call"):
        adapter.call_page(lambda _: release.wait())
    assert time.monotonic() - started < 0.5

    release.set()
    adapter.close()


def test_timed_out_queued_inputs_never_reach_the_page(tmp_path):
    adapter, _, _ = make_open_adapter(FakePage())
    adapter.open(url="https://example.invalid", profile_dir=tmp_path, visible=False)
    started, release = Event(), Event()
    inputs = []
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            blocking = pool.submit(adapter.call_page, lambda _: started.set() or release.wait(2))
            assert started.wait(1)
            try:
                adapter.owner_call_timeout_seconds = 0.02
                for action in ("mouse_down", "key_down"):
                    with pytest.raises(CloudPageError, match="timed out.*owner call"):
                        adapter.call_page(lambda _, action=action: inputs.append(action))
            finally:
                release.set()
            assert blocking.result(timeout=1)
        adapter.owner_call_timeout_seconds = 1
        adapter.call_page(lambda _: inputs.append("next"))
        assert inputs == ["next"]
    finally:
        adapter.close()


def test_owner_checks_deadline_even_if_caller_has_not_cancelled(tmp_path):
    adapter, _, _ = make_open_adapter(FakePage())
    adapter.open(url="https://example.invalid", profile_dir=tmp_path, visible=False)
    expired = Future()
    called = Event()
    try:
        adapter._owner_queue.put(_OwnerCall(called.set, expired, time.monotonic() - 1))
        with pytest.raises(CloudPageError, match="timed out.*owner call"):
            expired.result(timeout=1)
        assert not called.is_set()
    finally:
        adapter.close()


def test_owner_preserves_callback_timeout_exception(tmp_path):
    adapter, _, _ = make_open_adapter(FakePage())
    adapter.open(url="https://example.invalid", profile_dir=tmp_path, visible=False)
    error = TimeoutError("page callback timed out")

    def fail(_):
        raise error

    try:
        with pytest.raises(TimeoutError) as caught:
            adapter.call_page(fail)
        assert caught.value is error
    finally:
        adapter.close()


def test_close_reports_cleanup_error_and_stops_playwright(tmp_path, monkeypatch):
    adapter, chromium, playwright = make_open_adapter(FakePage())
    adapter.open(url="https://example.invalid", profile_dir=tmp_path, visible=False)
    error = TimeoutError("context close timed out")

    def fail():
        raise error

    monkeypatch.setattr(chromium.context, "close", fail)
    with pytest.raises(TimeoutError) as caught:
        adapter.close()
    assert caught.value is error
    assert playwright.stop_thread == chromium.launch_threads[0]


def test_close_times_out_and_rejects_new_calls_while_closing(tmp_path):
    adapter, chromium, _ = make_open_adapter(FakePage())
    adapter.owner_close_timeout_seconds = 0.01
    adapter.open(url="https://example.invalid", profile_dir=tmp_path, visible=False)
    release = Event()
    callback_started = Event()
    caller = Thread(
        target=lambda: adapter.call_page(
            lambda _: callback_started.set() or release.wait()
        )
    )
    caller.start()
    assert callback_started.wait(timeout=1)

    queued = Future()
    called = Event()
    adapter._owner_queue.put(_OwnerCall(called.set, queued, time.monotonic() + 10))
    with pytest.raises(CloudPageError, match="timed out.*owner to close"):
        adapter.close()
    with pytest.raises(CloudPageError, match="owner thread is closing"):
        adapter.call_page(lambda page: page)

    release.set()
    caller.join(timeout=1)
    owner = adapter._owner_thread
    if owner is not None:
        owner.join(timeout=1)
    with pytest.raises(CloudPageError, match="owner thread is closing"):
        queued.result(timeout=1)
    assert not called.is_set()
    assert chromium.context.close_thread == chromium.launch_threads[0]


def test_owner_shutdown_fails_all_pending_futures():
    adapter = PlaywrightCloudPageAdapter()
    pending_one = Future()
    pending_two = Future()
    cancelled = Future()
    cancelled.cancel()
    queue = Queue()
    queue.put(_OwnerCall(lambda: None, pending_one, 0))
    queue.put(_OwnerCall(lambda: None, cancelled, 0))
    queue.put(_OwnerCall(lambda: None, pending_two, 0))
    queue.put(None)

    adapter._fail_pending_owner_calls(queue, CloudPageError("owner stopped"))

    with pytest.raises(CloudPageError, match="owner stopped"):
        pending_one.result()
    with pytest.raises(CloudPageError, match="owner stopped"):
        pending_two.result()
    assert cancelled.cancelled()


def test_owner_dispatcher_timeouts_must_be_positive():
    with pytest.raises(ValueError, match="owner dispatcher timeouts"):
        PlaywrightCloudPageAdapter(owner_call_timeout_seconds=0)


@pytest.mark.parametrize(
    ("page", "expected"),
    [
        (FakePage(actions={"立即登录"}), CloudPageState.LOGIN_REQUIRED),
        (
            FakePage(
                css={
                    "iframe.kr-sdk-iframe:visible, iframe[src*='usercenter.kurogames.com']:visible"
                }
            ),
            CloudPageState.LOGIN_REQUIRED,
        ),
        (FakePage(actions={"开始游戏"}), CloudPageState.LANDING),
        (
            FakePage(actions={"开始游戏"}, has_login_info=True),
            CloudPageState.HOME,
        ),
        (FakePage(actions={"进入游戏"}), CloudPageState.LANDING),
        (
            FakePage(actions={"进入游戏"}, has_login_info=True),
            CloudPageState.HOME,
        ),
        (FakePage(actions={"普通队列"}), CloudPageState.QUEUE_SELECTION),
        (FakePage(texts={"预计等待时间"}), CloudPageState.QUEUEING),
        (FakePage(texts={"排队成功"}), CloudPageState.READY_TO_ENTER),
        (
            FakePage(
                css={"video:visible, canvas:visible"},
                runtime={"gameRunning": True, "gameBootState": 1},
            ),
            CloudPageState.IN_GAME,
        ),
        (
            FakePage(runtime={"gameRunning": True, "gameBootState": 1}),
            CloudPageState.LAUNCHING,
        ),
        (
            FakePage(
                texts={"游戏启动中，请耐心等待~"},
                css={"video:visible, canvas:visible"},
                runtime={"gameRunning": True, "gameBootState": 1},
            ),
            CloudPageState.LAUNCHING,
        ),
        (FakePage(texts={"连接断开"}), CloudPageState.ERROR),
        (FakePage(texts={"云服务错误"}), CloudPageState.ERROR),
        (FakePage(texts={"云服务异常，请稍后重试"}), CloudPageState.ERROR),
        (FakePage(texts={"云游戏启动超时，请重试"}), CloudPageState.ERROR),
        (FakePage(texts={"云游戏启动失败"}), CloudPageState.ERROR),
        (FakePage(texts={"云游戏连接失败"}), CloudPageState.ERROR),
    ],
)
def test_observe_maps_public_signals_to_semantic_states(page, expected):
    assert attach_page(page).observe() == expected


def test_actions_click_only_expected_public_controls():
    page = FakePage(actions={"开始游戏", "进入游戏（5s）", "普通队列"})
    adapter = attach_page(page)

    adapter.request_game()
    adapter.select_queue(QueueKind.NORMAL)
    adapter.enter_game()

    assert page.clicks == [
        ("role", "button", "开始游戏"),
        ("role", "button", "普通队列"),
        ("text", "进入游戏（"),
    ]


def test_missing_action_raises_explicit_timeout():
    adapter = attach_page(FakePage(), timeout=0.0001)

    with pytest.raises(CloudPageError, match="timed out trying to request game"):
        adapter.request_game()


def test_request_game_accepts_login_frame_race():
    page = FakePage(
        actions={"开始游戏"},
        css={
            "iframe.kr-sdk-iframe:visible, iframe[src*='usercenter.kurogames.com']:visible"
        },
    )
    page.click_error = RuntimeError("login frame intercepted the click")

    attach_page(page).request_game()


def test_request_game_dismisses_known_overlay_before_clicking():
    page = FakePage(actions={"进入游戏"}, texts={"点击空白区域关闭"})

    attach_page(page).request_game()

    assert page.clicks == [
        ("mouse", 8, 8),
        ("role", "button", "进入游戏"),
    ]


def test_request_game_recovers_when_overlay_appears_during_click():
    page = FakePage(actions={"进入游戏"}, texts={"点击空白区域关闭"})
    page.click_error = RuntimeError("overlay intercepted click")

    attach_page(page).request_game()

    assert page.clicks[-1] == ("role", "button", "进入游戏")


def test_open_reports_all_unavailable_system_channels(tmp_path):
    page = FakePage()
    adapter, _, playwright = make_open_adapter(
        page, failing_channels=("chrome", "msedge")
    )

    with pytest.raises(CloudPageError, match="cannot launch a system Chrome/Edge"):
        adapter.open(url="https://example.invalid", profile_dir=Path(tmp_path), visible=False)

    assert playwright.stopped


@pytest.mark.parametrize("when", ["observe", "click"])
def test_home_network_dialog_retries_its_own_button(when, monkeypatch):
    page = FakePage(actions={"开始游戏", "重试"})
    adapter = attach_page(page, timeout=.1)
    modal_css = adapter.selectors.home_network_dialog_css

    def show_dialog():
        page.css.add(modal_css)
        page.modal_texts.update({"网络异常，请检查后重试!", "重试"})

    if when == "observe":
        show_dialog()
        assert adapter.observe() == CloudPageState.HOME_NETWORK_ERROR
    else:
        assert adapter.observe() == CloudPageState.LANDING
        original_click = FakeLocator.click

        def intercept(locator, **kwargs):
            if locator.key == ("role", "button", "开始游戏") and not page.clicks:
                show_dialog()
                raise RuntimeError("modal intercepted the click")
            return original_click(locator, **kwargs)

        monkeypatch.setattr(FakeLocator, "click", intercept)
        assert adapter.request_game() == CloudPageState.HOME_NETWORK_ERROR

    adapter.retry_home_network()
    assert adapter.observe() == CloudPageState.LANDING
    adapter.request_game()
    assert page.clicks == [("modal", "重试"), ("role", "button", "开始游戏")]


@pytest.mark.parametrize("modal_texts", [
    {"充值失败，请稍后重试", "重试"}, {"网络异常，请检查后重试!", "确认支付"}, {"重试"}
])
def test_unrelated_modal_and_unscoped_retry_are_untouched(modal_texts):
    page = FakePage(texts={"网络异常，请检查后重试!"}, actions={"重试"})
    adapter = attach_page(page)
    page.css.add(adapter.selectors.home_network_dialog_css)
    page.modal_texts = modal_texts
    assert adapter.observe() != CloudPageState.HOME_NETWORK_ERROR
    adapter.retry_home_network()
    assert not page.clicks


def test_persistent_home_network_dialog_reports_network_failure():
    page = FakePage()
    adapter = attach_page(page)
    page.css.add(adapter.selectors.home_network_dialog_css)
    page.modal_texts.update({"网络异常，请检查后重试！", "重试"})
    page.modal_persists = True
    with pytest.raises(CloudNetworkError, match="主页网络异常"):
        adapter.retry_home_network()
    assert page.clicks == [("modal", "重试")]
